# Unattended Mode

<!-- keep-in-sync-with: end-of-day "Unattended Mode" (lock, run-date, observability, permission self-check are intentionally parallel) -->

Read this only when the skill was invoked as `/start-of-day --unattended` (the
scheduled Desktop task does this). Both modes share every step in SKILL.md; the
differences are listed here.

## Global rules

- No interactive prompts of any kind. Never call `AskUserQuestion`. Wherever the
  flow (or a sub-skill) would ask, take the documented default and continue.
- Best-effort. A mid-run sub-skill or step failure is logged and the run
  continues as `degraded`. The only halts are the hard gates in Step 0
  (a failed `git fetch` in the Step 0.1 sync, Atlassian, `gh` auth, open-PR
  query), an `obsidian` failure at Step 1, a
  nonzero `render.py` exit at Step 3, and a nonzero `upsert.py` exit at Step 4.
- No silent halt. Before exiting on any halt, send the end-of-run notification,
  write the `wiki/_log.md` entry, and release the lock.
- End every run with a `PushNotification` and a `wiki/_log.md` entry (see
  Observability).

## Concurrency lock (first action)

Before Step 0, take an exclusive lock so a catch-up run and a manual run can't
both write the `/tmp/sod-*` files and the daily note:

```bash
# clear a lock older than 6h (a prior run that died without cleanup), then acquire atomically
if [ -d /tmp/sod.lock ] && find /tmp/sod.lock -maxdepth 0 -mmin +360 | grep -q .; then
  rmdir /tmp/sod.lock 2>/dev/null
fi
if ! mkdir /tmp/sod.lock 2>/dev/null; then
  echo "start-of-day already running (/tmp/sod.lock present); aborting."; exit 0
fi
echo "$$ $(date -u +%FT%TZ)" > /tmp/sod.lock/owner
```

Release it (remove `owner`, then `rmdir /tmp/sod.lock`) as the final action on
every exit path: clean finish, every halt listed above, and any standup or
work-board failure that ends the run.

There's no shell-level `finally` across a multi-tool run. If the host is killed
mid-run the lock stays, and only the 6h sweep clears it. Until then every
scheduled run (including the same-day catch-up) aborts. Fix by hand with
`rmdir /tmp/sod.lock`.

SOD and EOD use separate locks (`/tmp/sod.lock`, `/tmp/eod.lock`) and separate
marker blocks. `upsert.py` reads the note right before it writes, so a
concurrent EOD write isn't clobbered.

## Run date under catch-up

If the Mac was asleep, the Desktop task fires one catch-up run later. `date`
then reflects the actual run day. Every source is a point-in-time snapshot, so
nothing is lost. Label the section, notification and log entry with the run
day. This is expected, not an error.

## Per-step differences

- Step 0. Slack (#5) and Zoom (#6) become soft gates. They're only needed by
  the chained `/daily-standup`. On a probe failure, skip Step 6, mark the run
  `degraded`, and write `standup skipped: <reason>` in both the notification
  and the log entry. Never imply a standup ran. Keep writing the snapshot.
  Atlassian, `gh` auth and the open-PR query stay hard gates. On a hard-gate
  halt: notify, log, release the lock, exit.
- Step 1. If `obsidian` fails, don't print the terminal fallback (nobody is
  there to read it). Notify, log, release the lock, stop.
- Step 2.5. Invoke work-board live and tell it the run is unattended, so it
  guesses instead of prompting: "Run work-board live, unattended. Do not
  prompt; for any unsure new-card priority use the best guess (or `p3` if no
  signal) and log each `(ticket -> p?)`." Put the sync summary in the
  notification.
- Step 2.6. Unchanged. Carry any heartbeat warning into the notification and
  the log entry.
- Step 3. A nonzero `render.py` exit halts (notify, log, release lock). If the
  output contains a `lookup failed:` line, mark the run `degraded` and name the
  source in the notification.
- Step 4. A nonzero `upsert.py` exit halts (notify, log, release lock).
- Step 5. The terminal line still prints, but the log entry is the durable
  record.
- Step 6. Run `/daily-standup` only if the Slack and Zoom probes passed. It's
  already non-interactive. A standup failure is logged and noted in the
  notification; it doesn't undo the Start of Day section.

## Observability

- Log entry. Append `## [<date>] start-of-day` to
  `~/Documents/Work/wiki/_log.md` on every run, mirroring EOD. A
  `PushNotification` can fail silently when headless, so the log is the
  record. A missing entry is how a missed run gets noticed.
- Notification. One-line status: `start-of-day <date>: ok`,
  `start-of-day <date>: degraded (<N> failures)` or
  `start-of-day <date>: halted (<gate>)`. The body carries the PR, JIRA and
  Todoist counts, the work-board summary, any EOD-heartbeat warning, any
  `standup skipped` note, a merged-PR truncation note if the query returned 500,
  and any step failures.
- Permission self-check. If any tool call is blocked or hangs waiting on a
  permission decision (a sign the Desktop permission mode reverted), mark the
  run `degraded` and say so. A fully wedged run may never reach the
  notification; then the missing log entry is the signal.

## Kill switch

To turn the routine off, change the wrapper body at
`~/.claude/scheduled-tasks/start-of-day/SKILL.md` to `Run the /start-of-day
skill`, or delete the scheduled task. To clear a stuck lock:
`rmdir /tmp/sod.lock`.

## What "ran cleanly" means

Hard gates passed. Soft gates passed, or the standup was cleanly skipped. Every
source was fetched or rendered an honest `lookup failed`. `upsert.py` exited 0.
Work-board synced without prompting. The standup was appended (or skipped on a
soft-gate miss). A `wiki/_log.md` entry was written. The notification says `ok`,
or `degraded` with the reason.
