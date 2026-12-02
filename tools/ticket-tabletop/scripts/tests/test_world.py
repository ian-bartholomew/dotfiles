from __future__ import annotations

import contextlib
import copy
import io
import json
from unittest import mock

from helpers import FIXTURES, SKILL, TabletopTestCase

import make_brief
from build_graph import build
from tabletop_lib import TabletopError, extract_ac, load_kinds, load_severity, read_json
from validate_catalog import main as validate_main
from validate_catalog import merge
from world import ancestors, base_versions, visible

FEATURE = FIXTURES / "feature"
DEV = FIXTURES / "dev"
KINDS = load_kinds(SKILL)
TABLE = load_severity(SKILL)
SNAPSHOT = read_json(FEATURE / "snapshot.json")
RUN1 = read_json(FEATURE / "catalog-run1.json")
RUN2 = read_json(FEATURE / "catalog-run2.json")
BASELINE = read_json(FEATURE / "baseline.json")
EXTERNAL = read_json(FEATURE / "external.json")
GRAPH = build(copy.deepcopy(SNAPSHOT), TABLE)
CATALOG = merge([copy.deepcopy(RUN1), copy.deepcopy(RUN2)], SNAPSHOT, KINDS)[0]["entries"]


def cid(key):
    return next(i for i, e in CATALOG.items() if e["key"] == key)


BUCKET_RAW = cid("dev/us-east-1/-/s3-bucket/${env}-fanflow-raw")
BUCKET_EVENTS = cid("dev/us-east-1/-/s3-bucket/dev-events")
ROLE = cid("dev/us-east-1/-/iam-role/dev-fanflow-writer")
SSM_ENDPOINT = cid("dev/us-east-1/-/ssm-parameter//fanflow/dev/endpoint")
TOPIC = cid("dev/us-east-1/dev-msk/kafka-topic/fanflow-events")
SECRET = cid("dev/us-east-1/-/secret/dev/fanflow/api-key")
EKS = cid("dev/us-east-1/-/eks-cluster/dev-eks")
NAMESPACE = cid("dev/us-east-1/dev-eks/k8s-namespace/fanflow")
DOD = ["access", "secrets provisioning", "runbook", "monitoring", "rollout", "data migration", "cross-team approval"]


def declared(seq):
    return {"version": 1, "attrs": {}, "producer": None, "source": "declared-in-code",
            "evidence": {"run": "setup", "seq": seq}}


