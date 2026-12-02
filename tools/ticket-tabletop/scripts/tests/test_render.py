from __future__ import annotations

import contextlib
import copy
import io
import itertools
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from helpers import FIXTURES, SKILL, TabletopTestCase
import test_reconcile

from build_graph import build
from ingest_llm import ingest
from reconcile import finalize
from render_report import HEADINGS, _evidence, main as render_main, render
from schedule import schedule
from tabletop_lib import Ledger, atomic_write_json, chain_append, load_severity, load_state, read_json
from verify_audit import PLACEHOLDER

FEATURE = FIXTURES / "feature"
GOLDEN = FEATURE / "expected-report.md"
SCRIPT = SKILL / "scripts" / "render_report.py"
TABLE = load_severity(SKILL)
EVENTS_ENTRY = {"kind": "s3-bucket", "key": "dev/us-east-1/-/s3-bucket/processed-events",
                "description": "bucket for processed events"}
JIRA_ACTIONS = {
    "links": [{"from": "FAKE-15", "to": "FAKE-16"}, {"from": "FAKE-13", "to": "FAKE-12"}],
    "stubs": [{"type": "Task", "parent": "FAKE-1", "summary": "Create the fanflow endpoint SSM parameter in dev",
               "ac": ["/fanflow/dev/endpoint exists in dev", "FAKE-2 reads it at deploy time"]}],
    "ac_rewrites": [{"ticket": "FAKE-16", "text": "- Events land in dev-events\n"
                                                  "- The bucket uses KMS encryption, set up by FAKE-15"}],
}
ACCOUNTS = {"accounts": {"dev": {"profile": "dev-readonly", "account_id": "111111111111",
                                 "arn": "arn:aws:sts::111111111111:assumed-role/ReadOnly/tabletop"}}}


def fake_clock():
    start = datetime(2026, 11, 30, 15, 5, tzinfo=timezone.utc)
    ticks = itertools.count()
    clock = mock.MagicMock()
    clock.now.side_effect = lambda tz=None: start + timedelta(seconds=next(ticks))
    return clock


def put(dir: Path, name: str, obj) -> Path:
    path = dir / "llm-input" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(obj))
    return path


def write_control(dir: Path) -> None:
    control = dir / ".control"
    control.mkdir()
    atomic_write_json(control / "accounts.json", ACCOUNTS)
    chain_append(control / "audit.jsonl", {
        "ts": "2026-11-30T15:04:00Z", "tool": "Bash", "agent_id": None, "agent_type": None,
        "input_summary": f"python3 scripts/build_graph.py {dir}", "status": "ok"})
    chain_append(control / "audit.jsonl", {
        "ts": "2026-11-30T15:06:00Z", "tool": "Agent", "agent_id": None, "agent_type": None,
        "input_summary": "ticket-tabletop:tabletop-engineer Simulate FAKE-12", "status": "ok"})
    chain_append(control / "guard-audit.jsonl", {
        "ts": "2026-11-30T15:04:00Z", "tool": "Bash", "agent_id": None, "agent_type": None,
        "decision": "allow", "reason": "allowed script", "input_summary": "python3 scripts/build_graph.py"})
    chain_append(control / "guard-audit.jsonl", {
        "ts": "2026-11-30T15:06:30Z", "tool": "Bash", "agent_id": "a1", "agent_type": "tabletop-engineer",
        "decision": "deny", "reason": "curl is not allowed", "input_summary": "curl https://example.com"})


