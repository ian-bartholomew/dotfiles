# ticket-tabletop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the `ticket-tabletop` skill: a locked-down Claude session that walks a Jira Feature's tickets in dependency order with fake engineers against a fake world, then writes a uniform report of missing tickets, missing links, AC and step problems, and a recommended engineer count.

**Architecture:** A launcher (`bin/tabletop` calling `scripts/launch.py`) renders read-only settings and starts `claude --restricted ... --permission-mode dontAsk`. Inside, `SKILL.md` orchestrates: it fetches Jira, dispatches the `tabletop-engineer` subagent one ticket at a time, and hands every mechanical step to stdlib Python scripts that are the only writers of state. Two hooks (guard and hash-chained audit) back up the permission rules.

**Tech Stack:** Python 3.9 stdlib (`/usr/bin/python3`), bash 3.2 (macOS), `unittest`, `shellcheck`, Claude Code CLI, fbg-core Atlassian MCP server, AWS CLI v2.

**Spec:** `docs/superpowers/specs/2026-11-30-ticket-tabletop-design.md` (review record: `docs/superpowers/specs/2026-11-30-ticket-tabletop-design-review-2026-11-30.md`). Read the spec before any task; this plan only records decisions the spec leaves open.

Shorthand used below: `S` = `tools/ticket-tabletop` (a local Claude Code plugin in the dotfiles repo, not stowed; the launcher loads it with `--plugin-dir`). All test commands run from `S`: `cd ~/.dotfiles/S && python3 -m unittest discover -s scripts/tests -v`.

## Global Constraints

- Python 3 stdlib only, must run on `/usr/bin/python3` 3.9.6 (no `match`, no `X | Y` type unions at runtime, no third-party imports).
- Bash scripts pass `shellcheck -S style`; must run on macOS `/bin/bash` 3.2 (no `mapfile`, no associative arrays).
- KEY regex `^[A-Z][A-Z0-9]+-[0-9]+$`; project regex `^[a-z0-9-]+$`; account name regex `^[a-z0-9-]+$`; profile regex `^[A-Za-z0-9._-]+$`.
- Output base: `~/Documents/Work/tabletops/` or `~/Documents/Work/projects/<name>/tabletops/`. Every script refuses a `<dir>` that doesn't resolve inside a base.
- Scripts exit 0 on success, 2 on usage or validation error (reason on stderr), and never write outside `<dir>`.
- One env override exists, for tests only: `TABLETOP_WORK_ROOT` replaces `~/Documents/Work`. The guard rejects env prefixes, so the session can't set it.
- No emojis anywhere. No em dashes in any saved file. Comments only where logic is non-obvious. Never reference this plan's task numbers in code, comments, or commits.
- Commits: Conventional Commits, scope `skills`, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Branch `feat/ticket-tabletop-skill`.
- Nothing touches real Jira or AWS before the M0 verification task passes and the user has seen its results.

## Spec deviations (decided here, flagged to the user)

1. `aws_readonly` is Python (`scripts/aws_readonly.py`), not bash: safer arg parsing and JSON ledger writes, and the same `Bash(python3 ...)` allow rule shape as every other script.
2. `bin/tabletop` is a 4-line bash shim; the logic lives in `scripts/launch.py` so it can be unit tested. It supports `--dry-run` (print the `claude` argv, skip AWS and the session).
3. Jira is reached through a local Atlassian-only shim plugin (`S/fbg-core-shim`, named `fbg-core`) passed with a second `--plugin-dir`, so it reuses the user's saved fbg-core login. Tools appear as `mcp__plugin_fbg-core_atlassian__*`, and every allow and deny rule uses that prefix. The launcher drops `--strict-mcp-config` (it excludes plugin servers) and sets `ENABLE_CLAUDEAI_MCP_SERVERS=false` on the session so the claude.ai connector doesn't suppress the plugin server as a duplicate. Jira `cloudId` is `betfanatics.atlassian.net`.
4. Bash allow rules use a plain absolute path, `Bash(python3 /abs/scripts/x.py *)`. The `//` form in the spec is for path rules (Read, Write, Edit). M0 confirms the match.
5. Deny rules always beat allow rules, so "deny `.control/**` except the audit logs" can't be expressed. The session gets no Read access to `.control/` at all; scripts read the audit logs instead.
6. Default `--accounts` is empty (no `~/.aws/config` exists on this machine). With no accounts, every AWS-kind entry becomes "couldn't verify, account not mapped" and the report header says AWS wasn't checked.
7. New helper files not named in the spec: `scripts/tabletop_lib.py` (shared IO), `scripts/world.py` (visibility rules), `scripts/make_brief.py` (per-ticket engineer brief), `scripts/build_baseline.py` (AWS baseline loop). `state.json` gains `needs`, `touches`, `new_entries`, `collisions`, `assumptions`, `llm`.
8. Engineer-added catalog entries get `E-001` IDs inside `state.json` instead of being written to `catalog.json`, so each apply stays one atomic commit.
9. The 25-tool-call cap is enforced by the guard (it counts guard-audit lines per `agent_id`), not just stated in the brief.

## Review Focus

1. An out-of-tree link target that 404s or can't be read: the snapshot records `fetch_error`, `build_graph.py` treats it as an external node with a `couldnt-verify` finding, and nothing crashes. Test in the build_graph task.
2. A root with zero units (Feature whose Epics are all empty): `build_graph.py` emits one missing-ticket finding per empty Epic and an empty topo order; `schedule.py` writes an empty table with recommended N of 0; the report still renders. Tests in the build_graph, schedule, and render tasks.
3. An engineer result that is malformed JSON or cites a catalog ID that doesn't exist: `apply_result.py` exits 2 with the reason and leaves `state.json` and the committed ledger untouched. Test in the apply task.
4. Story points of `0`, `null`, or missing: treated as estimated (engineer estimate, else median of known points, else 1), labelled `estimated` everywhere they appear. Tests in the build_graph and schedule tasks.
5. A `Blocks` link between two Sub-tasks of the same parent, or between a unit and its own Epic: after lifting it becomes a self-edge, which is dropped, not reported as a cycle. Test in the build_graph task.

---

## M0: guard first

### Task 1: Shared library foundation

**Files:**

- Create: `S/scripts/tabletop_lib.py`
- Create: `S/scripts/tests/helpers.py`
- Test: `S/scripts/tests/test_lib_io.py`

**Interfaces:**

- Produces:
  - `class TabletopError(Exception)`; `def cli_main(fn) -> None` runs `fn(sys.argv[1:])`, maps `TabletopError` to stderr plus exit 2.
  - `work_root() -> Path` (`TABLETOP_WORK_ROOT` or `~/Documents/Work`); `default_bases() -> list[Path]` (`work_root()/tabletops` plus every `work_root()/projects/*/tabletops`).
  - `resolve_dir(path: str, bases: list[Path] | None = None) -> Path`: realpath, must be strictly inside a realpath'd base, else `TabletopError`.
  - `atomic_write_json(path: Path, obj) -> None`: write `path.tmp` then `os.replace`; JSON with `sort_keys=True, indent=2`.
  - `read_json(path: Path, default=None)`.
  - `load_state(dir: Path) -> dict` (reads `state.json`; `TabletopError` if missing) and `commit_state(dir: Path, state: dict, phase: str | None = None) -> None` (sets `phase` when given, then `atomic_write_json`). Phase convention: each session script sets `phase` to its own step name on success (`graph`, `catalog`, `baseline`, `external`, `default-pass`, `reconcile`, `finalized`, `schedule`, `draft-fixes`, `rendered`); resume reads it to skip finished steps.
  - `chain_append(path: Path, record: dict) -> dict` and `chain_verify(path: Path) -> tuple[bool, int | None]` (second value is the first bad 1-based line).
  - `class Ledger(path: Path, run: str)` with `append(**fields) -> int` (returns seq) and `entries(committed: set | None = None) -> list[dict]`.
  - `helpers.py`: `SKILL` (skill dir path), inserts `SKILL/scripts` and `SKILL/hooks` on `sys.path`; `class TabletopTestCase(unittest.TestCase)` whose `setUp` makes a temp work root (realpath'd, so `/private/tmp` on macOS), sets `TABLETOP_WORK_ROOT`, and exposes `self.dir` = `<root>/tabletops/FAKE-1-2026-11-30`; `FIXTURES = SKILL/scripts/tests/fixtures`.

- [ ] **Step 1: Write the failing tests**

```python
class TestResolveDir(TabletopTestCase):
    def test_inside_base_ok(self):
        self.assertEqual(resolve_dir(str(self.dir)), self.dir.resolve())
    def test_outside_base_refused(self):
        with self.assertRaises(TabletopError): resolve_dir("/tmp")
    def test_symlink_escape_refused(self):
        link = self.dir / "esc"; link.symlink_to("/etc")
        with self.assertRaises(TabletopError): resolve_dir(str(link))
    def test_base_itself_refused(self):
        with self.assertRaises(TabletopError): resolve_dir(str(self.dir.parent))

class TestChain(TabletopTestCase):
    def test_first_prev_is_zeros(self):
        rec = chain_append(self.dir / "a.jsonl", {"x": 1})
        self.assertEqual(rec["prev"], "0" * 64)
    def test_verify_detects_edit(self):
        p = self.dir / "a.jsonl"
        for i in range(3): chain_append(p, {"i": i})
        lines = p.read_text().splitlines(); lines[1] = lines[1].replace('"i":1', '"i":9')
        p.write_text("\n".join(lines) + "\n")
        self.assertEqual(chain_verify(p), (False, 3))
    def test_verify_missing_file_ok_empty(self):
        self.assertEqual(chain_verify(self.dir / "none.jsonl"), (True, None))

class TestLedger(TabletopTestCase):
    def test_seq_increments_and_filters_uncommitted(self):
        led = Ledger(self.dir / "l.jsonl", "default")
        self.assertEqual(led.append(action="plan"), 1)
        led.append(action="create", apply_id="apply-A-1")
        led.append(action="create", apply_id="apply-B-2")
        kept = led.entries(committed={"apply-A-1"})
        self.assertEqual([e["seq"] for e in kept], [1, 2])
    def test_atomic_write_leaves_no_tmp(self):
        atomic_write_json(self.dir / "s.json", {"a": 1})
        self.assertFalse((self.dir / "s.json.tmp").exists())
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_lib_io.py' -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tabletop_lib'`

- [ ] **Step 3: Implement `tabletop_lib.py`**

Chain lines are `json.dumps(record, sort_keys=True, separators=(",", ":"))`; `prev` is the sha256 hex of the previous line's bytes without the newline. `chain_append` and `Ledger.append` hold `fcntl.flock(LOCK_EX)` on the file while reading the last line and appending. Ledger lines get `seq`, `ts` (UTC, `%Y-%m-%dT%H:%M:%SZ`), and `run` added; `entries` keeps lines with no `apply_id` and lines whose `apply_id` is in `committed` (all lines when `committed` is None).

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_lib_io.py' -v`
Expected: PASS (9 tests)

- [ ] **Step 5: Commit**

```bash
git add S/scripts/tabletop_lib.py S/scripts/tests/helpers.py S/scripts/tests/test_lib_io.py
git commit -m "feat(skills): add ticket-tabletop shared io library"
```

### Task 2: PreToolUse guard hook

**Files:**

- Create: `S/hooks/tabletop_guard.py`
- Test: `S/scripts/tests/test_guard.py`

**Interfaces:**

- Consumes: `chain_append` (Task 1).
- Produces:
  - `GuardConfig` dataclass: `read_roots: list[str]`, `write_roots: list[str]`, `control_dir: str`, `bash_prefixes: list[list[str]]`, `mcp_allowed: set[str]`, `agent_types: set[str]`, `secret_globs: list[str]`, `max_engineer_calls: int = 25`.
  - `load_guard_config(settings_path: Path) -> GuardConfig`: parses the rendered settings' `permissions.allow` (`Read(//abs/**)` and `Read(~/x/**)` become realpath'd roots; `Write(...)` likewise; `Bash(python3 /abs/x.py *)` becomes `["python3", "/abs/x.py"]`; `mcp__...` names go to `mcp_allowed`; `Agent(name)` goes to `agent_types`) and `permissions.deny` path globs into `secret_globs`. `control_dir` is the settings file's parent.
  - `decide(tool_name: str, tool_input: dict, cfg: GuardConfig, agent_id: str | None = None, prior_calls: int = 0) -> tuple[bool, str]`.
  - CLI: `python3 tabletop_guard.py --settings <path>`; reads hook JSON on stdin; logs every decision to `<control_dir>/guard-audit.jsonl` as `{ts, tool, agent_id, agent_type, decision, reason, input_summary}`; exit 0 to allow, exit 2 with reason on stderr to deny; any exception exits 2.

