"""Item 5: E01-E08 verification + wiring tests (zero token, zero model calls).

Proves, on the v78 code, the four candidate fixes and the wiring they enable:
  E05 -- sandbox env is scrubbed (no ONE_* production paths leak into the
         snippet subprocess) and the trivial getattr bypass is refused;
         the pass/fail/banned triad and the regression gate still work.
  E02 -- the dispatch hook and sync_failures share one canonical failure
         title, so a repeated failure accumulates strikes and sync
         recognises hook-recorded rows instead of duplicating them.
  E08 -- a version with no file manifest cannot be marked verified and
         cannot verify as a rollback target; the auto-record hook still
         creates versions with a real manifest.
  E01 -- the audit no longer false-positives on its own seed narrative
         (A3) or on MAF turn caps (A6).
  Wiring -- the dispatch finish hook uses the canonical title (source pin).

Follow-up (2026-12-05, same file -- the three decided fixes):
  N4 -- should_stop is wired into the dispatch pre-check: a 3-strike
        same-cause sequence stops a dispatch (explicit ValueError ->
        422, no run row, no orphan tasks); a non-matching sequence
        does not; the stopped dispatch is visible (422 text + the
        3-strike record + chat-path event row).
  Fix 2 -- the strike key drops the version component: the same cause
        across two versions accumulates strikes 1/2/3; different
        causes do not accumulate together.
  F9 -- a gate-collection failure (0 passed / 0 failed, or no gate at
        all) maps to the fail-closed needs_human_review branch;
        generate_reproduction runs only when collection succeeded;
        collection success + gate failure keeps the old behaviour.

Run: pytest -q src/tests/test_item5_evolution_wiring.py  (dev layout)
      pytest -q tests/test_item5_evolution_wiring.py     (gate layout)
In-memory DB only; sandbox workdirs go under pytest's tmp_path via
ONE_SANDBOX_ROOT. The create_dispatch tests point src.db at a scratch
DB + budget file (v67 pattern). No production paths are touched.
"""
import hashlib
import json
import os
import sqlite3
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _c in (_HERE.parent / "src", _HERE.parent):
    if (_c / "review.py").is_file():
        sys.path.insert(0, str(_c.parent))
        break
else:
    raise ImportError("找不到 src/review.py（门禁布局或开发布局都不对）")

import pytest  # noqa: E402

# Env defaults BEFORE any src import (v67 pattern): dispatch pulls in
# gateway/codex_client/deploy/maf at import time.
os.environ.setdefault("ONE_ENABLE_AI", "yes")
os.environ.setdefault("ONE_FUSED_DIR", str(_HERE / "fake-fused"))
os.environ.setdefault("ONE_TOKEN", "")

from src import evolution as evo  # noqa: E402

# create_dispatch tests need the dispatch module (v67 pattern: same env
# defaults, same scratch-DB helper). Importing dispatch pulls in
# gateway/codex_client/deploy/maf -- import-only, no model calls.
from src import db as _db  # noqa: E402
from src.dispatch import create_dispatch  # noqa: E402


