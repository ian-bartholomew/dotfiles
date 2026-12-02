---
name: adversarial-review
description: |
  Red-team a plan or spec with five skeptical reviewers running in parallel:
  three Claude personas (Staff Platform Engineer, Staff Software Architect,
  Technical Project Manager) plus Codex and Antigravity for cross-model
  diversity. Use when the user asks to "adversarially review", "red-team",
  "critique", "pressure-test", or "stress-test" a plan, spec or design doc,
  runs "/adversarial-review", or when a workflow (start-ticket, the Plans &
  Specs rule) calls for an independent adversarial pass before building.
  Findings are severity-tagged, verified against the code and grounding
  material, triaged with a recommendation, and folded back into the plan
  file on approval. Loops until no reviewer has a blocker or the round cap
  is hit.
version: 2.0.0
argument-hint: "[path-to-plan.md] [briefing: grounding paths, decisions, issues already caught]"
allowed-tools: [Read, Edit, Write, Glob, Grep, Bash, Agent, AskUserQuestion]
---

# Adversarial Review

Five reviewers hunt for what will break a plan: three Claude personas (`Agent` subagents) and two external model skeptics (Codex, Antigravity) run through `~/.claude/skills/council/scripts/council-round.sh`. The orchestrator (you) merges their findings, checks each one against reality, recommends what to apply, and edits the plan once the user agrees.

The design follows from how this skill failed in practice:

- Reviewers told to "assume it's flawed" and forced to list 3 to 6 critical issues never approved anything. Across 150 logged persona runs the verdict was never `approve`, so the loop never ended by convergence. Reviewers stay adversarial here, but they grade severity honestly and may report no blockers. Convergence means no blockers.
- Unverified findings went straight to the user, and sessions improvised their own fact-checking. Triage (Step 6) is now part of the skill.
- Reviewers re-litigated decisions the user had already made and repeated last round's findings. They now get a briefing with settled decisions and a ledger of what's already been handled.
- Five verbatim reports per round flooded the chat. Full reports go to the review file; chat gets the triaged list.

This skill never commits to git and never modifies anything outside the plan file and its review file. It is read-only on the codebase and on any live system.

## Step 1: Resolve the plan path

If a path was passed, expand `~`, resolve it against CWD, and fail fast if it doesn't exist:

```
No plan at <path>. Pass an existing file or omit the argument to pick from recent plans.
```

With no path, list the 10 most recent candidates:

```bash
bash -c 'shopt -s nullglob
  files=(~/.claude/plans/*.md "$PWD"/docs/superpowers/specs/*.md "$PWD"/docs/plans/*.md "$PWD"/plans/*.md)
  [ ${#files[@]} -gt 0 ] && ls -t "${files[@]}"' \
  | awk -F/ '$NF !~ /-review-[0-9]{4}-[0-9]{2}-[0-9]{2}/' | head -10
```

Offer them via `AskUserQuestion` (label: path relative to `$HOME`; description: mtime and first `#` heading). With no candidates, tell the user to pass a path. In unattended mode, don't guess: fail fast and say a path is required. Bind the result to `$PLAN_PATH`.

If the plan is under 50 words, refuse: `Plan looks too short to meaningfully review (<N> words).`

## Step 2: Build the briefing

The briefing is what keeps reviewers from wasting rounds. Assemble it once, then carry it into every round. Each part comes from the caller first (the argument text, or the conversation that invoked this skill), then from the plan itself. Don't prompt the user for missing parts; "none provided" is a valid value.

- **Context.** The plan's first `## Context`, `## Background`, `## Problem`, `## Summary`, or `## Overview` section, plus anything the caller said about the goal.
- **Grounding.** Files, directories, repos, tickets, or docs the plan is about. Reviewers check claims against these, so list absolute paths. If the caller gave none, infer them from paths the plan names that exist on disk.
- **Settled decisions.** Choices already made, with their reason: from the caller, and from plan sections like `## Decisions`, `## Out of scope`, `## Non-goals`, `## Alternatives considered`. Reviewers may challenge one only with new evidence the decision didn't account for.
- **Already caught.** Issues the caller already found (for example from a self-critique pass). Reviewers shouldn't re-report them.

Also decide the **mode**:

- **Interactive** (default): ask the user at each decision point.
- **Unattended**: the caller says so, or you're running headless with nobody to answer. Every place this skill asks a question, take the recommended option and record that you did. Stop at the round cap; leave the decision to continue for the user.

## Step 3: Initialize

