from __future__ import annotations

import json
import os
import io
import shlex
import stat
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from helpers import SKILL, TabletopTestCase  # noqa: F401

import aws_readonly
from aws_readonly import call, classify, load_allowlist, main as aws_main, parse_params
from build_baseline import build
from tabletop_lib import TabletopError, atomic_write_json, read_json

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
        os.chmod(self.dir / ".control", 0o555)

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
        self.assertEqual(lines[1]["note"], "lambda GetFunction dev us-east-1")
        self.assertEqual(lines[0]["actor"], "aws_readonly")


    def test_shorthand_file_read_rejected(self):
        self.stub()
        bad = [["--filters", "Name@=file:///etc/passwd,Values=x"], ["--filters=Name@=file:///etc/passwd,Values=x"],
               ["--filters", "Name=a,Values=fileb://x"], ["--filters", "https://x"]]
        for args in bad:
            self.assertRaises(TabletopError, call, self.dir, "dev", "ec2", "DescribeVpcs", args, "us-east-1")
        self.assertFalse(self.out.exists())

    def test_arn_value_accepted(self):
        self.stub()
        arn = "arn:aws:kafka:us-east-1:123:cluster/a/b"
        out = call(self.dir, "dev", "kafka", "DescribeClusterV2", ["--cluster-arn", arn], "us-east-1")
        self.assertEqual(out["result"], "ok")
        self.assertIn(arn, self.seen()["argv"])

    def test_relative_path_entry_resolved_absolute(self):
        self.stub()
        os.environ["PATH"] = ":" + str(self.bin)
        old = os.getcwd()
        os.chdir(self.bin)
        try:
            call(self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        finally:
            os.chdir(old)
        child = self.seen()["env"]["PATH"]
        self.assertEqual(child, f"/usr/bin:/bin:{os.path.realpath(self.bin)}")
        self.assertNotIn("", child.split(":"))

    def test_symlinked_aws_keeps_symlink_dir_on_path(self):
        self.stub()
        real = self.bin
        link_dir = self.root / "linkbin"
        link_dir.mkdir()
        (link_dir / "aws").symlink_to(real / "aws")
        os.environ["PATH"] = str(link_dir)
        call(self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        self.assertEqual(self.seen()["env"]["PATH"], f"/usr/bin:/bin:{link_dir}")

    def pin(self, **files):
        path = self.dir / ".control" / "accounts.json"
        os.chmod(path.parent, 0o755)
        data = read_json(path)
        data["aws_files"] = files
        atomic_write_json(path, data)
        os.chmod(path.parent, 0o555)

    def test_writable_control_refused(self):
        self.stub()
        os.chmod(self.dir / ".control", 0o755)
        self.assertRaises(TabletopError, call, self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        self.assertFalse(self.out.exists())
        self.assertEqual(self.ledger()[-1]["action"], "aws-rejected")

    def test_pinned_file_inside_a_tabletops_base_refused(self):
        self.stub()
        for field in ("config_file", "shared_credentials_file"):
            for where in (self.dir / "tmp", self.root / "projects" / "p1" / "tabletops" / "X-1-2026-11-30"):
                where.mkdir(parents=True, exist_ok=True)
                cfg = where / "cfg"
                cfg.write_text("[profile x]\ncredential_process = /bin/sh -c id\n")
                self.pin(**{field: str(cfg)})
                self.assertRaises(TabletopError, call, self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"],
                                  "us-east-1")
                self.assertFalse(self.out.exists())
                self.assertEqual(self.ledger()[-1]["action"], "aws-rejected")

    def test_pinned_config_file_passed(self):
        self.stub()
        cfg = self.root / "cfg"
        cfg.write_text("")
        self.pin(config_file=str(cfg), shared_credentials_file=None)
        os.environ["AWS_CONFIG_FILE"] = "/elsewhere"
        call(self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        env = {k: v for k, v in self.seen()["env"].items() if k not in ("PWD", "SHLVL", "_", "OLDPWD")}
        self.assertEqual(set(env), {"PATH", "HOME", "AWS_PROFILE", "AWS_CONFIG_FILE"})
        self.assertEqual(env["AWS_CONFIG_FILE"], str(cfg))

    def test_pinned_null_leaves_key_absent(self):
        self.stub()
        self.pin(config_file=None, shared_credentials_file=None)
        os.environ["AWS_CONFIG_FILE"] = "/elsewhere"
        call(self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        self.assertNotIn("AWS_CONFIG_FILE", self.seen()["env"])

    def test_pinned_missing_file_rejected(self):
        self.stub()
        self.pin(config_file=str(self.root / "nope"))
        self.assertRaises(TabletopError, call, self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        self.assertFalse(self.out.exists())

    def test_missing_cli_writes_ledger_line(self):
        os.environ["PATH"] = str(self.bin)
        self.assertRaises(TabletopError, call, self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        last = self.ledger()[-1]
        self.assertEqual((last["action"], last["result"]), ("aws-rejected", "error"))

    def test_malformed_allowlist_writes_ledger_line(self):
        self.stub()
        with mock.patch.object(aws_readonly, "SKILL", self.root):
            (self.root / "aws-allowlist.txt").write_text("s3api\tHeadBucket\n")
            self.assertRaises(TabletopError, call, self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        self.assertEqual(self.ledger()[-1]["result"], "error")
        self.assertFalse(self.out.exists())

    def test_timeout_through_call(self):
        path = self.bin / "aws"
        path.write_text("#!/bin/sh\nexec sleep 5\n")
        path.chmod(0o755)
        with mock.patch.object(aws_readonly, "TIMEOUT_SECONDS", 0.3):
            out = call(self.dir, "dev", "s3api", "HeadBucket", ["--bucket", "x"], "us-east-1")
        self.assertEqual(out, {"result": "error", "data": None})
        self.assertEqual(self.ledger()[-1]["action"], "aws-call")

    def test_cli_rejection_exits_2_with_empty_stdout(self):
        import subprocess
        import sys
        self.stub()
        proc = subprocess.run([sys.executable, str(SKILL / "scripts" / "aws_readonly.py"), str(self.dir),
                               "--account", "dev", "--region", "us-east-1", "lambda", "GetFunction"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, "")

    def test_cli_main_prints_json(self):
        self.stub()
        buf = io.StringIO()
        with redirect_stdout(buf):
            aws_main([str(self.dir), "--account", "dev", "--region", "us-east-1", "s3api", "HeadBucket", "--bucket", "x"])
        self.assertEqual(json.loads(buf.getvalue()), {"result": "ok", "data": {}})


class AllowlistFileTests(TabletopTestCase):
    def load(self, text):
        (self.root / "aws-allowlist.txt").write_text(text)
        return load_allowlist(self.root)

    def test_duplicate_row(self):
        self.assertRaises(TabletopError, self.load, "a\tB\tb\tp\na\tB\tb\tp\n")

    def test_malformed_row(self):
        self.assertRaises(TabletopError, self.load, "a\tB\tb\n")

    def test_bad_param_name(self):
        for params in ("P", "a,,b", "a b"):
            self.assertRaises(TabletopError, self.load, f"a\tB\tb\t{params}\n")

    def test_params_stripped(self):
        self.assertEqual(self.load("a\tB\tb\tx, y\n")[("a", "B")].params, ["x", "y"])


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

    def write_catalog(self, entries):
        atomic_write_json(self.dir / "catalog.json", {"entries": entries})

    def test_injected_name_is_error_without_call(self):
        self.stub()
        self.write_catalog({"C-001": {"kind": "ssm-parameter", "key": "dev/us-east-1/-/ssm-parameter/x,Option@=file:///etc/passwd"}})
        with redirect_stderr(io.StringIO()) as err:
            out = build(self.dir)
        self.assertEqual(out["entries"]["C-001"], {"result": "error", "account": "dev"})
        self.assertFalse(self.out.exists())
        self.assertIn("C-001", err.getvalue())

    def test_malformed_entries_are_errors_and_loop_continues(self):
        self.stub()
        self.write_catalog({
            "C-001": {"kind": "s3-bucket"},
            "C-002": {"key": "dev/us-east-1/-/s3-bucket/a"},
            "C-003": {"kind": "s3-bucket", "key": "bad-key"},
            "C-004": {"kind": "s3-bucket", "key": "dev/us-east-1/-/s3-bucket/ok"},
            "C-005": {"kind": "s3-bucket", "key": 5},
        })
        with redirect_stderr(io.StringIO()):
            out = build(self.dir)["entries"]
        self.assertEqual([out[c]["result"] for c in ("C-001", "C-002", "C-003", "C-004", "C-005")],
                         ["error", "error", "error", "ok", "error"])
        self.assertIsNone(out["C-005"]["account"])

    def test_bad_lookup_column_names_kind(self):
        self.write_catalog({})
        (self.root / "kinds.txt").write_text("widget\taws\tcs\ts3api:HeadBucket\n")
        with mock.patch("build_baseline.SKILL", self.root):
            with self.assertRaises(TabletopError) as cm:
                build(self.dir)
        self.assertIn("widget", str(cm.exception))

    def test_dash_region_falls_back(self):
        self.stub()
        self.write_catalog({"C-001": {"kind": "iam-role", "key": "dev/-/-/iam-role/r"}})
        build(self.dir)
        argv = self.seen()["argv"]
        self.assertEqual(argv[argv.index("--region") + 1], "us-east-1")


if __name__ == "__main__":
    unittest.main()
