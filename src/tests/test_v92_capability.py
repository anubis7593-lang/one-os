"""v92 capability-completion targeted tests (zero Token, zero model calls).

Covers only the points changed by the v92 candidate (8 items). Run:
    pytest -q src/tests/test_v92_capability.py
from the candidate root (or the synced instance). The DB is a temp file
created per module; the budget file is a temp one-budget.json next to it.
No production DB, no production budget file, no network, no model call.
"""
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_CANDIDATE_ROOT = _HERE.parent.parent
sys.path.insert(0, str(_CANDIDATE_ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="v92-test-"))
os.environ["ONE_DB"] = str(_TMP / "one.db")
os.environ["ONE_ENABLE_AI"] = "yes"
os.environ["ONE_FUSED_DIR"] = str(_HERE / "fake-fused")
os.environ["ONE_TOKEN"] = ""
(_TMP / "one-budget.json").write_text(
    json.dumps({"budget": 10000000, "used": 1000000}), encoding="utf-8")

from src import db as _db  # noqa: E402
from src import dispatch, evolution as evo, review, workflow  # noqa: E402

_db.init()

REVIEWER_MODEL = "anthropic/claude-sonnet-5"


def _conn():
    c = sqlite3.connect(str(_TMP / "one.db"))
    c.row_factory = sqlite3.Row
    return c


def _seed_review_employee():
    """A strategy-dept reviewer bound to a fake-catalog model, plus a
    task in review at dept stage. Returns (task_id, reviewer)."""
    with _db.db() as c:
        c.execute(
            "INSERT OR IGNORE INTO employees(dept,position,model,model_id,state,qualifications_json) VALUES (?,?,?,?,?,?)",
            ("strategy", "市场研究主管", REVIEWER_MODEL, REVIEWER_MODEL, "active", '["审核"]'))
        c.execute(
            "INSERT OR IGNORE INTO employees(dept,position,model,model_id,state,qualifications_json) VALUES (?,?,?,?,?,?)",
            ("strategy", "产品主管", "anthropic/claude-opus-5-5", "anthropic/claude-opus-5-5", "active", '["制作"]'))
        c.execute(
            "INSERT OR IGNORE INTO employees(dept,position,model,model_id,state,qualifications_json) VALUES (?,?,?,?,?,?)",
            ("quality", "代码审核主管", REVIEWER_MODEL, REVIEWER_MODEL, "active", '["审核","测试"]'))
        c.execute(
            "INSERT OR IGNORE INTO model_identities(model_id,vendor,family,version,alias_json,qualifications_json) VALUES (?,?,?,?,?,?)",
            (REVIEWER_MODEL, "anthropic", "claude", "sonnet-5", "[]", '["审核"]'))
        pid = c.execute(
            "INSERT INTO projects(name,goal) VALUES (?,?)",
            ("v92-test", "v92 test project")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status,review_stage,assignee,attempts,stage_fails,fail_stage,escalation_rounds) "
            "VALUES (?,?,?,'review','dept','产品主管',0,0,'',0)",
            (pid, "strategy", "需求与验收标准")).lastrowid
    return pid, tid, "市场研究主管"


def _fail_review(pid, tid, stage, reviewer, problems, reasons):
    with _db.db() as c:
        review.apply_review(
            c, pid, tid, stage, reviewer, reviewer_model_id=REVIEWER_MODEL,
            verdict="fail", problems=problems, evidence="证据",
            reasons=reasons, changes="请修改", guidance="请按指导修改")



# ================= item 1: N4 graded allow =================

def test_item1_diagnosis_marker_detected():
    assert evo.is_diagnosis_instruction("[独立诊断] 派单失败根因诊断")
    assert evo.is_diagnosis_instruction("做个[维修]任务")
    assert evo.is_diagnosis_instruction("[根因诊断] 查一下")
    assert not evo.is_diagnosis_instruction("重做 T1 需求文档")
    assert not evo.is_diagnosis_instruction("")


