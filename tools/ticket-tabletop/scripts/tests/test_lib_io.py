from __future__ import annotations

import os
import unittest
from unittest import mock

from helpers import TabletopTestCase
from tabletop_lib import (
    Ledger,
    TabletopError,
    atomic_write_json,
    chain_append,
    chain_verify,
    resolve_dir,
)


class TestResolveDir(TabletopTestCase):
    def test_inside_base_ok(self):
        self.assertEqual(resolve_dir(str(self.dir)), self.dir.resolve())

    def test_outside_base_refused(self):
        with self.assertRaises(TabletopError):
            resolve_dir("/tmp")

    def test_symlink_escape_refused(self):
        link = self.dir / "esc"
        link.symlink_to("/etc")
        with self.assertRaises(TabletopError):
            resolve_dir(str(link))

    def test_base_itself_refused(self):
        with self.assertRaises(TabletopError):
            resolve_dir(str(self.dir.parent))

    def test_nested_dir_refused(self):
        (self.dir / "evil").mkdir()
        with self.assertRaises(TabletopError):
            resolve_dir(str(self.dir / "evil"))
        with mock.patch.dict(os.environ, {"TABLETOP_SESSION_DIR": str(self.dir)}):
            with self.assertRaises(TabletopError):
                resolve_dir(str(self.dir / "evil"))

    def test_session_dir_pins_the_run(self):
        other = self.dir.parent / "FAKE-2-2026-11-30"
        other.mkdir()
        with mock.patch.dict(os.environ, {"TABLETOP_SESSION_DIR": str(self.dir)}):
            self.assertEqual(resolve_dir(str(self.dir)), self.dir)
            with self.assertRaises(TabletopError):
                resolve_dir(str(other))
        self.assertEqual(resolve_dir(str(other)), other)

    def test_project_run_dir_ok(self):
        run = self.root / "projects" / "p1" / "tabletops" / "FAKE-1-2026-11-30"
        run.mkdir(parents=True)
        self.assertEqual(resolve_dir(str(run)), run)


class TestChain(TabletopTestCase):
    def test_first_prev_is_zeros(self):
        rec = chain_append(self.dir / "a.jsonl", {"x": 1})
        self.assertEqual(rec["prev"], "0" * 64)

    def test_verify_detects_edit(self):
        p = self.dir / "a.jsonl"
        for i in range(3):
            chain_append(p, {"i": i})
        lines = p.read_text().splitlines()
        lines[1] = lines[1].replace('"i":1', '"i":9')
        p.write_text("\n".join(lines) + "\n")
        self.assertEqual(chain_verify(p), (False, 3))

    def test_verify_missing_file_ok_empty(self):
        self.assertEqual(chain_verify(self.dir / "none.jsonl"), (True, None))


class TestLedger(TabletopTestCase):
    def test_seq_increments_and_filters_uncommitted(self):
        led = Ledger(self.dir / "l.jsonl", "default")
        self.assertEqual(led.append(action="plan"), 1)
        led.append(action="create", apply_id="apply-A-1")
        led.append(action="create", apply_id="apply-B-2")
        kept = led.entries(committed={"apply-A-1"})
        self.assertEqual([e["seq"] for e in kept], [1, 2])

    def test_atomic_write_leaves_no_tmp(self):
        atomic_write_json(self.dir / "s.json", {"a": 1})
        self.assertFalse((self.dir / "s.json.tmp").exists())


if __name__ == "__main__":
    unittest.main()