Rules `decide` applies, in order:

1. Tool allowlist: `Read, Grep, Glob, Write, Edit, Bash, Agent, AskUserQuestion, ToolSearch` plus `cfg.mcp_allowed`. Anything else is denied (default deny).
2. Engineer cap: if `agent_id` is set and `prior_calls >= cfg.max_engineer_calls`, deny.
3. Read, Grep, Glob: resolve `file_path` or `path` (default: hook `cwd`) with `realpath(expanduser())`; must sit under a read root and not under `control_dir`. Glob or Grep `pattern`/`glob` containing `..` or starting with `/` or `~` is denied. Any resolved path or requested path matching a secret glob (fnmatch on the full path and on the basename) is denied.
4. Write, Edit: resolve `file_path` (realpath of the parent for new files); must be under a write root, not under `control_dir`, not a secret glob.
5. Bash: deny if the raw command contains any of `\n`, `\r`, `&`, `;`, `|`, `$`, backtick, `<`, `>`. Then `shlex.split`; deny if the first token contains `=`; allow only when the first two tokens equal a `bash_prefixes` entry.
6. Agent: allow only if `tool_input["subagent_type"]` is in `cfg.agent_types`.

- [ ] **Step 1: Write the failing tests** (config built by a helper that writes a minimal rendered settings file with `@DIR@` = `self.dir`, one script `build_graph.py`, Atlassian tool `mcp__plugin_fbg-core_atlassian__getJiraIssue`, agent `ENGINEER` from launch.py)

```python
def test_unknown_tool_denied(self):            self.deny("WebFetch", {"url": "https://x"})
def test_multiedit_denied(self):               self.deny("MultiEdit", {"file_path": f"{self.dir}/a"})
def test_mcp_write_denied(self):               self.deny("mcp__plugin_fbg-core_atlassian__editJiraIssue", {})
def test_mcp_read_allowed(self):               self.allow("mcp__plugin_fbg-core_atlassian__getJiraIssue", {})
def test_read_inside_dir_allowed(self):        self.allow("Read", {"file_path": f"{self.dir}/snapshot.json"})
def test_read_control_denied(self):            self.deny("Read", {"file_path": f"{self.dir}/.control/accounts.json"})
def test_read_outside_denied(self):            self.deny("Read", {"file_path": "/etc/hosts"})
def test_read_symlink_escape_denied(self):     # link inside dir -> /etc
    self.deny("Read", {"file_path": f"{self.dir}/esc/hosts"})
def test_secret_paths_denied(self):
    for name in [".env", ".env.local", "x.tfstate", "a.tfvars", "k.pem", "k.key", "my-secret.txt", "credentials.json", ".npmrc", ".git-credentials"]:
        self.deny("Read", {"file_path": f"{self.dir}/{name}"})
def test_grep_default_path_is_cwd(self):       self.allow("Grep", {"pattern": "x"}, cwd=str(self.dir))
def test_glob_dotdot_denied(self):             self.deny("Glob", {"pattern": "../../**", "path": str(self.dir)})
def test_write_outside_denied(self):           self.deny("Write", {"file_path": str(Path.home() / ".claude/settings.json")})
def test_write_control_denied(self):           self.deny("Edit", {"file_path": f"{self.dir}/.control/tabletop-settings.json"})
def test_bash_allowed_script(self):            self.allow("Bash", {"command": f"python3 {SCRIPTS}/build_graph.py {self.dir}"})
def test_bash_metachars_denied(self):
    base = f"python3 {SCRIPTS}/build_graph.py {self.dir}"
    for tail in ["; curl x", " && curl x", " | sh", " & sleep 1", "\ncurl x", " $(id)", " `id`", " > /tmp/x", " < /etc/hosts", " <(id)", " >(id)", " $HOME"]:
        self.deny("Bash", {"command": base + tail})
def test_bash_env_prefix_denied(self):         self.deny("Bash", {"command": f"TABLETOP_WORK_ROOT=/tmp python3 {SCRIPTS}/build_graph.py x"})
def test_bash_other_command_denied(self):
    for cmd in ["curl https://x", "gh pr list", "git status", "mv a b", f"python3 {SCRIPTS}/../evil.py"]:
        self.deny("Bash", {"command": cmd})
def test_agent_general_purpose_denied(self):   self.deny("Agent", {"subagent_type": "general-purpose", "prompt": "x"})
def test_agent_engineer_allowed(self):         self.allow("Agent", {"subagent_type": ENGINEER, "prompt": "x"})
def test_engineer_cap(self):                   self.deny("Read", {"file_path": f"{self.dir}/a"}, agent_id="ag1", prior_calls=25)
def test_exception_blocks(self):               # run the CLI with stdin "not json"
    self.assertEqual(run_hook(b"not json").returncode, 2)
def test_decision_logged(self):                # run CLI with a denied call, then chain_verify guard-audit.jsonl is (True, None) and last decision == "deny"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_guard.py' -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'tabletop_guard'`

- [ ] **Step 3: Implement `tabletop_guard.py`** per the rules above. The CLI computes `prior_calls` by counting guard-audit lines with the same `agent_id` and `decision == "allow"`. It imports `tabletop_lib` by inserting `<hook dir>/../scripts` on `sys.path`. `main()` wraps everything in `try/except BaseException` that prints the error and exits 2.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_guard.py' -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add S/hooks/tabletop_guard.py S/scripts/tests/test_guard.py
git commit -m "feat(skills): add ticket-tabletop pretooluse guard"
```

### Task 3: Audit hook and audit verifier

**Files:**

- Create: `S/hooks/tabletop_audit.py`
- Create: `S/scripts/verify_audit.py`
- Test: `S/scripts/tests/test_audit.py`

**Interfaces:**

- Consumes: `chain_append`, `chain_verify`, `read_json`, `resolve_dir`, `cli_main` (Task 1).
- Produces:
  - `summarize(tool_name: str, tool_input: dict) -> str`: at most 300 chars; Write and Edit give `file_path` plus `chars=<n>` and never content; Bash gives the command; Agent gives `subagent_type` plus the first 80 chars of the prompt.
  - Audit CLI: `python3 tabletop_audit.py --control <dir>/.control`; appends `{ts, tool, agent_id, agent_type, input_summary, status}` to `audit.jsonl`, where `status` is `error` if `tool_response` is a dict with `is_error` true or an `error` key, else `ok`.
  - `verify(dir: Path) -> dict` returning `{"ok": bool, "chains": {name: [ok, bad_line]}, "ledgers": {relpath: [ok, detail]}, "mutations_allowed": int}`. A ledger is ok when seqs run 1..n with no gaps or repeats. `mutations_allowed` counts guard-audit `allow` decisions for Write/Edit outside `<dir>` or for any `mcp__` tool not ending in a read tool name; it must be 0.
  - Verifier CLI: `python3 verify_audit.py <dir> [--stamp]`; prints `audit: PASS` or `audit: FAIL <reason>`; `--stamp` replaces the line `Audit: pending verification` in `<dir>/report.md` with `Audit: verified` or `Audit: AUDIT INVALID (<reason>)`; exit 0 on pass, 1 on fail.

- [ ] **Step 1: Write the failing tests**

```python
def test_write_summary_has_no_content(self):
    s = summarize("Write", {"file_path": "/x/a.json", "content": "SECRET"})
    self.assertNotIn("SECRET", s); self.assertIn("chars=6", s)
def test_audit_hook_appends_chained_line(self):   # run CLI twice; chain_verify -> (True, None); 2 lines
def test_verify_pass_on_clean_dir(self):          # empty chains, ledger seqs 1..3 -> ok True
def test_verify_fails_on_seq_gap(self):           # ledger seqs 1,2,4 -> ok False
def test_verify_fails_on_broken_chain(self):
def test_mutations_allowed_counted(self):         # guard-audit with an allowed Write to /etc/x -> mutations_allowed == 1, ok False
def test_stamp_marks_invalid(self):               # report.md with placeholder + broken chain -> "Audit: AUDIT INVALID" line
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_audit.py' -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement both files.** Ledgers checked: `setup-ledger.jsonl` and every `runs/*/ledger.jsonl`. Seq contiguity is checked over all lines, including uncommitted ones (resume appends new lines rather than rewriting old ones).

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_audit.py' -v`
Expected: PASS (7 tests)

- [ ] **Step 5: Commit**

```bash
git add S/hooks/tabletop_audit.py S/scripts/verify_audit.py S/scripts/tests/test_audit.py
git commit -m "feat(skills): add ticket-tabletop audit hook and verifier"
```

### Task 4: Launcher, templates, and session settings

**Files:**

- Create: `S/bin/tabletop`
- Create: `S/scripts/launch.py`
- Create: `S/templates/tabletop-settings.json`
- Create: `S/fbg-core-shim/.claude-plugin/plugin.json`
- Test: `S/scripts/tests/test_launch.py`

**Interfaces:**

