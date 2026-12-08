#!/bin/bash
# Full unit suite on a temp DB/budget, instance code, with a production-untouched check.
cd /root/inst-v102
export ONE_OS_ROOT=/root/inst-v102 ONE_FUSED_DIR=/root/inst-v102/fused ONE_DEPLOY_ROOT=/root/inst-v102/deploys
unset ONE_DB ONE_BUDGET_FILE ONE_DATA_DIR ONE_ENABLE_AI
sig() { stat -c '%s %Y' /root/one-os/data/one.db /root/one-os/data/one-budget.json /root/one-os/fused/calls.jsonl 2>/dev/null | md5sum; }
B=$(sig)
/root/one-os/.venv/bin/python -m pytest -q -p no:cacheprovider "$@" > /tmp/oneos-run-tests.$$ 2>&1; RC=$?
tail -40 /tmp/oneos-run-tests.$$; rm -f /tmp/oneos-run-tests.$$
A=$(sig)
[ "$A" = "$B" ] && echo "PRODUCTION FILES UNTOUCHED" || echo "!!! PRODUCTION FILE CHANGED"
exit $RC
