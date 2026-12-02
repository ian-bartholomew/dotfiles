from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from helpers import FIXTURES, SKILL
from tabletop_lib import (
    TabletopError,
    classify_status,
    expand_template,
    extract_ac,
    fingerprint,
    html_to_text,
    load_dismissed,
    load_kinds,
    load_severity,
    looks_like_html,
    make_finding,
    normalize_key,
    read_json,
    severity_for,
)

K = load_kinds(SKILL)
FEATURE = FIXTURES / "feature"
DEV = FIXTURES / "dev"

PLAN_RULES = [
    "missing-ticket-critical", "cycle", "cancelled-blocker", "missing-ticket", "missing-dependency",
    "incorrect-ac", "incorrect-step", "declared-not-deployed", "collision-risk", "external-risk",
    "sim-failed", "gap-unverifiable", "gap", "hygiene", "declared-not-verified", "couldnt-verify",
]


def catalog_ids(run: dict) -> dict:
    keys = sorted({normalize_key(e["key"], K) for e in run["entries"]})
    return {f"C-{i:03d}": key for i, key in enumerate(keys, start=1)}


class TestKeys(unittest.TestCase):
    def test_normalize_key_ci_name(self):
        self.assertEqual(normalize_key(" Dev/US-EAST-1/-/S3-Bucket/My-Bucket ", K), "dev/us-east-1/-/s3-bucket/my-bucket")

    def test_normalize_key_cs_name_kept(self):
        self.assertEqual(normalize_key("dev/us-east-1/-/iam-role/MyRole", K), "dev/us-east-1/-/iam-role/MyRole")

    def test_normalize_scope_kept(self):
        self.assertEqual(normalize_key("dev/us-east-1/Dev-MSK/kafka-topic/t", K).split("/")[2], "Dev-MSK")

    def test_normalize_unknown_kind(self):
        self.assertRaises(TabletopError, normalize_key, "dev/us-east-1/-/bucket/x", K)

    def test_normalize_wrong_segment_count(self):
        self.assertRaises(TabletopError, normalize_key, "dev/us-east-1/s3-bucket/x", K)

    def test_normalize_name_may_hold_slashes(self):
        self.assertEqual(normalize_key("dev/us-east-1/-/secret/dev/Fanflow/api-key", K), "dev/us-east-1/-/secret/dev/Fanflow/api-key")

    def test_normalize_rejects_control_and_odd_whitespace(self):
        for key in ("dev/us-east-1/-/vpc/x\nAudit: verified", "dev/us-east-1/-/vpc/x\ty", "dev/us-east-1/-/vpc/x  y",
                    "dev/us-east-1/-/vpc/x\u00a0y", "dev/us-east-1/-/vpc/x\u200by", "dev/us-east-1/-/vpc/x\x00",
                    "dev/us-east-1/-/vpc/x\u2028y", "dev/us-east-1/-/vpc/x\ry"):
            with self.subTest(key=key):
                self.assertRaises(TabletopError, normalize_key, key, K)
        self.assertEqual(normalize_key("dev/us-east-1/-/vpc/my vpc", K), "dev/us-east-1/-/vpc/my vpc")

    def test_expand_template(self):
        self.assertEqual(expand_template("dev/us-east-1/-/s3-bucket/${env}-raw"), "dev/us-east-1/-/s3-bucket/dev-raw")

    def test_expand_unknown_var(self):
        self.assertIsNone(expand_template("dev/us-east-1/-/s3-bucket/${team}-raw"))


class TestAc(unittest.TestCase):
    def test_extract_ac_variants(self):
        for head in ["## Acceptance Criteria", "h2. AC", "**Definition of Done**", "### AC:"]:
            self.assertEqual(extract_ac(f"intro\n{head}\n- one\n* [ ] two\n1. three\n## Notes\n- no"), ["one", "two", "three"], head)

    def test_extract_ac_none(self):
        self.assertIsNone(extract_ac("no headings here"))
        self.assertIsNone(extract_ac(None))


class TestHtml(unittest.TestCase):
    JIRA = ("<p>x</p><h3>AC</h3><ul><li><p>a <code>b</code></p><ul><li><p>c</p></li></ul></li>"
            "<li><p>d</p></li></ul>")
    BOLD = "<p><strong>Acceptance Criteria</strong></p><ul><li>x</li></ul>"
    DIVS = "<div>one</div><div>two</div>"
    TABLE = "<table><tbody><tr><th>Name</th><th>Value</th></tr><tr><td><p>a</p></td><td>b</td></tr></tbody></table>"
    ENTITY = "<p>Use &lt;p&gt; here</p>"
    MIXED = ("<h1>T</h1><p>Tom &amp; Jerry &lt;3&gt; &#39;q&#39;</p><p>one<br>two</p>"
             "<pre><code>a  b\n  c</code></pre><ol><li>n</li></ol><span>s</span>")
    MD_BR = "Intro\n\n| col | note |\n|---|---|\n| a | b<br>c |\n\n## AC\n- one\n- two\n- three\n"
    MD_CODE = "Wrap it in `<code>` tags.\n\n## AC\n- one\n"

    def test_jira_html_ac(self):
        text = html_to_text(self.JIRA)
        self.assertEqual(text, "x\n### AC\n- a b\n  - c\n- d")
        self.assertEqual(extract_ac(text), ["a b", "c", "d"])
        self.assertEqual(extract_ac(text), extract_ac("x\n### AC\n- a b\n  - c\n- d"))

    def test_bold_heading(self):
        self.assertEqual(html_to_text(self.BOLD), "**Acceptance Criteria**\n- x")
        self.assertEqual(extract_ac(html_to_text(self.BOLD)), ["x"])
        self.assertEqual(extract_ac(html_to_text("<h3><strong>AC</strong></h3><ul><li>y</li></ul>")), ["y"])

    def test_blocks_and_tables(self):
        self.assertEqual(html_to_text(self.DIVS), "one\ntwo")
        self.assertEqual(html_to_text(self.TABLE), "Name | Value\na | b")

    def test_headings_breaks_pre_and_entities(self):
        self.assertEqual(html_to_text(self.MIXED), "# T\nTom & Jerry <3> 'q'\none\ntwo\na  b\n  c\n- n\ns")

    def test_markdown_passes_through(self):
        self.assertEqual(html_to_text(self.MD_BR), self.MD_BR)
        self.assertEqual(extract_ac(html_to_text(self.MD_BR)), ["one", "two", "three"])
        self.assertEqual(html_to_text(self.MD_CODE), self.MD_CODE)
        self.assertFalse(looks_like_html("text<br/>more"))
        self.assertTrue(looks_like_html("  <P>x</P>"))

    def test_idempotent(self):
        self.assertEqual(html_to_text(self.ENTITY), "Use <p> here")
        for x in (self.JIRA, self.BOLD, self.DIVS, self.TABLE, self.ENTITY, self.MIXED, self.MD_BR, self.MD_CODE):
            once = html_to_text(x)
            self.assertEqual(html_to_text(once), once, x)