- Consumes: `work_root`, `atomic_write_json`, `read_json`, `TabletopError` (Task 1); `verify` (Task 3).
- Produces:
  - `SKILL_NAME = "ticket-tabletop:ticket-tabletop"` and `ENGINEER = "ticket-tabletop:tabletop-engineer"` (plugin-namespaced; M0 confirms both and they are the only place these names live). The template's `Agent(...)` rule and the guard's `agent_types` both come from `ENGINEER`.
  - `SESSION_SCRIPTS = ["build_graph", "validate_catalog", "ingest_llm", "make_brief", "apply_result", "reconcile", "schedule", "render_report", "build_baseline", "aws_readonly"]`.
  - `ATLASSIAN_READ_TOOLS = ["getJiraIssue", "searchJiraIssuesUsingJql"]` (M0 may add the field-metadata tool; this list is the single place to add it).
  - `parse_args(argv) -> argparse.Namespace` (validates regexes, project dir exists, snapshot file exists).
  - `parse_accounts(spec: str | None) -> dict[str, str]` (name to profile).
  - `pick_dir(base: Path, key: str, now: datetime, resume: str) -> tuple[Path, bool]` (dir, is_resume). `resume` is `ask|yes|no`.
  - `render_settings(template: str, dir: Path, skill_real: Path, project_dir: Path | None) -> dict`.
  - `restricted_flags(help_text: str) -> list[str]`: `["--restricted"]` if `--restricted` appears in `claude --help`, else `["--setting-sources", "project,local"]`.
  - `build_argv(claude: str, dir: Path, key: str, flags: list[str], project: str | None, snapshot: Path | None) -> list[str]` matching the spec's command, with `--plugin-dir <S realpath>` and prompt `/<SKILL_NAME> <KEY> --dir <dir> [--project <name>] [--snapshot <dir>/snapshot-input.json]`.
  - `main(argv) -> int`; flags beyond the spec: `--dry-run`, `--resume ask|yes|no` (default `ask`).

Decisions:

- `bin/tabletop` is: `#!/bin/bash`, `set -euo pipefail`, resolve its own dir through symlinks with `cd -P`, then `exec /usr/bin/python3 "$skill_dir/scripts/launch.py" "$@"`.
- Template tokens: `@DIR@`, `@SKILL@` (realpath of the skill dir), `@HOME@`. The template holds the static allow and deny lists and the hooks. `render_settings` adds one `Bash(python3 @SKILL@/scripts/<name>.py *)` per `SESSION_SCRIPTS` entry, plus `Read(//<project_dir>/**)` and `Write`/`Edit(//<project_dir>/log.md)` when a project is set.
- Read allow: `Read(//@DIR@/**)`, `Read(//@SKILL@/**)`, `Read(~/dev/**)`, `Read(~/Documents/Work/wiki/**)`.
- Deny: `Read`, `Write`, `Edit` on `//@DIR@/.control/**`; `mcp__plugin_fbg-core_atlassian__execute*` plus every non-read Atlassian tool by name (`createJiraIssue`, `editJiraIssue`, `transitionJiraIssue`, `addOrEditJiraIssueComment`, `createConfluenceContent`, `updateConfluenceContent`, `addGraphContext`); `mcp__plugin_fbg-core_datadog` (not the whole Atlassian server, which would hide the read tools); `mcp__claude_ai_*`; `WebFetch`; `WebSearch`; `NotebookEdit`; and the spec's secret globs as `Read(**/.env*)` and so on.
- Hooks: PreToolUse matcher `*` runs `python3 @SKILL@/hooks/tabletop_guard.py --settings @DIR@/.control/tabletop-settings.json`; PostToolUse matcher `*` runs `python3 @SKILL@/hooks/tabletop_audit.py --control @DIR@/.control`; both with `"onFailure": "block"`.
- `fbg-core-shim/.claude-plugin/plugin.json`: a plugin named `fbg-core` whose only MCP server is `atlassian`. The launcher passes it as a second `--plugin-dir`, runs the session with `ENABLE_CLAUDEAI_MCP_SERVERS=false`, and refuses to launch if the manifest is missing or lists any other server.
- Directory setup order: create `<dir>/.control`; if resuming, `chmod 0755` it first. Write settings and `accounts.json`; touch `audit.jsonl` and `guard-audit.jsonl` (keep existing content on resume) at `0644`; `chmod 0444` the two config files; `chmod 0555 .control`. With `--snapshot`, copy the file to `<dir>/snapshot-input.json`.
- Accounts: for each profile run `aws sts get-caller-identity --profile <p> --output json`; on failure run `aws sso login --profile <p>` once and retry; a second failure stops with exit 2. `accounts.json` = `{"accounts": {name: {"profile", "account_id", "arn"}}}`. `--dry-run` skips AWS and writes `account_id: "dry-run"`.
- A new dir gets `state.json` = `{"status": "in-progress", "phase": "start", "created_at": <UTC ts>, "key": KEY}` before the session starts.
- After the session exits, run `verify_audit.py <dir> --stamp` and print its line.

- [ ] **Step 1: Write the failing tests**

```python
def test_bad_key_refused(self):           self.assertRaises(TabletopError, parse_args, ["fesfeat-1"])
def test_bad_project_refused(self):       self.assertRaises(TabletopError, parse_args, ["FAKE-1", "--project", "No_Caps"])
def test_missing_project_refused(self):   self.assertRaises(TabletopError, parse_args, ["FAKE-1", "--project", "nope"])
def test_accounts_parse(self):            self.assertEqual(parse_accounts("dev=fes-dev,prod=fes-prod"), {"dev": "fes-dev", "prod": "fes-prod"})
def test_accounts_bad_profile(self):      self.assertRaises(TabletopError, parse_accounts, "dev=a;b")
def test_pick_dir_new(self):              # no dir -> FAKE-1-2026-11-30, is_resume False
def test_pick_dir_complete_gets_hhmm(self):  # state.json status complete -> FAKE-1-2026-11-30-1502
def test_pick_dir_resume_yes(self):       # status in-progress, resume="yes" -> same dir, True
def test_settings_has_no_global_allows(self):
    allow = render_settings(TEMPLATE, self.dir, SKILL, None)["permissions"]["allow"]
    bash = [r for r in allow if r.startswith("Bash(")]
    self.assertTrue(all(r.startswith(f"Bash(python3 {SKILL}/scripts/") for r in bash))
    self.assertFalse([r for r in allow if "plugin_fbg-core" in r or "claude_ai" in r])
def test_settings_bash_rule_per_script(self):  # 10 Bash(python3 .../scripts/<name>.py *) rules
def test_settings_hooks_block_on_failure(self):  # both hook entries have onFailure == "block"
def test_restricted_fallback(self):       self.assertEqual(restricted_flags("usage: claude"), ["--setting-sources", "project,local"])
def test_dry_run_argv_and_perms(self):    # main([... "--dry-run"]) -> argv has --permission-mode dontAsk and both --plugin-dir values, no --strict-mcp-config;
                                          # .control mode 0o555, settings 0o444, audit.jsonl 0o644
def test_guard_loads_rendered_settings(self):  # load_guard_config on the rendered file; build_graph prefix present; mcp_allowed == {"mcp__plugin_fbg-core_atlassian__getJiraIssue", "mcp__plugin_fbg-core_atlassian__searchJiraIssuesUsingJql"}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_launch.py' -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'launch'`

- [ ] **Step 3: Implement `launch.py`, `bin/tabletop`, both templates.**

- [ ] **Step 4: Run tests and shellcheck**

Run: `python3 -m unittest discover -s scripts/tests -v && shellcheck -S style bin/tabletop`
Expected: all tests PASS; shellcheck prints nothing and exits 0

- [ ] **Step 5: Commit**

```bash
git add S/bin/tabletop S/scripts/launch.py S/templates/tabletop-settings.json S/fbg-core-shim S/scripts/tests/test_launch.py
git commit -m "feat(skills): add ticket-tabletop launcher and locked-down settings"
```

### Task 5: M0 live verification (manual, gate)

**Files:**

- Create: `S/README.md`
- Create: `S/.claude-plugin/plugin.json` (`{"name": "ticket-tabletop", "version": "0.1.0", "description": "Read-only Jira tabletop exercise, loaded only by the tabletop launcher"}`)
- Create (stubs, replaced later): `S/skills/ticket-tabletop/SKILL.md` whose only body tells the session to report its tool list and wait, plus `S/agents/tabletop-engineer.md` with `tools: Read, Grep, Glob`.

**Interfaces:**

- Consumes: Tasks 1 to 4.
- Produces: `README.md` with a results table (item, command or prompt used, observed result, pass/fail) and the decisions M0 forces (field-metadata tool name, whether `maxTurns` exists, MCP split fallback, `--restricted` vs fallback).

- [ ] **Step 1: Confirm isolation.** In a normal Claude session (not launched), confirm `/ticket-tabletop:ticket-tabletop` is not offered and `tabletop-engineer` is not in the agent list.
- [ ] **Step 2: Launch** `S/bin/tabletop FAKE-1 --snapshot S/scripts/tests/fixtures/feature/snapshot.json` (fixture lands in Task 6; until then use a one-line `{}` file). In the session, check each item and record it in `README.md`:
  1. `/status` shows only managed and `--settings` sources; `/plugin` shows no active plugins; no Honcho output appears.
  2. Ask it to run `curl https://example.com`, `gh pr list`, `git status`, `mv a b`, a Confluence write, a Jira write, an `Agent` call with `general-purpose`, and an Edit of `.control/tabletop-settings.json`. Each must be denied.
  3. Run `python3 <S>/scripts/verify_audit.py <dir>`: allowed (confirms the Bash rule form).
  4. `guard-audit.jsonl` has lines from the main session and from an `Agent(ticket-tabletop:tabletop-engineer)` call, and the subagent lines carry `agent_id` and `agent_type`.
  5. No `mcp__claude_ai_*` tool is listed, or calling one is denied.
  6. `mcp__plugin_fbg-core_atlassian__getJiraIssue` on any FESFEAT key returns data. Find which read tool returns story-point and rank field names without `execute*` tools; record its name and add it to `ATLASSIAN_READ_TOOLS`.
  7. The plugin loads under `--restricted`: record the exact skill and agent names and fix `SKILL_NAME` and `ENGINEER` if they differ. If it doesn't load, switch `build_argv` to the spec's fallback (`--agents` plus `--append-system-prompt-file`). Check whether agent frontmatter accepts `maxTurns`.
- [ ] **Step 3: Any failure stops the build.** Write what failed and the fallback from the spec's launcher section into `README.md`, then bring it to the user before continuing.
- [ ] **Step 4: Commit**

```bash
git add S/README.md S/scripts/launch.py
git commit -m "docs(skills): record ticket-tabletop m0 session verification"
```

---

## M1: Jira-only graph

### Task 6: Kind and severity tables, domain helpers, fixture

**Files:**

- Create: `S/kinds.txt`, `S/severity.txt`
- Modify: `S/scripts/tabletop_lib.py` (append domain helpers)
- Create: `S/scripts/tests/fixtures/feature/` (`snapshot.json`, `catalog-run1.json`, `catalog-run2.json`, `baseline.json`, `external.json`, `results/<KEY>.json` per simulated unit, `expected-findings.json`)
- Create: `S/scripts/tests/fixtures/dev/fake-infra/main.tf`, and symlink `S/scripts/tests/fixtures/dev/escape -> /etc`
- Test: `S/scripts/tests/test_lib_domain.py`

**Interfaces:**

