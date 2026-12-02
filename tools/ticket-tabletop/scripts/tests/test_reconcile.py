from __future__ import annotations

import contextlib
import copy
import io
import json
import subprocess
import sys

from helpers import FIXTURES, SKILL, TabletopTestCase

from apply_result import apply
from build_graph import build
from reconcile import finalize, reconcile
from tabletop_lib import Ledger, TabletopError, atomic_write_json, load_severity, load_state, read_json
from validate_catalog import main as validate_main

FEATURE = FIXTURES / "feature"
RESULTS = FEATURE / "results"
DEV = FIXTURES / "dev"
SCRIPT = SKILL / "scripts" / "reconcile.py"
TABLE = load_severity(SKILL)
SNAPSHOT = read_json(FEATURE / "snapshot.json")
GRAPH = build(copy.deepcopy(SNAPSHOT), TABLE)
EXPECTED = read_json(FEATURE / "expected-findings.json")
SSM_KEY = "dev/us-east-1/-/ssm-parameter//fanflow/dev/endpoint"
EVENTS_KEY = "dev/us-east-1/-/s3-bucket/dev-events"


def result(key):
    return read_json(RESULTS / f"{key}.json")


def comparable(findings):
    return sorted((f["category"], f["rule"], f["severity"], tuple(f["tickets"]), tuple(f["affected"]),
                   f["fingerprint"].split("|", 1)[1].rsplit("|", 1)[0]) for f in findings)


