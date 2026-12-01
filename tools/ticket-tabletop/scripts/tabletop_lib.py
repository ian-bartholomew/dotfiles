from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

SKILL_NAME = "ticket-tabletop:ticket-tabletop"
ENGINEER = "ticket-tabletop:tabletop-engineer"
ATLASSIAN_READ_TOOLS = ["getJiraIssue", "searchJiraIssuesUsingJql"]
ATLASSIAN_PREFIX = "mcp__plugin_fbg-core_atlassian__"
ATLASSIAN_SITE = "betfanatics.atlassian.net"
ATLASSIAN_DENY_TOOLS = [
    "execute*",
    "createJiraIssue",
    "editJiraIssue",
    "transitionJiraIssue",
    "addOrEditJiraIssueComment",
    "createConfluenceContent",
    "updateConfluenceContent",
    "addGraphContext",
]
SHIM_DIR_NAME = "fbg-core-shim"
SESSION_SCRIPTS = [
    "build_graph",
    "validate_catalog",
    "ingest_llm",
    "make_brief",
    "apply_result",
    "reconcile",
    "schedule",
    "render_report",
    "build_baseline",
    "aws_readonly",
]

ZERO_HASH = "0" * 64


class TabletopError(Exception):
    pass


def cli_main(fn) -> None:
    try:
        fn(sys.argv[1:])
    except TabletopError as e:
        print(str(e), file=sys.stderr)
        sys.exit(2)


def work_root() -> Path:
    env = os.environ.get("TABLETOP_WORK_ROOT")
    return Path(env) if env else Path.home() / "Documents" / "Work"


def default_bases() -> list:
    root = work_root()
    bases = [root / "tabletops"]
    bases.extend(sorted(p for p in (root / "projects").glob("*/tabletops")))
    return bases


def resolve_dir(path: str, bases: list | None = None) -> Path:
    real = Path(os.path.realpath(path))
    for base in bases if bases is not None else default_bases():
        real_base = Path(os.path.realpath(base))
        if real != real_base and real_base in real.parents:
            return real
    raise TabletopError(f"{path} does not resolve inside an allowed tabletops directory")


def atomic_write_json(path: Path, obj) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, sort_keys=True, indent=2) + "\n")
    os.replace(tmp, path)


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


def load_state(dir: Path) -> dict:
    state = read_json(Path(dir) / "state.json")
    if state is None:
        raise TabletopError(f"{dir}/state.json is missing")
    return state


def commit_state(dir: Path, state: dict, phase: str | None = None) -> None:
    if phase is not None:
        state["phase"] = phase
    atomic_write_json(Path(dir) / "state.json", state)


def _dump(record: dict) -> str:
    return json.dumps(record, sort_keys=True, separators=(",", ":"))


def _hash(line: str) -> str:
    return hashlib.sha256(line.encode()).hexdigest()


def _append_locked(path: Path, build) -> dict:
    """Append one chained line; build(last_record_or_None) returns the record sans prev."""
    path = Path(path)
    with open(path, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            f.seek(0)
            lines = [ln for ln in f.read().split("\n") if ln]
            last = json.loads(lines[-1]) if lines else None
            record = build(last)
            record["prev"] = _hash(lines[-1]) if lines else ZERO_HASH
            f.seek(0, os.SEEK_END)
            f.write(_dump(record) + "\n")
            f.flush()
            os.fsync(f.fileno())
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
    return record


def chain_append(path: Path, record: dict) -> dict:
    return _append_locked(path, lambda _last: dict(record))


def chain_verify(path: Path) -> tuple:
    path = Path(path)
    if not path.exists():
        return True, None
    prev = ZERO_HASH
    for n, line in enumerate((ln for ln in path.read_text().split("\n") if ln), start=1):
        try:
            rec = json.loads(line)
        except ValueError:
            return False, n
        if rec.get("prev") != prev:
            return False, n
        prev = _hash(line)
    return True, None


class Ledger:
    def __init__(self, path: Path, run: str):
        self.path = Path(path)
        self.run = run

    def append(self, **fields) -> int:
        def build(last):
            rec = dict(fields)
            rec["seq"] = (last["seq"] if last else 0) + 1
            rec["ts"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            rec["run"] = self.run
            return rec

        return _append_locked(self.path, build)["seq"]

    def entries(self, committed: set | None = None) -> list:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text().split("\n"):
            if not line:
                continue
            rec = json.loads(line)
            apply_id = rec.get("apply_id")
            if committed is None or apply_id is None or apply_id in committed:
                out.append(rec)
        return out
