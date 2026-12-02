# Plan: Add a shellcheck job to CI

## Context

This repo has two bash scripts in `scripts/` and a CI workflow that runs the bats tests. Nothing lints the scripts, and last month a quoting bug in a script that has since been deleted reached main. We want shellcheck to block PRs that add new warnings.

## Scope

In: a new `lint` job in `.github/workflows/ci.yml` that runs shellcheck on every `*.sh` file under `scripts/`.
Out: fixing style-level findings in existing scripts beyond what's needed to pass, linting anything outside `scripts/`, and branch protection changes (the repo admin adds `lint` as a required check after it's green on main for a week).

## Change

Add this job to `.github/workflows/ci.yml`, alongside `test`:

```yaml
  lint:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@v4
      - run: shellcheck --version
      - run: shellcheck -S style scripts/*.sh
```

`ubuntu-24.04` runners ship shellcheck preinstalled, and the `--version` step records which version ran. `scripts/*.sh` matches the two current scripts (`test.sh`, `backup.sh`); there are no subdirectories. Both scripts pass `shellcheck -S style` locally today (shellcheck 0.10.0), so the job starts green.

## Verification

1. Run `shellcheck -S style scripts/*.sh` locally: exit 0.
2. Open the PR; confirm the `lint` job runs and passes.
3. Push a throwaway commit to the PR adding an unquoted `$1` to `backup.sh`; confirm `lint` fails with SC2086; drop the commit.

## Rollback

Delete the `lint` job from the workflow in a follow-up PR. Nothing else depends on it, and it isn't a required check yet.

## Owner and timing

The author owns the PR and the one-week watch. About 30 minutes of work.
