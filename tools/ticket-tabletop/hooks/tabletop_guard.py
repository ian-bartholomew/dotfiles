from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True
_SCRIPTS = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
try:
    import tabletop_lib as _lib
except Exception as e:  # load_guard_config re-raises, so a missing library fails closed
    _lib, _IMPORT_ERROR = None, e

BUILTIN_TOOLS = {"Read", "Grep", "Glob", "Write", "Edit", "Bash", "Agent", "AskUserQuestion", "ToolSearch"}
READ_TOOLS = {"Read", "Grep", "Glob"}
WRITE_TOOLS = {"Write", "Edit"}
BASH_FORBIDDEN = set("\n\r&;|$`<>")
RULE_RE = re.compile(r"^(\w+)\((.*)\)$", re.DOTALL)
AGENT_KEYS = {"subagent_type", "prompt", "description"}
CODE_GLOB_RE = re.compile(r"^(\*\*/)?\*\.(tf|hcl|py|go|ts|js|java|kt|sh|md|yaml|yml)$")
SESSION_WRITE_DIRS = ("tmp", os.path.join("runs", "default", "results"))
ENGINEER_READ_DIR = os.path.join("runs", "default", "briefs")


@dataclass
class GuardConfig:
    read_roots: list = field(default_factory=list)
    write_roots: list = field(default_factory=list)
    append_files: list = field(default_factory=list)
    control_dir: str = ""
    bash_prefixes: list = field(default_factory=list)
    mcp_allowed: set = field(default_factory=set)
    agent_types: set = field(default_factory=set)
    secret_globs: list = field(default_factory=list)
    denied_roots: list = field(default_factory=list)
    max_engineer_calls: int = 25


def _real(path: str) -> str:
    return os.path.realpath(os.path.expanduser(path))


def _rule_root(inner: str):
    inner = re.sub(r"/\*\*?$", "", inner)
    if inner.startswith("//"):
        return _real(inner[1:])
    if inner.startswith("~"):
        return _real(inner)
    return None


def load_guard_config(settings_path: Path) -> GuardConfig:
    if _lib is None:
        raise _IMPORT_ERROR
    settings_path = Path(settings_path)
    perms = json.loads(settings_path.read_text()).get("permissions", {})
    cfg = GuardConfig(control_dir=_real(str(settings_path.parent)), secret_globs=list(_lib.SECRET_GLOBS))
    for rule in perms.get("allow", []):
        m = RULE_RE.match(rule)
        if not m:
            if rule.startswith("mcp__"):
                cfg.mcp_allowed.add(rule)
            continue
        kind, inner = m.groups()
        if kind in ("Read", "Write", "Edit"):
            root = _rule_root(inner)
            if root is None:
                continue
            if kind == "Read":
                target = cfg.read_roots
            elif inner.endswith("*"):
                target = cfg.write_roots
            else:
                target = cfg.append_files
            if root not in target:
                target.append(root)
        elif kind == "Bash":
            prefix = shlex.split(re.sub(r"\s*\*$", "", inner))
            if prefix:
                cfg.bash_prefixes.append(prefix)
        elif kind == "Agent":
            cfg.agent_types.add(inner)
    for rule in perms.get("deny", []):
        m = RULE_RE.match(rule)
        if not m or m.group(1) not in ("Read", "Write", "Edit"):
            continue
        inner = m.group(2)
        if inner.startswith(("//", "~")):
            root = _rule_root(inner)
            if root not in cfg.denied_roots:
                cfg.denied_roots.append(root)
        elif m.group(1) == "Read" and not inner.startswith("/") and inner not in cfg.secret_globs:
            cfg.secret_globs.append(inner)
    return cfg


def _cf(s: str) -> str:
    return s.casefold()


