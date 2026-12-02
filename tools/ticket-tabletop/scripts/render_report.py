from __future__ import annotations

import json
import os
import re
import string
import sys
from pathlib import Path

sys.dont_write_bytecode = True

from tabletop_lib import (TabletopError, base_for, cli_main, commit_state, dismissed_path, load_dismissed, load_state,
                          read_json, resolve_dir)
from verify_audit import PLACEHOLDER

SKILL = Path(__file__).resolve().parent.parent
TEMPLATE = SKILL / "templates" / "report.md"
USAGE = "usage: render_report.py <dir> [--mark-complete | --findings-index]"
INDEX_DETAIL = 160
AUDIT_LIMIT = 200
MERGED = "audit-merged.jsonl"
HEADINGS = ["# Tabletop report", "## Summary", "## Jira actions", "## Missing tickets", "## Missing dependencies",
            "## AC and step gaps", "## Incorrect AC or steps", "## Engineer count", "## Could not verify",
            "## Assumptions", "## Dismissed findings", "## Audit"]
SEVERITIES = ("blocker", "major", "minor")
SEVERITY_RANK = {s: i for i, s in enumerate(SEVERITIES)}
CATEGORIES = ("missing-ticket", "missing-dependency", "ac-gap", "step-gap", "incorrect-ac", "incorrect-step",
              "collision-risk", "cycle", "external-risk", "couldnt-verify", "declared-not-deployed", "hygiene",
              "sim-failed")
SECTIONS = {
    "missing_tickets": ("missing-ticket",),
    "missing_dependencies": ("missing-dependency", "collision-risk", "cycle"),
    "gaps": ("ac-gap", "step-gap", "hygiene"),
    "incorrect": ("incorrect-ac", "incorrect-step", "declared-not-deployed"),
    "could_not_verify": ("couldnt-verify", "external-risk", "sim-failed"),
}
GRAPH_CATEGORIES = ("cycle", "hygiene")
SYSTEM_SOURCES = ("setup", "tools", "guard")
BANNER = ("> Warning: more than half of the simulated tickets have no Blocks links in Jira, so missing links drive "
          "most findings below. Add the links under Jira actions first, then run the tabletop again.")
DISCLAIMER = (
    "This is a rough guide, not a plan. It treats every engineer as the same, treats points as time when they "
    "really measure effort, and ignores code review and skill limits. Makespan is how long the whole job takes, "
    "idle is time engineers spend waiting for blocked work, and both are in points. Utilization is the share of "
    "engineer time spent working. The recommended N is the smallest team where one more engineer would cut the "
    "makespan by less than 10%.")


def _natural(key: str) -> tuple:
    return tuple(int(p) if p.isdigit() else p for p in re.split(r"(\d+)", key))


def _one_line(text) -> str:
    return " ".join(str(text).split())


def _cell(text) -> str:
    return _one_line(text).replace("|", "\\|")


def _text(text) -> str:
    return _one_line(text).replace("<", "&lt;")


def _code(text) -> str:
    text = _one_line(text)
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    pad = " " if longest else ""
    ticks = "`" * (longest + 1)
    return f"{ticks}{pad}{text}{pad}{ticks}"


def _fenced(text, indent: str) -> list:
    body = str(text).strip().splitlines()
    longest = max((len(m) for m in re.findall(r"`+", str(text))), default=0)
    fence = "`" * max(3, longest + 1)
    return [indent + fence + "text"] + [indent + ln.rstrip() if ln.strip() else "" for ln in body] + [indent + fence]


def _multiline(label: str, text, indent: str = "") -> list:
    text = str(text).strip()
    if len(text.splitlines()) == 1:
        return [f"{indent}- {label}: {_text(text)}"]
    return [f"{indent}- {label}:"] + _fenced(text, indent + "  ")


def _sentence(text) -> str:
    text = _text(text)
    return text if text.endswith((".", "!", "?")) else text + "."


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _num(x) -> str:
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    return str(x)


