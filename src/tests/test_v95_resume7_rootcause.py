"""v95 resume-7 root-cause fixes (run 100 seventh resume, observer report
OBS-RUN100-RESUME7-20261206; zero Token, zero model calls).

The seventh resume died failed (2026-12-06 16:11:49 CST, used
1,959,837/2,500,000 -- NOT budget), task 907 blocked, zero candidates.
The observer's "重派前置" (8 items, by lethality) and the fix in this
candidate:

  1. Reasoning ate the output cap: analyst thinking filled the 32,768
     completion pool (r1 reasoning 30,542, text 2,507 chars; r2
     reasoning 32,767, text 0). Fix: the analyst's reasoning_effort
     defaults to "low" (maf._MAF_ANALYST_REASONING_EFFORT); the env
     override still wins, the reviewer is untouched. The cap is NOT
     raised -- the retry at 65,536 already timed out at 600 s.
  2. Cumulative-fail counter never resets: total_fails is a lifetime
     COUNT (task 907 already had 10 fails) and escalation_rounds was 3
     > MAX 2, so one more dept rejection went straight to the
     switchboard. Fix: a per-epoch fail_baseline (new tasks column) --
     director decisions and resumes open a new epoch (rounds -> 0,
     baseline -> current fail count). History rows are never deleted.
  3. Empty analyst output entered the reviewer: r2's analyst returned
     0 chars, the reviewer "reviewed" a nonexistent analyst-r4.txt
     with self-labelled simulated grep output, and that report went to
     dept as the T1 doc. Fix: maf_execute fails the round loudly when
     the assignee produced nothing (unless the T1 fallback substituted
     a qualifying doc) and when a reviewer output carries a simulated
     marker.
  4. Director reassign overwritten by dispatch: pick_assignee never
     read the reassign record, so tasks.assignee was re-covered by
     supervisor order at dispatch time. Fix: pick_assignee honours the
     latest reassign record (performance_records kind='reassign').
  5. Two ref/ files missing from the resume workdir (citation_ok=false).
     Fix: the files are PLACED in the workdir by the coordinator
     (md5-verified, server-side) -- NOT a regex change. The citation
     regex is deliberately untouched: adding U+2014 to its exclusion
     set would pull the 111KB lesson record + 98KB manifest into the
     ref set and degrade v94's full tier to head. The tests below pin
     both the placement mechanism (existence -> citation_ok) and the
     instruction syntax that parses (parentheses, not U+2014).
  6. Re-review cap 4096: the merged-doc re-review needs ~5,000
     completion tokens (r1's successful retry used 4,978); the first
     try at 4096 deterministically hit length/empty. Fix: base 8192,
     retry doubled to 16384.
  7. Continuation re-sent the whole draft (67,885 tokens) and still
     truncated at the same cap. Fix: the continuation prompt sends
     only the draft tail (8,000 chars = 2x the splice anchor window).
  8. Auto-diagnosis used the "功能上线" template for a document-only
     job, so its deliver step demanded a finished tech task and failed
     itself ("没有已完成的技术任务，无法交付"). Fix: a dedicated
     "独立诊断" template (one strategy doc task, MAF sequential) with
     a document delivery branch in run_dispatch.

Token numbers in this file are observer-measured (calls ledger /
budget file), never copied from the resume instruction: the
instruction's "sixth resume r1/r2 full tier (41,815/41,873)" has no
ledger counterpart (measured sixth-resume analyst prompts were
24,167/24,255/24,285).

Run: pytest -q src/tests/test_v95_resume7_rootcause.py
"""
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

_HERE = Path(__file__).resolve().parent
_CANDIDATE_ROOT = _HERE.parent.parent
sys.path.insert(0, str(_CANDIDATE_ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="v95-test-"))
os.environ["ONE_DB"] = str(_TMP / "one.db")
os.environ["ONE_ENABLE_AI"] = "yes"
os.environ["ONE_FUSED_DIR"] = str(_HERE / "fake-fused")
os.environ["ONE_TOKEN"] = ""
# No budget file is written here: the six repair locks forbid any new
# budget-file reference in candidate code, and the two tests that go
# through a dispatch budget check (resume, auto-diagnose) stub
# dispatch.read_budget instead (see below). The temp DB's parent has
# no budget file, so an unstubbed read would report a missing
# budget file -- the stub is what keeps those two tests hermetic.

from src import db as _db  # noqa: E402
from src import dispatch, evolution as evo, gateway, maf, review, workflow  # noqa: E402

_db.init()