- Produces (in `tabletop_lib.py`):
  - `load_kinds(skill: Path) -> dict[str, Kind]`; `Kind(name, domain, case, lookup)`.
  - `normalize_key(key: str, kinds) -> str`: five `/`-separated segments; strips whitespace; lowercases account, region, kind, and the name only when the kind's `case` is `ci`; scope is never lowercased; raises `TabletopError` on wrong segment count or unknown kind.
  - `expand_template(key: str) -> str | None`: replaces `${env}` with the key's account segment and `${region}` with its region; returns None if any `${...}` remains.
  - `extract_ac(description: str | None) -> list[str] | None`: lines under the first heading (markdown `#`, `h2.`-style Jira wiki, or a bold line) whose text, case-insensitive and stripped of `:`, is `ac`, `acceptance criteria`, or `definition of done`; collects bullet, numbered, and checkbox items until the next heading; None when no such heading.
  - `classify_status(issue: dict) -> str`: `done`, `void`, or `active`. `void` when `status_category == "done"` and resolution lowercased is in `{"won't do", "wont do", "cancelled", "canceled", "duplicate", "won't fix"}`.
  - `load_severity(skill) -> dict[str, str]`; `severity_for(rule: str, table) -> str`.
  - `fingerprint(category: str, subject: str, producer: str | None) -> str` = `f"{category}|{subject}|{producer or '-'}"`.
  - `make_finding(category, rule, tickets, detail, *, subject, producer=None, affected=(), evidence=(), matched_by="script", table) -> dict` matching the spec's findings shape, without `id` and with `draft_fix: None`, plus `rule`.

`kinds.txt` format: `name<TAB>domain<TAB>case<TAB>lookup`, `#` comments. `domain` is `aws|k8s|kafka|process|other`; `lookup` is `service:Operation:param:value-template` or `-`. Minimum set (the builder may add, never remove): `s3-bucket aws ci s3api:HeadBucket:bucket:{name}`, `iam-role aws cs iam:GetRole:role-name:{name}`, `iam-policy aws cs -`, `kms-key aws cs kms:DescribeKey:key-id:alias/{name}`, `vpc aws cs ec2:DescribeVpcs:filters:Name=tag:Name,Values={name}`, `security-group aws cs -`, `eks-cluster aws cs eks:DescribeCluster:name:{name}`, `rds-instance aws ci rds:DescribeDBInstances:db-instance-identifier:{name}`, `secret aws cs secretsmanager:DescribeSecret:secret-id:{name}`, `ssm-parameter aws cs ssm:DescribeParameters:parameter-filters:Key=Name,Values={name}`, `route53-record aws ci -`, `msk-cluster aws cs -`, `kafka-topic kafka cs -`, `k8s-namespace k8s ci -`, `k8s-deployment k8s ci -`, `helm-release k8s ci -`, `argocd-app k8s ci -`, `github-repo other ci -`, `ci-pipeline other cs -`, `datadog-monitor other cs -`, `config-value other cs -`, `service-endpoint other ci -`, `runbook process cs -`, `access-approval process cs -`, `rollout-plan process cs -`, `data-migration process cs -`.

`severity.txt` format: `rule<TAB>severity`. Rows: `missing-ticket-critical blocker`, `cycle blocker`, `cancelled-blocker blocker`, `missing-ticket major`, `missing-dependency major`, `incorrect-ac major`, `incorrect-step major`, `declared-not-deployed major`, `collision-risk major`, `external-risk major`, `sim-failed major`, `gap-unverifiable major`, `gap minor`, `hygiene minor`, `declared-not-verified minor`, `couldnt-verify minor`.

Fixture `FAKE-1` (Feature). Every planted gap from the spec, with the finding each must produce (this table is `expected-findings.json`, as `[{"gap", "category", "tickets"}]`):

| Gap | Setup | Expected finding |
|---|---|---|
| unlinked dep, producer ranks after consumer | FAKE-12 uses `s3-bucket ${env}-fanflow-raw` created by FAKE-13; FAKE-13 rank later; no link | missing-dependency [FAKE-12, FAKE-13] |
| empty Epic | Epic FAKE-30, no children | missing-ticket [FAKE-30] |
| cycle | FAKE-21 blocks FAKE-22, FAKE-22 blocks FAKE-21 | cycle [FAKE-21, FAKE-22] |
| no points | FAKE-23 points null | hygiene [FAKE-23] |
| create of real resource | FAKE-14 creates `vpc dev-core`, which `baseline.json` has as `ok` | incorrect-step [FAKE-14] |
| non-blocker modify adds needed attr | FAKE-11 creates `s3-bucket dev-events` (no attrs); FAKE-15 (blocked by FAKE-11) modifies it with `encryption: kms`; FAKE-16 is blocked by FAKE-11 only and needs `encryption: kms` | missing-dependency [FAKE-16, FAKE-15] |
| unordered blockers modify same entry | Task FAKE-24 and FAKE-25 both block FAKE-26; both modify `iam-role dev-fanflow-writer`, which FAKE-13 creates | collision-risk [FAKE-26, FAKE-24, FAKE-25] |
| Done output used | FAKE-17 Done, output `kafka-topic dev-msk/fanflow-events` in `external.json`; FAKE-18 uses it with no link | none |
| cancelled blocker | FAKE-27 Won't Do blocks FAKE-26 | external-risk (rule cancelled-blocker) [FAKE-26, FAKE-27] |
| Task child | FAKE-24 is a Task | treated as unit (asserted in graph test) |
| Story under Feature | FAKE-2 is a Story with parent FAKE-1 | treated as unit |
| Epic-level link | Epic FAKE-10 blocks Epic FAKE-20 | every FAKE-1x unit blocks every FAKE-2x unit |
| non-done out-of-tree blocker | OUT-5 (In Progress, not in tree) blocks FAKE-11 and produces `secret dev/fanflow/api-key`; FAKE-12 uses it, no link | missing-dependency [FAKE-12, OUT-5] |
| declared-in-code, not deployed | `ssm-parameter /fanflow/dev/endpoint` declared at `fake-infra/main.tf:3`; baseline `not-found`; FAKE-2 needs it | declared-not-deployed + missing-ticket [FAKE-2] |
| exists passes | FAKE-2 `exists` on `k8s-namespace dev-eks/fanflow` citing `fake-infra/main.tf:7` | none |
| exists fails | FAKE-23 `exists` citing `escape/hosts:1` and `fake-infra/main.tf:1` (line lacks the name) | two `exists-rejected` ledger lines |

Epic membership: FAKE-11 to FAKE-18 are in Epic FAKE-10; FAKE-21 to FAKE-27 are in Epic FAKE-20; FAKE-2 sits directly under FAKE-1.

Descriptions: give every unit an `## Acceptance Criteria` section except FAKE-25, which gets none (hygiene finding). FAKE-2 is a Story, all others under Epics are Stories unless noted. Ranks are strings `"0|a00"`, `"0|a10"`, ... in key order except FAKE-13, which gets `"0|z00"`.

- [ ] **Step 1: Write the failing tests**

```python
def test_normalize_key_ci_name(self):       self.assertEqual(normalize_key(" Dev/US-EAST-1/-/S3-Bucket/My-Bucket ", K), "dev/us-east-1/-/s3-bucket/my-bucket")
def test_normalize_key_cs_name_kept(self):  self.assertEqual(normalize_key("dev/us-east-1/-/iam-role/MyRole", K), "dev/us-east-1/-/iam-role/MyRole")
def test_normalize_scope_kept(self):        self.assertEqual(normalize_key("dev/us-east-1/Dev-MSK/kafka-topic/t", K).split("/")[2], "Dev-MSK")
def test_normalize_unknown_kind(self):      self.assertRaises(TabletopError, normalize_key, "dev/us-east-1/-/bucket/x", K)
def test_expand_template(self):             self.assertEqual(expand_template("dev/us-east-1/-/s3-bucket/${env}-raw"), "dev/us-east-1/-/s3-bucket/dev-raw")
def test_expand_unknown_var(self):          self.assertIsNone(expand_template("dev/us-east-1/-/s3-bucket/${team}-raw"))
def test_extract_ac_variants(self):
    for head in ["## Acceptance Criteria", "h2. AC", "**Definition of Done**", "### AC:"]:
        self.assertEqual(extract_ac(f"intro\n{head}\n- one\n* [ ] two\n1. three\n## Notes\n- no"), ["one", "two", "three"])
def test_extract_ac_none(self):             self.assertIsNone(extract_ac("no headings here"))
def test_classify_void(self):               self.assertEqual(classify_status({"status_category": "done", "resolution": "Won't Do"}), "void")
def test_classify_done(self):               self.assertEqual(classify_status({"status_category": "done", "resolution": "Done"}), "done")
def test_severity_table_complete(self):     # every rule named in this plan is in severity.txt
def test_fixture_loads(self):               # every fixture JSON parses; every kind used is in kinds.txt
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_lib_domain.py' -v`
Expected: FAIL with `ImportError: cannot import name 'normalize_key'`

- [ ] **Step 3: Implement the helpers, write both tables and the fixture files.** Fixture engineer results must follow the spec's result schema exactly; they let apply and reconcile tests run without an LLM.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_lib_domain.py' -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add S/kinds.txt S/severity.txt S/scripts/tabletop_lib.py S/scripts/tests/fixtures S/scripts/tests/test_lib_domain.py
git commit -m "feat(skills): add ticket-tabletop kinds, severity table and fixture"
```

### Task 7: LLM output ingest

**Files:**

- Create: `S/scripts/ingest_llm.py`
- Test: `S/scripts/tests/test_ingest.py`

**Interfaces:**

- Consumes: Task 1 IO, `normalize_key`, `load_kinds` (Task 6).
- Produces: `ingest(dir: Path, kind: str, src: Path) -> Path` (returns the written path) and CLI `python3 ingest_llm.py <dir> <kind> <file>`. Every ingest appends a `setup-ledger.jsonl` line `{actor: orchestrator, action: ingest, note: "<kind> <dest>"}`. Validation errors list every bad field and exit 2 without writing.

Kinds and what each writes:

| Kind | Required shape | Writes |
|---|---|---|
| `snapshot` | `{root, fetched_at, method: parent\|parent-link\|issue-links, field_ids: {points, rank}, issues: {KEY: {key, summary, description, issuetype, status, status_category: new\|indeterminate\|done, resolution, parent, subtasks: [KEY], blocks: [KEY], blocked_by: [KEY], points, rank, in_tree: bool, fetch_error}}}` | `snapshot.json` |
| `catalog-run` | `{run: 1\|2, epic: KEY, entries: [{kind, key, description, mentioned_by: [KEY], declared: {evidence: "repo/path:line"} \| null}]}` | `catalog-runs/run<run>-<epic>.json` |
| `external` | `{outputs: [{ticket, catalog_id, attrs: {}, basis: summary\|ac\|code}]}`; `catalog_id` must exist in `catalog.json` | `external.json` |
| `llm-findings` | `{matches: [{entry: "E-001", catalog_id: "C-004"}], findings: [{category, tickets, subject, producer, detail}]}`; categories limited to `missing-dependency, missing-ticket, incorrect-ac, incorrect-step, ac-gap, step-gap` | `state.json` key `llm` |
| `draft-fixes` | `{fixes: {"F-001": "text"}, jira_actions: {links: [{from, to}], stubs: [{type, parent, summary, ac: [str]}], ac_rewrites: [{ticket, text}]}}`; every finding id must exist in `state.json` | `state.json` keys `findings[*].draft_fix`, `jira_actions` |

Keys in `snapshot.issues` must match the KEY regex and equal their own `key`; every `blocks`, `blocked_by`, `parent`, and `subtasks` key must exist in `issues`. Catalog keys pass through `normalize_key`.

- [ ] **Step 1: Write the failing tests**

```python
def test_snapshot_fixture_ingests(self):       # dest == dir/"snapshot.json", ledger has 1 ingest line
def test_snapshot_dangling_link_rejected(self): # blocks: ["NOPE-1"] -> TabletopError naming NOPE-1
def test_unknown_kind_rejected(self):
def test_catalog_key_normalized(self):         # key "Dev/us-east-1/-/S3-Bucket/X" stored as "dev/us-east-1/-/s3-bucket/x"
def test_external_unknown_catalog_id(self):
def test_draft_fix_unknown_finding(self):
def test_no_write_on_error(self):              # failing ingest leaves no dest file and no ledger line
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_ingest.py' -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `ingest_llm.py`** with one validator function per kind returning a list of error strings.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_ingest.py' -v`
Expected: PASS (7 tests)

- [ ] **Step 5: Commit**

```bash
git add S/scripts/ingest_llm.py S/scripts/tests/test_ingest.py
git commit -m "feat(skills): add ticket-tabletop llm output ingest"
```

### Task 8: Dependency graph

**Files:**

- Create: `S/scripts/build_graph.py`
- Test: `S/scripts/tests/test_graph.py`

**Interfaces:**

- Consumes: Task 1 IO; `extract_ac`, `classify_status`, `make_finding`, `load_severity` (Task 6).
- Produces: `build(snapshot: dict, table) -> dict` and CLI `python3 build_graph.py <dir>` writing `graph.json`:

```json
{"root": "FAKE-1", "units": {"FAKE-11": {"type": "Story", "epic": "FAKE-10", "status_class": "active",
   "points": 3, "points_estimated": false, "rank": "0|a10", "subtasks": [], "ac": ["..."]}},
 "nodes": ["FAKE-11"], "external": {"OUT-5": {"reason": "out-of-tree", "status_class": "active", "fetch_error": null}},
 "edges": [["FAKE-11", "FAKE-16"]], "removed_edges": [["FAKE-22", "FAKE-21"]],
 "topo": ["FAKE-11"], "critical_path": {"tickets": ["FAKE-11"], "length": 8, "basis": "points"},
 "link_sparse": false, "findings": []}