def _reset_strikes():
    # Test isolation: the module shares one temp DB, so clear the strike
    # record for this title before each item-1 test (temp test DB only;
    # production strike records are never deleted).
    with _db.db() as c:
        c.execute("DELETE FROM iteration_records WHERE category='部门执行' AND title=?",
                  (evo.dispatch_failure_title("failed"),))
        # fix_verifications is created lazily; only clear it when present.
        has_fv = c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fix_verifications'").fetchone()
        if has_fv:
            c.execute("DELETE FROM fix_verifications")


def _record_3_strikes():
    _reset_strikes()
    with _db.db() as c:
        for _ in range(3):
            evo.record_failure(c, "部门执行", evo.dispatch_failure_title("failed"),
                               "派单轮次失败", evidence="run_id=1")
    with _db.db() as c:
        assert evo.failure_strikes(c, None, "部门执行", evo.dispatch_failure_title("failed")) == 3


def test_item1_gate_blocks_plain_retry_at_3_strikes():
    _record_3_strikes()
    with _db.db() as c:
        assert evo.dispatch_stopped_reason(c) is not None
        with pytest.raises(ValueError):
            evo.check_dispatch_allowed(c)


def test_item1_gate_allows_diagnosis_at_3_strikes():
    _record_3_strikes()
    with _db.db() as c:
        assert evo.dispatch_stopped_reason(c, allow_diagnosis=True) is None
        assert evo.check_dispatch_allowed(c, allow_diagnosis=True) is None


def test_item1_fix_verified_unblocks_retry_without_deleting_strikes():
    _record_3_strikes()
    with _db.db() as c:
        row = c.execute(
            "SELECT id FROM iteration_records WHERE category='部门执行' AND title=? "
            "AND status='open' ORDER BY id DESC LIMIT 1",
            (evo.dispatch_failure_title("failed"),)).fetchone()
        rec_id = row["id"]
        evo.record_fix_verified(c, rec_id, "回归门禁通过")
        assert evo.is_fix_verified(c, rec_id)
        assert evo.failure_strikes(c, None, "部门执行", evo.dispatch_failure_title("failed")) == 3
        assert evo.dispatch_stopped_reason(c) is None
        assert evo.check_dispatch_allowed(c) is None


# ================= item 2: on-demand reads =================

def test_item2_read_file_range():
    repo = Path(dispatch.__file__).resolve().parent.parent
    out = dispatch._maf_read_file(repo, "src/dispatch.py:1-3")
    assert "【读文件】src/dispatch.py 第 1-3 行" in out
    assert "1:" in out


def test_item2_read_file_rejects_traversal():
    repo = Path(dispatch.__file__).resolve().parent.parent
    assert "无效" in dispatch._maf_read_file(repo, "../secret.txt:1-5")
    assert "无效" in dispatch._maf_read_file(repo, "/etc/passwd:1-5")


def test_item2_find_definition():
    repo = Path(dispatch.__file__).resolve().parent.parent
    out = dispatch._maf_find_definition(repo, "check_dispatch_allowed")
    assert "evolution.py" in out
    assert "def check_dispatch_allowed" in out


def test_item2_grep_source():
    repo = Path(dispatch.__file__).resolve().parent.parent
    out = dispatch._maf_grep_source(repo, "MAX_EXEC_ATTEMPTS")
    assert "MAX_EXEC_ATTEMPTS" in out
    assert "dispatch.py" in out


def test_item2_no_requests_returns_empty(tmp_path):
    assert dispatch._maf_on_demand_reads("做个普通任务", str(tmp_path)) == ""


def test_item2_requests_return_capped_block(tmp_path):
    ctx = "分析失败原因。[查函数：check_dispatch_allowed][搜：MAX_EXEC_ATTEMPTS]"
    block = dispatch._maf_on_demand_reads(ctx, str(tmp_path), tid=999)
    assert "【按需读取】" in block
    assert "check_dispatch_allowed" in block
    assert "MAX_EXEC_ATTEMPTS" in block
    assert len(block) <= dispatch._MAF_READ_MAX_TOTAL + 500
    audit = json.loads((tmp_path / "task-999-ondemand-reads.json").read_text(encoding="utf-8"))
    assert len(audit["requests"]) == 2