REVIEWER_MODEL = "anthropic/claude-sonnet-5"


def _conn():
    c = sqlite3.connect(str(_TMP / "one.db"))
    c.row_factory = sqlite3.Row
    return c


# ================= item 1: analyst reasoning effort =================

def test_analyst_reasoning_effort_defaults_to_low(monkeypatch):
    monkeypatch.delenv("ONE_MAF_REASONING_EFFORT", raising=False)
    assert maf._MAF_ANALYST_REASONING_EFFORT == "low"
    assert maf._maf_agent_reasoning_effort("analyst") == "low"
    # Other agents are untouched: no env -> no key sent (v81 behaviour).
    assert maf._maf_agent_reasoning_effort("reviewer") is None
    assert maf._maf_agent_reasoning_effort("writer") is None
    assert maf._maf_agent_reasoning_effort("manager") is None


def test_analyst_reasoning_effort_env_wins(monkeypatch):
    monkeypatch.setenv("ONE_MAF_REASONING_EFFORT", "medium")
    assert maf._maf_agent_reasoning_effort("analyst") == "medium"
    assert maf._maf_agent_reasoning_effort("reviewer") == "medium"


def test_analyst_reasoning_effort_explicit_arg_wins(monkeypatch):
    monkeypatch.setenv("ONE_MAF_REASONING_EFFORT", "medium")
    assert maf._maf_agent_reasoning_effort("analyst", explicit="high") == "high"
    assert maf._maf_agent_reasoning_effort("reviewer", explicit="high") == "high"


def test_analyst_reasoning_effort_invalid_env_falls_back(monkeypatch):
    monkeypatch.setenv("ONE_MAF_REASONING_EFFORT", "bogus-level")
    assert maf._maf_reasoning_effort() is None
    assert maf._maf_agent_reasoning_effort("analyst") == "low"
    assert maf._maf_agent_reasoning_effort("reviewer") is None


def test_empty_reply_retry_preserves_reasoning_effort():
    # The doubled-cap retry rebuilds the options object: the effort key
    # must survive it (maf._options_with_max_tokens copies every key).
    opts = maf._options_with_max_tokens(
        {"max_tokens": 32768, "reasoning_effort": "low"}, 65536)
    assert opts["max_tokens"] == 65536
    assert opts["reasoning_effort"] == "low"


def test_analyst_agent_options_carry_low_by_default(monkeypatch):
    monkeypatch.delenv("ONE_MAF_REASONING_EFFORT", raising=False)
    opts = maf._maf_agent_options(
        32768, reasoning_effort=maf._maf_agent_reasoning_effort("analyst"))
    assert dict(opts)["reasoning_effort"] == "low"
    assert dict(opts)["max_tokens"] == 32768
    # Reviewer options carry no effort key when the env is unset.
    opts = maf._maf_agent_options(
        32768, reasoning_effort=maf._maf_agent_reasoning_effort("reviewer"))
    assert "reasoning_effort" not in dict(opts)


# ================= item 2: per-epoch fail baseline =================

def _seed_review_employee():
    """A strategy-dept reviewer bound to a fake-catalog model, plus a
    task in review at dept stage. Returns (project_id, task_id,
    dept_reviewer). Mirrors test_v92_capability._seed_review_employee."""
    with _db.db() as c:
        c.execute(
            "INSERT OR IGNORE INTO employees(dept,position,model,model_id,state,qualifications_json) VALUES (?,?,?,?,?,?)",
            ("strategy", "市场研究主管", REVIEWER_MODEL, REVIEWER_MODEL, "active", '["审核"]'))
        c.execute(
            "INSERT OR IGNORE INTO employees(dept,position,model,model_id,state,qualifications_json) VALUES (?,?,?,?,?,?)",
            ("strategy", "产品主管", "anthropic/claude-opus-5-5", "anthropic/claude-opus-5-5", "active", '["制作"]'))
        c.execute(
            "INSERT OR IGNORE INTO employees(dept,position,model,model_id,state,qualifications_json) VALUES (?,?,?,?,?,?)",
            ("strategy", "商业分析主管", "google/gemini-3-flash-preview", "google/gemini-3-flash-preview", "active", '["制作"]'))
        c.execute(
            "INSERT OR IGNORE INTO employees(dept,position,model,model_id,state,qualifications_json) VALUES (?,?,?,?,?,?)",
            ("quality", "代码审核主管", REVIEWER_MODEL, REVIEWER_MODEL, "active", '["审核","测试"]'))
        c.execute(
            "INSERT OR IGNORE INTO model_identities(model_id,vendor,family,version,alias_json,qualifications_json) VALUES (?,?,?,?,?,?)",
            (REVIEWER_MODEL, "anthropic", "claude", "sonnet-5", "[]", '["审核"]'))
        pid = c.execute(
            "INSERT INTO projects(name,goal) VALUES (?,?)",
            ("v95-test", "v95 test project")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status,review_stage,assignee,attempts,stage_fails,fail_stage,escalation_rounds) "
            "VALUES (?,?,?,'review','dept','产品主管',0,0,'',0)",
            (pid, "strategy", "需求与验收标准")).lastrowid
    return pid, tid, "市场研究主管"


