#!/bin/bash
# Full unit suite on a temp DB/budget, instance code, with a production-untouched check.
cd /root/inst-v102
export ONE_OS_ROOT=/root/inst-v102 ONE_FUSED_DIR=/root/inst-v102/fused ONE_DEPLOY_ROOT=/root/inst-v102/deploys
unset ONE_DB ONE_BUDGET_FILE ONE_DATA_DIR ONE_ENABLE_AI
sig() { stat -c '%s %Y' /root/one-os/data/one.db /root/one-os/data/one-budget.json /root/one-os/fused/calls.jsonl /root/test-budget.json 2>/dev/null | md5sum; }
B=$(sig)
/root/one-os/.venv/bin/python -m pytest -q -p no:cacheprovider "$@" 2>&1 | tail -40
A=$(sig)
[ "$A" = "$B" ] && echo "PROD/TEST-BUDGET FILES UNTOUCHED" || echo "!!! PRODUCTION OR TEST BUDGET FILE CHANGED"
