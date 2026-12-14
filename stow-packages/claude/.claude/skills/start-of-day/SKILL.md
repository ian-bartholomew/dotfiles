---
name: start-of-day
description: This skill should be used when the user asks to "start of day", "SOD", "run start of day", "kick off the day", "start of day routine", or runs "/start-of-day".
version: 0.31.0
argument-hint: "[--unattended]"
allowed-tools:
  [
    Bash,
    Read,
    Write,
    Edit,
    mcp__plugin_fbg-core_atlassian__atlassianUserInfo,
    mcp__plugin_fbg-core_atlassian__searchJiraIssuesUsingJql,
    mcp__plugin_fbg-core_atlassian__getJiraIssue,
    mcp__claude_ai_Slack__slack_search_users,
    mcp__claude_ai_Zoom_for_Claude__recordings_list,
    Skill,
    PushNotification,
  ]
---

# Start-of-Day Skill

Fetch the morning signal (your open GitHub PRs, your open JIRA tickets, and
Todoist #Work tasks due today or overdue), write it into today's Obsidian daily
note, sync the work board, then hand off to `/daily-standup`.

The daily note is the durable record. The TUI scrolls away; the note is what
`/what-next` and `/daily-standup` read for the rest of the day.

Two scripts next to this file do the mechanical work, so the model never
composes or splices markdown by hand:

- `render.py` turns the fetched JSON into the `## Start of Day` block. It builds
  the JIRA parent tree (ancestors you aren't assigned get a "not assigned to
  you" suffix), cross-links PRs and JIRA keys found in PR titles, flags
  assigned tickets as "Potential to close" when a merged PR names them and no
  open PR does, and prefixes status and priority with emoji.
- `upsert.py` puts that block into the note: append on the first run of the
  day, replace in place on a re-run, then check the note holds exactly one
  `<!-- sod:begin` marker.

The skill is one-shot. It doesn't loop or ask for edits; the user edits in
Obsidian.

If invoked with `--unattended`, also read `references/unattended.md` before
Step 0. It covers the lock, the soft gates, notifications and the log entry.
Without that flag, ignore it.

## When not to use

- Only want today's todos: `td today`
- Only want open PRs: `gh search prs --author=ian-at-fes --state=open`
- Only want JIRA tickets: the Atlassian MCP search directly

## Prerequisites

- `gh` authed as `ian-at-fes`. Always pass `--author=ian-at-fes` or
  `--involves=ian-at-fes`. `@me` resolves to the personal account and hides org
  PRs.
- Atlassian MCP available.
- Todoist CLI (`td`) authed. Fallback path: `/opt/homebrew/bin/td`.
- Obsidian running with Daily Notes enabled. The `obsidian` CLI talks to the
  live app. Reference: <https://help.obsidian.md/cli>

## Step 0: Pre-flight (mandatory)

Run every check before fetching or writing anything. Downstream skills read the
daily note all day, so a partial snapshot is worse than none: stop, show the
user what failed, and have them fix it (usually `/plugin` to reauthorize) and
re-run.

What stops the run and what doesn't:

| Source | On failure |
|---|---|
| `gh` auth, open-PR query, Atlassian MCP | Stop (both modes) |
| Slack MCP, Zoom MCP | Stop when attended; soft gate under `--unattended` |
| Merged-PR query | Keep going. The "Potential to close" flag just doesn't fire |
| Todoist (`td`) | Keep going. Render a `lookup failed` line |

Run the three MCP probes and the bash checks in one message so pre-flight takes
one round-trip.

Pre-flight still runs in full when the user says "go fast" or "I'm late for
standup". What they actually want is a usable snapshot. A failed probe takes
10 seconds to reauthorize. A blind run leaves a half-written note that
`/daily-standup` and `/what-next` then trust all day.

The `lookup failed` fallback exists only for Todoist and the merged-PR query.
Don't stretch it to cover Atlassian, Slack or Zoom. Those failures stop the run
because there's no honest way to render around them.

### 1. Sync local git state (only inside a repo)

```bash
if git rev-parse --is-inside-work-tree >/dev/null 2>&1 && git remote get-url origin >/dev/null 2>&1; then
  git fetch origin --quiet || { echo "FATAL: git fetch origin failed. Halting."; exit 1; }
  DEFAULT_BRANCH="$(git symbolic-ref refs/remotes/origin/HEAD 2>/dev/null | sed 's|refs/remotes/origin/||')"
  DEFAULT_BRANCH="${DEFAULT_BRANCH:-main}"
  BEHIND="$(git rev-list --count "$DEFAULT_BRANCH..origin/$DEFAULT_BRANCH" 2>/dev/null || echo 0)"
  [ "$BEHIND" -gt 0 ] && echo "NOTE: local $DEFAULT_BRANCH is $BEHIND commits behind origin/$DEFAULT_BRANCH."
fi
```

Skip quietly outside a repo, or in a repo with no `origin` (the vault has none).

### 2. `gh` identity

```bash
gh auth switch --user ian-at-fes 2>&1 \
  || { echo "FATAL: cannot switch gh CLI to ian-at-fes. Halting."; exit 1; }
gh auth status 2>&1 | grep -q "Active account: true" \
  || { echo "FATAL: gh auth status check failed. Halting."; exit 1; }
```

### 3. Atlassian MCP

Call `mcp__plugin_fbg-core_atlassian__atlassianUserInfo` (no args). On failure:

```
FATAL: Atlassian MCP unavailable, cannot fetch assigned tickets. Halting.
Fix: run /plugin, reauthorize the Atlassian server, then re-run /start-of-day.
```

### 4. Slack MCP

`/daily-standup` (Step 6) reads Slack. Call
`mcp__claude_ai_Slack__slack_search_users` with `query: "ian"`, `count: 1`. On
failure:

```
FATAL: Slack MCP unavailable, /daily-standup will not have Slack signal. Halting.
Fix: run /plugin, reauthorize the Slack server, then re-run /start-of-day.
```

### 5. Zoom MCP

Downstream skills read meeting context. Call
`mcp__claude_ai_Zoom_for_Claude__recordings_list` with `page_size: 1` (today's
date for any required date arg). An empty list is a pass. On failure:

```
FATAL: Zoom MCP unavailable, meeting context will be missing downstream. Halting.
Fix: run /plugin, reauthorize the Zoom server, then re-run /start-of-day.
```

The open-PR query is the last hard gate. It runs in Step 2; if it fails, stop
there before writing anything.

If everything passes, print `Pre-flight: git / gh / Atlassian / Slack / Zoom OK`.
If anything failed, list the status of every check in one message so the user
fixes all of them in one go.

## Step 1: Locate today's daily note

```bash
obsidian daily
VAULT="$(obsidian vault info=path)"
DAILY_NOTE_PATH="$VAULT/$(obsidian daily:path)"
```

`obsidian daily:path` returns a vault-relative path (e.g.
`raw/daily_notes/2026/12/2026-12-14-Monday.md`), so it has to be joined to the
vault root. Never build the filename yourself; the Daily Notes plugin owns the
format.

## Step 2: Fetch all sources in parallel

Make these calls in one message.

1. Open PRs (hard gate: stop on failure):

   ```bash
   gh search prs --author=ian-at-fes --state=open \
     --json number,title,url,repository,isDraft,updatedAt \
     --limit 500 > /tmp/sod-prs.json
   ```

2. Merged PRs for the "Potential to close" flag (best-effort):

   ```bash
   gh search prs --involves=ian-at-fes --merged \
     --merged-at ">=$(date -v-90d +%Y-%m-%d)" \
     --sort updated --order desc \
     --json number,title,url,repository \
     --limit 500 > /tmp/sod-merged-prs.json
   ```

   It uses `--involves`, not `--author`, so a teammate's merged PR that names
   your ticket still flags it. The 90-day window keeps the result under the
   500 cap; without it the query returned exactly 500 PRs in best-match order
   and recent merges could be cut off. If it ever returns 500, the list may be
   truncated: say so in the Step 5 summary. On failure, write
   `{"error": "<msg>"}` to the file and continue.

3. JIRA tickets plus their parent chain:

   - Tool: `mcp__plugin_fbg-core_atlassian__searchJiraIssuesUsingJql`
   - cloudId: `efc5fcb9-cd3f-4ee1-8d0d-255a135bf4e8`
   - JQL: `assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC`
   - Fields: `summary, status, priority, updated, issuetype, parent`

   Then walk each ticket's `parent` chain to the top, even through tickets that
   aren't yours, so the note shows the epic and feature context:

   1. Seed `nodes_by_key` from the search result, each with
      `assignedToMe: true`.
   2. For each `parent.key` not already in the map, fetch it with
      `mcp__plugin_fbg-core_atlassian__getJiraIssue` (same cloudId and fields)
      and add it with `assignedToMe: false`.
   3. Repeat up the chain. Never fetch the same key twice; tickets often share
      ancestors.
   4. Stop at 6 hops.

   Write the merged map to `/tmp/sod-jira.json` as `{"issues": [...]}`. Each
   entry has `key`, `assignedToMe`, and a `fields` object with
   `summary, status, priority, issuetype, updated, parent`. `render.py` builds
   the tree from this.

4. Todoist, #Work project only (best-effort):

   ```bash
   td task list --filter "(today | overdue) & #Work" --json > /tmp/sod-todoist.json
   ```

   On failure, write `{"error": "<msg>"}` to the file and continue.

## Step 2.5: Work-board sync (live)

Run the `work-board` skill in live mode. Reuse the JIRA result from Step 2:
write it to `/tmp/work-board-tickets.json` in the shape work-board documents,
and don't re-query JIRA. A sync failure doesn't stop start-of-day; report it
and continue. Put the sync summary (created / moved / completed / manual
overrides / orphans) in the Step 5 summary.

## Step 2.6: End-of-day heartbeat

A missed unattended EOD leaves no `wiki/_log.md` entry and nobody notices.
Check for it:

```bash
PREV=$(date -v-1d +%Y-%m-%d)
[ "$(date +%u)" = "1" ] && PREV=$(date -v-3d +%Y-%m-%d)   # Monday checks Friday
grep -q "^## \[$PREV\] end-of-day" ~/Documents/Work/wiki/_log.md \
  && echo "EOD heartbeat: $PREV ok" \
  || echo "EOD heartbeat: WARNING no end-of-day entry for $PREV"
```

On a warning, add "Yesterday's end-of-day did not run, check the Desktop
scheduled task" to the Step 5 summary. Don't stop for it. The day after a US
holiday this warns falsely; that's acceptable.

## Step 3: Render

```bash
python3 ~/.claude/skills/start-of-day/render.py \
  --prs /tmp/sod-prs.json \
  --jira /tmp/sod-jira.json \
  --todoist /tmp/sod-todoist.json \
  --merged-prs /tmp/sod-merged-prs.json \
  --generated-at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  > /tmp/sod-section.md
```

Stdlib only, no setup. Don't edit the output. A missing or malformed source file
renders as a `lookup failed` line and still exits 0. A nonzero exit means bad
arguments or a crash: stop and show stderr.

## Step 4: Upsert into the daily note

```bash
python3 ~/.claude/skills/start-of-day/upsert.py \
  --note "$DAILY_NOTE_PATH" \
  --section /tmp/sod-section.md
```

It prints `upsert: appended <path>` or `upsert: replaced <path>`. It reads the
note immediately before writing and writes atomically. Anything outside the
`## Start of Day` heading and the `<!-- sod:end -->` marker is left untouched.

Any nonzero exit means stop. Exits 2 and 3 leave the note untouched; exit 4
happens after the write.

- `2`: bad input (relative, missing or unreadable note, malformed section file)
- `3`: the note has duplicate or unterminated `sod` markers. Ask the user to
  fix the note by hand
- `4`: the note was written but the post-write check didn't find exactly one
  marker. Ask the user to inspect the note
- anything else (e.g. `1` with a traceback): a crash. Show stderr

## Step 5: Confirm

Print a short plain-text summary:

```
Start of Day written to: <absolute path>
  PRs: <N>  ·  JIRA: <N>  ·  Todoist: <N>
  Work board: <sync summary>
  <EOD heartbeat warning, merged-PR failure or truncation note, if any>
```

## Step 6: Hand off to `/daily-standup`

Call the `Skill` tool with `skill: "daily-standup"` and no arguments. It appends
its own `## Daily Standup` section (`<!-- standup:start -->` /
`<!-- standup:end -->`) to the same note and prints its own confirmation.

If it fails, the Start of Day section stays. Report the failure and don't retry;
both skills can be safely re-run.

## Obsidian not running

If `obsidian daily` exits nonzero, tell the user: "Obsidian doesn't appear to be
running. Open the app, then re-run /start-of-day." Still finish Steps 2 and 3,
then print `/tmp/sod-section.md` to the terminal as a one-time fallback.
Unattended runs skip this fallback; see `references/unattended.md`.

## Testing the scripts

```bash
cd ~/.claude/skills/start-of-day
python3 test_upsert.py
./render.py --prs test-fixtures/sample-prs.json \
            --jira test-fixtures/sample-jira.json \
            --todoist test-fixtures/sample-todoist.json \
            --merged-prs test-fixtures/sample-merged-prs.json \
            --generated-at 2026-05-13T22:40:20Z --now 2026-05-13T22:40:20Z
```

## Related skills

- `/end-of-day`: the evening counterpart
- `/daily-standup`: chained as Step 6
- `/work-board`: chained as Step 2.5