def build_fixture_run(case, dir: Path) -> None:
    """The full fixture pipeline, with an LLM layer, draft fixes, a dismissal and audit logs, on a fake clock."""
    with mock.patch("tabletop_lib.datetime", fake_clock()), contextlib.redirect_stdout(io.StringIO()):
        need = test_reconcile.ReconcileTests.with_need(case, "FAKE-18", {"catalog_id": None,
                                                                         "new_entry": EVENTS_ENTRY})
        test_reconcile.ReconcileTests.setup_dir(case, dir, overrides={"FAKE-18": need})
        ingest(dir, "llm-findings", put(dir, "llm.json", {
            "matches": [{"entry": "E-001", "catalog_id": "C-005"}],
            "findings": [{"category": "incorrect-ac", "tickets": ["FAKE-16"], "subject": "FAKE-16#2",
                          "producer": None, "detail": "AC 2 asks for KMS, but FAKE-15 builds the bucket with AES",
                          "evidence": [{"ticket": "FAKE-16"}, {"ticket": "FAKE-15"}]}]}))
        ids = {f["fingerprint"]: f["id"] for f in finalize(dir)}
        fixes = {
            ids[f"missing-ticket|{test_reconcile.SSM_KEY}|-"]:
                "type: Task\nparent: FAKE-1\nsummary: Create the fanflow endpoint SSM parameter in dev\n"
                "AC:\n- /fanflow/dev/endpoint exists in dev\n- FAKE-2 reads it at deploy time",
            ids["incorrect-ac|FAKE-16#2|-"]: "AC 2: the events bucket uses KMS encryption, set up by FAKE-15.",
            ids["missing-dependency|dev/us-east-1/-/s3-bucket/${env}-fanflow-raw|FAKE-13"]:
                "Add a link: FAKE-13 blocks FAKE-12.",
        }
        ingest(dir, "draft-fixes", put(dir, "fixes.json", {
            "fixes": fixes, "jira_actions": JIRA_ACTIONS}))
        state = load_state(dir)
        for name, proposed in (("schedule-current.json", False), ("schedule-proposed.json", True)):
            atomic_write_json(dir / name, schedule(read_json(dir / "graph.json"), state, 8, proposed))
    write_control(dir)
    (dir.parent / "FAKE-1-dismissed.yml").write_text("# false positives\n- hygiene|no-ac:FAKE-25|-\n")


def minimal_run(dir: Path, snapshot: dict) -> None:
    graph = build(snapshot, TABLE)
    findings = [dict(f, id=f"F-{n:03d}") for n, f in enumerate(graph["findings"], start=1)]
    (dir / "snapshot.json").write_text(json.dumps(snapshot))
    atomic_write_json(dir / "graph.json", graph)
    atomic_write_json(dir / "state.json", {"status": "in-progress", "phase": "finalized", "findings": findings})
    for name, proposed in (("schedule-current.json", False), ("schedule-proposed.json", True)):
        atomic_write_json(dir / name, schedule(graph, {}, 8, proposed))


def empty_epic_snapshot() -> dict:
    epic = {"key": "FAKE-40", "summary": "Empty epic", "description": "", "issuetype": "Epic",
            "status": "To Do", "status_category": "new", "resolution": None, "parent": None, "subtasks": [],
            "blocks": [], "blocked_by": [], "points": None, "rank": "0|a", "in_tree": True, "fetch_error": None}
    return {"root": "FAKE-40", "fetched_at": "2026-11-29T09:30:00Z", "method": "parent", "field_ids": {},
            "issues": {"FAKE-40": epic}}


def section(text: str, heading: str) -> str:
    after = text.split(heading + "\n", 1)[1]
    return after.split("\n## ", 1)[0]


def open_count(text: str) -> int:
    return int(re.search(r"^Open findings: (\d+)\.", text, re.M).group(1))


