from __future__ import annotations

import contextlib
import io
import json
import unittest

from helpers import TabletopTestCase
import compare_runs

ROWS = [{"gap": "g", "category": "cycle", "tickets": ["A-1", "A-2"]}]


class CompareRunsTest(TabletopTestCase):
    def run_dir(self, name, findings, keys=None):
        d = self.root / name
        d.mkdir()
        (d / "state.json").write_text(json.dumps({"findings": findings}))
        if keys is not None:
            (d / "catalog.json").write_text(
                json.dumps({"entries": {
                    "C-%03d" % i: {"kind": "x", "key": k}
                    for i, k in enumerate(keys, 1)}}))
        return str(d)

    def expected(self, rows=ROWS):
        p = self.root / "expected.json"
        p.write_text(json.dumps(rows))
        return str(p)

    def call(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = compare_runs.main(list(args))
        return code, out.getvalue()

    def hit(self, cat="cycle"):
        return [{"category": cat, "tickets": ["A-1"], "affected": ["A-2"]}]

    def test_found_in_all_runs(self):
        dirs = [self.run_dir("r%d" % i, self.hit(), ["k1"]) for i in range(3)]
        code, out = self.call(self.expected(), *dirs)
        self.assertEqual(code, 0)
        self.assertIn("3/3  cycle  A-1,A-2  g", out)

    def test_found_in_one_of_three_fails(self):
        dirs = [self.run_dir("r0", self.hit(), ["k1", "k2"]),
                self.run_dir("r1", [], ["k1"]),
                self.run_dir("r2", [], ["k1"])]
        code, out = self.call(self.expected(), *dirs)
        self.assertEqual(code, 1)
        self.assertIn("1/3  cycle", out)
        self.assertIn("only in some runs: k2", out)

    def test_single_run_must_find(self):
        d = self.run_dir("r0", self.hit())
        self.assertEqual(self.call(self.expected(), d)[0], 0)
        d2 = self.run_dir("r1", [])
        self.assertEqual(self.call(self.expected(), d2)[0], 1)

    def test_alt_matching(self):
        dirs = [self.run_dir("r%d" % i, self.hit("couldnt-verify")) for i in range(2)]
        self.assertEqual(self.call(self.expected(), *dirs)[0], 1)
        code, out = self.call(self.expected(), "--alt", "cycle=couldnt-verify", *dirs)
        self.assertEqual(code, 0)
        self.assertIn("via alt: couldnt-verify x2", out)

    def test_catalog_entries_as_list(self):
        d = self.root / "lst"
        d.mkdir()
        (d / "catalog.json").write_text(json.dumps({"entries": [{"key": "k"}]}))
        self.assertEqual(compare_runs.catalog_keys(d), {"k"})

    def test_missing_state_json(self):
        d = self.root / "empty"
        d.mkdir()
        self.assertEqual(self.call(self.expected(), str(d))[0], 2)

    def test_usage_error(self):
        self.assertEqual(self.call()[0], 2)


if __name__ == "__main__":
    unittest.main()
