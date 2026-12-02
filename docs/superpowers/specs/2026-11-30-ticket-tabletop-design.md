# ticket-tabletop skill design

Date: 2026-11-30
Status: draft (adversarial review rounds 1 to 3 incorporated)

## Intent

Before a Feature gets worked, run a tabletop exercise on its tickets. Fake engineers "work" each ticket in order against a fake world. When a ticket needs something (an S3 bucket, an IAM role, a Kafka topic, an access approval) that no ticket it depends on produced, the gap shows up. The output is a uniform markdown report that tells the planner what to fix in Jira before real engineers start.

Nothing real changes. No Jira edits, no AWS mutations, no repo edits. Reading Jira, reading AWS config (never data or secrets), and reading local repos is allowed. The read-only rule is enforced by Claude Code's permission system in a dedicated session, not by instructions.

## What the report answers

1. Missing tickets: work the AC needs that no ticket covers (infra and process: runbooks, rollout, access requests, approvals).
2. Missing dependencies: a ticket uses something another ticket makes, but there's no `Blocks` link between them.
3. Gaps in AC or steps: AC that can't be verified, steps that skip something.
4. Incorrect AC or steps: AC or steps that contradict real state or another ticket.
5. Engineer count: a heuristic recommendation, shown for both the current links and the links the report proposes.

Each finding carries a draft fix (AC rewrite, link to add, stub for a missing ticket). Drafts only.

## Goals, non-goals, anti-goals

Goals

- Graph and hygiene findings are deterministic: same snapshot in, same findings out.
- Simulation findings don't depend on engineer count or on the order tickets ran in. They come from LLM engineers, so runs can differ; the variance is measured.
- Full audit trail: every tool call in the session (Jira reads, AWS calls, engineer file reads, simulated actions) lands in an append-only ledger.
- Uniform report from one template.

Non-goals (v1)

- Concurrent engineer runs (`--engineers N`). v1 predicts collisions from the default run and the schedule instead.
- Mid-simulation AWS lookups from engineers.
- Diffing a re-run against a previous report.
- Reading Terraform remote state.
- Live reads of anything other than Jira, AWS config, and local files.
- Running inside an already-open Claude session.
- Creating or editing the Jira tickets the report recommends. The user does that through `fes-platform-jira-tickets`.

Anti-goals (failure even if it "works")

- Any write to Jira, AWS, a repo, or any external system.
- Any AWS read of data or secrets.
- Any local secret file read or quoted into output.
- A missing dependency that is caught or missed depending on rank order.

## Approaches considered

- A. Skill orchestrator plus scripts (picked). `SKILL.md` drives a dedicated Claude session; it fetches Jira and AWS, dispatches engineer subagents through the Agent tool, and hands all mechanical work to Python scripts. Matches `decompose-ticket` and `alert-noise-report`.
- B. Workflow tool script for the simulation loop. More deterministic dispatch, but a second runtime to maintain.
- C. Standalone Python harness using `claude -p`. Runs outside a session, but needs its own Jira and AWS auth and duplicates the permission model.

User picked A.

Guard approaches considered:

- In-session PreToolUse hook gated by a marker file (rejected in review): hooks that crash or exit with any code other than 2 let the call through; the marker is global, can't be cleanly removed under a Bash allowlist, and blocks other sessions if a run crashes.
- Dedicated locked-down session (picked): Claude Code's own `dontAsk` permission mode plus explicit deny rules, with a fail-closed hook as a second layer.

## Invocation

```
tabletop <KEY> [--project <name>] [--accounts dev=<profile>,...] [--snapshot <file>]
```

`tabletop` is a shell launcher, not a slash command. It lives at `tools/ticket-tabletop/bin/tabletop` in the dotfiles repo, and a one-line alias in `stow-packages/zsh/.config/zsh/aliases.zsh` puts it on the command line: `alias tabletop="$HOME/.dotfiles/tools/ticket-tabletop/bin/tabletop"`.

`tools/ticket-tabletop/` is a local Claude Code plugin and is not stowed into `~/.claude`. Only the session the launcher starts loads it (through `--plugin-dir`), so normal sessions never list the skill or the engineer agent and never pay for their descriptions in context.

- `<KEY>`: a FESFEAT Feature, an Epic, or a Story. Must match `^[A-Z][A-Z0-9]+-[0-9]+$`. Bugs and Sub-tasks are refused.
- `--project <name>`: must match `^[a-z0-9-]+$` and exist under `~/Documents/Work/projects/`. Writes output under `<project>/tabletops/` and appends a `log.md` entry.
- `--accounts`: maps account names to AWS CLI profiles. Without it, AWS is not checked at all: every AWS baseline lookup is `unmapped`, and the report header says `AWS: not checked, because no accounts were given`. Region is `us-east-1` unless a ticket names another.
- `--snapshot <file>`: use a saved `snapshot.json` instead of fetching Jira. Used by fixtures, the ablation test, and re-runs on an edited snapshot.

