from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from tabletop_lib import ATLASSIAN_READ_TOOLS, chain_verify, cli_main, resolve_dir, TabletopError

PLACEHOLDER = "Audit: pending verification"
READ_MCP = {"mcp__atlassian__" + t for t in ATLASSIAN_READ_TOOLS}


def _under(path: str, root: str) -> bool:
    path, root = path.casefold(), root.casefold()
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _log_exemption(dir: Path):
    if dir.parent.name != "tabletops":
        return None
    project = dir.parent.parent
    projects = Path(os.path.realpath(Path.home() / "Documents" / "Work" / "projects"))
    work = os.environ.get("TABLETOP_WORK_ROOT")
    if work:
        projects = Path(os.path.realpath(Path(work) / "projects"))
    if not _under(str(project), str(projects)):
        return None
    return str(project / "log.md")


def _is_mutation(rec: dict, dir: str, log_md) -> bool:
    tool = rec.get("tool", "")
    if tool in ("Write", "Edit"):
        raw = rec.get("path")
        if not isinstance(raw, str) or not os.path.isabs(raw):
            return True
        real = os.path.realpath(raw)
        if _under(real, dir):
            return False
        return not (log_md is not None and real.casefold() == log_md.casefold())
    if tool.startswith("mcp__"):
        return tool not in READ_MCP
    return False


def _ledger_check(path: Path) -> list:
    expected = 1
    for line in (ln for ln in path.read_text().split("\n") if ln):
        try:
            seq = json.loads(line).get("seq")
        except ValueError:
            return [False, "unparseable line"]
        if seq != expected:
            return [False, f"expected seq {expected}, found {seq}"]
        expected += 1
    return [True, None]


def verify(dir: Path) -> dict:
    dir = Path(dir)
    control = dir / ".control"
    chains = {}
    for name in ("audit", "guard-audit"):
        ok, bad = chain_verify(control / f"{name}.jsonl")
        chains[name] = [ok, bad]

    ledgers = {}
    ledger_paths = sorted([dir / "setup-ledger.jsonl", *dir.glob("runs/*/ledger.jsonl")])
    for path in ledger_paths:
        if not path.exists():
            continue
        rel = str(path.relative_to(dir))
        ok, bad = chain_verify(path)
        ledgers[rel] = _ledger_check(path) if ok else [False, f"chain broken at line {bad}"]

    mutations = 0
    guard = control / "guard-audit.jsonl"
    if chains["guard-audit"][0] and guard.exists():
        real_dir = os.path.realpath(dir)
        log_md = _log_exemption(Path(real_dir))
        for line in (ln for ln in guard.read_text().split("\n") if ln):
            rec = json.loads(line)
            if rec.get("decision") == "allow" and _is_mutation(rec, real_dir, log_md):
                mutations += 1

    ok = (all(c[0] for c in chains.values()) and all(v[0] for v in ledgers.values())
          and mutations == 0)
    return {"ok": ok, "chains": chains, "ledgers": ledgers, "mutations_allowed": mutations}


def failure_reason(result: dict) -> str:
    for name, (ok, bad) in result["chains"].items():
        if not ok:
            return f"{name} chain broken at line {bad}"
    for rel, (ok, detail) in result["ledgers"].items():
        if not ok:
            return f"ledger {rel}: {detail}"
    return f"{result['mutations_allowed']} mutating call(s) were allowed"


def main(argv: list) -> None:
    stamp = "--stamp" in argv
    args = [a for a in argv if a != "--stamp"]
    if len(args) != 1:
        raise TabletopError("usage: verify_audit.py <dir> [--stamp]")
    dir = resolve_dir(args[0])
    result = verify(dir)
    reason = None if result["ok"] else failure_reason(result)
    print("audit: PASS" if result["ok"] else f"audit: FAIL {reason}")
    if stamp:
        report = dir / "report.md"
        if report.exists():
            line = "Audit: verified" if result["ok"] else f"Audit: AUDIT INVALID ({reason})"
            report.write_text(report.read_text().replace(PLACEHOLDER, line))
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    cli_main(main)
