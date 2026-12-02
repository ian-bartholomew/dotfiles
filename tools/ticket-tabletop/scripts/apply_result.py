from __future__ import annotations

import json
import math
import sys
import uuid
from pathlib import Path

sys.dont_write_bytecode = True

from tabletop_lib import (Ledger, TabletopError, atomic_write_json, cli_main, load_kinds, load_severity, load_state,
                          make_finding, normalize_key, read_json, require_inside, resolve_dir)
from validate_catalog import verify_declaration
from world import base_versions, visible

SKILL = Path(__file__).resolve().parent.parent
RUN = "default"
ACTIONS = ("create", "modify", "use", "exists")
AC_STATUSES = ("met", "unmet", "unverifiable")
STEP_KINDS = ("gap", "incorrect")
MAX_ESTIMATE = 1000
NOTE_MAX = 300
USAGE = "usage: apply_result.py <dir> <KEY> (<results.json> | --sim-failed <reason>)"


def _need(dir: Path, name: str):
    data = read_json(dir / name)
    if data is None:
        raise TabletopError(f"{dir}/{name} is missing")
    return data


def _ref_errors(item: dict, where: str, known: set, kinds) -> list:
    ne = item.get("new_entry")
    if ne is None:
        cid = item.get("catalog_id")
        return [] if isinstance(cid, str) and cid in known else [f"{where}: unknown catalog_id {cid!r}"]
    if not isinstance(ne, dict):
        return [f"{where}: new_entry must be an object or null"]
    errors = []
    if not isinstance(ne.get("kind"), str) or ne["kind"] not in kinds:
        errors.append(f"{where}: new_entry kind {ne.get('kind')!r} is not in kinds.txt")
    if not isinstance(ne.get("key"), str):
        errors.append(f"{where}: new_entry key must be a string")
    elif not errors:
        try:
            if normalize_key(ne["key"], kinds).split("/", 4)[3] != ne["kind"]:
                errors.append(f"{where}: new_entry kind {ne['kind']!r} does not match its key")
        except TabletopError as e:
            errors.append(f"{where}: {e}")
    if ne.get("description") is not None and not isinstance(ne.get("description"), str):
        errors.append(f"{where}: new_entry description must be a string")
    return errors


def _items(result: dict, field: str, errors: list) -> list:
    out = []
    for i, item in enumerate(result.get(field) or []):
        if isinstance(item, dict):
            out.append((f"{field}[{i}]", item))
        else:
            errors.append(f"{field}[{i}]: must be an object")
    return out


def validate(result, key: str, graph: dict, known: set, kinds) -> None:
    if not isinstance(result, dict):
        raise TabletopError("result rejected: want a JSON object")
    errors = []
    if result.get("ticket") != key:
        errors.append(f"ticket is {result.get('ticket')!r}, want {key}")
    if key not in graph["nodes"]:
        errors.append(f"{key} is not a simulated ticket in graph.json")
    for field in ("actions", "ac_results", "step_issues", "needs"):
        if result.get(field) is not None and not isinstance(result[field], list):
            errors.append(f"{field} must be a list")
    if not errors:
        for where, a in _items(result, "actions", errors):
            if not isinstance(a.get("action"), str) or a["action"] not in ACTIONS:
                errors.append(f"{where}: action {a.get('action')!r} is not one of {', '.join(ACTIONS)}")
            errors += _ref_errors(a, where, known, kinds)
            if a.get("attrs") is not None and not isinstance(a["attrs"], dict):
                errors.append(f"{where}: attrs must be an object")
            ev = a.get("evidence")
            if a.get("action") == "exists" and not (isinstance(ev, str) and ev.strip()):
                errors.append(f"{where}: exists needs repo/path:line evidence")
        for where, n in _items(result, "needs", errors):
            errors += _ref_errors(n, where, known, kinds)
            if n.get("required_attrs") is not None and not isinstance(n["required_attrs"], dict):
                errors.append(f"{where}: required_attrs must be an object")
        for where, ac in _items(result, "ac_results", errors):
            if not isinstance(ac.get("status"), str) or ac["status"] not in AC_STATUSES:
                errors.append(f"{where}: status {ac.get('status')!r} is not one of {', '.join(AC_STATUSES)}")
        for where, s in _items(result, "step_issues", errors):
            if not isinstance(s.get("kind"), str) or s["kind"] not in STEP_KINDS:
                errors.append(f"{where}: kind {s.get('kind')!r} is not gap or incorrect")
        est = result.get("estimate_points")
        if est is not None and (isinstance(est, bool) or not isinstance(est, (int, float))
                                or (isinstance(est, float) and not math.isfinite(est))
                                or not 0 <= est <= MAX_ESTIMATE):
            errors.append(f"estimate_points must be a number from 0 to {MAX_ESTIMATE}, or null")
    if errors:
        raise TabletopError("result rejected, nothing written:\n" + "\n".join(f"  {e}" for e in errors))


