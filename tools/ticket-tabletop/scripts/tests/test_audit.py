from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from helpers import SKILL, TabletopTestCase
from test_guard import write_settings

from tabletop_audit import summarize
from tabletop_guard import run as guard_run
from tabletop_lib import ATLASSIAN_PREFIX, chain_append, chain_verify
from verify_audit import failure_reason, verify

HOOK = SKILL / "hooks" / "tabletop_audit.py"
VERIFY = SKILL / "scripts" / "verify_audit.py"


def write_ledger(path: Path, seqs: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    for s in seqs:
        chain_append(path, {"seq": s, "ts": "t", "run": "r"})


def allow(tool: str, **extra) -> dict:
    rec = {"ts": "t", "tool": tool, "agent_id": None, "agent_type": None,
           "decision": "allow", "reason": "ok", "input_summary": ""}
    rec.update(extra)
    return rec


class AuditTests(TabletopTestCase):
    def setUp(self):
        super().setUp()
        self.control = self.dir / ".control"
        self.control.mkdir()
        for name in ("audit.jsonl", "guard-audit.jsonl"):
            chain_append(self.control / name, {"tool": "Read", "decision": "allow"})

    def test_write_summary_has_no_content(self):
        s = summarize("Write", {"file_path": "/x/a.json", "content": "SECRET"})
        self.assertNotIn("SECRET", s)
        self.assertIn("chars=6", s)
        self.assertIn("/x/a.json", s)

    def test_agent_and_bash_summary(self):
        s = summarize("Agent", {"subagent_type": "e", "prompt": "p" * 200})
        self.assertEqual(s, "e " + "p" * 80)
        self.assertEqual(len(summarize("Bash", {"command": "x" * 500})), 300)

    def test_audit_hook_appends_chained_line(self):
        for resp in ({"ok": 1}, {"is_error": True}):
            event = {"tool_name": "Read", "tool_input": {"file_path": "/a"},
                     "agent_id": None, "agent_type": None, "tool_response": resp}
            r = subprocess.run([sys.executable, str(HOOK), "--control", str(self.control)],
                               input=json.dumps(event).encode(), capture_output=True)
            self.assertEqual(r.returncode, 0, r.stderr)
        audit = self.control / "audit.jsonl"
        self.assertEqual(chain_verify(audit), (True, None))
        lines = [json.loads(x) for x in audit.read_text().splitlines()]
        self.assertEqual([x["status"] for x in lines[-2:]], ["ok", "error"])

    def test_audit_hook_fails_closed_on_bad_input(self):
        r = subprocess.run([sys.executable, str(HOOK), "--control", str(self.control)],
                           input=b"not json", capture_output=True)
        self.assertEqual(r.returncode, 2)

    def test_guard_records_path_not_content(self):
        settings = write_settings(self.dir)
        target = self.dir / "a.json"
        event = {"tool_name": "Write", "tool_input": {"file_path": str(target), "content": "SECRET"},
                 "cwd": str(self.dir)}
        guard_run(settings, json.dumps(event))
        rec = json.loads((self.control / "guard-audit.jsonl").read_text().splitlines()[-1])
        self.assertNotIn("SECRET", json.dumps(rec))
        self.assertEqual(rec["path"], str(target))

    def test_guard_records_resolved_relative_path(self):
        settings = write_settings(self.dir)
        event = {"tool_name": "Write", "tool_input": {"file_path": "tmp/a.json", "content": "x"},
                 "cwd": str(self.dir)}
        guard_run(settings, json.dumps(event))
        rec = json.loads((self.control / "guard-audit.jsonl").read_text().splitlines()[-1])
        self.assertEqual(rec["decision"], "allow")
        self.assertEqual(rec["path"], str(self.dir / "tmp" / "a.json"))
        self.assertEqual(verify(self.dir)["mutations_allowed"], 0)

    def test_verify_pass_on_clean_dir(self):
        write_ledger(self.dir / "setup-ledger.jsonl", [1, 2, 3])
        write_ledger(self.dir / "runs" / "r1" / "ledger.jsonl", [1, 2])
        res = verify(self.dir)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["mutations_allowed"], 0)
        self.assertEqual(sorted(res["ledgers"]), ["runs/r1/ledger.jsonl", "setup-ledger.jsonl"])

    def test_verify_fails_on_seq_gap(self):
        write_ledger(self.dir / "setup-ledger.jsonl", [1, 2, 4])
        res = verify(self.dir)
        self.assertFalse(res["ok"])
        self.assertFalse(res["ledgers"]["setup-ledger.jsonl"][0])

    def test_verify_fails_on_seq_repeat(self):
        write_ledger(self.dir / "setup-ledger.jsonl", [1, 2, 2])
        self.assertFalse(verify(self.dir)["ok"])

    def test_verify_fails_on_broken_chain(self):
        audit = self.control / "audit.jsonl"
        chain_append(audit, {"a": 1})
        chain_append(audit, {"a": 2})
        audit.write_text(audit.read_text().replace('"a":1', '"a":9'))
        res = verify(self.dir)
        self.assertFalse(res["ok"])
        self.assertEqual(res["chains"]["audit"], [False, 3])

    def test_mutations_allowed_counted(self):
        chain_append(self.control / "guard-audit.jsonl", allow("Write", path="/etc/x"))
        res = verify(self.dir)
        self.assertEqual(res["mutations_allowed"], 1)
        self.assertFalse(res["ok"])

    def test_inside_dir_write_and_read_mcp_not_counted(self):
        g = self.control / "guard-audit.jsonl"
        chain_append(g, allow("Write", path=str(self.dir / "tmp" / "a.json")))
        chain_append(g, allow("Edit", path=str(self.dir / "runs" / "default" / "results" / "x" / ".." / "b")))
        chain_append(g, allow(ATLASSIAN_PREFIX + "getJiraIssue"))
        chain_append(g, dict(allow("Write", path="/etc/x"), decision="deny"))
        res = verify(self.dir)
        self.assertEqual(res["mutations_allowed"], 0)
        self.assertTrue(res["ok"], res)

    def test_mcp_exact_match_and_missing_path(self):
        g = self.control / "guard-audit.jsonl"
        chain_append(g, allow(ATLASSIAN_PREFIX + "editJiraIssue"))
        chain_append(g, allow(ATLASSIAN_PREFIX + "getJiraIssueX"))
        chain_append(g, allow("mcp__other__getJiraIssue"))
        chain_append(g, allow("Write"))
        self.assertEqual(verify(self.dir)["mutations_allowed"], 4)

    def test_old_prefix_read_is_flagged(self):
        chain_append(self.control / "guard-audit.jsonl", allow("mcp__atlassian__getJiraIssue"))
        self.assertEqual(verify(self.dir)["mutations_allowed"], 1)

    def test_outside_path_casefold_and_sibling_prefix(self):
        g = self.control / "guard-audit.jsonl"
        chain_append(g, allow("Write", path=str(self.dir).upper() + "/TMP/a"))
        chain_append(g, allow("Write", path=str(self.dir) + "-evil/tmp/a"))
        self.assertEqual(verify(self.dir)["mutations_allowed"], 1)

    def test_writes_outside_tmp_and_results_counted(self):
        g = self.control / "guard-audit.jsonl"
        for rel in ("state.json", "report.md", "runs/default/ledger.jsonl", "runs/default/briefs/FAKE-1.json"):
            chain_append(g, allow("Write", path=str(self.dir / rel)))
        self.assertEqual(verify(self.dir)["mutations_allowed"], 4)

    def test_project_log_write_counted(self):
        proj = self.root / "projects" / "p" / "tabletops" / "FAKE-1-2026-11-30"
        (proj / ".control").mkdir(parents=True)
        chain_append(proj / ".control" / "audit.jsonl", {"tool": "Read"})
        chain_append(proj / ".control" / "guard-audit.jsonl",
                     allow("Write", path=str(proj.parent.parent / "log.md")))
        self.assertEqual(verify(proj)["mutations_allowed"], 1)

    def test_project_log_exemption(self):
        proj = self.root / "projects" / "p" / "tabletops" / "FAKE-1-2026-11-30"
        proj.mkdir(parents=True)
        (proj / ".control").mkdir()
        chain_append(proj / ".control" / "audit.jsonl", {"tool": "Read"})
        chain_append(proj / ".control" / "guard-audit.jsonl",
                     allow("Edit", path=str(proj.parent.parent / "log.md")))
        chain_append(proj / ".control" / "guard-audit.jsonl",
                     allow("Edit", path=str(proj.parent.parent / "README.md")))
        res = verify(proj)
        self.assertEqual(res["mutations_allowed"], 1)

    def test_multiedit_and_notebook_summaries_hide_content(self):
        s = summarize("MultiEdit", {"file_path": "/a", "edits": [{"new_string": "SEC"}, {"new_string": "RET"}]})
        self.assertNotIn("SEC", s)
        self.assertIn("chars=6", s)
        s = summarize("NotebookEdit", {"notebook_path": "/n.ipynb", "new_source": "SECRET"})
        self.assertNotIn("SECRET", s)
        self.assertIn("chars=6", s)

    def test_status_error_key(self):
        event = {"tool_name": "Read", "tool_input": {}, "tool_response": {"error": "boom"}}
        r = subprocess.run([sys.executable, str(HOOK), "--control", str(self.control)],
                           input=json.dumps(event).encode(), capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        last = json.loads((self.control / "audit.jsonl").read_text().splitlines()[-1])
        self.assertEqual(last["status"], "error")

    def test_guard_expands_tilde_path(self):
        settings = write_settings(self.dir)
        event = {"tool_name": "Write", "tool_input": {"file_path": "~/nope.txt", "content": "x"},
                 "cwd": str(self.dir)}
        guard_run(settings, json.dumps(event))
        rec = json.loads((self.control / "guard-audit.jsonl").read_text().splitlines()[-1])
        self.assertEqual(rec["path"], os.path.realpath(os.path.expanduser("~/nope.txt")))

    def test_missing_or_empty_logs_fail(self):
        (self.control / "audit.jsonl").unlink()
        res = verify(self.dir)
        self.assertFalse(res["ok"])
        self.assertIn("audit log missing or empty", failure_reason(res))
        (self.control / "audit.jsonl").write_text("")
        self.assertFalse(verify(self.dir)["ok"])

    def test_empty_audit_ok_when_guard_allowed_nothing(self):
        (self.control / "audit.jsonl").write_text("")
        (self.control / "guard-audit.jsonl").unlink()
        chain_append(self.control / "guard-audit.jsonl", {"tool": "Bash", "decision": "deny"})
        res = verify(self.dir)
        self.assertTrue(res["ok"], res)

    def test_empty_audit_fails_when_guard_allowed_calls(self):
        (self.control / "audit.jsonl").write_text("")
        chain_append(self.control / "guard-audit.jsonl", {"tool": "Read", "decision": "allow"})
        chain_append(self.control / "guard-audit.jsonl", {"tool": "Read", "decision": "allow"})
        res = verify(self.dir)
        self.assertFalse(res["ok"])
        self.assertEqual(failure_reason(res), "audit.jsonl empty but guard allowed 3 calls")

    def test_empty_guard_audit_always_fails(self):
        (self.control / "guard-audit.jsonl").write_text("")
        res = verify(self.dir)
        self.assertFalse(res["ok"])
        self.assertIn("guard-audit log missing or empty", failure_reason(res))

    def test_guard_bypass_detected(self):
        chain_append(self.control / "audit.jsonl", {"tool": "Write", "status": "ok"})
        res = verify(self.dir)
        self.assertFalse(res["ok"])
        self.assertIn("guard allowed 0", failure_reason(res))

    def test_malformed_lines_do_not_crash(self):
        chain_append(self.control / "guard-audit.jsonl", {"tool": 5, "decision": "allow"})
        res = verify(self.dir)
        self.assertFalse(res["ok"])
        (self.control / "audit.jsonl").write_text("[1]\n")
        res = verify(self.dir)
        self.assertFalse(res["ok"])
        (self.dir / "setup-ledger.jsonl").write_text("[1]\n")
        self.assertFalse(verify(self.dir)["ledgers"]["setup-ledger.jsonl"][0])

    def test_log_exemption_requires_direct_project_child(self):
        deep = self.root / "projects" / "p" / "x" / "tabletops" / "FAKE-1-2026-11-30"
        (deep / ".control").mkdir(parents=True)
        g = deep / ".control" / "guard-audit.jsonl"
        chain_append(deep / ".control" / "audit.jsonl", {"tool": "Read"})
        chain_append(g, allow("Edit", path=str(deep.parent.parent / "log.md")))
        self.assertEqual(verify(deep)["mutations_allowed"], 1)

    def test_restamp_flips_verified_to_invalid(self):
        (self.dir / "report.md").write_text("Audit: verified\n")
        chain_append(self.control / "guard-audit.jsonl", allow("Write", path="/etc/x"))
        r = subprocess.run([sys.executable, str(VERIFY), str(self.dir), "--stamp"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("Audit: AUDIT INVALID (", (self.dir / "report.md").read_text())

    def test_stamp_missing_report_exits_2(self):
        r = subprocess.run([sys.executable, str(VERIFY), str(self.dir), "--stamp"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout.strip(), "audit: PASS")
        self.assertIn("report.md is missing", r.stderr)
        self.assertFalse((self.dir / "report.md").exists())

    def test_stamp_missing_report_keeps_fail_verdict(self):
        chain_append(self.control / "guard-audit.jsonl", allow("Write", path=str(self.dir / "state.json")))
        plain = subprocess.run([sys.executable, str(VERIFY), str(self.dir)], capture_output=True, text=True)
        r = subprocess.run([sys.executable, str(VERIFY), str(self.dir), "--stamp"], capture_output=True, text=True)
        self.assertEqual(plain.stdout.strip(), "audit: FAIL 1 mutating call(s) were allowed")
        self.assertEqual(r.stdout.strip(), "audit: FAIL 1 mutating call(s) were allowed")
        self.assertEqual(r.returncode, plain.returncode)
        self.assertEqual(r.returncode, 1)
        self.assertIn("report.md is missing", r.stderr)
        self.assertFalse((self.dir / "report.md").exists())

    def test_stamp_without_exactly_one_line_marks_invalid(self):
        for body in ("no placeholder\n", "Audit: pending verification\nAudit: verified\n",
                     "# Report\nAudit: verified\nfindings\nAudit: verified\n"):
            with self.subTest(body=body):
                rep = self.dir / "report.md"
                rep.write_text(body)
                r = subprocess.run([sys.executable, str(VERIFY), str(self.dir), "--stamp"],
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("audit: FAIL", r.stdout)
                lines = rep.read_text().split("\n")
                self.assertRegex(lines[0], r"^Audit: INVALID \(report has [02] audit lines\)$")
                self.assertNotIn("Audit: verified", lines)
                self.assertNotIn("Audit: pending verification", lines)

    def test_stamp_marks_invalid(self):
        (self.dir / "report.md").write_text("x\nAudit: pending verification\ny\n")
        audit = self.control / "audit.jsonl"
        chain_append(audit, {"a": 1})
        chain_append(audit, {"a": 2})
        audit.write_text(audit.read_text().replace('"a":1', '"a":9'))
        r = subprocess.run([sys.executable, str(VERIFY), str(self.dir), "--stamp"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("audit: FAIL", r.stdout)
        self.assertIn("Audit: AUDIT INVALID (", (self.dir / "report.md").read_text())

    def test_stamp_marks_verified(self):
        (self.dir / "report.md").write_text("Audit: pending verification\n")
        r = subprocess.run([sys.executable, str(VERIFY), str(self.dir), "--stamp"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "audit: PASS")
        self.assertEqual((self.dir / "report.md").read_text(), "Audit: verified\n")

    def test_refuses_dir_outside_base(self):
        r = subprocess.run([sys.executable, str(VERIFY), "/tmp"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
