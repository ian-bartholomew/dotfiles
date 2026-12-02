# Tabletop report

- Ticket: FAKE-1, Fanflow event pipeline
- Date: 2026-11-30
- Snapshot taken: 2026-11-30T15:00:00Z
- Units simulated: 14 of 16 (1 already done and 1 cancelled or duplicate, not simulated)
- AWS roles:
  - dev: arn:aws:sts::111111111111:assumed-role/ReadOnly/tabletop (account 111111111111, profile dev-readonly)

Audit: pending verification

## Summary

Open findings: 14. Dismissed: 1.

| category | blocker | major | minor | total |
|---|---|---|---|---|
| missing-ticket | 0 | 2 | 0 | 2 |
| missing-dependency | 0 | 4 | 0 | 4 |
| incorrect-ac | 0 | 1 | 0 | 1 |
| incorrect-step | 0 | 1 | 0 | 1 |
| collision-risk | 0 | 1 | 0 | 1 |
| cycle | 1 | 0 | 0 | 1 |
| external-risk | 1 | 1 | 0 | 2 |
| declared-not-deployed | 0 | 1 | 0 | 1 |
| hygiene | 0 | 0 | 1 | 1 |
| total | 2 | 11 | 1 | 14 |

Matched by script: 12 of 14 (86%). Matched by the LLM: 2 of 14 (14%).

Recommended engineers: 3 with the current links, 3 with the proposed links. See Engineer count for the details.

Top three blockers:

1. F-001 (blocker) cycle: dependency cycle among FAKE-21, FAKE-22.
2. F-002 (blocker) external-risk: FAKE-26 is blocked by cancelled FAKE-27.
3. F-010 (major) missing-dependency: FAKE-16 needs dev/us-east-1/-/s3-bucket/dev-events with {"encryption": "kms"}, produced by FAKE-15, which FAKE-16 does not depend on. Also affects 1 more ticket.

### Dependency graph

- Dependency edges between simulated tickets, after Epic links are expanded to each ticket: 47
- Critical path: FAKE-11, FAKE-16, FAKE-21, FAKE-22 (12 points)
- Links ignored to break cycles: FAKE-22 blocks FAKE-21
- Cycle and hygiene findings, shown in full under Missing dependencies and AC and step gaps:
  - F-001 (blocker) cycle: dependency cycle among FAKE-21, FAKE-22.
  - F-014 (minor) hygiene: FAKE-23 has no points; estimated 3.

## Jira actions

Changes to make in Jira, ready to copy. These are drafts, so check each one before you make it.

### Links to add

- FAKE-13 blocks FAKE-12
- FAKE-15 blocks FAKE-16

Links from the findings that the drafted actions leave out:

- FAKE-11 blocks FAKE-18 (F-009, matched by the LLM, so check it first)
- FAKE-15 blocks FAKE-18 (F-010)
- OUT-5 blocks FAKE-12 (F-011)

### Missing tickets to create

- Stub 1:
  - type: Task
  - parent: FAKE-1
  - summary: Create the fanflow endpoint SSM parameter in dev
  - AC:
    - /fanflow/dev/endpoint exists in dev
    - FAKE-2 reads it at deploy time

### AC rewrites

- FAKE-16:
  ```text
  - Events land in dev-events
  - The bucket uses KMS encryption, set up by FAKE-15
  ```

## Missing tickets

Work that a ticket needs, but no ticket, real resource, code declaration or outside ticket provides.

### F-012 (major) missing-ticket

- Tickets: FAKE-2
- Affected: none
- Detail: FAKE-2 needs dev/us-east-1/-/ssm-parameter//fanflow/dev/endpoint, which is declared in code but not found in AWS, and no simulated ticket creates it
- Evidence: default#3
- Matched by: script
- Draft fix:
  ```text
  type: Task
  parent: FAKE-1
  summary: Create the fanflow endpoint SSM parameter in dev
  AC:
  - /fanflow/dev/endpoint exists in dev
  - FAKE-2 reads it at deploy time
  ```