def _set_review(tid, stage):
    with _db.db() as c:
        c.execute("UPDATE tasks SET status='review', review_stage=? WHERE id=?", (stage, tid))


def _fail_review(pid, tid, stage, reviewer, problems, reasons):
    with _db.db() as c:
        review.apply_review(
            c, pid, tid, stage, reviewer, reviewer_model_id=REVIEWER_MODEL,
            verdict="fail", problems=problems, evidence="证据",
            reasons=reasons, changes="请修改", guidance="请按指导修改")


def _open_escalation(tid):
    with _db.db() as c:
        c.execute("INSERT INTO escalations(task_id,stage,reason,bundle_json) VALUES (?,?,?,?)",
                  (tid, "dept", "测试升级", "{}"))
        c.execute("UPDATE tasks SET status='review', review_stage='escalated' WHERE id=?", (tid,))


def _seed_fails(tid, n):
    """Insert n fail review_records directly (history shape of task 907:
    10 lifetime fails) and set escalation_rounds=3 (over the MAX 2)."""
    with _db.db() as c:
        for i in range(n):
            c.execute(
                "INSERT INTO review_records(task_id,stage,actor_role,actor_name,verdict,problems,evidence,reasons,changes,guidance,reviewer) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (tid, "dept", "strategy", "产品主管", "fail", "问题%d" % i, "证据",
                 "理由%d" % i, "请修改", "请按指导修改", "市场研究主管"))
        c.execute("UPDATE tasks SET escalation_rounds=3 WHERE id=?", (tid,))


def test_guide_opens_new_epoch_after_ten_fails():
    """Resume-7 shape: 10 lifetime fails, rounds=3. A director guide
    must re-base the counters; the next single rejection must NOT go
    to the switchboard, and 5 more fails in the new epoch must still
    escalate (the within-epoch limit still bites)."""
    pid, tid, reviewer = _seed_review_employee()
    _seed_fails(tid, 10)
    _open_escalation(tid)
    with _db.db() as c:
        res = review.apply_escalate(
            c, pid, tid, decision="guide", note="按指导补齐 grep 输出",
            cause="supervisor")
        assert res["status"] == "ready"
        row = c.execute(
            "SELECT status, review_stage, stage_fails, escalation_rounds, fail_baseline "
            "FROM tasks WHERE id=?", (tid,)).fetchone()
        assert row["status"] == "ready" and row["review_stage"] == ""
        assert row["escalation_rounds"] == 0
        assert row["fail_baseline"] == 10
        # History untouched: the 10 fail rows are still there.
        n = c.execute(
            "SELECT COUNT(*) FROM review_records WHERE task_id=? AND verdict='fail'",
            (tid,)).fetchone()[0]
        assert n == 10
    # One more rejection in the new epoch: ready, not switchboard.
    _set_review(tid, "dept")
    _fail_review(pid, tid, "dept", reviewer, "缺少 grep 输出", "理由甲")
    with _db.db() as c:
        row = c.execute(
            "SELECT status, review_stage, escalation_rounds FROM tasks WHERE id=?",
            (tid,)).fetchone()
        assert row["status"] == "ready"
        assert row["review_stage"] != "switchboard"
        assert row["escalation_rounds"] == 0
    # Four more alternating-stage fails (5 in the epoch): escalate again.
    for stage, rev, prob, reason in [
            ("quality", "代码审核主管", "测试用例缺失", "理由乙"),
            ("dept", reviewer, "附录不全", "理由丙"),
            ("quality", "代码审核主管", "验收标准不清", "理由丁"),
            ("dept", reviewer, "引用未核对", "理由戊")]:
        _set_review(tid, stage)
        _fail_review(pid, tid, stage, rev, prob, reason)
    with _db.db() as c:
        row = c.execute("SELECT review_stage FROM tasks WHERE id=?", (tid,)).fetchone()
        assert row["review_stage"] == "escalated"
        esc = c.execute(
            "SELECT reason FROM escalations WHERE task_id=? AND status='open'",
            (tid,)).fetchone()
        assert esc is not None and "累计驳回 5 次" in esc["reason"]


