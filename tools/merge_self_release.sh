#!/bin/bash
# After 1号 released a change to ITSELF on production, merge that candidate patch into this repo.
# Only patches whose release actually went live (release gate result "released") are merged;
# the full suite must pass; only the patch's own files are committed.
#   usage: tools/merge_self_release.sh <run_id>
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd); cd "$REPO"
RID=$1
[ -z "$(git status --porcelain)" ] || { echo "working tree not clean — commit or stash first"; exit 1; }
read -r STATUS P < <(python3 - "$RID" <<'P'
import json, sys, os
q = json.load(open('/root/one-os/data/release-queue.json'))
m = [x for x in q if str(x['run_id']) == sys.argv[1]]
if not m:
    print("missing -"); sys.exit()
x = m[-1]
st = x.get('status')
res = os.path.join((x.get('release') or {}).get('workdir') or '', 'result.json')
if st == 'launched' and os.path.isfile(res):
    st = json.load(open(res)).get('status', 'unknown')       # released / rolled_back / rollback_unhealthy
print(st, x['patch'])
P
)
[ "$STATUS" = "released" ] || { echo "run $RID release status is '$STATUS' (not released) — not merging"; exit 1; }
git apply --check --index "$P"
git apply --index "$P"                       # stages exactly the patch's changes
if ! ./run_tests.sh src/tests; then
  echo "tests failed — reverting the merge"; git reset -q --hard HEAD; exit 1
fi
git commit -qm "Merge prod self-release (run $RID)" && git log --oneline -1