- Fingerprint: `missing-ticket|dev/us-east-1/-/ssm-parameter//fanflow/dev/endpoint|-`

### F-013 (major) missing-ticket

- Tickets: FAKE-30
- Affected: none
- Detail: FAKE-30 has no child tickets
- Evidence: FAKE-30 (Jira snapshot)
- Matched by: script
- Draft fix: none yet
- Fingerprint: `missing-ticket|empty-epic:FAKE-30|-`

## Missing dependencies

A ticket uses something another ticket makes, but Jira has no Blocks link between them. Collision risks are here too (tickets that touch the same thing with no link between them), and so are dependency cycles.

### F-001 (blocker) cycle

- Tickets: FAKE-21, FAKE-22
- Affected: none
- Detail: dependency cycle among FAKE-21, FAKE-22
- Evidence: FAKE-21 (Jira snapshot), FAKE-22 (Jira snapshot)
- Matched by: script
- Draft fix: none yet
- Fingerprint: `cycle|cycle:FAKE-21,FAKE-22|-`

### F-003 (major) collision-risk

- Tickets: FAKE-26, FAKE-24, FAKE-25
- Affected: none
- Detail: FAKE-26 sees dev/us-east-1/-/iam-role/dev-fanflow-writer from FAKE-24, FAKE-25, which do not depend on each other
- Evidence: default#24
- Matched by: script
- Draft fix: none yet
- Fingerprint: `collision-risk|dev/us-east-1/-/iam-role/dev-fanflow-writer|FAKE-24,FAKE-25`

### F-008 (major) missing-dependency

- Tickets: FAKE-12, FAKE-13
- Affected: none
- Detail: FAKE-12 needs dev/us-east-1/-/s3-bucket/${env}-fanflow-raw, produced by FAKE-13, which FAKE-12 does not depend on
- Evidence: default#6, default#8
- Matched by: script
- Draft fix: Add a link: FAKE-13 blocks FAKE-12.
- Fingerprint: `missing-dependency|dev/us-east-1/-/s3-bucket/${env}-fanflow-raw|FAKE-13`

### F-009 (major) missing-dependency

- Tickets: FAKE-18, FAKE-11
- Affected: none
- Detail: FAKE-18 needs dev/us-east-1/-/s3-bucket/dev-events, produced by FAKE-11, which FAKE-18 does not depend on
- Evidence: default#14
- Matched by: LLM
- Draft fix: none yet
- Fingerprint: `missing-dependency|dev/us-east-1/-/s3-bucket/dev-events|FAKE-11`

### F-010 (major) missing-dependency

- Tickets: FAKE-16, FAKE-15
- Affected: FAKE-18
- Detail: FAKE-16 needs dev/us-east-1/-/s3-bucket/dev-events with {"encryption": "kms"}, produced by FAKE-15, which FAKE-16 does not depend on
- Evidence: default#11, default#12, default#14
- Matched by: script
- Draft fix: none yet
- Fingerprint: `missing-dependency|dev/us-east-1/-/s3-bucket/dev-events|FAKE-15`

### F-011 (major) missing-dependency

- Tickets: FAKE-12, OUT-5
- Affected: none
- Detail: FAKE-12 needs dev/us-east-1/-/secret/dev/fanflow/api-key, produced by OUT-5, which FAKE-12 does not depend on
- Evidence: default#7
- Matched by: script
- Draft fix: none yet
- Fingerprint: `missing-dependency|dev/us-east-1/-/secret/dev/fanflow/api-key|OUT-5`

## AC and step gaps

Acceptance criteria an engineer could not meet, and steps the ticket leaves out. Hygiene findings are here too, such as tickets with no AC or no points.

### F-014 (minor) hygiene

- Tickets: FAKE-23
- Affected: none
- Detail: FAKE-23 has no points; estimated 3
- Evidence: FAKE-23 (Jira snapshot)
- Matched by: script
- Draft fix: none yet
- Fingerprint: `hygiene|estimated-points:FAKE-23|-`

