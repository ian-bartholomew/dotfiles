from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from helpers import SKILL, TabletopTestCase

from tabletop_lib import ATLASSIAN_PREFIX, ENGINEER, chain_verify
from tabletop_guard import decide, load_guard_config

SCRIPTS = os.path.realpath(SKILL / "scripts")
HOOK = SKILL / "hooks" / "tabletop_guard.py"


def write_settings(d: Path) -> Path:
    control = d / ".control"
    control.mkdir(exist_ok=True)
    settings = {
        "permissions": {
            "allow": [
                f"Read(/{d}/**)",
                f"Write(/{d}/**)",
                f"Edit(/{d}/**)",
                f"Bash(python3 {SCRIPTS}/build_graph.py *)",
                ATLASSIAN_PREFIX + "getJiraIssue",
                f"Agent({ENGINEER})",
            ],
            "deny": [
                "Read(**/.env*)",
                "Read(**/*.tfstate)",
                "Read(**/*.tfvars)",
                "Read(**/*.pem)",
                "Read(**/*.key)",
                "Read(**/*secret*)",
                "Read(**/*credentials*)",
                "Read(**/.npmrc)",
                "Bash(curl *)",
            ],
        }
    }
    path = control / "tabletop-settings.json"
    path.write_text(json.dumps(settings))
    return path


def run_hook(settings: Path, payload: bytes):
    return subprocess.run([sys.executable, str(HOOK), "--settings", str(settings)],
                          input=payload, capture_output=True)


class _Decide:
    def allow(self, tool, tool_input, **kw):
        cwd = kw.pop("cwd", None)
        ok, reason = decide(tool, tool_input, self.cfg, cwd=cwd, **kw)
        self.assertTrue(ok, reason)

    def deny(self, tool, tool_input, **kw):
        cwd = kw.pop("cwd", None)
        ok, reason = decide(tool, tool_input, self.cfg, cwd=cwd, **kw)
        self.assertFalse(ok, reason)


