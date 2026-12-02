# Plan: Enable pg_stat_statements on orders-prod and retire the legacy exports bucket

## Context

The orders team needs query-level latency data for the p99 regression they've been chasing since October. Aurora's `pg_stat_statements` gives us that. While we're in the module, we'll also retire `orders-exports-legacy-prod`, which the nightly export job stopped writing to when it moved to the new data lake bucket.

## Changes

1. In `main.tf`, add `{ name = "shared_preload_libraries", value = "pg_stat_statements", apply_method = "pending-reboot" }` to `db_cluster_parameter_group_parameters`.
2. In the same PR, add a `postgresql_extension` resource that runs `CREATE EXTENSION pg_stat_statements` against the `orders` database.
3. Delete the `aws_s3_bucket.orders_exports_legacy` resource and set `force_destroy = true` first so the apply can empty it.
4. Merge and let the pipeline apply to prod.

The module already sets `apply_immediately = true`, so the parameter change takes effect on apply and no reboot window is needed.

## Rollout

Single PR, applied to prod during business hours on Tuesday. The DB credentials for the `postgresql` provider go in `terraform.tfvars` for now; we'll move them to Secrets Manager in a follow-up.

## Success criteria

The orders team is happy with the new data.

## Rollback

Revert the PR.
