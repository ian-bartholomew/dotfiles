#!/usr/bin/env bash
set -euo pipefail
src="${1:?usage: backup.sh <dir>}"
tar -czf "backup-$(date +%Y%m%d).tgz" "$src"