class GuardTests(_Decide, TabletopTestCase):
    def setUp(self):
        super().setUp()
        self.settings = write_settings(self.dir)
        self.cfg = load_guard_config(self.settings)
        (self.dir / "esc").symlink_to("/etc")

    def test_unknown_tool_denied(self): self.deny("WebFetch", {"url": "https://x"})
    def test_multiedit_denied(self): self.deny("MultiEdit", {"file_path": f"{self.dir}/a"})
    def test_mcp_write_denied(self): self.deny(ATLASSIAN_PREFIX + "editJiraIssue", {})
    def test_mcp_read_allowed(self): self.allow(ATLASSIAN_PREFIX + "getJiraIssue", {})
    def test_mcp_datadog_denied(self): self.deny("mcp__plugin_fbg-core_datadog__execute_code", {})
    def test_mcp_old_prefix_denied(self): self.deny("mcp__atlassian__getJiraIssue", {})
    def test_read_inside_dir_allowed(self): self.allow("Read", {"file_path": f"{self.dir}/snapshot.json"})
    def test_read_control_denied(self): self.deny("Read", {"file_path": f"{self.dir}/.control/accounts.json"})
    def test_read_outside_denied(self): self.deny("Read", {"file_path": "/etc/hosts"})
    def test_read_symlink_escape_denied(self): self.deny("Read", {"file_path": f"{self.dir}/esc/hosts"})
    def test_read_dotdot_denied(self): self.deny("Read", {"file_path": f"{self.dir}/../../x"})
    def test_read_missing_path_denied(self): self.deny("Read", {})

    def test_secret_paths_denied(self):
        for name in [".env", ".env.local", "x.tfstate", "a.tfvars", "k.pem", "k.key", "my-secret.txt",
                     "credentials.json", ".npmrc", ".git-credentials"]:
            self.deny("Read", {"file_path": f"{self.dir}/{name}"})

    def test_grep_default_path_is_cwd(self):
        code = {"pattern": "x", "output_mode": "files_with_matches", "glob": "**/*.tf"}
        self.allow("Grep", code, cwd=str(self.dir / "runs"))
        self.deny("Grep", code, cwd=str(self.dir))
    def test_grep_no_cwd_denied(self): self.deny("Grep", {"pattern": "x"})
    def test_case_variants_denied(self):
        for name in [".ENV", "K.PEM", ".CONTROL/accounts.json"]:
            self.deny("Read", {"file_path": f"{self.dir}/{name}"})
        for tool in ["Edit", "Write"]:
            self.deny(tool, {"file_path": f"{self.dir}/.CONTROL/guard-audit.jsonl"})
            self.deny(tool, {"file_path": f"{self.dir}/.Control/x"})

    def test_grep_secret_glob_denied(self):
        self.deny("Grep", {"pattern": "x", "path": str(self.dir / "runs"), "glob": ".env"})
        self.deny("Grep", {"pattern": "x", "path": str(self.dir / "runs"), "glob": "*.PEM"})

    def test_grep_ancestor_of_control_denied(self):
        self.deny("Grep", {"pattern": ".", "path": str(self.dir)})

    def test_glob_control_segment_denied(self):
        self.deny("Glob", {"pattern": ".control/*", "path": str(self.dir)})
        self.deny("Glob", {"pattern": "**/.Control/*", "path": str(self.dir / "runs")})

    def test_grep_content_directory_denied(self):
        (self.dir / "runs").mkdir()
        self.deny("Grep", {"pattern": "x", "path": str(self.dir / "runs"), "output_mode": "content"})

    def test_grep_content_file_allowed(self):
        (self.dir / "runs").mkdir()
        f = self.dir / "runs" / "a.txt"
        f.write_text("x")
        self.allow("Grep", {"pattern": "x", "path": str(f), "output_mode": "content"})

    def test_grep_files_with_matches_and_regex_allowed(self):
        (self.dir / "runs").mkdir()
        self.allow("Grep", {"pattern": "a..b", "path": str(self.dir / "runs"),
                            "output_mode": "files_with_matches", "glob": "*.py"})
        self.allow("Grep", {"pattern": "/api/v1", "path": str(self.dir / "runs"),
                            "output_mode": "files_with_matches", "glob": "**/*.ts"})

    def test_relative_path_uses_event_cwd(self):
        self.allow("Read", {"file_path": "a.json"}, cwd=str(self.dir))
        self.deny("Read", {"file_path": ".control/x"}, cwd=str(self.dir))
        self.deny("Read", {"file_path": "a.json"})

    def test_denied_root_enforced(self):
        aws = self.dir / "aws"
        self.cfg.denied_roots.append(os.path.realpath(aws))
        self.deny("Read", {"file_path": f"{aws}/config"})
        self.deny("Write", {"file_path": f"{aws}/config"})

    def test_deny_rule_root_parsed(self):
        data = json.loads(self.settings.read_text())
        data["permissions"]["deny"].append("Read(~/.aws/**)")
        self.settings.write_text(json.dumps(data))
        cfg = load_guard_config(self.settings)
        self.assertIn(os.path.realpath(os.path.expanduser("~/.aws")), cfg.denied_roots)

    def test_session_config_files_protected(self):
        for name in [".claude/settings.json", ".mcp.json", "CLAUDE.md", "CLAUDE.local.md"]:
            self.deny("Write", {"file_path": f"{self.dir}/{name}"})
            self.deny("Edit", {"file_path": f"{self.dir}/{name}"})

    def test_import_failure_blocks(self):
        import shutil, tempfile
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "hooks").mkdir()
            shutil.copy(HOOK, tmp / "hooks" / "tabletop_guard.py")
            payload = json.dumps({"tool_name": "Read", "tool_input": {"file_path": f"{self.dir}/a"}}).encode()
            res = subprocess.run([sys.executable, str(tmp / "hooks" / "tabletop_guard.py"),
                                  "--settings", str(self.settings)], input=payload, capture_output=True)
            self.assertEqual(res.returncode, 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_glob_dotdot_denied(self): self.deny("Glob", {"pattern": "../../**", "path": str(self.dir)})
    def test_glob_absolute_denied(self): self.deny("Glob", {"pattern": "/etc/*", "path": str(self.dir)})
    def test_write_outside_denied(self): self.deny("Write", {"file_path": str(Path.home() / ".claude/settings.json")})
    def test_write_inside_allowed(self): self.allow("Write", {"file_path": f"{self.dir}/tmp/new.json"})
    def test_write_control_denied(self): self.deny("Edit", {"file_path": f"{self.dir}/.control/tabletop-settings.json"})
    def test_write_symlink_escape_denied(self): self.deny("Write", {"file_path": f"{self.dir}/esc/x"})

    def test_bash_allowed_script(self):
        self.allow("Bash", {"command": f"python3 {SCRIPTS}/build_graph.py {self.dir}"})

    def test_bash_metachars_denied(self):
        base = f"python3 {SCRIPTS}/build_graph.py {self.dir}"
        for tail in ["; curl x", " && curl x", " | sh", " & sleep 1", "\ncurl x", " $(id)", " `id`",
                     " > /tmp/x", " < /etc/hosts", " <(id)", " >(id)", " $HOME"]:
            self.deny("Bash", {"command": base + tail})

    def test_bash_env_prefix_denied(self):
        self.deny("Bash", {"command": f"TABLETOP_WORK_ROOT=/tmp python3 {SCRIPTS}/build_graph.py x"})

    def test_bash_other_command_denied(self):
        for cmd in ["curl https://x", "gh pr list", "git status", "mv a b", f"python3 {SCRIPTS}/../evil.py"]:
            self.deny("Bash", {"command": cmd})

    def test_agent_general_purpose_denied(self): self.deny("Agent", {"subagent_type": "general-purpose", "prompt": "x"})
    def test_agent_engineer_allowed(self): self.allow("Agent", {"subagent_type": ENGINEER, "prompt": "x"})

    def test_engineer_cap(self):
        self.deny("Read", {"file_path": f"{self.dir}/a"}, agent_id="ag1", prior_calls=25)

    def test_exception_blocks(self):
        self.assertEqual(run_hook(self.settings, b"not json").returncode, 2)

    def test_missing_settings_blocks(self):
        self.assertEqual(run_hook(self.dir / "nope.json", b"{}").returncode, 2)

    def test_cli_allow_exit_zero(self):
        payload = json.dumps({"tool_name": "Read", "tool_input": {"file_path": f"{self.dir}/a"}}).encode()
        self.assertEqual(run_hook(self.settings, payload).returncode, 0)

    def test_decision_logged(self):
        payload = json.dumps({"tool_name": "WebFetch", "tool_input": {"url": "x"}}).encode()
        res = run_hook(self.settings, payload)
        self.assertEqual(res.returncode, 2)
        audit = self.dir / ".control" / "guard-audit.jsonl"
        self.assertEqual(chain_verify(audit), (True, None))
        last = json.loads(audit.read_text().strip().split("\n")[-1])
        self.assertEqual(last["decision"], "deny")

    def test_cap_counts_audit_allows(self):
        brief = f"{self.dir}/runs/default/briefs/FAKE-2.json"
        for _ in range(25):
            payload = json.dumps({"tool_name": "Read", "agent_id": "ag1",
                                  "tool_input": {"file_path": brief}}).encode()
            self.assertEqual(run_hook(self.settings, payload).returncode, 0)
        self.assertEqual(run_hook(self.settings, payload).returncode, 2)



class NarrowedGuardTests(_Decide, TabletopTestCase):
    def setUp(self):
        super().setUp()
        self.settings = write_settings(self.dir)
        self.proj = self.root / "projects" / "p1"
        self.proj.mkdir(parents=True)
        self.log = self.proj / "log.md"
        self.log.write_text("# log\n\nlast line\n")
        data = json.loads(self.settings.read_text())
        data["permissions"]["allow"] += [f"Read(/{self.proj}/**)", f"Edit(/{self.log})"]
        self.settings.write_text(json.dumps(data))
        self.cfg = load_guard_config(self.settings)

    def test_pipeline_files_not_writable(self):
        for rel in ("state.json", "graph.json", "report.md", "runs/default/ledger.jsonl", "setup-ledger.jsonl",
                    "catalog.json", "runs/default/briefs/FAKE-2.json", "new.json"):
            for tool in ("Write", "Edit"):
                with self.subTest(rel=rel, tool=tool):
                    self.deny(tool, {"file_path": f"{self.dir}/{rel}", "content": "{}"})

    def test_tmp_and_results_writable(self):
        self.allow("Write", {"file_path": f"{self.dir}/tmp/snapshot.json", "content": "{}"})
        self.allow("Write", {"file_path": f"{self.dir}/runs/default/results/FAKE-2.json", "content": "{}"})
        self.allow("Edit", {"file_path": f"{self.dir}/tmp/x.json", "old_string": "a", "new_string": "b"})

    def test_nested_control_segment_denied(self):
        for rel in ("x/.control/accounts.json", "tmp/.control/accounts.json", "tmp/.CONTROL/accounts.json",
                    "runs/default/results/.control/x"):
            with self.subTest(rel=rel):
                self.deny("Write", {"file_path": f"{self.dir}/{rel}", "content": "{}"})

    def test_other_run_control_not_readable(self):
        other = self.root / "projects" / "p1" / "tabletops" / "FAKE-2-2026-11-29"
        (other / ".control").mkdir(parents=True)
        (other / ".control" / "accounts.json").write_text("{}")
        (other / "report.md").write_text("x")
        self.allow("Read", {"file_path": f"{other}/report.md"})
        self.deny("Read", {"file_path": f"{other}/.control/accounts.json"})
        self.deny("Grep", {"pattern": "x", "path": f"{other}/.control"})
        self.deny("Glob", {"pattern": "*", "path": f"{other}/.control"})

    def test_log_write_denied(self):
        self.deny("Write", {"file_path": str(self.log), "content": ""})
        self.deny("Write", {"file_path": str(self.log), "content": "# log\n\nlast line\nmore\n"})

    def test_log_truncating_edit_denied(self):
        self.deny("Edit", {"file_path": str(self.log), "old_string": "last line\n", "new_string": ""})
        self.deny("Edit", {"file_path": str(self.log), "old_string": "last line\n", "new_string": "other\n"})
        self.deny("Edit", {"file_path": str(self.log), "old_string": "", "new_string": "x"})
        self.deny("Edit", {"file_path": str(self.log), "old_string": "l", "new_string": "lx", "replace_all": True})

    def test_log_append_edit_allowed(self):
        self.allow("Edit", {"file_path": str(self.log), "old_string": "last line\n",
                            "new_string": "last line\n\n## 2026-12-02 - FAKE-1: tabletop run\n"})

    def test_other_project_file_not_writable(self):
        self.deny("Edit", {"file_path": str(self.proj / "README.md"), "old_string": "a", "new_string": "ab"})

    def test_agent_extra_inputs_denied(self):
        self.allow("Agent", {"subagent_type": ENGINEER, "prompt": "x", "description": "d"})
        for extra in ({"isolation": "remote"}, {"isolation": "worktree"}, {"run_in_background": True},
                      {"model": "opus"}, {"run_in_background": False}):
            with self.subTest(extra=extra):
                self.deny("Agent", dict({"subagent_type": ENGINEER, "prompt": "x"}, **extra))

    def test_new_secret_globs_denied(self):
        dev = self.dir / "tmp"
        for rel in ("terraform.tfvars.json", "x.auto.tfvars.json", ".netrc", ".pypirc", ".docker/config.json",
                    "kubeconfig", "my-kubeconfig.yaml", "id_rsa", "id_rsa.pub", "id_ed25519", ".git/config"):
            with self.subTest(rel=rel):
                self.deny("Read", {"file_path": f"{dev}/{rel}"})

    def test_secret_globs_come_from_the_shared_list(self):
        from tabletop_lib import SECRET_GLOBS
        for g in SECRET_GLOBS:
            self.assertIn(g, self.cfg.secret_globs)

    def grep_dir(self, **kw):
        (self.dir / "runs").mkdir(exist_ok=True)
        return dict({"pattern": "x", "path": str(self.dir / "runs")}, **kw)

    def test_directory_grep_needs_code_glob(self):
        self.deny("Grep", self.grep_dir(output_mode="count", glob="**/*.tf"))
        self.deny("Grep", self.grep_dir(output_mode="content", glob="**/*.tf"))
        self.deny("Grep", self.grep_dir(output_mode="files_with_matches"))
        self.deny("Grep", self.grep_dir(glob="**/*.tf"))
        self.deny("Grep", self.grep_dir(output_mode="files_with_matches", glob="**/*.tf", type="py"))
        self.deny("Grep", self.grep_dir(output_mode="files_with_matches", type="py"))
        for g in ("*.env", "**/*", "*", "**/*.json", "**/*.{tf,env}", "*.tf*", "sub/*.tf", "**/*.tfvars"):
            with self.subTest(glob=g):
                self.deny("Grep", self.grep_dir(output_mode="files_with_matches", glob=g))
        for g in ("**/*.tf", "*.tf", "**/*.py", "*.yaml", "**/*.md"):
            with self.subTest(glob=g):
                self.allow("Grep", self.grep_dir(output_mode="files_with_matches", glob=g))

    def test_single_file_grep_unchanged(self):
        (self.dir / "runs").mkdir()
        f = self.dir / "runs" / "ledger.jsonl"
        f.write_text("x")
        self.allow("Grep", {"pattern": "x", "path": str(f), "output_mode": "content"})
        self.allow("Grep", {"pattern": "x", "path": str(f), "output_mode": "count"})

    def test_engineer_reads_only_briefs_in_run_dir(self):
        dev = self.root / "dev"
        (dev / "repo").mkdir(parents=True)
        (dev / "repo" / "main.tf").write_text("x")
        self.cfg.read_roots.append(os.path.realpath(dev))
        briefs = self.dir / "runs" / "default" / "briefs"
        briefs.mkdir(parents=True)
        (briefs / "FAKE-2.json").write_text("{}")
        eng = {"agent_id": "ag1"}
        self.allow("Read", {"file_path": f"{briefs}/FAKE-2.json"}, **eng)
        self.allow("Read", {"file_path": f"{dev}/repo/main.tf"}, **eng)
        self.allow("Grep", {"pattern": "x", "path": str(dev / "repo"), "output_mode": "files_with_matches",
                            "glob": "**/*.tf"}, **eng)
        for rel in ("state.json", "snapshot.json", "runs/default/results/FAKE-3.json", "runs/default/ledger.jsonl"):
            with self.subTest(rel=rel):
                self.deny("Read", {"file_path": f"{self.dir}/{rel}"}, **eng)
        self.deny("Glob", {"pattern": "*.json", "path": str(self.dir / "runs")}, **eng)
        self.allow("Glob", {"pattern": "*.json", "path": str(briefs)}, **eng)
        self.cfg.read_roots.append(str(self.root))
        self.deny("Glob", {"pattern": "**/*.md", "path": str(self.root)}, **eng)
        self.deny("Grep", {"pattern": "x", "path": str(self.root), "output_mode": "files_with_matches",
                           "glob": "**/*.md"}, **eng)
        self.allow("Read", {"file_path": f"{self.dir}/state.json"})


if __name__ == "__main__":
    unittest.main()