def _assign_new_entries(result: dict, key: str, catalog: dict, entries: dict, kinds) -> None:
    """Point every new_entry citation at the catalog C-id for its key, else at one E-id per normalized key."""
    by_key = {e["key"]: eid for eid, e in entries.items()}
    by_key.update({e["key"]: cid for cid, e in catalog.items()})
    for item in (result.get("actions") or []) + (result.get("needs") or []):
        ne = item.get("new_entry")
        if ne is None:
            continue
        norm = normalize_key(ne["key"], kinds)
        if norm not in by_key:
            n = max((int(eid[2:]) for eid in entries), default=0) + 1
            by_key[norm] = f"E-{n:03d}"
            entries[by_key[norm]] = {"kind": ne["kind"], "key": norm, "description": ne.get("description") or "",
                                     "ticket": key}
        item["catalog_id"] = by_key[norm]


def _merged_attrs(seen: list) -> dict:
    out: dict = {}
    for v in sorted(seen, key=lambda v: v["producer"] or ""):
        out.update(v["attrs"])
    return out


def _satisfied(seen: list, required: dict) -> bool:
    if not seen:
        return False
    attrs = _merged_attrs(seen)
    return all(k in attrs and attrs[k] == v for k, v in required.items())


def _new_apply_id(key: str) -> str:
    return f"apply-{key}-{uuid.uuid4().hex[:8]}"


def _ledger(dir: Path) -> Ledger:
    path = dir / "runs" / RUN / "ledger.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    return Ledger(path, RUN)


def _finding(category, rule, key, detail, subject, table, producer=None, evidence=()) -> dict:
    f = make_finding(category, rule, [key], detail, subject=subject, producer=producer, evidence=evidence,
                     table=table)
    f["origin"] = "apply"
    return f


def apply(dir: Path, key: str, result: dict, dev_root: Path) -> str:
    dir = Path(dir)
    state = load_state(dir)
    if key in state.get("applied", {}):
        return "skipped"
    graph = _need(dir, "graph.json")
    catalog = _need(dir, "catalog.json")["entries"]
    baseline = _need(dir, "baseline.json")
    external = read_json(dir / "external.json", {"outputs": []})
    kinds, table = load_kinds(SKILL), load_severity(SKILL)
    entries = state.setdefault("new_entries", {})
    validate(result, key, graph, set(catalog) | set(entries), kinds)

    result = json.loads(json.dumps(result))
    _assign_new_entries(result, key, catalog, entries, kinds)
    versions = state.setdefault("versions", {})
    apply_id = _new_apply_id(key)
    ledger = _ledger(dir)

    def log(action, catalog_id, version, outcome, note=None) -> int:
        return ledger.append(actor="engineer", ticket=key, apply_id=apply_id, action=action, catalog_id=catalog_id,
                             version=version, result=outcome, note=note)

    def base() -> dict:
        return base_versions(state, baseline, external, kinds, catalog)

    def frontier(cid: str) -> list:
        return visible(state, graph, base(), key, cid)

    def next_version(cid: str) -> int:
        return max((v["version"] for v in versions.get(cid, [])), default=0) + 1

    def entry_key(cid: str) -> str:
        return (catalog.get(cid) or entries[cid])["key"]

    findings, writes, uses, implicit, collided = [], [], [], [], set()
    for a in result.get("actions") or []:
        act, cid, step = a["action"], a["catalog_id"], a.get("step")
        attrs = a.get("attrs") or {}
        seen = []
        if act in ("use", "modify"):
            seen = frontier(cid)
            if len(seen) > 1 and cid not in collided:
                collided.add(cid)
                state.setdefault("collisions", []).append(
                    {"ticket": key, "catalog_id": cid, "producers": sorted(v["producer"] for v in seen)})
            if not seen:
                log("use-not-visible", cid, None, "unmet", f"step {step} {act}: nothing visible")
                if cid not in [c for c, _ in implicit]:
                    implicit.append((cid, f"step {step} {act}s {cid} but no version of it is visible"))
            elif act == "use":
                log("use", cid, max(v["version"] for v in seen), "ok",
                    "visible from " + ", ".join(v["producer"] or v["source"] for v in seen))
            if act == "use":
                uses.append(cid)
        if act in ("create", "modify"):
            v = {"version": next_version(cid), "attrs": {**_merged_attrs(seen), **attrs}, "delta": dict(attrs),
                 "producer": key, "source": "sim", "evidence": None}
            seq = log(act, cid, v["version"], "ok")
            v["evidence"] = {"run": RUN, "seq": seq}
            if act == "create" and any(b["source"] == "real" for b in base().get(cid, [])):
                findings.append(_finding("incorrect-step", "incorrect-step", key,
                                         f"step {step} creates {entry_key(cid)}, which already exists in AWS",
                                         entry_key(cid), table, producer=key, evidence=[v["evidence"]]))
            versions.setdefault(cid, []).append(v)
            writes.append(cid)
        if act == "exists":
            ok, reason = verify_declaration(a["evidence"], entry_key(cid), dev_root)
            if not ok:
                log("exists-rejected", cid, None, "rejected", f"{a['evidence']}: {reason}")
                continue
            declared = [v for v in versions.get(cid, []) if v.get("source") == "declared-in-code"]
            version = declared[0]["version"] if declared else next_version(cid)
            seq = log("exists", cid, version, "ok", a["evidence"])
            if not declared:
                versions.setdefault(cid, []).append({"version": version, "attrs": {}, "producer": None,
                                                     "source": "declared-in-code",
                                                     "evidence": {"run": RUN, "seq": seq}})

    needs = [{"catalog_id": n["catalog_id"], "required_attrs": dict(n.get("required_attrs") or {}),
              "reason": n.get("reason") or "", "implicit": False} for n in result.get("needs") or []]
    explicit = {n["catalog_id"] for n in needs}
    needs += [{"catalog_id": cid, "required_attrs": {}, "reason": reason, "implicit": True}
              for cid, reason in implicit if cid not in explicit]

    unseen = {cid for cid, _ in implicit}
    assumptions = []
    for n in needs:
        if n["catalog_id"] not in unseen and _satisfied(frontier(n["catalog_id"]), n["required_attrs"]):
            continue
        seq = log("assume", n["catalog_id"], None, "unmet", n["reason"])
        assumptions.append(dict(n, evidence={"run": RUN, "seq": seq}))

    acs = result.get("ac_results") or []
    rule = "gap-unverifiable" if any(ac["status"] == "unverifiable" for ac in acs) else "gap"
    for i, ac in enumerate(acs, start=1):
        if ac["status"] != "met":
            seq = log("ac-result", None, None, ac["status"], f"AC {i}: {ac.get('ac')}"[:NOTE_MAX])
            findings.append(_finding("ac-gap", rule, key, f"AC {i} {ac['status']}: {ac.get('ac')} "
                                     f"(evidence: {ac.get('evidence')})", f"{key}#{i}", table,
                                     evidence=[{"run": RUN, "seq": seq}]))
    for i, s in enumerate(result.get("step_issues") or [], start=1):
        category, step_rule = ("step-gap", rule) if s["kind"] == "gap" else ("incorrect-step", "incorrect-step")
        detail = f"step {s.get('step')}: {s.get('detail')}"
        seq = log("step-issue", None, None, s["kind"], detail[:NOTE_MAX])
        findings.append(_finding(category, step_rule, key, detail, f"{key}#{i}", table,
                                 evidence=[{"run": RUN, "seq": seq}]))

    state.setdefault("applied", {})[key] = apply_id
    state.setdefault("needs", {})[key] = needs
    state.setdefault("touches", {})[key] = {"writes": list(dict.fromkeys(writes)), "uses": list(dict.fromkeys(uses))}
    state.setdefault("assumptions", {})[key] = assumptions
    state.setdefault("collisions", [])
    state.setdefault("findings", []).extend(findings)
    if result.get("estimate_points") is not None:
        state.setdefault("estimates", {})[key] = result["estimate_points"]
    atomic_write_json(dir / "state.json", state)
    return apply_id


