from __future__ import annotations

import heapq
import statistics
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from tabletop_lib import (TabletopError, atomic_write_json, classify_status, cli_main, extract_ac, load_severity,
                          make_finding, read_json, resolve_dir)

SKILL = Path(__file__).resolve().parent.parent
UNIT_TYPES = {"Story", "Task", "Spike", "Bug"}
SINGLE_ROOTS = {"Story", "Task", "Spike"}
NO_RANK = "~"


def _rank(issue: dict) -> str:
    return issue.get("rank") or NO_RANK


def _children(issues: dict, parent: str) -> list:
    return sorted(k for k, v in issues.items() if v.get("parent") == parent)


def _collect_units(issues: dict, root: str) -> tuple:
    """Return (unit keys, epic keys in scope)."""
    kind = issues[root]["issuetype"]
    if kind in SINGLE_ROOTS:
        return [root], []
    if kind == "Epic":
        return [k for k in _children(issues, root) if issues[k]["issuetype"] != "Sub-task"], [root]
    if kind == "Feature":
        units, epics = [], []
        for k in _children(issues, root):
            t = issues[k]["issuetype"]
            if t == "Epic":
                epics.append(k)
                units += [c for c in _children(issues, k) if issues[c]["issuetype"] != "Sub-task"]
            elif t in UNIT_TYPES:
                units.append(k)
        return units, epics
    raise TabletopError(f"refused: {kind}")


def _tarjan(nodes: list, succ: dict) -> list:
    index, low, on_stack, stack, out = {}, {}, set(), [], []

    def visit(v):
        index[v] = low[v] = len(index)
        stack.append(v)
        on_stack.add(v)
        for w in succ[v]:
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            out.append(sorted(comp))

    for v in nodes:
        if v not in index:
            visit(v)
    return out


def _reaches(src: str, dst: str, succ: dict) -> bool:
    seen, todo = {src}, [src]
    while todo:
        for w in succ[todo.pop()]:
            if w == dst:
                return True
            if w not in seen:
                seen.add(w)
                todo.append(w)
    return False


def _break_cycles(nodes: list, edges: set, ranks: dict) -> tuple:
    """Per SCC, drop the edge whose blocker ranks last until no cycle remains."""
    succ = {n: sorted(b for a, b in edges if a == n) for n in nodes}
    sccs = [c for c in _tarjan(nodes, succ) if len(c) > 1]
    kept, removed = set(edges), []
    for comp in sccs:
        members = set(comp)
        while True:
            local = {n: sorted(b for a, b in kept if a == n and b in members) for n in comp}
            on_cycle = [(a, b) for a, b in kept if a in members and b in members and _reaches(b, a, local)]
            if not on_cycle:
                break
            worst = max(on_cycle, key=lambda e: (ranks[e[0]], e[0]))
            kept.discard(worst)
            removed.append(worst)
    return kept, sorted(removed), sccs


def _topo(nodes: list, edges: set, ranks: dict) -> list:
    indeg = {n: 0 for n in nodes}
    succ = {n: [] for n in nodes}
    for a, b in edges:
        indeg[b] += 1
        succ[a].append(b)
    heap = [(ranks[n], n) for n in nodes if indeg[n] == 0]
    heapq.heapify(heap)
    order = []
    while heap:
        _, n = heapq.heappop(heap)
        order.append(n)
        for m in succ[n]:
            indeg[m] -= 1
            if indeg[m] == 0:
                heapq.heappush(heap, (ranks[m], m))
    return order


def _critical_path(topo: list, edges: set, duration: dict, estimated: dict) -> dict:
    preds = {n: [] for n in topo}
    for a, b in edges:
        preds[b].append(a)
    best, prev = {}, {}
    for n in topo:
        choice = min(preds[n], key=lambda p: (-best[p], p)) if preds[n] else None
        best[n] = duration[n] + (best[choice] if choice else 0)
        prev[n] = choice
    if not topo:
        return {"tickets": [], "length": 0, "basis": "points"}
    end = min(topo, key=lambda n: (-best[n], n))
    path = []
    while end is not None:
        path.append(end)
        end = prev[end]
    path.reverse()
    basis = "estimated-points" if any(estimated[n] for n in path) else "points"
    return {"tickets": path, "length": best[path[-1]], "basis": basis}


