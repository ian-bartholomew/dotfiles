from __future__ import annotations

import copy
import json
import subprocess
import sys

from helpers import SKILL, TabletopTestCase
import test_reconcile

from reconcile import finalize
from schedule import schedule
from tabletop_lib import read_json

SCRIPT = SKILL / "scripts" / "schedule.py"
EMPTY_G = {"nodes": [], "units": {}, "edges": [], "topo": []}


def graph(points, edges=(), estimated=()):
    keys = sorted(points)
    return {"nodes": keys, "edges": [list(e) for e in edges], "topo": keys,
            "units": {k: {"points": p or 1, "points_estimated": p is None or k in estimated, "rank": k}
                      for k, p in points.items()}}


def intervals_overlap(row, a, b):
    (sa, ea), (sb, eb) = row["intervals"][a], row["intervals"][b]
    return sa < eb and sb < ea


class ScheduleTests(TabletopTestCase):
    def test_chain_never_parallel(self):
        out = schedule(graph({"A": 3, "B": 3, "C": 3}, [("A", "B"), ("B", "C")]), {})
        self.assertEqual([r["n"] for r in out["rows"]], [1])
        self.assertEqual(out["rows"][0]["makespan"], 9)

    def test_two_independent(self):
        out = schedule(graph({"A": 5, "B": 5}), {})
        self.assertEqual([r["makespan"] for r in out["rows"]], [10, 5])
        self.assertEqual(out["recommended"], 2)
        self.assertEqual(out["rows"][1]["utilization"], 1.0)

    def test_recommend_threshold(self):
        out = schedule(graph({"A": 9.5, "B": 0.5}), {})
        self.assertEqual([r["makespan"] for r in out["rows"]], [10, 9.5])
        self.assertEqual(out["recommended"], 1)

    def test_recommend_exact_boundary(self):
        out = schedule(graph({"A": 9, "B": 1}), {})
        self.assertEqual([r["makespan"] for r in out["rows"]], [10, 9])
        self.assertEqual(out["recommended"], 1)

    def test_float_noise_rounded(self):
        out = schedule(graph({"A": 0.1, "B": 0.2, "C": 0.3}), {})
        row = out["rows"][0]
        self.assertEqual((row["makespan"], row["idle"]), (0.6, 0))
        self.assertEqual([r["idle"] for r in out["rows"]], [0, 0, 0.3])
        self.assertNotIn("-", json.dumps([r["idle"] for r in out["rows"]]))
        for r in out["rows"]:
            self.assertGreaterEqual(r["idle"], 0)

    def test_collision_canonicalizes_entry_ids(self):
        state = {"touches": {"A": {"writes": ["E-001"], "uses": []}, "B": {"writes": [], "uses": ["C-007"]}},
                 "llm": {"matches": [{"entry": "E-001", "catalog_id": "C-007"}]}}
        out = schedule(graph({"A": 5, "B": 5}), state)
        self.assertEqual(out["rows"][1]["collisions"], [{"a": "A", "b": "B", "catalog_id": "C-007"}])

    def test_recommend_stops_when_gain_below_ten_percent(self):
        g = graph({"A": 10, "B": 1, "C": 1}, [("A", "B"), ("A", "C")])
        g["units"]["D"] = {"points": 0.5, "points_estimated": False, "rank": "D"}
        g["nodes"].append("D")
        out = schedule(g, {})
        self.assertEqual([r["makespan"] for r in out["rows"]], [12.5, 11])
        self.assertEqual(out["recommended"], 2)
        g2 = graph({"A": 10, "B": 1, "C": 0.5}, [("A", "B")])
        out = schedule(g2, {})
        self.assertEqual([r["makespan"] for r in out["rows"]], [11.5, 11])
        self.assertEqual(out["recommended"], 1)

    def test_use_only_overlap_not_collision(self):
        state = {"touches": {"A": {"writes": [], "uses": ["C-001"]}, "B": {"writes": [], "uses": ["C-001"]}}}
        out = schedule(graph({"A": 5, "B": 5}), state)
        self.assertEqual(out["rows"][1]["collisions"], [])

    def test_write_overlap_collision(self):
        state = {"touches": {"A": {"writes": ["C-001"], "uses": []}, "B": {"writes": [], "uses": ["C-001"]}}}
        out = schedule(graph({"A": 5, "B": 5}), state)
        self.assertEqual(out["rows"][1]["collisions"], [{"a": "A", "b": "B", "catalog_id": "C-001"}])
        self.assertEqual(out["rows"][0]["collisions"], [])

    def test_estimated_basis(self):
        out = schedule(graph({"A": None, "B": 2}), {"estimates": {"A": 4}})
        self.assertEqual(out["basis"], "estimated-points")
        self.assertEqual(out["rows"][0]["makespan"], 6)
        self.assertEqual(schedule(graph({"A": 3}), {})["basis"], "points")

    def test_estimate_zero_uses_fallback(self):
        out = schedule(graph({"A": None}), {"estimates": {"A": 0}})
        self.assertEqual(out["rows"][0]["makespan"], 1)

    def test_proposed_cycle_skipped(self):
        finding = {"rule": "missing-dependency", "matched_by": "script", "tickets": ["A", "B"],
                   "affected": [], "fingerprint": "missing-dependency|x|B"}
        g = graph({"A": 2, "B": 2}, [("A", "B")])
        out = schedule(g, {"findings": [finding]}, with_proposed=True)
        self.assertEqual(out["added_links"], [])
        self.assertEqual(out["skipped_links"], [["B", "A"]])

    def test_proposed_ignores_llm_and_non_nodes(self):
        base = {"rule": "missing-dependency", "tickets": ["A", "Z"], "affected": [], "fingerprint": "m|x|Z"}
        findings = [dict(base, matched_by="script"), dict(base, matched_by="llm", tickets=["A", "B"])]
        out = schedule(graph({"A": 2, "B": 2}), {"findings": findings}, with_proposed=True)
        self.assertEqual((out["added_links"], out["skipped_links"]), ([], []))

    def test_proposed_reads_affected(self):
        finding = {"rule": "missing-dependency", "matched_by": "script", "tickets": ["B", "A"],
                   "affected": ["C"], "fingerprint": "m|x|A"}
        out = schedule(graph({"A": 2, "B": 2, "C": 2}), {"findings": [finding]}, with_proposed=True)
        self.assertEqual(out["added_links"], [["A", "B"], ["A", "C"]])
        self.assertEqual(out["rows"][0]["makespan"], 6)

    def test_proposed_skips_dismissed(self):
        finding = {"rule": "missing-dependency", "matched_by": "script", "tickets": ["B", "A"],
                   "affected": [], "fingerprint": "m|x|A"}
        g = graph({"A": 2, "B": 2})
        kept = schedule(g, {"findings": [finding]}, with_proposed=True)
        dropped = schedule(g, {"findings": [finding]}, with_proposed=True, dismissed={"m|x|A"})
        self.assertEqual((kept["added_links"], dropped["added_links"]), ([["A", "B"]], []))
        self.assertNotEqual(kept, dropped)

    def test_zero_nodes(self):
        out = schedule(EMPTY_G, {})
        self.assertEqual((out["recommended"], out["rows"]), (0, []))

    def test_max_cap(self):
        out = schedule(graph({f"T{i:02d}": 1 for i in range(20)}), {}, max_n=8)
        self.assertEqual(len(out["rows"]), 8)

    def test_missing_state_keys_and_sim_times(self):
        out = schedule(graph({"A": 2, "B": 3, "C": 1}, [("A", "C")]), {})
        self.assertEqual(out["sim_times"], {"A": 0, "B": 2, "C": 5})
        self.assertNotIn("sim_times", schedule(graph({"A": 1}), {}, with_proposed=True))

    def test_priority_bottom_level_then_rank(self):
        g = graph({"A": 1, "B": 1, "C": 5}, [("B", "C")])
        out = schedule(g, {})
        self.assertEqual(out["rows"][0]["intervals"]["B"], [0, 1])
        self.assertEqual(out["rows"][0]["intervals"]["A"], [6, 7])


