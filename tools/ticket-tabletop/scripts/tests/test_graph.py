from __future__ import annotations

import copy
import json

from helpers import FIXTURES, SKILL, TabletopTestCase

from build_graph import build
from tabletop_lib import TabletopError, load_severity

SNAPSHOT = json.loads((FIXTURES / "feature" / "snapshot.json").read_text())
TABLE = load_severity(SKILL)


def cats(g):
    return [f["category"] for f in g["findings"]]


def pairs(g):
    return [(f["category"], f["tickets"]) for f in g["findings"]]


def issue(key, parent, issuetype="Story", **over):
    base = {"key": key, "summary": key, "description": "AC:\n- one", "issuetype": issuetype, "status": "To Do",
            "status_category": "new", "resolution": None, "parent": parent, "subtasks": [], "blocks": [],
            "blocked_by": [], "points": 1, "rank": "0|a00", "in_tree": True, "fetch_error": None}
    base.update(over)
    return base


class GraphTests(TabletopTestCase):
    def setUp(self):
        super().setUp()
        self.snap = copy.deepcopy(SNAPSHOT)
        self.g = build(self.snap, TABLE)

    def test_units_include_task_and_story_under_feature(self):
        self.assertTrue({"FAKE-24", "FAKE-2"} <= set(self.g["units"]))

    def test_epic_link_lifted(self):
        self.assertIn(["FAKE-11", "FAKE-21"], self.g["edges"])

    def test_cycle_broken_at_lowest_rank(self):
        self.assertEqual(self.g["removed_edges"], [["FAKE-22", "FAKE-21"]])
        self.assertEqual(cats(self.g).count("cycle"), 1)

    def test_empty_epic_finding(self):
        self.assertIn(("missing-ticket", ["FAKE-30"]), pairs(self.g))

    def test_cancelled_blocker(self):
        self.assertIn(("external-risk", ["FAKE-26", "FAKE-27"]), pairs(self.g))
        self.assertNotIn("FAKE-27", self.g["nodes"])

    def test_findings_cite_their_tickets(self):
        self.assertTrue(self.g["findings"])
        for f in self.g["findings"]:
            self.assertEqual(f["evidence"], [{"ticket": t} for t in f["tickets"]], f["fingerprint"])
        by_rule = {}
        for f in self.g["findings"]:
            by_rule.setdefault(f["rule"], []).append([e["ticket"] for e in f["evidence"]])
        self.assertIn(["FAKE-26", "FAKE-27"], by_rule["cancelled-blocker"])
        self.assertIn(["FAKE-11", "OUT-5"], by_rule["external-risk"])
        self.assertIn(["FAKE-30"], by_rule["missing-ticket"])
        [cycle] = by_rule["cycle"]
        self.assertGreaterEqual(len(cycle), 2)
        self.assertIn(["FAKE-25"], by_rule["hygiene"])

    def test_done_is_external(self):
        self.assertEqual(self.g["external"]["FAKE-17"]["reason"], "done")

    def test_out_of_tree_active_blocker(self):
        self.assertEqual(self.g["external"]["OUT-5"]["reason"], "out-of-tree")
        self.assertEqual(self.g["external"]["OUT-5"]["status_class"], "active")
        self.assertIn(("external-risk", ["FAKE-11", "OUT-5"]), pairs(self.g))

    def test_external_edges(self):
        epic_lifted = [["FAKE-17", f"FAKE-{n}"] for n in range(21, 27)]
        self.assertEqual(self.g["external_edges"], epic_lifted + [["OUT-5", "FAKE-11"]])
        self.snap["issues"]["FAKE-17"]["blocks"] = ["FAKE-18"]
        g = build(self.snap, TABLE)
        self.assertIn(["FAKE-17", "FAKE-18"], g["external_edges"])
        self.assertNotIn(["FAKE-17", "FAKE-18"], g["edges"])
        self.assertEqual(g["edges"], self.g["edges"])

    def test_missing_points_estimated(self):
        self.assertTrue(self.g["units"]["FAKE-23"]["points_estimated"])
        self.assertFalse(self.g["units"]["FAKE-11"]["points_estimated"])

    def test_zero_points_estimated(self):
        self.snap["issues"]["FAKE-12"]["points"] = 0
        g = build(self.snap, TABLE)
        self.assertTrue(g["units"]["FAKE-12"]["points_estimated"])
        self.assertGreater(g["units"]["FAKE-12"]["points"], 0)

    def test_no_ac_hygiene(self):
        self.assertIn(("hygiene", ["FAKE-25"]), pairs(self.g))
        self.assertEqual(sum(1 for f in self.g["findings"] if f["category"] == "hygiene" and f["tickets"] == ["FAKE-25"]), 1)

    def test_topo_respects_edges_and_rank(self):
        topo = self.g["topo"]
        self.assertEqual(sorted(topo), sorted(self.g["nodes"]))
        for a, b in self.g["edges"]:
            self.assertLess(topo.index(a), topo.index(b))
        self.assertLess(topo.index("FAKE-2"), topo.index("FAKE-12"))

    def test_critical_path(self):
        cp = self.g["critical_path"]
        self.assertEqual(cp["tickets"], ["FAKE-11", "FAKE-16", "FAKE-21", "FAKE-22"])
        self.assertEqual(cp["length"], 12)
        self.assertEqual(cp["basis"], "points")

    def test_fetch_error_target(self):
        self.snap["issues"]["OUT-5"]["fetch_error"] = "404"
        g = build(self.snap, TABLE)
        self.assertIn("couldnt-verify", cats(g))
        self.assertEqual(g["external"]["OUT-5"]["fetch_error"], "404")

    def test_zero_units(self):
        snap = {"root": "FAKE-1", "issues": {"FAKE-1": issue("FAKE-1", None, "Feature"),
                                             "FAKE-10": issue("FAKE-10", "FAKE-1", "Epic")}}
        g = build(snap, TABLE)
        self.assertEqual((g["nodes"], g["topo"]), ([], []))
        self.assertEqual(pairs(g), [("missing-ticket", ["FAKE-10"])])

    def test_subtask_self_edge_dropped(self):
        for key, other in (("FAKE-111", "FAKE-112"), ("FAKE-112", "FAKE-111")):
            self.snap["issues"][key] = issue(key, "FAKE-11", "Sub-task", blocks=[other])
        self.snap["issues"]["FAKE-11"]["subtasks"] = ["FAKE-111", "FAKE-112"]
        g = build(self.snap, TABLE)
        self.assertEqual(g["edges"], self.g["edges"])
        self.assertEqual(cats(g).count("cycle"), 1)
        self.assertEqual(g["units"]["FAKE-11"]["subtasks"], ["FAKE-111", "FAKE-112"])

    def own_epic_snapshot(self, **epic_over):
        issues = {"FAKE-1": issue("FAKE-1", None, "Feature"), "FAKE-10": issue("FAKE-10", "FAKE-1", "Epic", **epic_over)}
        for n, key in enumerate(("FAKE-11", "FAKE-12", "FAKE-13")):
            issues[key] = issue(key, "FAKE-10", rank=f"0|a{n}0")
        return {"root": "FAKE-1", "issues": issues}

    def test_unit_blocks_own_epic_adds_no_edges(self):
        snap = self.own_epic_snapshot()
        snap["issues"]["FAKE-11"]["blocks"] = ["FAKE-10"]
        g = build(snap, TABLE)
        self.assertEqual(g["edges"], [])
        self.assertNotIn("cycle", cats(g))

    def test_own_epic_blocks_unit_adds_no_edges(self):
        snap = self.own_epic_snapshot(blocks=["FAKE-11"])
        g = build(snap, TABLE)
        self.assertEqual(g["edges"], [])
        self.assertNotIn("cycle", cats(g))

    def test_subtask_blocks_own_parents_epic_adds_no_edges(self):
        snap = self.own_epic_snapshot()
        snap["issues"]["FAKE-111"] = issue("FAKE-111", "FAKE-11", "Sub-task", blocks=["FAKE-10"])
        snap["issues"]["FAKE-11"]["subtasks"] = ["FAKE-111"]
        self.assertEqual(build(snap, TABLE)["edges"], [])

    def test_unit_blocks_unrelated_epic_lifts_to_all_units(self):
        snap = self.own_epic_snapshot()
        snap["issues"]["FAKE-20"] = issue("FAKE-20", "FAKE-1", "Epic")
        for key in ("FAKE-21", "FAKE-22"):
            snap["issues"][key] = issue(key, "FAKE-20")
        snap["issues"]["FAKE-11"]["blocks"] = ["FAKE-20"]
        self.assertEqual(build(snap, TABLE)["edges"], [["FAKE-11", "FAKE-21"], ["FAKE-11", "FAKE-22"]])

    def test_refuses_bug_root(self):
        snap = {"root": "FAKE-1", "issues": {"FAKE-1": issue("FAKE-1", None, "Bug")}}
        with self.assertRaisesRegex(TabletopError, "refused: Bug"):
            build(snap, TABLE)

    def test_deterministic(self):
        a = json.dumps(build(copy.deepcopy(SNAPSHOT), TABLE), sort_keys=True)
        b = json.dumps(build(copy.deepcopy(SNAPSHOT), TABLE), sort_keys=True)
        self.assertEqual(a, b)


if __name__ == "__main__":
    import unittest
    unittest.main()