def build(snapshot: dict, table) -> dict:
    issues = snapshot["issues"]
    root = snapshot["root"]
    if root not in issues:
        raise TabletopError(f"root {root} missing from snapshot")
    unit_keys, epic_keys = _collect_units(issues, root)
    unit_set = set(unit_keys)
    status = {k: classify_status(issues[k]) for k in unit_keys}
    nodes = sorted(k for k in unit_keys if status[k] == "active")

    known = [issues[k]["points"] for k in unit_keys if (issues[k].get("points") or 0) > 0]
    fallback = statistics.median(known) if known else 1
    units, duration, estimated = {}, {}, {}
    for k in unit_keys:
        i = issues[k]
        est = not (i.get("points") or 0) > 0
        duration[k] = fallback if est else i["points"]
        estimated[k] = est
        parent = i.get("parent")
        units[k] = {"type": i["issuetype"],
                    "epic": parent if parent in issues and issues[parent]["issuetype"] == "Epic" else None,
                    "status_class": status[k], "points": duration[k], "points_estimated": est,
                    "rank": i.get("rank"), "subtasks": sorted(i.get("subtasks") or []),
                    "ac": extract_ac(i.get("description"))}

    def resolve(key: str) -> list:
        i = issues.get(key)
        if i is None or not i.get("in_tree", True):
            return [key]
        if key in unit_set:
            return [key]
        if i["issuetype"] == "Epic":
            return [k for k in unit_keys if issues[k].get("parent") == key]
        if i["issuetype"] == "Sub-task" and i.get("parent"):
            return resolve(i["parent"])
        return []

    raw = set()
    for k, i in issues.items():
        for b in i.get("blocks") or []:
            raw.add((k, b))
        for b in i.get("blocked_by") or []:
            raw.add((b, k))

    edges, ext_edges, external, findings = set(), set(), {}, []
    pending = []

    def ext_entry(key: str, status_class: str, reason: str) -> dict:
        i = issues.get(key) or {}
        return {"reason": reason, "status_class": status_class, "fetch_error": i.get("fetch_error")}

    def f(category, rule, tickets, detail, subject, affected=()):
        findings.append(make_finding(category, rule, tickets, detail, subject=subject, affected=affected,
                                     evidence=[{"ticket": t} for t in tickets], table=table))

    for u in unit_keys:
        if status[u] == "done":
            external[u] = {"reason": "done", "status_class": "done", "fetch_error": None}

    def lifted(key: str) -> str:
        i = issues.get(key)
        return i["parent"] if i and i["issuetype"] == "Sub-task" and i.get("parent") in issues else key

    def own_epic(unit: str, epic: str) -> bool:
        return issues.get(epic, {}).get("issuetype") == "Epic" and issues.get(unit, {}).get("parent") == epic

    for a, b in sorted(raw):
        la, lb = lifted(a), lifted(b)
        if own_epic(la, lb) or own_epic(lb, la):
            continue
        for x in resolve(a):
            for y in resolve(b):
                if x == y:
                    continue
                if x in unit_set and y in unit_set:
                    pending.append((x, y))
                elif y in unit_set and status[y] == "active":
                    pending.append((x, y))
                elif x in unit_set and y not in unit_set and y in issues:
                    external.setdefault(y, ext_entry(y, classify_status(issues[y]), "out-of-tree"))

    for x, y in sorted(set(pending)):
        if y not in unit_set or status[y] != "active":
            continue
        if x in unit_set:
            if status[x] == "active":
                edges.add((x, y))
            elif status[x] == "done":
                ext_edges.add((x, y))
            elif status[x] == "void":
                f("external-risk", "cancelled-blocker", [y, x], f"{y} is blocked by cancelled {x}",
                  f"cancelled-blocker:{x}>{y}")
            continue
        sc = classify_status(issues[x]) if x in issues else "active"
        external.setdefault(x, ext_entry(x, sc, "out-of-tree"))
        ext_edges.add((x, y))
        if sc == "active":
            f("external-risk", "external-risk", [y, x], f"{y} is blocked by out-of-tree {x}", f"external-risk:{x}>{y}")
        elif sc == "void":
            f("external-risk", "cancelled-blocker", [y, x], f"{y} is blocked by cancelled {x}",
              f"cancelled-blocker:{x}>{y}")

    for x, e in sorted(external.items()):
        if e["reason"] == "out-of-tree" and e["fetch_error"]:
            f("couldnt-verify", "couldnt-verify", [x], f"could not fetch {x}: {e['fetch_error']}", f"fetch:{x}")

    linked = {n for e in edges for n in e}
    link_sparse = bool(nodes) and sum(1 for n in nodes if n not in linked) * 2 > len(nodes)

    ranks = {n: _rank(issues[n]) for n in nodes}
    kept, removed, sccs = _break_cycles(nodes, edges, ranks)
    for comp in sccs:
        f("cycle", "cycle", comp, f"dependency cycle among {', '.join(comp)}", f"cycle:{','.join(comp)}")

    for e in epic_keys:
        if classify_status(issues[e]) == "active" and not _children(issues, e):
            f("missing-ticket", "missing-ticket", [e], f"{e} has no child tickets", f"empty-epic:{e}")
    for n in nodes:
        if not extract_ac(issues[n].get("description")):
            f("hygiene", "hygiene", [n], f"{n} has no acceptance criteria", f"no-ac:{n}")
        if estimated[n]:
            f("hygiene", "hygiene", [n], f"{n} has no points; estimated {duration[n]}", f"estimated-points:{n}")

    topo = _topo(nodes, kept, ranks)
    findings.sort(key=lambda x: (x["fingerprint"], x["tickets"]))
    return {"root": root, "units": units, "nodes": nodes, "external": external,
            "edges": sorted([a, b] for a, b in kept), "removed_edges": [list(e) for e in removed],
            "external_edges": sorted([a, b] for a, b in ext_edges),
            "topo": topo, "critical_path": _critical_path(topo, kept, duration, estimated),
            "link_sparse": link_sparse, "findings": findings}


def main(argv: list) -> None:
    if len(argv) != 1:
        raise TabletopError("usage: build_graph.py <dir>")
    dir = resolve_dir(argv[0])
    snapshot = read_json(dir / "snapshot.json")
    if snapshot is None:
        raise TabletopError(f"{dir}/snapshot.json is missing")
    graph = build(snapshot, load_severity(SKILL))
    atomic_write_json(dir / "graph.json", graph)
    print(dir / "graph.json")


if __name__ == "__main__":
    cli_main(main)
