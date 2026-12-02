from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from tabletop_lib import (Ledger, TabletopError, atomic_write_json, cli_main, commit_state, load_kinds, load_severity,
                          load_state, make_finding, normalize_key, read_json, resolve_dir, severity_for)
from world import ancestors, base_versions, visible

SKILL = Path(__file__).resolve().parent.parent
RUN = "default"
UNVERIFIED_RESULTS = ("denied", "auth-expired", "throttled", "error", "unmapped", "untemplatable")
SEVERITY_RANK = {"blocker": 0, "major": 1, "minor": 2}
ORIGIN_RANK = {"graph": 0, "apply": 1, "reconcile": 2, "llm": 3}
LLM_RULES = {"missing-dependency": "missing-dependency", "missing-ticket": "missing-ticket",
             "incorrect-ac": "incorrect-ac", "incorrect-step": "incorrect-step", "ac-gap": "gap", "step-gap": "gap"}
READ_ACTIONS = ("use", "modify", "use-not-visible")
USAGE = "usage: reconcile.py <dir> [--finalize]"


def _need(dir: Path, name: str):
    data = read_json(dir / name)
    if data is None:
        raise TabletopError(f"{dir}/{name} is missing")
    return data


def _has_attrs(attrs: dict, required: dict) -> bool:
    return all(k in attrs and attrs[k] == v for k, v in required.items())


def _attrs_text(required: dict) -> str:
    return f" with {json.dumps(required, sort_keys=True)}" if required else ""


class _World:
    """The final simulated world, with LLM matches folded in, seen from each ticket before its own work."""

    def __init__(self, dir: Path, state: dict):
        self.graph = _need(dir, "graph.json")
        self.catalog = _need(dir, "catalog.json")["entries"]
        self.baseline = _need(dir, "baseline.json")
        external = read_json(dir / "external.json", {"outputs": []})
        self.kinds, self.table = load_kinds(SKILL), load_severity(SKILL)
        self.entries = state.get("new_entries", {})
        self.matches = {m["entry"]: m["catalog_id"] for m in (state.get("llm") or {}).get("matches", [])
                        if m["entry"] in self.entries and m["catalog_id"] in self.catalog}
        versions = copy.deepcopy(state.get("versions", {}))
        for eid, cid in sorted(self.matches.items()):
            versions.setdefault(cid, []).extend(versions.pop(eid, []))
        self.state = {"versions": versions}
        self.base = base_versions(self.state, self.baseline, external, self.kinds, self.catalog)
        self.critical = set(self.graph["critical_path"]["tickets"])
        self.estimated_path = self.graph["critical_path"].get("basis") == "estimated-points"
        self.evidence, self.reads, self.actions = {}, {}, {}
        committed = set(state.get("applied", {}).values())
        for e in Ledger(dir / "runs" / RUN / "ledger.jsonl", RUN).entries(committed):
            self.actions[e["run"], e["seq"]] = e.get("action")
            if e.get("ticket") and e.get("catalog_id"):
                self.evidence.setdefault((e["ticket"], e["catalog_id"]), []).append({"run": e["run"], "seq": e["seq"]})
                if e.get("action") in READ_ACTIONS:
                    reads = self.reads.setdefault(e["ticket"], [])
                    if self.canon(e["catalog_id"]) not in reads:
                        reads.append(self.canon(e["catalog_id"]))
        self._frontiers: dict = {}
        self._attrs: dict = {}

    @staticmethod
    def _memo(cid: str, v: dict) -> tuple:
        ev = v.get("evidence") or {}
        return cid, v["producer"], v["version"], ev.get("run"), ev.get("seq")

    def attrs(self, cid: str, v: dict) -> dict:
        """A version's attrs as if every ticket ran in topo order.

        A create is its delta. A modify starts from the producer's previous write of this id, or else from the
        producer's frontier, then applies its delta.
        """
        if v.get("source") != "sim" or "delta" not in v:
            return v["attrs"]
        if self._memo(cid, v) not in self._attrs:
            own = sorted((u for u in self.state["versions"].get(cid, [])
                          if u.get("source") == "sim" and u["producer"] == v["producer"] and "delta" in u),
                         key=lambda u: ((u.get("evidence") or {}).get("seq") or 0, u["version"]))
            current = None
            for u in own:
                ev = u.get("evidence") or {}
                start: dict = {}
                if self.actions.get((ev.get("run"), ev.get("seq"))) == "modify":
                    start = current if current is not None else self.merged(cid, self.frontier(v["producer"], cid))
                current = {**start, **u["delta"]}
                self._attrs[self._memo(cid, u)] = current
        return self._attrs[self._memo(cid, v)]

    def merged(self, cid: str, versions: list) -> dict:
        out: dict = {}
        for v in sorted(versions, key=lambda v: v["producer"] or ""):
            out.update(self.attrs(cid, v))
        return out

    def canon(self, cid: str) -> str:
        return self.matches.get(cid, cid)

    def refs(self, ticket: str, cid: str) -> list:
        """Ledger refs for ticket's lines on cid, or on any new entry matched to it, oldest first."""
        out = [e for (t, c), evs in self.evidence.items() if t == ticket and self.canon(c) == cid for e in evs]
        return sorted(out, key=lambda e: e["seq"])

    def entry(self, cid: str) -> dict:
        return self.catalog.get(cid) or self.entries[cid]

    def is_aws(self, cid: str) -> bool:
        kind = self.kinds.get(self.entry(cid)["kind"])
        return kind is not None and kind.domain == "aws"

    def frontier(self, ticket: str, cid: str) -> list:
        if (ticket, cid) not in self._frontiers:
            others = [v for v in self.state["versions"].get(cid, [])
                      if not (v.get("source") == "sim" and v["producer"] == ticket)]
            self._frontiers[ticket, cid] = visible({"versions": {cid: others}}, self.graph, self.base, ticket, cid)
        return self._frontiers[ticket, cid]

    def outside_producers(self, ticket: str, cid: str) -> dict:
        """Producers of cid that ticket can't see: sim work off its chain, and unlinked live external outputs."""
        allowed = ancestors(self.graph, ticket) | {ticket}
        out: dict = {}
        for v in self.state["versions"].get(cid, []):
            if v.get("source") == "sim" and v["producer"] not in allowed:
                out.setdefault(v["producer"], []).append(v)
        direct = {a for a, b in self.graph["edges"] + self.graph.get("external_edges", []) if b == ticket}
        for v in self.base.get(cid, []):
            if v["source"] != "external":
                continue
            status = self.graph["external"].get(v["producer"], {}).get("status_class")
            if status == "void" or status == "done" or v["producer"] in direct:
                continue
            out.setdefault(v["producer"], []).append(v)
        return out

    def finding(self, category, rule, tickets, detail, cid, producer=None, affected=(), evidence=(),
                matched_by="script") -> dict:
        f = make_finding(category, rule, tickets, detail, subject=self.entry(cid)["key"], producer=producer,
                         affected=affected, evidence=evidence, matched_by=matched_by, table=self.table)
        f["origin"] = "reconcile"
        return f


