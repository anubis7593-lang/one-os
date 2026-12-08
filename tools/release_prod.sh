#!/bin/bash
# Release this repo's HEAD to production through the release gate (src/release.py):
# staging suite on a production copy, backup, swap, restart, health check, auto-rollback.
#   usage: tools/release_prod.sh                      # normal release
#          tools/release_prod.sh "reason"             # operator release (patch touches files in src/guard.py)
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
cd "$REPO"
[ -z "$(git status --porcelain -- src fused)" ] || { echo "uncommitted changes in src/ or fused/ — commit first"; exit 1; }
PATCH=$(tools/make_prod_patch.sh)
[ -s "$PATCH" ] || { echo "production already equals HEAD; nothing to release"; exit 0; }
ARGS=("$PATCH"); [ $# -ge 1 ] && ARGS+=(--operator-override-locks "$1")
env -u ONE_BUDGET_FILE -u ONE_DATA_DIR -u ONE_DEPLOY_ROOT \
  ONE_OS_ROOT=/root/one-os ONE_DB=/root/one-os/data/one.db ONE_FUSED_DIR=/root/one-os/fused \
  /root/one-os/.venv/bin/python -m src.release "${ARGS[@]}"
cp STATUS.md /root/one-os/STATUS.md
