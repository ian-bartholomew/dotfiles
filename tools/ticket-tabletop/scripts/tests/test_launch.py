from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import subprocess
import shutil
import tempfile
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

from helpers import SKILL, TabletopTestCase

from tabletop_guard import load_guard_config
from tabletop_lib import (ATLASSIAN_DENY_TOOLS, ATLASSIAN_PREFIX, ATLASSIAN_READ_TOOLS, ENGINEER, SESSION_SCRIPTS,
                          TabletopError)
import launch
from launch import build_argv, check_shim, main, read_dirs, parse_accounts, parse_args, pick_dir, render_settings, restricted_flags

TEMPLATE = (SKILL / "templates" / "tabletop-settings.json").read_text()
NOW = datetime(2026, 11, 30, 15, 2, tzinfo=timezone.utc)


def mode(p: Path) -> int:
    return stat.S_IMODE(os.stat(p).st_mode)


class FakeRunner:
    def __init__(self, help_text="usage: claude --restricted", sts=None, session_rc=0):
        self.calls = []
        self.kws = []
        self.help_text = help_text
        self.sts = list(sts or [])
        self.session_rc = session_rc

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        self.kws.append(kw)
        if argv[-1:] == ["--help"]:
            return subprocess.CompletedProcess(argv, 0, stdout=self.help_text, stderr="")
        if argv[:3] == ["aws", "sts", "get-caller-identity"]:
            rc, out = self.sts.pop(0)
            return subprocess.CompletedProcess(argv, rc, stdout=out, stderr="boom")
        if argv[:3] == ["aws", "sso", "login"]:
            return subprocess.CompletedProcess(argv, 0)
        if "verify_audit.py" in " ".join(argv):
            return subprocess.CompletedProcess(argv, 0, stdout="Audit: verified", stderr="")
        return subprocess.CompletedProcess(argv, self.session_rc)


IDENT = (0, json.dumps({"Account": "123", "Arn": "arn:aws:iam::123:role/x"}))


class ParseTests(TabletopTestCase):
    def test_bad_key_refused(self):
        self.assertRaises(TabletopError, parse_args, ["fesfeat-1"])

    def test_bad_project_refused(self):
        self.assertRaises(TabletopError, parse_args, ["FAKE-1", "--project", "No_Caps"])

    def test_trailing_newline_refused(self):
        self.assertRaises(TabletopError, parse_args, ["FAKE-1\n"])
        self.assertRaises(TabletopError, parse_accounts, "dev=fes-dev\n")

    def test_missing_project_refused(self):
        self.assertRaises(TabletopError, parse_args, ["FAKE-1", "--project", "nope"])

    def test_missing_snapshot_refused(self):
        self.assertRaises(TabletopError, parse_args, ["FAKE-1", "--snapshot", str(self.root / "no.json")])

    def test_accounts_parse(self):
        self.assertEqual(parse_accounts("dev=fes-dev,prod=fes-prod"), {"dev": "fes-dev", "prod": "fes-prod"})

    def test_accounts_empty(self):
        self.assertEqual(parse_accounts(None), {})

    def test_accounts_bad_profile(self):
        self.assertRaises(TabletopError, parse_accounts, "dev=a;b")


