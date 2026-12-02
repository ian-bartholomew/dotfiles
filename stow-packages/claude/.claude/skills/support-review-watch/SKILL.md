---
name: support-review-watch
description: "Starts a recurring watch (every 2 minutes, until stopped) on #fes-platform-support that runs read-only reviews on each top-level message with a :review: reaction. GitHub PRs get a code review, Terraform deploy-approval runs get a plan-risk check, and the findings and approval recommendation show up in this session. Use when the user runs /support-review-watch, or asks to watch, monitor, keep an eye on, or auto-review incoming :review: requests in the support channel. Also use for 'stop' / 'stop review watch' while the watch is running. Not for a one-off PR review (use code-review or terraform-review) or a one-time read or summary of the channel (use fes-support-learnings)."
---

# Support Review Watch

Polls #fes-platform-support (C06PUG6V6NT) every 2 minutes. Each top-level message
with a `:review:` reaction gets a read-only PR review (or a Terraform plan-risk check
for deploy approval asks), with findings in Critical / High / Medium / Low and an
approval recommendation shown in this session.

`scripts/review_watch.py` does every mechanical step: parsing Slack pages, filtering
reactions, pulling out links, checking PR state, deduping by PR head SHA, the
3-review cap, and state. The LLM fetches Slack, runs reviews, and reports.

Paths used below:

- `SKILL_DIR` = `~/.claude/skills/support-review-watch`
- `SCRIPT` = `python3 ~/.claude/skills/support-review-watch/scripts/review_watch.py`
- State: `~/Documents/Work/reviews/.state.json`. Reports: `~/Documents/Work/reviews/YYYY-MM-DD/`

## Hard rules

- Read-only, everywhere. Never post, react, or edit in Slack. Never comment on, review,
  approve, or merge a PR, and never approve or rerun a workflow. The user approves things
  under their own name, so findings go to them only.
- Top-level messages only, and never call `slack_read_thread`. Review asks are top-level
  messages, and reading threads would multiply tokens on every tick.
- Dispatch a reviewer only for tokens that `SCRIPT claim in_flight` printed back. The
  claim is what stops two ticks from reviewing the same PR, and it enforces the 3-review cap.

## Start (`/support-review-watch [--deep]`)

1. Tell the user, in one line: run this in its own terminal tab (ticks only fire while
   the session is idle), and the watch ends when this session closes or after 30 days.
2. Run `SCRIPT init`, then the Scan step below with `--backlog`. If the scan returns
   `SCAN_ERROR`, show the error, don't create the loop, and stop. A watcher that starts
   broken just prints "nothing new" forever.
3. If `backlog` is empty, go to step 5. Otherwise print a numbered table: `#`, kind,
   `repo#number` + title (or the run or message), author, age, and an `eyes` flag. Show
   any `errors` underneath. Ask the user to reply `1,3,5`, `all`, or `none`, and wait.
