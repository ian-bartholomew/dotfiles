# Tabletop report

$header

## Summary

$summary

## Jira actions

Changes to make in Jira, ready to copy. These are drafts, so check each one before you make it.

$jira_actions

## Missing tickets

Work that a ticket needs, but no ticket, real resource, code declaration or outside ticket provides.

$missing_tickets

## Missing dependencies

A ticket uses something another ticket makes, but Jira has no Blocks link between them. Collision risks are here too (tickets that touch the same thing with no link between them), and so are dependency cycles.

$missing_dependencies

## AC and step gaps

Acceptance criteria an engineer could not meet, and steps the ticket leaves out. Hygiene findings are here too, such as tickets with no AC or no points.

$gaps

## Incorrect AC or steps

Acceptance criteria or steps that are wrong, and code declarations that were never deployed.

$incorrect

## Engineer count

$engineer_count

## Could not verify

Things the tabletop could not check, such as AWS lookups that failed, accounts that were not mapped, and outside tickets that block this work.

$could_not_verify

## Assumptions

What the simulation took for granted. If any of these are wrong, the findings above may be wrong too.

$assumptions

## Dismissed findings

$dismissed

## Audit

$audit