class ReconcileTests(TabletopTestCase):
    def setUp(self):
        super().setUp()
        self.setup_dir(self.dir)

    def setup_dir(self, dir, order=None, overrides=None):
        runs = dir / "catalog-runs"
        runs.mkdir()
        for name in ("catalog-run1.json", "catalog-run2.json"):
            (runs / name).write_text((FEATURE / name).read_text())
        (dir / "snapshot.json").write_text(json.dumps(SNAPSHOT))
        (dir / "state.json").write_text(json.dumps({"versions": {}}))
        (dir / "graph.json").write_text(json.dumps(GRAPH))
        (dir / "baseline.json").write_text((FEATURE / "baseline.json").read_text())
        (dir / "external.json").write_text((FEATURE / "external.json").read_text())
        with contextlib.redirect_stdout(io.StringIO()):
            validate_main([str(dir)], dev_root=DEV)
        overrides = overrides or {}
        for key in order or GRAPH["topo"]:
            apply(dir, key, overrides.get(key) or result(key), DEV)

    def fresh(self, name, **kw):
        dir = self.root / "tabletops" / name
        dir.mkdir(parents=True)
        self.setup_dir(dir, **kw)
        return dir

    def cid(self, key, dir=None):
        catalog = read_json((dir or self.dir) / "catalog.json")["entries"]
        return next(i for i, e in catalog.items() if e["key"] == key)

    def with_need(self, ticket, need):
        r = copy.deepcopy(result(ticket))
        r["needs"].append(dict({"new_entry": None, "required_attrs": {}, "reason": "test need"}, **need))
        return r

    def test_planted_findings_found(self):
        found = {(f["category"], tuple(f["tickets"])) for f in finalize(self.dir)}
        for exp in EXPECTED:
            self.assertIn((exp["category"], tuple(exp["tickets"])), found, exp["gap"])

    def test_order_independent(self):
        reverse = self.fresh("FAKE-1-reverse", order=list(reversed(GRAPH["topo"])))
        forward = finalize(self.dir)
        self.assertEqual(comparable(finalize(reverse)), comparable(forward))
        state = load_state(reverse)
        self.assertNotIn("FAKE-26", [c["ticket"] for c in state["collisions"]])
        self.assertIn("collision-risk", {f["category"] for f in forward})

    def test_order_independent_attrs_and_late_declaration(self):
        namespace = self.cid("dev/us-east-1/dev-eks/k8s-namespace/fanflow")
        role = self.cid("dev/us-east-1/-/iam-role/dev-fanflow-writer")
        r21 = copy.deepcopy(result("FAKE-21"))
        r21["actions"].append({"step": 2, "action": "use", "catalog_id": namespace, "new_entry": None, "attrs": {},
                               "evidence": None})
        r13 = copy.deepcopy(result("FAKE-13"))
        r13["actions"][1]["attrs"] = {"trust": "eks"}
        r26 = self.with_need("FAKE-26", {"catalog_id": role, "required_attrs": {"trust": "eks"}})
        overrides = {"FAKE-21": r21, "FAKE-13": r13, "FAKE-26": r26}
        forward = self.fresh("FAKE-1-fwd", overrides=overrides)
        reverse = self.fresh("FAKE-1-rev", order=list(reversed(GRAPH["topo"])), overrides=overrides)
        self.assertEqual(reconcile(reverse)["unmatched"]["attr_mismatches"],
                         reconcile(forward)["unmatched"]["attr_mismatches"])
        self.assertEqual(reconcile(forward)["unmatched"]["attr_mismatches"], [])
        got = finalize(forward)
        self.assertEqual(comparable(finalize(reverse)), comparable(got))
        self.assertIn(("couldnt-verify", ["FAKE-21"]),
                      [(f["category"], f["tickets"]) for f in got if f["rule"] == "declared-not-verified"])
        self.assertFalse([f for f in got if f["category"].startswith("missing-") and "FAKE-26" in f["tickets"]])

    def test_attr_fold_keeps_own_earlier_writes(self):
        role = self.cid("dev/us-east-1/-/iam-role/dev-fanflow-writer")
        r13 = copy.deepcopy(result("FAKE-13"))
        r13["actions"][1]["attrs"] = {"trust": "eks"}
        r13["actions"].append({"step": 3, "action": "modify", "catalog_id": role, "new_entry": None,
                               "attrs": {"x": 1}, "evidence": None})
        r26 = self.with_need("FAKE-26", {"catalog_id": role, "required_attrs": {"trust": "eks", "x": 1}})
        overrides = {"FAKE-13": r13, "FAKE-26": r26}
        for name, order in (("FAKE-1-own-fwd", None), ("FAKE-1-own-rev", list(reversed(GRAPH["topo"])))):
            with self.subTest(name):
                dir = self.fresh(name, order=order, overrides=overrides)
                out = reconcile(dir)
                self.assertEqual(out["unmatched"]["attr_mismatches"], [])
                self.assertFalse([f for f in out["findings"]
                                  if f["category"].startswith("missing-") and "FAKE-26" in f["tickets"]])

    def test_llm_gap_rule_follows_unverifiable_ac(self):
        r11 = copy.deepcopy(result("FAKE-11"))
        r11["ac_results"][1]["status"] = "unverifiable"
        dir = self.fresh("FAKE-1-gaps", overrides={"FAKE-11": r11})
        state = load_state(dir)
        state["llm"] = {"matches": [], "findings": [
            {"category": "ac-gap", "tickets": ["FAKE-11"], "subject": "FAKE-11 vs FAKE-12", "producer": None,
             "detail": "AC 1 contradicts FAKE-12"},
            {"category": "step-gap", "tickets": ["FAKE-12"], "subject": "FAKE-12 vs FAKE-11", "producer": None,
             "detail": "no retry step"}]}
        atomic_write_json(dir / "state.json", state)
        got = {f["fingerprint"]: (f["rule"], f["severity"]) for f in finalize(dir) if f["origin"] == "llm"}
        self.assertEqual(got, {"ac-gap|FAKE-11 vs FAKE-12|-": ("gap-unverifiable", "major"),
                               "step-gap|FAKE-12 vs FAKE-11|-": ("gap", "minor")})

    def test_create_over_unordered_producers_no_collision(self):
        role = self.cid("dev/us-east-1/-/iam-role/dev-fanflow-writer")
        r26 = copy.deepcopy(result("FAKE-26"))
        r26["actions"] = [{"step": 1, "action": "create", "catalog_id": role, "new_entry": None, "attrs": {},
                           "evidence": None}]
        dir = self.fresh("FAKE-1-create", overrides={"FAKE-26": r26})
        self.assertFalse([f for f in finalize(dir) if f["category"] == "collision-risk"])

    def test_collisions_cross_check(self):
        recomputed = {(f["tickets"][0], tuple(f["tickets"][1:])) for f in reconcile(self.dir)["findings"]
                      if f["category"] == "collision-risk"}
        recorded = {(c["ticket"], tuple(c["producers"])) for c in load_state(self.dir)["collisions"]}
        self.assertEqual(recomputed, recorded)

    def test_done_output_no_finding(self):
        for f in finalize(self.dir):
            if f["category"].startswith("missing-"):
                self.assertNotIn("FAKE-18", f["tickets"] + f["affected"], f["fingerprint"])

    def test_need_resolution_details(self):
        out = reconcile(self.dir)
        got = {f["fingerprint"]: (f["rule"], f["tickets"], f["origin"], f["matched_by"]) for f in out["findings"]}
        raw = self.cid("dev/us-east-1/-/s3-bucket/${env}-fanflow-raw")
        self.assertEqual(got, {
            "missing-dependency|dev/us-east-1/-/s3-bucket/${env}-fanflow-raw|FAKE-13":
                ("missing-dependency", ["FAKE-12", "FAKE-13"], "reconcile", "script"),
            "missing-dependency|dev/us-east-1/-/secret/dev/fanflow/api-key|OUT-5":
                ("missing-dependency", ["FAKE-12", "OUT-5"], "reconcile", "script"),
            f"missing-dependency|{EVENTS_KEY}|FAKE-15": ("missing-dependency", ["FAKE-16", "FAKE-15"], "reconcile",
                                                         "script"),
            "collision-risk|dev/us-east-1/-/iam-role/dev-fanflow-writer|FAKE-24,FAKE-25":
                ("collision-risk", ["FAKE-26", "FAKE-24", "FAKE-25"], "reconcile", "script"),
            f"missing-ticket|{SSM_KEY}|-": ("missing-ticket", ["FAKE-2"], "reconcile", "script"),
            f"declared-not-deployed|{SSM_KEY}|-": ("declared-not-deployed", ["FAKE-2"], "reconcile", "script"),
        })
        evidence = next(f["evidence"] for f in out["findings"] if f["tickets"] == ["FAKE-12", "FAKE-13"])
        self.assertTrue(evidence)
        unmatched = read_json(self.dir / "unmatched.json")
        self.assertEqual(unmatched, out["unmatched"])
        self.assertEqual(unmatched["new_entries"], [])
        self.assertEqual(unmatched["attr_mismatches"], [])
        events = self.cid(EVENTS_KEY)
        self.assertEqual([r["ticket"] for r in unmatched["ac_by_entry"][events]], ["FAKE-11", "FAKE-15", "FAKE-16"])
        self.assertEqual(unmatched["ac_by_entry"][events][0]["ac"], GRAPH["units"]["FAKE-11"]["ac"])
        self.assertEqual([r["ticket"] for r in unmatched["ac_by_entry"][raw]], ["FAKE-12", "FAKE-13"])
        self.assertNotIn(self.cid("dev/us-east-1/-/vpc/dev-core"), unmatched["ac_by_entry"])
        self.assertEqual(load_state(self.dir)["phase"], "reconcile")

    def test_attr_mismatch_goes_to_llm(self):
        r16 = copy.deepcopy(result("FAKE-16"))
        r11 = copy.deepcopy(result("FAKE-11"))
        r11["actions"][0]["attrs"] = {"encryption": "aes"}
        r16["needs"] = [{"catalog_id": "C-005", "new_entry": None, "required_attrs": {"encryption": "sse-c"},
                         "reason": "AC 2"}]
        dir = self.fresh("FAKE-1-attrs", overrides={"FAKE-11": r11, "FAKE-16": r16})
        out = reconcile(dir)
        self.assertEqual(out["unmatched"]["attr_mismatches"],
                         [{"ticket": "FAKE-16", "catalog_id": "C-005", "required": {"encryption": "sse-c"},
                           "seen": {"encryption": "aes"}}])
        self.assertFalse([f for f in out["findings"] if "FAKE-16" in f["tickets"]])

    def test_declared_non_aws_not_verified(self):
        namespace = self.cid("dev/us-east-1/dev-eks/k8s-namespace/fanflow")
        dir = self.fresh("FAKE-1-declared", overrides={"FAKE-21": self.with_need("FAKE-21", {"catalog_id": namespace})})
        [f] = [f for f in finalize(dir) if f["rule"] == "declared-not-verified"]
        self.assertEqual((f["category"], f["severity"], f["tickets"]), ("couldnt-verify", "minor", ["FAKE-21"]))

    def test_baseline_error_couldnt_verify(self):
        baseline = read_json(self.dir / "baseline.json")
        baseline["entries"]["C-004"] = {"result": "denied", "account": "dev"}
        atomic_write_json(self.dir / "baseline.json", baseline)
        [f] = [f for f in reconcile(self.dir)["findings"] if f["category"] == "couldnt-verify"]
        self.assertEqual((f["rule"], f["tickets"]), ("couldnt-verify", ["FAKE-12", "FAKE-13"]))

    def test_baseline_couldnt_verify_cites_needer_ledger_lines(self):
        baseline = read_json(self.dir / "baseline.json")
        baseline["entries"]["C-004"] = {"result": "denied", "account": "dev"}
        atomic_write_json(self.dir / "baseline.json", baseline)
        [f] = [f for f in reconcile(self.dir)["findings"] if f["category"] == "couldnt-verify"]
        committed = set(load_state(self.dir)["applied"].values())
        lines = {e["seq"]: e for e in Ledger(self.dir / "runs" / "default" / "ledger.jsonl", "default")
                 .entries(committed)}
        expected = [{"run": "default", "seq": s} for s, e in sorted(lines.items())
                    if e.get("catalog_id") == "C-004" and e.get("ticket") in f["tickets"]]
        self.assertTrue(expected)
        self.assertEqual(f["evidence"], expected)

    def test_baseline_couldnt_verify_falls_back_to_ticket_refs(self):
        catalog = read_json(self.dir / "catalog.json")
        catalog["entries"]["C-097"] = {"kind": "s3-bucket", "key": "dev/us-east-1/-/s3-bucket/untouched",
                                       "description": "test", "mentioned_by": ["FAKE-2", "FAKE-12"],
                                       "origin": "catalog-pass", "seen_in_runs": [1, 2]}
        atomic_write_json(self.dir / "catalog.json", catalog)
        baseline = read_json(self.dir / "baseline.json")
        baseline["entries"]["C-097"] = {"result": "unmapped", "account": "dev"}
        atomic_write_json(self.dir / "baseline.json", baseline)
        [f] = [f for f in reconcile(self.dir)["findings"] if "untouched" in f["fingerprint"]]
        self.assertEqual(f["evidence"], [{"ticket": "FAKE-2"}, {"ticket": "FAKE-12"}])

    def test_llm_finding_evidence_carried(self):
        state = load_state(self.dir)
        refs = [{"ticket": "FAKE-16"}, {"run": "default", "seq": 1}]
        state["llm"] = {"matches": [], "findings": [
            {"category": "incorrect-ac", "tickets": ["FAKE-16"], "subject": "FAKE-16#2", "producer": None,
             "detail": "AC 2 conflicts", "evidence": refs}]}
        atomic_write_json(self.dir / "state.json", state)
        [f] = [f for f in finalize(self.dir) if f["origin"] == "llm"]
        self.assertEqual(f["evidence"], refs)

    def test_every_finding_cites_evidence(self):
        r11 = copy.deepcopy(result("FAKE-11"))
        r11["ac_results"][1]["status"] = "unverifiable"
        r11["step_issues"] = [{"step": 1, "kind": "gap", "detail": "no lifecycle policy"},
                              {"step": 2, "kind": "incorrect", "detail": "wrong secret name"}]
        dir = self.fresh("FAKE-1-evidence", overrides={"FAKE-11": r11})
        baseline = read_json(dir / "baseline.json")
        baseline["entries"]["C-004"] = {"result": "denied", "account": "dev"}
        atomic_write_json(dir / "baseline.json", baseline)
        state = load_state(dir)
        state["llm"] = {"matches": [], "findings": [
            {"category": "incorrect-ac", "tickets": ["FAKE-16"], "subject": "FAKE-16#2", "producer": None,
             "detail": "AC 2 conflicts", "evidence": [{"ticket": "FAKE-16"}]}]}
        atomic_write_json(dir / "state.json", state)
        findings = finalize(dir)
        self.assertEqual({f["origin"] for f in findings}, {"graph", "apply", "reconcile", "llm"})
        self.assertTrue({"ac-gap", "step-gap", "incorrect-step", "couldnt-verify", "external-risk", "hygiene",
                         "cycle", "missing-ticket"} <= {f["category"] for f in findings})
        self.assertEqual([f["fingerprint"] for f in findings if not f["evidence"]], [])

    def test_unverified_aws_need_is_couldnt_verify(self):
        eks = "dev/us-east-1/-/eks-cluster/dev-eks"
        for result, category in (("unmapped", "couldnt-verify"), ("not-found", "missing-ticket")):
            with self.subTest(result=result):
                baseline = read_json(self.dir / "baseline.json")
                baseline["entries"][self.cid(eks)] = {"result": result, "account": "dev"}
                atomic_write_json(self.dir / "baseline.json", baseline)
                hits = [f for f in finalize(self.dir) if f["fingerprint"].split("|")[1] == eks]
                self.assertEqual([(f["category"], f["tickets"]) for f in hits], [(category, ["FAKE-2"])])
                if result == "unmapped":
                    self.assertIn("AWS wasn't checked (unmapped), so it may already exist", hits[0]["detail"])

    def test_unlooked_up_aws_kind_is_couldnt_verify(self):
        cases = (("C-098", "security-group", "dev-fanflow-sg", None, "couldnt-verify"),
                 ("C-099", "s3-bucket", "dev-fanflow-extra", "not-found", "missing-ticket"))
        catalog = read_json(self.dir / "catalog.json")
        baseline = read_json(self.dir / "baseline.json")
        state = load_state(self.dir)
        for cid, kind, name, result, _ in cases:
            catalog["entries"][cid] = {"kind": kind, "key": f"dev/us-east-1/-/{kind}/{name}", "description": "test",
                                       "mentioned_by": ["FAKE-2"], "origin": "catalog-pass", "seen_in_runs": [1, 2]}
            if result:
                baseline["entries"][cid] = {"result": result, "account": "dev"}
            state["needs"]["FAKE-2"].append({"catalog_id": cid, "required_attrs": {}, "reason": "test need",
                                             "implicit": False})
        atomic_write_json(self.dir / "catalog.json", catalog)
        atomic_write_json(self.dir / "baseline.json", baseline)
        atomic_write_json(self.dir / "state.json", state)
        findings = finalize(self.dir)
        for cid, kind, name, _, category in cases:
            key = f"dev/us-east-1/-/{kind}/{name}"
            hits = [f for f in findings if f["fingerprint"].split("|")[1] == key]
            self.assertEqual([(f["category"], f["tickets"]) for f in hits], [(category, ["FAKE-2"])], kind)
        [sg] = [f for f in findings if "security-group" in f["fingerprint"]]
        self.assertIn("and this kind isn't looked up in AWS, so it may already exist", sg["detail"])

    def test_rollup(self):
        dir = self.fresh("FAKE-1-rollup", overrides={"FAKE-18": self.with_need("FAKE-18", {"catalog_id": "C-007"})})
        [f] = [f for f in finalize(dir) if f["fingerprint"] == f"missing-ticket|{SSM_KEY}|-"]
        self.assertEqual((f["tickets"], f["affected"]), (["FAKE-2"], ["FAKE-18"]))
        self.assertGreaterEqual(len(f["evidence"]), 2)

    def test_critical_path_severity(self):
        self.assertIn("FAKE-21", GRAPH["critical_path"]["tickets"])
        consumer = self.cid("dev/us-east-1/dev-eks/k8s-deployment/fanflow-consumer")
        dir = self.fresh("FAKE-1-critical", overrides={"FAKE-21": self.with_need("FAKE-21", {"catalog_id": consumer})})
        [f] = [f for f in finalize(dir) if f["category"] == "missing-ticket" and f["tickets"] == ["FAKE-21"]]
        self.assertEqual((f["rule"], f["severity"], f["severity_basis"]), ("missing-ticket-critical", "blocker",
                                                                           "points"))

    def test_estimated_critical_path_marked(self):
        graph = read_json(self.dir / "graph.json")
        graph["critical_path"]["basis"] = "estimated-points"
        atomic_write_json(self.dir / "graph.json", graph)
        [f] = [f for f in finalize(self.dir) if f["fingerprint"] == f"missing-ticket|{SSM_KEY}|-"]
        self.assertEqual(f["severity_basis"], "estimated-points")
        [cycle] = [f for f in finalize(self.dir) if f["category"] == "cycle"]
        self.assertEqual(cycle["severity_basis"], "points")

    def test_llm_match_resolves_new_entry(self):
        entry = {"kind": "s3-bucket", "key": "dev/us-east-1/-/s3-bucket/processed-events", "description": "events"}
        dir = self.fresh("FAKE-1-llm", overrides={"FAKE-18": self.with_need(
            "FAKE-18", {"catalog_id": None, "new_entry": entry})})
        out = reconcile(dir)
        [ne] = out["unmatched"]["new_entries"]
        self.assertEqual((ne["id"], ne["key"], [n["ticket"] for n in ne["unresolved_needs"]]),
                         ("E-001", entry["key"], ["FAKE-18"]))
        self.assertFalse([f for f in out["findings"] if "FAKE-18" in f["tickets"]])

        state = load_state(dir)
        state["llm"] = {"matches": [{"entry": "E-001", "catalog_id": "C-005"}],
                        "findings": [{"category": "incorrect-ac", "tickets": ["FAKE-16"], "subject": "FAKE-16#2",
                                      "producer": None, "detail": "AC 2 contradicts FAKE-15"}]}
        atomic_write_json(dir / "state.json", state)
        self.assertEqual(reconcile(dir)["unmatched"]["new_entries"], [])
        findings = finalize(dir)
        [f] = [f for f in findings if f["tickets"][0] == "FAKE-18"]
        self.assertEqual((f["category"], f["tickets"], f["matched_by"], f["fingerprint"]),
                         ("missing-dependency", ["FAKE-18", "FAKE-11"], "llm",
                          f"missing-dependency|{EVENTS_KEY}|FAKE-11"))
        [rolled] = [f for f in findings if f["fingerprint"] == f"missing-dependency|{EVENTS_KEY}|FAKE-15"]
        self.assertEqual((rolled["tickets"], rolled["affected"], rolled["matched_by"]),
                         (["FAKE-16", "FAKE-15"], ["FAKE-18"], "script"))
        [llm] = [f for f in findings if f["category"] == "incorrect-ac"]
        self.assertEqual((llm["matched_by"], llm["origin"], llm["severity"]), ("llm", "llm", "major"))

    def test_ids_assigned_in_order(self):
        findings = finalize(self.dir)
        self.assertEqual([f["id"] for f in findings], [f"F-{n:03d}" for n in range(1, len(findings) + 1)])
        self.assertEqual(findings[0]["severity"], "blocker")
        rank = {"blocker": 0, "major": 1, "minor": 2}
        keys = [(rank[f["severity"]], f["category"], f["fingerprint"]) for f in findings]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len({f["fingerprint"] for f in findings}), len(findings))
        self.assertEqual(load_state(self.dir)["findings"], findings)

    def test_finalize_idempotent(self):
        finalize(self.dir)
        first = (self.dir / "state.json").read_text()
        state = json.loads(first)
        self.assertEqual(state["phase"], "finalized")
        finalize(self.dir)
        self.assertEqual(json.loads((self.dir / "state.json").read_text())["findings"], state["findings"])
        self.assertEqual((self.dir / "state.json").read_text(), first)

    def test_finalize_keeps_draft_fixes(self):
        findings = finalize(self.dir)
        state = load_state(self.dir)
        state["findings"][0]["draft_fix"] = "add a link"
        atomic_write_json(self.dir / "state.json", state)
        again = finalize(self.dir)
        self.assertEqual(again[0]["fingerprint"], findings[0]["fingerprint"])
        self.assertEqual(again[0]["draft_fix"], "add a link")

    def test_refuses_unapplied_tickets(self):
        dir = self.fresh("FAKE-1-partial", order=["FAKE-2", "FAKE-11"])
        with self.assertRaises(TabletopError) as cm:
            reconcile(dir)
        self.assertIn("FAKE-12", str(cm.exception))

    def test_cli(self):
        r = subprocess.run([sys.executable, str(SCRIPT), str(self.dir)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.dir / "unmatched.json").exists())
        r = subprocess.run([sys.executable, str(SCRIPT), str(self.dir), "--finalize"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(load_state(self.dir)["findings"][0]["id"], "F-001")
        r = subprocess.run([sys.executable, str(SCRIPT), str(self.dir), "--bogus"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    import unittest
    unittest.main()