DDL = """
CREATE TABLE evolution_settings(engine TEXT PRIMARY KEY, enabled INTEGER, updated TEXT);
CREATE TABLE evolution_audits(id INTEGER PRIMARY KEY, engine TEXT, summary_json TEXT,
    findings_json TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE evolution_versions(id INTEGER PRIMARY KEY, project_id INTEGER, version TEXT,
    target_id INTEGER, deploy_run_id INTEGER, note TEXT, manifest_json TEXT,
    verified INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE evolution_sandbox_runs(id INTEGER PRIMARY KEY, kind TEXT, workdir TEXT,
    status TEXT, summary_json TEXT, evidence_json TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE iteration_records(id INTEGER PRIMARY KEY, version TEXT, version_no INTEGER,
    category TEXT, title TEXT, kind TEXT, status TEXT, sections_json TEXT,
    source TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE dispatch_runs(id INTEGER PRIMARY KEY, project_id INTEGER, status TEXT,
    error TEXT, used_tokens INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE tasks(id INTEGER PRIMARY KEY, project_id INTEGER, dept TEXT, title TEXT,
    status TEXT, result TEXT, attempts INTEGER, assignee TEXT,
    created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE deploy_runs(id INTEGER PRIMARY KEY, target_id INTEGER, project_id INTEGER,
    version TEXT, status TEXT, evidence_json TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP,
    finished TEXT);
CREATE TABLE deploy_targets(id INTEGER PRIMARY KEY, project_id INTEGER, kind TEXT,
    name TEXT, slug TEXT, target_path TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE review_tests(id INTEGER PRIMARY KEY, project_id INTEGER, task_id INTEGER,
    status TEXT, last_error TEXT, verdict TEXT);
CREATE TABLE project_assignments(id INTEGER PRIMARY KEY, project_id INTEGER, run_id INTEGER,
    model_id TEXT, position TEXT, status TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP,
    finished TEXT);
CREATE TABLE rules(id INTEGER PRIMARY KEY, body TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE knowledge(id INTEGER PRIMARY KEY, project_id INTEGER, title TEXT, body TEXT,
    scope TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE employees(id INTEGER PRIMARY KEY, dept TEXT, position TEXT, model_id TEXT,
    state TEXT);
CREATE TABLE planned_posts(id INTEGER PRIMARY KEY, status TEXT);
CREATE TABLE pending_tasks(id INTEGER PRIMARY KEY, title TEXT, detail TEXT,
    category TEXT, status TEXT, source TEXT, project_id INTEGER,
    created TEXT DEFAULT CURRENT_TIMESTAMP);
"""


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(DDL)
    c.commit()
    yield c
    c.close()


@pytest.fixture
def e05_on(conn, tmp_path, monkeypatch):
    """E05 enabled, sandbox rooted under tmp_path."""
    monkeypatch.setenv("ONE_SANDBOX_ROOT", str(tmp_path / "sandbox"))
    evo.set_enabled(conn, "E05", True)
    conn.commit()
    yield conn


def _enable(conn, engine):
    evo.set_enabled(conn, engine, True)
    conn.commit()


# ================================================================ E05

def test_e05_sandbox_env_scrubbed(e05_on, monkeypatch):
    """Item-5 probe, now fixed: a snippet must NOT see production paths.
    Baseline v78 printed ONE_DB=/root/.../one.db (subprocess inherited
    the service env and `os` is not a banned module). The test sets the
    production-like vars on the parent first: without them the test
    would pass vacuously on the baseline (no leak to observe)."""
    for k, v in (("ONE_DB", "/tmp/fake-prod/one.db"),
                 ("ONE_OS_ROOT", "/tmp/fake-prod"),
                 ("ONE_BUDGET_FILE", "/tmp/fake-prod/one-budget.json"),
                 ("ONE_DEPLOY_ROOT", "/tmp/fake-prod/deploys"),
                 ("ONE_FUSED_DIR", "/tmp/fake-prod/fused"),
                 ("ONE_TOKEN", "fake-token")):
        monkeypatch.setenv(k, v)
    code = ("import os\n"
            "for k in ('ONE_DB', 'ONE_OS_ROOT', 'ONE_BUDGET_FILE',\n"
            "          'ONE_DEPLOY_ROOT', 'ONE_FUSED_DIR', 'ONE_TOKEN'):\n"
            "    print(k + '=' + str(os.environ.get(k)))\n")
    row = evo.run_sandbox(e05_on, "script", code)
    ev = json.loads(row["evidence_json"])
    assert row["status"] == "pass", ev
    for k in ("ONE_DB", "ONE_OS_ROOT", "ONE_BUDGET_FILE",
              "ONE_DEPLOY_ROOT", "ONE_FUSED_DIR", "ONE_TOKEN"):
        assert (k + "=None") in ev["stdout"], ev["stdout"]