def _under(path: str, root: str) -> bool:
    path, root = _cf(path), _cf(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _glob_match(value: str, globs: list) -> bool:
    return _lib.glob_match(value, globs)


def _is_secret(paths: list, globs: list) -> bool:
    return _lib.is_secret_path(paths, globs)


def _has_control_segment(*paths) -> bool:
    return any(".control" in _cf(p).split(os.sep) for p in paths)


def _run_dir(cfg: GuardConfig) -> str:
    return os.path.dirname(cfg.control_dir)


def _expand(raw: str, cwd):
    expanded = os.path.expanduser(raw)
    if not os.path.isabs(expanded):
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            return None
        expanded = os.path.join(cwd, expanded)
    return expanded


def _check_path(raw, roots: list, cfg: GuardConfig, cwd) -> tuple:
    if not isinstance(raw, str) or not raw:
        return False, "missing path"
    expanded = _expand(raw, cwd)
    if expanded is None:
        return False, "relative path without an absolute cwd"
    real = os.path.realpath(expanded)
    if not any(_under(real, r) for r in roots):
        return False, f"path outside allowed roots: {real}"
    if _under(real, cfg.control_dir) or _has_control_segment(raw, expanded, real):
        return False, "control directories are off limits"
    if any(_under(real, r) for r in cfg.denied_roots):
        return False, f"denied path: {real}"
    if _is_secret([raw, expanded, real], cfg.secret_globs):
        return False, f"secret path: {real}"
    return True, real


def _bad_glob(value, cfg: GuardConfig) -> bool:
    if not isinstance(value, str):
        return False
    if ".." in value or value.startswith(("/", "~")):
        return True
    segments = _cf(value).split("/")
    if ".control" in segments:
        return True
    return _glob_match(value, cfg.secret_globs) or _glob_match(segments[-1], cfg.secret_globs)


def _append_only(tool_name: str, tool_input: dict) -> tuple:
    if tool_name != "Edit":
        return False, "the project log is append-only: use Edit"
    old, new = tool_input.get("old_string"), tool_input.get("new_string")
    if tool_input.get("replace_all") or not isinstance(old, str) or not old or not isinstance(new, str) \
            or not new.startswith(old):
        return False, "the project log is append-only: new_string must start with old_string"
    return True, "ok"


def _check_write(tool_name: str, tool_input: dict, cfg: GuardConfig, cwd) -> tuple:
    ok, real = _check_path(tool_input.get("file_path"), cfg.write_roots + cfg.append_files, cfg, cwd)
    if not ok:
        return False, real
    if any(_cf(real) == _cf(f) for f in cfg.append_files):
        return _append_only(tool_name, tool_input)
    run_dir = _run_dir(cfg)
    if not any(_under(real, os.path.join(run_dir, d)) for d in SESSION_WRITE_DIRS):
        return False, "writes are limited to tmp/ and runs/default/results/ in the run dir"
    if _protected_config(real, cfg):
        return False, "session config files are protected"
    return True, "ok"


def _engineer_may_read(real: str, cfg: GuardConfig) -> bool:
    """Engineers see only briefs among tabletop files, so they can't read other tickets' results or state."""
    run_dir = _run_dir(cfg)
    if not _under(real, os.path.dirname(run_dir)):
        return True
    return _under(real, os.path.join(run_dir, ENGINEER_READ_DIR))


def _directory_grep(tool_input: dict) -> tuple:
    if tool_input.get("output_mode") != "files_with_matches":
        return False, "directory search needs output_mode files_with_matches: use Read on files"
    if "type" in tool_input:
        return False, "directory search can't use type: use a code-file glob such as **/*.tf"
    glob_value = tool_input.get("glob")
    if not isinstance(glob_value, str) or not CODE_GLOB_RE.fullmatch(glob_value):
        return False, "directory search needs a code-file glob such as **/*.tf"
    return True, "ok"


def _protected_config(real: str, cfg: GuardConfig) -> bool:
    base = os.path.dirname(cfg.control_dir)
    return (_under(real, os.path.join(base, ".claude"))
            or _cf(real) in {_cf(os.path.join(base, n)) for n in (".mcp.json", "CLAUDE.md", "CLAUDE.local.md")})


def decide(tool_name: str, tool_input: dict, cfg: GuardConfig, agent_id=None, prior_calls: int = 0,
           cwd: str | None = None) -> tuple:
    if tool_name not in BUILTIN_TOOLS and tool_name not in cfg.mcp_allowed:
        return False, f"tool not allowed: {tool_name}"
    if not isinstance(tool_input, dict):
        return False, "tool_input is not an object"
    if agent_id and prior_calls >= cfg.max_engineer_calls:
        return False, f"engineer tool-call cap reached ({cfg.max_engineer_calls})"

    if tool_name in READ_TOOLS:
        if tool_name == "Read":
            ok, real = _check_path(tool_input.get("file_path"), cfg.read_roots, cfg, cwd)
            if ok and agent_id and not _engineer_may_read(real, cfg):
                return False, "engineers may read only their brief in the run dir"
            return (ok, "ok") if ok else (False, real)
        raw = tool_input.get("path") or cwd
        glob_value = tool_input.get("pattern") if tool_name == "Glob" else tool_input.get("glob")
        if _bad_glob(glob_value, cfg):
            return False, "glob escapes the working directory or names protected files"
        ok, real = _check_path(raw, cfg.read_roots, cfg, cwd)
        if not ok:
            return False, real
        if agent_id and (not _engineer_may_read(real, cfg) or _under(os.path.dirname(_run_dir(cfg)), real)):
            return False, "engineers may read only their brief in the run dir"
        if _under(cfg.control_dir, real):
            return False, "search would reach the control directory"
        if tool_name == "Grep" and not os.path.isfile(real):
            return _directory_grep(tool_input)
        return True, "ok"

    if tool_name in WRITE_TOOLS:
        return _check_write(tool_name, tool_input, cfg, cwd)

    if tool_name == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str) or not command:
            return False, "missing command"
        if BASH_FORBIDDEN & set(command):
            return False, "shell metacharacter in command"
        tokens = shlex.split(command)
        if not tokens or "=" in tokens[0]:
            return False, "env prefix or empty command"
        if tokens[:2] not in cfg.bash_prefixes:
            return False, "command not allowed"
        return True, "ok"

    if tool_name == "Agent":
        if not set(tool_input) <= AGENT_KEYS:
            return False, f"agent inputs not allowed: {sorted(set(tool_input) - AGENT_KEYS)}"
        if tool_input.get("subagent_type") in cfg.agent_types:
            return True, "ok"
        return False, "subagent type not allowed"

    return True, "ok"