class PickDirTests(TabletopTestCase):
    def setUp(self):
        super().setUp()
        self.base = self.root / "fresh"
        self.base.mkdir()

    def test_pick_dir_new(self):
        self.assertEqual(pick_dir(self.base, "FAKE-1", NOW, "ask"), (self.base / "FAKE-1-2026-11-30", False))

    def _existing(self, status):
        d = self.base / "FAKE-1-2026-11-30"
        d.mkdir()
        (d / "state.json").write_text(json.dumps({"status": status}))
        return d

    def test_pick_dir_corrupt_state_is_a_tabletop_error(self):
        d = self._existing("in-progress")
        for body in ("{not json", "[1, 2]"):
            with self.subTest(body=body):
                (d / "state.json").write_text(body)
                with self.assertRaises(TabletopError) as cm:
                    pick_dir(self.base, "FAKE-1", NOW, "yes")
                self.assertIn("state.json", str(cm.exception))

    def test_pick_dir_complete_gets_hhmm(self):
        self._existing("complete")
        self.assertEqual(pick_dir(self.base, "FAKE-1", NOW, "ask"), (self.base / "FAKE-1-2026-11-30-1502", False))

    def test_pick_dir_resume_yes(self):
        d = self._existing("in-progress")
        self.assertEqual(pick_dir(self.base, "FAKE-1", NOW, "yes"), (d, True))

    def test_pick_dir_resume_no(self):
        self._existing("in-progress")
        self.assertEqual(pick_dir(self.base, "FAKE-1", NOW, "no"), (self.base / "FAKE-1-2026-11-30-1502", False))


class SettingsTests(TabletopTestCase):
    def test_settings_has_no_global_allows(self):
        allow = render_settings(TEMPLATE, self.dir, SKILL, None)["permissions"]["allow"]
        bash = [r for r in allow if r.startswith("Bash(")]
        self.assertTrue(all(r.startswith(f"Bash(python3 {SKILL}/scripts/") for r in bash))
        self.assertFalse([r for r in allow if "claude_ai" in r or "datadog" in r])

    def test_settings_bash_rule_per_script(self):
        allow = render_settings(TEMPLATE, self.dir, SKILL, None)["permissions"]["allow"]
        bash = [r for r in allow if r.startswith("Bash(")]
        self.assertEqual(sorted(bash), sorted(f"Bash(python3 {SKILL}/scripts/{n}.py *)" for n in SESSION_SCRIPTS))
        self.assertEqual(len(bash), 11)
        self.assertIn(f"Bash(python3 {SKILL}/scripts/session_check.py *)", bash)

    def test_settings_hooks_block_on_failure(self):
        hooks = render_settings(TEMPLATE, self.dir, SKILL, None)["hooks"]
        entries = [h for ev in hooks.values() for m in ev for h in m["hooks"]]
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(h["onFailure"] == "block" for h in entries))

    def test_settings_path_with_quote_stays_valid_json(self):
        weird = self.root / 'a"b\\c'
        allow = render_settings(TEMPLATE, weird, SKILL, None)["permissions"]["allow"]
        self.assertIn(f"Read(/{weird}/**)", allow)

    def test_settings_denies(self):
        deny = render_settings(TEMPLATE, self.dir, SKILL, None)["permissions"]["deny"]
        for rule in ("mcp__plugin_fbg-core_datadog", "mcp__claude_ai_*"):
            self.assertIn(rule, deny)
        for tool in ATLASSIAN_DENY_TOOLS:
            self.assertIn(ATLASSIAN_PREFIX + tool, deny)
        self.assertNotIn("mcp__plugin_fbg-core_atlassian", deny)
        self.assertFalse([r for r in deny if r.startswith("mcp__atlassian__")])
        for name in (".control/**", ".claude/**", ".mcp.json", "CLAUDE.md", "CLAUDE.local.md"):
            self.assertIn(f"Edit(/{self.dir}/{name})", deny)

    def test_settings_mcp_allow_is_exactly_the_read_tools(self):
        allow = render_settings(TEMPLATE, self.dir, SKILL, None)["permissions"]["allow"]
        self.assertEqual(sorted(r for r in allow if r.startswith("mcp__")),
                         sorted(ATLASSIAN_PREFIX + t for t in ATLASSIAN_READ_TOOLS))

    def test_settings_have_no_write_rules(self):
        settings = render_settings(TEMPLATE, self.dir, SKILL, self.root / "projects" / "p1")
        rules = settings["permissions"]["allow"] + settings["permissions"]["deny"]
        self.assertFalse([r for r in rules if r.startswith("Write(")])

    def test_restricted_word_boundary(self):
        self.assertRaises(TabletopError, restricted_flags, "--restricted-foo")

    def test_settings_project_rules(self):
        proj = self.root / "projects" / "p1"
        allow = render_settings(TEMPLATE, self.dir, SKILL, proj)["permissions"]["allow"]
        self.assertIn(f"Read(/{proj}/**)", allow)
        self.assertIn(f"Edit(/{proj}/log.md)", allow)

    def test_settings_write_allow_is_tmp_and_results(self):
        proj = self.root / "projects" / "p1"
        allow = render_settings(TEMPLATE, self.dir, SKILL, proj)["permissions"]["allow"]
        self.assertEqual(sorted(r for r in allow if r.startswith(("Edit(", "Write("))),
                         sorted([f"Edit(/{self.dir}/tmp/**)", f"Edit(/{self.dir}/runs/default/results/**)",
                                 f"Edit(/{proj}/log.md)"]))

    def test_settings_secret_denies_from_shared_list(self):
        from tabletop_lib import SECRET_GLOBS
        deny = render_settings(TEMPLATE, self.dir, SKILL, None)["permissions"]["deny"]
        self.assertEqual([r for r in deny if r.startswith("Read(**")], [f"Read({g})" for g in SECRET_GLOBS])
        for g in ("**/*.tfvars.json", "**/.netrc", "**/.pypirc", "**/.docker/config.json", "**/*kubeconfig*",
                  "**/id_rsa*", "**/id_ed25519*", "**/.git/config", "**/.env*", "**/.npmrc"):
            self.assertIn(g, SECRET_GLOBS)
        self.assertNotIn("Read(**", TEMPLATE)

    def test_rendered_settings_drive_the_guard(self):
        from tabletop_guard import decide
        control = self.dir / ".control"
        control.mkdir()
        (control / "tabletop-settings.json").write_text(json.dumps(render_settings(TEMPLATE, self.dir, SKILL, None)))
        cfg = load_guard_config(control / "tabletop-settings.json")
        self.assertTrue(decide("Write", {"file_path": f"{self.dir}/tmp/a.json", "content": ""}, cfg)[0])
        for rel in ("state.json", "x/.control/accounts.json", "report.md"):
            self.assertFalse(decide("Write", {"file_path": f"{self.dir}/{rel}", "content": ""}, cfg)[0], rel)

    def test_no_unrendered_tokens(self):
        self.assertNotIn("@", json.dumps(render_settings(TEMPLATE, self.dir, SKILL, None)))


