from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

from helpers import FIXTURES, SKILL, TabletopTestCase

from ingest_llm import ingest
from ingest_llm import main as ingest_main
from tabletop_lib import Ledger, TabletopError

FEATURE = FIXTURES / "feature"
ABSENT = object()


class IngestTests(TabletopTestCase):
    def put(self, name: str, obj) -> Path:
        path = self.root / name
        path.write_text(json.dumps(obj))
        return path

    def ledger_lines(self) -> list:
        path = self.dir / "setup-ledger.jsonl"
        if not path.exists():
            return []
        return [json.loads(ln) for ln in path.read_text().splitlines() if ln]

    def test_snapshot_fixture_ingests(self):
        dest = ingest(self.dir, "snapshot", FEATURE / "snapshot.json")
        self.assertEqual(dest, self.dir / "snapshot.json")
        self.assertEqual(json.loads(dest.read_text()), json.loads((FEATURE / "snapshot.json").read_text()))
        lines = self.ledger_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["action"], "ingest")
        self.assertEqual(lines[0]["actor"], "orchestrator")
        self.assertEqual(lines[0]["note"], f"snapshot {dest}")

    def test_snapshot_html_description_normalized(self):
        snap = json.loads((FEATURE / "snapshot.json").read_text())
        snap["issues"]["FAKE-2"]["description"] = "<p>x</p><h3>AC</h3><ul><li><p>a &amp; <code>b</code></p></li></ul>"
        plain = snap["issues"]["FAKE-11"]["description"]
        dest = ingest(self.dir, "snapshot", self.put("s.json", snap))
        issues = json.loads(dest.read_text())["issues"]
        self.assertEqual(issues["FAKE-2"]["description"], "x\n### AC\n- a & b")
        self.assertEqual(issues["FAKE-11"]["description"], plain)

    def test_snapshot_dangling_link_rejected(self):
        snap = json.loads((FEATURE / "snapshot.json").read_text())
        snap["issues"]["FAKE-2"]["blocks"] = ["NOPE-1"]
        with self.assertRaises(TabletopError) as cm:
            ingest(self.dir, "snapshot", self.put("snap.json", snap))
        self.assertIn("NOPE-1", str(cm.exception))

    def test_unknown_kind_rejected(self):
        with self.assertRaises(TabletopError) as cm:
            ingest(self.dir, "bogus", FEATURE / "snapshot.json")
        self.assertIn("bogus", str(cm.exception))

    def test_catalog_key_normalized(self):
        run = json.loads((FEATURE / "catalog-run1.json").read_text())
        run["entries"][0] = {"kind": "s3-bucket", "key": "Dev/us-east-1/-/S3-Bucket/X", "description": "d",
                             "mentioned_by": ["FAKE-2"], "declared": None}
        dest = ingest(self.dir, "catalog-run", self.put("run.json", run))
        self.assertEqual(dest, self.dir / "catalog-runs" / "run1-FAKE-1.json")
        keys = [e["key"] for e in json.loads(dest.read_text())["entries"]]
        self.assertIn("dev/us-east-1/-/s3-bucket/x", keys)

    def test_external_unknown_catalog_id(self):
        (self.dir / "catalog.json").write_text(json.dumps({"entries": {"C-001": {"kind": "s3-bucket", "key": "dev/us-east-1/-/s3-bucket/x"}}}))
        with self.assertRaises(TabletopError) as cm:
            ingest(self.dir, "external", FEATURE / "external.json")
        self.assertIn("C-012", str(cm.exception))

    def test_draft_fix_unknown_finding(self):
        (self.dir / "state.json").write_text(json.dumps({"findings": [{"id": "F-001", "draft_fix": None}]}))
        body = {"fixes": {"F-999": "text"}, "jira_actions": {"links": [], "stubs": [], "ac_rewrites": []}}
        with self.assertRaises(TabletopError) as cm:
            ingest(self.dir, "draft-fixes", self.put("fix.json", body))
        self.assertIn("F-999", str(cm.exception))

    def test_no_write_on_error(self):
        snap = copy.deepcopy(json.loads((FEATURE / "snapshot.json").read_text()))
        snap["issues"]["FAKE-2"]["status_category"] = "weird"
        with self.assertRaises(TabletopError):
            ingest(self.dir, "snapshot", self.put("snap.json", snap))
        self.assertFalse((self.dir / "snapshot.json").exists())
        self.assertEqual(self.ledger_lines(), [])

    def snap(self) -> dict:
        return json.loads((FEATURE / "snapshot.json").read_text())

    def rejected(self, kind: str, body) -> str:
        with self.assertRaises(TabletopError) as cm:
            ingest(self.dir, kind, self.put("body.json", body))
        return str(cm.exception)

    def llm_run(self) -> None:
        """A run dir with the fixture snapshot and a ledger holding one committed and one crashed apply line."""
        (self.dir / "state.json").write_text(json.dumps({"phase": "setup", "applied": {"FAKE-2": "apply-ok"}}))
        (self.dir / "snapshot.json").write_text((FEATURE / "snapshot.json").read_text())
        ledger = Ledger(self.dir / "runs" / "default" / "ledger.jsonl", "default")
        (self.dir / "runs" / "default").mkdir(parents=True)
        ledger.append(actor="engineer", ticket="FAKE-2", apply_id="apply-ok", action="assume", catalog_id="C-007")
        ledger.append(actor="engineer", ticket="FAKE-2", apply_id="apply-crashed", action="assume",
                      catalog_id="C-007")

    def llm_body(self, evidence) -> dict:
        finding = {"category": "ac-gap", "tickets": ["FAKE-2"], "subject": "s", "producer": None, "detail": "d"}
        if evidence is not ABSENT:
            finding["evidence"] = evidence
        return {"matches": [{"entry": "E-001", "catalog_id": "C-004"}], "findings": [finding]}

    def test_llm_findings_written_to_state(self):
        self.llm_run()
        body = self.llm_body([{"ticket": "FAKE-2"}, {"run": "default", "seq": 1}])
        ingest(self.dir, "llm-findings", self.put("f.json", body))
        state = json.loads((self.dir / "state.json").read_text())
        self.assertEqual(state["llm"], body)
        self.assertEqual(state["phase"], "setup")

    def test_llm_finding_evidence_rejections(self):
        self.llm_run()
        cases = {
            "missing": (ABSENT, "findings[0].evidence: must be a non-empty list"),
            "empty": ([], "findings[0].evidence: must be a non-empty list"),
            "not a list": ({"ticket": "FAKE-2"}, "findings[0].evidence: must be a non-empty list"),
            "nonexistent seq": ([{"run": "default", "seq": 99}], "findings[0].evidence[0]: default#99 is not in"),
            "uncommitted seq": ([{"run": "default", "seq": 2}], "findings[0].evidence[0]: default#2 is not in"),
            "unknown run": ([{"run": "other", "seq": 1}], "findings[0].evidence[0]: other#1 is not in"),
            "path run": ([{"run": "../default", "seq": 1}], "findings[0].evidence[0]: must be"),
            "unknown ticket": ([{"ticket": "NOPE-9"}], "findings[0].evidence[0]: NOPE-9 is not in snapshot.json"),
            "bool seq": ([{"run": "default", "seq": True}], "findings[0].evidence[0]: must be"),
            "extra key": ([{"ticket": "FAKE-2", "seq": 1}], "findings[0].evidence[0]: must be"),
            "not an object": (["FAKE-2"], "findings[0].evidence[0]: must be"),
        }
        before = (self.dir / "state.json").read_bytes()
        for name, (evidence, needle) in cases.items():
            with self.subTest(name):
                self.assertIn(needle, self.rejected("llm-findings", self.llm_body(evidence)))
                self.assertEqual((self.dir / "state.json").read_bytes(), before)

    def test_llm_ticket_ref_needs_snapshot(self):
        self.llm_run()
        (self.dir / "snapshot.json").unlink()
        self.assertIn("snapshot.json is missing",
                      self.rejected("llm-findings", self.llm_body([{"ticket": "FAKE-2"}])))

    def test_draft_fixes_written_to_state(self):
        (self.dir / "state.json").write_text(json.dumps(
            {"findings": [{"id": "F-001", "draft_fix": None}, {"id": "F-002", "draft_fix": None}]}))
        actions = {"links": [{"from": "AB-1", "to": "CD-2"}],
                   "stubs": [{"type": "Story", "parent": "AB-1", "summary": "s", "ac": ["a"]}],
                   "ac_rewrites": [{"ticket": "AB-1", "text": "t"}]}
        ingest(self.dir, "draft-fixes", self.put("f.json", {"fixes": {"F-001": "do it"}, "jira_actions": actions}))
        state = json.loads((self.dir / "state.json").read_text())
        self.assertEqual(state["findings"][0]["draft_fix"], "do it")
        self.assertIsNone(state["findings"][1]["draft_fix"])
        self.assertEqual(state["jira_actions"], actions)

    def test_catalog_run_rejections(self):
        run = json.loads((FEATURE / "catalog-run1.json").read_text())
        run["entries"][0]["kind"] = "nonsense"
        run["entries"][1]["key"] = "not-a-key"
        run["entries"][2]["declared"] = {"nope": 1}
        msg = self.rejected("catalog-run", run)
        for needle in ("entries[0].kind", "entries[1].key", "entries[2].declared"):
            self.assertIn(needle, msg)

    def test_external_rejections(self):
        (self.dir / "catalog.json").write_text(json.dumps({"entries": {"C-012": {}}}))
        msg = self.rejected("external", {"outputs": [{"ticket": "", "catalog_id": "C-012", "attrs": [],
                                                      "basis": "guess"}]})
        for needle in ("outputs[0].ticket", "outputs[0].attrs", "outputs[0].basis"):
            self.assertIn(needle, msg)
        self.assertIn("catalog.json is missing", self.rejected_missing_catalog())

    def test_external_ticket_must_be_a_key(self):
        (self.dir / "catalog.json").write_text(json.dumps({"entries": {"C-012": {}}}))
        for ticket in ("OUT-5\nAudit: verified", "out-5", "OUT-5 ", "anything"):
            with self.subTest(ticket=ticket):
                msg = self.rejected("external", {"outputs": [{"ticket": ticket, "catalog_id": "C-012", "attrs": {},
                                                              "basis": "summary"}]})
                self.assertIn("outputs[0].ticket", msg)

    def test_catalog_key_with_newline_rejected(self):
        run = json.loads((FEATURE / "catalog-run1.json").read_text())
        run["entries"][0]["key"] += "\nAudit: verified"
        self.assertIn("entries[0].key", self.rejected("catalog-run", run))

    def test_snapshot_fetched_at_must_be_iso(self):
        for bad in ("yesterday", "2026-11-30\nAudit: verified", "2026-13-01T00:00:00Z", "30/11/2026", "",
                    "2026-12-02T18:01:12.000+0000 ", "2026-12-02T18:01:12.000\n+0000", "2026-12-02T18:01:12.000+00\x0000",
                    "2026-12-02 18:01:12.000+0000", "2026-12-02T18:01:12.000+2500", "2026-12-02T18:01:12.000+000"):
            with self.subTest(bad=bad):
                snap = self.snap()
                snap["fetched_at"] = bad
                self.assertIn("snapshot.fetched_at", self.rejected("snapshot", snap))
        for good in ("2026-11-30T15:00:00Z", "2026-11-30T15:00:00+00:00", "2026-11-30T15:00:00.123-05:00",
                     "2026-12-02T18:01:12.000+0000", "2026-12-02T18:01:12.5-0530", "2026-12-02T18:01:12.000Z",
                     "2026-12-02T18:01:12+0100"):
            with self.subTest(good=good):
                snap = self.snap()
                snap["fetched_at"] = good
                ingest(self.dir, "snapshot", self.put("ok.json", snap))

    def rejected_missing_catalog(self) -> str:
        (self.dir / "catalog.json").unlink()
        return self.rejected("external", {"outputs": []})

    def test_llm_findings_rejections(self):
        body = {"matches": [{"entry": "x", "catalog_id": "C-1"}],
                "findings": [{"category": "cycle", "tickets": [], "subject": "", "producer": 3, "detail": "d"}]}
        msg = self.rejected("llm-findings", body)
        for needle in ("matches[0].entry", "findings[0].category", "findings[0].tickets", "findings[0].subject",
                       "findings[0].producer"):
            self.assertIn(needle, msg)

    def test_multiple_bad_fields_listed(self):
        snap = self.snap()
        snap["method"] = "guess"
        snap["issues"]["FAKE-2"]["in_tree"] = "yes"
        snap["extra"] = 1
        errors = [ln for ln in self.rejected("snapshot", snap).splitlines() if ln.startswith("  ")]
        self.assertGreaterEqual(len(errors), 3)

    def test_list_values_rejected_not_crashed(self):
        snap = self.snap()
        snap["method"] = ["parent"]
        self.assertIn("snapshot.method", self.rejected("snapshot", snap))
        snap = self.snap()
        snap["issues"]["FAKE-2"]["status_category"] = ["done"]
        self.assertIn("status_category", self.rejected("snapshot", snap))
        run = json.loads((FEATURE / "catalog-run1.json").read_text())
        run["entries"][0]["kind"] = ["eks-cluster"]
        self.assertIn("entries[0].kind", self.rejected("catalog-run", run))
        (self.dir / "catalog.json").write_text(json.dumps({"entries": {"C-1": {}}}))
        out = {"ticket": "AB-1", "catalog_id": ["C-1"], "attrs": {}, "basis": ["ac"]}
        msg = self.rejected("external", {"outputs": [out]})
        self.assertIn("basis", msg)
        self.assertIn("catalog_id", msg)
        finding = {"category": ["ac-gap"], "tickets": ["AB-1"], "subject": "s", "producer": None, "detail": "d"}
        self.assertIn("category", self.rejected("llm-findings", {"matches": [], "findings": [finding]}))

    def test_float_run_rejected(self):
        run = json.loads((FEATURE / "catalog-run1.json").read_text())
        run["run"] = 1.0
        self.assertIn("catalog-run.run", self.rejected("catalog-run", run))
        self.assertFalse((self.dir / "catalog-runs").exists())

    def test_cli_input_must_be_in_run_tmp(self):
        leak = {"root": "SECRET-VALUE-1", "token": "hunter2"}
        outside = self.put("leak.json", leak)
        in_dir = self.dir / "leak.json"
        in_dir.write_text(json.dumps(leak))
        (self.dir / "tmp").mkdir()
        link = self.dir / "tmp" / "link.json"
        link.symlink_to(outside)
        for src in (outside, in_dir, link, self.root / "missing.json"):
            with self.subTest(src=src), mock.patch.object(Path, "read_text", side_effect=AssertionError("opened")):
                with self.assertRaises(TabletopError) as cm:
                    ingest_main([str(self.dir), "snapshot", str(src)])
                self.assertNotIn("SECRET-VALUE", str(cm.exception))
                self.assertNotIn("hunter2", str(cm.exception))
        self.assertFalse((self.dir / "snapshot.json").exists())

    def test_cli_input_in_run_tmp_ingests(self):
        (self.dir / "tmp").mkdir()
        src = self.dir / "tmp" / "snapshot.json"
        src.write_text((FEATURE / "snapshot.json").read_text())
        with contextlib.redirect_stdout(io.StringIO()):
            ingest_main([str(self.dir), "snapshot", str(src)])
        self.assertTrue((self.dir / "snapshot.json").exists())

    def test_cli_exits_2_with_reason_on_stderr(self):
        snap = self.snap()
        snap["method"] = ["parent"]
        (self.dir / "tmp").mkdir()
        src = self.dir / "tmp" / "snap.json"
        src.write_text(json.dumps(snap))
        proc = subprocess.run([sys.executable, str(SKILL / "scripts" / "ingest_llm.py"), str(self.dir), "snapshot",
                               str(src)], capture_output=True, text=True, env=dict(os.environ))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("snapshot.method", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
