---
name: start-ticket
description: Start work on a JIRA ticket. Fetches the ticket, sizes it (small, normal or no-code), creates a worktree in the right repo on a properly named branch, assigns it and moves it to In Progress, then plans the work with a grill session and, for normal tickets, an adversarial review. Use when the user runs /start-ticket, pastes a Jira ticket key or betfanatics.atlassian.net URL and wants to begin, or says "pick up FANDEVX-1234", "start on this ticket", "let's work on <ticket>". Also use to resume planning on a ticket that already has a plan file.
arguments:
  - name: ticket
    description: JIRA ticket key (e.g. FANDEVX-1234) or a Jira browse URL
    required: true
---

# Start Ticket Workflow

You are starting work on `$ARGUMENTS.ticket`. If it's a URL, pull the key out of the `/browse/<KEY>` part.

The process scales with the ticket. Past runs applied the full process to every ticket, and in most sessions it got skipped or cut short without saying so. Size the ticket up front, say which tier you picked and why, and follow that tier's steps.

## Step 1: Fetch the ticket and check for prior work

1. Fetch the issue with the Atlassian MCP: summary, description, acceptance criteria (AC), status, assignee, parent, linked and blocking issues, and subtasks. Note the parent and link keys only; the ticket agent in Step 5 reads them in full.
2. Warn the user if the ticket is already In Progress, is assigned to someone else, or has unresolved blockers. Where a blocker is something you can check (a cluster, a PR, an account), check its live state, because past blockers turned out to be stale in the ticket text.
3. Look for an existing plan file: `~/Documents/Work/projects/*/plans/<KEY>.md`, then `plans/<KEY>.md` in any worktree for this key (`git worktree list` in the likely repo). If one exists, re-fetch the ticket for changes, then tell the user in two or three lines what approach the plan takes and what's still open, and ask whether to resume or restart. Don't resume silently: a past session carried forward an approach the user had already abandoned.
4. If the ticket has open subtasks, list them and ask which one to start. Run this workflow on that subtask's key. When every subtask is Done, check the parent's AC and tell the user whether it can be closed.
5. Give the user a short summary of the ticket.

## Step 2: Pick the tier

Recommend a tier with a one-line reason and let the user confirm or change it.

| Tier | When | What runs |
| --- | --- | --- |
| Small | One repo, the change is obvious from the ticket, about an hour of work, no risky surface | Worktree, Jira and board updates, a short plan, one grill round only if something is unclear. No context agents. Adversarial review offered, off by default. |
| Normal | Real design choices, several files or repos, or any risky surface | Every step below. |
| No-code | Spike, investigation, decision doc, manual ops, a question to answer | No branch or worktree. Ticket and docs agents (code agent read-only, only if the question is about code). Grill to pin down the question and the deliverable. Adversarial review only if asked. |

Risky surface means IAM, `aws-auth`, networking, production data, or anything that deletes or replaces resources. A ticket that touches one is Normal even if the diff is tiny, because that's where the adversarial review has caught real blockers. When you're unsure between Small and Normal, recommend Normal; the user has pushed back on a cut-down plan before.

## Step 3: Repo and worktree (Small and Normal)

1. Work out the repo from the ticket (description, components, linked PRs, the parent epic), not from the current directory. Sessions often start in the notes vault or in a different repo. Repos live under `~/Dev/<repo>`. If the ticket doesn't make it clear, ask. If the repo isn't cloned, offer to clone it with the `github-work` SSH alias. Tickets that span repos get one worktree per repo, all on the same branch name.
2. For `fanatics-gaming` repos, confirm `gh auth status` shows `ian-at-fes` as active. If it doesn't, stop and ask the user to switch.
3. In each repo: `git fetch origin`, and pull main if it's behind. Check that the work isn't already underway or merged: `git branch -a --list "*<KEY>*"` and `gh pr list --search <KEY> --state all`. If a merged PR exists, stop and tell the user.
4. Branch name: `<KEY>-<slug>`, e.g. `FANDEVX-2505-submit-aws-account-request`. The slug is the summary lowercased, with spaces turned into hyphens and special characters removed, truncated to 50 characters. Use a hyphen after the key, not a slash; a slash turns the branch into a nested directory once a worktree is created from it.
5. Create the worktree with `EnterWorktree` from the repo root, which puts it at `<repo>/.claude/worktrees/<branch>`. Then check `git branch --show-current`. `EnterWorktree` has added a `worktree-` prefix before, so if the name is wrong, rename it with `git branch -m <branch>`. If `EnterWorktree` isn't available, use `git worktree add` at the same path.

## Step 4: Jira, board and project log

Do this as soon as the worktree exists (or once the tier is confirmed, for No-code). Don't ask first; the user has always said yes. The exception is a ticket Step 1 flagged as assigned to someone else or already In Progress: confirm with the user before taking it over.

1. Assign the ticket to the user: get their accountId from `atlassianUserInfo` and set the assignee by accountId. Emails and display names have failed silently here, so re-fetch the ticket and confirm the assignee stuck.
2. Transition the ticket to In Progress and re-fetch to confirm. Transitions after this happen as the work moves: In Code Review when the PR goes up, Blocked if the work gets blocked. Done belongs to `/finish-work`.
3. Work-board card: find the ticket's card in the Todoist Work project (cards whose content starts with the key). Use the same `td` commands `/finish-work` uses; see its "Update the work-board card" step for the JSON shape. If a card exists, move it: `td task move id:<card_id> --section "In Progress"`. If not, create it:

   ```bash
   td task add "<KEY> <summary>" --project Work --section "In Progress" --labels jira \
     --description "$(printf '%s\nsync: jira-status=In Progress | synced=%s' "<ticket url>" "$(date +%F)")"
   ```

   Keep the `sync:` line exactly in that shape; the work-board script parses it to track the card. Don't run the work-board `sync.py` script with just this one ticket: it treats every other card as an orphan. If `td` is blocked, do the same with the Todoist MCP tools (`mcp__todoist__*`) if they're loaded. Skip the card only if both fail, and tell the user.

