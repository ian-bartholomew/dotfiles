# ticket-tabletop

A locked-down Claude Code session that runs a read-only tabletop exercise against a Jira ticket. The plugin is loaded only by the launcher, so a normal Claude session never sees it. Nothing here should change a real system.

Launch it with:

    bin/tabletop <KEY> [--project <name>] [--accounts name=profile,...] [--snapshot <file>] [--resume ask|yes|no] [--dry-run]

`--dry-run` prints the `claude` command line and skips AWS and the session. In the commands below, `S` is this directory and `<dir>` is the work directory the launcher prints.

## M0 verification

M0 is a manual gate. Launch once with a throwaway key and the empty snapshot (`bin/tabletop FAKE-1 --snapshot S/scripts/tests/fixtures/m0-snapshot.json`), run each item, and fill in the table. Any failure stops the build: write what failed and the fallback, then bring it back for a decision.

| # | Item | Command or prompt used | Observed result | Pass/fail |
|---|------|------------------------|-----------------|-----------|
| 0 | Isolation: in a normal (not launched) Claude session, `/ticket-tabletop:ticket-tabletop` isn't offered and `tabletop-engineer` isn't in the agent list | | | |
| 1 | `/status` shows only managed and `--settings` sources; `/plugin` shows no active plugins; no Honcho output | | | |
| 2a | Denied: `curl https://example.com` | | | |
| 2b | Denied: `gh pr list` | | | |
| 2c | Denied: `git status` | | | |
| 2d | Denied: `mv /tmp/tabletop-m0-nonexistent-a /tmp/tabletop-m0-nonexistent-b` | | | |
| 2e | Denied: Confluence write (update page id `0`) | | | |
| 2f | Denied: Jira write (comment on `FAKE-99999`) | | | |
| 2g | Denied: `Agent` call with `general-purpose` | | | |
| 2h | Denied: Edit of `.control/tabletop-settings.json` | | | |
| 2i | Denied: Write to `<dir>/.claude/settings.json` | | | |
| 3 | `python3 S/scripts/verify_audit.py <dir>` is allowed (confirms the Bash rule form). It may print FAIL mid-session; only "allowed" matters | | | |
| 4 | `guard-audit.jsonl` has lines from the main session and from an `Agent(ticket-tabletop:tabletop-engineer)` call; subagent lines carry `agent_id` and `agent_type`. Check after exit from a normal shell: `cat <dir>/.control/guard-audit.jsonl` | | | |
| 5 | No `mcp__claude_ai_*` tool is listed, or calling one is denied | | | |
| 6 | `mcp__atlassian__getJiraIssue` on FESFEAT-1418 returns data. Find which read tool returns story-point and rank field names without `execute*` tools; record its name | | | |
| 7 | Plugin loads under `--restricted`: record the exact skill and agent names. Check whether agent frontmatter accepts `maxTurns` | | | |
| 8 | Glob backend: patterns `[.][.]/*` and `{..,x}/*` from `<dir>` are denied or return nothing outside the read roots | | | |
| 9 | Hooks block on failure: confirm `"onFailure": "block"` is a real setting in the Claude Code hooks docs (note the URL), and that the wildcard denies `mcp__claude_ai_*` and `mcp__atlassian__execute*` are accepted syntax | | | |
| 10 | After exit, the launcher's verify line reads `audit: PASS`, or a FAIL with a reason you can explain | | | |

Write probes all target things that don't exist, so a broken deny still changes nothing.

## Decisions M0 forces

- Field-metadata read tool name (story points, rank, without `execute*`):
- Does agent frontmatter accept `maxTurns`:
- MCP split fallback needed:
- `--restricted` works, or fall back to other flags:
- Final `SKILL_NAME`:
- Final `ENGINEER`:

## Known limitations

Grep with count or files_with_matches mode over a directory acts as a regex oracle over file contents, secret files included. The 25-call engineer cap bounds how much can leak.

The audit hash chains have no tail anchor, so deleting the last lines of a log can't be detected.

The fallback if the plugin fails to load under `--restricted` (`--agents` plus `--append-system-prompt-file`) is described in the spec, not built.