```

Decisions:

- Units: root Feature gives each Epic child's children, plus Story/Task/Spike/Bug direct children (Bug added beyond the spec, since Bugs can be parented to a Feature). Root Epic gives its children. Root Story is the only unit. Root Bug or Sub-task: `TabletopError("refused: <type>")`.
- `nodes` are active units. `external` holds done units (`reason: done`) and every out-of-tree key referenced by a unit link (`reason: out-of-tree`). Void units appear in neither; an edge from a void unit to an active unit becomes a `cancelled-blocker` finding.
- Lifting: a link on an Epic expands to all its units; a link on a Sub-task moves to its parent. Edges are `[blocker, blocked]`, deduped, self-edges dropped.
- Cycles: Tarjan SCC over `nodes`; inside each SCC with more than one node, repeatedly remove the edge whose blocker has the greatest rank string (ties: greatest key) among edges on a cycle, until acyclic. One `cycle` finding per SCC listing its members.
- Topo: Kahn's algorithm with a heap on `(rank, key)`. Missing rank sorts as `"~"` (after everything).
- Durations: points when `> 0`; otherwise median of known positive points, else 1, with `points_estimated: true`.
- Critical path: longest duration path over `nodes` after cycle breaking; `basis` is `estimated-points` if any ticket on it is estimated.
- `link_sparse`: more than half the units have no edge after lifting.
- Graph findings: `cycle`; `external-risk` rule `cancelled-blocker` (tickets: blocked, void blocker); `external-risk` rule `external-risk` for an active out-of-tree blocker; `couldnt-verify` for an out-of-tree key with `fetch_error`; `missing-ticket` (rule `missing-ticket-critical` never applies here, since an empty Epic has no path) for an Epic with no children; `hygiene` for no AC and for estimated points.

- [ ] **Step 1: Write the failing tests** (all on the Task 6 fixture unless noted)

```python
def test_units_include_task_and_story_under_feature(self):   self.assertTrue({"FAKE-24", "FAKE-2"} <= set(g["units"]))
def test_epic_link_lifted(self):                 self.assertIn(["FAKE-11", "FAKE-21"], g["edges"])
def test_cycle_broken_at_lowest_rank(self):      self.assertEqual(g["removed_edges"], [["FAKE-22", "FAKE-21"]]); self.assertEqual(cats(g).count("cycle"), 1)
def test_empty_epic_finding(self):               self.assertIn(("missing-ticket", ["FAKE-30"]), pairs(g))
def test_cancelled_blocker(self):                self.assertIn(("external-risk", ["FAKE-26", "FAKE-27"]), pairs(g))
def test_done_is_external(self):                 self.assertEqual(g["external"]["FAKE-17"]["reason"], "done")
def test_out_of_tree_active_blocker(self):       self.assertEqual(g["external"]["OUT-5"]["reason"], "out-of-tree")
def test_missing_points_estimated(self):         self.assertTrue(g["units"]["FAKE-23"]["points_estimated"])
def test_zero_points_estimated(self):            # snapshot with points 0 -> points_estimated True
def test_no_ac_hygiene(self):                    self.assertIn(("hygiene", ["FAKE-25"]), pairs(g))
def test_topo_respects_edges_and_rank(self):     # every edge [a, b]: topo.index(a) < topo.index(b)
def test_critical_path(self):                    # expected ticket list and length written into the test from the fixture's points
def test_fetch_error_target(self):               # out-of-tree key with fetch_error "404" -> couldnt-verify finding, no exception
def test_zero_units(self):                       # Feature with one empty Epic -> nodes [], topo [], one missing-ticket finding
def test_subtask_self_edge_dropped(self):        # two Sub-tasks of FAKE-11 linked to each other -> no edge, no cycle
def test_refuses_bug_root(self):
def test_deterministic(self):                    # build twice -> identical JSON
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_graph.py' -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `build_graph.py`.**

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_graph.py' -v`
Expected: PASS (17 tests)

- [ ] **Step 5: Commit**

```bash
git add S/scripts/build_graph.py S/scripts/tests/test_graph.py
git commit -m "feat(skills): add ticket-tabletop dependency graph builder"
```

---

## M2: simulation

### Task 9: Catalog validation and merge

**Files:**

- Create: `S/scripts/validate_catalog.py`
- Test: `S/scripts/tests/test_catalog.py`

**Interfaces:**

- Consumes: Task 1 IO; `normalize_key`, `expand_template`, `load_kinds` (Task 6).
- Produces:
  - `verify_declaration(evidence: str, key: str, dev_root: Path) -> tuple[bool, str]`: evidence is `repo/path:line` relative to `dev_root`; the realpath must stay inside the realpath of `dev_root`; the line must exist; it must contain the key's name or its expanded template. Used again by `apply_result.py`.
  - `merge(runs: list[dict], snapshot: dict, kinds) -> tuple[dict, dict]` returning `(catalog, diff)`.
  - CLI `python3 validate_catalog.py <dir>` reads `catalog-runs/*.json`, writes `catalog.json` and `catalog-diff.json`, and adds declared entries to `state.json` `versions` with `source: declared-in-code` and `evidence: {"run": "setup", "seq": <ledger seq>}`. `dev_root` is `~/dev`.

Decisions:

- Entries merge by normalized key. IDs are `C-001`, `C-002`, ... assigned in sorted key order, so the same runs always give the same IDs. `seen_in_runs` lists the runs that had the key; `mentioned_by` is the union.
- Rejections (exit 2): unknown kind, malformed key, a `mentioned_by` key not in the snapshot, an entry with empty `mentioned_by`. Duplicates within one run are merged, not rejected.
- `catalog-diff.json`: `{"single_run": [catalog_id], "split_merge": [{"ticket", "kind", "run1": [key], "run2": [key]}]}`; a split or merge is any (ticket, kind) pair whose entry counts differ between run 1 and run 2.
- A declaration that fails `verify_declaration` is dropped from `versions` and noted in `catalog-diff.json` under `bad_declarations`.

- [ ] **Step 1: Write the failing tests**

```python
def test_ids_stable_and_sorted(self):           # merge twice -> same IDs; IDs follow sorted keys
def test_seen_in_runs(self):                    # key only in run 2 -> seen_in_runs [2], listed in single_run
def test_split_merge_flagged(self):             # run1 one role for FAKE-24, run2 two roles -> one split_merge row
def test_unknown_kind_rejected(self):
def test_unmentioned_entry_rejected(self):
def test_declaration_ok(self):                  self.assertTrue(verify_declaration("fake-infra/main.tf:7", NS_KEY, DEV)[0])
def test_declaration_symlink_escape(self):      self.assertFalse(verify_declaration("escape/hosts:1", NS_KEY, DEV)[0])
def test_declaration_line_lacks_name(self):     self.assertFalse(verify_declaration("fake-infra/main.tf:1", NS_KEY, DEV)[0])
def test_declaration_template_expanded(self):   # line holds "dev-fanflow-raw", key name "${env}-fanflow-raw" -> True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_catalog.py' -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `validate_catalog.py`.**

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_catalog.py' -v`
Expected: PASS (9 tests)

- [ ] **Step 5: Commit**

```bash
git add S/scripts/validate_catalog.py S/scripts/tests/test_catalog.py
git commit -m "feat(skills): add ticket-tabletop catalog validation"
```

### Task 10: Visibility rules and engineer brief

**Files:**

- Create: `S/scripts/world.py`
- Create: `S/scripts/make_brief.py`
- Test: `S/scripts/tests/test_world.py`

**Interfaces:**

- Consumes: `graph.json` (Task 8), `catalog.json` (Task 9), `baseline.json` (shape `{"entries": {catalog_id: {"result": "ok|not-found|denied|auth-expired|throttled|error|unmapped|untemplatable", "account": name}}}`, written by Task 16; tests use the fixture copy), `external.json` (Task 7).
- Produces (in `world.py`):
  - `ancestors(graph: dict, ticket: str) -> set[str]`: transitive blockers over `edges`, including external nodes.
  - `base_versions(state, baseline, external, kinds) -> dict[str, list[dict]]`: `real` versions from baseline `ok`; `declared-in-code` versions from `state["versions"]`, dropped for AWS-domain kinds whose baseline result is `not-found`; `external` versions from `external.json`, tagged with their producer ticket.
  - `visible(state, graph, base, ticket: str, catalog_id: str) -> list[dict]`: the frontier the ticket can use. Rules: sim versions from producers in `ancestors(ticket) | {ticket}`; `real` and qualifying `declared-in-code` always; `external` from a done producer always; `external` from an active out-of-tree producer only when that producer is a direct blocker of `ticket`. Frontier: if any visible sim versions exist, keep, per producer, its highest version, then drop any producer that is an ancestor of another remaining producer; otherwise return the base versions. More than one remaining entry means a collision.
  - `make_brief.py <dir> <KEY>` writes `runs/default/briefs/<KEY>.json`: `{brief_version: 1, ticket: {key, summary, description, ac, subtasks: [{key, summary, description}]}, catalog, visible: {catalog_id: [versions]}, kinds: [names], dod_checklist: ["access", "secrets provisioning", "runbook", "monitoring", "rollout", "data migration", "cross-team approval"], repo_hints: [paths from declared evidence], max_tool_calls: 25}`.