def test_reassign_opens_new_epoch_and_keeps_new_assignee():
    pid, tid, _ = _seed_review_employee()
    _seed_fails(tid, 10)
    _open_escalation(tid)
    with _db.db() as c:
        res = review.apply_escalate(
            c, pid, tid, decision="reassign", note="改由商业分析主管接手",
            cause="employee", new_assignee="商业分析主管")
        assert res["status"] == "ready"
        row = c.execute(
            "SELECT assignee, escalation_rounds, fail_baseline FROM tasks WHERE id=?",
            (tid,)).fetchone()
        assert row["assignee"] == "商业分析主管"
        assert row["escalation_rounds"] == 0
        assert row["fail_baseline"] == 10


def test_resume_rebases_epoch_but_preserves_stage_fails(monkeypatch):
    """Resume is an operator-initiated new epoch (v92 item 4's
    stage_fails preservation stays intact)."""
    monkeypatch.setattr(
        dispatch, "read_budget", lambda: {"used": 1000000, "total": 10000000})
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("resume-test", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status,stage_fails,fail_stage,attempts,escalation_rounds) "
            "VALUES (?,?,?,'blocked',2,'dept',1,3)",
            (pid, "strategy", "需求与验收标准")).lastrowid
        for i in range(10):
            c.execute(
                "INSERT INTO review_records(task_id,stage,actor_role,actor_name,verdict,problems,evidence,reasons,changes,guidance,reviewer) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (tid, "dept", "strategy", "产品主管", "fail", "问题%d" % i, "证据",
                 "理由%d" % i, "请修改", "请按指导修改", "市场研究主管"))
        rid = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,used_tokens) "
            "VALUES (?,?,?,'failed',150000,1000)",
            (pid, "做个测试", "建站")).lastrowid
    with _db.db() as c:
        dispatch.resume_dispatch(c, rid, None, 150000, None)
        row = c.execute(
            "SELECT status, stage_fails, fail_stage, escalation_rounds, fail_baseline "
            "FROM tasks WHERE id=?", (tid,)).fetchone()
        assert row["status"] == "ready"
        assert row["stage_fails"] == 2 and row["fail_stage"] == "dept"
        assert row["escalation_rounds"] == 0
        assert row["fail_baseline"] == 10


# ================= item 3: empty deliverable / simulated review =================

# maf_execute harness adapted from test_v89_truncation_continuation:
# the fake DB answers any query with the same row, and fake run_mode
# returns analyst + reviewer outputs with full control over them.


class _FakeCursor:
    def __init__(self, task):
        self._task = task

    def execute(self, *args, **kwargs):
        return self

    def fetchone(self):
        return self._task

    def fetchall(self):
        return [self._task]

    def __iter__(self):
        return iter([self._task])


class _FakeDB:
    def __init__(self, task):
        self._task = task

    def __enter__(self):
        return _FakeCursor(self._task)

    def __exit__(self, *args):
        return False


def _fake_run_mode(analyst_text, reviewer_text, analyst_used=1000):
    return {
        "outputs": [
            {"agent": "analyst", "text": analyst_text,
             "used_tokens": analyst_used,
             "model": "anthropic/claude-sonnet-5",
             "prompt_tokens": 1000},
            {"agent": "reviewer", "text": reviewer_text,
             "used_tokens": 100,
             "model": "anthropic/claude-sonnet-5",
             "prompt_tokens": 1000},
        ],
        "used_tokens": analyst_used + 100,
    }


def _run_maf_execute(tmp_path, monkeypatch, analyst_text, reviewer_text,
                     title="需求与验收标准"):
    """Run the real dispatch.maf_execute with mocked model calls
    (v89 harness shape); returns the result or the raised exception."""
    workdir_root = tmp_path / "deploys"
    ask_mock = mock.Mock(side_effect=[])
    monkeypatch.setattr(dispatch, "db", lambda: _FakeDB({"title": title}))
    monkeypatch.setattr(dispatch, "maf", SimpleNamespace(
        run_mode=lambda *a, **k: _fake_run_mode(analyst_text, reviewer_text)))
    monkeypatch.setattr(dispatch, "gateway", SimpleNamespace(ask=ask_mock))
    monkeypatch.setattr(dispatch, "deploy",
                        SimpleNamespace(DEPLOY_ROOT=str(workdir_root)))
    agents = [
        {"name": "analyst", "model": "anthropic/claude-sonnet-5"},
        {"name": "reviewer", "model": "anthropic/claude-sonnet-5"},
    ]
    try:
        return dispatch.maf_execute(
            101, 880, "任务说明。", "sequential", agents,
            "写需求与验收标准。", manager=None, attempt=1)
    except Exception as exc:  # noqa: BLE001 - the raised error IS the assertion
        return exc


