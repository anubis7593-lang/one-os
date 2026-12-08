#!/bin/bash
# After 1号 released a change to ITSELF on production, merge that candidate patch into this repo.
#   usage: tools/merge_self_release.sh <run_id>
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd); cd "$REPO"
RID=$1
P=$(python3 - "$RID" <<'P'
import json,sys
q=json.load(open('/root/one-os/data/release-queue.json'))
m=[x for x in q if str(x['run_id'])==sys.argv[1]]
print(m[-1]['patch'] if m else '')
P
)
[ -n "$P" ] || { echo "run $RID not in release queue"; exit 1; }
git apply --check "$P" && git apply "$P"
./run_tests.sh src/tests | tail -3
git add -A && git commit -qm "Merge prod self-release (run $RID)" && git log --oneline -1