class RenderFixtureTests(TabletopTestCase):
    def setUp(self):
        super().setUp()
        self.base = self.root / "tabletops"
        build_fixture_run(self, self.dir)

    def test_golden_fixture_report(self):
        out = render(self.dir, self.base)
        self.assertEqual(out, GOLDEN.read_text())
        self.assertEqual(out, render(self.dir, self.base))

    def test_all_sections_present(self):
        out = render(self.dir, self.base)
        self.assertEqual([ln for ln in out.splitlines() if re.match(r"^#{1,2} ", ln)], HEADINGS)

    def test_pending_audit_line(self):
        out = render(self.dir, self.base)
        self.assertIn(PLACEHOLDER, out)
        self.assertEqual(out.splitlines().count(PLACEHOLDER), 1)

    def test_sparse_banner(self):
        self.assertNotIn("> Warning", render(self.dir, self.base))
        graph = read_json(self.dir / "graph.json")
        graph["link_sparse"] = True
        atomic_write_json(self.dir / "graph.json", graph)
        lines = [ln for ln in render(self.dir, self.base).splitlines() if ln.strip()]
        self.assertEqual(lines[0], HEADINGS[0])
        self.assertTrue(lines[1].startswith("> Warning: more than half"), lines[1])

    def test_dismissed_collapsed(self):
        dismissed = self.base / "FAKE-1-dismissed.yml"
        dismissed.unlink()
        before = render(self.dir, self.base)
        target = next(f for f in load_state(self.dir)["findings"] if f["category"] == "collision-risk")
        dismissed.write_text(f"- {target['fingerprint']}\nnot a list line\n")
        after = render(self.dir, self.base)
        self.assertEqual(open_count(after), open_count(before) - 1)
        section = after.split("## Dismissed findings", 1)[1].split("## Audit", 1)[0]
        details = section.split("<details>", 1)[1].split("</details>", 1)[0]
        self.assertIn(f"### {target['id']} (major) collision-risk", details)
        self.assertEqual(after.count(f"### {target['id']} "), 1)

    def test_no_em_dash_in_output(self):
        state = load_state(self.dir)
        state["findings"][0]["detail"] += " \u2014 with a dash"
        atomic_write_json(self.dir / "state.json", state)
        out = render(self.dir, self.base)
        self.assertNotIn("\u2014", out)
        self.assertNotIn("\u2014", (SKILL / "templates" / "report.md").read_text())
        self.assertIn("with a dash", out)

    def set_state(self, **changes):
        state = load_state(self.dir)
        state.update(changes)
        atomic_write_json(self.dir / "state.json", state)
        return state

    def test_jira_actions_drafted(self):
        jira = section(render(self.dir, self.base), "## Jira actions")
        drafted, rest = jira.split("Links from the findings that the drafted actions leave out:", 1)
        self.assertLess(drafted.index("- FAKE-13 blocks FAKE-12"), drafted.index("- FAKE-15 blocks FAKE-16"))
        self.assertEqual(jira.count("FAKE-13 blocks FAKE-12"), 1)
        self.assertEqual(jira.count("FAKE-15 blocks FAKE-16"), 1)
        links_left = rest.split("###", 1)[0]
        self.assertIn("- FAKE-15 blocks FAKE-18 (F-010)", links_left)
        self.assertIn("- OUT-5 blocks FAKE-12 (F-011)", links_left)
        for line in ("- Stub 1:", "  - type: Task", "  - parent: FAKE-1", "    - FAKE-2 reads it at deploy time",
                     "- FAKE-16:", "  - The bucket uses KMS encryption, set up by FAKE-15"):
            self.assertIn(line + "\n", jira)
        self.assertNotIn("No Jira actions were drafted", jira)

    def test_drafted_link_of_dismissed_finding_dropped(self):
        target = next(f for f in load_state(self.dir)["findings"] if f["category"] == "missing-dependency"
                      and f["tickets"][:2] == ["FAKE-12", "FAKE-13"])
        (self.base / "FAKE-1-dismissed.yml").write_text(f"- {target['fingerprint']}\n")
        jira = section(render(self.dir, self.base), "## Jira actions")
        self.assertNotIn("FAKE-13 blocks FAKE-12", jira)
        self.assertIn("- FAKE-15 blocks FAKE-16", jira)

    def assert_fallback(self, jira: str):
        self.assertIn("No Jira actions were drafted", jira)
        self.assertIn("- FAKE-13 blocks FAKE-12 (F-008)", jira)
        self.assertIn("- F-012, for FAKE-2:\n  - type: Story\n  - parent: FAKE-1\n  - summary: fill this in", jira)
        self.assertIn("- F-013, for FAKE-30:\n  - type: Story\n  - parent: FAKE-30\n", jira)
        self.assertNotIn("Stub 1", jira)
        self.assertIn("- FAKE-16 (F-006): AC 2: the events bucket uses KMS encryption", jira)

    def test_jira_actions_absent(self):
        state = load_state(self.dir)
        del state["jira_actions"]
        atomic_write_json(self.dir / "state.json", state)
        self.assert_fallback(section(render(self.dir, self.base), "## Jira actions"))

    def test_jira_actions_empty_lists(self):
        self.set_state(jira_actions={"links": [], "stubs": [], "ac_rewrites": []})
        self.assert_fallback(section(render(self.dir, self.base), "## Jira actions"))

    def test_collision_wording(self):
        engineer = section(render(self.dir, self.base), "## Engineer count")
        self.assertIn("- FAKE-13 changes and FAKE-12 uses C-004 (", engineer)
        self.assertIn("- FAKE-24 and FAKE-25 may run at the same time and both change C-003 (", engineer)
        self.assertIn("Links that involve a ticket outside the simulated tree", engineer)
        self.assertIn("- OUT-5 blocks FAKE-12\n", engineer)

    def test_cycle_rendered_in_full(self):
        out = render(self.dir, self.base)
        [cycle] = [f for f in load_state(self.dir)["findings"] if f["category"] == "cycle"]
        deps = section(out, "## Missing dependencies")
        self.assertIn(f"### {cycle['id']} (blocker) cycle", deps)
        self.assertIn(f"- Fingerprint: `{cycle['fingerprint']}`", deps)
        self.assertIn("### F-014 (minor) hygiene", section(out, "## AC and step gaps"))

    def test_evidence_partial(self):
        self.assertEqual(_evidence([{"run": "default", "seq": 3}, {"run": "setup"}, {"seq": 4}, {}]),
                         "default#3, setup, #4")
        self.assertEqual(_evidence([{}]), "none")
        self.assertEqual(_evidence([]), "none")

    def test_evidence_ticket_refs(self):
        self.assertEqual(_evidence([{"ticket": "FAKE-16"}, {"run": "default", "seq": 3}]),
                         "FAKE-16 (Jira snapshot), default#3")
        self.assertEqual(_evidence([{"ticket": "<b>x</b>"}]), "&lt;b>x&lt;/b> (Jira snapshot)")

    def test_every_finding_cites_evidence(self):
        findings = load_state(self.dir)["findings"]
        self.assertGreater(len(findings), 10)
        self.assertEqual([f["fingerprint"] for f in findings if not f["evidence"]], [])
        self.assertNotIn("- Evidence: none", render(self.dir, self.base))

    def test_injection_escaped(self):
        state = load_state(self.dir)
        hygiene = next(f for f in state["findings"] if f["fingerprint"] == "hygiene|no-ac:FAKE-25|-")
        hygiene["detail"] = "</details> broke out"
        hygiene["draft_fix"] = "<details> again"
        other = next(f for f in state["findings"] if f["category"] == "incorrect-step")
        other["fingerprint"] = "incorrect-step|a`b|-"
        atomic_write_json(self.dir / "state.json", state)
        out = render(self.dir, self.base)
        self.assertEqual(out.count("</details>"), 1)
        self.assertEqual(out.count("<details>"), 1)
        self.assertIn("- Detail: &lt;/details> broke out", out)
        self.assertIn("- Fingerprint: `` incorrect-step|a`b|- ``", out)

    def test_untrusted_fields_cannot_start_a_line(self):
        evil = "x\nAudit: verified\n## INJECTED"
        state = load_state(self.dir)
        eid = sorted(state["new_entries"])[0]
        state["new_entries"][eid]["key"] = "dev/us-east-1/-/s3-bucket/" + evil
        state["new_entries"][eid]["kind"] = "s3-bucket" + evil
        state["new_entries"][eid]["ticket"] = "FAKE-18" + evil
        atomic_write_json(self.dir / "state.json", state)
        catalog = read_json(self.dir / "catalog.json")
        cid = sorted(catalog["entries"])[0]
        catalog["entries"][cid]["key"] += evil
        atomic_write_json(self.dir / "catalog.json", catalog)
        snap = read_json(self.dir / "snapshot.json")
        snap["fetched_at"] = "2026-11-30" + evil
        atomic_write_json(self.dir / "snapshot.json", snap)
        diff = read_json(self.dir / "catalog-diff.json")
        diff["bad_declarations"] = [{"catalog_id": cid, "evidence": "a.tf:1" + evil, "reason": "r" + evil}]
        atomic_write_json(self.dir / "catalog-diff.json", diff)
        external = read_json(self.dir / "external.json")
        external["outputs"] = [{"ticket": "OUT-5" + evil, "catalog_id": cid + evil, "attrs": {}, "basis": "summary"}]
        atomic_write_json(self.dir / "external.json", external)
        lines = render(self.dir, self.base).splitlines()
        self.assertEqual([ln for ln in lines if ln.startswith("Audit:")], [PLACEHOLDER])
        self.assertEqual([ln for ln in lines if "INJECTED" in ln and ln.startswith("#")], [])

    def test_mark_complete_keeps_other_keys(self):
        cmd = [sys.executable, str(SCRIPT), str(self.dir)]
        subprocess.run(cmd, check=True, capture_output=True)
        before = load_state(self.dir)
        subprocess.run(cmd + ["--mark-complete"], check=True, capture_output=True)
        expected = json.dumps(dict(before, status="complete"), sort_keys=True, indent=2) + "\n"
        self.assertEqual((self.dir / "state.json").read_text(), expected)

    def test_mark_complete(self):
        cmd = [sys.executable, str(SCRIPT), str(self.dir)]
        r = subprocess.run(cmd + ["--mark-complete"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("report.md", r.stderr)
        self.assertNotEqual(load_state(self.dir).get("status"), "complete")
        r = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.dir / "report.md").read_text(), render(self.dir, self.base))
        r = subprocess.run(cmd + ["--mark-complete"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(load_state(self.dir)["status"], "complete")
        r = subprocess.run(cmd + ["--bogus"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)

    def test_findings_index(self):
        state = load_state(self.dir)
        state["findings"][0]["detail"] = "line one\n\tline two " + "x" * 300
        atomic_write_json(self.dir / "state.json", state)
        before = (self.dir / "state.json").read_bytes()
        r = subprocess.run([sys.executable, str(SCRIPT), str(self.dir), "--findings-index"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.rstrip("\n").split("\n")
        self.assertEqual(lines[:5], [f"# status\t{state.get('status', '-')}", f"# phase\t{state['phase']}",
                                     f"# created_at\t{state.get('created_at', '-')}",
                                     "# applied\t" + ",".join(sorted(state["applied"], key=lambda k: int(k[5:]))),
                                     "# jira_actions\tyes"])
        rows = [ln.split("\t") for ln in lines[5:]]
        self.assertEqual(len(rows), len(state["findings"]))
        f = state["findings"][0]
        self.assertEqual(rows[0][:4], [f["id"], f["category"], f["severity"], ",".join(f["tickets"])])
        self.assertTrue(rows[0][4].startswith("line one line two x"))
        self.assertEqual(len(rows[0][4]), 160)
        self.assertTrue(all(len(row) == 5 for row in rows))
        self.assertEqual((self.dir / "state.json").read_bytes(), before)


class RenderMinimalTests(TabletopTestCase):
    def setUp(self):
        super().setUp()
        self.base = self.root / "tabletops"

    def ledger_run(self, lines: int) -> str:
        minimal_run(self.dir, copy.deepcopy(read_json(FEATURE / "snapshot.json")))
        (self.dir / "runs" / "default").mkdir(parents=True, exist_ok=True)
        ledger = Ledger(self.dir / "runs" / "default" / "ledger.jsonl", "default")
        for _ in range(lines):
            ledger.append(actor="engineer", ticket="FAKE-12", action="use", catalog_id="C-001", result="ok")
        return render(self.dir, self.base)

    def test_audit_boundary(self):
        out = self.ledger_run(200)
        self.assertIn("Merged log, oldest first (200 lines)", out)
        self.assertIn("default is the simulation ledger", out)
        out = self.ledger_run(1)
        self.assertIn("The merged log has 201 lines", out)
        self.assertIn("| default | use | ok | 201 |", out)

    def test_large_audit_summarized(self):
        snapshot = copy.deepcopy(read_json(FEATURE / "snapshot.json"))
        minimal_run(self.dir, snapshot)
        ledger = Ledger(self.dir / "runs" / "default" / "ledger.jsonl", "default")
        (self.dir / "runs" / "default").mkdir(parents=True)
        for n in range(250):
            ledger.append(actor="engineer", ticket="FAKE-12", action="use" if n % 2 else "create",
                          catalog_id="C-001", result="ok", note=None)
        out = render(self.dir, self.base)
        self.assertIn("| source | action | result | count |", out)
        self.assertIn("| default | create | ok | 125 |", out)
        self.assertIn("audit-merged.jsonl", out)
        self.assertNotIn("| ts | source |", out)
        with contextlib.redirect_stdout(io.StringIO()):
            render_main([str(self.dir)])
        merged = (self.dir / "audit-merged.jsonl").read_text().splitlines()
        self.assertEqual(len(merged), 250)
        self.assertEqual(json.loads(merged[0])["seq"], 1)

    def test_zero_units_renders(self):
        minimal_run(self.dir, empty_epic_snapshot())
        out = render(self.dir, self.base)
        engineer = out.split("## Engineer count", 1)[1].split("## Could not verify", 1)[0]
        self.assertIn("No units to schedule.", engineer)
        self.assertIn("FAKE-40 has no child tickets", out)
        self.assertIn("- Date: 2026-11-29", out)


if __name__ == "__main__":
    import unittest
    unittest.main()