def _resolve(dir: Path, state: dict) -> tuple:
    w = _World(dir, state)
    topo = w.graph["topo"]
    unapplied = [k for k in w.graph["nodes"] if k not in state.get("applied", {})]
    if unapplied:
        raise TabletopError(f"not every ticket is applied yet: {', '.join(unapplied)}")

    findings, mismatches, unresolved, touched = [], [], {}, {}

    def touch(ticket, cid):
        touched.setdefault(cid, [])
        if ticket not in touched[cid]:
            touched[cid].append(ticket)

    for t in topo:
        stated = [n for n in state.get("needs", {}).get(t, []) if not n.get("implicit")]
        explicit = {w.canon(n["catalog_id"]) for n in stated}
        # Apply only records an implicit need when nothing was visible at apply time, which depends on apply order.
        derived = [{"catalog_id": cid, "required_attrs": {}, "reason": f"{t} uses or modifies it", "implicit": True}
                   for cid in w.reads.get(t, []) if cid not in explicit]
        for n in stated + derived:
            cid = w.canon(n["catalog_id"])
            touch(t, cid)
            by = "llm" if cid != n["catalog_id"] else "script"
            key, required = w.entry(cid)["key"], n["required_attrs"]
            ev = w.evidence.get((t, n["catalog_id"]), []) + (w.evidence.get((t, cid), []) if by == "llm" else [])
            seen = w.frontier(t, cid)
            attrs = w.merged(cid, seen)
            if seen and _has_attrs(attrs, required):
                if any(v["source"] == "declared-in-code" for v in seen) and not w.is_aws(cid):
                    findings.append(w.finding("couldnt-verify", "declared-not-verified", [t],
                                              f"{t} relies on {key}, which is declared in code but not verified "
                                              "as deployed", cid, evidence=ev, matched_by=by))
                continue
            outside = w.outside_producers(t, cid)
            satisfying = sorted(p for p, vs in outside.items()
                                if any(_has_attrs(w.attrs(cid, v), required) for v in vs))
            if seen and (not satisfying or any(k in attrs and attrs[k] != v for k, v in required.items())):
                mismatches.append({"ticket": t, "catalog_id": cid, "required": required, "seen": attrs})
            for p in satisfying or ([] if seen else sorted(outside)):
                note = "" if p in satisfying else f"; {p} does not set {json.dumps(required, sort_keys=True)}"
                findings.append(w.finding("missing-dependency", "missing-dependency", [t, p],
                                          f"{t} needs {key}{_attrs_text(required)}, produced by {p}, "
                                          f"which {t} does not depend on{note}", cid, producer=p, evidence=ev,
                                          matched_by=by))
            if seen or outside:
                continue
            if cid.startswith("E-"):
                unresolved.setdefault(cid, []).append({"ticket": t, "required_attrs": required,
                                                       "reason": n["reason"]})
                continue
            result = w.baseline.get("entries", {}).get(cid, {}).get("result")
            unchecked = w.is_aws(cid) and w.kinds[w.entry(cid)["kind"]].lookup == "-"
            if unchecked or (w.is_aws(cid) and result in UNVERIFIED_RESULTS):
                why = "this kind isn't looked up in AWS" if unchecked else f"AWS wasn't checked ({result})"
                findings.append(w.finding("couldnt-verify", "couldnt-verify", [t],
                                          f"{t} needs {key}, and {why}, so it may already exist", cid,
                                          evidence=ev, matched_by=by))
                continue
            declared = any(v.get("source") == "declared-in-code" for v in w.state["versions"].get(cid, []))
            why = ("which is declared in code but not found in AWS, and no simulated ticket creates it" if declared
                   else "and no ticket, real resource, declaration or external output provides it")
            f = w.finding("missing-ticket", "missing-ticket-critical" if t in w.critical else "missing-ticket", [t],
                          f"{t} needs {key}{_attrs_text(required)}, {why}", cid, evidence=ev, matched_by=by)
            if w.estimated_path:
                f["severity_basis"] = "estimated-points"
            findings.append(f)

        touches = state.get("touches", {}).get(t, {})
        for cid in touches.get("writes", []) + touches.get("uses", []):
            touch(t, w.canon(cid))
        for cid in dict.fromkeys(w.reads.get(t, []) + sorted(explicit)):
            producers = sorted({v["producer"] for v in w.frontier(t, cid) if v["source"] == "sim"})
            if len(producers) > 1:
                findings.append(w.finding("collision-risk", "collision-risk", [t] + producers,
                                          f"{t} sees {w.entry(cid)['key']} from {', '.join(producers)}, which do "
                                          "not depend on each other", cid, producer=",".join(producers),
                                          evidence=w.evidence.get((t, cid), [])))

    for cid, versions in sorted(w.state["versions"].items()):
        declared = [v for v in versions if v.get("source") == "declared-in-code"]
        result = w.baseline.get("entries", {}).get(cid, {}).get("result")
        if declared and result == "not-found" and w.is_aws(cid):
            tickets = touched.get(cid) or sorted(w.entry(cid).get("mentioned_by") or [w.entry(cid)["ticket"]])
            findings.append(w.finding("declared-not-deployed", "declared-not-deployed", tickets[:1],
                                      f"{w.entry(cid)['key']} is declared in code but not found in AWS", cid,
                                      affected=tickets[1:],
                                      evidence=[v["evidence"] for v in declared if v["evidence"]]))
    for cid, b in sorted(w.baseline.get("entries", {}).items()):
        if b.get("result") in UNVERIFIED_RESULTS and cid in w.catalog:
            tickets = w.catalog[cid]["mentioned_by"]
            ev = [e for t in tickets for e in w.refs(t, cid) or [{"ticket": t}]]
            findings.append(w.finding("couldnt-verify", "couldnt-verify", tickets,
                                      f"baseline lookup for {w.catalog[cid]['key']}: {b['result']}", cid,
                                      evidence=ev))

    new_entries = [{"id": eid, "kind": e["kind"], "key": e["key"], "description": e["description"],
                    "ticket": e["ticket"], "unresolved_needs": unresolved.get(eid, [])}
                   for eid, e in sorted(w.entries.items(), key=lambda kv: kv[1]["key"]) if eid not in w.matches]
    ac_by_entry = {cid: [{"ticket": t, "ac": (w.graph["units"].get(t) or {}).get("ac") or []} for t in tickets]
                   for cid, tickets in sorted(touched.items()) if len(tickets) > 1}
    unmatched = {"new_entries": new_entries, "attr_mismatches": mismatches, "ac_by_entry": ac_by_entry}
    return findings, unmatched, w