def test_empty_analyst_output_is_execution_failure(tmp_path, monkeypatch):
    """Resume-7 r2: analyst returned 0 chars. The round must fail
    loudly, not send the reviewer's text to dept as the deliverable."""
    res = _run_maf_execute(
        tmp_path, monkeypatch, "", "复核意见：通过。")
    assert isinstance(res, dispatch._T1ContentMissingError)
    assert "为空" in str(res)


def test_empty_analyst_output_whitespace_only(tmp_path, monkeypatch):
    res = _run_maf_execute(tmp_path, monkeypatch, "   \n\n", "复核意见：通过。")
    assert isinstance(res, dispatch._T1ContentMissingError)


def test_reviewer_text_is_not_the_deliverable(tmp_path, monkeypatch):
    """The check reads the ASSIGNEE's output specifically, so a long
    reviewer report cannot mask an empty analyst output."""
    res = _run_maf_execute(
        tmp_path, monkeypatch, "", "复核通过。文档完整，grep 输出（模拟）：……")
    assert isinstance(res, dispatch._T1ContentMissingError)
    assert "复核员输出不能替代交付物" in str(res) or "为空" in str(res)


def test_simulated_review_output_is_rejected(tmp_path, monkeypatch):
    """Resume-7 r2: the reviewer "reviewed" a nonexistent
    analyst-r4.txt file with self-labelled simulated grep output."""
    res = _run_maf_execute(
        tmp_path, monkeypatch, "交付物正文内容，足够长的文档。",
        "复核意见：grep 输出（模拟）：analyst-r4.txt 存在")
    assert isinstance(res, dispatch._T1ContentMissingError)
    assert "模拟" in str(res)


def test_simulated_review_regex_cases():
    assert dispatch._maf_simulated_review_match(
        [{"agent": "reviewer", "text": "grep 输出（模拟）：xxx"}])
    assert dispatch._maf_simulated_review_match(
        [{"agent": "reviewer", "text": "模拟输出如下"}])
    assert dispatch._maf_simulated_review_match(
        [{"agent": "verifier", "text": "模拟核对结果"}])
    # A real simulated test run is not fabricated evidence.
    assert not dispatch._maf_simulated_review_match(
        [{"agent": "reviewer", "text": "已做模拟测试，真实结果如下"}])
    # An analyst doc describing a simulation is out of scope.
    assert not dispatch._maf_simulated_review_match(
        [{"agent": "analyst", "text": "模拟输出如下"}])
    assert not dispatch._maf_simulated_review_match(
        [{"agent": "reviewer", "text": "复核通过，无问题"}])


# ================= item 4: director reassign survives dispatch =================

def _seed_strategy_team(c, pid):
    """Four distinct positions with four distinct models; the director
    is 战略总监 on model D (so C/B/A are all 'different model' and
    need no confirmation). The module DB is shared across tests and
    the item-2 helper seeds the same positions with different models
    (its assignee needs opus); the rows are therefore UPDATED in place
    (never deleted: participation.employee_id FKs to employees.id, so
    a DELETE fails once apply_review has recorded participation).
    resolve_position_models returns rows ordered by id, so the updated
    first row is what pick_assignee sees."""
    for pos, model in [
            ("战略总监", "anthropic/claude-opus-5-5"),
            ("产品主管", "anthropic/claude-sonnet-5"),
            ("市场研究主管", "google/gemini-3-flash-preview"),
            ("商业分析主管", "google/gemini-3-pro-preview")]:
        row = c.execute(
            "SELECT id FROM employees WHERE dept='strategy' AND position=? ORDER BY id LIMIT 1",
            (pos,)).fetchone()
        if row:
            c.execute(
                "UPDATE employees SET model=?, model_id=? WHERE id=?",
                (model, model, row["id"]))
        else:
            c.execute(
                "INSERT INTO employees(dept,position,model,model_id,state,qualifications_json) VALUES (?,?,?,?,?,?)",
                ("strategy", pos, model, model, "active", '["制作"]'))