def test_e05_getattr_bypass_refused(e05_on, tmp_path):
    """The demonstrated one-line AST-guard bypass must be refused before
    it runs. Baseline v78 executed it (rc 0) and the marker file appeared."""
    marker = tmp_path / "escape-proof.txt"
    code = ("import os\n"
            "f = getattr(os, 'sys' + 'tem')\n"
            "f('echo ESCAPED > %s')\n" % marker)
    with pytest.raises(ValueError, match="getattr"):
        evo.run_sandbox(e05_on, "script", code)
    assert not marker.exists()


def test_e05_sandbox_triad_still_works(e05_on):
    """Pass / fail / banned-module behaviour is unchanged by the fix."""
    assert evo.run_sandbox(e05_on, "pytest",
                           "def test_ok():\n    assert 1 + 1 == 2\n")["status"] == "pass"
    assert evo.run_sandbox(e05_on, "pytest",
                           "def test_bad():\n    assert 1 == 2\n")["status"] == "fail"
    with pytest.raises(ValueError, match="禁用模块"):
        evo.run_sandbox(e05_on, "pytest",
                        "import subprocess\ndef test_x():\n    assert True\n")
    # switch off again: all three E05 entries refuse
    evo.set_enabled(e05_on, "E05", False)
    e05_on.commit()
    with pytest.raises(ValueError, match="未启用"):
        evo.run_sandbox(e05_on, "pytest", "def test_x():\n    assert True\n")


def test_e05_gate_passes_with_scrubbed_env(e05_on):
    """The regression gate still passes 16/16 on its own tree when the
    gate subprocess runs with the scrubbed env (no ONE_* leak)."""
    build_dir = str(evo._src_dir())
    res = evo.run_regression_gate(e05_on, build_dir)
    assert res["pass"] is True, res["evidence"][-2000:]
    assert res["passed"] == 16 and res["failed"] == 0, res


# ================================================================ E02

def test_e02_hook_and_sync_share_canonical_title(conn):
    """F4+F5: hook title == sync title for the same failed run, so the
    second sighting bumps strikes instead of opening a duplicate row.
    Baseline: hook wrote '派单轮次 #92 failed', sync wrote
    '派单轮次 #92：原因未明' -- two rows, strikes stuck at 1."""
    conn.execute("INSERT INTO dispatch_runs(id, project_id, status, error, used_tokens)"
                 " VALUES (92, 1, 'failed', '前置任务 blocked', 360998)")
    conn.commit()
    assert evo.dispatch_failure_title("failed") == "派单轮次 failed"
    r1 = evo.record_failure(conn, "部门执行", evo.dispatch_failure_title("failed"),
                            "前置任务 blocked", evidence="run_id=92")
    assert (r1["strikes"], r1["stop"]) == (1, False)
    res = evo.sync_failures(conn)
    assert res["already_known"] == 1, res
    assert res["recorded"] == 0, res
    rows = conn.execute("SELECT * FROM iteration_records"
                        " WHERE title='派单轮次 failed'").fetchall()
    assert len(rows) == 1
    assert evo.failure_strikes(conn, "v78", "部门执行", "派单轮次 failed") == 1
    assert evo.should_stop(conn, "v78", "部门执行", "派单轮次 failed") is False
    # A second sweep is a no-op for strikes: reconciliation must not
    # count as a new sighting (two syncs alone used to reach 3 strikes).
    res2 = evo.sync_failures(conn)
    assert res2 == {"recorded": 0, "already_known": 1, "stopped": []}, res2
    assert evo.failure_strikes(conn, "v78", "部门执行", "派单轮次 failed") == 1


def test_e02_three_strikes_stop(conn):
    """Same (category, title) three times -> stop=True.
    The mechanism works when the key is held constant; the per-run
    title was what prevented it ever firing in production. (Follow-up:
    the key no longer includes the version either -- see
    test_strike_key_ignores_version.)"""
    title = "ITEM5-TEST 派单轮次 failed"
    r = [evo.record_failure(conn, "部门执行", title, "problem %d" % i)
         for i in (1, 2, 3)]
    assert [x["strikes"] for x in r] == [1, 2, 3]
    assert r[0]["stop"] is False and r[1]["stop"] is False
    assert r[2]["stop"] is True
    assert evo.should_stop(conn, "v78", "部门执行", title) is True