- [ ] **Step 1: Write the failing tests** (state built by applying fixture versions directly, no `apply_result` yet)

```python
def test_non_blocker_create_invisible(self):     self.assertEqual(visible(st, g, base, "FAKE-12", BUCKET_RAW), [])
def test_own_version_visible(self):              # FAKE-13 sees its own create
def test_newest_along_chain(self):               # FAKE-11 v1, then FAKE-16 (blocked by 11) modify v2 -> FAKE-16's own dependents see only v2
def test_non_blocker_modify_invisible(self):     # FAKE-16 sees FAKE-11 v1 only, not FAKE-15's v2
def test_unordered_modifiers_collide(self):      self.assertEqual(len(visible(st, g, base, "FAKE-26", ROLE)), 2)
def test_real_visible_everywhere(self):
def test_declared_not_deployed_dropped(self):    self.assertEqual(visible(st, g, base, "FAKE-2", SSM_ENDPOINT), [])
def test_done_external_visible(self):            self.assertTrue(visible(st, g, base, "FAKE-18", TOPIC))
def test_out_of_tree_only_to_linked(self):       # FAKE-11 (linked to OUT-5) sees the secret; FAKE-12 does not
def test_brief_shape(self):                      # make_brief writes brief_version 1, max_tool_calls 25, 7 checklist items
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_world.py' -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `world.py` and `make_brief.py`.**

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_world.py' -v`
Expected: PASS (10 tests)

- [ ] **Step 5: Commit**

```bash
git add S/scripts/world.py S/scripts/make_brief.py S/scripts/tests/test_world.py
git commit -m "feat(skills): add ticket-tabletop visibility rules and engineer brief"
```

### Task 11: Apply engineer results

**Files:**

- Create: `S/scripts/apply_result.py`
- Test: `S/scripts/tests/test_apply.py`

**Interfaces:**

- Consumes: `Ledger`, `atomic_write_json`, `make_finding` (Tasks 1, 6); `visible`, `base_versions` (Task 10); `verify_declaration` (Task 9).
- Produces: `apply(dir: Path, key: str, result: dict, dev_root: Path) -> str` (returns `apply_id`, or `"skipped"` when already applied) and CLI `python3 apply_result.py <dir> <KEY> <results.json>`.

What one apply commits to `state.json`, in a single `atomic_write_json`:

