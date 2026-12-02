#!/usr/bin/env bash
set -euo pipefail
for t in tests/*.bats; do bats "$t"; done