class FlagTests(TabletopTestCase):
    def test_restricted_present(self):
        self.assertEqual(restricted_flags("  --restricted   only managed"), ["--restricted"])

    def test_restricted_missing_refused(self):
        with self.assertRaises(TabletopError) as cm:
            restricted_flags("usage: claude")
        self.assertIn("--restricted", str(cm.exception))

    def test_add_dirs_emitted_before_prompt_only_for_existing(self):
        argv = build_argv("claude", self.dir, "FAKE-1", [], None, None, [str(SKILL), str(self.root)])
        pairs = [argv[i + 1] for i, a in enumerate(argv) if a == "--add-dir"]
        self.assertEqual(pairs, [str(SKILL), str(self.root)])
        self.assertTrue(argv.index("--add-dir") < argv.index("--permission-mode"))

    def test_read_dirs_skips_missing_and_includes_project(self):
        proj = self.root / "projects" / "p1"
        self.assertNotIn(str(proj), read_dirs(proj))
        proj.mkdir(parents=True)
        dirs = read_dirs(proj)
        self.assertIn(str(proj), dirs)
        self.assertIn(str(SKILL), dirs)
        self.assertTrue(all(Path(d).is_dir() for d in dirs))

    def test_build_argv(self):
        argv = build_argv("claude", self.dir, "FAKE-1", ["--restricted"], "p1", self.dir / "snapshot-input.json")
        self.assertEqual(argv[:2], ["claude", "--restricted"])
        self.assertIn(str(SKILL), argv)
        self.assertNotIn("--strict-mcp-config", argv)
        self.assertNotIn("--mcp-config", argv)
        plugin_dirs = [argv[i + 1] for i, a in enumerate(argv) if a == "--plugin-dir"]
        self.assertEqual(plugin_dirs, [str(SKILL), str(SKILL / "fbg-core-shim")])
        self.assertTrue(argv.index("--plugin-dir") < argv.index("--permission-mode"))
        with_dirs = build_argv("claude", self.dir, "FAKE-1", [], None, None, [str(self.root)])
        self.assertTrue(with_dirs.index("--add-dir") < with_dirs.index("--plugin-dir"))
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(
            argv[-1],
            f"/ticket-tabletop:ticket-tabletop FAKE-1 --dir {self.dir} --project p1 --snapshot {self.dir}/snapshot-input.json",
        )