class WorldTests(TabletopTestCase):
    def setUp(self):
        super().setUp()
        self.st = {"versions": {SSM_ENDPOINT: [declared(1)], NAMESPACE: [declared(2)]}}
        self.base = base_versions(self.st, BASELINE, EXTERNAL, KINDS, CATALOG)
        self.seq = 0

    def sim(self, catalog_id, producer, version, **attrs):
        self.seq += 1
        v = {"version": version, "attrs": attrs, "producer": producer, "source": "sim",
             "evidence": {"run": "default", "seq": self.seq}}
        self.st["versions"].setdefault(catalog_id, []).append(v)
        return v

    def see(self, ticket, catalog_id):
        return visible(self.st, GRAPH, self.base, ticket, catalog_id)

    def test_non_blocker_create_invisible(self):
        self.sim(BUCKET_RAW, "FAKE-13", 1)
        self.assertEqual(self.see("FAKE-12", BUCKET_RAW), [])

    def test_own_version_visible(self):
        v = self.sim(BUCKET_RAW, "FAKE-13", 1)
        self.assertEqual(self.see("FAKE-13", BUCKET_RAW), [v])

    def test_newest_along_chain(self):
        self.sim(BUCKET_EVENTS, "FAKE-11", 1)
        v2 = self.sim(BUCKET_EVENTS, "FAKE-11", 2, retention_days=30)
        v3 = self.sim(BUCKET_EVENTS, "FAKE-16", 3, retention_days=30, export=True)
        self.assertEqual(self.see("FAKE-15", BUCKET_EVENTS), [v2])
        self.assertEqual(self.see("FAKE-16", BUCKET_EVENTS), [v3])
        dependents = [b for a, b in GRAPH["edges"] if a == "FAKE-16"]
        self.assertTrue(dependents)
        for ticket in dependents:
            self.assertEqual(self.see(ticket, BUCKET_EVENTS), [v3], ticket)

    def test_non_blocker_modify_invisible(self):
        v1 = self.sim(BUCKET_EVENTS, "FAKE-11", 1)
        self.sim(BUCKET_EVENTS, "FAKE-15", 2, encryption="kms")
        self.assertEqual(self.see("FAKE-16", BUCKET_EVENTS), [v1])

    def test_unordered_modifiers_collide(self):
        self.sim(ROLE, "FAKE-13", 1)
        self.sim(ROLE, "FAKE-24", 2, s3_write="dev-events")
        self.sim(ROLE, "FAKE-25", 3, kms_decrypt=True)
        seen = self.see("FAKE-26", ROLE)
        self.assertEqual(len(seen), 2)
        self.assertEqual({v["producer"] for v in seen}, {"FAKE-24", "FAKE-25"})

    def test_real_visible_everywhere(self):
        for ticket in GRAPH["nodes"]:
            self.assertEqual(self.see(ticket, EKS), [{"version": 0, "attrs": {}, "producer": None, "source": "real",
                                                      "evidence": None, "account": "dev"}], ticket)

    def test_declared_not_deployed_dropped(self):
        self.assertEqual(self.see("FAKE-2", SSM_ENDPOINT), [])
        self.assertEqual(self.see("FAKE-2", NAMESPACE), [declared(2)])

    def test_done_external_visible(self):
        expected = [{"version": 0, "attrs": {"partitions": 6}, "producer": "FAKE-17", "source": "external",
                     "evidence": None, "basis": "ac"}]
        self.assertTrue(self.see("FAKE-18", TOPIC))
        self.assertEqual(self.see("FAKE-18", TOPIC), expected)
        self.assertEqual(self.see("FAKE-2", TOPIC), expected)

    def test_out_of_tree_only_to_linked(self):
        self.assertIn("OUT-5", ancestors(GRAPH, "FAKE-11"))
        self.assertIn("OUT-5", ancestors(GRAPH, "FAKE-15"))
        self.assertEqual([v["producer"] for v in self.see("FAKE-11", SECRET)], ["OUT-5"])
        self.assertEqual(self.see("FAKE-12", SECRET), [])
        self.assertEqual(self.see("FAKE-15", SECRET), [])

    def test_real_beats_declared(self):
        self.st["versions"][EKS] = [declared(3)]
        base = base_versions(self.st, BASELINE, EXTERNAL, KINDS, CATALOG)
        seen = visible(self.st, GRAPH, base, "FAKE-2", EKS)
        self.assertEqual([v["source"] for v in seen], ["real"])

    def test_cancelled_out_of_tree_hidden(self):
        snap = copy.deepcopy(SNAPSHOT)
        snap["issues"]["OUT-5"].update(status_category="done", resolution="Won't Do")
        graph = build(snap, TABLE)
        self.assertEqual(graph["external"]["OUT-5"]["status_class"], "void")
        self.assertIn(["OUT-5", "FAKE-11"], graph["external_edges"])
        self.assertEqual(visible(self.st, graph, self.base, "FAKE-11", SECRET), [])

    def test_not_found_drop_is_aws_only(self):
        baseline = copy.deepcopy(BASELINE)
        baseline["entries"][NAMESPACE] = {"result": "not-found", "account": "dev"}
        baseline["entries"][SSM_ENDPOINT] = {"result": "not-found", "account": "dev"}
        base = base_versions(self.st, baseline, EXTERNAL, KINDS, CATALOG)
        self.assertEqual(visible(self.st, GRAPH, base, "FAKE-2", NAMESPACE), [declared(2)])
        self.assertEqual(visible(self.st, GRAPH, base, "FAKE-2", SSM_ENDPOINT), [])

    def test_removed_cycle_edge_grants_nothing(self):
        self.assertIn(["FAKE-22", "FAKE-21"], GRAPH["removed_edges"])
        deployment = cid("dev/us-east-1/dev-eks/k8s-deployment/fanflow-api")
        self.sim(deployment, "FAKE-22", 1)
        self.assertEqual(self.see("FAKE-21", deployment), [])

    def test_brief_shape(self):
        snap = copy.deepcopy(SNAPSHOT)
        snap["issues"]["FAKE-11"]["subtasks"] = ["FAKE-111"]
        snap["issues"]["FAKE-111"] = dict(snap["issues"]["FAKE-11"], key="FAKE-111", summary="Tag the bucket",
                                          description="Add owner tags", issuetype="Sub-task", parent="FAKE-11",
                                          subtasks=[], blocks=[], blocked_by=[])
        runs = self.dir / "catalog-runs"
        runs.mkdir()
        (runs / "run1-FAKE-1.json").write_text(json.dumps(RUN1))
        (runs / "run2-FAKE-1.json").write_text(json.dumps(RUN2))
        (self.dir / "snapshot.json").write_text(json.dumps(snap))
        (self.dir / "state.json").write_text(json.dumps({"versions": {}}))
        (self.dir / "graph.json").write_text(json.dumps(build(copy.deepcopy(snap), TABLE)))
        (self.dir / "baseline.json").write_text(json.dumps(BASELINE))
        (self.dir / "external.json").write_text(json.dumps(EXTERNAL))
        with contextlib.redirect_stdout(io.StringIO()):
            validate_main([str(self.dir)], dev_root=DEV)
            make_brief.main([str(self.dir), "FAKE-2"])
            make_brief.main([str(self.dir), "FAKE-11"])

        brief = read_json(self.dir / "runs" / "default" / "briefs" / "FAKE-2.json")
        self.assertEqual(brief["brief_version"], 1)
        self.assertEqual(brief["max_tool_calls"], 25)
        self.assertEqual(brief["dod_checklist"], DOD)
        self.assertEqual(brief["kinds"], list(KINDS))
        self.assertEqual(brief["catalog"], read_json(self.dir / "catalog.json")["entries"])
        self.assertEqual(set(brief["visible"]), set(brief["catalog"]))
        self.assertEqual(brief["visible"][SSM_ENDPOINT], [])
        self.assertEqual([v["source"] for v in brief["visible"][EKS]], ["real"])
        self.assertEqual(brief["repo_hints"], ["fake-infra/main.tf"])
        desc = snap["issues"]["FAKE-2"]["description"]
        self.assertEqual(brief["ticket"], {"key": "FAKE-2", "summary": snap["issues"]["FAKE-2"]["summary"],
                                           "description": desc, "points": snap["issues"]["FAKE-2"].get("points"),
                                           "ac": extract_ac(desc), "subtasks": []})
        self.assertTrue(brief["ticket"]["ac"])

        brief11 = read_json(self.dir / "runs" / "default" / "briefs" / "FAKE-11.json")
        self.assertEqual(brief11["ticket"]["subtasks"],
                         [{"key": "FAKE-111", "summary": "Tag the bucket", "description": "Add owner tags"}])
        self.assertEqual(brief11["repo_hints"], [])
        self.assertEqual([v["producer"] for v in brief11["visible"][SECRET]], ["OUT-5"])

        with self.assertRaises(TabletopError):
            make_brief.main([str(self.dir), "FAKE-17"])

    def test_brief_key_must_be_a_ticket_key(self):
        target = self.root / "victim"
        for key in (str(target), "../../../victim", "FAKE-2/../../x", "fake-2"):
            with self.subTest(key=key), mock.patch.object(make_brief, "make_brief", return_value={}):
                with self.assertRaises(TabletopError), contextlib.redirect_stdout(io.StringIO()):
                    make_brief.main([str(self.dir), key])
        self.assertFalse((self.root / "victim.json").exists())
        self.assertFalse((self.dir / "runs").exists())


if __name__ == "__main__":
    import unittest
    unittest.main()
