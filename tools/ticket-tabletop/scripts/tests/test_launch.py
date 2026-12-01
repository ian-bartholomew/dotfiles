from __future__ import annotations

import contextlib
import io
import json
import os
import stat
import subprocess
import unittest
from datetime import datetime, timezone
from pathlib import Path

from helpers import SKILL, TabletopTestCase

from tabletop_guard import load_guard_config
from tabletop_lib import ENGINEER, SESSION_SCRIPTS, TabletopError
from launch import build_argv, main, parse_accounts, parse_args, pick_dir, render_settings, restricted_flags

TEMPLATE = (SKILL / "templates" / "tabletop-settings.json").read_text()
NOW = datetime(2026, 11, 30, 15, 2, tzinfo=timezone.utc)


def mode(p: Path) -> int:
    return stat.S_IMODE(os.stat(p).st_mode)


class FakeRunner:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        out = "usage: claude --restricted" if argv[-1:] == ["--help"] else "Audit: verified"
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")


class ParseTests(TabletopTestCase):
    def test_bad_key_refused(self):
        self.assertRaises(TabletopError, parse_args, ["fesfeat-1"])

    def test_bad_project_refused(self):
        self.assertRaises(TabletopError, parse_args, ["FAKE-1", "--project", "No_Caps"])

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
        self.assertFalse([r for r in allow if "plugin_fbg-core" in r or "claude_ai" in r])

    def test_settings_bash_rule_per_script(self):
        allow = render_settings(TEMPLATE, self.dir, SKILL, None)["permissions"]["allow"]
        bash = [r for r in allow if r.startswith("Bash(")]
        self.assertEqual(sorted(bash), sorted(f"Bash(python3 {SKILL}/scripts/{n}.py *)" for n in SESSION_SCRIPTS))
        self.assertEqual(len(bash), 10)

    def test_settings_hooks_block_on_failure(self):
        hooks = render_settings(TEMPLATE, self.dir, SKILL, None)["hooks"]
        entries = [h for ev in hooks.values() for m in ev for h in m["hooks"]]
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(h["onFailure"] == "block" for h in entries))

    def test_settings_project_rules(self):
        proj = self.root / "projects" / "p1"
        allow = render_settings(TEMPLATE, self.dir, SKILL, proj)["permissions"]["allow"]
        self.assertIn(f"Read(/{proj}/**)", allow)
        self.assertIn(f"Write(/{proj}/log.md)", allow)
        self.assertIn(f"Edit(/{proj}/log.md)", allow)

    def test_no_unrendered_tokens(self):
        self.assertNotIn("@", json.dumps(render_settings(TEMPLATE, self.dir, SKILL, None)))


class FlagTests(TabletopTestCase):
    def test_restricted_present(self):
        self.assertEqual(restricted_flags("  --restricted   only managed"), ["--restricted"])

    def test_restricted_fallback(self):
        self.assertEqual(restricted_flags("usage: claude"), ["--setting-sources", "project,local"])

    def test_build_argv(self):
        argv = build_argv("claude", self.dir, "FAKE-1", ["--restricted"], "p1", self.dir / "snapshot-input.json")
        self.assertEqual(argv[:2], ["claude", "--restricted"])
        self.assertIn(str(SKILL), argv)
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
        self.assertEqual(runner.calls, [])
        self.assertEqual(mode(d / ".control"), 0o555)
        for name in ("tabletop-settings.json", "mcp.json", "accounts.json"):
            self.assertEqual(mode(d / ".control" / name), 0o444)
        self.assertEqual(mode(d / ".control" / "audit.jsonl"), 0o644)
        self.assertEqual(mode(d / ".control" / "guard-audit.jsonl"), 0o644)
        state = json.loads((d / "state.json").read_text())
        self.assertEqual((state["status"], state["phase"], state["key"]), ("in-progress", "start", "FAKE-1"))
        self.assertEqual(json.loads((d / ".control" / "accounts.json").read_text()), {"accounts": {}})

    def test_dry_run_prints_argv(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        self.run_main()
        self.assertIn("--permission-mode dontAsk", self.out)
        self.assertIn("--strict-mcp-config", self.out)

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

    def test_snapshot_copied(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        snap = self.root / "snap.json"
        snap.write_text("{}")
        self.run_main("--snapshot", str(snap))
        self.assertEqual((self.root / "tabletops/FAKE-1-2026-11-30/snapshot-input.json").read_text(), "{}")

    def test_real_run_executes_session_then_verify(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        runner = FakeRunner()
        with contextlib.redirect_stdout(io.StringIO()):
            rc = main(["FAKE-1"], runner=runner, now=NOW)
        self.assertEqual(rc, 0)
        self.assertEqual(runner.calls[0][-1:], ["--help"])
        self.assertEqual(runner.calls[1][1], "--restricted")
        self.assertTrue(runner.calls[2][-2:] == [str(self.root / "tabletops/FAKE-1-2026-11-30"), "--stamp"])

    def test_guard_loads_rendered_settings(self):
        (self.root / "tabletops" / "FAKE-1-2026-11-30").rmdir()
        self.run_main()
        cfg = load_guard_config(self.root / "tabletops/FAKE-1-2026-11-30/.control/tabletop-settings.json")
        self.assertIn(["python3", f"{SKILL}/scripts/build_graph.py"], cfg.bash_prefixes)
        self.assertEqual(
            cfg.mcp_allowed, {"mcp__atlassian__getJiraIssue", "mcp__atlassian__searchJiraIssuesUsingJql"}
        )
        self.assertEqual(cfg.agent_types, {ENGINEER})
        self.assertIn(str(self.root / "tabletops/FAKE-1-2026-11-30"), cfg.write_roots)


if __name__ == "__main__":
    unittest.main()