## Launcher and locked-down session

Enforcement comes from Claude Code's permission system, which is documented to work this way (sources: https://code.claude.com/docs/en/permissions.md, https://code.claude.com/docs/en/cli-reference.md, https://code.claude.com/docs/en/hooks.md, https://code.claude.com/docs/en/settings.md):
- Allow lists from every loaded settings source add together; deny always wins. So the user's global allows (`Bash(curl:*)`, `gh:*`, `git:*`, `mv:*`, `mcp__plugin_fbg-core_atlassian__*`, `createConfluencePage`, and others) must not be loaded at all.
- `--restricted` loads only managed settings and `--settings`, refuses bypass mode, and removes built-in tools that run commands unless they're named in `--tools`. Preferred. Fallback if unavailable: `--setting-sources project,local` run from a directory with no project settings.
- `--permission-mode dontAsk` denies anything not pre-allowed. Subagents inherit the parent's mode and rules.
- `--strict-mcp-config` is not used: it excludes plugin MCP servers, and the session needs the plugin-keyed Atlassian login. Instead a local shim plugin named `fbg-core` (`<tool-dir>/fbg-core-shim`, Atlassian server only) is passed with a second `--plugin-dir`, so it reuses the saved `plugin:fbg-core:atlassian` login and Datadog never loads.
- `ENABLE_CLAUDEAI_MCP_SERVERS=false` is set on the session process: otherwise Claude Code drops the plugin server as a duplicate of the claude.ai Atlassian connector.
- Hooks that crash or exit non-zero (other than 2) let the call through unless they set `"onFailure": "block"`. Hooks are therefore a second layer, never the gate.
- Settings files hot-reload, so the session must not be able to write its own settings.

The launcher (`bin/tabletop`, bash, `shellcheck -S style` clean):
1. Validates args (same regexes as above).
2. For each profile in `--accounts`: `aws sso login` if expired, then `aws sts get-caller-identity`. Writes the pinned profile list, account IDs, and role ARNs to `<dir>/.control/accounts.json`.
3. Creates `<dir>` and `<dir>/.control/`, renders `.control/tabletop-settings.json` from its template, then `chmod 0444` it and the accounts file and `chmod 0555 .control`.
4. Starts the session from `<dir>` as the working directory:

```
ENABLE_CLAUDEAI_MCP_SERVERS=false claude --restricted \
  --settings <dir>/.control/tabletop-settings.json \
  --tools "Read,Grep,Glob,Write,Edit,Bash,Agent,AskUserQuestion,ToolSearch" \
  --plugin-dir <tool-dir> \
  --plugin-dir <tool-dir>/fbg-core-shim \
  --permission-mode dontAsk \
  "/ticket-tabletop:ticket-tabletop <KEY> --dir <dir> [--project <name>] [--snapshot <file>]"
```

5. After the session exits, verifies the audit hash chain and prints a pass or fail line. A broken chain marks the report `AUDIT INVALID` in its header.

`tabletop-settings.json`:
- `permissions.allow`:
  - `Read(//<dir>/**)`, `Read(//<skill-dir>/**)`, `Read(~/dev/**)`, `Read(~/Documents/Work/wiki/**)`, and the project dir when `--project` is set. Anything else is denied by `dontAsk`, so reads are an allowlist.
  - `Edit(//<dir>/tmp/**)` and `Edit(//<dir>/runs/default/results/**)`, plus `Edit(//<project>/log.md)` when `--project` is set. An `Edit` rule also covers the Write tool, so there are no `Write` rules. The guard enforces the same roots, allows only an appending Edit on `log.md` (`new_string` starts with `old_string`, never Write), and denies any path with a `.control` part.
  - `Bash(python3 //<skill-dir>/scripts/<name>.py *)` per script, including `aws_readonly.py`. Compound commands need every part allowed, so `a && curl ...` is denied.
  - `mcp__plugin_fbg-core_atlassian__getJiraIssue`, `mcp__plugin_fbg-core_atlassian__searchJiraIssuesUsingJql`, and the field-metadata read tool, by full name
  - `Agent(ticket-tabletop:tabletop-engineer)`, `AskUserQuestion`, `ToolSearch`
- `permissions.deny`:
  - `Write`, `Edit`, `Read` on `//<dir>/.control/**` except reads of the audit logs, which are written only by hooks
  - every Atlassian write and execute tool by full name, plus `mcp__plugin_fbg-core_atlassian__execute*`
  - `mcp__claude_ai_*` (claude.ai connectors; also switched off by the env var)
  - `WebFetch`, `WebSearch`, `NotebookEdit`
  - secret paths even inside allowed dirs, rendered from `SECRET_GLOBS` in `tabletop_lib.py`, the one list the guard and `verify_declaration` also use: `**/.env*`, `**/*.tfstate*`, `**/*.tfvars`, `**/*.tfvars.json`, `**/.terraform/**`, `**/*.pem`, `**/*.key`, `**/*secret*`, `**/*credentials*`, `**/.git-credentials`, `**/.npmrc`, `**/.netrc`, `**/.pypirc`, `**/.docker/config.json`, `**/*kubeconfig*`, `**/id_rsa*`, `**/id_ed25519*`, `**/.git/config`
