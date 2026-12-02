---
name: start-ticket
description: Start working on a JIRA ticket by fetching its details, creating a git worktree on a new branch, and planning the implementation with a grill session.
arguments:
  - name: ticket
    description: JIRA ticket key (e.g. FANDEVX-1234)
    required: true
---

# Start Ticket Workflow

You are starting work on JIRA ticket `$ARGUMENTS.ticket`. Follow these steps in order:

## Step 1: Fetch the JIRA ticket

Use the Atlassian MCP tools to fetch the ticket details:

- Get the issue summary, description, acceptance criteria, and status
- Note the parent key and any linked/blocking ticket keys, and warn the user about unresolved blockers. Don't read them in full here; the ticket agent in Step 3 does that
- If the ticket has subtasks, prompt the user if they want to work on one task in particular.
  - If the user does want to work on one ticket in particular, focus the current work on that ticket.
    - Use the Ticket Workflow outlined in this skill to work on the ticket (assign the ticket to the user, worktree, plan, etc)
    - When work is finished on that ticket, return to the parent ticket and check if there are any remaining subtasks.
    - If there are remaining subtasks, ask the user if they want to work on one task in particular.
    - Loop this step until all subtasks are complete.
    - When all subtasks are complete, inspect the parent ticket for AC and evaluate if the AC is met, and the ticket can be closed
- Assign the ticket to the user.
- Transition the ticket status as you work: "In Progress" while you are working on it, "In Code Review" when the PR is up, "Blocked" if work is blocked, and "Done" when the PR is merged

Present a brief summary of the ticket to the user before proceeding.

## Step 2: Create a git worktree

Create an isolated git worktree for this work:

- Detect the current git repository from the working directory
- Create a new branch named `{ticket-key}-{slugified-summary}` (e.g. `FANDEVX-2505-submit-aws-account-request`)
  - Slugify the summary: lowercase, replace spaces with hyphens, remove special characters, truncate to 50 chars
  - Separate the key from the slug with a hyphen, not a slash. This is the convention in CLAUDE.md, and a slash makes the branch a nested directory once a worktree is derived from it
- Use the `using-git-worktrees` skill from superpowers to create the worktree safely
- If the worktree skill is not available, fall back to manual `git worktree add` commands

## Step 3: Plan the work

Once in the worktree, gather context with three agents dispatched in parallel (one message, three Agent calls). Brief each one with the ticket key, summary, description and AC from Step 1, and the worktree path. Each returns a short findings summary with file paths, ticket keys or page URLs as citations, not raw dumps:

1. Ticket agent (`general-purpose`): read the parent (story or epic), every linked and blocking issue, and the ticket's comments. Report the status of each blocker, scope or AC set by the parent, and decisions or constraints recorded in comments.
2. Docs agent (`general-purpose`): read the matching project folder under `~/Documents/Work/projects/` (README, log.md, decisions.md, epics or timeline docs), the wiki (start at `~/Documents/Work/wiki/_index.md`), and any Confluence pages the ticket links. Report prior decisions, conventions and gotchas that bear on the ticket.
3. Code agent (`Explore`, "very thorough"): search the worktree for the code, modules and config the ticket touches. Report the files likely to change, existing patterns to follow, and anything that conflicts with the ticket's approach.

When all three return, combine their findings into round 1 of the plan: write `plans/<TICKET>.md` (see below), flag where the agents disagree, and turn the gaps into the round 1 questions. If an agent fails or comes back empty, say so in the plan file rather than planning around the gap silently.

- Use the `mattpocock-skills:grilling` skill, then `mattpocock-skills:domain-modeling`, to create a plan (these are what `grill-with-docs` wraps; `grill-with-docs` itself is user-invoke-only)
- Any docs from that session should be saved to the project folder, if one exists. If one doesn't exist, ask the user if they would like to make one, using the `lyt-assistant:create-project` skill. Otherwise ask them where they would like to save the created docs.
- Feed the combined agent findings and the ticket details into the grilling session
- The plan should identify:
  - What files need to be created or modified
  - What the implementation approach is
  - How to verify the work is complete (based on AC)
- Keep a running plan file at `plans/<TICKET>.md` in the worktree (e.g. `plans/FANDEVX-4290.md`) so a session can end mid-planning and the next one picks up from it:
  - Before the first grilling round, keep the file out of git: `echo 'plans/' >> "$(git rev-parse --git-common-dir)/info/exclude"` (skip if the line is already there). This is a local ignore, so the plan never gets staged into a PR.
  - Before asking each round of planning questions, write or update the file with three sections: `## Acceptance Criteria` (current wording, including any rewrite the user approved), `## Decisions` (what was settled and why), `## Open Questions` (the questions about to be asked).
  - After the user answers, move answered questions into Decisions, then update the file again before the next round.
  - If `plans/<TICKET>.md` already exists when this skill starts, read it first, re-fetch the ticket for changes, and resume from its Open Questions instead of starting over.
- Use `adversarial-review` skill to validate the plan
  - Run it once with a hard 2-round cap. It triages findings, applies the approved ones and re-reviews on its own, so don't re-run it.
  - Brief it with the ticket's settled decisions and anything the grill session already caught

## Step 4: Start the work

- If there is work to do, ask the user if they would like to start the work.
- If the user wants to start the work, evaluate if it would be possible, or beneficial, to use an agent team to finish the work. If it is, spawn teammates to hand the work. Otherwise, use `/subagent-driven-development` to do the work.

## Important Notes

- Always use `mattpocock-skills:grilling` + `mattpocock-skills:domain-modeling` to plan the work
- Always update `plans/<TICKET>.md` before asking a round of planning questions
- Always do a code review before making a PR
- If the ticket is already "In Progress", warn the user that work may already be underway
- If the ticket has blockers that aren't resolved, warn the user
- Transition the ticket to "In Progress" after the worktree is created (ask the user first)
