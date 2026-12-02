from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.dont_write_bytecode = True

from tabletop_lib import (
    ATLASSIAN_DENY_TOOLS,
    ATLASSIAN_PREFIX,
    ATLASSIAN_READ_TOOLS,
    ENGINEER,
    KEY_RE,
    SESSION_DIR_VAR,
    SECRET_GLOBS,
    SESSION_SCRIPTS,
    SHIM_DIR_NAME,
    SKILL_NAME,
    TabletopError,
    atomic_write_json,
    read_json,
    work_root,
)

SKILL_DIR = Path(__file__).resolve().parents[1]
NAME_RE = re.compile(r"^[a-z0-9-]+$")
PROFILE_RE = re.compile(r"^[A-Za-z0-9._-]+$")
SESSION_ENV_VAR = "ENABLE_CLAUDEAI_MCP_SERVERS"
NO_BYTECODE_VAR = "PYTHONDONTWRITEBYTECODE"
TOOLS = "Read,Grep,Glob,Write,Edit,Bash,Agent,AskUserQuestion,ToolSearch"


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise TabletopError(message)


def parse_args(argv: list) -> argparse.Namespace:
    p = _Parser(prog="tabletop")
    p.add_argument("key")
    p.add_argument("--project")
    p.add_argument("--snapshot")
    p.add_argument("--accounts")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--resume", choices=["ask", "yes", "no"], default="ask")
    args = p.parse_args(argv)
    if not KEY_RE.fullmatch(args.key):
        raise TabletopError(f"bad ticket key: {args.key}")
    if args.project is not None:
        if not NAME_RE.fullmatch(args.project):
            raise TabletopError(f"bad project name: {args.project}")
        if not (work_root() / "projects" / args.project).is_dir():
            raise TabletopError(f"project not found: {args.project}")
    if args.snapshot is not None and not Path(args.snapshot).is_file():
        raise TabletopError(f"snapshot file not found: {args.snapshot}")
    return args


def parse_accounts(spec: str | None) -> dict:
    accounts = {}
    for item in (spec or "").split(","):
        if not item:
            continue
        name, sep, profile = item.partition("=")
        if not sep or not NAME_RE.fullmatch(name) or not PROFILE_RE.fullmatch(profile):
            raise TabletopError(f"bad account spec: {item}")
        accounts[name] = profile
    return accounts


def pick_dir(base: Path, key: str, now: datetime, resume: str) -> tuple:
    dir = base / f"{key}-{now.strftime('%Y-%m-%d')}"
    if not dir.exists():
        return dir, False
    try:
        state = read_json(dir / "state.json", {}) or {}
    except (OSError, ValueError) as e:
        raise TabletopError(f"{dir}/state.json is unreadable: {e}")
    if not isinstance(state, dict):
        raise TabletopError(f"{dir}/state.json is not a JSON object")
    if state.get("status") == "in-progress":
        if resume == "ask":
            try:
                reply = input(f"{dir} is in progress. Resume it? [y/N] ")
            except EOFError:
                raise TabletopError(f"{dir} is in progress; pass --resume yes or no (no terminal to ask)")
            resume = "yes" if reply.strip().lower() in ("y", "yes") else "no"
        if resume == "yes":
            return dir, True
    fresh = base / f"{dir.name}-{now.strftime('%H%M')}"
    if fresh.exists():
        raise TabletopError(f"{fresh} already exists")
    return fresh, False


def _substitute(node, tokens: dict):
    if isinstance(node, str):
        for token, value in tokens.items():
            node = node.replace(token, value)
        return node
    if isinstance(node, list):
        return [_substitute(n, tokens) for n in node]
    if isinstance(node, dict):
        return {k: _substitute(v, tokens) for k, v in node.items()}
    return node