def test_item2_git_no_repo(tmp_path):
    # A directory with no repository (the old version used the source tree
    # itself, which breaks once the tree is under git).
    out = dispatch._maf_read_git(tmp_path, "5")
    assert "无 Git 仓库" in out


def test_item2_git_with_repo(tmp_path):
    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                    "--allow-empty", "-m", "first"], cwd=tmp_path, check=True)
    out = dispatch._maf_read_git(tmp_path, "5")
    assert "first" in out


def test_item2_desensitize_strips_secrets():
    text = "正常行\napi_key = \"sk-123\"\n另一行"
    out = dispatch._maf_read_desensitize(text)
    assert "正常行" in out and "另一行" in out
    assert "sk-123" not in out


# ================= item 3: Codex workdir =================

def test_item3_stage_workdir_reference(tmp_path):
    repo = Path(dispatch.__file__).resolve().parent.parent
    wd = tmp_path / "wd"
    wd.mkdir()
    out = dispatch._stage_workdir_reference(repo, str(wd))
    assert out["prod_src"] and out["tests"] and out["test_db"] and out["readme"], out
    assert (wd / "ref" / "prod-src" / "dispatch.py").is_file()
    assert (wd / "ref" / "tests").is_dir()
    assert (wd / "ref" / "README.md").is_file()
    # The staged schema is copied from the DB the driver actually reads
    # (dispatch.DB); in a shared test suite that may differ from this
    # module's own temp DB, so compare against that same source.
    live = sqlite3.connect(str(dispatch.DB))
    live_tables = {r[0] for r in live.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    live.close()
    tdb = sqlite3.connect(str(wd / "ref" / "test.db"))
    tdb_tables = {r[0] for r in tdb.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    assert tdb_tables == live_tables
    for t in ("projects", "tasks", "dispatch_runs", "review_records"):
        n = tdb.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
        assert n == 0, "%s has %d rows, expected 0" % (t, n)
    tdb.close()


# ================= item 4: escalation =================

def test_item4_same_fail_reason_new_groups():
    assert review._same_fail_reason("门禁误判", "", "门禁把正常分析拦了", "")
    assert review._same_fail_reason("TC 缺失", "", "验收标准没有 TC3-2a", "")
    assert review._same_fail_reason("超时", "", "MAF 调用 timeout", "")
    assert not review._same_fail_reason("代码 diff 不对", "", "门禁误判", "")


def test_item4_cumulative_escalation_across_stages():
    pid, tid, reviewer = _seed_review_employee()
    for i, stage in enumerate(["dept", "quality", "dept", "quality"]):
        with _db.db() as c:
            c.execute("UPDATE tasks SET status='review', review_stage=? WHERE id=?", (stage, tid))
        if stage == "quality":
            _fail_review(pid, tid, "quality", "代码审核主管",
                         "测试用例缺失", "TC3-2a 没有逐字断言")
        else:
            _fail_review(pid, tid, "dept", reviewer,
                         "门禁误判", "门禁把正常分析拦了")
    with _db.db() as c:
        row = c.execute("SELECT review_stage FROM tasks WHERE id=?", (tid,)).fetchone()
        assert row["review_stage"] != "escalated"
    with _db.db() as c:
        c.execute("UPDATE tasks SET status='review', review_stage='dept' WHERE id=?", (tid,))
    _fail_review(pid, tid, "dept", reviewer, "门禁误判", "门禁又拦了")
    with _db.db() as c:
        row = c.execute("SELECT review_stage FROM tasks WHERE id=?", (tid,)).fetchone()
        assert row["review_stage"] == "escalated"
        esc = c.execute("SELECT reason FROM escalations WHERE task_id=? AND status='open'",
                        (tid,)).fetchone()
        assert esc is not None and "累计驳回 5 次" in esc["reason"]


def _open_escalation(tid):
    with _db.db() as c:
        c.execute("INSERT INTO escalations(task_id,stage,reason,bundle_json) VALUES (?,?,?,?)",
                  (tid, "dept", "测试升级", "{}"))
        c.execute("UPDATE tasks SET status='review', review_stage='escalated' WHERE id=?", (tid,))


def test_item4_change_tool_sets_override_and_readies():
    pid, tid, _ = _seed_review_employee()
    _open_escalation(tid)
    with _db.db() as c:
        res = review.apply_escalate(
            c, pid, tid, decision="change_tool", note="MAF 分析失败，换 Codex 实现",
            cause="tools", new_mode="codex")
        assert res["status"] == "ready"
        assert res["new_mode"] == "codex"
        mode, _ = dispatch.get_mode_override(c, tid)
        assert mode == "codex"
        row = c.execute("SELECT status, review_stage FROM tasks WHERE id=?", (tid,)).fetchone()
        assert row["status"] == "ready" and row["review_stage"] == ""


def test_item4_change_tool_rejects_bad_mode():
    pid, tid, _ = _seed_review_employee()
    _open_escalation(tid)
    with _db.db() as c:
        with pytest.raises(review.ReviewError):
            review.apply_escalate(
                c, pid, tid, decision="change_tool", note="换个不存在的工具",
                cause="tools", new_mode="no-such-mode")


def test_item4_change_plan_carries_guidance():
    pid, tid, _ = _seed_review_employee()
    _open_escalation(tid)
    with _db.db() as c:
        res = review.apply_escalate(
            c, pid, tid, decision="change_plan", note="换方案",
            cause="tech_plan", new_plan="改用分段读取，不再全文注入")
        assert res["status"] == "ready"
        g = c.execute(
            "SELECT guidance FROM review_records WHERE task_id=? AND verdict='director_change_plan' "
            "ORDER BY id DESC LIMIT 1", (tid,)).fetchone()
        assert g is not None and "分段读取" in (g["guidance"] or "")


def test_item4_resume_preserves_stage_fails():
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("resume-test", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status,stage_fails,fail_stage,attempts) "
            "VALUES (?,?,?,'blocked',2,'dept',1)",
            (pid, "strategy", "需求与验收标准")).lastrowid
        rid = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,used_tokens) "
            "VALUES (?,?,?,'failed',150000,1000)",
            (pid, "做个测试", "建站")).lastrowid
    with _db.db() as c:
        dispatch.resume_dispatch(c, rid, None, 150000, None)
        row = c.execute("SELECT status, stage_fails, fail_stage FROM tasks WHERE id=?", (tid,)).fetchone()
        assert row["status"] == "ready"
        assert row["stage_fails"] == 2 and row["fail_stage"] == "dept"