## Step 5: Gather context (Normal; No-code runs the ticket and docs agents)

Dispatch the agents in parallel (one message, several Agent calls). Brief each with the ticket key, summary, description, AC and the worktree path (for No-code, the repo checkout path if there is one, and the code agent only reads it). Ask each for a findings summary under 300 words, citing file paths, ticket keys or page URLs, with no raw dumps. Planning uses up most of the context window before the build, so keep these short.

1. Ticket agent (`general-purpose`): reads the parent, every linked and blocking issue, and the ticket's comments. Reports each blocker's status, the scope or AC set by the parent, and any decisions or constraints recorded in comments.
2. Docs agent (`general-purpose`): reads the matching project folder under `~/Documents/Work/projects/` (README, log.md, decisions.md, timeline), the wiki (starting at `~/Documents/Work/wiki/_index.md`) and any Confluence pages the ticket links to. Reports prior decisions, conventions and gotchas.
3. Code agent (`Explore`, "very thorough"): searches the worktree for the code, modules and config the ticket touches. Reports the files likely to change, patterns to follow, and anything that conflicts with the ticket's approach.

Combine the findings into the first draft of the plan, flag where the agents disagree, and turn the gaps into the first round of questions. If an agent fails or comes back empty, say so in the plan file.

## Step 6: Plan

### The plan file

There's one plan file per ticket, at `~/Documents/Work/projects/<project>/plans/<KEY>.md` (`mkdir -p` the `plans/` directory). Find the project with `grep -l "<KEY>" ~/Documents/Work/projects/*/log.md` and the docs agent's findings, and confirm it with the user. It lives outside the worktree so it survives worktree cleanup; worktree copies have been lost at `/finish-work` before. If no project fits, ask the user to pick one, create one with `lyt-assistant:create-project`, or keep the plan in the worktree at `plans/<KEY>.md`. For a worktree plan, add `plans/` to `$(git rev-parse --git-common-dir)/info/exclude` first (`mkdir -p` the `info` directory; it's sometimes missing), so the plan never ends up in a PR.

Sections:

- `## Resume`: tier, repos, worktree paths, branch, where planning stands, and the next step
- `## Acceptance Criteria`: current wording, including any approved rewrite
- `## Approach`: the files to create or change, and how
- `## Verification`: how to prove each AC is met
- `## Decisions`: what was settled and why
- `## Open Questions`: the questions about to be asked
- `## Follow-ups`: things that came up but are out of scope

Update the file before each round of questions, and again after the answers come in, moving answered questions into Decisions. That way a session can end mid-planning and the next one picks up from the file.

Once the plan file exists in a project folder, add a short entry to that project's `log.md` with the `project-log-entry` skill: started `<KEY>`, the tier, the plan file path.

### The grill

Use `mattpocock-skills:grilling` and feed it the ticket and the agents' findings. Use `mattpocock-skills:domain-modeling` only when the ticket introduces new domain concepts or terms worth recording; most infra tickets don't. Small tickets get one round at most.

Format each round so it can be answered in one pass:

1. Split the questions into **Needs your call** (real choices) and **Defaults I'll take unless you object** (things with an obvious answer). In past sessions whole rounds were answered "yes" to every question, which means most of them didn't need asking.
2. For each "needs your call" question, give the context in plain words (ELI18), your recommendation, and a one-line impact for each option. The user has had to ask "explain this more" and "what's the impact?" before answering.
3. Ask in plain text, not with AskUserQuestion; the user wants the reasoning in front of them before picking. Say that replying "yes" takes every recommendation.
4. Make the open questions the last thing in the message. If agent reports or other output came in after you asked, list the questions again; they've been buried before.

### Ticket edits

If planning changes the scope or the AC (it usually does), draft the new AC or description wording, show it to the user, and write it to Jira only once they approve. Then re-fetch the ticket to confirm. Use ELI18 wording and no em dashes.

## Step 7: Adversarial review (Normal; offered for Small and No-code)

Run the `adversarial-review` skill once with a hard 2-round cap. It triages, applies approved findings and re-reviews on its own, so don't run it again. Brief it with the plan file path, the settled decisions and what the grill already caught.

- Keep it to the ticket. A finding outside the AC goes into `## Follow-ups`, not into the plan, unless the user pulls it in. Past reviews have added stakeholder messages and unrelated components the user then had to strip out.
- Show the findings before incorporating any of them.
- If a reviewer fails (for example an external CLI out of quota), say which one and carry on with the rest.

## Step 8: Hand off to the build

For No-code, the hand-off is the deliverable itself (the answer, doc or ops steps the grill pinned down), then `/finish-work`; skip the rest of this step.

1. Update `## Resume` in the plan file with the exact next step. Sessions often get compacted between the review and the build, and this is what the next context reads.
2. Run `git fetch origin` in each worktree and rebase onto `origin/main` if main has moved during planning.
3. Ask the user whether to start the work. Small tickets can be built inline. For the rest, turn the plan into task-level steps with `superpowers:writing-plans` if it isn't already at that level, then run it with `parallel-infra-build` (Terraform split into independent file groups), `parallel-code-build` (other code split the same way) or `superpowers:subagent-driven-development` (everything else).
4. Before any PR, including a Small ticket built inline: run a local review with the `feature-dev:code-reviewer` agent. After the PR is up: move the ticket to In Code Review, and verify the PR with the `pr-gate` agent.
