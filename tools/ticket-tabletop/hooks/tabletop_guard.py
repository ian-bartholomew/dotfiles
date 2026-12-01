from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shlex
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "scripts"))

from tabletop_lib import TabletopError, chain_append  # noqa: E402

BUILTIN_TOOLS = {"Read", "Grep", "Glob", "Write", "Edit", "Bash", "Agent", "AskUserQuestion", "ToolSearch"}
READ_TOOLS = {"Read", "Grep", "Glob"}
WRITE_TOOLS = {"Write", "Edit"}
BASH_FORBIDDEN = set("\n\r&;|$`<>")
RULE_RE = re.compile(r"^(\w+)\((.*)\)$", re.DOTALL)


@dataclass
class GuardConfig:
    read_roots: list = field(default_factory=list)
    write_roots: list = field(default_factory=list)
    control_dir: str = ""
    bash_prefixes: list = field(default_factory=list)
    mcp_allowed: set = field(default_factory=set)
    agent_types: set = field(default_factory=set)
    secret_globs: list = field(default_factory=list)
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
    settings_path = Path(settings_path)
    perms = json.loads(settings_path.read_text()).get("permissions", {})
    cfg = GuardConfig(control_dir=_real(str(settings_path.parent)))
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
            target = cfg.read_roots if kind == "Read" else cfg.write_roots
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
        if m and m.group(1) == "Read" and not m.group(2).startswith(("/", "~")):
            if m.group(2) not in cfg.secret_globs:
                cfg.secret_globs.append(m.group(2))
    return cfg


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _is_secret(paths: list, globs: list) -> bool:
    for p in paths:
        base = os.path.basename(p)
        for g in globs:
            short = g[3:] if g.startswith("**/") else g
            if fnmatch.fnmatch(p, g) or fnmatch.fnmatch(base, short):
                return True
    return False


def _check_path(raw, roots: list, cfg: GuardConfig) -> tuple:
    if not isinstance(raw, str) or not raw:
        return False, "missing path"
    expanded = os.path.expanduser(raw)
    real = os.path.realpath(expanded)
    if not any(_under(real, r) for r in roots):
        return False, f"path outside allowed roots: {real}"
    if _under(real, cfg.control_dir):
        return False, "control directory is off limits"
    if _is_secret([raw, expanded, real], cfg.secret_globs):
        return False, f"secret path: {real}"
    return True, "ok"


def _bad_pattern(value) -> bool:
    return isinstance(value, str) and (".." in value or value.startswith(("/", "~")))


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
            raw = tool_input.get("file_path")
        else:
            raw = tool_input.get("path") or cwd
            if _bad_pattern(tool_input.get("pattern")) or _bad_pattern(tool_input.get("glob")):
                return False, "pattern escapes the working directory"
        return _check_path(raw, cfg.read_roots, cfg)

    if tool_name in WRITE_TOOLS:
        return _check_path(tool_input.get("file_path"), cfg.write_roots, cfg)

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
    event = json.loads(stdin_text)
    tool = event["tool_name"]
    tool_input = event.get("tool_input") or {}
    agent_id = event.get("agent_id")
    audit = Path(cfg.control_dir) / "guard-audit.jsonl"
    allowed, reason = decide(tool, tool_input, cfg, agent_id=agent_id,
                             prior_calls=_prior_calls(audit, agent_id), cwd=event.get("cwd"))
    chain_append(audit, {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool": tool,
        "agent_id": agent_id,
        "agent_type": event.get("agent_type"),
        "decision": "allow" if allowed else "deny",
        "reason": reason,
        "input_summary": json.dumps(tool_input, sort_keys=True)[:300],
    })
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
