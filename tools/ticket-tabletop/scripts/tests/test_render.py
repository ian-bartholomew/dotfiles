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
from render_report import HEADINGS, main as render_main, render
from schedule import schedule
from tabletop_lib import Ledger, atomic_write_json, chain_append, load_severity, load_state, read_json
from verify_audit import PLACEHOLDER

FEATURE = FIXTURES / "feature"
GOLDEN = FEATURE / "expected-report.md"
SCRIPT = SKILL / "scripts" / "render_report.py"
TABLE = load_severity(SKILL)
EVENTS_ENTRY = {"kind": "s3-bucket", "key": "dev/us-east-1/-/s3-bucket/processed-events",
                "description": "bucket for processed events"}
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
                          "producer": None, "detail": "AC 2 asks for KMS, but FAKE-15 builds the bucket with AES"}]}))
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
            "fixes": fixes, "jira_actions": {"links": [], "stubs": [], "ac_rewrites": []}}))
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


class RenderMinimalTests(TabletopTestCase):
    def setUp(self):
        super().setUp()
        self.base = self.root / "tabletops"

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