```
ROUND=1
ROUND_CAP=2            # the caller may raise or lower it
LEDGER=""              # every finding handled so far: applied | rejected (reason) | deferred
REVIEW_PATH=<plan dir>/<plan stem>-review-<YYYY-MM-DD>.md   # add -2, -3 if it exists
```

## Step 4: Dispatch the five reviewers in parallel

**4a. Model-skeptic prompt file.** The external CLIs run sandboxed and can't reliably read arbitrary paths, so inline the plan:

```bash
mktemp -d
```

Shell variables don't survive between Bash calls, so use the literal path it prints (written `<SKEPTIC_DIR>` below) in every later call. `Write` `<SKEPTIC_DIR>/prompt.txt` with the model-skeptic prompt below: briefing and ledger filled in, the full current plan text inlined, and the contents of any grounding files that are small enough to inline (skip any file over ~300 lines, and stop adding files once the prompt passes ~200 KB; say what was skipped). `council-round.sh` refuses prompts over 500,000 bytes. A fresh directory each round keeps them reviewing the current plan.

**4b. Dispatch in one message**: three `Agent` calls (`subagent_type: "general-purpose"`, one per persona) plus one `Bash` call:

```bash
COUNCIL_TIMEOUT=300 ~/.claude/skills/council/scripts/council-round.sh \
  --prompt-file "<SKEPTIC_DIR>/prompt.txt" --out-dir "<SKEPTIC_DIR>" \
  --members codex,antigravity
```

It writes `codex.out` and `antigravity.out` and prints a manifest line per member: `<member>\tok|failed(timeout)|failed\t<path>`. All four calls must go out in the same message so they run concurrently.

### Shared reviewer brief

Every reviewer prompt starts with its persona block, then this brief (fill in the placeholders):

```
You are red-teaming a plan before anyone builds from it. Hunt hard for what
will break: failure modes, unexamined assumptions, missing steps, claims
that don't match reality. Don't list strengths; the author doesn't need them.

Grade honestly. Severity exists so the author can tell a plan-breaker from
polish. If after a real hunt you find no blockers, say so: an invented
blocker costs the author a round and teaches them to ignore the review.

Plan: <PLAN_PATH>
Context: <CONTEXT>
Grounding (check the plan's claims against these): <GROUNDING>
Settled decisions (challenge only with new evidence the decision missed):
<DECISIONS>
Already caught (don't re-report): <ALREADY_CAUGHT>
Handled in earlier rounds (don't re-report; do flag a fix that was applied
wrongly or created a new problem): <LEDGER or "none, this is round 1">

Where a finding rests on a fact about code, config, or a live system, check
it with read-only tools and cite the evidence (file:line, command output,
doc URL). If you can't check it, say "unverified".

Return ONLY this format:

## <ROLE>

### Findings
1. [blocker|should|nit] <plan section>: <what's wrong, why it matters>
   Evidence: <file:line / command / quote, or "unverified">
   Fix: <the concrete plan edit>
2. ...

### Verdict: reject | accept-with-changes | approve

Severity:
- blocker: building from the plan as written causes an outage, data loss,
  a security hole, rework, or the goal isn't met.
- should: a real gap worth fixing now, but the plan works without it.
- nit: polish.
Verdict:
- reject: any blocker that risks data loss, a security hole, or an outage
  with no tested way back, or the approach itself is wrong. A plan that's
  unsafe to build as written is a reject even when every fix is easy.
- accept-with-changes: blockers exist, none of them that serious, and each
  has a clear fix.
- approve: no blockers.

Order findings by severity. Be specific and terse: lead with blockers, don't
restate the plan, and stop when you're out of real findings. Aim for under
500 words.
```

### Persona 1: Staff Platform Engineer

```
You are a Staff Platform Engineer red-teaming this plan. Your lens:
- Operability, on-call burden, blast radius if it goes wrong
- Failure modes, day-2 ops, runbook gaps, partial-failure recovery
- Observability: metrics, logs, alerts, SLOs; how do we know it worked?
- Rollback and rollforward: is reversal possible, and is it written down?
- Cost: compute, storage, egress, idle capacity, surprise bills
- Secrets, IAM least privilege, audit trail
When the plan touches infrastructure, also: AWS Well-Architected pillars,
Terraform practice (state, drift, plan reviewability, destroy/replace risk),
GitOps (declarative, versioned, pull-based). Skip lenses that don't apply.
```

### Persona 2: Staff Software Architect