def _seed_reassign(c, tid, person, detail="由 商业分析主管 接手（原 产品主管）"):
    c.execute(
        "INSERT INTO performance_records(person_role,person_name,dept,kind,detail,task_id) "
        "VALUES (?,?,?,?,?,?)",
        ("strategy", person, "strategy", "reassign", detail, tid))


def test_reassign_wins_over_supervisor_order():
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("pick-test", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status,assignee) VALUES (?,?,?,'ready','商业分析主管')",
            (pid, "strategy", "需求与验收标准")).lastrowid
        _seed_strategy_team(c, pid)
        _seed_reassign(c, tid, "商业分析主管")
        pos, mid, note, needs_confirm = dispatch.pick_assignee(
            c, "strategy", task_id=tid)
        assert pos == "商业分析主管"
        assert mid == "google/gemini-3-pro-preview"
        assert needs_confirm is False


def test_latest_reassign_wins():
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("pick-test", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status) VALUES (?,?,?,'ready')",
            (pid, "strategy", "需求与验收标准")).lastrowid
        _seed_strategy_team(c, pid)
        _seed_reassign(c, tid, "产品主管", detail="改由 产品主管 接手")
        _seed_reassign(c, tid, "商业分析主管")
        pos, mid, _note, _nc = dispatch.pick_assignee(
            c, "strategy", task_id=tid)
        assert pos == "商业分析主管"


def test_occupied_reassignee_waits_instead_of_substituting():
    """The reassigned person is occupied: the caller waits; nobody
    else is silently substituted (which would undo the director)."""
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("pick-test", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status) VALUES (?,?,?,'ready')",
            (pid, "strategy", "需求与验收标准")).lastrowid
        _seed_strategy_team(c, pid)
        _seed_reassign(c, tid, "商业分析主管")
        # The occupancy row must reference a real run (FK on run_id).
        holder_rid = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,used_tokens) "
            "VALUES (?,?,?,'running',150000,1000)",
            (pid, "占用测试", "建站")).lastrowid
        c.execute(
            "INSERT INTO project_assignments(run_id,project_id,model_id,position,dept,status) "
            "VALUES (?,?,?,?,?,'active')",
            (holder_rid, pid, "google/gemini-3-pro-preview", "商业分析主管", "strategy"))
        pos, mid, note, _nc = dispatch.pick_assignee(
            c, "strategy", task_id=tid)
        assert pos is None and mid is None
        assert "正在被占用" in note


def test_no_reassign_keeps_supervisor_order():
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("pick-test", "x")).lastrowid
        _seed_strategy_team(c, pid)
        pos, mid, _note, _nc = dispatch.pick_assignee(c, "strategy")
        assert pos == "产品主管"
        assert mid == "anthropic/claude-sonnet-5"


def test_reassign_same_model_as_director_needs_confirm():
    """Reassigned person on the director's own model: still returned
    (the director's decision stands), flagged for confirmation."""
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("pick-test", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status) VALUES (?,?,?,'ready')",
            (pid, "strategy", "需求与验收标准")).lastrowid
        _seed_strategy_team(c, pid)
        # Reassign to 产品主管 whose model differs from the director's,
        # then move the director onto the same model.
        _seed_reassign(c, tid, "产品主管")
        c.execute(
            "UPDATE employees SET model=?, model_id=? WHERE dept='strategy' AND position='战略总监'",
            ("anthropic/claude-sonnet-5", "anthropic/claude-sonnet-5"))
    try:
        with _db.db() as c:
            pos, mid, note, needs_confirm = dispatch.pick_assignee(
                c, "strategy", task_id=tid)
            assert pos == "产品主管"
            assert needs_confirm is True
            assert "与总监同模型" in note
    finally:
        # Shared module DB: put the director's model back for later tests.
        with _db.db() as c:
            c.execute(
                "UPDATE employees SET model=?, model_id=? WHERE dept='strategy' AND position='战略总监'",
                ("anthropic/claude-opus-5-5", "anthropic/claude-opus-5-5"))


# ================= item 5: ref/ citations (placement, not regex) =================

def test_dash_suffix_citation_is_not_parsed():
    """The U+2014 suffix is NOT a citation: the regex's exclusion set
    deliberately drops it. This pins the instruction syntax rule for
    resume-8 -- write ref/X.md（说明）, never ref/X.md——说明."""
    assert dispatch._t1_ref_citations(
        "见 ref/OBS-RUN100-RESUME6-20261206.md——第六次续跑观察员报告") == []
    assert dispatch._t1_ref_citations(
        "见 ref/V94-MATERIAL-INJECTION-REPORT-20261206.md——材料注入报告") == []