# ================= item 5: normal-path gate =================

def test_item5_gate_runs_for_non_autonomous_code_task(tmp_path, monkeypatch):
    wd = tmp_path / "wd"
    (wd / "src").mkdir(parents=True)
    (wd / "src" / "dispatch.py").write_text("# changed\n", encoding="utf-8")
    calls = {}

    def _fake_gate(c, workdir, enforce_toggle=False, change_files=None):
        calls["ran"] = True
        return {"pass": True, "passed": 16, "failed": 0, "lock_violations": []}

    monkeypatch.setattr(evo, "run_regression_gate", _fake_gate)
    with _db.db() as c:
        res = dispatch._run_candidate_acceptance_gate(
            c, 1, 1, "普通任务 ctx（无 autonomous 标记）", str(wd), attempt=1)
    assert calls.get("ran") is True
    assert res["ran"] is True and res["pass"] is True


def test_item5_gate_skips_when_no_changes(tmp_path):
    wd = tmp_path / "wd"
    wd.mkdir()
    with _db.db() as c:
        res = dispatch._run_candidate_acceptance_gate(c, 1, 1, "ctx", str(wd), attempt=1)
    assert res["ran"] is False


# ================= item 6: autonomous choice =================

def test_item6_executor_mode_override_wins():
    mode, _ = dispatch.executor_mode("tech", "技术方案与实现", "功能上线", override="maf:sequential")
    assert mode == "maf:sequential"
    mode, _ = dispatch.executor_mode("tech", "技术方案与实现", "功能上线")
    assert mode == "codex"
    mode, _ = dispatch.executor_mode("tech", "技术方案与实现", "功能上线", override="bogus")
    assert mode == "codex"