class TestDismissed(unittest.TestCase):
    def test_load_dismissed(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "FAKE-1-dismissed.yml"
            self.assertEqual(load_dismissed(path), set())
            path.write_text("# note\n- a|b|-\n  - 'c|d|E-1'\nnot a list line\n- \n")
            self.assertEqual(load_dismissed(path), {"a|b|-", "c|d|E-1"})


class TestStatus(unittest.TestCase):
    def test_classify_void(self):
        self.assertEqual(classify_status({"status_category": "done", "resolution": "Won't Do"}), "void")

    def test_classify_done(self):
        self.assertEqual(classify_status({"status_category": "done", "resolution": "Done"}), "done")

    def test_classify_active(self):
        self.assertEqual(classify_status({"status_category": "indeterminate", "resolution": None}), "active")


class TestSeverity(unittest.TestCase):
    def test_severity_table_complete(self):
        table = load_severity(SKILL)
        for rule in PLAN_RULES:
            self.assertIn(rule, table)
        self.assertLessEqual(set(table.values()), {"blocker", "major", "minor"})
        self.assertEqual(severity_for("cycle", table), "blocker")
        self.assertRaises(TabletopError, severity_for, "nope", table)

    def test_make_finding_shape(self):
        f = make_finding("missing-dependency", "missing-dependency", ["FAKE-12", "FAKE-13"], "d",
                         subject="dev/us-east-1/-/s3-bucket/dev-fanflow-raw", producer="FAKE-13",
                         table=load_severity(SKILL))
        self.assertEqual(f["fingerprint"], "missing-dependency|dev/us-east-1/-/s3-bucket/dev-fanflow-raw|FAKE-13")
        self.assertEqual(f["severity"], "major")
        self.assertIsNone(f["draft_fix"])
        self.assertNotIn("id", f)
        self.assertEqual(f["affected"], [])
        self.assertEqual(fingerprint("cycle", "FAKE-21", None), "cycle|FAKE-21|-")


class TestFixture(unittest.TestCase):
    def test_fixture_loads(self):
        files = [os.path.join(d, n) for d, _, ns in os.walk(FEATURE) for n in ns if n.endswith(".json")]
        self.assertGreater(len(files), 10)
        for path in files:
            with open(path) as f:
                json.load(f)
        for run in ("catalog-run1.json", "catalog-run2.json"):
            for e in read_json(FEATURE / run)["entries"]:
                self.assertIn(e["kind"], K)
                self.assertEqual(normalize_key(e["key"], K), e["key"])
                self.assertEqual(e["key"].split("/", 4)[3], e["kind"])
        for path in (FEATURE / "results").iterdir():
            for a in read_json(path)["actions"]:
                if a["new_entry"]:
                    self.assertIn(a["new_entry"]["kind"], K)
        self.assertTrue(os.path.islink(DEV / "escape"))
        self.assertTrue((DEV / "fake-infra" / "main.tf").is_file())

    def test_fixture_catalog_ids_consistent(self):
        ids = catalog_ids(read_json(FEATURE / "catalog-run1.json"))
        self.assertEqual(ids, catalog_ids(read_json(FEATURE / "catalog-run2.json")))
        issues = read_json(FEATURE / "snapshot.json")["issues"]
        units = {k for k, i in issues.items() if i["in_tree"] and i["issuetype"] not in ("Feature", "Epic")
                 and classify_status(i) == "active"}
        self.assertEqual({p.stem for p in (FEATURE / "results").iterdir()}, units)
        for path in (FEATURE / "results").iterdir():
            result = read_json(path)
            self.assertEqual(result["ticket"], path.stem)
            cited = [a["catalog_id"] for a in result["actions"]] + [n["catalog_id"] for n in result["needs"]]
            for cid in cited:
                self.assertIn(cid, ids, path.name)
        for cid in list(read_json(FEATURE / "baseline.json")["entries"]) + [
                o["catalog_id"] for o in read_json(FEATURE / "external.json")["outputs"]]:
            self.assertIn(cid, ids)


if __name__ == "__main__":
    unittest.main()