def test_parenthesised_citation_is_parsed():
    assert dispatch._t1_ref_citations(
        "见 ref/OBS-RUN100-RESUME6-20261206.md（第六次续跑观察员报告）") == [
        "OBS-RUN100-RESUME6-20261206.md"]


def test_citation_check_passes_when_files_placed(tmp_path):
    """The fix for item 5 is placement: when the two reports exist in
    ref/, citation_ok passes."""
    ref = tmp_path / "ref"
    ref.mkdir(parents=True, exist_ok=True)
    for name in ("OBS-RUN100-RESUME6-20261206.md",
                 "V94-MATERIAL-INJECTION-REPORT-20261206.md"):
        (ref / name).write_text("x", encoding="utf-8")
    doc = ("见 ref/OBS-RUN100-RESUME6-20261206.md（第六次续跑观察员报告）\n"
           "见 ref/V94-MATERIAL-INJECTION-REPORT-20261206.md（材料注入报告）\n")
    ok, fab = dispatch._t1_citation_check(doc, ref)
    assert ok is True and fab == []


def test_citation_check_fails_when_files_missing(tmp_path):
    ref = tmp_path / "ref"
    ref.mkdir(parents=True, exist_ok=True)
    doc = ("见 ref/OBS-RUN100-RESUME6-20261206.md（第六次续跑观察员报告）\n"
           "见 ref/V94-MATERIAL-INJECTION-REPORT-20261206.md（材料注入报告）\n")
    ok, fab = dispatch._t1_citation_check(doc, ref)
    assert ok is False
    assert fab == ["ref/OBS-RUN100-RESUME6-20261206.md",
                   "ref/V94-MATERIAL-INJECTION-REPORT-20261206.md"]


# ================= item 6: re-review cap =================

def test_rereview_cap_is_8192_and_retry_doubles():
    assert dispatch._MAF_REREVIEW_MAX_TOKENS == 8192


def _run_maf_execute_truncated(tmp_path, monkeypatch, ask_side_effects):
    """MAF round where the analyst hits the cap: run_mode returns a
    truncated draft, the driver continues it, then re-reviews the
    merged doc. Returns (result_or_error, ask_mock, workdir)."""
    workdir_root = tmp_path / "deploys"
    ask_mock = mock.Mock(side_effect=ask_side_effects)
    cap = dispatch._maf_max_tokens("sequential")
    # v89 shape: truncation is detected from usage.completion_tokens
    # reaching the cap (no top-level completion_tokens / finish_reason).
    run_mode_result = {
        "mode": "sequential",
        "run_id": "maf-sequential-test",
        "outputs": [
            {"agent": "analyst", "text": "草稿正文。",
             "usage": {"completion_tokens": cap}},
            {"agent": "reviewer", "text": "复核通过。",
             "usage": {"completion_tokens": 100}},
        ],
        "total_tokens": 50000,
        "final_state": "done",
        "handoff_path": "n/a",
        "empty_reply_diagnostics": [],
        "small_text_diagnostics": [],
        "empty_replies": 0,
    }
    monkeypatch.setattr(dispatch, "db",
                        lambda: _FakeDB({"title": "技术方案与实现"}))
    monkeypatch.setattr(dispatch, "maf", SimpleNamespace(
        run_mode=lambda *a, **k: run_mode_result))
    monkeypatch.setattr(dispatch, "gateway", SimpleNamespace(ask=ask_mock))
    monkeypatch.setattr(dispatch, "deploy",
                        SimpleNamespace(DEPLOY_ROOT=str(workdir_root)))
    agents = [
        {"name": "analyst", "model": "anthropic/claude-sonnet-5"},
        {"name": "reviewer", "model": "anthropic/claude-sonnet-5"},
    ]
    try:
        res = dispatch.maf_execute(
            101, 880, "任务说明。", "sequential", agents,
            "写技术方案。", manager=None, attempt=1)
        return res, ask_mock, workdir_root / "101" / "task-880"
    except Exception as exc:  # noqa: BLE001 - the raised error IS the assertion
        return exc, ask_mock, workdir_root / "101" / "task-880"