def test_item6_mode_override_roundtrip():
    with _db.db() as c:
        dispatch.set_mode_override(c, 4242, "pytest", "测试")
        mode, reason = dispatch.get_mode_override(c, 4242)
        assert mode == "pytest" and "测试" in reason
        assert dispatch.get_mode_override(c, 9999) == (None, "")
        with pytest.raises(ValueError):
            dispatch.set_mode_override(c, 4242, "bogus-mode")


def test_item6_workflow_register_and_plan():
    workflow.register_template("v92-test-flow", [("strategy", "诊断"), ("tech", "修复")])
    assert workflow.TEMPLATES["v92-test-flow"][0] == ("strategy", "诊断")
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("wf-test", "x")).lastrowid
        workflow.plan(c, pid, "x", "v92-test-flow")
        titles = [r[0] for r in c.execute(
            "SELECT title FROM tasks WHERE project_id=? ORDER BY id", (pid,)).fetchall()]
        assert titles == ["诊断", "修复"]
    with pytest.raises(ValueError):
        workflow.register_template("bad", [("no-such-dept", "x")])


# ================= item 7: reuse =================

def test_item7_stage_engine_inputs(tmp_path):
    wd = tmp_path / "wd"
    wd.mkdir()
    with _db.db() as c:
        # Deterministic in a shared suite: another test may have left
        # E01/E04 rows in this (temp) DB; clear them so the "not run
        # yet" branch is what this test exercises.
        c.execute("DELETE FROM evolution_audits WHERE engine='E01'")
        c.execute("DELETE FROM evolution_scores")
        out = dispatch._stage_engine_inputs(c, str(wd), "ctx")
    assert "ref/e01-audit.md" in out["staged"]
    assert "ref/e04-scores.md" in out["staged"]
    assert "尚未运行" in (wd / "ref" / "e01-audit.md").read_text(encoding="utf-8")
    assert "尚未运行" in (wd / "ref" / "e04-scores.md").read_text(encoding="utf-8")
    with _db.db() as c:
        evo._store_audit(c, "E01", {"rules_checked": 5}, ["发现 1 条可疑规则"])
        out = dispatch._stage_engine_inputs(c, str(wd), "ctx")
    assert "可疑规则" in (wd / "ref" / "e01-audit.md").read_text(encoding="utf-8")


def test_item7_auto_diagnose_creates_diagnosis_run(monkeypatch):
    """v97 item 5 (run 103): the diagnosis run is started as a
    DETACHED subprocess (fresh interpreter, start_new_session),
    never a thread -- the v96 non-daemon thread died with 'cannot
    schedule new futures after interpreter shutdown'. The diagnosis
    run row itself is unchanged ([独立诊断], run #id, 记录#77,
    DIAGNOSIS_BUDGET_TOKENS). (Replaces the old thread-start
    assertion: _start_diagnosis_run is now invoked inside the
    subprocess, not in-process.)"""
    spawned = {}
    def _fake_popen(args, **kwargs):
        spawned["args"] = args
        spawned["kwargs"] = kwargs
        return object()
    monkeypatch.setattr(dispatch.subprocess, "Popen", _fake_popen)
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("diag-test", "x")).lastrowid
        rid = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,used_tokens) "
            "VALUES (?,?,?,'failed',150000,1000)",
            (pid, "做 T1", "功能上线")).lastrowid
        c.execute("INSERT OR IGNORE INTO project_budgets(project_id,budget_total) VALUES (?,?)",
                  (pid, 150000))
    with _db.db() as c:
        new_rid = dispatch._maybe_auto_diagnose(c, rid, "failed", "T1 失败", record_id=77)
    assert new_rid is not None
    assert spawned["kwargs"].get("start_new_session") is True
    assert "_start_diagnosis_run" in " ".join(spawned["args"])
    assert str(new_rid) in " ".join(spawned["args"])
    with _db.db() as c:
        row = c.execute("SELECT instruction, budget_tokens FROM dispatch_runs WHERE id=?",
                        (new_rid,)).fetchone()
        assert "[独立诊断]" in row["instruction"]
        assert "run #%d" % rid in row["instruction"]
        assert "记录#77" in row["instruction"]
        assert row["budget_tokens"] == dispatch.DIAGNOSIS_BUDGET_TOKENS