def render_settings(template: str, dir: Path, skill_real: Path, project_dir: Path | None) -> dict:
    settings = _substitute(json.loads(template), {"@DIR@": str(dir), "@SKILL@": str(skill_real)})
    perms = settings["permissions"]
    perms["allow"] += [f"Bash(python3 {skill_real}/scripts/{name}.py *)" for name in SESSION_SCRIPTS]
    perms["allow"] += [ATLASSIAN_PREFIX + tool for tool in ATLASSIAN_READ_TOOLS]
    perms["deny"] += [ATLASSIAN_PREFIX + tool for tool in ATLASSIAN_DENY_TOOLS]
    perms["deny"] += [f"Read({g})" for g in SECRET_GLOBS]
    perms["allow"].append(f"Agent({ENGINEER})")
    if project_dir is not None:
        perms["allow"] += [f"Read(/{project_dir}/**)", f"Edit(/{project_dir}/log.md)"]
    return settings


def restricted_flags(help_text: str) -> list:
    if re.search(r"(?<![\w-])--restricted(?![\w-])", help_text):
        return ["--restricted"]
    raise TabletopError("claude doesn't support --restricted; update Claude Code")


def read_dirs(project_dir: Path | None) -> list:
    candidates = [SKILL_DIR, Path("~/dev").expanduser(), Path("~/Documents/Work/wiki").expanduser()]
    if project_dir is not None:
        candidates.append(project_dir)
    return [str(c) for c in candidates if c.is_dir()]


def build_argv(claude: str, dir: Path, key: str, flags: list, project: str | None, snapshot: Path | None,
               add_dirs: list | None = None) -> list:
    control = dir / ".control"
    prompt = f"/{SKILL_NAME} {key} --dir {dir}"
    if project:
        prompt += f" --project {project}"
    if snapshot:
        prompt += f" --snapshot {snapshot}"
    return [
        claude, *flags,
        "--settings", str(control / "tabletop-settings.json"),
        "--tools", TOOLS,
        *[a for d in (add_dirs or []) for a in ("--add-dir", d)],
        "--plugin-dir", str(SKILL_DIR),
        "--plugin-dir", str(SKILL_DIR / SHIM_DIR_NAME),
        "--permission-mode", "dontAsk",
        prompt,
    ]


def check_shim(skill_dir: Path) -> None:
    shim = skill_dir / SHIM_DIR_NAME
    manifest = shim / ".claude-plugin" / "plugin.json"
    try:
        servers = json.loads(manifest.read_text()).get("mcpServers")
    except (OSError, ValueError, AttributeError):
        raise TabletopError(f"shim plugin manifest missing or unreadable: {manifest}")
    if not isinstance(servers, dict) or sorted(servers) != ["atlassian"]:
        raise TabletopError(f"shim plugin must define only the atlassian server: {manifest}")
    if os.path.lexists(shim / ".mcp.json"):
        raise TabletopError(f"shim plugin must not contain .mcp.json: {shim / '.mcp.json'}")


def _exec(runner, cmd: list, **kw):
    try:
        return runner(cmd, **kw)
    except FileNotFoundError:
        raise TabletopError(f"{cmd[0]} not found on PATH")


PROTECTED_NAMES = [".claude", ".mcp.json", "CLAUDE.md", "CLAUDE.local.md"]


def refuse_project_config(dir: Path) -> None:
    found = [n for n in PROTECTED_NAMES if os.path.lexists(dir / n)]
    if found:
        raise TabletopError(f"{dir} contains {', '.join(found)}; remove it before launching")