def _prior_calls(audit: Path, agent_id) -> int:
    if not agent_id or not audit.exists():
        return 0
    n = 0
    for line in audit.read_text().split("\n"):
        if line:
            rec = json.loads(line)
            if rec.get("agent_id") == agent_id and rec.get("decision") == "allow":
                n += 1
    return n


def run(settings: Path, stdin_text: str) -> tuple:
    cfg = load_guard_config(settings)
    from tabletop_audit import summarize

    event = json.loads(stdin_text)
    tool = event["tool_name"]
    tool_input = event.get("tool_input") or {}
    agent_id = event.get("agent_id")
    audit = Path(cfg.control_dir) / "guard-audit.jsonl"
    allowed, reason = decide(tool, tool_input, cfg, agent_id=agent_id,
                             prior_calls=_prior_calls(audit, agent_id), cwd=event.get("cwd"))
    record = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool": tool,
        "agent_id": agent_id,
        "agent_type": event.get("agent_type"),
        "decision": "allow" if allowed else "deny",
        "reason": reason,
        "input_summary": summarize(tool, tool_input),
    }
    if tool in WRITE_TOOLS:
        raw = tool_input.get("file_path")
        expanded = _expand(raw, event.get("cwd")) if isinstance(raw, str) and raw else None
        record["path"] = os.path.realpath(expanded) if expanded else raw
    _lib.chain_append(audit, record)
    return allowed, reason


def main() -> None:
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--settings", required=True)
        args = parser.parse_args()
        allowed, reason = run(Path(args.settings), sys.stdin.read())
        if allowed:
            sys.exit(0)
        print(f"tabletop guard denied: {reason}", file=sys.stderr)
        sys.exit(2)
    except SystemExit as e:
        if e.code == 0:
            raise
        sys.exit(2)
    except BaseException as e:  # fail closed
        print(f"tabletop guard error: {e!r}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
