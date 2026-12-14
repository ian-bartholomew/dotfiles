---
name: meeting-section-extract
description: Pull a named section (Action Items, Decisions, Summary, Risks, Next Steps, or any heading) out of one or many meeting summaries under meetings/<date>-<topic>/, read-only, via a bundled script. Use when the user asks "what did <meeting> decide", "pull decisions from this week's meetings", "what are my action items from today's meetings", "extract action items from <date> meetings", or when a synthesis step (standup, end-of-day, one-pager, RFC) needs section bodies across recent meetings. Use it instead of grepping or reading summary files by hand whenever more than one meeting is involved.
version: 0.2.0
allowed-tools: [Bash, Read]
---

# Meeting Section Extract

Read-only. `scripts/extract.py` does all the work: it picks the meetings in the date window, chooses the summary file, finds the heading, and prints the section body. Run it rather than re-deriving the logic. The heading formats in real summaries vary (`### Action Items`, `### **3. Action Items**`, `## Action Items:`, a bold-only `**3. Action Items**` line), and the script handles all of them.

## Run it

```bash
python3 ~/.claude/skills/meeting-section-extract/scripts/extract.py "<Section>" [window] [--topic <text>] [--mine]
```

- `<Section>`: heading text, case-insensitive. Numbering, bold markers and a trailing colon are ignored. An exact match wins; otherwise a heading that starts with the same words matches, so `Decisions` finds the usual `Decisions Made`.
- Window: pick one of `--on YYYY-MM-DD`, `--since YYYY-MM-DD` (through today), or `--last N` (N days including today). The default is the last 7 days.
- `--topic`: case-insensitive substring of the folder name, e.g. `standup`, `load-testing`.
- `--newer-than YYYY-MM-DDTHH:MM:SS`: only meetings whose summary file changed after that local time. `end-of-day` uses it to pick up meetings ingested since its last run.
- `--mine`: for Action Items. It keeps open items owned by me, by the team (FES, Platform, SRE, everyone), or by no one. It drops items owned by someone else and items already checked off, and reports how many it dropped. An owner is a `**Name:**` or short `Name:` prefix, and shared owners (`Ian and Peter`, `Rafael / Ian`) count if any of them is mine. A bold phrase without a colon is just emphasis, so that item is kept.
- `--vault`: defaults to `~/Documents/Work`. It's only needed for tests.

Map the user's words to flags: "today's meetings" means `--on <today>`, "this week" means `--since <Monday>`, "the load-testing meetings" means `--topic load-testing`, and "my action items" means `--mine`.

## Output

One block per meeting, then a summary. Folders with no summary file go to stderr as `MISSING_SUMMARY: meetings/<dir>/`.

```
=== meetings/2026-12-08-platform-standup/summary-default.md ===
- [ ] **Ian:** Build the synthetic data script ...

=== meetings/2026-12-07-zoom-meeting/summary-default.md ===
(no Decisions section found)

Scanned 6 meetings (2026-12-07 to 2026-12-14)
- 5 had the Decisions section
- 1 had no such section
- 0 had no summary file
```

`(no X section found)` and `(section present but empty)` are different cases. Keep them apart when you report back, because callers act on them differently. If any `MISSING_SUMMARY` lines appear, mention them: those meetings may need re-running through `lyt-assistant:meeting-ingest`.

Hand the bullets back as they are, keeping their wording and nesting. If the user asked a question ("what did we decide about Dex?"), answer from the extracted text and cite the meeting folder it came from.

## Read-only

Don't edit anything under `meetings/` (the user owns it), don't write extracted copies, and don't act on the items (Todoist, JIRA, Slack). The calling skill or the user decides what happens next. If a summary's heading isn't matched, fix `extract.py` and add a test case; don't normalize the summary file.

## Testing

```bash
python3 ~/.claude/skills/meeting-section-extract/scripts/test_extract.py
```

## Used by

- `end-of-day`: Step 4 runs `"Action Items" --mine --last 14 --newer-than <cutoff>` for the daily-note Follow-ups, and Step 8 pulls decisions.
- Ad hoc questions about recent meetings ("what did we decide about Dex this week?").
