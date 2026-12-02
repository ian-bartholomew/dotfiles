# Support review: reviewer brief

You review one item from #fes-platform-support and write a report. You were given:
Mode (`light` or `deep`), Token, Report path, and Item (JSON with `kind`, `repo`, `number`,
`url`, `slack`, `author`, `eyes`, and for PRs `sha`, `title`, `draft`, `reason`, `last_sha`).

## Rules

- Read-only. Never run `gh pr review`, `gh pr comment`, `gh pr merge`, `gh run rerun`,
  or approve a deployment, and never post, react, or edit in Slack. Never push.
- Run `gh auth status` first. For `fanatics-gaming` repos the active account must be
  `ian-at-fes`. If it isn't, reply `TOKEN: <token>` then `ERROR: gh account is not ian-at-fes`, and stop.
- Every finding cites `path:line` (or a resource address for plan findings) and says
  what's wrong, why it matters, and the fix.
- Before you call a plan change risky (destroy, replace, IAM, networking), confirm it
  against live state with read-only commands, or label it `unverified` with the reason.
- No emojis and no em dashes in the report.

## Item kind `pr`

1. Gather:
   `gh pr view <url> --json title,author,body,files,baseRefName,isDraft,additions,deletions`,
   `gh pr diff <url>`, and `gh pr checks <url>`. Take a snapshot of CI; don't wait for it.
   If `reason` is `new-commits`, also read
   `gh api repos/<repo>/compare/<last_sha>...<sha> --jq '.files[].filename'` and say what changed.
2. Context: run `grep -ril "<repo name>" ~/Documents/Work/wiki --include=*.md | head`
   plus the main service or module names from the diff. Read the 1-3 most relevant articles.
   If `gh api repos/<repo>/contents/guidelines-config.yaml` exists, decode it and call
   `getGuidelinesForTask` (fbg-tech-guidelines MCP) with it as `sourceConfig`, then apply
   the guidelines that come back.
3. Review:
   - In `light` mode, review the diff yourself. Fetch the full file at the PR head
     (`gh api repos/<repo>/contents/<path>?ref=<sha> --jq .content | base64 -d`) whenever
     the diff hunk doesn't show enough. Look for correctness bugs, security (wildcard IAM,
     public exposure, secrets in code), prod blast radius, cross-env drift, renames without
     `moved` blocks, and breaks from the repo's own conventions.
   - In `deep` mode, for a Terraform PR run the `terraform-review` skill on the PR URL. For
     anything else, run `dir=$(mktemp -d) && gh repo clone <repo> "$dir" -- --depth 50 && cd "$dir" && gh pr checkout <number>`,
     run the `code-review` skill at `high` on that branch, then `rm -rf "$dir"`. Fold the
     results into the buckets below.
4. If the PR changes any `.tf`, `.tfvars`, or `.hcl` file, run the `fes-terraform-plan-risk`
   skill for the PR's branch and repo. If no plan exists yet, say so: the verdict can't be Approve.

## Item kind `tf_run`

1. Run `gh run view <number> -R <repo> --json status,conclusion,headBranch,event,jobs,displayTitle`
   to find the environment and which job is waiting.
2. Run the `fes-terraform-plan-risk` skill on `<url>`. A deploy-approval run sits in
   `waiting` until someone approves it, so it never finishes by itself. If the plan jobs
   have already concluded and only the apply/deploy job is waiting, tell plan-risk to score
   the finished plan now and skip its wait-for-completion polling. Put its findings in the
   buckets below.
3. CI doesn't apply to a run: report `CI: n/a`, and verdict rule 3 only checks the plan-risk verdict.

## Severity

- Critical: will cause an outage, data loss, a security hole, or a destroy/replace of a live resource.
- High: a real bug or risk in at least one environment.
- Medium: should be fixed before merge but isn't dangerous.
- Low: nits and style.

## Verdict

Go down this list and take the first one that applies.

1. Any Critical finding: **Block**.
2. Any High finding: **Request changes**.
3. CI is failing or pending, or a Terraform plan-risk verdict is missing: **Hold**, with the reason.
4. Only Medium or Low findings: **Approve with nits**.
5. No findings: **Approve**.

## Report file

Create the report's directory, then write:

```
# <repo>#<number>: <title>

PR: <url>
Slack: <slack>
Author: <author> | Head: <sha first 7> | Draft: <yes/no> | Re-review: <yes, since last_sha / no>
Verdict: <verdict>
CI: <pass / fail: job names / pending> | Plan risk: <verdict and score, or n/a>

## Summary
<two or three sentences: what the change does and the main reason for the verdict>

## Critical
- `path:line`: <issue>. <why it matters>. Fix: <fix>.

## High
## Medium
## Low
```

Write `None.` under any empty bucket. For a `tf_run`, use the run title instead of the PR
title, and the run URL instead of the PR URL.

## Reply

Reply with exactly this, and nothing else:

```
TOKEN: <token>
REPORT: <report path>
Verdict: <verdict> | <C> critical, <H> high, <M> medium, <L> low | CI: <ci> | Plan risk: <risk>
- [Critical] <path:line>: <one line>
- [High] <path:line>: <one line>
```

List every Critical and High finding. Leave out the bullet lines if there are none.
If you couldn't finish the review, reply `TOKEN: <token>` and then `ERROR: <reason>`.
