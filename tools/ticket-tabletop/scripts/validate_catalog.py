from __future__ import annotations

import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from tabletop_lib import (Ledger, TabletopError, _split_key, atomic_write_json, cli_main, commit_state, is_secret_path,
                          load_kinds, load_state, normalize_key, read_json, resolve_dir)

SKILL = Path(__file__).resolve().parent.parent


def verify_declaration(evidence: str, key: str, dev_root: Path) -> tuple:
    path, sep, line_no = evidence.rpartition(":")
    if not sep or not path or not (line_no.isascii() and line_no.isdigit()) or int(line_no) < 1:
        return False, "evidence must look like repo/path:line"
    rel = Path(path)
    if rel.is_absolute() or ".." in rel.parts:
        return False, "evidence path must be relative and stay under dev root"
    root = Path(os.path.realpath(dev_root))
    target = Path(os.path.realpath(root / rel))
    if target != root and root not in target.parents:
        return False, "evidence resolves outside dev root"
    if is_secret_path([path, root / rel, target]):
        return False, "evidence file can't be checked"
    if not target.is_file():
        return False, "evidence is not a file"
    lines = target.read_text(errors="replace").splitlines()
    if int(line_no) > len(lines):
        return False, f"file has only {len(lines)} lines"
    account, region, _scope, _kind, name = _split_key(key)
    names = {name, name.replace("${env}", account).replace("${region}", region)}
    text = lines[int(line_no) - 1].lower()
    if not any(n.lower() in text for n in names):
        return False, f"line {line_no} does not contain {name!r}"
    return True, "ok"


def _shape_errors(runs: list) -> list:
    errors = []
    for n, run in enumerate(runs, start=1):
        if not isinstance(run, dict) or not isinstance(run.get("run"), int) or isinstance(run.get("run"), bool) \
                or not isinstance(run.get("entries"), list):
            errors.append(f"run file {n}: want an object with integer run and list entries")
            continue
        for i, e in enumerate(run["entries"]):
            where = f"run {run['run']} entry {i}"
            if not isinstance(e, dict):
                errors.append(f"{where}: must be an object")
                continue
            for field in ("kind", "key"):
                if not isinstance(e.get(field), str):
                    errors.append(f"{where}: {field} must be a string")
            mb = e.get("mentioned_by")
            if not isinstance(mb, list) or not all(isinstance(t, str) for t in mb):
                errors.append(f"{where}: mentioned_by must be a list of strings")
            desc = e.get("description")
            if desc is not None and not isinstance(desc, str):
                errors.append(f"{where}: description must be a string")
            declared = e.get("declared")
            if declared is not None and not (isinstance(declared, dict)
                                             and isinstance(declared.get("evidence"), str)):
                errors.append(f"{where}: declared must be null or an object with string evidence")
    return errors


def _check_runs(runs: list, snapshot: dict, kinds) -> list:
    errors, issues = [], snapshot["issues"]
    for run in runs:
        for e in run["entries"]:
            where = f"run {run['run']} {e.get('key')!r}"
            if e.get("kind") not in kinds:
                errors.append(f"{where}: unknown kind {e.get('kind')!r}")
            try:
                normalized = normalize_key(e["key"], kinds)
                if e.get("kind") in kinds and normalized.split("/", 4)[3] != e["kind"]:
                    errors.append(f"{where}: kind {e['kind']!r} does not match the key")
            except TabletopError as err:
                errors.append(f"{where}: {err}")
            if not e.get("mentioned_by"):
                errors.append(f"{where}: empty mentioned_by")
            for t in e.get("mentioned_by") or []:
                if t not in issues:
                    errors.append(f"{where}: mentioned_by {t} not in snapshot")
    return errors


def _collapse(runs: list, kinds) -> dict:
    """key -> {kind, description, mentioned_by, runs, declared, per_run: {run: [ticket]}}"""
    merged: dict = {}
    for run in sorted(runs, key=lambda r: (r["run"], r.get("epic", ""))):
        for e in run["entries"]:
            key = normalize_key(e["key"], kinds)
            m = merged.setdefault(key, {"kind": e["kind"], "descriptions": {}, "mentioned_by": set(),
                                        "runs": set(), "declared": []})
            m["runs"].add(run["run"])
            m["mentioned_by"].update(e["mentioned_by"])
            if e.get("description"):
                m["descriptions"].setdefault(run["run"], e["description"])
            ev = (e.get("declared") or {}).get("evidence")
            if ev and ev not in m["declared"]:
                m["declared"].append(ev)
    return merged