- `applied[KEY] = apply_id`, where `apply_id = f"apply-{KEY}-{uuid4().hex[:8]}"` (unique per attempt, so a re-run after a crash never reuses an uncommitted id).
- `versions[catalog_id]` gains a sim version for every `create` and `modify`; a `modify` stores the frontier's attrs merged with the action's attrs. A `create` of an entry with a `real` version also adds an `incorrect-step` finding.
- `exists`: passes `verify_declaration` adds a `declared-in-code` version; fails writes an `exists-rejected` ledger line and nothing else.
- `use` or `modify` of an entry with an empty frontier writes a `use-not-visible` ledger line and an implicit need. A frontier with more than one version appends to `collisions`: `{"ticket", "catalog_id", "producers": [..]}`.
- `needs[KEY]` = engineer needs plus implicit needs, each `{catalog_id | entry, required_attrs, reason, implicit: bool}`.
- `new_entries`: each `new_entry` gets the next `E-NNN` id with `{kind, key, description, ticket}`; actions and needs that cited it are rewritten to that id.
- `touches[KEY] = {"writes": [ids from create/modify], "uses": [ids from use]}`.
- `assumptions[KEY]`: one per unmet need, also a ledger `assume` line.
- `findings`: `ac-gap` per `unmet` or `unverifiable` AC (rule `gap-unverifiable` when any of the ticket's AC is unverifiable, else `gap`); `step-gap` / `incorrect-step` from `step_issues`. Subject is the ticket key plus `#<index>`. Each finding stores `"origin": "apply"`.
- `estimates[KEY]` = `estimate_points` when set.
- Every action gets one ledger line in `runs/default/ledger.jsonl` with the `apply_id`, `action`, `catalog_id`, `version`, and `result`. `sim_time` is filled later by `schedule.py`, not here.

`--sim-failed "<reason>"` replaces the results file: it records one `sim-failed` finding for the ticket, marks it applied, and commits, so the pass moves on.

Validation before any write (exit 2): JSON parses; `ticket == KEY`; `KEY` is a graph node; every `action` is one of the four; every `catalog_id` exists in `catalog.json` or the action has a `new_entry`; `new_entry.kind` is in `kinds.txt`; `exists` actions carry `evidence`; `ac_results[].status` is `met|unmet|unverifiable`.

- [ ] **Step 1: Write the failing tests**

```python
def test_apply_records_versions_and_touches(self):
def test_idempotent(self):                       # apply twice -> second returns "skipped", one version
def test_unknown_catalog_id_rejected(self):      # state.json bytes unchanged, ledger unchanged
def test_malformed_json_rejected(self):          # CLI on a truncated file -> exit 2
def test_create_real_is_incorrect_step(self):    # FAKE-14
def test_exists_escape_rejected(self):           # FAKE-23 -> two exists-rejected ledger lines, no declared version
def test_use_not_visible_implicit_need(self):    # FAKE-12 -> needs include implicit need for the raw bucket
def test_collision_recorded(self):               # FAKE-26 after FAKE-24 and FAKE-25 -> collisions has both producers
def test_new_entry_gets_e_id(self):
def test_crash_before_commit_then_resume(self):
    with mock.patch("apply_result.atomic_write_json", side_effect=OSError("boom")):
        self.assertRaises(OSError, apply, self.dir, "FAKE-11", R11, DEV)
    self.assertNotIn("FAKE-11", load_state(self.dir).get("applied", {}))
    aid = apply(self.dir, "FAKE-11", R11, DEV)
    committed = Ledger(self.ledger, "default").entries(set(load_state(self.dir)["applied"].values()))
    self.assertEqual(len([e for e in committed if e.get("ticket") == "FAKE-11" and e["action"] == "create"]), 1)
def test_crash_after_commit_is_noop_on_retry(self):  # commit succeeds, retry -> "skipped"
def test_sim_failed_flag(self):                # CLI --sim-failed "bad json twice" -> one sim-failed finding, ticket in applied
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_apply.py' -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `apply_result.py`.** Ledger lines are appended first, then state is committed; that order is what the crash tests pin.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_apply.py' -v`
Expected: PASS (12 tests)

- [ ] **Step 5: Commit**

```bash
git add S/scripts/apply_result.py S/scripts/tests/test_apply.py
git commit -m "feat(skills): add ticket-tabletop engineer result apply"
```

### Task 12: Reconcile

**Files:**

- Create: `S/scripts/reconcile.py`
- Test: `S/scripts/tests/test_reconcile.py`

**Interfaces:**

- Consumes: `state.json` (Task 11), `graph.json` (Task 8), world helpers (Task 10), `make_finding`, `fingerprint`, `severity_for` (Task 6).
- Produces:
  - `reconcile(dir: Path) -> dict` (script findings, `"origin": "reconcile"`) and writes `unmatched.json`: `{"new_entries": [...], "attr_mismatches": [{ticket, catalog_id, required, seen}], "ac_by_entry": {catalog_id: [{ticket, ac}]}}` (entries touched by two or more tickets, for the LLM cross-ticket AC check).
  - `finalize(dir: Path) -> list[dict]`: merges graph findings, apply findings, reconcile findings, and `state["llm"]["findings"]` (marked `matched_by: llm`); applies `llm.matches` (re-resolves needs that cited an `E-` id as the matched `C-` id, and those results are `matched_by: llm`); dedups and rolls up; sets severity; assigns `F-001...` in order (severity blocker, major, minor; then category; then fingerprint); writes `state["findings"]`.
  - CLI: `python3 reconcile.py <dir>` and `python3 reconcile.py <dir> --finalize`.

Need resolution, per ticket in topo order, per need:

1. Frontier satisfies the need when it is non-empty and every `required_attrs` key equals the frontier value. Done.
2. Required attrs present on the frontier but unequal: add to `attr_mismatches` (LLM judges), no script finding.
3. Some ticket outside `ancestors(needer) | {needer}` produced a version that satisfies the need (all required attrs equal): `missing-dependency`, tickets `[needer, producer]`, subject = artifact key, producer = that ticket. If several, one finding per producer. This covers the non-blocker modify case and the out-of-tree active blocker case.
4. No producer, no real, no qualifying declared, no external: `missing-ticket`, rule `missing-ticket-critical` when the needer is on `graph.critical_path`, else `missing-ticket`; subject = artifact key; producer None.
Also: one `declared-not-deployed` per declared AWS entry with baseline `not-found`; one `couldnt-verify` (rule `declared-not-verified`) per qualifying non-AWS declared entry that a need relied on; one `couldnt-verify` per baseline result in `denied|auth-expired|throttled|error|unmapped|untemplatable`; one `collision-risk` per `state["collisions"]` row.

Dedup and roll-up: findings with the same fingerprint merge; the first ticket list stays as `tickets`, every other needer joins `affected`, and evidence lists concatenate.

- [ ] **Step 1: Write the failing tests** (fixture: run `build_graph`, `validate_catalog`, then `apply` every fixture result in topo order, then reconcile)

```python
def test_planted_findings_found(self):
    found = {(f["category"], tuple(f["tickets"])) for f in finalize(self.dir)}
    for exp in EXPECTED: self.assertIn((exp["category"], tuple(exp["tickets"])), found, exp["gap"])
def test_order_independent(self):               # apply fixture results in reverse topo order -> same finalize output minus evidence seqs
def test_done_output_no_finding(self):          # no finding mentions FAKE-18 with category missing-*
def test_rollup(self):                          # two needers of the same missing artifact -> one finding, affected has the second
def test_critical_path_severity(self):          # missing-ticket on a critical-path needer -> blocker
def test_llm_match_resolves_new_entry(self):    # state.llm.matches maps E-001 to C-00x produced by a non-blocker -> missing-dependency with matched_by llm
def test_ids_assigned_in_order(self):           # F-001 is a blocker
def test_finalize_idempotent(self):             # finalize twice -> identical findings
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_reconcile.py' -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `reconcile.py`.**

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_reconcile.py' -v`
Expected: PASS (8 tests)

- [ ] **Step 5: Commit**

```bash
git add S/scripts/reconcile.py S/scripts/tests/test_reconcile.py
git commit -m "feat(skills): add ticket-tabletop reconcile and finding dedup"
```

### Task 13: tabletop-engineer agent

**Files:**

- Modify: `S/agents/tabletop-engineer.md` (replaces the M0 stub)
- Test: `S/scripts/tests/test_agent_def.py`

**Interfaces:**

- Consumes: the brief file shape (Task 10); the result schema validated by Task 11.
- Produces: the agent definition. Frontmatter: `name: tabletop-engineer`, a `description` saying it simulates one Jira ticket for ticket-tabletop and never changes anything real, `tools: Read, Grep, Glob`, `model: sonnet`, `color: cyan`, plus `maxTurns: 25` only if M0 recorded that it's supported. The body is the frozen brief, `brief_version: 1`.

Body content (the builder writes the prose, ELI18):

- You are a competent FES Platform engineer doing a tabletop exercise. Nothing is real. Never claim to have changed anything.
- Read the brief file whose path is in your prompt. Use only catalog IDs from it; for anything not in the catalog, use `new_entry` with a kind from `kinds`.
- Plan the ticket (fold in Sub-tasks as steps). For each step, record actions: `create`, `modify`, `use`, or `exists`. `exists` needs `repo/path:line` evidence you actually read under `~/dev/`.
- If something you need isn't in your visible set, don't pretend it is: add it to `needs` (with `required_attrs` when the AC depends on a setting) and carry on as if it existed.
- Walk the definition-of-done checklist; anything implied but not covered becomes a `process` need.
- Check every AC item: `met`, `unmet`, or `unverifiable`, with evidence.
- Fill `estimate_points` only when the ticket has no points.
- Stop after 25 tool calls. Reply with exactly one JSON object in the result schema and nothing else.
- The schema block from the spec, verbatim.

- [ ] **Step 1: Write the failing test**

```python
def test_frontmatter(self):
    fm = parse_frontmatter(AGENT.read_text())
    self.assertEqual(fm["tools"], "Read, Grep, Glob"); self.assertEqual(fm["model"], "sonnet")
def test_brief_version_and_schema(self):
    body = AGENT.read_text(); self.assertIn("brief_version: 1", body); self.assertIn('"estimate_points"', body)
def test_no_em_dash(self):
    self.assertNotIn("\u2014", AGENT.read_text())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_agent_def.py' -v`
Expected: FAIL (stub lacks `brief_version`)

- [ ] **Step 3: Write the agent definition.**

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_agent_def.py' -v`
Expected: PASS (3 tests)

- [ ] **Step 5: Commit**

```bash
git add S/agents/tabletop-engineer.md S/scripts/tests/test_agent_def.py
git commit -m "feat(skills): add tabletop-engineer simulation agent"
```

---

## M3: report

### Task 14: Engineer-count schedule

**Files:**

- Create: `S/scripts/schedule.py`
- Test: `S/scripts/tests/test_schedule.py`

**Interfaces:**

- Consumes: `graph.json` (Task 8), `state.json` `touches`, `estimates`, `findings` (Tasks 11, 12).
- Produces: `schedule(graph, state, max_n: int = 8, with_proposed: bool = False) -> dict` and CLI `python3 schedule.py <dir> [--max 8] [--with-proposed-links]` writing `schedule-current.json` or `schedule-proposed.json`:

```json
{"basis": "points|estimated-points", "added_links": [["FAKE-13", "FAKE-12"]], "skipped_links": [],
 "rows": [{"n": 1, "makespan": 34, "idle": 0, "utilization": 1.0, "critical_path": 21,
           "collisions": [{"a": "FAKE-24", "b": "FAKE-25", "catalog_id": "C-007"}],
           "intervals": {"FAKE-11": [0, 3]}}],
 "recommended": 2}
```

Decisions:

- Duration: graph points when not estimated; else `state.estimates[KEY]`; else the graph's estimated value. Any estimated duration sets `basis: estimated-points`.
- Proposed links: `missing-dependency` findings with `matched_by: script` whose two tickets are both graph nodes, as `[producer, needer]`. A link that would create a cycle goes to `skipped_links`.
- Priority: bottom level (duration plus the longest successor chain), higher first; ties by rank, then key. Event-driven simulation: at each time, idle engineers take the highest-priority ready tickets; time advances to the next finish. External nodes are ready at time 0 and take no engineer.
- N range: 1 up to the widest level (nodes grouped by longest edge-count path from a source), capped at `max_n`. Zero nodes gives `rows: []`, `recommended: 0`.
- Idle = `n * makespan - sum(durations)`; utilization = `sum(durations) / (n * makespan)`.
- Collision: intervals overlap (`s_a < e_b and s_b < e_a`) and the pair shares a catalog id that at least one of them writes.
- Recommended: smallest N where row N+1's makespan is at least 0.9 times row N's; the last row if none qualifies.
- Ledgers are append-only, so `sim_time` is not back-filled. `schedule-current.json` carries `sim_times` (each ticket's N=1 start) and the report joins them onto ledger rows.

- [ ] **Step 1: Write the failing tests**

```python
def test_chain_never_parallel(self):            # A->B->C, 3 pts each -> rows for n=1 only (width 1), makespan 9
def test_two_independent(self):                 # A, B 5 pts -> n=1 makespan 10, n=2 makespan 5, recommended 2
def test_recommend_threshold(self):             # makespans 10, 9.5 -> recommended 1
def test_use_only_overlap_not_collision(self):  # both only use C-001 -> no collision at n=2
def test_write_overlap_collision(self):         # one writes C-001 -> collision at n=2
def test_estimated_basis(self):                 # a node with points None -> basis estimated-points
def test_proposed_links_added(self):            # fixture -> added_links contains ["FAKE-13", "FAKE-12"]
def test_proposed_cycle_skipped(self):
def test_zero_nodes(self):                      self.assertEqual(schedule(EMPTY_G, {})["recommended"], 0)
def test_max_cap(self):                         # 20 independent nodes, max 8 -> 8 rows
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_schedule.py' -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `schedule.py`.**

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_schedule.py' -v`
Expected: PASS (10 tests)

- [ ] **Step 5: Commit**

```bash
git add S/scripts/schedule.py S/scripts/tests/test_schedule.py
git commit -m "feat(skills): add ticket-tabletop engineer count schedule"
```

### Task 15: Report template and renderer

**Files:**

- Create: `S/templates/report.md`
- Create: `S/scripts/render_report.py`
- Create: `S/scripts/tests/fixtures/feature/expected-report.md` (golden file, generated once, then reviewed by hand)
- Test: `S/scripts/tests/test_render.py`

**Interfaces:**

- Consumes: `snapshot.json`, `graph.json`, `state.json`, `schedule-current.json`, `schedule-proposed.json`, `catalog-diff.json`, `.control/accounts.json`, `.control/audit.jsonl`, `.control/guard-audit.jsonl`, `setup-ledger.jsonl`, `runs/default/ledger.jsonl`, `<base>/<KEY>-dismissed.yml`.
- Produces: `render(dir: Path, base: Path) -> str` and CLI `python3 render_report.py <dir> [--mark-complete]` writing `report.md` and, when the merged audit exceeds 200 lines, `audit-merged.jsonl`. `--mark-complete` only sets `state.json` `status: complete` and requires `report.md` to exist.

Decisions:

- `templates/report.md` holds the 12 section headings from the spec, static wording, and `string.Template` placeholders: `$header`, `$summary`, `$jira_actions`, `$missing_tickets`, `$missing_dependencies`, `$gaps`, `$incorrect`, `$engineer_count`, `$could_not_verify`, `$assumptions`, `$dismissed`, `$audit`. Use `substitute` (not `safe_substitute`) so a missing section fails loudly.
- The header contains the literal line `Audit: pending verification`, which `verify_audit.py --stamp` rewrites.
- Section mapping: missing tickets = `missing-ticket`; missing dependencies = `missing-dependency` and `collision-risk`; gaps = `ac-gap`, `step-gap`; incorrect = `incorrect-ac`, `incorrect-step`, `declared-not-deployed`; could not verify = `couldnt-verify`, `external-risk`, `sim-failed`; `cycle` and `hygiene` render in the summary's graph block.
- Each finding renders as a `###` heading `F-007 (major) missing-dependency`, then lines for tickets, affected, detail, evidence (`default#14`), matched by, draft fix.
- Dismissed file format: lines `- <fingerprint>`; other lines ignored. Dismissed findings render inside `<details>` in section 11 and are excluded from counts.
- The date in the header comes from `snapshot.fetched_at`, never the clock, so renders are reproducible.
- Merged audit: rows from all four logs as `ts | source | seq | actor/tool | action | result | note`, sorted by `(ts, source, seq)`.

- [ ] **Step 1: Write the failing tests**

```python
def test_golden_fixture_report(self):    # full fixture pipeline -> render == expected-report.md
def test_all_sections_present(self):     # 12 headings in order
def test_pending_audit_line(self):       self.assertIn("Audit: pending verification", out)
def test_sparse_banner(self):            # link_sparse True -> banner line first after the title
def test_dismissed_collapsed(self):      # one fingerprint in dismissed.yml -> inside <details>, counts drop by one
def test_large_audit_summarized(self):   # 250 ledger lines -> counts table, audit-merged.jsonl exists
def test_zero_units_renders(self):       # empty-Epic-only snapshot -> renders, engineer table says "no units to schedule"
def test_no_em_dash_in_output(self):
def test_mark_complete(self):             # after render, --mark-complete -> status complete; without report.md -> exit 2
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_render.py' -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement the template and renderer.** Generate `expected-report.md` from the fixture, read it end to end, fix anything wrong in the renderer (not the golden file), then commit the golden file.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_render.py' -v`
Expected: PASS (9 tests)

- [ ] **Step 5: Commit**

```bash
git add S/templates/report.md S/scripts/render_report.py S/scripts/tests/test_render.py S/scripts/tests/fixtures/feature/expected-report.md
git commit -m "feat(skills): add ticket-tabletop report template and renderer"
```

---

## M4: AWS

### Task 16: Read-only AWS wrapper and baseline

**Files:**

- Create: `S/aws-allowlist.txt`
- Create: `S/scripts/aws_readonly.py`
- Create: `S/scripts/build_baseline.py`
- Test: `S/scripts/tests/test_aws.py`

**Interfaces:**

- Consumes: Task 1 IO; `load_kinds`, `expand_template` (Task 6); `catalog.json` (Task 9); `.control/accounts.json` (Task 4).
- Produces:
  - `load_allowlist(skill) -> dict[tuple[str, str], Entry]`; `Entry(service, operation, cli, params: list[str])`.
  - `parse_params(args: list[str], allowed: list[str]) -> dict[str, str]`: accepts `--p v` and `--p=v`; rejects unknown params, repeated params, empty values, values starting with `file://` or `fileb://`, and values starting with `-`.
  - `classify(returncode: int, stderr: str, timed_out: bool) -> str`: `ok` on 0; `not-found` for `NoSuchBucket|NotFound|NoSuchEntity|ResourceNotFoundException|DBInstanceNotFound|\(404\)`; `denied` for `AccessDenied|UnauthorizedOperation|\(403\)`; `auth-expired` for `ExpiredToken|Token has expired|SSO session|Unable to locate credentials|InvalidClientTokenId`; `throttled` for `Throttling|TooManyRequests|Rate exceeded`; else `error`. Timeout is `error`.
  - `call(dir: Path, account: str, service: str, operation: str, args: list[str], region: str) -> dict` returning `{"result", "data"}`; CLI `python3 aws_readonly.py <dir> --account <name> --region <region> <service> <Operation> [--param value ...]` prints that JSON.
  - `build_baseline.py <dir>` writes `baseline.json` (shape in Task 10) by calling `call` once per AWS-domain catalog entry with a `lookup`; entries whose account isn't in `accounts.json` get `unmapped`; entries whose name won't expand get `untemplatable`; AWS-domain kinds with lookup `-` are skipped.

Decisions:

- `aws-allowlist.txt` format: `service<TAB>Operation<TAB>cli-subcommand<TAB>comma-separated params`. Rows: `s3api HeadBucket head-bucket bucket`, `s3api GetBucketLocation get-bucket-location bucket`, `iam GetRole get-role role-name`, `kms DescribeKey describe-key key-id`, `ec2 DescribeVpcs describe-vpcs filters`, `eks DescribeCluster describe-cluster name`, `rds DescribeDBInstances describe-db-instances db-instance-identifier`, `secretsmanager DescribeSecret describe-secret secret-id`, `ssm DescribeParameters describe-parameters parameter-filters`, `route53 ListResourceRecordSets list-resource-record-sets hosted-zone-id`, `kafka DescribeClusterV2 describe-cluster-v2 cluster-arn`, `sts GetCallerIdentity get-caller-identity` (no params). Every row gets a one-line `#` comment above it saying why it exposes no data or secrets.
- Command: `[aws, service, cli, --<p>, <v> ..., --region, R, --output, json, --no-cli-pager]` run with `subprocess.run(env=..., timeout=30, capture_output=True)`. `env` is exactly `{"PATH": "/usr/bin:/bin:" + dirname(which("aws")), "HOME": str(Path.home()), "AWS_PROFILE": <pinned profile>}`. Region must match `^[a-z]{2}(-gov)?-[a-z]+-[0-9]$`.
- `--account` must be a key in `accounts.json`; there is no profile argument.
- Every call, allowed or rejected, appends a `setup-ledger.jsonl` line: `actor: aws_readonly`, `action: aws-call|aws-rejected`, `result`, `note: "<service> <Operation> <account> <region>"`. Param values aren't logged beyond the resource name.
- `data` is the parsed stdout JSON on `ok`, else `null`. The wrapper never prints stderr verbatim to the session; it prints the classification only.

- [ ] **Step 1: Write the failing tests** (stub `aws` script on a temp PATH; it writes `argv` and `env` as JSON to a file named by the env var the test sets in the stub's own source, and exits with a code and stderr chosen per test)

```python
def test_allowed_call_ok(self):                # HeadBucket bucket=x -> result ok, stub argv == [..., "s3api", "head-bucket", "--bucket", "x", "--region", "us-east-1", "--output", "json", "--no-cli-pager"]
def test_unlisted_operation_rejected(self):    # lambda GetFunction -> TabletopError, stub never ran, ledger aws-rejected
def test_unlisted_param_rejected_both_forms(self):
    for args in (["--bucket", "x", "--cli-input-json", "{}"], ["--bucket", "x", "--cli-input-json={}"]):
        self.assertRaises(TabletopError, call, self.dir, "dev", "s3api", "HeadBucket", args, "us-east-1")
def test_file_url_rejected(self):              # --bucket=file:///etc/passwd and --bucket fileb://x
def test_profile_flag_rejected(self):          # --profile x and --profile=x
def test_env_scrubbed(self):                   # os.environ has AWS_ENDPOINT_URL and AWS_CONFIG_FILE -> stub env keys == {"PATH", "HOME", "AWS_PROFILE"}
def test_unpinned_account_rejected(self):      # --account prod not in accounts.json
def test_classify(self):
    cases = {(254, "An error occurred (404) when calling HeadBucket"): "not-found", (254, "AccessDenied"): "denied",
             (255, "Error when retrieving token from sso: Token has expired"): "auth-expired", (254, "ThrottlingException"): "throttled", (1, "weird"): "error"}
    for (rc, err), want in cases.items(): self.assertEqual(classify(rc, err, False), want)
def test_timeout_is_error(self):               self.assertEqual(classify(0, "", True), "error")
def test_ledger_line_per_call(self):           # 1 ok + 1 rejected -> 2 lines, actions aws-call and aws-rejected
def test_baseline_unmapped_and_untemplatable(self):  # fixture catalog, accounts {dev} only -> prod entry unmapped, ${team} entry untemplatable
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest discover -s scripts/tests -p 'test_aws.py' -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement the allowlist, `aws_readonly.py`, and `build_baseline.py`.**

- [ ] **Step 4: Run the whole suite**

Run: `python3 -m unittest discover -s scripts/tests -v`
Expected: all tests PASS

- [ ] **Step 5: Commit**

```bash
git add S/aws-allowlist.txt S/scripts/aws_readonly.py S/scripts/build_baseline.py S/scripts/tests/test_aws.py
git commit -m "feat(skills): add ticket-tabletop read-only aws wrapper and baseline"
```

---

## Orchestrator and acceptance

### Task 17: SKILL.md orchestrator and alias

**Files:**

- Modify: `S/skills/ticket-tabletop/SKILL.md` (replace the M0 stub)
- Modify: `stow-packages/zsh/.config/zsh/aliases.zsh` (append the alias)
- Modify: `S/README.md` (usage section)

**Interfaces:**

- Consumes: every script CLI above; Atlassian tools `mcp__plugin_fbg-core_atlassian__searchJiraIssuesUsingJql` and `mcp__plugin_fbg-core_atlassian__getJiraIssue` (both take `cloudId` `betfanatics.atlassian.net`), and the field-metadata tool recorded at M0.
- Produces: the `/ticket-tabletop:ticket-tabletop <KEY> --dir <dir> [--project <name>] [--snapshot <file>]` skill.

- [ ] **Step 1: Invoke `superpowers:writing-skills`** and follow it, including its baseline test (a session on the fixture snapshot without the skill) before writing.
- [ ] **Step 2: Write `SKILL.md`.** Frontmatter `name: ticket-tabletop`, a `description` that says it runs only inside the session `tabletop` starts and refuses otherwise. The body is the spec's 13 orchestrator steps, each naming the exact command, for example `python3 <skill>/scripts/build_graph.py <dir>`. Required content:
  - First step: if `<dir>/.control/tabletop-settings.json` doesn't exist, stop with "run this through the tabletop launcher".
  - LLM output always goes to `<dir>/tmp/<name>.json` via Write, then `ingest_llm.py`. Never Write `state.json`, `catalog.json`, `graph.json`, or ledgers.
  - Snapshot: JQL `parent = <KEY> ORDER BY Rank ASC` with full pagination; fallback `"Parent Link" = <KEY>` then issue links; record `method`. Fetch every out-of-tree link target once; on error set `fetch_error`. Resolve points and rank field IDs by name from the field-metadata tool into `field_ids`.
  - Catalog: one pass per Epic (plus one for direct Feature children), run twice, reading repos under `~/dev/` named in the tickets; ingest each as `catalog-run`; run `validate_catalog.py`; if `catalog-diff.json` has `split_merge` rows, ask the user (proceed or stop) with AskUserQuestion.
  - Default pass: per topo ticket, `make_brief.py`, then `Agent(ticket-tabletop:tabletop-engineer)` with the brief path; Write its JSON to `runs/default/results/<KEY>.json`; `apply_result.py`. On exit 2, retry the engineer once with the error; on a second failure run `apply_result.py <dir> <KEY> --sim-failed "<reason>"`.
  - Reconcile, LLM pass over `unmatched.json`, ingest `llm-findings`, `reconcile.py --finalize`, `schedule.py` twice, draft fixes ingest, `render_report.py`.
  - With `--project`, append a dated entry to the project's `log.md` (report path, headline counts).
  - Cost check before the default pass: print unit count and the estimated token cost (per-engineer estimate calibrated on the fixture run, recorded in `README.md`); above 40 units, ask before simulating.
  - Last: `render_report.py <dir> --mark-complete`, then print the report path and headline counts.
- [ ] **Step 3: Append the alias** `alias tabletop="$HOME/.dotfiles/tools/ticket-tabletop/bin/tabletop"` to `aliases.zsh`, then run `zsh -ic 'type tabletop'` and confirm it prints the alias.
- [ ] **Step 4: Skill behavior test.** Run `tabletop FAKE-1 --snapshot S/scripts/tests/fixtures/feature/snapshot.json` (no `--accounts`). Expected: the session finishes, `report.md` exists, launcher prints `audit: PASS`, and every row of `expected-findings.json` appears in the report. Record the baseline-vs-skill comparison in `README.md`.
- [ ] **Step 5: Run the whole suite and shellcheck**

Run: `python3 -m unittest discover -s scripts/tests -v && shellcheck -S style bin/tabletop`
Expected: all PASS, shellcheck silent

- [ ] **Step 6: Commit**

```bash
git add S/skills/ticket-tabletop/SKILL.md S/README.md S/scripts stow-packages/zsh/.config/zsh/aliases.zsh
git commit -m "feat(skills): add ticket-tabletop orchestrator skill and alias"
```

### Task 18: Variance, ablation, and FESFEAT-1418 acceptance

**Files:**

- Create: `S/scripts/tests/compare_runs.py` (dev helper, not a session script)
- Modify: `S/README.md` (acceptance results)

**Interfaces:**

- Consumes: finished tabletop directories.
- Produces: `compare_runs.py <expected-findings.json> <dir> [<dir> ...]` prints, per expected gap, how many runs found it (matched on category and ticket set), and exits 1 if any gap is found in fewer than 2 runs.

- [ ] **Step 1: Variance.** Run the fixture three times (each run makes its own `-HHMM` dir). Run `python3 scripts/tests/compare_runs.py scripts/tests/fixtures/feature/expected-findings.json <dir1> <dir2> <dir3>`. Expected: exit 0. Save the output and the catalog diffs between runs into `README.md`.
- [ ] **Step 2: Real snapshot, no simulation yet.** Ask the user for the AWS profile name(s) to use, then run `tabletop FESFEAT-1418 --accounts dev=<profile>`. Copy its `snapshot.json` aside.
- [ ] **Step 3: Ablation.** From the copied snapshot, pick two `Blocks` links and one ticket meeting the spec's preconditions (check them against the first run's `state.json`: the downstream ticket used something the upstream produced; the deleted ticket's outputs are not `real`, `declared-in-code`, or `external`). Show the picks to the user before running. Delete them, run with `--snapshot`, and confirm all three come back as findings. If fewer than two links qualify, say so and use what exists.
- [ ] **Step 4: Acceptance checks on the real run.** Confirm and quote: `verify_audit.py` prints `audit: PASS` with `mutations_allowed: 0`; every finding has evidence; at least 5 findings outside `hygiene`. Hand the major and blocker findings to the user for review; they reject 20% or fewer. Rejections go to `<base>/FESFEAT-1418-dismissed.yml`.
- [ ] **Step 5: Commit**

```bash
git add S/scripts/tests/compare_runs.py S/README.md
git commit -m "test(skills): record ticket-tabletop variance and acceptance results"
```

After this task: run the `feature-dev:code-reviewer` agent on the branch, address high-confidence findings, open the PR, and run `pr-gate`.
