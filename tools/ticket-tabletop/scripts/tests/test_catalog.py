from __future__ import annotations

import contextlib
import copy
import io
import json

from helpers import FIXTURES, SKILL, TabletopTestCase

from tabletop_lib import TabletopError, load_kinds, read_json
from validate_catalog import main, merge, verify_declaration

FEATURE = FIXTURES / "feature"
DEV = FIXTURES / "dev"
KINDS = load_kinds(SKILL)
SNAPSHOT = read_json(FEATURE / "snapshot.json")
RUN1 = read_json(FEATURE / "catalog-run1.json")
RUN2 = read_json(FEATURE / "catalog-run2.json")
NS_KEY = "dev/us-east-1/dev-eks/k8s-namespace/fanflow"
ROLE = "dev/us-east-1/-/iam-role/dev-fanflow-writer"


def entry(key, kind, mentioned_by, declared=None):
    return {"kind": kind, "key": key, "description": "d", "mentioned_by": mentioned_by, "declared": declared}


class CatalogTests(TabletopTestCase):
    def test_ids_stable_and_sorted(self):
        cat, _ = merge([copy.deepcopy(RUN1), copy.deepcopy(RUN2)], SNAPSHOT, KINDS)
        cat2, _ = merge([copy.deepcopy(RUN2), copy.deepcopy(RUN1)], SNAPSHOT, KINDS)
        self.assertEqual(cat, cat2)
        ids = sorted(cat["entries"])
        self.assertEqual(ids[0], "C-001")
        self.assertEqual(len(ids), 12)
        keys = [cat["entries"][i]["key"] for i in ids]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(cat["entries"]["C-001"]["origin"], "catalog-pass")

    def test_seen_in_runs(self):
        run2 = copy.deepcopy(RUN2)
        run2["entries"].append(entry("dev/us-east-1/-/vpc/extra", "vpc", ["FAKE-14"]))
        cat, diff = merge([RUN1, run2], SNAPSHOT, KINDS)
        cid = next(i for i, e in cat["entries"].items() if e["key"].endswith("vpc/extra"))
        self.assertEqual(cat["entries"][cid]["seen_in_runs"], [2])
        self.assertIn(cid, diff["single_run"])

    def test_split_merge_flagged(self):
        run1 = copy.deepcopy(RUN1)
        run2 = copy.deepcopy(RUN2)
        run1["entries"] = [e for e in run1["entries"] if e["kind"] != "iam-role"]
        run1["entries"].append(entry(ROLE, "iam-role", ["FAKE-24"]))
        run2["entries"] = [e for e in run2["entries"] if e["kind"] != "iam-role"]
        run2["entries"] += [entry(ROLE, "iam-role", ["FAKE-24"]),
                            entry("dev/us-east-1/-/iam-role/dev-other", "iam-role", ["FAKE-24"])]
        _, diff = merge([run1, run2], SNAPSHOT, KINDS)
        self.assertEqual(diff["split_merge"], [{"ticket": "FAKE-24", "kind": "iam-role", "run1": [ROLE],
                                                "run2": [ROLE, "dev/us-east-1/-/iam-role/dev-other"]}])

    def test_unknown_kind_rejected(self):
        run = {"run": 1, "epic": "FAKE-1", "entries": [entry("dev/us-east-1/-/widget/x", "widget", ["FAKE-11"])]}
        with self.assertRaises(TabletopError):
            merge([run], SNAPSHOT, KINDS)

    def test_unmentioned_entry_rejected(self):
        run = {"run": 1, "epic": "FAKE-1", "entries": [entry("dev/us-east-1/-/vpc/x", "vpc", [])]}
        with self.assertRaises(TabletopError):
            merge([run], SNAPSHOT, KINDS)
        run["entries"] = [entry("dev/us-east-1/-/vpc/x", "vpc", ["NOPE-1"])]
        with self.assertRaises(TabletopError):
            merge([run], SNAPSHOT, KINDS)

    def test_declaration_ok(self):
        self.assertTrue(verify_declaration("fake-infra/main.tf:7", NS_KEY, DEV)[0])

    def test_declaration_symlink_escape(self):
        self.assertFalse(verify_declaration("escape/hosts:1", NS_KEY, DEV)[0])

    def test_declaration_line_lacks_name(self):
        self.assertFalse(verify_declaration("fake-infra/main.tf:1", NS_KEY, DEV)[0])

    def test_declaration_template_expanded(self):
        key = "dev/us-east-1/-/s3-bucket/${env}-fanflow-raw"
        self.assertTrue(verify_declaration("fake-infra/main.tf:10", key, DEV)[0])

    def test_declaration_secret_file_refused_generically(self):
        dev = self.root / "dev"
        (dev / "repo" / ".docker").mkdir(parents=True)
        (dev / "repo" / "nested").mkdir()
        key = "dev/us-east-1/-/s3-bucket/api-token"
        for rel in (".env", ".env.prod", "nested/terraform.tfvars", "x.tfvars.json", ".docker/config.json",
                    "my-secret.yaml", "id_rsa"):
            (dev / "repo" / rel).write_text("API-TOKEN=abc\n")
        (dev / "repo" / "link.tf").symlink_to(dev / "repo" / ".env")
        reasons = set()
        for rel in (".env", ".env.prod", "nested/terraform.tfvars", "x.tfvars.json", ".docker/config.json",
                    "my-secret.yaml", "id_rsa", "link.tf"):
            for line in ("1", "2", "999"):
                ok, reason = verify_declaration(f"repo/{rel}:{line}", key, dev)
                self.assertFalse(ok, rel)
                reasons.add(reason)
        self.assertEqual(len(reasons), 1, reasons)
        self.assertNotIn("line", reasons.pop())

    def test_declaration_bad_shapes(self):
        for ev in ("../x:1", "/etc/hosts:1", "fake-infra/main.tf", "fake-infra/main.tf:99", "fake-infra:1",
                   "fake-infra/main.tf:0", "fake-infra/main.tf:x",
                   "fake-infra/main.tf:\u00b2", "fake-infra/main.tf:\u0667"):
            self.assertFalse(verify_declaration(ev, NS_KEY, DEV)[0], ev)

    def test_cli_writes_catalog_diff_state_ledger(self):
        runs = self.dir / "catalog-runs"
        runs.mkdir()
        run1 = copy.deepcopy(RUN1)
        run1["entries"][0]["declared"] = {"evidence": "fake-infra/main.tf:1"}
        (runs / "run1-FAKE-1.json").write_text(json.dumps(run1))
        (runs / "run2-FAKE-1.json").write_text(json.dumps(RUN2))
        (self.dir / "snapshot.json").write_text(json.dumps(SNAPSHOT))
        (self.dir / "state.json").write_text(json.dumps({"versions": {}}))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main([str(self.dir)], dev_root=DEV)
        self.assertEqual(out.getvalue().strip(), str(self.dir / "catalog.json"))
        cat = read_json(self.dir / "catalog.json")
        diff = read_json(self.dir / "catalog-diff.json")
        state = read_json(self.dir / "state.json")
        ssm = next(i for i, e in cat["entries"].items() if e["kind"] == "ssm-parameter")
        self.assertEqual(state["versions"][ssm][0]["source"], "declared-in-code")
        seq = state["versions"][ssm][0]["evidence"]["seq"]
        lines = [json.loads(ln) for ln in (self.dir / "setup-ledger.jsonl").read_text().splitlines()]
        accepted = next(ln for ln in lines if ln["seq"] == seq)
        self.assertEqual(accepted["action"], "exists")
        self.assertEqual(len(diff["bad_declarations"]), 1)
        self.assertTrue(any(ln["action"] == "exists-rejected" for ln in lines))

    def test_cli_rejection_writes_nothing(self):
        runs = self.dir / "catalog-runs"
        runs.mkdir()
        bad = {"run": 1, "epic": "FAKE-1", "entries": [entry("dev/us-east-1/-/vpc/x", "vpc", [])]}
        (runs / "run1-FAKE-1.json").write_text(json.dumps(bad))
        (self.dir / "snapshot.json").write_text(json.dumps(SNAPSHOT))
        (self.dir / "state.json").write_text(json.dumps({"versions": {}}))
        with self.assertRaises(TabletopError):
            main([str(self.dir)], dev_root=DEV)
        self.assertFalse((self.dir / "catalog.json").exists())
        self.assertFalse((self.dir / "setup-ledger.jsonl").exists())

    def test_kind_mismatch_rejected(self):
        run = {"run": 1, "epic": "FAKE-1", "entries": [entry("dev/us-east-1/-/vpc/x", "iam-role", ["FAKE-11"])]}
        with self.assertRaises(TabletopError):
            merge([run], SNAPSHOT, KINDS)

    def test_malformed_runs_rejected_as_listed_errors(self):
        good = entry("dev/us-east-1/-/vpc/x", "vpc", ["FAKE-11"])
        bad_runs = [
            {"entries": []},
            {"run": 1},
            {"run": 1, "entries": ["x"]},
            {"run": 1, "entries": [{k: v for k, v in good.items() if k != "key"}]},
            {"run": 1, "entries": [{k: v for k, v in good.items() if k != "kind"}]},
            {"run": 1, "entries": [{k: v for k, v in good.items() if k != "mentioned_by"}]},
            {"run": 1, "entries": [dict(good, mentioned_by="FAKE-11")]},
            {"run": 1, "entries": [dict(good, declared="x")]},
            [],
        ]
        for run in bad_runs:
            with self.assertRaises(TabletopError, msg=run):
                merge([run], SNAPSHOT, KINDS)
