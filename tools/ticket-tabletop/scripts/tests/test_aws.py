from __future__ import annotations

import json
import os
import shlex
import stat
import unittest

from helpers import SKILL, TabletopTestCase  # noqa: F401

from aws_readonly import call, classify, load_allowlist, parse_params
from build_baseline import build
from tabletop_lib import TabletopError, atomic_write_json

STUB = """#!/bin/sh
{{ printf 'ARG %s\\n' "$@"; env; }} > {out}
printf '%s' {stderr} >&2
printf '%s' {stdout}
exit {rc}
"""


class AwsTestCase(TabletopTestCase):
    def setUp(self):
        super().setUp()
        self._old_path = os.environ["PATH"]
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.out = self.root / "stub-out.json"
        os.environ["PATH"] = f"{self.bin}:{self._old_path}"
        (self.dir / ".control").mkdir()
        atomic_write_json(self.dir / ".control" / "accounts.json",
                          {"accounts": {"dev": {"profile": "dev-profile", "account_id": "1", "arn": "a"}}})

    def tearDown(self):
        os.environ["PATH"] = self._old_path
        os.environ.pop("AWS_ENDPOINT_URL", None)
        os.environ.pop("AWS_CONFIG_FILE", None)
        super().tearDown()

    def stub(self, rc=0, stderr="", stdout=""):
        path = self.bin / "aws"
        path.write_text(STUB.format(out=shlex.quote(str(self.out)), rc=rc, stderr=shlex.quote(stderr), stdout=shlex.quote(stdout)))
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def seen(self):
        argv, env = [], {}
        for line in self.out.read_text().splitlines():
            if line.startswith("ARG "):
                argv.append(line[4:])
            elif "=" in line:
                k, v = line.split("=", 1)
                env[k] = v
        return {"argv": argv, "env": env}

    def ledger(self):
        path = self.dir / "setup-ledger.jsonl"
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


