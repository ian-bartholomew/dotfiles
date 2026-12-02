# Plan: Move bet-settlement notifications onto an SQS queue

## Context

The settlement service calls the notification service synchronously after each settled bet. When notifications are slow (p99 2.4s during NFL Sundays), settlement backs up. We'll put an SQS queue between them so settlement publishes and moves on.

## Decisions

- SQS standard queue, not Kafka and not SQS FIFO. Decided 2026-11-10 with the settlement and notifications leads (ADR-0012). Peak volume is about 90 messages/s, nobody on either team operates Kafka, and notifications are idempotent on `bet_id`, so ordering and duplicates don't matter.
- At-least-once delivery is acceptable for the same reason. Exactly-once is out of scope.

## Design

1. Terraform: an `aws_sqs_queue` `settlement-notifications` plus a dead-letter queue, `maxReceiveCount = 5`, 4-day retention on the DLQ, SSE with the account's default SQS key.
2. Settlement publishes `{bet_id, user_id, outcome, settled_at}` after the settlement transaction commits.
3. Notifications runs a consumer (long polling, batch of 10, visibility timeout 60s; the slowest send is 20s).
4. Alarm on DLQ depth > 0 and on `ApproximateAgeOfOldestMessage` > 300s, routed to the notifications on-call.

## Rollout

Behind the `async_settlement_notifications` flag. Dual-path for one week in perf: publish to SQS and keep the sync call, compare delivery counts per hour. Then flip the flag in prod for 10% of traffic, then 100%, a day apart.

## Rollback

Turn the flag off; settlement goes back to the sync call. Messages left in the queue are drained by the consumer, and duplicates are harmless.

## Success criteria

Settlement p99 latency during the next NFL Sunday under 300ms (from 2.6s today), and zero notifications lost (hourly delivery count matches settled-bet count).