def test_dispatch_hook_uses_canonical_title():
    """Source pin: the dispatch finish hook must call
    dispatch_failure_title(status), not format a per-run title.
    Baseline dispatch.py contains the per-run format string."""
    src = (evo._src_dir() / "dispatch.py").read_text(encoding="utf-8")
    assert '"派单轮次 #%d %s" % (run_id, status)' not in src
    assert "dispatch_failure_title(status)" in src


# ================================================================ E08

def _mk_success_run(conn, run_id, version="20261201-002414"):
    conn.execute("INSERT OR IGNORE INTO deploy_targets(id, project_id, kind, name, target_path)"
                 " VALUES (1, 1, 'self', 'ONE-OS 自部署', '/root/one-os/deploys/1/ONE-OS')")
    conn.execute("INSERT INTO deploy_runs(id, target_id, project_id, version, status)"
                 " VALUES (?, 1, 1, ?, 'success')", (run_id, version))
    conn.commit()


def test_e08_mark_verified_refuses_empty_manifest(conn):
    """F10: a version recorded with no manifest cannot be marked
    verified. Baseline: verified=1 on manifest {}, and it became the
    rollback target that verifies vacuously."""
    _enable(conn, "E08")
    _mk_success_run(conn, 2)
    row = evo.record_version(conn, 1, "20261201-002414", 1, 2, note="item5-test")
    assert json.loads(row["manifest_json"]) == {}
    with pytest.raises(ValueError, match="文件清单"):
        evo.mark_verified(conn, row["id"], evidence="item5-test")
    assert evo.last_good_version(conn, 1)[0] is None
    # ...but a version WITH a manifest verifies normally.
    _mk_success_run(conn, 3, version="20261201-002415")
    row2 = evo.record_version(conn, 1, "20261201-002415", 1, 3,
                              manifest={"dispatch.py": "0" * 32})
    assert evo.mark_verified(conn, row2["id"], evidence="item5-test")["verified"] == 1
    assert evo.last_good_version(conn, 1)[0]["id"] == row2["id"]


def test_e08_verify_rollback_refuses_empty_manifest(conn):
    """F10 (second half): verify_rollback on an empty-manifest target
    must return verified=False, not the vacuous True of zero files."""
    _enable(conn, "E08")
    conn.execute("INSERT OR IGNORE INTO deploy_targets(id, project_id, kind, name, target_path)"
                 " VALUES (1, 1, 'self', 'ONE-OS 自部署', '/root/one-os/deploys/1/ONE-OS')")
    conn.execute("INSERT INTO deploy_runs(id, target_id, project_id, version, status)"
                 " VALUES (4, 1, 1, '20261201-002416', 'rolled_back')")
    conn.execute("INSERT INTO evolution_versions(project_id, version, target_id,"
                 " deploy_run_id, note, manifest_json, verified)"
                 " VALUES (1, '20261201-002416', 1, 4, 'item5-test', '{}', 1)")
    conn.commit()
    vid = conn.execute("SELECT id FROM evolution_versions").fetchone()[0]
    res = evo.verify_rollback(conn, 1, 4, target_version_id=vid)
    assert res["verified"] is False, res
    assert "清单" in res.get("reason", ""), res


def test_e08_record_deploy_version_builds_real_manifest(conn, tmp_path):
    """The deploy auto-record hook creates a version whose manifest is
    the real file-md5 list (149 files on the production tree), not {}."""
    _enable(conn, "E08")
    root = tmp_path / "osroot"
    (root / "src" / "sub").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (root / "src" / "sub" / "b.py").write_text("y = 2\n", encoding="utf-8")
    _mk_success_run(conn, 5, version="20261201-002417")
    ok, row = evo.record_deploy_version(conn, 5, src_root=str(root))
    assert ok is True, row
    manifest = json.loads(row["manifest_json"])
    assert manifest["a.py"] == hashlib.md5(b"x = 1\n").hexdigest()
    assert manifest["sub/b.py"] == hashlib.md5(b"y = 2\n").hexdigest()
    assert row["verified"] == 0


