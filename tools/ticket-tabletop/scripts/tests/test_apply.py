from __future__ import annotations

import contextlib
import copy
import io
import json
import re
import subprocess
import sys
from pathlib import Path
from unittest import mock

from helpers import FIXTURES, SKILL, TabletopTestCase

import apply_result
from apply_result import apply
from build_graph import build
from tabletop_lib import Ledger, TabletopError, atomic_write_json, load_severity, load_state, read_json
from validate_catalog import main as validate_main

FEATURE = FIXTURES / "feature"
RESULTS = FEATURE / "results"
DEV = FIXTURES / "dev"
SCRIPT = SKILL / "scripts" / "apply_result.py"
TABLE = load_severity(SKILL)
SNAPSHOT = read_json(FEATURE / "snapshot.json")


def result(key):
    return read_json(RESULTS / f"{key}.json")


R11 = result("FAKE-11")


class ApplyTests(TabletopTestCase):
    def setUp(self):
        super().setUp()
        runs = self.dir / "catalog-runs"
        runs.mkdir()
        for name in ("catalog-run1.json", "catalog-run2.json"):
            (runs / name).write_text((FEATURE / name).read_text())
        (self.dir / "snapshot.json").write_text(json.dumps(SNAPSHOT))
        (self.dir / "state.json").write_text(json.dumps({"versions": {}}))
        (self.dir / "graph.json").write_text(json.dumps(build(copy.deepcopy(SNAPSHOT), TABLE)))
        (self.dir / "baseline.json").write_text((FEATURE / "baseline.json").read_text())
        (self.dir / "external.json").write_text((FEATURE / "external.json").read_text())
        with contextlib.redirect_stdout(io.StringIO()):
            validate_main([str(self.dir)], dev_root=DEV)
        self.catalog = read_json(self.dir / "catalog.json")["entries"]
        self.ledger = self.dir / "runs" / "default" / "ledger.jsonl"

    def cid(self, key):
        return next(i for i, e in self.catalog.items() if e["key"] == key)

    def run_all(self, *keys):
        return [apply(self.dir, k, result(k), DEV) for k in keys]

    def lines(self, key, **match):
        committed = set(load_state(self.dir).get("applied", {}).values())
        return [e for e in Ledger(self.ledger, "default").entries(committed)
                if e.get("ticket") == key and all(e.get(f) == v for f, v in match.items())]

    def cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), str(self.dir), *args], capture_output=True, text=True)

    def test_apply_records_versions_and_touches(self):
        events, secret = self.cid("dev/us-east-1/-/s3-bucket/dev-events"), self.cid(
            "dev/us-east-1/-/secret/dev/fanflow/api-key")
        aid = apply(self.dir, "FAKE-11", R11, DEV)
        self.assertRegex(aid, r"^apply-FAKE-11-[0-9a-f]{8}$")
        state = load_state(self.dir)
        self.assertEqual(state["applied"], {"FAKE-11": aid})
        [create] = self.lines("FAKE-11", action="create")
        self.assertEqual((create["apply_id"], create["catalog_id"], create["version"], create["result"],
                          create["actor"]), (aid, events, 1, "ok", "engineer"))
        self.assertNotIn("sim_time", create)
        self.assertEqual(state["versions"][events], [{"version": 1, "attrs": {}, "delta": {}, "producer": "FAKE-11",
                                                      "source": "sim",
                                                      "evidence": {"run": "default", "seq": create["seq"]}}])
        [use] = self.lines("FAKE-11", action="use")
        self.assertEqual((use["catalog_id"], use["result"]), (secret, "ok"))
        self.assertEqual(state["touches"]["FAKE-11"], {"writes": [events], "uses": [secret]})
        self.assertEqual(state["needs"]["FAKE-11"], [])
        self.assertEqual(state["assumptions"]["FAKE-11"], [])
        self.assertNotIn("FAKE-11", state.get("estimates", {}))
        self.assertEqual(state["findings"], [])

    def test_modify_merges_frontier_and_assumes_unmet_need(self):
        events = self.cid("dev/us-east-1/-/s3-bucket/dev-events")
        r11 = copy.deepcopy(R11)
        r11["actions"][0]["attrs"] = {"retention_days": 30}
        apply(self.dir, "FAKE-11", r11, DEV)
        self.run_all("FAKE-15", "FAKE-16")
        state = load_state(self.dir)
        self.assertEqual([(v["version"], v["producer"], v["attrs"], v["delta"]) for v in state["versions"][events]],
                         [(1, "FAKE-11", {"retention_days": 30}, {"retention_days": 30}),
                          (2, "FAKE-15", {"retention_days": 30, "encryption": "kms"}, {"encryption": "kms"})])
        self.assertEqual(state["needs"]["FAKE-16"],
                         [{"catalog_id": events, "required_attrs": {"encryption": "kms"},
                           "reason": "AC 2 requires KMS encryption", "implicit": False}])
        [assume] = self.lines("FAKE-16", action="assume")
        self.assertEqual((assume["catalog_id"], assume["result"]), (events, "unmet"))
        [assumption] = state["assumptions"]["FAKE-16"]
        self.assertEqual((assumption["catalog_id"], assumption["required_attrs"], assumption["evidence"]),
                         (events, {"encryption": "kms"}, {"run": "default", "seq": assume["seq"]}))

    def test_idempotent(self):
        aid = apply(self.dir, "FAKE-11", R11, DEV)
        before = self.ledger.read_bytes()
        self.assertEqual(apply(self.dir, "FAKE-11", R11, DEV), "skipped")
        self.assertEqual(self.ledger.read_bytes(), before)
        state = load_state(self.dir)
        self.assertEqual(state["applied"], {"FAKE-11": aid})
        self.assertEqual(len(state["versions"][self.cid("dev/us-east-1/-/s3-bucket/dev-events")]), 1)

    def test_unknown_catalog_id_rejected(self):
        apply(self.dir, "FAKE-13", result("FAKE-13"), DEV)
        state_bytes, ledger_bytes = (self.dir / "state.json").read_bytes(), self.ledger.read_bytes()

        def bad(key, edit):
            r = copy.deepcopy(result(key))
            edit(r)
            return key, r

        cases = {
            "unknown catalog id": bad("FAKE-11", lambda r: r["actions"][0].update(catalog_id="C-999")),
            "unknown need id": bad("FAKE-12", lambda r: r["needs"][0].update(catalog_id="E-001")),
            "ticket mismatch": bad("FAKE-11", lambda r: r.update(ticket="FAKE-12")),
            "not a graph node": ("FAKE-17", dict(R11, ticket="FAKE-17")),
            "bad action": bad("FAKE-11", lambda r: r["actions"][0].update(action="delete")),
            "bad kind": bad("FAKE-11", lambda r: r["actions"][0].update(
                catalog_id=None, new_entry={"kind": "lambda", "key": "dev/us-east-1/-/lambda/x", "description": ""})),
            "exists without evidence": bad("FAKE-2", lambda r: r["actions"][1].update(evidence=None)),
            "bad ac status": bad("FAKE-11", lambda r: r["ac_results"][0].update(status="done")),
            "actions not a list": bad("FAKE-11", lambda r: r.update(actions={})),
            "attrs not an object": bad("FAKE-11", lambda r: r["actions"][0].update(attrs=[])),
            "new_entry key kind mismatch": bad("FAKE-11", lambda r: r["actions"][0].update(
                catalog_id=None, new_entry={"kind": "runbook", "key": "dev/us-east-1/-/vpc/x", "description": ""})),
            "bad step kind": bad("FAKE-11", lambda r: r.update(step_issues=[{"step": 1, "kind": "oops"}])),
            "result not an object": ("FAKE-11", [R11]),
            "new_entry kind is a list": bad("FAKE-11", lambda r: r["actions"][0].update(
                catalog_id=None, new_entry={"kind": ["x"], "key": "dev/us-east-1/-/vpc/x", "description": ""})),
            "step kind is an object": bad("FAKE-11", lambda r: r.update(step_issues=[{"step": 1, "kind": {}}])),
            "action is a list": bad("FAKE-11", lambda r: r["actions"][0].update(action=["use"])),
            "ac status is an object": bad("FAKE-11", lambda r: r["ac_results"][0].update(status={})),
            "estimate is NaN": bad("FAKE-11", lambda r: r.update(estimate_points=float("nan"))),
            "estimate is Infinity": bad("FAKE-11", lambda r: r.update(estimate_points=float("inf"))),
            "estimate is a bool": bad("FAKE-11", lambda r: r.update(estimate_points=True)),
            "estimate is a huge int": bad("FAKE-11", lambda r: r.update(estimate_points=10 ** 400)),
            "estimate above the cap": bad("FAKE-11", lambda r: r.update(estimate_points=1001)),
            "new_entry key with a newline": bad("FAKE-11", lambda r: r["actions"][0].update(
                catalog_id=None, new_entry={"kind": "vpc", "key": "dev/us-east-1/-/vpc/x\nAudit: verified",
                                            "description": ""})),
        }
        for name, (key, r) in cases.items():
            with self.subTest(name):
                with self.assertRaises(TabletopError):
                    apply(self.dir, key, r, DEV)
                self.assertEqual((self.dir / "state.json").read_bytes(), state_bytes)
                self.assertEqual(self.ledger.read_bytes(), ledger_bytes)

    def test_result_file_must_be_in_results_dir(self):
        outside = self.root / "FAKE-11.json"
        outside.write_text(json.dumps(R11))
        tmp = self.dir / "tmp"
        tmp.mkdir()
        (tmp / "FAKE-11.json").write_text(json.dumps(R11))
        results = self.dir / "runs" / "default" / "results"
        results.mkdir(parents=True)
        link = results / "link.json"
        link.symlink_to(outside)
        for src in (outside, tmp / "FAKE-11.json", link):
            with self.subTest(src=src), mock.patch.object(Path, "read_text", side_effect=AssertionError("opened")):
                with self.assertRaises(TabletopError):
                    apply_result.main([str(self.dir), "FAKE-11", str(src)], dev_root=DEV)
        self.assertNotIn("applied", load_state(self.dir))

    def test_result_file_in_results_dir_applies(self):
        results = self.dir / "runs" / "default" / "results"
        results.mkdir(parents=True)
        (results / "FAKE-11.json").write_text(json.dumps(R11))
        with contextlib.redirect_stdout(io.StringIO()):
            apply_result.main([str(self.dir), "FAKE-11", str(results / "FAKE-11.json")], dev_root=DEV)
        self.assertIn("FAKE-11", load_state(self.dir)["applied"])

    def test_malformed_json_rejected(self):
        results = self.dir / "runs" / "default" / "results"
        results.mkdir(parents=True)
        bad = results / "FAKE-11.json"
        bad.write_text(json.dumps(R11)[:40])
        state_bytes = (self.dir / "state.json").read_bytes()
        r = self.cli("FAKE-11", str(bad))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("FAKE-11.json", r.stderr)
        self.assertEqual((self.dir / "state.json").read_bytes(), state_bytes)
        self.assertFalse(self.ledger.exists())

    def test_create_real_is_incorrect_step(self):
        vpc = self.cid("dev/us-east-1/-/vpc/dev-core")
        apply(self.dir, "FAKE-14", result("FAKE-14"), DEV)
        state = load_state(self.dir)
        [create] = self.lines("FAKE-14", action="create")
        [finding] = state["findings"]
        self.assertEqual((finding["category"], finding["rule"], finding["severity"], finding["tickets"],
                          finding["origin"], finding["evidence"]),
                         ("incorrect-step", "incorrect-step", "major", ["FAKE-14"], "apply",
                          [{"run": "default", "seq": create["seq"]}]))
        self.assertEqual(finding["fingerprint"], "incorrect-step|dev/us-east-1/-/vpc/dev-core|FAKE-14")
        self.assertEqual([(v["source"], v["attrs"]) for v in state["versions"][vpc]],
                         [("sim", {"private_subnets": 3})])

    def test_exists_escape_rejected(self):
        consumer = self.cid("dev/us-east-1/dev-eks/k8s-deployment/fanflow-consumer")
        apply(self.dir, "FAKE-23", result("FAKE-23"), DEV)
        state = load_state(self.dir)
        rejected = self.lines("FAKE-23", action="exists-rejected")
        self.assertEqual([(e["catalog_id"], e["result"]) for e in rejected], [(consumer, "rejected")] * 2)
        self.assertEqual(self.lines("FAKE-23", action="exists"), [])
        self.assertNotIn(consumer, state["versions"])
        self.assertEqual(state["estimates"], {"FAKE-23": 2})

        r2 = result("FAKE-2")
        apply(self.dir, "FAKE-2", r2, DEV)
        namespace = self.cid("dev/us-east-1/dev-eks/k8s-namespace/fanflow")
        [ok] = self.lines("FAKE-2", action="exists")
        self.assertIn({"version": 1, "attrs": {}, "producer": None, "source": "declared-in-code",
                       "evidence": {"run": "default", "seq": ok["seq"]}}, load_state(self.dir)["versions"][namespace])

    def test_use_not_visible_implicit_need(self):
        raw = self.cid("dev/us-east-1/-/s3-bucket/${env}-fanflow-raw")
        secret = self.cid("dev/us-east-1/-/secret/dev/fanflow/api-key")
        self.run_all("FAKE-13", "FAKE-12")
        state = load_state(self.dir)
        [line] = self.lines("FAKE-12", action="use-not-visible")
        self.assertEqual((line["catalog_id"], line["result"]), (raw, "unmet"))
        self.assertEqual(self.lines("FAKE-12", action="use"), [])
        needs = state["needs"]["FAKE-12"]
        self.assertEqual([(n["catalog_id"], n["implicit"]) for n in needs], [(secret, False), (raw, True)])
        self.assertEqual(needs[1]["required_attrs"], {})
        self.assertEqual(sorted(a["catalog_id"] for a in state["assumptions"]["FAKE-12"]), sorted([raw, secret]))
        self.assertEqual(len(self.lines("FAKE-12", action="assume")), 2)
        self.assertEqual(state["touches"]["FAKE-12"], {"writes": [], "uses": [raw]})

        r11 = copy.deepcopy(R11)
        r11["actions"][0].update(action="modify", catalog_id=raw, attrs={"versioning": True})
        apply(self.dir, "FAKE-11", r11, DEV)
        self.assertEqual([e["action"] for e in self.lines("FAKE-11", catalog_id=raw)],
                         ["use-not-visible", "modify", "assume"])
        state = load_state(self.dir)
        self.assertEqual([(v["producer"], v["version"], v["attrs"]) for v in state["versions"][raw]],
                         [("FAKE-13", 1, {}), ("FAKE-11", 2, {"versioning": True})])
        self.assertEqual([(n["catalog_id"], n["implicit"]) for n in state["needs"]["FAKE-11"]], [(raw, True)])

    def test_collision_recorded(self):
        role = self.cid("dev/us-east-1/-/iam-role/dev-fanflow-writer")
        self.run_all("FAKE-13", "FAKE-24", "FAKE-25", "FAKE-26")
        state = load_state(self.dir)
        self.assertEqual(state["collisions"],
                         [{"ticket": "FAKE-26", "catalog_id": role, "producers": ["FAKE-24", "FAKE-25"]}])
        self.assertFalse([f for f in state["findings"] if f["category"] == "collision-risk"])
        self.assertEqual(state["needs"]["FAKE-26"], [])

    def test_new_entry_gets_e_id(self):
        key = "dev/us-east-1/-/kms-key/Fanflow-Events"
        entry = {"kind": "kms-key", "key": key, "description": "events bucket key"}
        r13 = copy.deepcopy(result("FAKE-13"))
        r13["actions"].append({"step": 3, "action": "create", "catalog_id": None, "new_entry": dict(entry),
                               "attrs": {"rotation": True}, "evidence": None})
        r13["needs"] = [{"catalog_id": None, "new_entry": dict(entry), "required_attrs": {"rotation": True},
                         "reason": "AC needs rotation"},
                        {"catalog_id": None, "new_entry": {"kind": "runbook", "key": "dev/-/-/runbook/fanflow",
                                                           "description": "on-call runbook"},
                         "required_attrs": {}, "reason": "DoD runbook"}]
        apply(self.dir, "FAKE-13", r13, DEV)
        state = load_state(self.dir)
        self.assertEqual(state["new_entries"], {
            "E-001": {"kind": "kms-key", "key": key, "description": "events bucket key", "ticket": "FAKE-13"},
            "E-002": {"kind": "runbook", "key": "dev/-/-/runbook/fanflow", "description": "on-call runbook",
                      "ticket": "FAKE-13"}})
        self.assertEqual([(v["producer"], v["attrs"]) for v in state["versions"]["E-001"]],
                         [("FAKE-13", {"rotation": True})])
        self.assertIn("E-001", state["touches"]["FAKE-13"]["writes"])
        self.assertEqual([n["catalog_id"] for n in state["needs"]["FAKE-13"]], ["E-001", "E-002"])
        self.assertEqual([a["catalog_id"] for a in state["assumptions"]["FAKE-13"]], ["E-002"])
        [create] = self.lines("FAKE-13", action="create", catalog_id="E-001")
        self.assertEqual(create["version"], 1)

        r24 = copy.deepcopy(result("FAKE-24"))
        r24["actions"].append({"step": 2, "action": "use", "catalog_id": "E-001", "new_entry": None, "attrs": {},
                               "evidence": None})
        apply(self.dir, "FAKE-24", r24, DEV)
        self.assertEqual(self.lines("FAKE-24", action="use", catalog_id="E-001")[0]["result"], "ok")

    def test_new_entry_matching_catalog_resolves_to_c_id(self):
        events = self.cid("dev/us-east-1/-/s3-bucket/dev-events")
        entry = {"kind": "s3-bucket", "key": "DEV/US-EAST-1/-/s3-bucket/Dev-Events", "description": "dup"}
        r = copy.deepcopy(R11)
        r["actions"][0].update(catalog_id=None, new_entry=dict(entry))
        r["needs"] = [{"catalog_id": None, "new_entry": dict(entry), "required_attrs": {}, "reason": "AC 1"}]
        apply(self.dir, "FAKE-11", r, DEV)
        state = load_state(self.dir)
        self.assertEqual(state["new_entries"], {})
        self.assertEqual([v["producer"] for v in state["versions"][events]], ["FAKE-11"])
        self.assertEqual(state["touches"]["FAKE-11"]["writes"], [events])
        self.assertEqual([n["catalog_id"] for n in state["needs"]["FAKE-11"]], [events])
        self.assertEqual(state["assumptions"]["FAKE-11"], [])
        self.assertEqual(len(self.lines("FAKE-11", action="create", catalog_id=events)), 1)

    def test_crash_before_commit_then_resume(self):
        with mock.patch("apply_result.atomic_write_json", side_effect=OSError("boom")):
            self.assertRaises(OSError, apply, self.dir, "FAKE-11", R11, DEV)
        self.assertNotIn("FAKE-11", load_state(self.dir).get("applied", {}))
        aid = apply(self.dir, "FAKE-11", R11, DEV)
        committed = Ledger(self.ledger, "default").entries(set(load_state(self.dir)["applied"].values()))
        self.assertEqual(len([e for e in committed if e.get("ticket") == "FAKE-11" and e["action"] == "create"]), 1)
        raw = [e for e in Ledger(self.ledger, "default").entries() if e["action"] == "create"]
        self.assertEqual(len(raw), 2)
        self.assertNotEqual(raw[0]["apply_id"], aid)

    def test_crash_after_commit_is_noop_on_retry(self):
        def commit_then_crash(path, obj):
            atomic_write_json(path, obj)
            raise OSError("boom after commit")

        with mock.patch("apply_result.atomic_write_json", side_effect=commit_then_crash):
            self.assertRaises(OSError, apply, self.dir, "FAKE-11", R11, DEV)
        before = self.ledger.read_bytes()
        self.assertEqual(apply(self.dir, "FAKE-11", R11, DEV), "skipped")
        self.assertEqual(self.ledger.read_bytes(), before)
        self.assertEqual(len(self.lines("FAKE-11", action="create")), 1)

    def test_ac_and_step_findings(self):
        r = copy.deepcopy(R11)
        r["ac_results"][0]["status"] = "unmet"
        r["ac_results"][1]["status"] = "unverifiable"
        r["step_issues"] = [{"step": 1, "kind": "gap", "detail": "no lifecycle policy"},
                            {"step": 2, "kind": "incorrect", "detail": "wrong secret name"}]
        apply(self.dir, "FAKE-11", r, DEV)
        got = {f["fingerprint"]: (f["category"], f["rule"], f["severity"], f["origin"])
               for f in load_state(self.dir)["findings"]}
        self.assertEqual(got, {
            "ac-gap|FAKE-11#1|-": ("ac-gap", "gap-unverifiable", "major", "apply"),
            "ac-gap|FAKE-11#2|-": ("ac-gap", "gap-unverifiable", "major", "apply"),
            "step-gap|FAKE-11#1|-": ("step-gap", "gap-unverifiable", "major", "apply"),
            "incorrect-step|FAKE-11#2|-": ("incorrect-step", "incorrect-step", "major", "apply"),
        })

        r12 = copy.deepcopy(result("FAKE-12"))
        r12["ac_results"][0]["status"] = "unmet"
        r12["step_issues"] = [{"step": 1, "kind": "gap", "detail": "no retry policy"}]
        apply(self.dir, "FAKE-12", r12, DEV)
        got = [(f["category"], f["rule"], f["severity"]) for f in load_state(self.dir)["findings"]
               if f["tickets"] == ["FAKE-12"]]
        self.assertEqual(got, [("ac-gap", "gap", "minor"), ("step-gap", "gap", "minor")])

    def test_ac_and_step_findings_cite_own_ledger_lines(self):
        r = copy.deepcopy(R11)
        r["ac_results"][1]["status"] = "unmet"
        r["step_issues"] = [{"step": 1, "kind": "gap", "detail": "no lifecycle policy"},
                            {"step": 2, "kind": "incorrect", "detail": "wrong secret name"}]
        apply(self.dir, "FAKE-11", r, DEV)
        state = load_state(self.dir)
        by_seq = {e["seq"]: e for e in self.lines("FAKE-11")}
        self.assertEqual([e["action"] for e in by_seq.values()].count("ac-result"), 1)
        refs = {}
        for f in state["findings"]:
            [ref] = f["evidence"]
            self.assertEqual(ref["run"], "default")
            refs[f["fingerprint"]] = by_seq[ref["seq"]]
        ac, gap, wrong = (refs["ac-gap|FAKE-11#2|-"], refs["step-gap|FAKE-11#1|-"],
                          refs["incorrect-step|FAKE-11#2|-"])
        self.assertEqual((ac["action"], ac["result"], ac["catalog_id"], ac["apply_id"]),
                         ("ac-result", "unmet", None, state["applied"]["FAKE-11"]))
        self.assertEqual(ac["note"], "AC 2: Ingest client reads secret dev/fanflow/api-key")
        self.assertEqual((gap["action"], gap["result"], gap["note"]),
                         ("step-issue", "gap", "step 1: no lifecycle policy"))
        self.assertEqual((wrong["action"], wrong["result"], wrong["note"]),
                         ("step-issue", "incorrect", "step 2: wrong secret name"))

    def test_ac_and_step_notes_truncated(self):
        r = copy.deepcopy(R11)
        r["ac_results"][0].update(status="unverifiable", ac="x" * 2000)
        r["step_issues"] = [{"step": 1, "kind": "gap", "detail": "y" * 2000}]
        apply(self.dir, "FAKE-11", r, DEV)
        notes = [e["note"] for e in self.lines("FAKE-11") if e["action"] in ("ac-result", "step-issue")]
        self.assertEqual(len(notes), 2)
        self.assertTrue(all(len(n) == apply_result.NOTE_MAX for n in notes), [len(n) for n in notes])
        self.assertTrue(notes[0].startswith("AC 1: xxx"))

    def test_ac_findings_cite_committed_lines_after_crash_resume(self):
        r = copy.deepcopy(R11)
        r["ac_results"][0]["status"] = "unmet"
        with mock.patch("apply_result.atomic_write_json", side_effect=OSError("boom")):
            self.assertRaises(OSError, apply, self.dir, "FAKE-11", r, DEV)
        aid = apply(self.dir, "FAKE-11", r, DEV)
        [finding] = load_state(self.dir)["findings"]
        [line] = [e for e in Ledger(self.ledger, "default").entries() if e["seq"] == finding["evidence"][0]["seq"]]
        self.assertEqual((line["action"], line["apply_id"]), ("ac-result", aid))
        before = self.ledger.read_bytes()
        self.assertEqual(apply(self.dir, "FAKE-11", r, DEV), "skipped")
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_sim_failed_flag(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            apply_result.main([str(self.dir), "FAKE-11", "--sim-failed", "bad json twice"], dev_root=DEV)
        state = load_state(self.dir)
        aid = state["applied"]["FAKE-11"]
        self.assertTrue(re.match(r"^apply-FAKE-11-[0-9a-f]{8}$", aid))
        self.assertEqual(out.getvalue().strip(), aid)
        [finding] = state["findings"]
        self.assertEqual((finding["category"], finding["rule"], finding["tickets"], finding["origin"]),
                         ("sim-failed", "sim-failed", ["FAKE-11"], "apply"))
        self.assertIn("bad json twice", finding["detail"])
        self.assertEqual(state["versions"].get(self.cid("dev/us-east-1/-/s3-bucket/dev-events")), None)
        r = self.cli("FAKE-11", "--sim-failed", "again")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "skipped"), r.stderr)


if __name__ == "__main__":
    import unittest
    unittest.main()
