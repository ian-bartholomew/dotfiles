from __future__ import annotations

import heapq
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from tabletop_lib import (TabletopError, atomic_write_json, base_for, cli_main, dismissed_path, load_dismissed, load_state,
                          read_json, resolve_dir)

USAGE = "usage: schedule.py <dir> [--max N] [--with-proposed-links]"
THRESHOLD = 0.9


def _durations(graph: dict, state: dict) -> tuple:
    estimates = state.get("estimates") or {}
    out, estimated = {}, False
    for k in graph["nodes"]:
        unit = graph["units"][k]
        fallback = unit.get("points")
        value = fallback
        if unit.get("points_estimated"):
            estimated = True
            if _positive(estimates.get(k)):
                value = estimates[k]
        out[k] = value if _positive(value) else 1
    return out, estimated


def _positive(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0


def _reaches(succ: dict, start: str, goal: str) -> bool:
    stack, seen = [start], set()
    while stack:
        n = stack.pop()
        if n == goal:
            return True
        if n not in seen:
            seen.add(n)
            stack.extend(succ.get(n, ()))
    return False


def _proposed(graph: dict, state: dict, edges: set, dismissed: set) -> tuple:
    nodes = set(graph["nodes"])
    wanted = set()
    for f in state.get("findings") or []:
        if f.get("rule") != "missing-dependency" or f.get("matched_by") != "script":
            continue
        if f.get("fingerprint") in dismissed:
            continue
        needer, producer = f["tickets"][:2]
        for x in [needer] + list(f.get("affected") or []):
            wanted.add((producer, x))
    succ: dict = {}
    for a, b in edges:
        succ.setdefault(a, set()).add(b)
    added, skipped = [], []
    for a, b in sorted(wanted):
        if a not in nodes or b not in nodes:
            continue
        if (a, b) in edges:
            continue
        if a == b or _reaches(succ, b, a):
            skipped.append([a, b])
            continue
        edges.add((a, b))
        succ.setdefault(a, set()).add(b)
        added.append([a, b])
    return added, skipped


def _bottom_levels(nodes: list, succ: dict, duration: dict) -> dict:
    memo: dict = {}

    def level(n):
        if n not in memo:
            memo[n] = duration[n] + max((level(m) for m in succ.get(n, ())), default=0)
        return memo[n]

    sys.setrecursionlimit(max(1000, 4 * len(nodes) + 100))
    return {n: level(n) for n in nodes}


def _width(nodes: list, pred: dict) -> int:
    depth: dict = {}

    def d(n):
        if n not in depth:
            depth[n] = 1 + max((d(p) for p in pred.get(n, ())), default=-1)
        return depth[n]

    counts: dict = {}
    for n in nodes:
        counts[d(n)] = counts.get(d(n), 0) + 1
    return max(counts.values(), default=0)


def _simulate(n: int, nodes: list, pred: dict, succ: dict, duration: dict, order: dict) -> dict:
    waiting = {k: len(pred.get(k, ())) for k in nodes}
    ready = [(order[k], k) for k in nodes if waiting[k] == 0]
    heapq.heapify(ready)
    running: list = []
    intervals: dict = {}
    now, free = 0, n
    while ready or running:
        while free and ready:
            _, k = heapq.heappop(ready)
            intervals[k] = [now, now + duration[k]]
            heapq.heappush(running, (now + duration[k], k))
            free -= 1
        now = running[0][0]
        while running and running[0][0] == now:
            _, k = heapq.heappop(running)
            free += 1
            for m in succ.get(k, ()):
                waiting[m] -= 1
                if waiting[m] == 0:
                    heapq.heappush(ready, (order[m], m))
    return intervals


def _matches(state: dict) -> dict:
    return {m["entry"]: m["catalog_id"] for m in (state.get("llm") or {}).get("matches", [])}


def _collisions(intervals: dict, touches: dict, matches: dict) -> list:
    def canon(ids):
        return {matches.get(i, i) for i in ids or []}

    out = []
    keys = sorted(intervals)
    for i, a in enumerate(keys):
        ta = touches.get(a) or {}
        wa, ua = canon(ta.get("writes")), canon(ta.get("uses"))
        for b in keys[i + 1:]:
            (sa, ea), (sb, eb) = intervals[a], intervals[b]
            if not (sa < eb and sb < ea):
                continue
            tb = touches.get(b) or {}
            wb, ub = canon(tb.get("writes")), canon(tb.get("uses"))
            for cid in sorted((wa & (wb | ub)) | (wb & (wa | ua))):
                out.append({"a": a, "b": b, "catalog_id": cid})
    return out


def schedule(graph: dict, state: dict, max_n: int = 8, with_proposed: bool = False,
             dismissed: set = frozenset()) -> dict:
    nodes = sorted(graph["nodes"])
    node_set = set(nodes)
    duration, estimated = _durations(graph, state)
    edges = {(a, b) for a, b in graph["edges"] if a in node_set and b in node_set}
    added, skipped = _proposed(graph, state, edges, dismissed) if with_proposed else ([], [])
    succ: dict = {}
    pred: dict = {}
    for a, b in sorted(edges):
        succ.setdefault(a, []).append(b)
        pred.setdefault(b, []).append(a)

    out = {"basis": "estimated-points" if estimated else "points", "added_links": added,
           "skipped_links": skipped, "rows": [], "recommended": 0}
    if not nodes:
        return out

    bottom = _bottom_levels(nodes, succ, duration)
    order = {k: i for i, k in enumerate(sorted(
        nodes, key=lambda k: (-bottom[k], (graph["units"][k].get("rank") or "￿"), k)))}
    total = sum(duration.values())
    cp = max(bottom.values())
    touches = state.get("touches") or {}
    matches = _matches(state)

    for n in range(1, max(1, min(_width(nodes, pred), max_n)) + 1):
        intervals = _simulate(n, nodes, pred, succ, duration, order)
        makespan = max(e for _, e in intervals.values())
        out["rows"].append({
            "n": n, "makespan": round(makespan, 6), "idle": round(n * makespan - total, 6) + 0.0,
            "utilization": round(total / (n * makespan), 4), "critical_path": cp,
            "collisions": _collisions(intervals, touches, matches), "intervals": intervals,
        })

    rows = out["rows"]
    out["recommended"] = next((r["n"] for r, nxt in zip(rows, rows[1:]) if nxt["makespan"] >= THRESHOLD * r["makespan"]),
                              rows[-1]["n"])
    if not with_proposed:
        out["sim_times"] = {k: v[0] for k, v in sorted(rows[0]["intervals"].items())}
    return out


def main(argv: list) -> None:
    args = list(argv)
    with_proposed = "--with-proposed-links" in args
    if with_proposed:
        args.remove("--with-proposed-links")
    max_n = 8
    if "--max" in args:
        i = args.index("--max")
        try:
            max_n = int(args[i + 1])
        except (IndexError, ValueError):
            raise TabletopError(USAGE)
        del args[i:i + 2]
    if len(args) != 1 or max_n < 1:
        raise TabletopError(USAGE)
    dir = resolve_dir(args[0])
    graph = read_json(dir / "graph.json")
    if graph is None:
        raise TabletopError(f"{dir}/graph.json is missing")
    dismissed = load_dismissed(dismissed_path(base_for(dir), graph.get("root") or ""))
    result = schedule(graph, load_state(dir), max_n, with_proposed, dismissed)
    name = "schedule-proposed.json" if with_proposed else "schedule-current.json"
    atomic_write_json(Path(dir) / name, result)
    print(f"{len(result['rows'])} rows, recommended {result['recommended']}; {dir / name}")


if __name__ == "__main__":
    cli_main(main)