class ScheduleFixtureTests(TabletopTestCase):
    def setUp(self):
        super().setUp()
        test_reconcile.ReconcileTests.setup_dir(self, self.dir)

    def test_proposed_links_added(self):
        finalize(self.dir)
        state = read_json(self.dir / "state.json")
        out = schedule(copy.deepcopy(test_reconcile.GRAPH), state, with_proposed=True)
        self.assertIn(["FAKE-13", "FAKE-12"], out["added_links"])
        current = schedule(copy.deepcopy(test_reconcile.GRAPH), state)
        self.assertEqual(current["added_links"], [])

    def test_cli_deterministic(self):
        finalize(self.dir)
        path = self.dir / "schedule-current.json"
        cmd = [sys.executable, str(SCRIPT), str(self.dir)]
        subprocess.run(cmd, check=True, capture_output=True)
        first = path.read_bytes()
        subprocess.run(cmd, check=True, capture_output=True)
        self.assertEqual(first, path.read_bytes())
        proposed = subprocess.run(cmd + ["--with-proposed-links", "--max", "3"], check=True, capture_output=True)
        self.assertTrue((self.dir / "schedule-proposed.json").exists())
        self.assertLessEqual(len(json.loads((self.dir / "schedule-proposed.json").read_text())["rows"]), 3)
        self.assertEqual(proposed.stderr, b"")

    def test_cli_honors_dismissed_file(self):
        finalize(self.dir)
        cmd = [sys.executable, str(SCRIPT), str(self.dir), "--with-proposed-links"]
        out = self.dir / "schedule-proposed.json"
        subprocess.run(cmd, check=True, capture_output=True)
        before = json.loads(out.read_text())
        self.assertIn(["FAKE-13", "FAKE-12"], before["added_links"])
        state = read_json(self.dir / "state.json")
        fps = [f["fingerprint"] for f in state["findings"] if f["rule"] == "missing-dependency"
               and f["matched_by"] == "script" and f["tickets"][:2] == ["FAKE-12", "FAKE-13"]]
        self.assertTrue(fps)
        (self.dir.parent / "FAKE-1-dismissed.yml").write_text("".join(f"- {fp}\n" for fp in fps))
        subprocess.run(cmd, check=True, capture_output=True)
        after = json.loads(out.read_text())
        self.assertNotIn(["FAKE-13", "FAKE-12"], after["added_links"])
        self.assertNotEqual(before, after)