# ================================================================ E01

def test_e01_audit_no_self_reference(conn):
    """F2+F3: on the v78 tree the audit must not flag its own seed
    narrative (A3: iteration_seed.py:444) or MAF turn caps (A6:
    HANDOFF/GROUP_CHAT/MAGENTIC_MAX_ROUNDS). Baseline fails both."""
    res = evo.run_audit(conn)
    by_id = {ch["id"]: ch for ch in res["checks"]}
    assert by_id["A3"]["pass"] is True, by_id["A3"]["evidence"]
    assert by_id["A6"]["pass"] is True, by_id["A6"]["evidence"]
    assert res["summary"]["checks"] == 12
    assert res["summary"]["passed"] == 12, res["summary"]


# ================================================================ 跟进修复 2：打击键去掉版本

def test_strike_key_ignores_version(conn):
    """Fix 2: the same cause across two versions accumulates strikes
    1/2/3. Baseline v78 keyed by (version, category, title): a v77
    record + two v78 records stayed three rows at 1 strike each and
    should_stop was False on every version -- the measured v78 state
    (runs 79/80/81/82/91 hook titles all strikes 0)."""
    title = "ITEM5-TEST 跨版本同因"
    r1 = evo.record_failure(conn, "部门执行", title, "problem v77",
                            version="v77", version_no=77)
    r2 = evo.record_failure(conn, "部门执行", title, "problem v78",
                            version="v78", version_no=78)
    r3 = evo.record_failure(conn, "部门执行", title, "problem v78 again",
                            version="v78", version_no=78)
    assert [x["strikes"] for x in (r1, r2, r3)] == [1, 2, 3]
    assert r3["stop"] is True
    assert r1["id"] == r2["id"] == r3["id"]
    rows = conn.execute("SELECT * FROM iteration_records WHERE title=?",
                        (title,)).fetchall()
    assert len(rows) == 1
    # The version argument is now ignored by the query: every version
    # sees the same accumulated count.
    assert evo.should_stop(conn, "v78", "部门执行", title) is True
    assert evo.should_stop(conn, "v77", "部门执行", title) is True
    assert evo.failure_strikes(conn, "v99", "部门执行", title) == 3


def test_strike_key_different_causes_do_not_merge(conn):
    """Fix 2 guard: dropping the version must not merge unrelated
    failures -- different causes still count separately."""
    a = [evo.record_failure(conn, "部门执行", "ITEM5-TEST 原因甲", "p%d" % i)
         for i in (1, 2)]
    b = [evo.record_failure(conn, "部门执行", "ITEM5-TEST 原因乙", "p%d" % i)
         for i in (1, 2)]
    assert [x["strikes"] for x in a] == [1, 2]
    assert [x["strikes"] for x in b] == [1, 2]
    assert evo.should_stop(conn, "v78", "部门执行", "ITEM5-TEST 原因甲") is False
    assert evo.should_stop(conn, "v78", "部门执行", "ITEM5-TEST 原因乙") is False


# ================================================================ 跟进修复 N4：should_stop 接入派单前检查

def _tmp_db(monkeypatch, tmp_path, total=16000000, used=0):
    """Point src.db at a scratch DB + budget file (v67 pattern)."""
    monkeypatch.setattr(_db, "DB", tmp_path / "one.db")
    _db.init()
    (tmp_path / "one-budget.json").write_text(
        json.dumps({"budget": total, "used": used}), encoding="utf-8")


def _three_dispatch_strikes(c):
    """Drive the dispatch-failure key to 3 strikes via the canonical hook
    title. The literal is used deliberately (not dispatch_failure_title):
    that helper does not exist on the v78 baseline, and these tests must
    fail on red for the N4 reason (no gate), not for a missing helper.
    The green run proves the helper produces exactly this title
    (test_e02_hook_and_sync_share_canonical_title)."""
    for i in (1, 2, 3):
        evo.record_failure(c, "部门执行", "派单轮次 failed",
                           "前置任务 blocked %d" % i, evidence="run_id=%d" % (90 + i))