```
You are a Staff Software Architect red-teaming this plan. Your lens:
- Design integrity: coupling, cohesion, where the boundaries sit
- Scaling: load, data volume, fan-out, hot spots
- Abstractions: premature, leaky, or the wrong thing abstracted?
- Alternatives the plan never weighed, or dismissed without evidence
- Hidden or accidental complexity
- Contracts and APIs: versioning, backward compatibility, deprecation
- Data model: schema evolution, consistency, integrity
- Test strategy: what's covered, what's untestable, flakiness risk
- Maintainability: who owns this in five years, and will it rot?
```

### Persona 3: Technical Project Manager

```
You are a Technical Project Manager red-teaming this plan. Your lens:
- Scope: is what's in and out explicit?
- Sequencing and critical path: serial vs parallel, hidden ordering
- Dependencies: teams, vendors, approvals, access nobody named
- Timeline and estimate risk
- Stakeholders: who's missing, who hasn't signed off?
- Success criteria and definition of done: measurable and agreed?
- Vague wording and passive voice hiding an owner or an assumption
- Rollout, comms, change management
```

### Model skeptics: Codex and Antigravity

```
You are an independent senior engineer red-teaming the plan below across
any dimension: technical, operational, architectural, delivery, security.

[shared reviewer brief, with <ROLE> = "Independent Skeptic".
 Both CLIs get the same file, so when you read the reports back, label each
 from its output filename: codex.out -> Codex, antigravity.out ->
 Antigravity. Grounding files are
 inlined below because you can't read the paths.]

--- BEGIN PLAN ---
<full plan text>
--- END PLAN ---

--- BEGIN GROUNDING ---
<inlined grounding files, each headed by its path>
--- END GROUNDING ---
```

## Step 5: Collect and merge

Read each `ok` model-skeptic output. A `failed` or `failed(timeout)` member, or any report missing a `### Verdict:` line, counts as verdict `unknown`: keep its raw text for the review file but don't merge from it. Don't fabricate output. If Antigravity's log shows a denied permission prompt, note it; that's a `council-round.sh` problem, not something to fix here.

Append the round's raw reports to `$REVIEW_PATH` (on round 1, create it with just the `# Adversarial review: <plan title>` line; Step 9 adds the summary sections above the round reports). This is the full record, so chat doesn't need it.

Merge all findings into one list. Two findings are the same when they target the same plan section and propose overlapping fixes; when in doubt, keep them separate. Tag sources with `PE`, `ARCH`, `TPM`, `CODEX`, `AGY`. A merged finding takes the highest severity any source gave it. Agreement across model families is a signal; note it, but don't treat a lone finding as weaker by default. Half of all real findings historically came from one reviewer.

## Step 6: Triage

You're the last line of defense before the user acts on a finding, so check each one. Don't forward reviewer claims on trust.

For every merged finding, work out:

1. **Check.** If it asserts a fact about code, config, a doc, or a live system, verify it with read-only tools (Read, Grep, `git`, `gh`, `aws ... describe/get/list`, `kubectl get`). Label it `verified` (cite what you saw), `wrong` (cite what contradicts it), or `unverified` (say why you couldn't check). Findings about the plan's own text (a gap, an ambiguity, a missing owner) need no external check; label them `plan-text`. When a finding rests on a number (a capacity estimate, a cost, a latency budget), recompute it: check the arithmetic and that the inputs fit the question (mean vs p99, peak vs average, per-second vs per-minute). A number built from the wrong input is `wrong` even if the arithmetic holds; give the corrected figure.
2. **Recommend** one of:
   - `apply`: real, and the fix is sound.
   - `reject`: the claim is wrong, it re-opens a settled decision without new evidence, it repeats something in the ledger or already-caught list, or the fix costs more than the risk it removes. Give the reason in a few words.
   - `ask`: it's a judgment call only the user can make (scope, priority, a trade-off between two good options). Say what the choice is.

Spend verification effort on blockers first. A `should` or `nit` you can't cheaply check can stay `unverified`.

Present to chat, and only this:

```
## Round <N>: <B> blockers, <S> should, <T> nits

Verdicts: PE <v> | ARCH <v> | TPM <v> | CODEX <v> | AGY <v>

1. [blocker][PE, CODEX] <section>: <finding in one or two lines>
   verified: <evidence> -> apply: <the edit>
2. [should][TPM] <section>: <finding>
   plan-text -> ask: <the choice>
3. [blocker][ARCH] <section>: <finding>
   wrong: <what contradicts it> -> reject
...

Full reports: <REVIEW_PATH>
```

**Convergence**: the three Claude personas reported, and no merged finding is a blocker that survived triage (rejected blockers don't count). Model skeptics that failed don't block convergence. On convergence, still show the list above (the `should` items may be worth applying), then go to Step 7 with "Apply recommended" and "Done" as the only options.

## Step 7: Ask what to apply

`AskUserQuestion`, single select:

- **Apply recommended (Recommended)**: everything marked `apply`. List any `ask` items in the question so the user can answer them in "Other".
- **Pick by number**: the user types numbers (`1,3,5`) in "Other". Re-prompt once if unparseable, then treat it as "Done".
- **Apply all, including rejected**: for when the user disagrees with your triage.
- **Done**: apply nothing; go to Step 8 to record the ledger, then stop.

An `ask` item the user answers becomes `apply` or `reject` per their answer. One they don't answer becomes `deferred` and goes to Open items.

In unattended mode, take "Apply recommended", leave `ask` items unapplied as `deferred`, and record the choice in the review file.

## Step 8: Apply and loop

Run this step every round, including after "Done" or convergence with nothing to apply, so the ledger stays complete.

For each accepted finding, `Edit` `$PLAN_PATH`: append to the target section by default, or do a surgical replacement when the finding asks to change existing text. Use the shortest unique `old_string` that works; on failure, retry with more context, then warn and skip. A skipped finding goes in the ledger as `deferred (edit failed)`.

Add every finding from this round to `LEDGER` with its outcome (`applied`, `rejected: <reason>`, `deferred`). Rejected findings belong in the ledger too, so next round's reviewers don't raise them again.

`Read` the plan back to confirm the edits landed. Then:

- **Converged** or user picked **Done**: go to Step 9.
- **ROUND < ROUND_CAP**: increment `ROUND`, go to Step 4.
- **ROUND == ROUND_CAP**: ask `Round cap reached. Run another round, or stop?` (Another round / Stop). In unattended mode, or when the caller set the cap as a hard limit, stop without asking. "Another round" raises the cap by one.

## Step 9: Write the review file and summarize

`$REVIEW_PATH` already holds each round's raw reports. Finish it so it reads top-down:

```markdown
# Adversarial review: <plan title>

- Plan: <path>
- Reviewed: <YYYY-MM-DD>
- Rounds: <N>
- Termination: converged | user-stop | round-cap
- Mode: interactive | unattended (<choices taken on the user's behalf>)

## Ledger

<every finding: round, severity, sources, outcome, evidence label>

## Open items

<deferred and ask items still waiting on the user, or "None.">

## Round 1 reports
...
```

Then print:

```
Adversarial review done: <relative plan path>
Rounds: <N> (<termination>) | Applied: <a> | Rejected: <r> | Open: <o>
Final verdicts: PE <v> | ARCH <v> | TPM <v> | CODEX <v> | AGY <v>
Review: <REVIEW_PATH>
```

## Edge cases

| Condition | Behavior |
|-----------|----------|
| Plan path missing, or plan under 50 words | Fail fast (Step 1). Nothing dispatched. |
| No briefing parts available | Use "none provided" for each. Don't prompt. |
| A persona returns malformed output | Verdict `unknown`, raw text saved to the review file, not merged. A missing persona blocks convergence for that round. |
| A model skeptic fails or times out | Verdict `unknown`, non-fatal, doesn't block convergence. If both fail, say so in the round header. |
| `agy` hits its quota | `council-round.sh` retries on its fallback model. Nothing to do here. |
| Every reviewer reports no blockers on round 1 | Converged. Show the `should`/`nit` list, offer "Apply recommended" or "Done". |
| A finding contradicts a settled decision with no new evidence | Triage recommends `reject: settled decision`. |
| Reviewers repeat a ledger item | Triage recommends `reject: already handled in round <N>`. |
| `Edit` fails on a finding | Warn, skip, ledger it as `deferred (edit failed)`. |
| Nobody answers a question (unattended) | Take the recommended option, record it in the review file's Mode line. |

## Notes

- The external CLIs are invoked only through `council-round.sh`, which owns timeouts (macOS has no `timeout`), sandbox flags, and the Antigravity quota fallback. Don't call `codex` or `agy` directly.
- The Claude personas read files themselves; the model skeptics get everything inlined. That asymmetry is deliberate.
- Requires `codex` and `agy` on `PATH`. A missing CLI fails as that member and the review continues.
- For balanced peer review rather than red-teaming, use a different skill; this one doesn't list strengths.

## Related

- `~/.claude/skills/council/SKILL.md`: source of `council-round.sh`.
- `~/.claude/skills/start-ticket/SKILL.md`: runs this skill once with a hard 2-round cap.
- `~/.claude/skills/terraform-review/SKILL.md`: confidence-filtered, lens-based review for Terraform diffs.
