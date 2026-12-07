"""Prove this instance cannot write production files.
Loads every module with the instance env, does a zero-cost budget
reserve/settle round trip, then checks production files are untouched."""
import os, sys, hashlib, json
ROOT = os.environ["ONE_OS_ROOT"]; assert ROOT != "/root/one-os"
PROD = ["/root/one-os/data/one.db", "/root/one-os/data/one-budget.json",
        "/root/one-os/data/one-change-log.jsonl", "/root/one-os/data/one-history.json",
        "/root/one-os/fused/calls.jsonl"]
def sig(p):
    try: st = os.stat(p); return (st.st_size, st.st_mtime_ns)
    except FileNotFoundError: return None
before = {p: sig(p) for p in PROD}
sys.path.insert(0, ROOT)
from src import db, gateway, deploy, dispatch, codex_client
fused = gateway._load_fused()
r4 = fused.r4enforce
checks = {
  "db.DB": str(db.DB), "budget_file(db)": str(db.budget_file_path()),
  "r4.BUDGET_FILE": r4.BUDGET_FILE, "r4.CHANGELOG": r4.CHANGELOG_FILE,
  "r4.HISTORY": r4.HISTORY_FILE, "fused module": fused.__file__,
  "deploy.DEPLOY_ROOT": str(deploy.DEPLOY_ROOT), "dispatch": dispatch.__file__,
}
for k, v in checks.items():
    ok = v.startswith(ROOT) or v == os.environ["ONE_BUDGET_FILE"]
    print(("OK  " if ok else "FAIL"), k, v); assert ok, k
rid, reserved, allowed = r4.budget_reserve([{"role": "user", "content": "probe"}], 1)
print("settle:", r4.budget_settle(rid, "none"))
assert db.read_global_budget().get("error") is None
after = {p: sig(p) for p in PROD}
changed = [p for p in PROD if before[p] != after[p]]
print("production files changed:", changed); assert not changed
print("ISOLATION PROBE PASSED")
