from __future__ import annotations

import copy


def _blocker_pairs(graph: dict) -> list:
    return [tuple(e) for e in graph["edges"]] + [tuple(e) for e in graph.get("external_edges", [])]


def ancestors(graph: dict, ticket: str) -> set:
    preds: dict = {}
    for a, b in _blocker_pairs(graph):
        preds.setdefault(b, set()).add(a)
    seen, todo = set(), [ticket]
    while todo:
        for p in preds.get(todo.pop(), ()):
            if p not in seen:
                seen.add(p)
                todo.append(p)
    seen.discard(ticket)
    return seen


def base_versions(state: dict, baseline: dict, external: dict, kinds, catalog: dict) -> dict:
    base: dict = {}
    results = baseline.get("entries", {})
    for cid, b in sorted(results.items()):
        if b.get("result") == "ok":
            base.setdefault(cid, []).append({"version": 0, "attrs": {}, "producer": None, "source": "real",
                                             "evidence": None, "account": b.get("account")})
    for cid, versions in sorted(state.get("versions", {}).items()):
        for v in versions:
            if v.get("source") != "declared-in-code":
                continue
            if results.get(cid, {}).get("result") == "not-found":
                kind = kinds.get(catalog.get(cid, {}).get("kind"))
                if kind is not None and kind.domain == "aws":
                    continue
            base.setdefault(cid, []).append(copy.deepcopy(v))
    for out in external.get("outputs", []):
        base.setdefault(out["catalog_id"], []).append({"version": 0, "attrs": copy.deepcopy(out.get("attrs") or {}),
                                                       "producer": out["ticket"], "source": "external",
                                                       "evidence": None, "basis": out.get("basis")})
    return base


BASE_PRECEDENCE = {"real": 0, "declared-in-code": 1, "external": 2}


def _base_visible(graph: dict, versions: list, ticket: str) -> list:
    """At most one base version: a deployed resource that is also in Terraform is not a collision."""
    direct = {a for a, b in _blocker_pairs(graph) if b == ticket}
    usable = []
    for v in versions:
        if v["source"] == "external":
            status = graph["external"].get(v["producer"], {}).get("status_class")
            if status == "void" or (status != "done" and v["producer"] not in direct):
                continue
        usable.append(v)
    usable.sort(key=lambda v: (BASE_PRECEDENCE[v["source"]], v["producer"] or ""))
    return usable[:1]


def visible(state: dict, graph: dict, base: dict, ticket: str, catalog_id: str) -> list:
    allowed = ancestors(graph, ticket) | {ticket}
    best: dict = {}
    for v in state.get("versions", {}).get(catalog_id, []):
        if v.get("source") == "sim" and v["producer"] in allowed:
            if v["producer"] not in best or v["version"] > best[v["producer"]]["version"]:
                best[v["producer"]] = v
    if not best:
        return copy.deepcopy(_base_visible(graph, base.get(catalog_id, []), ticket))
    upstream = {p: ancestors(graph, p) for p in best}
    frontier = [v for p, v in best.items() if not any(p in upstream[q] for q in best if q != p)]
    return copy.deepcopy(sorted(frontier, key=lambda v: (v["version"], v["producer"])))
