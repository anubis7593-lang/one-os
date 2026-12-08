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



















# ================= item 3: Codex workdir =================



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





# ================= item 6: autonomous choice =================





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
