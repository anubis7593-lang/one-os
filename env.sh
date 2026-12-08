# Isolated instance environment. Source before running anything here.
export ONE_OS_ROOT=/root/inst-v102
export ONE_DB=/root/inst-v102/data/one.db
export ONE_DATA_DIR=/root/inst-v102/data
export ONE_FUSED_DIR=/root/inst-v102/fused
export ONE_CALLS_FILE=/root/inst-v102/fused/calls.jsonl
export ONE_BUDGET_FILE=/root/test-budget.json
export ONE_DEPLOY_ROOT=/root/inst-v102/deploys
export ONE_PORT=8102
PY=/root/one-os/.venv/bin/python
# The instance has no service of its own: never auto-release or restart from here.
export ONE_AUTONOMY=0
export ONE_AUTO_RELEASE=0
export ONE_DEPLOY_RUNNER=subprocess   # never create systemd units that could collide with production sites