## Incorrect AC or steps

Acceptance criteria or steps that are wrong, and code declarations that were never deployed.

### F-004 (major) declared-not-deployed

- Tickets: FAKE-2
- Affected: none
- Detail: dev/us-east-1/-/ssm-parameter//fanflow/dev/endpoint is declared in code but not found in AWS
- Evidence: setup#1
- Matched by: script
- Draft fix: none yet
- Fingerprint: `declared-not-deployed|dev/us-east-1/-/ssm-parameter//fanflow/dev/endpoint|-`

### F-006 (major) incorrect-ac

- Tickets: FAKE-16
- Affected: none
- Detail: AC 2 asks for KMS, but FAKE-15 builds the bucket with AES
- Evidence: FAKE-16 (Jira snapshot), FAKE-15 (Jira snapshot)
- Matched by: LLM
- Draft fix: AC 2: the events bucket uses KMS encryption, set up by FAKE-15.
- Fingerprint: `incorrect-ac|FAKE-16#2|-`

### F-007 (major) incorrect-step

- Tickets: FAKE-14
- Affected: none
- Detail: step 1 creates dev/us-east-1/-/vpc/dev-core, which already exists in AWS
- Evidence: default#9
- Matched by: script
- Draft fix: none yet
- Fingerprint: `incorrect-step|dev/us-east-1/-/vpc/dev-core|FAKE-14`

## Engineer count

Durations are story points. Some tickets have no points, so their durations are estimates.

### Current links

| N | makespan | idle | utilization | collisions |
|---|---|---|---|---|
| 1 | 35 | 0 | 100% | 0 |
| 2 | 18 | 1 | 97% | 0 |
| 3 (recommended) | 12 | 1 | 97% | 3 |
| 4 | 12 | 13 | 73% | 3 |
| 5 | 12 | 25 | 58% | 3 |
| 6 | 12 | 37 | 49% | 3 |

Critical path: 12 points (FAKE-11, FAKE-16, FAKE-21, FAKE-22).

Likely collisions at N=3:

- FAKE-13 changes and FAKE-12 uses C-004 (dev/us-east-1/-/s3-bucket/${env}-fanflow-raw), and they may run at the same time
- FAKE-15 changes and FAKE-16 uses C-005 (dev/us-east-1/-/s3-bucket/dev-events), and they may run at the same time
- FAKE-24 and FAKE-25 may run at the same time and both change C-003 (dev/us-east-1/-/iam-role/dev-fanflow-writer)

### With the proposed links

Links added for this schedule, from script-matched missing dependencies:

- FAKE-13 blocks FAKE-12
- FAKE-15 blocks FAKE-16
- FAKE-15 blocks FAKE-18

Links skipped because they would make a cycle:

None.

Links that involve a ticket outside the simulated tree are not simulated, so they are not in this schedule:

- OUT-5 blocks FAKE-12

| N | makespan | idle | utilization | collisions |
|---|---|---|---|---|
| 1 | 35 | 0 | 100% | 0 |
| 2 | 18 | 1 | 97% | 0 |
| 3 (recommended) | 14 | 7 | 83% | 1 |
| 4 | 14 | 21 | 62% | 1 |

Critical path: 14 points.

Likely collisions at N=3:

- FAKE-24 and FAKE-25 may run at the same time and both change C-003 (dev/us-east-1/-/iam-role/dev-fanflow-writer)

### LLM-matched links

These links come from LLM-matched missing dependencies. They are not included in the proposed schedule.

- FAKE-11 blocks FAKE-18 (F-009)

### How to read this

This is a rough guide, not a plan. It treats every engineer as the same, treats points as time when they really measure effort, and ignores code review and skill limits. Makespan is how long the whole job takes, idle is time engineers spend waiting for blocked work, and both are in points. Utilization is the share of engineer time spent working. The recommended N is the smallest team where one more engineer would cut the makespan by less than 10%.

## Could not verify