def merge(runs: list, snapshot: dict, kinds) -> tuple:
    errors = _shape_errors(runs) or _check_runs(runs, snapshot, kinds)
    if errors:
        raise TabletopError("catalog rejected, nothing written:\n" + "\n".join(f"  {e}" for e in errors))
    merged = _collapse(runs, kinds)
    entries, ids = {}, {}
    for n, key in enumerate(sorted(merged), start=1):
        cid, m = f"C-{n:03d}", merged[key]
        ids[key] = cid
        desc = m["descriptions"]
        entries[cid] = {"kind": m["kind"], "key": key,
                        "description": desc[min(desc)] if desc else "",
                        "mentioned_by": sorted(m["mentioned_by"]), "origin": "catalog-pass",
                        "seen_in_runs": sorted(m["runs"])}
    single = [cid for cid, e in entries.items() if len(e["seen_in_runs"]) < 2]

    per: dict = {}
    for run in runs:
        if run["run"] not in (1, 2):
            continue
        for e in run["entries"]:
            key = normalize_key(e["key"], kinds)
            for t in e["mentioned_by"]:
                slot = per.setdefault((t, e["kind"]), {1: set(), 2: set()})
                slot[run["run"]].add(key)
    split_merge = [{"ticket": t, "kind": k, "run1": sorted(v[1]), "run2": sorted(v[2])}
                   for (t, k), v in sorted(per.items()) if len(v[1]) != len(v[2])]
    diff = {"single_run": single, "split_merge": split_merge, "bad_declarations": []}
    declarations = {ids[k]: m["declared"] for k, m in merged.items() if m["declared"]}
    catalog = {"entries": entries}
    return catalog, dict(diff, declarations=declarations)


def main(argv: list, dev_root: Path | None = None) -> None:
    if len(argv) != 1:
        raise TabletopError("usage: validate_catalog.py <dir>")
    dev_root = Path("~/dev").expanduser() if dev_root is None else Path(dev_root)
    dir = resolve_dir(argv[0])
    snapshot = read_json(dir / "snapshot.json")
    if snapshot is None:
        raise TabletopError(f"{dir}/snapshot.json is missing")
    files = sorted((dir / "catalog-runs").glob("*.json"))
    if not files:
        raise TabletopError(f"no catalog runs under {dir}/catalog-runs")
    catalog, diff = merge([read_json(f) for f in files], snapshot, load_kinds(SKILL))
    declarations = diff.pop("declarations")
    state = load_state(dir)
    versions = state.setdefault("versions", {})
    checked = []
    for cid, evidences in sorted(declarations.items()):
        for ev in evidences:
            ok, reason = verify_declaration(ev, catalog["entries"][cid]["key"], dev_root)
            checked.append((cid, ev, ok, reason))
    ledger = Ledger(dir / "setup-ledger.jsonl", "setup")
    for cid, ev, ok, reason in checked:
        if not ok:
            ledger.append(actor="orchestrator", action="exists-rejected", catalog_id=cid, result="rejected",
                          note=f"{ev}: {reason}")
            diff["bad_declarations"].append({"catalog_id": cid, "evidence": ev, "reason": reason})
            continue
        seq = ledger.append(actor="orchestrator", action="exists", catalog_id=cid, result="ok", note=ev)
        if not any(v.get("source") == "declared-in-code" for v in versions.get(cid, [])):
            versions.setdefault(cid, []).append({"version": 1, "attrs": {}, "producer": None,
                                                 "source": "declared-in-code",
                                                 "evidence": {"run": "setup", "seq": seq}})
    atomic_write_json(dir / "catalog.json", catalog)
    atomic_write_json(dir / "catalog-diff.json", diff)
    commit_state(dir, state)
    print(dir / "catalog.json")


if __name__ == "__main__":
    cli_main(main)
