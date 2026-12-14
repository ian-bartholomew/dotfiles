#!/usr/bin/env python3
"""Tests for upsert.py. Run: python3 test_upsert.py"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("upsert.py")

SECTION_V1 = "## Start of Day\n\n<!-- sod:begin generated=v1 -->\n\n- one\n\n<!-- sod:end -->\n"
SECTION_V2 = "## Start of Day\n\n<!-- sod:begin generated=v2 -->\n\n- two\n- three\n\n<!-- sod:end -->\n"
STANDUP = "## Daily Standup\n\n<!-- standup:start -->\n- did things\n<!-- standup:end -->\n"


class UpsertTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.note = self.dir / "note.md"
        self.section = self.dir / "section.md"

    def tearDown(self):
        self.tmp.cleanup()

    def run_upsert(self, note_text: str | None, section_text: str, note: Path | None = None):
        if note_text is not None:
            self.note.write_text(note_text)
        self.section.write_text(section_text)
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--note", str(note or self.note), "--section", str(self.section)],
            capture_output=True,
            text=True,
        )

    def test_first_run_appends_with_blank_line(self):
        r = self.run_upsert("# Monday\n", SECTION_V1)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("appended", r.stdout)
        self.assertEqual(self.note.read_text(), "# Monday\n\n" + SECTION_V1)

    def test_append_adds_missing_trailing_newline(self):
        r = self.run_upsert("# Monday", SECTION_V1)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.note.read_text(), "# Monday\n\n" + SECTION_V1)

    def test_rerun_replaces_in_place_and_keeps_surrounding_text(self):
        before = "# Monday\n\n" + SECTION_V1 + "\n" + STANDUP
        r = self.run_upsert(before, SECTION_V2)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("replaced", r.stdout)
        self.assertEqual(self.note.read_text(), "# Monday\n\n" + SECTION_V2 + "\n" + STANDUP)

    def test_rerun_is_idempotent(self):
        self.run_upsert("# Monday\n", SECTION_V1)
        first = self.note.read_text()
        r = self.run_upsert(None, SECTION_V1)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.note.read_text(), first)

    def test_replace_without_heading_only_swaps_marker_block(self):
        before = "# Monday\n\nnotes\n<!-- sod:begin generated=old -->\n- old\n<!-- sod:end -->\ntail\n"
        r = self.run_upsert(before, SECTION_V2)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.note.read_text(), "# Monday\n\nnotes\n" + SECTION_V2 + "tail\n")

    def test_duplicate_markers_refuse_and_leave_note_alone(self):
        before = SECTION_V1 + SECTION_V1
        r = self.run_upsert(before, SECTION_V2)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(self.note.read_text(), before)

    def test_unterminated_marker_refuses(self):
        before = "## Start of Day\n\n<!-- sod:begin generated=x -->\n- dangling\n"
        r = self.run_upsert(before, SECTION_V2)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(self.note.read_text(), before)

    def test_malformed_section_refuses(self):
        r = self.run_upsert("# Monday\n", "## Start of Day\n\nno markers\n")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.note.read_text(), "# Monday\n")

    def test_relative_note_path_refuses(self):
        r = self.run_upsert("# Monday\n", SECTION_V1, note=Path("raw/daily_notes/note.md"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("absolute", r.stderr)

    def test_heading_with_trailing_space_is_replaced_not_duplicated(self):
        before = "# Monday\n\n## Start of Day  \n\n<!-- sod:begin generated=old -->\n- old\n<!-- sod:end -->\n"
        r = self.run_upsert(before, SECTION_V2)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.note.read_text().count("## Start of Day"), 1)

    def test_crlf_outside_block_round_trips(self):
        before = "# Monday\r\n\r\n" + SECTION_V1.replace("\n", "\r\n") + "\r\n" + STANDUP.replace("\n", "\r\n")
        self.note.write_bytes(before.encode())
        r = self.run_upsert(None, SECTION_V2)
        self.assertEqual(r.returncode, 0, r.stderr)
        expected = "# Monday\r\n\r\n" + SECTION_V2 + "\r\n" + STANDUP.replace("\n", "\r\n")
        self.assertEqual(self.note.read_bytes().decode(), expected)

    def test_symlinked_note_writes_through_to_target(self):
        target = self.dir / "real.md"
        target.write_text("# Monday\n")
        link = self.dir / "link.md"
        link.symlink_to(target)
        r = self.run_upsert(None, SECTION_V1, note=link)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(link.is_symlink())
        self.assertIn("sod:begin", target.read_text())

    def test_missing_section_file_is_exit_2(self):
        self.note.write_text("# Monday\n")
        r = subprocess.run(
            [sys.executable, str(SCRIPT), "--note", str(self.note), "--section", str(self.dir / "nope.md")],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(self.note.read_text(), "# Monday\n")

    def test_missing_note_refuses(self):
        r = self.run_upsert(None, SECTION_V1, note=self.dir / "nope.md")
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()