def test_item7_auto_diagnose_skips_diagnosis_runs_and_dupes(monkeypatch):
    monkeypatch.setattr(dispatch, "_start_diagnosis_run", lambda rid: None)
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("diag-test2", "x")).lastrowid
        rid = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,used_tokens) "
            "VALUES (?,?,?,'failed',150000,1000)",
            (pid, "[独立诊断] 诊断 run #1", "功能上线")).lastrowid
        assert dispatch._maybe_auto_diagnose(c, rid, "failed", "诊断失败") is None
        rid2 = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,used_tokens) "
            "VALUES (?,?,?,'failed',150000,1000)",
            (pid, "做 T1", "功能上线")).lastrowid
        c.execute("INSERT OR IGNORE INTO project_budgets(project_id,budget_total) VALUES (?,?)",
                  (pid, 150000))
        first = dispatch._maybe_auto_diagnose(c, rid2, "failed", "T1 失败")
        assert first is not None
        second = dispatch._maybe_auto_diagnose(c, rid2, "failed", "T1 失败")
        assert second is None


# ================= item 8: budget hole =================

def test_item8_set_budget_refuses_beyond_global_remaining(monkeypatch):
    # Global remaining is forced to 300,000: a project cap whose headroom
    # (500,000) exceeds it is refused by the v92 item-8 global check;
    # a cap exactly at the line (300,000) and one below it are allowed.
    # (The old test used 9,500,000, which only tripped the 500k range
    # check and never reached the global check.)
    monkeypatch.setattr(dispatch, "read_budget",
                        lambda: {"total": 400000, "used": 100000})
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("budget-test", "x")).lastrowid
        c.execute("INSERT INTO project_budgets(project_id,budget_total) VALUES (?,?)",
                  (pid, 150000))
        with pytest.raises(ValueError):
            dispatch.set_project_budget(c, pid, 500000)
        out = dispatch.set_project_budget(c, pid, 300000)
        assert out["budget_total"] == 300000
        out = dispatch.set_project_budget(c, pid, 200000)
        assert out["budget_total"] == 200000


def test_item8_set_budget_still_refuses_below_used_and_out_of_range(monkeypatch):
    monkeypatch.setattr(dispatch, "read_budget",
                        lambda: {"total": 400000, "used": 100000})
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("budget-test2", "x")).lastrowid
        c.execute("INSERT INTO project_budgets(project_id,budget_total) VALUES (?,?)",
                  (pid, 150000))
        # project_budget() derives used from SUM(dispatch_runs.used_tokens)
        c.execute("INSERT INTO dispatch_runs(project_id,instruction,template,status,"
                  "budget_tokens,used_tokens) VALUES (?,?,'功能上线','failed',150000,100000)",
                  (pid, "x"))
        with pytest.raises(ValueError):
            dispatch.set_project_budget(c, pid, 50000)   # below used
        with pytest.raises(ValueError):
            dispatch.set_project_budget(c, pid, 999)     # below minimum
        with pytest.raises(ValueError):
            dispatch.set_project_budget(c, pid, 500001)  # above maximum
