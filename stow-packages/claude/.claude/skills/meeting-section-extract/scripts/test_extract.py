import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import extract  # noqa: E402

STANDUP = """# Platform standup

### Summary
Talked about things.

### **3. Action Items**
- [ ] **Ian:** Build the synthetic data script.
  - include table sizes
- [ ] **Kareem:** Set up the team hangout.
- [x] **Ian:** Already done thing.
- [ ] **Everyone:** Fill out the survey.
- [ ] **Update the runbook** before Friday.
- [ ] Rafael / Ian: Pair on the Dex POC.
- [ ] **Ian and Peter:** Align on the cluster module.
- [ ] **Kareem and Matt:** Book the offsite.

#### Notes under action items
- deeper heading stays inside

### **4. Decisions Made**
- Keep standup at 9:30.
"""


def make_vault(root: Path):
    m = root / "meetings"
    (m / "2026-12-07-platform-standup").mkdir(parents=True)
    (m / "2026-12-07-platform-standup" / "summary-default.md").write_text(STANDUP)
    (m / "2026-12-08-ian-kareem").mkdir()
    (m / "2026-12-08-ian-kareem" / "summary-standup.md").write_text(
        "**3. Action Items**\n- [ ] **Ian:** Trial the risk tool.\n\n## Next\n- x\n")
    (m / "2026-12-08-empty").mkdir()
    (m / "2026-12-08-empty" / "summary-default.md").write_text("## Action Items:\n\n## Other\n")
    (m / "2026-12-09-no-summary").mkdir()
    (m / "2026-12-01-old-meeting").mkdir()
    (m / "2026-12-01-old-meeting" / "summary-default.md").write_text("## Action Items\n- old\n")
    (m / "not-a-meeting").mkdir()


def run(vault: Path, *argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = extract.main([*argv, "--vault", str(vault), "--today", "2026-12-09"])
    return code, out.getvalue(), err.getvalue()


class ExtractSectionTest(unittest.TestCase):
    def test_bold_numbered_heading_and_depth(self):
        lines = extract.extract_section(STANDUP, "action items")
        self.assertIn("  - include table sizes", lines)
        self.assertIn("- deeper heading stays inside", lines)
        self.assertNotIn("- Keep standup at 9:30.", lines)

    def test_missing_vs_empty(self):
        self.assertIsNone(extract.extract_section("## Summary\nx\n", "Action Items"))
        self.assertEqual(extract.extract_section("## Action Items:\n\n## Next\n", "Action Items"), [])

    def test_prefix_match_when_no_exact(self):
        self.assertEqual(extract.extract_section(STANDUP, "Decisions"), ["- Keep standup at 9:30."])
        exact = "## Decisions Made\n- a\n## Decisions\n- b\n"
        self.assertEqual(extract.extract_section(exact, "Decisions"), ["- b"])
        self.assertIsNone(extract.extract_section("## Decisionsmade\n- a\n", "Decisions"))

    def test_bold_only_heading(self):
        lines = extract.extract_section("**3. Action Items**\n- a\n## Next\n- b\n", "Action Items")
        self.assertEqual(lines, ["- a"])


class MineFilterTest(unittest.TestCase):
    def test_filter(self):
        kept, dropped = extract.filter_mine(extract.extract_section(STANDUP, "Action Items"))
        text = "\n".join(kept)
        self.assertIn("Build the synthetic data script", text)
        self.assertIn("include table sizes", text)
        self.assertIn("Fill out the survey", text)
        self.assertIn("Update the runbook", text)  # bold emphasis is not an owner
        self.assertIn("Pair on the Dex POC", text)  # shared owner includes Ian
        self.assertIn("Align on the cluster module", text)  # "and" splits owners
        self.assertNotIn("Book the offsite", text)
        self.assertNotIn("Kareem", text)
        self.assertNotIn("Already done", text)
        self.assertEqual(dropped, 3)


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vault = Path(self.tmp.name)
        make_vault(self.vault)

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_window_and_report(self):
        code, out, err = run(self.vault, "Action Items")
        self.assertEqual(code, 0)
        self.assertIn("=== meetings/2026-12-07-platform-standup/summary-default.md ===", out)
        self.assertIn("summary-standup.md", out)  # fallback summary file
        self.assertIn("(section present but empty)", out)
        self.assertIn("Scanned 4 meetings (2026-12-03 to 2026-12-09)", out)
        self.assertIn("- 1 had no summary file", out)
        self.assertNotIn("old-meeting", out)
        self.assertIn("MISSING_SUMMARY: meetings/2026-12-09-no-summary/", err)

    def test_since_on_topic(self):
        _, out, _ = run(self.vault, "Action Items", "--since", "2026-12-01")
        self.assertIn("old-meeting", out)
        _, out, _ = run(self.vault, "Action Items", "--on", "2026-12-08", "--topic", "KAREEM")
        self.assertIn("Scanned 1 meetings", out)
        self.assertIn("Trial the risk tool", out)

    def test_missing_section_message(self):
        _, out, _ = run(self.vault, "Risks", "--on", "2026-12-07")
        self.assertIn("(no Risks section found)", out)

    def test_mine(self):
        _, out, _ = run(self.vault, "Action Items", "--mine", "--on", "2026-12-07")
        self.assertNotIn("Kareem", out)
        self.assertIn("- 3 items dropped by --mine", out)

    def test_newer_than(self):
        import os
        old = self.vault / "meetings/2026-12-07-platform-standup/summary-default.md"
        os.utime(old, (1_700_000_000, 1_700_000_000))  # 2023-11-14
        _, out, err = run(self.vault, "Action Items", "--newer-than", "2024-01-01T00:00:00")
        self.assertNotIn("platform-standup", out)
        self.assertIn("ian-kareem", out)
        self.assertIn("Scanned 3 meetings (2026-12-03 to 2026-12-09, changed after 2024-01-01T00:00:00)", out)
        self.assertIn("MISSING_SUMMARY", err)

    def test_missing_meetings_dir(self):
        code, _, err = run(self.vault / "nope", "Action Items")
        self.assertEqual(code, 1)
        self.assertIn("meetings folder not found", err)


if __name__ == "__main__":
    unittest.main()