class MainTests(TabletopTestCase):
    def run_main(self, *extra):
        runner = FakeRunner()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(["FAKE-1", "--dry-run", *extra], runner=runner, now=NOW)
        self.out = buf.getvalue()
        return rc, runner

    def test_dry_run_argv_and_perms(self):
        base = self.root / "tabletops"
        (base / "FAKE-1-2026-11-30").rmdir()
        rc, runner = self.run_main()
        d = base / "FAKE-1-2026-11-30"
        self.assertEqual(rc, 0)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(mode(d / ".control"), 0o555)
        for name in ("tabletop-settings.json", "accounts.json"):
            self.assertEqual(mode(d / ".control" / name), 0o444)
        self.assertEqual(mode(d / ".control" / "audit.jsonl"), 0o644)
        self.assertEqual(mode(d / ".control" / "guard-audit.jsonl"), 0o644)
        state = json.loads((d / "state.json").read_text())
        self.assertEqual((state["status"], state["phase"], state["key"]), ("in-progress", "start", "FAKE-1"))
        self.assertFalse((d / ".control" / "mcp.json").exists())
        acc = json.loads((d / ".control" / "accounts.json").read_text())
        self.assertEqual(acc["accounts"], {})
        self.assertEqual(set(acc["aws_files"]), {"config_file", "shared_credentials_file"})

    def test_pins_aws_files_from_env(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        cfg = self.root / "aws-config"
        cfg.write_text("")
        env = {"AWS_CONFIG_FILE": str(cfg), "AWS_SHARED_CREDENTIALS_FILE": str(self.root / "missing")}
        with mock.patch.dict(os.environ, env):
            self.run_main()
        acc = json.loads((self.root / "tabletops/FAKE-1-2026-11-30/.control/accounts.json").read_text())
        self.assertEqual(acc["aws_files"], {"config_file": os.path.realpath(cfg), "shared_credentials_file": None})

    def test_dry_run_prints_argv(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        self.run_main()
        self.assertIn("--permission-mode dontAsk", self.out)
        self.assertNotIn("--strict-mcp-config", self.out)
        self.assertNotIn("--mcp-config", self.out)
        self.assertTrue(self.out.startswith("ENABLE_CLAUDEAI_MCP_SERVERS=false PYTHONDONTWRITEBYTECODE=1 "
                                            f"TABLETOP_SESSION_DIR={self.root / 'tabletops/FAKE-1-2026-11-30'} "))
        self.assertIn(f"--plugin-dir {SKILL}/fbg-core-shim", self.out)

    def test_dry_run_accounts_placeholder(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        self.run_main("--accounts", "dev=fes-dev")
        acc = json.loads((self.root / "tabletops/FAKE-1-2026-11-30/.control/accounts.json").read_text())
        self.assertEqual(acc["accounts"]["dev"]["account_id"], "dry-run")

    def test_resume_keeps_audit_content_and_rewrites_readonly(self):
        base = self.root / "tabletops"
        (base / "FAKE-1-2026-11-30").rmdir()
        self.run_main()
        d = base / "FAKE-1-2026-11-30"
        os.chmod(d / ".control" / "audit.jsonl", 0o644)
        (d / ".control" / "audit.jsonl").write_text("keep\n")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = main(["FAKE-1", "--dry-run", "--resume", "yes"], runner=FakeRunner(), now=NOW)
        self.assertEqual(rc, 0)
        self.assertEqual((d / ".control" / "audit.jsonl").read_text(), "keep\n")
        self.assertEqual(mode(d / ".control"), 0o555)

    def test_dir_date_is_local_and_created_at_is_utc(self):
        local = datetime(2026, 11, 30, 23, 30, tzinfo=timezone(timedelta(hours=-8)))
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        with contextlib.redirect_stdout(io.StringIO()):
            main(["FAKE-1", "--dry-run"], runner=FakeRunner(), now=local)
        state = json.loads((self.root / "tabletops/FAKE-1-2026-11-30/state.json").read_text())
        self.assertEqual(state["created_at"], "2026-12-01T07:30:00Z")

    def test_prompt_dir_is_realpath(self):
        link = self.root / "link"
        link.symlink_to(self.root)
        os.environ["TABLETOP_WORK_ROOT"] = str(link)
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        self.run_main()
        real = self.root / "tabletops/FAKE-1-2026-11-30"
        self.assertIn(f"--dir {real}", self.out)
        self.assertNotIn(str(link), self.out)

    def test_snapshot_copied(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        snap = self.root / "snap.json"
        snap.write_text("{}")
        self.run_main("--snapshot", str(snap))
        self.assertEqual((self.root / "tabletops/FAKE-1-2026-11-30/tmp/snapshot-input.json").read_text(), "{}")
        self.assertIn("--snapshot " + str(self.root / "tabletops/FAKE-1-2026-11-30/tmp/snapshot-input.json"), self.out)

    def test_real_run_executes_session_then_verify(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        runner = FakeRunner()
        with contextlib.redirect_stdout(io.StringIO()):
            rc = main(["FAKE-1"], runner=runner, now=NOW)
        self.assertEqual(rc, 0)
        self.assertEqual(runner.calls[0][-1:], ["--help"])
        self.assertEqual(runner.calls[1][1], "--restricted")
        self.assertEqual(runner.kws[1]["env"]["ENABLE_CLAUDEAI_MCP_SERVERS"], "false")
        self.assertEqual(runner.kws[1]["env"]["PYTHONDONTWRITEBYTECODE"], "1")
        self.assertEqual(runner.kws[1]["env"]["TABLETOP_SESSION_DIR"], str(self.root / "tabletops/FAKE-1-2026-11-30"))
        self.assertNotIn("TABLETOP_SESSION_DIR", os.environ)
        self.assertNotIn("env", runner.kws[2])
        self.assertNotIn("ENABLE_CLAUDEAI_MCP_SERVERS", os.environ)
        self.assertTrue(runner.calls[2][-2:] == [str(self.root / "tabletops/FAKE-1-2026-11-30"), "--stamp"])

    def test_session_failure_propagates_and_still_verifies(self):
        runner = FakeRunner(session_rc=3)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = main(["FAKE-1"], runner=runner, now=NOW)
        self.assertEqual(rc, 3)
        self.assertIn("--stamp", runner.calls[-1])

    def test_no_restricted_support_refuses_launch(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = main(["FAKE-1", "--dry-run"], runner=FakeRunner(help_text="usage: claude"), now=NOW)
        self.assertEqual(rc, 2)
        self.assertIn("update Claude Code", err.getvalue())

    def test_aws_login_retry_succeeds(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        runner = FakeRunner(sts=[(1, ""), IDENT])
        with contextlib.redirect_stdout(io.StringIO()):
            rc = main(["FAKE-1", "--accounts", "dev=fes-dev"], runner=runner, now=NOW)
        self.assertEqual(rc, 0)
        self.assertEqual(sum(1 for c in runner.calls if c[:3] == ["aws", "sso", "login"]), 1)
        acc = json.loads((self.root / "tabletops/FAKE-1-2026-11-30/.control/accounts.json").read_text())
        self.assertEqual(acc["accounts"]["dev"]["account_id"], "123")

    def test_aws_two_failures_exit_2_and_no_dir(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        runner = FakeRunner(sts=[(1, ""), (1, "")])
        with contextlib.redirect_stderr(io.StringIO()):
            rc = main(["FAKE-1", "--accounts", "dev=fes-dev"], runner=runner, now=NOW)
        self.assertEqual(rc, 2)
        self.assertEqual(sum(1 for c in runner.calls if c[:3] == ["aws", "sso", "login"]), 1)
        self.assertFalse((self.root / "tabletops/FAKE-1-2026-11-30").exists())

    def test_aws_bad_output_exit_2(self):
        runner = FakeRunner(sts=[(0, "not json")])
        with contextlib.redirect_stderr(io.StringIO()):
            rc = main(["FAKE-1", "--accounts", "dev=fes-dev"], runner=runner, now=NOW)
        self.assertEqual(rc, 2)

    def test_missing_binary_exit_2(self):
        def runner(argv, **kw):
            raise FileNotFoundError(argv[0])

        with contextlib.redirect_stderr(io.StringIO()):
            rc = main(["FAKE-1", "--dry-run"], runner=runner, now=NOW)
        self.assertEqual(rc, 2)

    def test_resume_without_tty_exit_2(self):
        import unittest.mock as mock

        d = self.root / "tabletops" / "FAKE-1-2026-11-30"
        (d / "state.json").write_text('{"status": "in-progress"}')
        with mock.patch("builtins.input", side_effect=EOFError), contextlib.redirect_stderr(io.StringIO()):
            rc = main(["FAKE-1", "--dry-run"], runner=FakeRunner(), now=NOW)
        self.assertEqual(rc, 2)

    def test_snapshot_refused_on_resume(self):
        d = self.root / "tabletops" / "FAKE-1-2026-11-30"
        (d / "state.json").write_text('{"status": "in-progress"}')
        snap = self.root / "snap.json"
        snap.write_text("{}")
        with contextlib.redirect_stderr(io.StringIO()):
            rc = main(["FAKE-1", "--dry-run", "--resume", "yes", "--snapshot", str(snap)], runner=FakeRunner(), now=NOW)
        self.assertEqual(rc, 2)
        self.assertFalse((d / "tmp" / "snapshot-input.json").exists())

    def test_snapshot_same_file_exit_2(self):
        d = self.root / "tabletops" / "FAKE-1-2026-11-30"
        d.rmdir()
        self.run_main()
        snap = d / "tmp" / "snapshot-input.json"
        snap.parent.mkdir()
        snap.write_text("{}")
        os.chmod(d / ".control", 0o755)
        with contextlib.redirect_stderr(io.StringIO()):
            rc = main(["FAKE-1", "--dry-run", "--resume", "yes", "--snapshot", str(snap)], runner=FakeRunner(), now=NOW)
        self.assertEqual(rc, 2)

    def test_project_config_files_refuse_launch(self):
        for name, make in ((".claude", Path.mkdir), (".mcp.json", Path.write_text), ("CLAUDE.md", Path.write_text),
                           ("CLAUDE.local.md", Path.write_text)):
            with self.subTest(name=name):
                d = self.root / "tabletops" / "FAKE-1-2026-11-30"
                (d / "state.json").write_text('{"status": "in-progress"}')
                target = d / name
                make(target) if name == ".claude" else make(target, "x")
                for flags in ("usage: claude --restricted", "usage: claude"):
                    with contextlib.redirect_stderr(io.StringIO()):
                        rc = main(["FAKE-1", "--dry-run", "--resume", "yes"], runner=FakeRunner(help_text=flags), now=NOW)
                    self.assertEqual(rc, 2)
                if name == ".claude":
                    target.rmdir()
                else:
                    target.unlink()

    def test_guard_loads_rendered_settings(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        self.run_main()
        cfg = load_guard_config(self.root / "tabletops/FAKE-1-2026-11-30/.control/tabletop-settings.json")
        self.assertIn(["python3", f"{SKILL}/scripts/build_graph.py"], cfg.bash_prefixes)
        self.assertEqual(
            cfg.mcp_allowed, {ATLASSIAN_PREFIX + t for t in ATLASSIAN_READ_TOOLS}
        )
        self.assertEqual(cfg.agent_types, {ENGINEER})
        d = str(self.root / "tabletops/FAKE-1-2026-11-30")
        self.assertIn(d + "/.control", cfg.denied_roots)
        self.assertIn(os.path.realpath(os.path.expanduser("~/dev")), cfg.read_roots)
        self.assertIn(os.path.realpath(os.path.expanduser("~/Documents/Work/wiki")), cfg.read_roots)
        for glob in ("**/.env*", "**/*.tfstate*", "**/*.tfvars", "**/.terraform/**", "**/*.pem", "**/*.key",
                     "**/*secret*", "**/*credentials*", "**/.git-credentials", "**/.npmrc"):
            self.assertIn(glob, cfg.secret_globs)
        self.assertEqual(sorted(cfg.write_roots), sorted([d + "/tmp", d + "/runs/default/results"]))


class ShimTests(TabletopTestCase):
    def make_skill(self, servers=None):
        skill = self.root / "skill"
        shutil.copytree(SKILL / "templates", skill / "templates")
        if servers is not None:
            manifest = skill / "fbg-core-shim" / ".claude-plugin" / "plugin.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({"name": "fbg-core", "mcpServers": servers}))
        return skill

    def test_real_shim_is_valid(self):
        check_shim(SKILL)
        manifest = json.loads((SKILL / "fbg-core-shim" / ".claude-plugin" / "plugin.json").read_text())
        self.assertEqual(manifest["name"], "fbg-core")

    def test_missing_shim_refused_with_path(self):
        skill = self.make_skill()
        with self.assertRaises(TabletopError) as cm:
            check_shim(skill)
        self.assertIn(str(skill / "fbg-core-shim" / ".claude-plugin" / "plugin.json"), str(cm.exception))

    def test_extra_server_refused(self):
        skill = self.make_skill({"atlassian": {}, "datadog": {}})
        with self.assertRaises(TabletopError) as cm:
            check_shim(skill)
        self.assertIn(str(skill / "fbg-core-shim" / ".claude-plugin" / "plugin.json"), str(cm.exception))

    def test_list_shaped_servers_refused(self):
        self.assertRaises(TabletopError, check_shim, self.make_skill(["atlassian"]))

    def test_stray_shim_mcp_json_refused(self):
        skill = self.make_skill({"atlassian": {}})
        (skill / "fbg-core-shim" / ".mcp.json").write_text("{}")
        with self.assertRaises(TabletopError) as cm:
            check_shim(skill)
        self.assertIn(".mcp.json", str(cm.exception))

    def test_wrong_server_refused(self):
        self.assertRaises(TabletopError, check_shim, self.make_skill({"datadog": {}}))

    def test_unreadable_manifest_refused(self):
        skill = self.make_skill({"atlassian": {}})
        (skill / "fbg-core-shim" / ".claude-plugin" / "plugin.json").write_text("{nope")
        self.assertRaises(TabletopError, check_shim, skill)

    def test_main_refuses_launch_when_shim_missing(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        runner = FakeRunner()
        with mock.patch.object(launch, "SKILL_DIR", self.make_skill()), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = main(["FAKE-1", "--dry-run"], runner=runner, now=NOW)
        self.assertEqual(rc, 2)
        self.assertEqual(runner.calls, [])
        self.assertFalse((self.root / "tabletops" / "FAKE-1-2026-11-30").exists())


if __name__ == "__main__":
    unittest.main()