Things the tabletop could not check, such as AWS lookups that failed, accounts that were not mapped, and outside tickets that block this work.

### F-002 (blocker) external-risk

- Tickets: FAKE-26, FAKE-27
- Affected: none
- Detail: FAKE-26 is blocked by cancelled FAKE-27
- Evidence: FAKE-26 (Jira snapshot), FAKE-27 (Jira snapshot)
- Matched by: script
- Draft fix: none yet
- Fingerprint: `external-risk|cancelled-blocker:FAKE-27>FAKE-26|-`

### F-005 (major) external-risk

- Tickets: FAKE-11, OUT-5
- Affected: none
- Detail: FAKE-11 is blocked by out-of-tree OUT-5
- Evidence: FAKE-11 (Jira snapshot), OUT-5 (Jira snapshot)
- Matched by: script
- Draft fix: none yet
- Fingerprint: `external-risk|external-risk:OUT-5>FAKE-11|-`

## Assumptions

What the simulation took for granted. If any of these are wrong, the findings above may be wrong too.

### What engineers assumed

- FAKE-2 assumed C-007 (dev/us-east-1/-/ssm-parameter//fanflow/dev/endpoint) is ready: AC 2 reads the upstream URL from it. Evidence: default#3.
- FAKE-12 assumed C-004 (dev/us-east-1/-/s3-bucket/${env}-fanflow-raw) is ready: step 1 uses C-004 but no version of it is visible. Evidence: default#8.
- FAKE-12 assumed C-006 (dev/us-east-1/-/secret/dev/fanflow/api-key) is ready: AC 2 calls the partner API with this key. Evidence: default#7.
- FAKE-16 assumed C-005 (dev/us-east-1/-/s3-bucket/dev-events) is ready with {"encryption": "kms"}: AC 2 requires KMS encryption. Evidence: default#12.
- FAKE-18 assumed E-001 (dev/us-east-1/-/s3-bucket/processed-events) is ready: test need. Evidence: default#14.

### Estimated points

- FAKE-23: no points in Jira, so the graph used 3, the median of the pointed tickets. The engineer estimated 2, which the schedule used.

### Outputs inferred for done or outside tickets

- FAKE-17 provides C-012 (dev/us-east-1/dev-msk/kafka-topic/fanflow-events) with {"partitions": 6}, inferred from its AC.
- OUT-5 provides C-006 (dev/us-east-1/-/secret/dev/fanflow/api-key), inferred from its summary.

### Catalog entries added by engineers

- E-001 dev/us-east-1/-/s3-bucket/processed-events (s3-bucket), added by FAKE-18: bucket for processed events. The LLM matched it to C-005 (dev/us-east-1/-/s3-bucket/dev-events).

### Catalog entries seen in only one of the two catalog runs

None.

### Tickets where the two catalog runs split or merged entries differently

None.

## Dismissed findings

<details>
<summary>1 dismissed finding, listed in FAKE-1-dismissed.yml</summary>

### F-015 (minor) hygiene

- Tickets: FAKE-25
- Affected: none
- Detail: FAKE-25 has no acceptance criteria
- Evidence: FAKE-25 (Jira snapshot)
- Matched by: script
- Draft fix: none yet
- Fingerprint: `hygiene|no-ac:FAKE-25|-`

</details>

## Audit

Sources: setup is the setup ledger, default is the simulation ledger, tools is every tool call, and guard is every guard decision.

Merged log, oldest first (31 lines):

| ts | source | seq | actor/tool | action | result | note |
|---|---|---|---|---|---|---|
| 2026-11-30T15:04:00Z | guard | 1 | Bash | guard | allow | python3 scripts/build_graph.py; allowed script |
| 2026-11-30T15:04:00Z | tools | 1 | Bash | call | ok | python3 scripts/build_graph.py . |
| 2026-11-30T15:05:00Z | setup | 1 | orchestrator | exists | ok | C-007: fake-infra/main.tf:3 |
| 2026-11-30T15:05:01Z | default | 1 | engineer | use | ok | FAKE-2 C-002: visible from real |
| 2026-11-30T15:05:02Z | default | 2 | engineer | exists | ok | FAKE-2 C-011: fake-infra/main.tf:7 |
| 2026-11-30T15:05:03Z | default | 3 | engineer | assume | unmet | FAKE-2 C-007: AC 2 reads the upstream URL from it |
| 2026-11-30T15:05:04Z | default | 4 | engineer | create | ok | FAKE-11 C-005 |
| 2026-11-30T15:05:05Z | default | 5 | engineer | use | ok | FAKE-11 C-006: visible from OUT-5 |
| 2026-11-30T15:05:06Z | default | 6 | engineer | use-not-visible | unmet | FAKE-12 C-004: step 1 use: nothing visible |
| 2026-11-30T15:05:07Z | default | 7 | engineer | assume | unmet | FAKE-12 C-006: AC 2 calls the partner API with this key |
| 2026-11-30T15:05:08Z | default | 8 | engineer | assume | unmet | FAKE-12 C-004: step 1 uses C-004 but no version of it is visible |
| 2026-11-30T15:05:09Z | default | 9 | engineer | create | ok | FAKE-14 C-008 |
| 2026-11-30T15:05:10Z | default | 10 | engineer | modify | ok | FAKE-15 C-005 |
| 2026-11-30T15:05:11Z | default | 11 | engineer | use | ok | FAKE-16 C-005: visible from FAKE-11 |
| 2026-11-30T15:05:12Z | default | 12 | engineer | assume | unmet | FAKE-16 C-005: AC 2 requires KMS encryption |
| 2026-11-30T15:05:13Z | default | 13 | engineer | use | ok | FAKE-18 C-012: visible from FAKE-17 |
| 2026-11-30T15:05:14Z | default | 14 | engineer | assume | unmet | FAKE-18 E-001: test need |
| 2026-11-30T15:05:15Z | default | 15 | engineer | create | ok | FAKE-13 C-004 |
| 2026-11-30T15:05:16Z | default | 16 | engineer | create | ok | FAKE-13 C-003 |
| 2026-11-30T15:05:17Z | default | 17 | engineer | create | ok | FAKE-21 C-009 |
| 2026-11-30T15:05:18Z | default | 18 | engineer | use | ok | FAKE-22 C-009: visible from FAKE-21 |
| 2026-11-30T15:05:19Z | default | 19 | engineer | create | ok | FAKE-22 C-001 |
| 2026-11-30T15:05:20Z | default | 20 | engineer | exists-rejected | rejected | FAKE-23 C-010: escape/hosts:1: evidence resolves outside dev root |
| 2026-11-30T15:05:21Z | default | 21 | engineer | exists-rejected | rejected | FAKE-23 C-010: fake-infra/main.tf:1: line 1 does not contain 'fanflow-consumer' |
| 2026-11-30T15:05:22Z | default | 22 | engineer | modify | ok | FAKE-24 C-003 |
| 2026-11-30T15:05:23Z | default | 23 | engineer | modify | ok | FAKE-25 C-003 |
| 2026-11-30T15:05:24Z | default | 24 | engineer | use | ok | FAKE-26 C-003: visible from FAKE-24, FAKE-25 |
| 2026-11-30T15:05:25Z | setup | 2 | orchestrator | ingest |  | llm-findings state.json |
| 2026-11-30T15:05:26Z | setup | 3 | orchestrator | ingest |  | draft-fixes state.json |
| 2026-11-30T15:06:00Z | tools | 2 | Agent | call | ok | ticket-tabletop:tabletop-engineer Simulate FAKE-12 |
| 2026-11-30T15:06:30Z | guard | 2 | Bash | guard | deny | [tabletop-engineer] curl https://example.com; curl is not allowed |

Guard decisions: 1 allowed, 1 denied.

| tool | reason | denied |
|---|---|---|
| Bash | curl is not allowed | 1 |