class CallTests(AwsTestCase):
    def test_allowed_call_ok(self):
        self.stub()
        out = call(self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        self.assertEqual(out, {"result": "ok", "data": {}})
        self.assertEqual(self.seen()["argv"], ["s3api", "head-bucket", "--bucket", "x", "--region", "us-east-1",
                                               "--output", "json", "--no-cli-pager"])

    def test_json_stdout_parsed(self):
        self.stub(stdout='{"a": 1}')
        out = call(self.dir, "dev", "sts", "GetCallerIdentity", [], "us-east-1")
        self.assertEqual(out, {"result": "ok", "data": {"a": 1}})

    def test_unparseable_stdout_is_error(self):
        self.stub(stdout="not json")
        out = call(self.dir, "dev", "sts", "GetCallerIdentity", [], "us-east-1")
        self.assertEqual(out, {"result": "error", "data": None})

    def test_failure_has_null_data(self):
        self.stub(rc=254, stderr="AccessDenied")
        out = call(self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        self.assertEqual(out, {"result": "denied", "data": None})

    def test_unlisted_operation_rejected(self):
        self.stub()
        with self.assertRaises(TabletopError):
            call(self.dir, "dev", "lambda", "GetFunction", ["--function-name", "x"], "us-east-1")
        self.assertFalse(self.out.exists())
        self.assertEqual(self.ledger()[-1]["action"], "aws-rejected")

    def test_unlisted_param_rejected_both_forms(self):
        self.stub()
        for args in (["--bucket", "x", "--cli-input-json", "{}"], ["--bucket", "x", "--cli-input-json={}"]):
            self.assertRaises(TabletopError, call, self.dir, "dev", "s3api", "HeadBucket", args, "us-east-1")
        self.assertFalse(self.out.exists())

    def test_file_url_rejected(self):
        self.stub()
        for args in (["--bucket=file:///etc/passwd"], ["--bucket", "fileb://x"]):
            self.assertRaises(TabletopError, call, self.dir, "dev", "s3api", "HeadBucket", args, "us-east-1")
        self.assertFalse(self.out.exists())

    def test_profile_flag_rejected(self):
        self.stub()
        for args in (["--bucket", "x", "--profile", "x"], ["--bucket", "x", "--profile=x"]):
            self.assertRaises(TabletopError, call, self.dir, "dev", "s3api", "HeadBucket", args, "us-east-1")
        self.assertFalse(self.out.exists())

    def test_bad_region_rejected(self):
        self.stub()
        self.assertRaises(TabletopError, call, self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "global")
        self.assertFalse(self.out.exists())

    def test_env_scrubbed(self):
        os.environ["AWS_ENDPOINT_URL"] = "http://evil"
        os.environ["AWS_CONFIG_FILE"] = "/tmp/evil"
        self.stub()
        call(self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        env = {k: v for k, v in self.seen()["env"].items() if k not in ("PWD", "SHLVL", "_", "OLDPWD")}
        self.assertEqual(set(env), {"PATH", "HOME", "AWS_PROFILE"})
        self.assertEqual(env["AWS_PROFILE"], "dev-profile")
        self.assertEqual(env["PATH"], f"/usr/bin:/bin:{self.bin}")

    def test_unpinned_account_rejected(self):
        self.stub()
        self.assertRaises(TabletopError, call, self.dir, "prod", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        self.assertFalse(self.out.exists())
        self.assertEqual(self.ledger()[-1]["action"], "aws-rejected")

    def test_missing_aws_cli(self):
        os.environ["PATH"] = str(self.bin)
        with self.assertRaises(TabletopError) as cm:
            call(self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        self.assertIn("aws CLI not found", str(cm.exception))

    def test_ledger_line_per_call(self):
        self.stub()
        call(self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        self.assertRaises(TabletopError, call, self.dir, "dev", "lambda", "GetFunction", [], "us-east-1")
        lines = self.ledger()
        self.assertEqual([x["action"] for x in lines], ["aws-call", "aws-rejected"])
        self.assertEqual(lines[0]["note"], "s3api HeadBucket dev us-east-1")
        self.assertEqual(lines[0]["actor"], "aws_readonly")
        self.assertNotIn("x", lines[0]["note"].split()[-3:])


class PureTests(unittest.TestCase):
    def test_classify(self):
        cases = {(254, "An error occurred (404) when calling HeadBucket"): "not-found", (254, "AccessDenied"): "denied",
                 (255, "Error when retrieving token from sso: Token has expired"): "auth-expired",
                 (254, "ThrottlingException"): "throttled", (1, "weird"): "error", (0, ""): "ok"}
        for (rc, err), want in cases.items():
            self.assertEqual(classify(rc, err, False), want)

    def test_timeout_is_error(self):
        self.assertEqual(classify(0, "", True), "error")

    def test_parse_params(self):
        self.assertEqual(parse_params(["--a", "1", "--b=2"], ["a", "b"]), {"a": "1", "b": "2"})
        for bad in (["--a", "1", "--a", "2"], ["--a", ""], ["--a=-x"], ["--a", "-x"], ["--c", "1"], ["pos"], ["--a"]):
            self.assertRaises(TabletopError, parse_params, bad, ["a", "b"])

    def test_allowlist_rows(self):
        rows = load_allowlist(SKILL)
        self.assertEqual(len(rows), 12)
        self.assertEqual(rows[("sts", "GetCallerIdentity")].params, [])
        self.assertEqual(rows[("s3api", "HeadBucket")].cli, "head-bucket")


class BaselineTests(AwsTestCase):
    def test_baseline_unmapped_and_untemplatable(self):
        self.stub()
        atomic_write_json(self.dir / "catalog.json", {"entries": {
            "C-001": {"kind": "s3-bucket", "key": "dev/us-east-1/-/s3-bucket/dev-a"},
            "C-002": {"kind": "s3-bucket", "key": "prod/us-east-1/-/s3-bucket/prod-a"},
            "C-003": {"kind": "s3-bucket", "key": "dev/us-east-1/-/s3-bucket/${team}-a"},
            "C-004": {"kind": "security-group", "key": "dev/us-east-1/-/security-group/sg"},
            "C-005": {"kind": "kafka-topic", "key": "dev/us-east-1/m/kafka-topic/t"},
            "C-006": {"kind": "kms-key", "key": "dev/us-east-1/-/kms-key/${env}-k"},
        }})
        out = build(self.dir)
        self.assertEqual(out["entries"], {
            "C-001": {"result": "ok", "account": "dev"},
            "C-002": {"result": "unmapped", "account": "prod"},
            "C-003": {"result": "untemplatable", "account": "dev"},
            "C-006": {"result": "ok", "account": "dev"},
        })
        self.assertEqual(self.seen()["argv"][:4], ["kms", "describe-key", "--key-id", "alias/dev-k"])
        self.assertEqual(len(self.ledger()), 2)


if __name__ == "__main__":
    unittest.main()