def test_n4_three_strikes_stop_dispatch(monkeypatch, tmp_path):
    """N4: a 3-strike same-cause sequence stops a dispatch -- before any
    project/run row is created, so no orphan tasks are created. The
    refusal is explicit (ValueError naming the record; the endpoint
    maps it to 422) and visible in the DB: the 3-strike iteration
    record is the audit row. Baseline v78 has no gate: create_dispatch
    succeeds and creates the run."""
    _tmp_db(monkeypatch, tmp_path)
    with _db.db() as c:
        _three_dispatch_strikes(c)
        assert evo.should_stop(c, "v78", "部门执行", "派单轮次 failed") is True
        with pytest.raises(ValueError, match="已达 3 次"):
            create_dispatch(c, "加一个功能：测试三振拦派单", budget_tokens=100000)
        assert c.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM dispatch_runs").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
        row = c.execute("SELECT * FROM iteration_records WHERE title='派单轮次 failed'").fetchone()
        assert row is not None and "已达 3 次" in (row["sections_json"] or "")


def test_n4_non_matching_strikes_do_not_stop_dispatch(monkeypatch, tmp_path):
    """N4 guard: strikes on a DIFFERENT cause (3 deploy failures) and
    only 2 strikes on the dispatch cause do not stop a dispatch."""
    _tmp_db(monkeypatch, tmp_path)
    with _db.db() as c:
        for i in (1, 2, 3):
            evo.record_failure(c, "部署/上线", "ITEM5-TEST 部署失败", "deploy %d" % i)
        for i in (1, 2):
            evo.record_failure(c, "部门执行", "派单轮次 failed", "p %d" % i)
        rid, pid, tmpl = create_dispatch(c, "加一个功能：测试非同因不停派",
                                         budget_tokens=100000)
        assert rid and pid and tmpl == "功能上线"
        row = c.execute("SELECT status FROM dispatch_runs WHERE id=?", (rid,)).fetchone()
        assert row["status"] == "running"


def test_n4_check_helper_contract(conn):
    """N4 helper contract (the resume gate): check_dispatch_allowed
    raises naming the 3-strike record after 3 dispatch failures, and
    passes otherwise. Resume callers (Area 2 resume_dispatch, which
    does not exist in v78) must consult this helper before flipping a
    run back to running -- the helper is the single choke point.
    Baseline v78 has no such helper (AttributeError)."""
    assert evo.check_dispatch_allowed(conn) is None
    assert evo.dispatch_stopped_reason(conn) is None
    _three_dispatch_strikes(conn)
    with pytest.raises(ValueError, match="已达 3 次"):
        evo.check_dispatch_allowed(conn)
    reason = evo.dispatch_stopped_reason(conn)
    assert reason is not None
    assert "派单轮次 failed" in reason and "记录 #" in reason


# ================================================================ 跟进修复 F9：门禁收集失败不进 needs_reproduction

def _mk_post_deploy_run(conn, run_id, target_path):
    conn.execute("INSERT OR IGNORE INTO deploy_targets(id, project_id, kind, name, target_path)"
                 " VALUES (1, 1, 'self', 'ONE-OS 自部署', ?)", (target_path,))
    conn.execute("INSERT INTO deploy_runs(id, target_id, project_id, version, status)"
                 " VALUES (?, 1, 1, '20261201-002418', 'success')", (run_id,))
    conn.commit()


