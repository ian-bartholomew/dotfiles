# Adversarial review: ticket-tabletop skill design

- Plan: docs/superpowers/specs/2026-11-30-ticket-tabletop-design.md
- Reviewed: 2026-11-30
- Rounds: 3
- Termination: round-limit-save
- Reviewers: Staff Platform Engineer (PE), Staff Software Architect (ARCH), Technical Project Manager (TPM), Codex, Antigravity (AGY)

## Findings incorporated this session

Round 1 (verdicts: PE reject, ARCH accept-with-changes, TPM accept-with-changes, Codex reject, AGY reject)

- Safety: orchestrator was unrestricted; AWS gate was prefix-based and fail-open; engineers could read secret files; lookup requests unvalidated.
- Simulation: determinism claim reworded; order-dependent detection replaced by post-pass reconciliation; normalized artifact keys; versioned artifacts; scoped assumptions; `{run, seq}` evidence; external-output inference step; `exists` evidence tightened.
- Engineer count computed on both current and proposed links, labelled heuristic.
- Real-world ticket shapes: Parent Link fallback, AC heading variants, link lifting, statusCategory handling, process needs.
- Operations: checkpoint and resume, turn caps, cost estimate, arg validation, compact engineer briefs.
- User decisions: concurrent pass and mid-run AWS lookups deferred to v2; no read-only AWS role available; FESFEAT-1418 as the real-world test.

Round 2 (verdicts: PE, ARCH, TPM, AGY accept-with-changes; Codex reject)

- Guard redesigned from an in-session marker hook to a dedicated locked-down session launched by `bin/tabletop`.
- Canonical artifact catalog with stable IDs; non-done out-of-tree outputs visible only to linked tickets; late `exists` re-checked in reconcile; scoped keys; LLM-judged attribute contradictions.
- Dedup and roll-up, fixed severity table, AWS error classification, atomic and idempotent apply.
- Build sequence M0 to M4, `--snapshot`, ablation test, false-positive target, dismissals, Stories directly under a Feature.

Round 3 (verdicts: PE reject, ARCH accept-with-changes, TPM accept-with-changes, Codex reject, AGY accept-with-changes)

- Verified that global allows merge into `--settings` (user settings hold `Bash(curl:*)`, `gh:*`, `git:*`, `mv:*`, `mcp__plugin_fbg-core_atlassian__*`). Session now launches with `--restricted`, `--strict-mcp-config`, and `dontAsk`; plugin hooks (including Honcho's) don't load.
- Read allowlist, `Agent(tabletop-engineer)` only, read-only `.control/` for settings and hash-chained audit logs, pinned AWS profiles, hooks with `"onFailure": "block"`.
- Catalog per Epic, run twice, validated; dismissals keyed on artifact key; version conflicts as collision-risk; needs carry required attributes; declared-but-not-deployed AWS resources don't satisfy needs.
- Single writers (`ingest_llm.py`, `apply_result.py`, `reconcile.py`), single `state.json` commit, critical path moved to `build_graph.py`, template expansion, use-only overlaps not collisions, cross-ticket AC comparison.
- Ablation preconditions, yield floor, false-positive rate over major and blocker only, frozen brief, tests mapped to milestones, Jira actions section, merged audit view.

Pushed back

- SendMessage resume reliability (documented behavior).
- Rank-based cycle breaking (cycle is a blocker finding regardless).
- Pinning AWS credential helpers (user's own tooling; `env -i` with a fixed PATH already applied).

## Open items carried into M0

Not documented by Claude Code and verified empirically at M0, any failure stops the build:

- Hooks defined in a `--settings` file fire, including in subagents.
- claude.ai connector servers are excluded by `--strict-mcp-config` or denied by rule.
- The fbg-core Atlassian server authenticates via `--mcp-config`.
- Personal skills and agents load under `--restricted`.

## Final verdicts

PE: reject (fixes applied, not re-reviewed) | ARCH: accept-with-changes | TPM: accept-with-changes | Codex: reject | AGY: accept-with-changes
