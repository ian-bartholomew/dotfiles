from __future__ import annotations

import collections
import json
import os
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from tabletop_lib import ATLASSIAN_PREFIX, ATLASSIAN_READ_TOOLS, chain_verify, cli_main, resolve_dir, TabletopError

PLACEHOLDER = "Audit: pending verification"
PRIOR_STAMP = re.compile(r"^Audit: (verified|AUDIT INVALID \(.*\))$")
READ_MCP = {ATLASSIAN_PREFIX + t for t in ATLASSIAN_READ_TOOLS}
SESSION_WRITE_DIRS = ("tmp", os.path.join("runs", "default", "results"))


def _under(path: str, root: str) -> bool:
    path, root = path.casefold(), root.casefold()
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _log_exemption(dir: Path):
    if dir.parent.name != "tabletops":
        return None
    project = dir.parent.parent
    work = os.environ.get("TABLETOP_WORK_ROOT")
    base = Path(work) if work else Path.home() / "Documents" / "Work"
    projects = Path(os.path.realpath(base / "projects"))
    if project.parent != projects:
        return None
    return str(project / "log.md")


def _is_mutation(rec: dict, dir: str, log_md) -> bool:
    tool = rec["tool"]
    if tool in ("Write", "Edit"):
        raw = rec.get("path")
        if not isinstance(raw, str) or not os.path.isabs(raw):
            return True
        real = os.path.realpath(raw)
        if any(_under(real, os.path.join(dir, d)) for d in SESSION_WRITE_DIRS):
            return False
        return not (tool == "Edit" and log_md is not None and real.casefold() == log_md.casefold())
    if tool.startswith("mcp__"):
        return tool not in READ_MCP
    return False


def _records(path: Path, errors: list) -> list:
    out = []
    for n, line in enumerate((ln for ln in path.read_text().split("\n") if ln), start=1):
        try:
            rec = json.loads(line)
        except ValueError:
            rec = None
        if not isinstance(rec, dict):
            errors.append(f"{path.name} line {n} is not a JSON object")
        else:
            out.append(rec)
    return out


def _safe_chain(path: Path) -> tuple:
    try:
        return chain_verify(path)
    except (AttributeError, TypeError):
        return False, 0


def _ledger_check(path: Path) -> list:
    expected = 1
    for line in (ln for ln in path.read_text().split("\n") if ln):
        try:
            seq = json.loads(line).get("seq")
        except (ValueError, AttributeError):
            return [False, "malformed line"]
        if seq != expected:
            return [False, f"expected seq {expected}, found {seq}"]
        expected += 1
    return [True, None]


def _tool_counts(records: list, errors: list, label: str, allow_only: bool) -> collections.Counter:
    counts = collections.Counter()
    for rec in records:
        tool = rec.get("tool")
        if not isinstance(tool, str):
            errors.append(f"{label} record has a non-string tool")
        elif (not allow_only or rec.get("decision") == "allow") and (
                tool in ("Write", "Edit") or tool.startswith("mcp__")):
            counts[tool] += 1
    return counts


def verify(dir: Path) -> dict:
    dir = Path(dir)
    control = dir / ".control"
    errors = []
    chains = {}
    empty_audit = None
    for name in ("audit", "guard-audit"):
        path = control / f"{name}.jsonl"
        if not path.exists() or path.stat().st_size == 0:
            chains[name] = [False, 0]
            continue
        chains[name] = list(_safe_chain(path))
    audit_path = control / "audit.jsonl"
    if audit_path.exists() and audit_path.stat().st_size == 0 and chains["guard-audit"][0]:
        guard_allows = sum(1 for r in _records(control / "guard-audit.jsonl", []) if r.get("decision") == "allow")
        if guard_allows == 0:
            chains["audit"] = [True, 0]
        else:
            empty_audit = f"audit.jsonl empty but guard allowed {guard_allows} calls"

    ledgers = {}
    for path in sorted([dir / "setup-ledger.jsonl", *dir.glob("runs/*/ledger.jsonl")]):
        if not path.exists():
            continue
        rel = str(path.relative_to(dir))
        ok, bad = _safe_chain(path)
        ledgers[rel] = _ledger_check(path) if ok else [False, f"chain broken at line {bad}"]

    mutations = 0
    if chains["guard-audit"][0] and chains["audit"][0] and empty_audit is None:
        guard = _records(control / "guard-audit.jsonl", errors)
        audit = _records(control / "audit.jsonl", errors)
        real_dir = os.path.realpath(dir)
        log_md = _log_exemption(Path(real_dir))
        for rec in guard:
            if (isinstance(rec.get("tool"), str) and rec.get("decision") == "allow"
                    and _is_mutation(rec, real_dir, log_md)):
                mutations += 1
        allowed = _tool_counts(guard, errors, "guard-audit", True)
        ran = _tool_counts(audit, errors, "audit", False)
        for tool, n in sorted(ran.items()):
            if n > allowed[tool]:
                errors.append(f"audit shows {n} {tool} call(s) but the guard allowed {allowed[tool]}")

    ok = (empty_audit is None and all(c[0] for c in chains.values()) and all(v[0] for v in ledgers.values())
          and not errors and mutations == 0)
    return {"ok": ok, "empty_audit": empty_audit, "chains": chains, "ledgers": ledgers, "mutations_allowed": mutations,
            "errors": errors}


def failure_reason(result: dict) -> str:
    if result.get("empty_audit"):
        return result["empty_audit"]
    for name, (ok, bad) in result["chains"].items():
        if not ok:
            return f"{name} log missing or empty" if bad == 0 else f"{name} chain broken at line {bad}"
    for rel, (ok, detail) in result["ledgers"].items():
        if not ok:
            return f"ledger {rel}: {detail}"
    if result["errors"]:
        return result["errors"][0]
    return f"{result['mutations_allowed']} mutating call(s) were allowed"


def stamp_report(report: Path, line: str) -> str | None:
    """Stamp the one audit line. Any other count means the report was tampered with: drop every audit line and
    put an INVALID line first, which a later stamp can't overwrite. Returns that problem, or None."""
    if not report.exists():
        raise TabletopError(f"{report} is missing")
    lines = report.read_text().split("\n")
    hits = [i for i, ln in enumerate(lines) if ln == PLACEHOLDER or PRIOR_STAMP.match(ln)]
    if len(hits) != 1:
        problem = f"report has {len(hits)} audit lines"
        kept = [ln for i, ln in enumerate(lines) if i not in hits]
        report.write_text("\n".join([f"Audit: INVALID ({problem})"] + kept))
        return problem
    lines[hits[0]] = line
    report.write_text("\n".join(lines))
    return None


def main(argv: list) -> None:
    stamp = "--stamp" in argv
    args = [a for a in argv if a != "--stamp"]
    if len(args) != 1:
        raise TabletopError("usage: verify_audit.py <dir> [--stamp]")
    dir = resolve_dir(args[0])
    result = verify(dir)
    ok = result["ok"]
    reason = None if ok else failure_reason(result)
    report = dir / "report.md"
    missing = stamp and not report.exists()
    if stamp and not missing:
        problem = stamp_report(report, "Audit: verified" if ok else f"Audit: AUDIT INVALID ({reason})")
        if problem:
            ok, reason = False, reason or problem
    print("audit: PASS" if ok else f"audit: FAIL {reason}", flush=True)
    if missing:
        print(f"tabletop: {report} is missing, nothing stamped", file=sys.stderr)
    # A missing report never hides a FAIL; a PASS with no report to stamp still isn't a clean run.
    sys.exit(1 if not ok else 2 if missing else 0)


if __name__ == "__main__":
    cli_main(main)