def reconcile(dir: Path) -> dict:
    dir = Path(dir)
    state = load_state(dir)
    findings, unmatched, _ = _resolve(dir, state)
    atomic_write_json(dir / "unmatched.json", unmatched)
    commit_state(dir, state, "reconcile")
    return {"findings": findings, "unmatched": unmatched}


def _llm_finding(f: dict, w: _World, unverifiable: set) -> dict:
    try:
        subject = normalize_key(f["subject"], w.kinds)
    except TabletopError:
        subject = f["subject"]
    rule = LLM_RULES[f["category"]]
    if rule == "missing-ticket" and f["tickets"][0] in w.critical:
        rule = "missing-ticket-critical"
    if rule == "gap" and f["tickets"][0] in unverifiable:
        rule = "gap-unverifiable"
    out = make_finding(f["category"], rule, f["tickets"], f["detail"], subject=subject, producer=f.get("producer"),
                       evidence=f.get("evidence") or [], matched_by="llm", table=w.table)
    out["origin"] = "llm"
    return out


def _merge(group: list) -> dict:
    merged = copy.deepcopy(group[0])
    for f in group[1:]:
        for t in f["tickets"] + f["affected"]:
            if t not in merged["tickets"] and t not in merged["affected"]:
                merged["affected"].append(t)
        merged["evidence"] += [e for e in f["evidence"] if e not in merged["evidence"]]
        if SEVERITY_RANK[f["severity"]] < SEVERITY_RANK[merged["severity"]]:
            merged.update(rule=f["rule"], severity=f["severity"], severity_basis=f["severity_basis"])
    return merged