def _pct(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%"


def _keys(keys) -> str:
    return ", ".join(keys) or "none"


def _evidence(refs) -> str:
    out = []
    for e in refs:
        run, seq = e.get("run"), e.get("seq")
        if e.get("ticket") is not None:
            out.append(_text(f"{e['ticket']} (Jira snapshot)"))
        elif run is not None or seq is not None:
            out.append(_text(f"{run if run is not None else ''}{'#' + str(seq) if seq is not None else ''}"))
    return ", ".join(out) or "none"


def _attrs(attrs) -> str:
    return f" with {json.dumps(attrs, sort_keys=True)}" if attrs else ""


def _bullets(items, empty: str = "None.") -> str:
    return "\n".join(f"- {i}" for i in items) if items else empty


def _table(header: list, rows: list) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def _link_line(a: str, b: str) -> str:
    return f"{a} blocks {b}"


class _Run:
    def __init__(self, dir: Path, base: Path):
        self.dir = Path(dir)
        self.snapshot = self._need("snapshot.json")
        self.graph = self._need("graph.json")
        self.state = load_state(self.dir)
        self.root = self.snapshot.get("root") or self.graph.get("root") or ""
        self.catalog = (read_json(self.dir / "catalog.json") or {}).get("entries") or {}
        self.new_entries = self.state.get("new_entries") or {}
        self.matches = {m["entry"]: m["catalog_id"] for m in (self.state.get("llm") or {}).get("matches") or []}
        path = dismissed_path(base, self.root)
        self.dismissed_name = path.name
        self.dismissed_fps = load_dismissed(path)
        findings = sorted(self.state.get("findings") or [], key=lambda f: f["id"])
        self.open = [f for f in findings if f["fingerprint"] not in self.dismissed_fps]
        self.dismissed = [f for f in findings if f["fingerprint"] in self.dismissed_fps]
        self.current = read_json(self.dir / "schedule-current.json")
        self.proposed = read_json(self.dir / "schedule-proposed.json")

    def _need(self, name: str) -> dict:
        data = read_json(self.dir / name)
        if data is None:
            raise TabletopError(f"{self.dir}/{name} is missing")
        return data

    def of(self, categories) -> list:
        return [f for f in self.open if f["category"] in categories]

    def entry_name(self, cid: str) -> str:
        entry = self.catalog.get(cid) or self.new_entries.get(cid)
        return _text(f"{cid} ({entry['key']})" if entry else cid)

    @staticmethod
    def _link_pairs(f: dict) -> list:
        if f["category"] != "missing-dependency" or len(f["tickets"]) < 2:
            return []
        needer, producer = f["tickets"][:2]
        return [(producer, x) for x in [needer] + list(f.get("affected") or []) if x != producer]

    def dismissed_links(self) -> set:
        return {pair for f in self.dismissed for pair in self._link_pairs(f)}

    def dependency_links(self, matched_by) -> list:
        links: dict = {}
        for f in self.of(("missing-dependency",)):
            if f["matched_by"] not in matched_by:
                continue
            for pair in self._link_pairs(f):
                links.setdefault(pair, []).append(f)
        return [(a, b, fs) for (a, b), fs in sorted(links.items(), key=lambda kv: (_natural(kv[0][0]),
                                                                                    _natural(kv[0][1])))]


def _finding(f: dict) -> str:
    lines = [f"### {f['id']} ({f['severity']}) {f['category']}", "",
             f"- Tickets: {_keys(f['tickets'])}",
             f"- Affected: {_keys(f.get('affected') or [])}",
             f"- Detail: {_text(f['detail'])}",
             f"- Evidence: {_evidence(f.get('evidence') or [])}",
             f"- Matched by: {'LLM' if f.get('matched_by') == 'llm' else 'script'}"]
    if f.get("severity_basis") == "estimated-points":
        lines.append("- Severity basis: estimated points, because a ticket on the critical path has no points")
    draft = f.get("draft_fix")
    if not draft or not str(draft).strip():
        lines.append("- Draft fix: none yet")
    else:
        lines += _multiline("Draft fix", draft)
    lines.append(f"- Fingerprint: {_code(f['fingerprint'])}")
    return "\n".join(lines)


def _findings(fs: list) -> str:
    return "\n\n".join(_finding(f) for f in fs) if fs else "None found."


def _header(run: _Run) -> str:
    lines = [BANNER, ""] if run.graph.get("link_sparse") else []
    issue = (run.snapshot.get("issues") or {}).get(run.root) or {}
    fetched = run.snapshot.get("fetched_at") or "unknown"
    units = run.graph.get("units") or {}
    classes = [u.get("status_class") for u in units.values()]
    simulated = f"{len(run.graph.get('nodes') or [])} of {len(units)}"
    skipped = [f"{n} {label}" for n, label in ((classes.count("done"), "already done"),
                                               (classes.count("void"), "cancelled or duplicate")) if n]
    if skipped:
        simulated += f" ({' and '.join(skipped)}, not simulated)"
    lines += [f"- Ticket: {_text(run.root)}, {_text(issue.get('summary') or 'no summary')}",
              f"- Date: {_text(fetched[:10])}",
              f"- Snapshot taken: {_text(fetched)}",
              f"- Units simulated: {simulated}"]
    accounts = (read_json(run.dir / ".control" / "accounts.json") or {}).get("accounts") or {}
    if accounts:
        lines.append("- AWS roles:")
        for name, a in sorted(accounts.items()):
            lines.append(f"  - {name}: {a.get('arn')} (account {a.get('account_id')}, profile {a.get('profile')})")
    else:
        lines.append("- AWS: not checked, because no accounts were given")
    lines += ["", PLACEHOLDER]
    return "\n".join(lines)


def _recommended(sched) -> str:
    if sched is None:
        return "not run"
    if not sched.get("rows"):
        return "no units to schedule"
    return str(sched["recommended"])


def _summary(run: _Run) -> str:
    total = len(run.open)
    out = [f"Open findings: {total}. Dismissed: {len(run.dismissed)}."]
    if total:
        cats = sorted({f["category"] for f in run.open},
                      key=lambda c: (CATEGORIES.index(c) if c in CATEGORIES else len(CATEGORIES), c))
        rows = []
        for c in cats + [None]:
            fs = run.open if c is None else [f for f in run.open if f["category"] == c]
            counts = [sum(1 for f in fs if f["severity"] == s) for s in SEVERITIES]
            rows.append([c or "total"] + [str(n) for n in counts] + [str(len(fs))])
        out.append(_table(["category", *SEVERITIES, "total"], rows))
        llm = sum(1 for f in run.open if f.get("matched_by") == "llm")
        out.append(f"Matched by script: {total - llm} of {total} ({_pct(total - llm, total)}). "
                   f"Matched by the LLM: {llm} of {total} ({_pct(llm, total)}).")
    out.append(f"Recommended engineers: {_recommended(run.current)} with the current links, "
               f"{_recommended(run.proposed)} with the proposed links. See Engineer count for the details.")
    top = sorted(run.open, key=lambda f: (SEVERITY_RANK[f["severity"]], -len(f.get("affected") or []), f["id"]))[:3]
    if top:
        items = []
        for n, f in enumerate(top, start=1):
            extra = f" Also affects {_plural(len(f['affected']), 'more ticket')}." if f.get("affected") else ""
            items.append(f"{n}. {f['id']} ({f['severity']}) {f['category']}: {_sentence(f['detail'])}{extra}")
        out.append("Top three blockers:\n\n" + "\n".join(items))
    out.append("### Dependency graph\n\n" + _graph_block(run))
    return "\n\n".join(out)


def _graph_block(run: _Run) -> str:
    g = run.graph
    cp = g.get("critical_path") or {}
    path = _keys(cp.get("tickets") or [])
    basis = ", using estimated points" if cp.get("basis") == "estimated-points" else ""
    lines = [f"- Dependency edges between simulated tickets, after Epic links are expanded to each ticket: "
             f"{len(g.get('edges') or [])}",
             f"- Critical path: {path} ({_num(cp.get('length', 0))} points{basis})"]
    removed = [_link_line(a, b) for a, b in g.get("removed_edges") or []]
    if removed:
        lines.append(f"- Links ignored to break cycles: {', '.join(removed)}")
    graph_findings = run.of(GRAPH_CATEGORIES)
    if graph_findings:
        lines.append("- Cycle and hygiene findings, shown in full under Missing dependencies and AC and step gaps:")
        for f in graph_findings:
            draft = f" Draft fix: {_sentence(f['draft_fix'])}" if f.get("draft_fix") else ""
            lines.append(f"  - {f['id']} ({f['severity']}) {f['category']}: {_sentence(f['detail'])}{draft}")
    else:
        lines.append("- Cycle and hygiene findings: none")
    return "\n".join(lines)


def _fallback_stub(run: _Run, f: dict) -> str:
    ticket = f["tickets"][0] if f["tickets"] else run.root
    units = run.graph.get("units") or {}
    parent = (units[ticket].get("epic") or run.root) if ticket in units else ticket
    return "\n".join([f"- {f['id']}, for {_keys(f['tickets'])}:", "  - type: Story", f"  - parent: {parent}",
                      "  - summary: fill this in, using the finding below", "  - AC: fill this in"])


def _stub(n: int, stub: dict) -> str:
    lines = [f"- Stub {n}:", f"  - type: {_text(stub.get('type') or '')}", f"  - parent: {stub.get('parent')}",
             f"  - summary: {_text(stub.get('summary') or '')}"]
    ac = stub.get("ac") or []
    if ac:
        lines += ["  - AC:"] + [f"    - {_text(item)}" for item in ac]
    else:
        lines.append("  - AC: none given")
    return "\n".join(lines)


def _finding_links(run: _Run, skip: set) -> list:
    out = []
    for a, b, fs in run.dependency_links(("script", "llm")):
        if (a, b) in skip:
            continue
        ids = ", ".join(f["id"] for f in fs)
        llm = ", matched by the LLM, so check it first" if all(f["matched_by"] == "llm" for f in fs) else ""
        out.append(f"{_link_line(a, b)} ({ids}{llm})")
    return out


def _jira_actions(run: _Run) -> str:
    actions = run.state.get("jira_actions") or {}
    if any(actions.get(k) for k in ("links", "stubs", "ac_rewrites")):
        pairs = sorted({(l["from"], l["to"]) for l in actions.get("links") or []} - run.dismissed_links(),
                       key=lambda ab: (_natural(ab[0]), _natural(ab[1])))
        links = _bullets([_link_line(a, b) for a, b in pairs])
        extra = _finding_links(run, set(pairs))
        if extra:
            links += "\n\nLinks from the findings that the drafted actions leave out:\n\n" + _bullets(extra)
        stubs = [_stub(n, st) for n, st in enumerate(actions.get("stubs") or [], start=1)]
        rewrites = []
        for r in sorted(actions.get("ac_rewrites") or [], key=lambda r: _natural(r["ticket"])):
            rewrites += _multiline(r["ticket"], r["text"])
        return "\n\n".join([
            "### Links to add\n\n" + links,
            "### Missing tickets to create\n\n" + ("\n".join(stubs) if stubs else "None."),
            "### AC rewrites\n\n" + ("\n".join(rewrites) if rewrites else "None."),
        ])
    stubs = [_fallback_stub(run, f) for f in run.of(("missing-ticket",))]
    incorrect = run.of(("incorrect-ac",))
    rewrites = []
    for f in (f for f in incorrect if f.get("draft_fix") and str(f["draft_fix"]).strip()):
        ticket = f["tickets"][0] if f["tickets"] else "unknown"
        rewrites += _multiline(f"{ticket} ({f['id']})", f["draft_fix"])
    undrafted = [f["id"] for f in incorrect if not (f.get("draft_fix") and str(f["draft_fix"]).strip())]
    rewrite_text = "\n".join(rewrites) if rewrites else "None."
    if undrafted:
        rewrite_text += f"\n\nIncorrect AC findings with no drafted rewrite yet: {', '.join(undrafted)}."
    return "\n\n".join([
        "No Jira actions were drafted, so these come straight from the findings. Fill in each stub before you "
        "create it.",
        "### Links to add\n\n" + _bullets(_finding_links(run, set())),
        "### Missing tickets to create\n\n" + ("\n".join(stubs) if stubs else "None."),
        "### AC rewrites\n\n" + rewrite_text,
    ])


def _schedule_table(sched) -> str:
    rows = []
    for r in sched["rows"]:
        n = f"{r['n']} (recommended)" if r["n"] == sched["recommended"] else str(r["n"])
        rows.append([n, _num(r["makespan"]), _num(r["idle"]), f"{round(r['utilization'] * 100)}%",
                     str(len(r["collisions"]))])
    return _table(["N", "makespan", "idle", "utilization", "collisions"], rows)


def _collisions(run: _Run, sched) -> str:
    row = next(r for r in sched["rows"] if r["n"] == sched["recommended"])
    items = sorted({(c["a"], c["b"], c["catalog_id"]) for c in row["collisions"]},
                   key=lambda c: (_natural(c[0]), _natural(c[1]), c[2]))
    touches = run.state.get("touches") or {}

    def writes(ticket: str) -> set:
        return {run.matches.get(i, i) for i in (touches.get(ticket) or {}).get("writes") or []}

    lines = []
    for a, b, cid in items:
        name = run.entry_name(cid)
        wa, wb = cid in writes(a), cid in writes(b)
        if wa == wb:
            lines.append(f"{a} and {b} may run at the same time and both change {name}")
        else:
            writer, user = (a, b) if wa else (b, a)
            lines.append(f"{writer} changes and {user} uses {name}, and they may run at the same time")
    return f"Likely collisions at N={row['n']}:\n\n" + _bullets(lines)


def _schedule_block(run: _Run, sched, proposed: bool) -> str:
    if sched is None:
        return "The schedule was not run."
    parts = []
    if proposed:
        parts.append("Links added for this schedule, from script-matched missing dependencies:\n\n"
                     + _bullets([_link_line(a, b) for a, b in sched.get("added_links") or []]))
        parts.append("Links skipped because they would make a cycle:\n\n"
                     + _bullets([_link_line(a, b) for a, b in sched.get("skipped_links") or []]))
        nodes = set(run.graph.get("nodes") or [])
        outside = [_link_line(a, b) for a, b, _ in run.dependency_links(("script",))
                   if a not in nodes or b not in nodes]
        parts.append("Links that involve a ticket outside the simulated tree are not simulated, so they are not in "
                     "this schedule:\n\n" + _bullets(outside))
    if not sched.get("rows"):
        parts.append("No units to schedule.")
        return "\n\n".join(parts)
    parts.append(_schedule_table(sched))
    length = _num(sched["rows"][0]["critical_path"])
    if proposed:
        parts.append(f"Critical path: {length} points.")
    else:
        tickets = _keys((run.graph.get("critical_path") or {}).get("tickets") or [])
        parts.append(f"Critical path: {length} points ({tickets}).")
    parts.append(_collisions(run, sched))
    return "\n\n".join(parts)


def _engineer_count(run: _Run) -> str:
    estimated = any((s or {}).get("basis") == "estimated-points" for s in (run.current, run.proposed))
    basis = ("Durations are story points. Some tickets have no points, so their durations are estimates."
             if estimated else "Durations are story points.")
    llm_links = [f"{_link_line(a, b)} ({', '.join(f['id'] for f in fs)})"
                 for a, b, fs in run.dependency_links(("llm",))]
    return "\n\n".join([
        basis,
        "### Current links\n\n" + _schedule_block(run, run.current, False),
        "### With the proposed links\n\n" + _schedule_block(run, run.proposed, True),
        "### LLM-matched links\n\nThese links come from LLM-matched missing dependencies. They are not included "
        "in the proposed schedule.\n\n" + _bullets(llm_links),
        "### How to read this\n\n" + DISCLAIMER,
    ])


def _could_not_verify(run: _Run) -> str:
    out = _findings(run.of(SECTIONS["could_not_verify"]))
    diff = read_json(run.dir / "catalog-diff.json") or {}
    bad = [f"{run.entry_name(b['catalog_id'])}: {_text(b.get('evidence'))}, {_text(b.get('reason'))}"
           for b in diff.get("bad_declarations") or []]
    if bad:
        out += "\n\n### Code declarations that failed the check\n\n" + _bullets(sorted(bad))
    return out


def _assumptions(run: _Run) -> str:
    assumed = []
    for ticket in sorted(run.state.get("assumptions") or {}, key=_natural):
        for a in sorted(run.state["assumptions"][ticket], key=lambda a: a.get("catalog_id") or ""):
            line = (f"{ticket} assumed {run.entry_name(a['catalog_id'])} is ready{_attrs(a.get('required_attrs'))}: "
                    + _sentence(a.get("reason") or "no reason given"))
            if a.get("evidence"):
                line += f" Evidence: {_evidence([a['evidence']])}."
            assumed.append(line)
    estimates = run.state.get("estimates") or {}
    units = run.graph.get("units") or {}
    est = []
    for k in sorted((k for k in run.graph.get("nodes") or [] if units[k].get("points_estimated")), key=_natural):
        line = (f"{k}: no points in Jira, so the graph used {_num(units[k]['points'])}, the median of the pointed "
                "tickets.")
        e = estimates.get(k)
        if isinstance(e, (int, float)) and not isinstance(e, bool) and e > 0:
            line += f" The engineer estimated {_num(e)}, which the schedule used."
        else:
            line += " The schedule used the same number."
        est.append(line)
    external = (read_json(run.dir / "external.json") or {}).get("outputs") or []
    basis_text = {"ac": "its AC", "summary": "its summary"}
    inferred = [f"{_text(o['ticket'])} provides {run.entry_name(o['catalog_id'])}{_attrs(o.get('attrs'))}, inferred from "
                f"{basis_text.get(o.get('basis'), o.get('basis') or 'unknown')}."
                for o in sorted(external, key=lambda o: (_natural(o["ticket"]), o["catalog_id"]))]
    added = []
    for eid, e in sorted(run.new_entries.items()):
        line = f"{_text(eid)} {_text(e['key'])} ({_text(e['kind'])}), added by {_text(e.get('ticket'))}"
        line += f": {_sentence(e['description'])}" if (e.get("description") or "").strip() else "."
        if eid in run.matches:
            line += f" The LLM matched it to {run.entry_name(run.matches[eid])}."
        else:
            line += " It matched no catalog entry."
        added.append(line)
    diff = read_json(run.dir / "catalog-diff.json")
    if diff is None:
        single_text = split_text = "No catalog diff was recorded."
    else:
        single_text = _bullets([run.entry_name(c) for c in sorted(diff.get("single_run") or [])])
        split_text = _bullets([f"{s['ticket']} {s['kind']}: run 1 had {_keys(s['run1'])}; run 2 had {_keys(s['run2'])}"
                               for s in sorted(diff.get("split_merge") or [],
                                               key=lambda s: (_natural(s["ticket"]), s["kind"]))])
    return "\n\n".join([
        "### What engineers assumed\n\n" + _bullets(assumed),
        "### Estimated points\n\n" + _bullets(est),
        "### Outputs inferred for done or outside tickets\n\n" + _bullets(inferred),
        "### Catalog entries added by engineers\n\n" + _bullets(added),
        "### Catalog entries seen in only one of the two catalog runs\n\n" + single_text,
        "### Tickets where the two catalog runs split or merged entries differently\n\n" + split_text,
    ])


def _dismissed(run: _Run) -> str:
    out = []
    if run.dismissed:
        n = len(run.dismissed)
        out.append("<details>\n"
                   f"<summary>{n} dismissed finding{'s' if n != 1 else ''}, listed in {run.dismissed_name}</summary>"
                   "\n\n" + _findings(run.dismissed) + "\n\n</details>")
    else:
        out.append(f"None. To dismiss a false positive, add a line `- <fingerprint>` to {run.dismissed_name} in "
                   "the tabletops folder.")
    found = {f["fingerprint"] for f in run.dismissed}
    stale = sorted(run.dismissed_fps - found)
    if stale:
        out.append("These dismissed fingerprints matched no finding in this run:\n\n"
                   + _bullets([_code(fp) for fp in stale]))
    return "\n\n".join(out)


def _records(path: Path) -> list:
    if not path.exists():
        return []
    out = []
    for line in path.read_text().split("\n"):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def merged_audit(dir: Path) -> list:
    dir = Path(dir)
    run_path = re.compile(re.escape(str(dir)) + r"(?:/|(?![\w.-]))")

    def relative(text: str) -> str:
        return run_path.sub(lambda m: "" if m.group(0).endswith("/") else ".", text)

    def row(ts, source, seq, actor, action, result, note) -> dict:
        return {"ts": str(ts or ""), "source": source, "seq": seq if isinstance(seq, int) else 0,
                "actor": str(actor or ""), "action": str(action or ""), "result": str(result or ""),
                "note": relative(_one_line(note or ""))}

    rows = []
    for path in [dir / "setup-ledger.jsonl"] + sorted(dir.glob("runs/*/ledger.jsonl")):
        default = "setup" if path.name == "setup-ledger.jsonl" else path.parent.name
        for rec in _records(path):
            target = " ".join(str(x) for x in (rec.get("ticket"), rec.get("catalog_id")) if x)
            note = rec.get("note") or ""
            note = f"{target}: {note}" if target and note else target or note
            rows.append(row(rec.get("ts"), str(rec.get("run") or default), rec.get("seq"), rec.get("actor"),
                            rec.get("action"), rec.get("result"), note))
    for n, rec in enumerate(_records(dir / ".control" / "audit.jsonl"), start=1):
        agent = f"[{rec['agent_type']}] " if rec.get("agent_type") else ""
        rows.append(row(rec.get("ts"), "tools", n, rec.get("tool"), "call", rec.get("status"),
                        agent + str(rec.get("input_summary") or "")))
    for n, rec in enumerate(_records(dir / ".control" / "guard-audit.jsonl"), start=1):
        agent = f"[{rec['agent_type']}] " if rec.get("agent_type") else ""
        summary = str(rec.get("input_summary") or "")
        note = f"{summary}; {rec.get('reason')}" if summary else str(rec.get("reason") or "")
        rows.append(row(rec.get("ts"), "guard", n, rec.get("tool"), "guard", rec.get("decision"), agent + note))
    rows.sort(key=lambda r: (r["ts"], r["source"], r["seq"]))
    return rows


def _audit(run: _Run, rows: list) -> str:
    runs = sorted({r["source"] for r in rows} - set(SYSTEM_SOURCES))
    ledgers = ""
    if runs:
        ledgers = (f" {runs[0]} is the simulation ledger," if len(runs) == 1
                   else f" {', '.join(runs)} are the simulation ledgers,")
    out = [f"Sources: setup is the setup ledger,{ledgers} tools is every tool call, and guard is every guard "
           "decision."]
    if not rows:
        out.append("No audit records were found.")
    elif len(rows) <= AUDIT_LIMIT:
        out.append(f"Merged log, oldest first ({len(rows)} lines):\n\n"
                   + _table(["ts", "source", "seq", "actor/tool", "action", "result", "note"],
                            [[r["ts"], r["source"], str(r["seq"]), r["actor"], r["action"], r["result"], r["note"]]
                             for r in rows]))
    else:
        counts: dict = {}
        for r in rows:
            k = (r["source"], r["action"], r["result"])
            counts[k] = counts.get(k, 0) + 1
        out.append(f"The merged log has {len(rows)} lines, so this shows counts. The full log is {MERGED} in this "
                   "run's folder.\n\n"
                   + _table(["source", "action", "result", "count"],
                            [[*k, str(n)] for k, n in sorted(counts.items())]))
    guard = [r for r in rows if r["source"] == "guard"]
    allowed = sum(1 for r in guard if r["result"] == "allow")
    denied: dict = {}
    for rec in _records(run.dir / ".control" / "guard-audit.jsonl"):
        if rec.get("decision") != "allow":
            k = (str(rec.get("tool") or ""), str(rec.get("reason") or ""))
            denied[k] = denied.get(k, 0) + 1
    text = f"Guard decisions: {allowed} allowed, {len(guard) - allowed} denied."
    if denied:
        text += "\n\n" + _table(["tool", "reason", "denied"], [[*k, str(n)] for k, n in sorted(denied.items())])
    out.append(text)
    return "\n\n".join(out)


def _build(dir: Path, base: Path) -> tuple:
    run = _Run(dir, base)
    rows = merged_audit(run.dir)
    sections = {
        "header": _header(run),
        "summary": _summary(run),
        "jira_actions": _jira_actions(run),
        "engineer_count": _engineer_count(run),
        "could_not_verify": _could_not_verify(run),
        "assumptions": _assumptions(run),
        "dismissed": _dismissed(run),
        "audit": _audit(run, rows),
    }
    for name in ("missing_tickets", "missing_dependencies", "gaps", "incorrect"):
        sections[name] = _findings(run.of(SECTIONS[name]))
    text = string.Template(TEMPLATE.read_text()).substitute(sections)
    return text.replace("\u2014", "-"), rows


def render(dir: Path, base: Path) -> str:
    return _build(dir, base)[0]


def findings_index(state: dict) -> str:
    applied = ",".join(sorted(state.get("applied") or {}, key=_natural))
    lines = [f"# status\t{state.get('status', '-')}", f"# phase\t{state.get('phase', '-')}",
             f"# created_at\t{state.get('created_at', '-')}",
             f"# applied\t{applied or '-'}", f"# jira_actions\t{'yes' if 'jira_actions' in state else 'no'}"]
    for f in state.get("findings") or []:
        detail = " ".join(str(f.get("detail") or "").split())[:INDEX_DETAIL]
        lines.append("\t".join([f.get("id") or "-", f.get("category") or "-", f.get("severity") or "-",
                                 ",".join(f.get("tickets") or []) or "-", detail]))
    return "\n".join(lines)


def main(argv: list) -> None:
    if not (len(argv) == 1 or (len(argv) == 2 and argv[1] in ("--mark-complete", "--findings-index"))):
        raise TabletopError(USAGE)
    dir = resolve_dir(argv[0])
    if argv[1:] == ["--findings-index"]:
        print(findings_index(load_state(dir)))
        return
    report = dir / "report.md"
    if len(argv) == 2:
        if not report.exists():
            raise TabletopError(f"{report} is missing; render the report first")
        state = load_state(dir)
        state["status"] = "complete"
        commit_state(dir, state)
        print(f"marked complete: {dir / 'state.json'}")
        return
    text, rows = _build(dir, base_for(dir))
    merged = dir / MERGED
    if len(rows) > AUDIT_LIMIT:
        tmp = merged.with_name(MERGED + ".tmp")
        tmp.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
        os.replace(tmp, merged)
    elif merged.exists():
        merged.unlink()
    tmp = report.with_name("report.md.tmp")
    tmp.write_text(text)
    os.replace(tmp, report)
    print(report)


if __name__ == "__main__":
    cli_main(main)