4. For the reply:
   - Not picked: `SCRIPT claim skipped <tokens>`. A skipped PR comes back if it gets new
     commits. Tell the user this once.
   - Picked `pr` / `tf_run`: `SCRIPT claim in_flight <tokens>`, then start a reviewer for
     each token it prints. Tokens it doesn't print are over the cap, and later ticks pick them up.
   - Picked notices (`none`, `other_run`): print them as in Tick step 3, then `claim done`.
   - Errors: `SCRIPT claim error <tokens>` (they're retried in 30 minutes).
5. Create the loop with CronCreate: cron `1-59/2 * * * *`, recurring, and prompt
   `support-review-watch tick <mode>. Follow the Tick steps in ~/.claude/skills/support-review-watch/SKILL.md (re-read it if it is not in context).`
   where `<mode>` is `deep` or `light`. Tell the user it's running, and that saying "stop" ends it.

## Scan

Launch one subagent (Agent tool, `model: "haiku"`, `subagent_type: "general-purpose"`)
and wait for its reply before doing anything else this turn. Fill in `<flag>` with
`--backlog` or nothing:

> Read-only job. Do not post anything anywhere. Don't summarize or reformat anything.
>
> 1. Run `D=$(mktemp -d "${TMPDIR:-/tmp}/srw.XXXXXX") && echo "$D $(( $(date +%s) - 86400 ))"`. Note the directory as DIR and the number as OLDEST.
> 2. Call `mcp__claude_ai_Slack__slack_read_channel` with channel_id `C06PUG6V6NT`, oldest OLDEST, limit 100, response_format `detailed`. If the harness saved the result to a file, use that file's path as the page. Otherwise write the result text exactly as returned to `DIR/page-1.txt` with the Write tool and use that path.
> 3. If pagination_info says more messages exist, run `python3 ~/.claude/skills/support-review-watch/scripts/review_watch.py oldest-ts <page paths so far>` and call the channel again with the same oldest and `latest` set to the printed value. Save it as the next page the same way. Stop after 3 pages. (Use `latest`, not the cursor: the cursor resets when combined with `oldest`.)
> 4. Run `python3 ~/.claude/skills/support-review-watch/scripts/review_watch.py scan <flag> --out DIR/scan.json <every page path>`.
> 5. Reply with only the line that command prints (`SCAN_OK <path>`). If a Slack call or the command failed, reply with one line instead: `SCAN_ERROR: <the error>`.

Then:

- On `SCAN_ERROR`, run `SCRIPT slack-fail`. If it prints `3`, send PushNotification
  `support-review-watch: scan failed 3 times in a row: <error>`. Print one line and end the tick.
- On `SCAN_OK <path>`, run `SCRIPT slack-ok`, read the JSON with `cat <path>`, then `rm -rf` its directory.

## Tick

1. Run the Scan step (no flag).
2. If `dispatch`, `notices`, and `errors` are all empty, print exactly one line,
   `review-watch <HH:MM>: nothing new (<messages_parsed> msgs, in flight <in_flight>, queued <queued>)`, and stop.
3. Otherwise:
   - Dispatch: `SCRIPT claim in_flight <tokens>`, then start a reviewer for each token it prints.
   - Notices: print one line each, then `SCRIPT claim done <their tokens>`.
     `none` is `No PR link in :review: ask from <author>: <slack>`. `other_run` is
     `Non-Terraform deploy approval ask from <author>, not assessed: <url>`.
   - Errors: print one line each (`Lookup failed for <url>: <error>; retrying in 30 min`),
     then `SCRIPT claim error <their tokens>`.

## Reviewer

Launch with the Agent tool (`subagent_type: "general-purpose"`, background, name
`review-<repo name>-<number>`). Report path:

- PR: `~/Documents/Work/reviews/<YYYY-MM-DD>/<repo name>-<number>-<sha first 7>.md`
- Terraform run: `~/Documents/Work/reviews/<YYYY-MM-DD>/<repo name>-run-<number>.md`

Prompt:

> Read `~/.claude/skills/support-review-watch/reviewer.md` and follow it exactly.
> Mode: `<light|deep>`. Token: `<token>`. Report path: `<path>`. Item: `<the item JSON from the scan>`

## When a reviewer finishes

1. The reply should start with `TOKEN: <token>` and then `REPORT: <path>`. Take the token
   from the reply, not from memory, because several reviews can be running at once. If the
   agent failed, or either line is missing, run `SCRIPT claim error <token>` (it retries in
   30 minutes), print `Review failed for <url>: <reason>`, and stop here.
2. Run `SCRIPT claim done <token>`.
3. Print the chat block, using the report's header lines for title, PR, Slack, and flags:

   ```
   [review-watch] <repo>#<number> <title>  <(re-review: new commits) and/or (eyes: someone is on it)>
   Verdict: <verdict> | <C> critical, <H> high, <M> medium, <L> low | CI: <ci> | Plan risk: <risk>
   - [Critical] <path:line>: <one line>
   - [High] <path:line>: <one line>
   PR: <url>
   Slack: <slack>
   Report: <report path>
   ```

   List only the Critical and High findings, copied from the reviewer's reply.
4. Send PushNotification: `<repo name>#<number>: <verdict> (<C> critical, <H> high, <M> medium)`.

## Stop

When the user says "stop" or "stop review watch", use CronList to find the job whose
prompt starts with `support-review-watch tick`, and CronDelete it. If a bare "stop" could
mean another task you're running, ask which one first. Reviews already running finish and
still report. Confirm in one line, including how many are still running.

## Common mistakes

| Mistake | Fix |
|---|---|
| Reading the channel in the main session | Always use the Haiku scan subagent. A detailed 24h page is about 15k tokens. |
| Re-printing the pick-list on every tick | Only Start uses `--backlog`. Ticks never do. |
| Dispatching without claiming, or dispatching tokens `claim` didn't print | Dispatch exactly what `claim in_flight` printed. |
| Treating `messages_parsed: 0` on a busy day as quiet | A 24h window is almost never empty. If it's 0 several ticks running, tell the user. |
| Sending a notification on every quiet tick | Quiet ticks print one line, nothing more. |