def finalize(dir: Path) -> list:
    dir = Path(dir)
    state = load_state(dir)
    previous = state.get("findings", [])
    # Apply appends raw findings to state["findings"]; finalize replaces that list, so the raw ones are kept aside.
    raw_apply = state.get("apply_findings", []) + [f for f in previous if "id" not in f]
    draft_fixes = {f["fingerprint"]: f.get("draft_fix") for f in previous if "id" in f}
    script, _, w = _resolve(dir, state)

    graph_findings = [dict(f, origin="graph") for f in w.graph.get("findings", [])]
    # Apply gives every unmet AC of a ticket rule gap-unverifiable when any of its AC is unverifiable.
    unverifiable = {f["tickets"][0] for f in raw_apply if f["rule"] == "gap-unverifiable"}
    llm = [_llm_finding(f, w, unverifiable) for f in (state.get("llm") or {}).get("findings", [])]
    topo = {k: i for i, k in enumerate(w.graph["topo"])}

    def first_key(f):
        return (ORIGIN_RANK[f.get("origin", "apply")], topo.get(f["tickets"][0], len(topo)), f["tickets"], f["detail"])

    groups: dict = {}
    for f in sorted(graph_findings + copy.deepcopy(raw_apply) + script + llm, key=first_key):
        groups.setdefault(f["fingerprint"], []).append(f)
    merged = [_merge(g) for g in groups.values()]
    for f in merged:
        f["severity"] = severity_for(f["rule"], w.table)
        if draft_fixes.get(f["fingerprint"]) is not None:
            f["draft_fix"] = draft_fixes[f["fingerprint"]]
    merged.sort(key=lambda f: (SEVERITY_RANK[f["severity"]], f["category"], f["fingerprint"]))
    out = [dict(f, id=f"F-{n:03d}") for n, f in enumerate(merged, start=1)]
    state["apply_findings"] = raw_apply
    state["findings"] = out
    commit_state(dir, state, "finalized")
    return out


def main(argv: list) -> None:
    if not (len(argv) == 1 or (len(argv) == 2 and argv[1] == "--finalize")):
        raise TabletopError(USAGE)
    dir = resolve_dir(argv[0])
    if len(argv) == 2:
        print(f"{len(finalize(dir))} findings written to {dir / 'state.json'}")
        return
    out = reconcile(dir)
    print(f"{len(out['findings'])} script findings; {dir / 'unmatched.json'}")


if __name__ == "__main__":
    cli_main(main)