def lookup_accounts(accounts: dict, dry_run: bool, runner) -> dict:
    result = {}
    for name, profile in accounts.items():
        if dry_run:
            result[name] = {"profile": profile, "account_id": "dry-run", "arn": "dry-run"}
            continue
        cmd = ["aws", "sts", "get-caller-identity", "--profile", profile, "--output", "json"]
        proc = _exec(runner, cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            _exec(runner, ["aws", "sso", "login", "--profile", profile])
            proc = _exec(runner, cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            raise TabletopError(f"aws profile {profile} is not usable: {(proc.stderr or '').strip()}")
        try:
            ident = json.loads(proc.stdout)
            result[name] = {"profile": profile, "account_id": ident["Account"], "arn": ident["Arn"]}
        except (ValueError, KeyError, TypeError):
            raise TabletopError(f"unexpected aws output for profile {profile}")
    return result


def pinned_aws_files() -> dict:
    out = {}
    for field, var in (("config_file", "AWS_CONFIG_FILE"), ("shared_credentials_file", "AWS_SHARED_CREDENTIALS_FILE")):
        raw = os.environ.get(var)
        real = os.path.realpath(os.path.expanduser(raw)) if raw else None
        out[field] = real if real and os.path.isfile(real) else None
    return out


def prepare_dir(dir: Path, resume: bool, args, settings: dict, accounts: dict, now: datetime) -> Path | None:
    control = dir / ".control"
    control.mkdir(parents=True, exist_ok=True)
    if resume:
        os.chmod(control, 0o755)
    configs = {
        "tabletop-settings.json": settings,
        "accounts.json": {"accounts": accounts, "aws_files": pinned_aws_files()},
    }
    for name, obj in configs.items():
        atomic_write_json(control / name, obj)
    for name in ("audit.jsonl", "guard-audit.jsonl"):
        with open(control / name, "a"):
            pass
        os.chmod(control / name, 0o644)
    snapshot = None
    if args.snapshot:
        (dir / "tmp").mkdir(exist_ok=True)
        snapshot = dir / "tmp" / "snapshot-input.json"
        try:
            shutil.copyfile(args.snapshot, snapshot)
        except shutil.SameFileError:
            raise TabletopError("--snapshot must not be the dir's own snapshot-input.json")
    if not resume:
        atomic_write_json(dir / "state.json", {
            "status": "in-progress",
            "phase": "start",
            "created_at": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "key": args.key,
        })
    for name in configs:
        os.chmod(control / name, 0o444)
    os.chmod(control, 0o555)
    return snapshot


def main(argv: list, runner=subprocess.run, now: datetime | None = None) -> int:
    try:
        return _run(argv, runner, now or datetime.now().astimezone())
    except TabletopError as e:
        print(str(e), file=sys.stderr)
        return 2


def _run(argv: list, runner, now: datetime) -> int:
    args = parse_args(argv)
    check_shim(SKILL_DIR)
    accounts = parse_accounts(args.accounts)
    root = work_root()
    project_dir = root / "projects" / args.project if args.project else None
    base = (project_dir if project_dir else root) / "tabletops"
    dir, resume = pick_dir(base, args.key, now, args.resume)
    if resume and args.snapshot:
        raise TabletopError("--snapshot can't be used when resuming; it would overwrite the exercise input")
    if dir.exists():
        refuse_project_config(dir)
    resolved = lookup_accounts(accounts, args.dry_run, runner)
    claude = shutil.which("claude") or "claude"
    help_text = _exec(runner, [claude, "--help"], capture_output=True, text=True).stdout or ""
    flags = restricted_flags(help_text)
    dir.mkdir(parents=True, exist_ok=True)
    dir = dir.resolve()
    settings = render_settings((SKILL_DIR / "templates" / "tabletop-settings.json").read_text(), dir,
                               SKILL_DIR, project_dir.resolve() if project_dir else None)
    snapshot = prepare_dir(dir, resume, args, settings, resolved, now)
    cmd = build_argv(claude, dir, args.key, flags, args.project, snapshot,
                     read_dirs(project_dir.resolve() if project_dir else None))
    if args.dry_run:
        print(f"{SESSION_ENV_VAR}=false {NO_BYTECODE_VAR}=1 {SESSION_DIR_VAR}={shlex.quote(str(dir))} "
              + " ".join(shlex.quote(c) for c in cmd))
        return 0
    session = _exec(runner, cmd, cwd=dir, env={**os.environ, SESSION_ENV_VAR: "false", NO_BYTECODE_VAR: "1",
                                               SESSION_DIR_VAR: str(dir)})
    verify = _exec(runner, [sys.executable, str(SKILL_DIR / "scripts" / "verify_audit.py"), str(dir), "--stamp"],
                   capture_output=True, text=True)
    if verify.stdout:
        print(verify.stdout.strip())
    if verify.returncode != 0:
        print(verify.stderr.strip(), file=sys.stderr)
    if session.returncode != 0:
        print(f"session exited with code {session.returncode}", file=sys.stderr)
        return session.returncode
    return verify.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