def apply_sim_failed(dir: Path, key: str, reason: str) -> str:
    dir = Path(dir)
    state = load_state(dir)
    if key in state.get("applied", {}):
        return "skipped"
    if key not in _need(dir, "graph.json")["nodes"]:
        raise TabletopError(f"{key} is not a simulated ticket in graph.json")
    if not reason.strip():
        raise TabletopError("--sim-failed needs a reason")
    apply_id = _new_apply_id(key)
    seq = _ledger(dir).append(actor="orchestrator", ticket=key, apply_id=apply_id, action="finding",
                              catalog_id=None, version=None, result="error", note=f"sim-failed: {reason}")
    finding = _finding("sim-failed", "sim-failed", key, f"simulation failed: {reason}", key,
                       load_severity(SKILL), evidence=[{"run": RUN, "seq": seq}])
    state.setdefault("applied", {})[key] = apply_id
    state.setdefault("needs", {})[key] = []
    state.setdefault("touches", {})[key] = {"writes": [], "uses": []}
    state.setdefault("assumptions", {})[key] = []
    state.setdefault("findings", []).append(finding)
    atomic_write_json(dir / "state.json", state)
    return apply_id


def main(argv: list, dev_root: Path | None = None) -> None:
    sim_failed = len(argv) == 4 and argv[2] == "--sim-failed"
    if not sim_failed and (len(argv) != 3 or argv[2].startswith("--")):
        raise TabletopError(USAGE)
    dev_root = Path("~/dev").expanduser() if dev_root is None else Path(dev_root)
    dir = resolve_dir(argv[0])
    if sim_failed:
        print(apply_sim_failed(dir, argv[1], argv[3]))
        return
    path = require_inside(argv[2], dir / "runs" / RUN / "results")
    try:
        result = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise TabletopError(f"{path}: cannot read result JSON: {e}")
    print(apply(dir, argv[1], result, dev_root))


if __name__ == "__main__":
    cli_main(main)
