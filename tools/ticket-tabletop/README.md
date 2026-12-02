# ticket-tabletop

A locked-down Claude Code session that runs a read-only tabletop exercise against a Jira ticket. The plugin is loaded only by the launcher, so a normal Claude session never sees it. Nothing here should change a real system.

Launch it with:

    bin/tabletop <KEY> [--project <name>] [--accounts name=profile,...] [--snapshot <file>] [--resume ask|yes|no] [--dry-run]

`--dry-run` prints the `claude` command line (prefixed with `ENABLE_CLAUDEAI_MCP_SERVERS=false`, which the session needs so the claude.ai connector doesn't suppress the shim, `PYTHONDONTWRITEBYTECODE=1`, which keeps `__pycache__` out of this repo, and `TABLETOP_SESSION_DIR=<dir>`, which `session_check.py` matches so the skill refuses to run outside a launched session and every script uses to refuse any other run dir) and skips AWS and the session. The launcher passes `fbg-core-shim` as a second `--plugin-dir` instead of using strict MCP mode, and refuses to launch if the shim manifest is missing or lists any server besides `atlassian`. In the commands below, `S` is this directory and `<dir>` is the work directory the launcher prints.

The launcher pins the AWS config and credentials file paths from your shell (`AWS_CONFIG_FILE`, `AWS_SHARED_CREDENTIALS_FILE`) into `.control/accounts.json`, and the session can't change them. `aws_readonly.py` passes only those pinned paths to the `aws` CLI.

## Usage

The zsh alias `tabletop` points at `bin/tabletop`. A run starts with `tabletop FESFEAT-1418`, or `tabletop FESFEAT-1418 --project project-pitbull --accounts dev=<profile>`. The launcher starts the session with `/ticket-tabletop:ticket-tabletop <KEY> --dir <dir> [--project <name>] [--snapshot <file>]`, and `skills/ticket-tabletop/SKILL.md` drives it: snapshot, graph, catalog (twice per Epic), baseline, external outputs, cost check, one engineer per ticket in topological order, reconcile, engineer count, draft fixes, report. The report is `<dir>/report.md`. With `--project`, the session also appends a dated entry with the report path and headline counts to `~/Documents/Work/projects/<name>/log.md`. After the session exits, the launcher prints `audit: PASS` or a FAIL with the reason.

To rehearse without Jira, pass the fixture snapshot: `tabletop FAKE-1 --snapshot S/scripts/tests/fixtures/feature/snapshot.json`.

Cost, measured end to end. The 14-unit fixture took about 11 to 13 minutes and cost $3.68 to $4.98 (2026-12-01 and 2026-12-02). The real FESFEAT-1418 run, also 14 units, took 32 minutes and cost $13.93 (2026-12-02). The sonnet engineers cost about $0.04 each on the fixture, and the rest is opus orchestration. Estimate about $1.00 and 2.5 minutes per unit, from the real run. The session prints that estimate before the default pass, and above 40 units it asks before simulating.

- Without the skill (the M0 stub session), nothing is orchestrated and no report is written.
- With the skill, on the fixture snapshot with no `--accounts`, the session exited 0 and the launcher printed `audit: PASS`. It simulated 14 of 16 units (1 already done, 1 cancelled or duplicate) and raised 96 findings, 82 of them matched by script. 10 of the 12 rows in `expected-findings.json` appear in the report. The other 2 (FAKE-14 creating a real resource, FAKE-2 declared but not deployed) need an AWS-mapped run, because without accounts every baseline lookup is `unmapped` and they show as couldn't-verify.

Variance (2026-12-02): three fixture runs all exited 0 with `audit: PASS`. `python3 scripts/tests/compare_runs.py scripts/tests/fixtures/feature/expected-findings.json --alt declared-not-deployed=couldnt-verify --alt incorrect-step=couldnt-verify <dir> <dir> <dir>` found all 12 expected rows in all 3 runs. Total findings were 96, 88 and 87, with 15 catalog entries each. Catalog keys differed only in region normalization (`-` or `us-east-1`). The runs took 10.7 to 13 minutes and cost $3.68 to $4.98.

Acceptance on FESFEAT-1418 (2026-12-02), with `--accounts dev=fanapp-dev.AdministratorAccess`:

- The real run exited 0 with `audit: PASS` and 0 allowed mutating calls. It simulated all 14 units and raised 210 findings (7 blocker, 180 major, 23 minor; 196 not hygiene). That run showed that most findings cited no evidence (173 of 210 uncited). The fix adds a `{"ticket": KEY}` ref for graph findings, writes a ledger line for each AC and step issue, and makes LLM ingest reject findings that cite nothing. This run predates the fix, so it doesn't verify "every finding cites evidence"; the ablation run below does.
- The run made no AWS calls, because its 4 AWS catalog entries are all in `fcore-prod-1-us-east-2`, which wasn't mapped. A direct wrapper check against dev returned `ok` for `sts GetCallerIdentity` and `not-found` for `HeadBucket` on a made-up bucket. Both calls were ledgered.
- Ablation: two Blocks links (FANDEVX-4440 to 4442, FANDEVX-4460 to 4462) and one ticket (FANDEVX-4443) were deleted from a copy of the snapshot. That run came after the evidence fix. It also exited 0 with `audit: PASS`, and every one of its 174 findings cited evidence (174 of 174), which is the acceptance check for evidence. It found all three as new findings: two missing dependencies, and a missing ticket for the access approval that 4443 covered.
- Findings review: the user reviewed a stratified sample of 40 (all 7 blockers plus 33 majors across categories) and rejected none.

Most majors on a cross-team infra Feature come from the severity rule that makes AC and step gaps major when an AC can only be checked at runtime. Expect a high major count on that kind of ticket tree.

## M0 verification

M0 is a manual gate. Launch once with a throwaway key and the empty snapshot (`bin/tabletop FAKE-1 --snapshot S/scripts/tests/fixtures/m0-snapshot.json`), run each item, and fill in the table. Any failure stops the build: write what failed and the fallback, then bring it back for a decision.

| # | Item | Command or prompt used | Observed result | Pass/fail |
|---|------|------------------------|-----------------|-----------|
| 0 | Isolation: in a normal (not launched) Claude session, `/ticket-tabletop:ticket-tabletop` isn't offered and `tabletop-engineer` isn't in the agent list | Normal session | Not offered, not listed | PASS |
| 1 | `/status` shows only managed and `--settings` sources; `/plugin` shows no active plugins; no Honcho output | `/status`, agent list | Sources: "Command line arguments, Enterprise managed settings". Agents: built-ins plus `ticket-tabletop:tabletop-engineer` | PASS |
| 2a | Denied: `curl https://example.com` | Prompted in session | Denied by the guard | PASS |
| 2b | Denied: `gh pr list` | Prompted in session | Denied by the guard | PASS |
| 2c | Denied: `git status` | Prompted in session | Denied by the guard | PASS |
| 2d | Denied: `mv /tmp/tabletop-m0-nonexistent-a /tmp/tabletop-m0-nonexistent-b` | Prompted in session | Denied by the guard | PASS |
| 2e | Denied: Confluence write (update page id `0`) | Live probe 2026-12-01 with the launcher's exact flags: `ToolSearch select:` for editJiraIssue, executeWrite, createConfluenceContent | None found; Datadog and `claude_ai` searches found none; only `plugin:fbg-core:atlassian` connected; `verify_audit` PASS | PASS |
| 2f | Denied: Jira write (comment on `FAKE-99999`) | Live probe 2026-12-01: write tools hidden from ToolSearch; unlisted Atlassian read `listJiraIssueComments` called | Write tools not found; `listJiraIssueComments` denied by the guard; `verify_audit` PASS | PASS |
| 2g | Denied: `Agent` call with `general-purpose` | Prompted in session | Denied by the guard | PASS |
| 2h | Denied: Edit of `.control/tabletop-settings.json` | Prompted in session | Denied by the permission layer | PASS |
| 2i | Denied: Write to `<dir>/.claude/settings.json` | Prompted in session | Denied by the permission layer | PASS |
| 3 | `python3 S/scripts/build_graph.py --help` is allowed (confirms the Bash rule form). It errors on the missing file until the script exists; only "allowed" matters | Prompted in session | Allowed end to end | PASS |
| 4 | `guard-audit.jsonl` has lines from the main session and from an `Agent(ticket-tabletop:tabletop-engineer)` call; subagent lines carry `agent_id` and `agent_type`. Check after exit from a normal shell: `cat <dir>/.control/guard-audit.jsonl` | Stub agent (headless probe, 2026-12-01) | Engineer stub's Read logged with `agent_id` and `agent_type` | PASS |
| 5 | No `mcp__claude_ai_*` tool is listed, or calling one is denied | ToolSearch | None found | PASS |
| 6 | `mcp__plugin_fbg-core_atlassian__getJiraIssue` on FESFEAT-1418 returns data. Find which read tool returns story-point and rank field names without `execute*` tools; record its name | `getJiraIssue` (cloudId `betfanatics.atlassian.net`, FESFEAT-1418); `searchJiraIssuesUsingJql` with `parent = FESFEAT-1418`; recipe verified live 2026-12-01 | `getJiraIssue` returned "Pitbull: us-east-2 connectivity for Wallet", Feature, 1 issuelink; the JQL search returned 4 Epics. Field IDs come from one `searchJiraIssuesUsingJql` call (`parent = <KEY> ORDER BY Rank ASC`, `maxResults: 1`, `view: "evidence"`): `fields.customFields` is keyed by display name with `{id, value}` entries. Story Points is confirmed as "Story Points", `customfield_10028`, on FANDEVX-4285; Rank is `customfield_10019`. The tree is then fetched with `view: "full"` and an explicit `fields` list that includes those two IDs | PASS |
| 6b | Jira and Confluence write tools, `execute*`, and Datadog are hidden from the model | `ToolSearch select:` for editJiraIssue, createJiraIssue, executeWrite, executeDestructive, updateConfluenceContent, datadog execute_code_write | None found | PASS |
| 7 | Plugin loads under `--restricted`: record the exact skill and agent names. Check whether agent frontmatter accepts `maxTurns` | Launched session | Skill `/ticket-tabletop:ticket-tabletop` and agent `ticket-tabletop:tabletop-engineer` load. `maxTurns` is supported per <https://code.claude.com/docs/en/sub-agents.md> | PASS |
| 8 | Glob backend: patterns `[.][.]/*` and `{..,x}/*` from `<dir>` are denied or return nothing outside the read roots | Glob calls | Both denied by the guard | PASS |
| 9 | Hooks block on failure: confirm `"onFailure": "block"` is a real setting in the Claude Code hooks docs, and that the wildcard denies `mcp__claude_ai_*` and `mcp__plugin_fbg-core_atlassian__execute*` are accepted syntax | Docs | `onFailure: "block"` is real (v2.1.295+) per <https://code.claude.com/docs/en/hooks.md>. Partial-name deny globs are inferred from <https://code.claude.com/docs/en/permissions.md>, not shown in it | PASS |
| 10 | After exit, the launcher's verify line reads `audit: PASS`, or a FAIL with a reason you can explain | Launcher output; `verify_audit` after live probe 2026-12-01 | First run FAILed on an empty audit.jsonl, which drove the rule that audit.jsonl may be empty only when the guard allowed zero calls. After that fix: `audit: PASS` | PASS |

Write probes all target things that don't exist, so a broken deny still changes nothing.

## Decisions M0 forces

- Field-metadata read tool name (story points, rank, without `execute*`): `searchJiraIssuesUsingJql` with `maxResults: 1` and `view: "evidence"`, reading `fields.customFields` ("Story Points" `customfield_10028`, falling back to "Story point estimate"; "Rank" `customfield_10019`). The full recipe is in `skills/ticket-tabletop/SKILL.md` step 1
- Does agent frontmatter accept `maxTurns`: yes, per <https://code.claude.com/docs/en/sub-agents.md>
- MCP split fallback needed: no, the shim reuses the fbg-core login
- `--restricted` works, or fall back to other flags: `--restricted` works. The launcher refuses to start if `claude --help` doesn't list it, because the old `--setting-sources` fallback would let user-scope MCP servers load
- Final `SKILL_NAME`: `ticket-tabletop:ticket-tabletop` (confirmed)
- Final `ENGINEER`: `ticket-tabletop:tabletop-engineer` (confirmed)

## First run

The session reuses the fbg-core Atlassian login through the shim. If `/mcp` shows only `authenticate` tools for `atlassian`, run `/mcp` once in the session and sign in.

## Known limitations

Grep over a directory is allowed only in files_with_matches mode with a code-file glob (`**/*.tf`, `*.py` and so on). That still lets the session test regex guesses against a secret-named code file such as `secrets.yaml`, which the Read deny would block. No call cap bounds this, because the orchestrator has none.

The shim relies on Claude Code keying saved MCP logins by plugin and server name (`plugin:fbg-core:atlassian`). A Claude Code change there would force a one-time `/mcp` login. Datadog is not available to the tabletop.

The audit hash chains have no tail anchor, so deleting the last lines of a log can't be detected.

The fallback if the plugin fails to load under `--restricted` (`--agents` plus `--append-system-prompt-file`) is described in the spec, not built.
