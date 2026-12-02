from __future__ import annotations

import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from tabletop_lib import (KEY_RE, Ledger, TabletopError, atomic_write_json, cli_main, extract_ac, load_kinds,
                          load_state, read_json, resolve_dir)
from world import base_versions, visible

SKILL = Path(__file__).resolve().parent.parent
BRIEF_VERSION = 1
MAX_TOOL_CALLS = 25
DOD_CHECKLIST = ["access", "secrets provisioning", "runbook", "monitoring", "rollout", "data migration",
                 "cross-team approval"]


def _need(dir: Path, name: str):
    data = read_json(dir / name)
    if data is None:
        raise TabletopError(f"{dir}/{name} is missing")
    return data


def _repo_hints(dir: Path, catalog: dict, key: str) -> list:
    mine = {cid for cid, e in catalog.items() if key in e.get("mentioned_by", [])}
    paths = set()
    for rec in Ledger(dir / "setup-ledger.jsonl", "setup").entries():
        if rec.get("action") == "exists" and rec.get("catalog_id") in mine and rec.get("note"):
            paths.add(rec["note"].rpartition(":")[0])
    return sorted(paths)


def make_brief(dir: Path, key: str) -> dict:
    graph = _need(dir, "graph.json")
    if key not in graph["nodes"]:
        raise TabletopError(f"{key} is not a simulated ticket in graph.json")
    issues = _need(dir, "snapshot.json")["issues"]
    catalog = _need(dir, "catalog.json")["entries"]
    baseline = _need(dir, "baseline.json")
    external = read_json(dir / "external.json", {"outputs": []})
    state = load_state(dir)
    kinds = load_kinds(SKILL)
    base = base_versions(state, baseline, external, kinds, catalog)
    issue = issues[key]

    def sub(k):
        i = issues.get(k, {})
        return {"key": k, "summary": i.get("summary"), "description": i.get("description")}

    return {
        "brief_version": BRIEF_VERSION,
        "ticket": {"key": key, "summary": issue.get("summary"), "description": issue.get("description"),
                   "points": issue.get("points"), "ac": extract_ac(issue.get("description")),
                   "subtasks": [sub(k) for k in graph["units"][key]["subtasks"]]},
        "catalog": catalog,
        "visible": {cid: visible(state, graph, base, key, cid) for cid in sorted(catalog)},
        "kinds": list(kinds),
        "dod_checklist": list(DOD_CHECKLIST),
        "repo_hints": _repo_hints(dir, catalog, key),
        "max_tool_calls": MAX_TOOL_CALLS,
    }


def main(argv: list) -> None:
    if len(argv) != 2:
        raise TabletopError("usage: make_brief.py <dir> <KEY>")
    dir = resolve_dir(argv[0])
    key = argv[1]
    if not KEY_RE.fullmatch(key):
        raise TabletopError(f"bad ticket key: {key!r}")
    brief = make_brief(dir, key)
    out = dir / "runs" / "default" / "briefs"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{key}.json"
    if Path(os.path.realpath(path)).parent != Path(os.path.realpath(out)):
        raise TabletopError(f"brief path escapes {out}")
    atomic_write_json(path, brief)
    print(path)


if __name__ == "__main__":
    cli_main(main)
