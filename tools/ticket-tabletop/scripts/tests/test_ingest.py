from __future__ import annotations

import copy
import json
from pathlib import Path

from helpers import FIXTURES, TabletopTestCase

from ingest_llm import ingest
from tabletop_lib import TabletopError

FEATURE = FIXTURES / "feature"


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