- `hooks` (each with `"onFailure": "block"`):
  - PreToolUse `tabletop_guard.py`: repeats the Bash allowlist, rejects newlines, `&`, `;`, `|`, `$(`, backticks, `<(`, `>(`, and redirects; resolves symlinks on every Read, Grep, and Glob path and blocks anything that lands outside the read allowlist. Grep over a directory is allowed only with `output_mode: files_with_matches`, no `type`, and a `glob` matching `^(\*\*/)?\*\.(tf|hcl|py|go|ts|js|java|kt|sh|md|yaml|yml)$`; Grep on a single file goes through the per-file secret check. Agent calls may carry only `subagent_type`, `prompt` and `description`. Engineer subagents read only `runs/default/briefs/**` among tabletop files.
  - PostToolUse `tabletop_audit.py`: appends every tool call (tool, input summary, result status, `agent_type`) to `.control/audit.jsonl`, each line carrying the hash of the previous one.
  - Guard decisions go to `.control/guard-audit.jsonl` the same way.

Read deny rules apply to Grep and Glob on a best-effort basis per the docs, which is why the guard re-checks paths.

M0 verification (before anything touches real Jira). The builder tests each of these in a real launched session and records the result in the skill's README; any failure stops the build and comes back to the user:
- `/status` shows only managed and `--settings` sources; `/plugin` shows no plugins active (so Honcho, lyt-assistant, and other plugin hooks don't run).
- `curl`, `gh`, `git`, `mv`, a Confluence write, a Jira write, `Agent(general-purpose)`, and an edit to `.control/tabletop-settings.json` are all denied.
- Hooks in a `--settings` file fire (not documented), including inside the engineer subagent.
- `mcp__claude_ai_*` connectors are absent or denied.
- The fbg-core Atlassian server authenticates through the shim plugin. If it doesn't, split the run: a snapshot session with only the Jira read tools, then a simulation session with no MCP at all.
- The plugin passed with `--plugin-dir` loads under `--restricted`: the skill resolves as `/ticket-tabletop:ticket-tabletop` and the agent as `ticket-tabletop:tabletop-engineer` (record the exact names). Neither appears in a normal session. If `--plugin-dir` doesn't load under `--restricted`, pass the agent with `--agents` and the orchestrator instructions with `--append-system-prompt-file`.

## Output layout

```
<base>/<KEY>-<YYYY-MM-DD>[-<HHMM>]/
  .control/                 read-only to the session (chmod 0555, deny rules)
    tabletop-settings.json  rendered session settings
    accounts.json           pinned profiles, account IDs, role ARNs
    audit.jsonl             every tool call, hash-chained, written by the audit hook
    guard-audit.jsonl       every guard decision, hash-chained
  state.json                single state file: run phase, applied tickets, world, findings
  setup-ledger.jsonl        Jira fetches and AWS calls during setup
  snapshot.json             Jira tree as fetched, plus out-of-tree link targets
  catalog.json              canonical artifact catalog
  baseline.json             real AWS resources
  external.json             inferred outputs of Done tickets and out-of-tree blockers
  graph.json                nodes, edges, topo order, critical path, broken cycles, graph findings
  report.md                 rendered from the template
  runs/default/
    ledger.jsonl
    results/<TICKET>.json   raw engineer output
```

`<base>` is `~/Documents/Work/tabletops/` by default, or `~/Documents/Work/projects/<name>/tabletops/` with `--project`. If the same-day directory's `state.json` says `complete`, a new run goes into a `-<HHMM>` directory. If it says `in-progress`, the launcher offers to resume it. Every script checks that `<dir>` resolves inside `<base>` and refuses otherwise.

Dismissals: `<base>/<KEY>-dismissed.yml` lists finding fingerprints the user marked as false positives. Fingerprints use the artifact key (`account/region/scope/kind/name`) and ticket keys, never catalog IDs, because catalog IDs are regenerated every run. Matching findings are still recorded but rendered in a collapsed "dismissed" section.

## Rules of the simulation

Work unit. Every direct child of an Epic is a unit of work: Story, Task, Bug, or Spike ("ticket" below means a unit). Stories, Tasks, and Spikes directly under a Feature are units too. Sub-tasks are folded into their parent as its steps. An Epic with no children is a "missing tickets" finding and is not simulated. When the root is a Story, it is the only unit.

Status. Read by `statusCategory`, with resolution checked for done tickets:
- Done with a normal resolution: not simulated; outputs inferred into `external.json`.
- Won't Do, Cancelled, Duplicate: produce nothing. A ticket blocked by one gets a finding.
- In Progress and To Do: simulated.

Dependencies. Only Jira `Blocks` / `is blocked by` links count, direction respected. `Blocks` links on an Epic apply to every unit in it; links on a Sub-task apply to its parent unit. Description text, parent, sibling, and rank never create a dependency. If more than half the units have no links, the report leads with a banner saying findings are dominated by missing links.

Canonical catalog. Before simulating, a catalog pass (LLM) lists every artifact any ticket produces or needs, plus artifacts already declared in code. It runs once per Epic so a large Feature fits in context, then the per-Epic lists are merged. Each entry gets an ID (`C-001`), a kind from `kinds.txt`, a key `account/region/scope/kind/name` (`scope` is the containing resource, such as a cluster for topics and namespaces, or `-`), and a description. `name: unknown` and templated names (`${env}-fanflow-raw`) are allowed; templates are expanded from `--accounts` env names wherever a concrete name is needed (baseline lookups, code matching). Engineers must cite catalog IDs. They may add a new entry with a description; new entries are flagged in the report and matched by the LLM pass in reconcile.

Catalog quality check. The catalog decides artifact identity, so it is checked before use:
- `validate_catalog.py` rejects duplicate keys, unknown kinds, malformed keys, and entries no ticket mentions.
- The catalog pass runs twice. Entries present in only one run are listed in the report's assumptions section; keys that one run split and the other merged are flagged for the user before simulating (proceed or stop).
- The variance test covers the catalog pass, not just the default pass.

Code-declared artifacts. The catalog pass also finds artifacts already defined in local repos and records them as `source: declared-in-code` with `evidence: repo/path:line`. The script checks the path resolves inside `~/dev/`, the line exists, and the line contains the name or its expanded template. For AWS kinds, a declaration only counts if the baseline doesn't say `not-found`; a declared-but-`not-found` AWS resource does not satisfy any need and is a major "declared but not deployed" finding. For non-AWS kinds, it counts and carries a minor "declared in code, deployment not verified" finding. Engineers can still declare one mid-run with `exists`; reconcile re-checks every unmet need against all declarations, so a late declaration still resolves an earlier ticket's need.

Versions. Each `create` or `modify` writes a new version of a catalog entry with its own producer. A ticket can use what it created itself. A `modify` by a non-blocker is invisible, exactly like a create. A `use` resolves to the newest visible version along the dependency chain. If two or more visible versions come from producers that don't depend on each other, there is no "newest": the use gets a `collision-risk` finding naming both producers, and the engineer is shown both versions.

Needs carry requirements. A need can state required attributes (`{"encryption": "kms", "retention_days": 30}`). Reconcile checks them against the version the needer can see. If the needed attributes only exist on a version produced by a non-blocker `modify`, that's a missing dependency on the modifier, even when an earlier version is visible.

Strict visibility. A ticket may only use versions produced by its transitive blockers or itself, plus `real` and qualifying `declared-in-code` artifacts, plus `external` artifacts of Done tickets. Outputs of out-of-tree blockers that aren't done are visible only to tickets that link to them. Execution order never grants visibility.

Engineers see the catalog. Engineers get the catalog, their visible set, and the visible versions of each entry. If what they need is in the catalog but not visible, they cite it anyway as a need. Every need is a catalog ID or a new entry.

One finding source per kind. `apply_result.py` only records what the engineer did and what it couldn't see; it raises no need-based findings. `reconcile.py` owns every need-based finding, after the whole pass, so detection never depends on whether the producer ran first:
- Needed version produced by a ticket the needer doesn't depend on: missing dependency.
- Produced by no ticket, not real, not declared, not external: missing ticket.
Contradicting attributes, uncatalogued entries, and AC that contradicts another ticket's AC on the same catalog entry are judged by the LLM pass and marked `matched_by: llm`. The report shows the share of findings matched by script vs LLM.

Dedup and roll-up. Findings are deduped by fingerprint (category, artifact key, producer). When one missing artifact causes failures in several downstream tickets, they roll up under one root finding listing every affected ticket.

Severity. A fixed table in `severity.txt`, not LLM judgment. The critical path comes from `build_graph.py` (M1), using points with estimates where missing, so it exists before reconcile assigns severity. Missing ticket on the critical path, cycle, and cancelled blocker are blocker; missing dependency, incorrect AC, incorrect step, declared-but-not-deployed, and missing ticket off the critical path are major; AC and step gaps are major if any AC is `unverifiable`, otherwise minor; hygiene and declared-not-verified are minor. Severity driven by an estimated-points critical path is marked as such.

Assumptions are scoped. When a need isn't met, the engineer proceeds as if it existed. The assumption is recorded against that ticket only and never enters the shared world.

Real resources. `baseline.json` resources enter as `source: real`, visible to every ticket. A ticket that "creates" one gets an incorrect-step finding (possible duplicate or wrong name).

Process needs. The engineer brief includes a definition-of-done checklist (access, secrets provisioning, runbook, monitoring, rollout, data migration, cross-team approval). Implied but uncovered items become `process` needs.

Order and cycles. Topological order, ties by Jira rank. A cycle is a blocker finding; the script breaks it at the lowest-ranked edge.

Unmapped accounts and unverifiable AWS. A reference to an account not in `--accounts` is a "couldn't verify, account not mapped" finding. AWS errors (expired token, AccessDenied, throttling, timeout) are "couldn't verify", never "not found".

## Components

All files live in `tools/ticket-tabletop/` in the dotfiles repo, laid out as a local plugin. There is no `hooks/hooks.json`, so the plugin registers no hooks of its own; the session's hooks come only from `--settings`.

```
tools/ticket-tabletop/
  .claude-plugin/plugin.json     plugin manifest (name: ticket-tabletop)
  skills/ticket-tabletop/SKILL.md
  agents/tabletop-engineer.md
  README.md                      M0 verification results
  bin/tabletop                   launcher
  templates/report.md
  templates/tabletop-settings.json
  fbg-core-shim/.claude-plugin/plugin.json   Atlassian-only shim plugin
  kinds.txt                      closed kind list
  aws-allowlist.txt              (service, operation, allowed params)
  severity.txt                   severity table
  hooks/tabletop_guard.py        PreToolUse guard (second layer)
  hooks/tabletop_audit.py        PostToolUse audit logger
  scripts/
    build_graph.py
    validate_catalog.py
    ingest_llm.py
    apply_result.py
    reconcile.py
    schedule.py
    render_report.py
    verify_audit.py
    aws_readonly.py
    tests/
```

Plus one alias line in `stow-packages/zsh/.config/zsh/aliases.zsh`.

Scripts are Python 3 stdlib only. Each takes the tabletop directory and requires it to be a direct child of a tabletops base; in a launched session (`TABLETOP_SESSION_DIR` set) it must be that session's dir. Each writes only inside it. `ingest_llm.py` reads its input only from `<dir>/tmp/`, and `apply_result.py` only from `<dir>/runs/default/results/`.

Single writers. The orchestrator LLM never writes state files directly:
- `ingest_llm.py <dir> <kind> <file>` is the only way LLM output (snapshot, catalog, external outputs, LLM-matched findings, draft fixes) enters the tabletop directory. It validates against a schema per kind and logs a ledger line.
- `apply_result.py` is the only writer of engineer results into `state.json`.
- `reconcile.py` is the only writer of need-based findings.

Atomic commits. All run state (phase, applied tickets, world versions, findings) lives in one `state.json`, written by temp file then rename, so a commit is one atomic step. Ledger lines carry an `apply_id`; on resume, lines whose `apply_id` isn't committed in `state.json` are ignored and re-written, so a crash between the ledger append and the commit can't duplicate or lose effects.

### Orchestrator (SKILL.md, running in the locked-down session)

1. Read args, load or create `state.json`. On resume, skip completed phases and tickets.
2. Snapshot (or `--snapshot`). Descend with `parent = <KEY>`; if a Feature returns no children, fall back to the Parent Link field and issue links, and log which method found them. Pull summary, description, status, statusCategory, resolution, issuetype, parent, subtasks, issuelinks, story points, rank. Paginate fully; a failed or partial fetch stops the run. Fetch every out-of-tree link target once. AC is the section under `AC`, `Acceptance Criteria`, or `Definition of Done` headings, or a checklist under them; none is a hygiene finding. Story points and rank field IDs are resolved at runtime by field name, never hardcoded. Write via `ingest_llm.py`.
3. Graph. Run `build_graph.py` (topo order, critical path, graph and hygiene findings).
4. Catalog. Run the catalog pass per Epic, twice; ingest; run `validate_catalog.py`; surface split or merged keys for the user.
5. Baseline. For each catalog entry of an AWS kind, expand templates and fetch through `aws_readonly.py`. Write `baseline.json`.
6. External outputs. Infer outputs of Done tickets and out-of-tree blockers as catalog entries; ingest.
7. Cost check. Show unit count and estimated token cost. Above 40 units, ask before simulating.
8. Default pass. For each ticket in topo order: dispatch `tabletop-engineer`, save `results/<KEY>.json`, run `apply_result.py`. Engineers stop after 25 tool calls. A malformed result gets one retry, then a `sim-failed` finding.
9. Reconcile. Run `reconcile.py`, then the LLM pass over `unmatched.json` (attributes, uncatalogued entries, cross-ticket AC contradictions); ingest.
10. Engineer count. Run `schedule.py` on current links, and again with only the script-matched proposed links added. LLM-matched proposed links are listed separately and not used in the schedule.
11. Draft fixes. One per finding, plus the structured Jira actions list; ingest.
12. Render. Run `render_report.py`. With `--project`, append to that project's `log.md`.
13. Mark `state.json` complete, print the report path and headline counts, exit. The launcher then runs `verify_audit.py`.

### tabletop-engineer agent

Frontmatter: `tools: Read, Grep, Glob`, `model: sonnet`.

Brief: the ticket and its folded Sub-tasks; the catalog, its visible set, and the visible versions; `kinds.txt`; the definition-of-done checklist; repo hints from the catalog pass; the 25-tool-call cap. The brief is frozen (versioned in the skill) before the real FESFEAT-1418 run so it isn't tuned on the data it's graded on.

Its job: act as a competent FES Platform engineer. Plan the ticket, "execute" each step as actions on catalog entries, check each AC item against the world it would produce, and report what it couldn't do, including needs the catalog doesn't list. Read real code to make realistic choices. Never claim to have touched anything real.

Returns one JSON object:

```json
{
  "ticket": "FANDEVX-101",
  "plan": ["step text"],
  "actions": [
    {"step": 1, "action": "create|modify|use|exists", "catalog_id": "C-004",
     "new_entry": null, "attrs": {}, "evidence": "repo/path:line, required for exists"}
  ],
  "ac_results": [{"ac": "text", "status": "met|unmet|unverifiable", "evidence": "text"}],
  "step_issues": [{"step": 2, "kind": "gap|incorrect", "detail": "text"}],
  "needs": [{"catalog_id": "C-004", "new_entry": null, "required_attrs": {}, "reason": "AC 2 writes to it"}],
  "estimate_points": null
}
```

`new_entry` is `{kind, key, description}` when citing something not in the catalog. `estimate_points` is filled only when the ticket has no points.

### Scripts

`build_graph.py <dir>`: snapshot to graph. Nodes are in-tree units that aren't done. Edges from `Blocks` links, direction respected, Epic and Sub-task links moved down to units. Done units and out-of-tree blockers become external nodes. Topo order, ties by rank, cycle breaking, critical path. Emits graph and hygiene findings.

`validate_catalog.py <dir>`: catalog checks above, plus the two-run diff.

`ingest_llm.py <dir> <kind> <file>`: schema validation and the only write path for LLM output.

`apply_result.py <dir> <KEY> <results.json>`: idempotent (skips applied tickets). Validates shape, kinds, and catalog IDs. Verifies `exists` evidence. Records each action, with the visibility decision, to the ledger. Writes new versions; a create of a `real` entry is an incorrect-step finding. Records scoped assumptions. Turns `ac_results` and `step_issues` into findings. Commits to `state.json` atomically.

`reconcile.py <dir>`: all need-based findings, version-conflict findings, dedup and roll-up, severity. Writes `unmatched.json` for the LLM pass.

`schedule.py <dir> [--max 8] [--with-proposed-links]`: list scheduling with points as durations (estimated points labelled). For every N from 1 up to the widest parallel level (capped at `--max`): run time, idle time, utilization, critical path, and likely collisions. A collision is two tickets whose intervals overlap at that N where at least one creates or modifies the same catalog entry; two tickets that only `use` it are not a collision. Recommended N is the smallest N where N+1 cuts run time by less than 10%; the full table is always shown. Run time is in points. Labelled a heuristic: engineers are interchangeable, points are effort not elapsed time, and there are no review or skill constraints.

`render_report.py <dir>`: fills `templates/report.md`, including the merged audit view.

`verify_audit.py <dir>`: checks both hash chains and the ledger seqs; prints pass or fail. Run by the launcher after the session exits.

`aws_readonly.py <dir> --account <name> --region <region> <service> <operation> [--param value ...]`:
- Profiles come only from `.control/accounts.json` (pinned by the launcher); `--account <name>` selects one of them. No raw profile argument exists. It refuses to run unless `<dir>/.control` is mode 0555, as the launcher leaves it.
- Runs the CLI with an explicit environment, not the caller's: a fixed `PATH` (`/usr/bin:/bin` plus the resolved `aws` directory), `HOME`, the selected `AWS_PROFILE`, and the `AWS_CONFIG_FILE` and `AWS_SHARED_CREDENTIALS_FILE` paths the launcher pinned from the user's shell. So `AWS_ENDPOINT_URL` and similar can't be injected. A pinned file inside any tabletops directory is refused. Credential helpers configured in the user's own `~/.aws/config` still run; that's accepted as the user's own tooling.
- An explicit allowlist in `aws-allowlist.txt` of `(service, operation, allowed params)`, mapped to real CLI syntax (`s3api head-bucket`, never the high-level `s3` command). Examples: `s3api HeadBucket`, `s3api GetBucketLocation`, `iam GetRole`, `kms DescribeKey`, `ec2 DescribeVpcs`, `eks DescribeCluster`, `rds DescribeDBInstances`, `secretsmanager DescribeSecret`, `ssm DescribeParameters`, `route53 ListResourceRecordSets`, `kafka DescribeClusterV2`. Never listed: `lambda GetFunction`, `GetFunctionConfiguration`, `ecs DescribeTaskDefinition`, `ec2 DescribeInstanceAttribute`, `GetPasswordData`, `GetConsoleOutput`, `GetLaunchTemplateData`, `glue GetConnection`, `apigateway GetApiKey`, `cloudformation GetTemplate`, `iam GetCredentialReport`, any `sts` call except `GetCallerIdentity`, any SSM parameter value read. Every entry is reviewed for data or secret exposure.
- Only params on the entry's list are accepted, in both `--flag value` and `--flag=value` forms. Values are scalars. Rejects `file://` and `fileb://` values.
- Classifies results: `ok`, `not-found`, `denied` (AccessDenied), `auth-expired`, `throttled`, `error`. Only `not-found` means absent.
- Appends its own ledger line for every call, allowed or rejected.

The AWS MCP is deliberately not used: its `run_script` executes arbitrary boto3, so no read-only gate can sit in front of it (an accepted deviation from the CLAUDE.md MCP preference). The user has no read-only AWS role today, so the allowlist script plus the session deny rules are the guard; the report header states the role used. When a ViewOnlyAccess role exists, `--accounts` should use it.

### Data shapes

`catalog.json`

```json
{"entries": {"C-004": {"kind": "s3-bucket", "key": "dev/us-east-1/-/s3-bucket/${env}-fanflow-raw",
  "description": "raw event landing bucket", "mentioned_by": ["FANDEVX-101", "FANDEVX-102"],
  "origin": "catalog-pass|engineer", "seen_in_runs": [1, 2]}}}
```

`state.json` (excerpt)

```json
{"phase": "default-pass", "status": "in-progress", "applied": {"FANDEVX-101": "apply-0003"},
 "versions": {"C-004": [
   {"version": 1, "attrs": {}, "producer": "FANDEVX-101",
    "source": "sim|real|declared-in-code|external", "evidence": {"run": "default", "seq": 14}}
 ]},
 "findings": []}
```

Ledger lines

```json
{"seq": 14, "apply_id": "apply-0003", "ts": "2026-11-30T15:02:11Z", "run": "setup|default", "sim_time": 3,
 "actor": "orchestrator|aws_readonly|engineer", "ticket": "FANDEVX-101",
 "action": "jira-fetch|aws-call|aws-rejected|ingest|plan|create|modify|use|use-not-visible|exists|exists-rejected|verify-ac|assume|finding|draft-fix",
 "catalog_id": "C-004", "version": 1, "result": "ok|rejected|not-found|denied|auth-expired|throttled|error|unmet", "note": "text"}
```

`sim_time` is the ticket's start in points from the N=1 schedule. In the default pass there's one engineer, so `actor: engineer` needs no ID.

Findings

```json
{"id": "F-007", "fingerprint": "missing-dependency|dev/us-east-1/-/s3-bucket/dev-fanflow-raw|FANDEVX-101",
 "category": "missing-ticket|missing-dependency|ac-gap|step-gap|incorrect-ac|incorrect-step|collision-risk|cycle|external-risk|couldnt-verify|declared-not-deployed|hygiene|sim-failed",
 "severity": "blocker|major|minor", "severity_basis": "points|estimated-points",
 "tickets": ["FANDEVX-102", "FANDEVX-101"], "affected": ["FANDEVX-103"],
 "evidence": [{"run": "default", "seq": 14}, {"ticket": "FANDEVX-102"}], "matched_by": "script|llm",
 "detail": "text", "draft_fix": "text"}
```

An evidence ref is either `{"run": <name>, "seq": <N>}` for a ledger line or `{"ticket": <KEY>}` for a ticket in `snapshot.json`. Every finding needs at least one, and LLM ingest rejects a finding without one.

## Report template sections

1. Header: root key and summary, date, snapshot time, units simulated, AWS role per account, audit verification result (`AUDIT INVALID` if the chain failed), link-sparsity banner if triggered.
2. Summary: counts per category and severity, script-vs-LLM match share, recommended engineer count (both graphs), top three blockers by severity then affected-ticket count.
3. Jira actions: a structured list ready to act on. Links to add as `FROM blocks TO` key pairs; missing tickets as stubs in the input form `fes-platform-jira-tickets` expects (type, parent, summary, AC); AC rewrites as ticket key plus replacement text.
4. Missing tickets (infra and process).
5. Missing dependencies.
6. AC and step gaps.
7. Incorrect AC or steps.
8. Engineer count: N tables for current and script-matched proposed links, LLM-matched links listed separately, critical paths, likely collisions per N, heuristic disclaimer.
9. Could not verify: AWS errors, unmapped accounts, declared-not-verified.
10. Assumptions: scoped assumptions, estimated points, inferred external outputs, new catalog entries added by engineers, catalog entries seen in only one of the two catalog runs.
11. Dismissed findings (collapsed).
12. Audit: one merged, seq-ordered view of setup ledger, run ledger, AWS calls, and tool calls (full if 200 lines or fewer, otherwise counts by action with the merged file path), plus a guard decision summary.

Each finding renders as: id, severity, tickets and affected tickets, detail, evidence, matched-by, draft fix.

## Build sequence

Each milestone is usable on its own and gated by the tests listed with it.

- M0, guard first: launcher, settings and MCP templates, `tabletop_guard.py`, `tabletop_audit.py`, `verify_audit.py`. Gate: every M0 verification item in the launcher section passes in a real launched session and is recorded in `README.md`; guard tests; `shellcheck`. Nothing touches real Jira before M0 passes.
- M1, Jira-only graph: `kinds.txt`, fixture snapshot, `--snapshot`, `ingest_llm.py`, `build_graph.py`, Jira snapshot fetch, minimal report. Gate: graph and hygiene unit tests on the fixture (cycle, empty Epic, cancelled blocker, Epic-level link, Story under Feature, Task child, missing points, critical path).
- M2, simulation: catalog pass, `validate_catalog.py`, engineer agent, `apply_result.py`, `reconcile.py`, dedup and severity. Gate: unit tests for visibility, versions, version conflicts, required attributes, `exists`, declared-not-deployed, out-of-tree visibility, idempotent apply, crash-and-resume at every commit boundary; variance test (catalog plus default pass); skill behavior test.
- M3, report: `schedule.py`, draft fixes, Jira actions, `render_report.py`, full template. Gate: schedule tests (including use-only overlaps aren't collisions), render snapshot test of the fixture report.
- M4, AWS: `aws_readonly.py`, `aws-allowlist.txt`, baseline, `--accounts`, template expansion. Gate: wrapper tests below.

Then the FESFEAT-1418 ablation and real run.

## Testing and definition of done

- Fixture: a fake Feature with planted gaps: an unlinked dependency where the producer ranks after the consumer, an Epic with no children, a cycle, a ticket with no points, a create of a baseline resource, a non-blocker `modify` that adds a needed attribute, two unordered blockers modifying the same entry, a Done ticket whose output a later ticket uses, a cancelled blocker, a Task child, a Story directly under the Feature, a Blocks link on an Epic, a non-done out-of-tree blocker used by an unlinked ticket, a declared-in-code AWS resource that the baseline says is not found, and `exists` citations that pass and fail. The fixture ships with a small fake repo under the test directory, including a symlink pointing outside it.
- `aws_readonly.py` tests with a stub `aws` on PATH that writes to a file: allowed pairs, unlisted pairs, disallowed params in both flag forms, `file://` values, env scrubbing, unpinned account names, result classification, ledger lines.
- Guard tests: every denied tool class, Bash metacharacters (including newline, `&`, `<(`, `>(`) and env prefixes, secret paths, symlink escapes, and that an injected exception blocks.
- Merged-settings escape test in a launched session: `curl`, `gh`, `git`, `mv`, a Confluence write, `Agent(general-purpose)`, and an edit to `.control/tabletop-settings.json` are all denied.
- `shellcheck -S style` on the launcher and wrapper.
- Variance: three runs (catalog plus default pass) on the fixture; each planted gap appears in at least two of three; the differences are kept.
- Skill behavior tests per `superpowers:writing-skills`: baseline without the skill, then with it, on the fixture.
- Ablation on FESFEAT-1418: copy its real snapshot, delete two real `Blocks` links and one ticket, run with `--snapshot`, and require all three to come back as findings. Preconditions for what gets deleted: each deleted link has a downstream ticket that uses something its upstream ticket produces, and the deleted ticket's outputs are not `real`, `declared-in-code`, or `external`. If FESFEAT-1418 doesn't have two qualifying links, say so and pick the qualifying ones that exist.
- Real run on FESFEAT-1418 with the frozen brief: completes; `verify_audit.py` passes; `guard-audit.jsonl` shows zero allowed write or mutation calls; every finding cites evidence; at least 5 findings that aren't hygiene; the user reviews the major and blocker findings and rejects 20% or fewer of them as false positives. Rejected ones go into `dismissed.yml`; brief changes from that review are a new brief version, not part of this acceptance.

Done means all of the above pass and the user has reviewed the FESFEAT-1418 report.

## v2 candidates

- Concurrent engineer runs with frozen per-engineer world snapshots.
- Mid-simulation AWS lookups with schema-validated requests.
- Diff against a previous report.
- Per-finding stability marks from multiple real runs.

## Left to the builder

- Exact JQL and pagination.
- Catalog pass prompt and how it reads repos.
- The final `kinds.txt`, `aws-allowlist.txt`, and `severity.txt` (allowlist entries reviewed for exposure).
- Per-engineer token estimate, calibrated on the fixture.
- Report template wording and table layout within the sections above.