def test_rereview_first_try_at_8192(tmp_path, monkeypatch):
    """First re-review try at 8192 (not 4096); when it lands, only one
    re-review call happens."""
    res, ask_mock, _wd = _run_maf_execute_truncated(tmp_path, monkeypatch, [
        ("补写的结尾内容。", 100),          # continuation
        ("复核意见：通过，无问题。", 200),   # re-review first try
    ])
    assert not isinstance(res, Exception), res
    rereview = [c for c in ask_mock.call_args_list
                if c.kwargs.get("role") == "reviewer"]
    assert len(rereview) == 1
    assert rereview[0].kwargs["max_tokens"] == 8192


def test_rereview_retry_doubles_to_16384(tmp_path, monkeypatch):
    """A cap-starved first re-review try (empty) retried at 16384."""
    res, ask_mock, _wd = _run_maf_execute_truncated(tmp_path, monkeypatch, [
        ("补写的结尾内容。", 100),          # continuation
        ("", 0),                           # re-review first try: empty
        ("复核意见：通过，无问题。", 200),   # re-review retry
    ])
    assert not isinstance(res, Exception), res
    rereview = [c for c in ask_mock.call_args_list
                if c.kwargs.get("role") == "reviewer"]
    assert len(rereview) == 2
    assert rereview[0].kwargs["max_tokens"] == 8192
    assert rereview[1].kwargs["max_tokens"] == 16384


# ================= item 7: continuation sends only the tail =================

def test_continuation_prompt_sends_only_tail(tmp_path):
    draft = "HEAD-MARKER-" + "甲" * 19900 + "TAIL-MARKER-断点在此"
    prompt = dispatch._build_continuation_prompt(
        "需求与验收标准", draft, "指令原文。", tmp_path)
    assert "HEAD-MARKER" not in prompt
    assert "TAIL-MARKER" in prompt
    assert "末尾部分" in prompt
    assert "只输出缺失的剩余内容" in prompt
    assert len(prompt) < 12000


def test_continuation_prompt_short_draft_unchanged(tmp_path):
    draft = "短稿正文。"
    prompt = dispatch._build_continuation_prompt(
        "需求与验收标准", draft, "指令原文。", tmp_path)
    assert draft in prompt
    assert "末尾部分" not in prompt


def test_continuation_tail_covers_splice_window():
    assert dispatch._MAF_CONTINUATION_TAIL_CHARS >= dispatch._MAF_SPLICE_TAIL_CHARS
    assert dispatch._MAF_CONTINUATION_TAIL_CHARS == 8000


# ================= item 8: dedicated diagnosis template =================

def test_diagnosis_template_plans_single_doc_task():
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("diag-template", "x")).lastrowid
        workflow.plan(c, pid, "诊断失败原因", template="独立诊断")
        rows = c.execute(
            "SELECT dept, title, status FROM tasks WHERE project_id=?",
            (pid,)).fetchall()
        assert len(rows) == 1
        assert rows[0]["dept"] == "strategy"
        assert rows[0]["title"] == "失败根因诊断报告"
        assert rows[0]["status"] == "ready"


def test_diagnosis_task_routes_to_maf_sequential():
    with _db.db() as c:
        mode, _reason = dispatch.executor_mode(
            "strategy", "失败根因诊断报告", template="独立诊断")
        assert mode == "maf:sequential"
        # ...while the same title under 功能上线 has no executor.
        mode, _reason = dispatch.executor_mode(
            "strategy", "失败根因诊断报告", template="功能上线")
        assert mode == "none"


def test_diagnosis_title_is_a_doc_task():
    assert dispatch._is_doc_task("失败根因诊断报告") is True


def test_auto_diagnose_uses_diagnosis_template(monkeypatch):
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("diag-auto", "x")).lastrowid
        rid = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,used_tokens) "
            "VALUES (?,?,?,'failed',150000,1000)",
            (pid, "做个测试", "功能上线")).lastrowid
    # The driver thread is stubbed out; create_dispatch runs for real
    # so the created run row's template is what the test asserts on.
    monkeypatch.setattr(dispatch, "_start_diagnosis_run", lambda run_id: None)
    monkeypatch.setattr(
        dispatch, "read_budget", lambda: {"used": 1000000, "total": 10000000})
    with _db.db() as c:
        diag_rid = dispatch._maybe_auto_diagnose(c, rid, "failed", "测试失败")
    assert diag_rid is not None
    with _db.db() as c:
        row = c.execute(
            "SELECT template, instruction FROM dispatch_runs WHERE id=?",
            (diag_rid,)).fetchone()
        assert row["template"] == "独立诊断"
        assert row["instruction"].startswith("[独立诊断]")
        assert "run #%d" % rid in row["instruction"]