def test_f9_collection_failure_goes_to_human_review(conn, tmp_path, monkeypatch):
    """F9: gate 0 passed / 0 failed (collection failed on a
    mixed-version tree -- the deploy-run-#2 shape) maps to the
    fail-closed human-review branch -- never needs_reproduction, and
    generate_reproduction is never attempted (a spy raises if called).
    Baseline v78 returns needs_reproduction."""
    build = tmp_path / "build"
    build.mkdir()
    # target_path is the PARENT of "build": post_deploy_check looks for
    # target_path/"build" as the gate dir. (Passing the build dir itself
    # would make the gate path miss and test the no-gate branch instead.)
    _mk_post_deploy_run(conn, 20, str(tmp_path))
    calls = {"gate": 0, "repro": 0}

    def fake_gate(c, build_dir, enforce_toggle=True):
        calls["gate"] += 1
        return {"pass": False, "passed": 0, "failed": 0,
                "evidence": "ERROR: collection failed: ModuleNotFoundError",
                "workdir": str(tmp_path)}

    def spy_repro(*a, **k):
        calls["repro"] += 1
        raise AssertionError("generate_reproduction must not run on a collection failure")

    monkeypatch.setattr(evo, "run_regression_gate", fake_gate)
    monkeypatch.setattr(evo, "generate_reproduction", spy_repro)
    res = evo.post_deploy_check(conn, 1, 20, probe=False, enforce_toggle=False)
    assert res["branch"] == "needs_human_review", res
    assert calls == {"gate": 1, "repro": 0}, calls
    assert res["gate"] == {"passed": 0, "failed": 0}, res
    assert evo.latest_e07_audit_for_run(conn, 20)["summary"]["branch"] == "needs_human_review"
    rows = conn.execute("SELECT * FROM iteration_records"
                        " WHERE title LIKE '部署运行 #20 部署后判定%'").fetchall()
    assert len(rows) == 1 and "needs_human_review" in rows[0]["title"]


def test_f9_missing_build_dir_goes_to_human_review(conn):
    """F9 (second input): no build dir at all -- the gate never runs --
    is the same fail-closed human-review branch, not needs_reproduction.
    Baseline v78 returns needs_reproduction."""
    _mk_post_deploy_run(conn, 21, "/nonexistent/build-dir-item5-test")
    res = evo.post_deploy_check(conn, 1, 21, probe=False, enforce_toggle=False)
    assert res["branch"] == "needs_human_review", res
    assert res["gate"] is None, res


def test_f9_generate_reproduction_only_after_collection(conn):
    """F9 guard: generate_reproduction refuses a 0/0 gate outright.
    With a real collected failure it proceeds past the collection
    check (here it stops at the missing backup point -- the
    pre-existing honest reason, unchanged behaviour). Baseline v78
    answers the 0/0 gate with '门禁输出里没有失败项'."""
    res = evo.generate_reproduction(conn, 1, 2, gate={
        "pass": False, "passed": 0, "failed": 0, "evidence": "ERROR: collection failed"})
    assert res["ok"] is False, res
    assert "收集失败" in res["reason"], res
    _mk_success_run(conn, 2)
    res2 = evo.generate_reproduction(conn, 1, 2, gate={
        "pass": False, "passed": 15, "failed": 1,
        "evidence": "tests/test_regression_gate.py::test_x FAILED"})
    assert res2["ok"] is False, res2
    assert "收集失败" not in res2["reason"], res2
    assert "备份点" in res2["reason"], res2


def test_f9_auto_post_deploy_opens_human_task(conn, tmp_path, monkeypatch):
    """F9 fail-closed action: auto_post_deploy on a collection failure
    opens a human pending task (same action as needs_reproduction) --
    it must never silently drop the branch with action 'none', and
    never auto-roll back. Probes are stubbed: the real probe would GET
    the deployed service, which a zero-token test must not do."""
    build = tmp_path / "build"
    build.mkdir()
    # target_path is the PARENT of "build" (see the test above).
    _mk_post_deploy_run(conn, 22, str(tmp_path))
    monkeypatch.setattr(evo, "run_regression_gate",
                        lambda c, build_dir, enforce_toggle=True: {
                            "pass": False, "passed": 0, "failed": 0,
                            "evidence": "ERROR: collection failed",
                            "workdir": str(tmp_path)})
    monkeypatch.setattr(evo, "run_post_deploy_probes",
                        lambda *a, **k: {"ok": True, "probes": []})
    res = evo.auto_post_deploy(conn, 1, 22)
    assert res["branch"] == "needs_human_review", res
    assert res["action"] == "pending_task", res
    row = conn.execute("SELECT * FROM pending_tasks WHERE id=?",
                       (res["detail"]["pending_id"],)).fetchone()
    assert row is not None and row["status"] == "open"
