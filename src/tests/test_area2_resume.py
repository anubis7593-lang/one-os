"""Area 2 duplicate-projects fix (2026-12-05 accountability audit item 2).

Evidence (live production DB, read 2026-12-05 ~01:41 CST, recount):
- 86 projects / 753 tasks / 82 dispatch_runs; ZERO projects have >1 run.
- Unified-cancel: 12 projects for one task (47,57,62,66,78,79,80,82,83,84,
  85,86); T1-consistency: 20; classifier: 10; deliverable-assembly: 12;
  rule-audit: 9; supervisor-exam: 8; TC2: 3; dispatch-reserve: 3;
  T3-T9 entries: 2. 70 duplicate projects / 630 duplicate tasks after the
  first project per line (440 of them still 'pending', never to run).
- 75 of 86 projects stuck at 0/9 (32) or 1/9 (43).
- Every retry created a new project + 9 new tasks although the driver
  already supports re-entering the same run (T8 precedent: run_dispatch(9)
  re-invoked on the same run row, done tasks skipped). The only missing
  piece: a 'failed' run's blocked foundation tasks stop the driver at the
  loop top (V47 _foundation_blocked_title), so a resume must reset them
  to 'ready' first. No resume path existed: create_dispatch always
  INSERTs a new project, and main.py exposes no resume endpoint.

Fix (two minimal parts, independently testable):
(A) resume_dispatch() + POST /api/dispatch/runs/{rid}/resume — re-run a
    terminal run on its OWN project: same run id, same project id, no new
    rows; blocked tasks reset to ready with review counters cleared; done
    tasks skipped (T8 precedent) unless explicitly listed in
    reset_done_titles; a new instruction revision may replace the run's
    instruction (the reason every unified-cancel retry existed).
(B) projects.kind ('formal' | 'test') — labels a project as a formal R&D
    project or a coordinator test instance, so the project list stops
    mixing the two. Default 'formal'; create_dispatch validates it.

Pure-function tests + temp DBs only, no network, no model calls, zero
tokens. The resume endpoint itself is exercised over real HTTP in the
v78 re-base (see AREA2-RESUME-V78-20261205.md: instance inst-area2-v78,
port 8168, fake-fused stub — POST /api/dispatch/runs/{rid}/resume 200
with the run re-entering on its own project and no new rows; 404/422/
401/415 negative cases also verified over HTTP).
"""
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _c in (_HERE.parent / "src", _HERE.parent):
    if (_c / "dispatch.py").is_file():
        sys.path.insert(0, str(_c.parent))
        break
else:
    raise ImportError("找不到 src/dispatch.py")

import os
os.environ.setdefault("ONE_ENABLE_AI", "yes")
os.environ.setdefault("ONE_FUSED_DIR", str(_HERE / "fake-fused"))
os.environ.setdefault("ONE_TOKEN", "")

from src import db  # noqa: E402
from src.dispatch import create_dispatch, project_budget, resume_dispatch  # noqa: E402

INSTR = ("给1号加一个功能：统一取消机制，取消能真正停住进行中的调用与"
         "后续提交、评审、部署")


def _tmp_db(monkeypatch, tmp_path, total=16000000, used=14025417):
    """Point src.db at a scratch DB + budget file (central budget)."""
    monkeypatch.setattr(db, "DB", tmp_path / "one.db")
    db.init()
    (tmp_path / "one-budget.json").write_text(
        json.dumps({"budget": total, "used": used}), encoding="utf-8")


def _make_failed_run(monkeypatch, tmp_path, shape="b", used=377231):
    """Build a failed run shaped like production unified-cancel.

    shape 'b' = runs 79-81: T1 done, T2 blocked, T3 ready, T4-T9 pending.
    shape 'a' = run 82: T1 blocked (2 review fails), T2 ready, T3-T9 pending.
    Returns (run_id, project_id).
    """
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        run_id, pid, template = create_dispatch(c, INSTR, budget_tokens=500000)
    assert template == "自主执行"
    # The engine creates one task per run; these tests exercise the generic
    # resume logic on a multi-task project, so build that shape directly.
    from src import workflow
    with db.db() as c:
        c.execute("DELETE FROM tasks WHERE project_id=?", (pid,))
        workflow.plan(c, pid, INSTR, "功能上线")
        c.execute("UPDATE dispatch_runs SET template='功能上线' WHERE id=?", (run_id,))
    with db.db() as c:
        c.execute(
            "UPDATE dispatch_runs SET status='failed', used_tokens=?,"
            " error='前置任务 blocked', finished=CURRENT_TIMESTAMP WHERE id=?",
            (used, run_id))
        tasks = c.execute(
            "SELECT id, title FROM tasks WHERE project_id=? ORDER BY id",
            (pid,)).fetchall()
        assert len(tasks) == 9
        if shape == "b":
            c.execute("UPDATE tasks SET status='done' WHERE id=?", (tasks[0]["id"],))
            c.execute(
                "UPDATE tasks SET status='blocked', attempts=2, stage_fails=2,"
                " fail_stage='quality' WHERE id=?", (tasks[1]["id"],))
            c.execute("UPDATE tasks SET status='ready' WHERE id=?", (tasks[2]["id"],))
        else:
            # run 82: T1 blocked after 2 review fails; T2 already 'ready'
            # (advance() moved it there while T1 was being attempted).
            c.execute(
                "UPDATE tasks SET status='blocked', attempts=2, stage_fails=2,"
                " fail_stage='quality' WHERE id=?", (tasks[0]["id"],))
            c.execute("UPDATE tasks SET status='ready' WHERE id=?", (tasks[1]["id"],))
    return run_id, pid


def _task_statuses(pid):
    with db.db() as c:
        return [(r["title"], r["status"], r["attempts"], r["stage_fails"])
                for r in c.execute(
                    "SELECT title, status, attempts, stage_fails FROM tasks"
                    " WHERE project_id=? ORDER BY id", (pid,))]


def _counts():
    with db.db() as c:
        return (c.execute("SELECT COUNT(*) FROM projects").fetchone()[0],
                c.execute("SELECT COUNT(*) FROM dispatch_runs").fetchone()[0])


# ---------------------------------------------------------------- (A) resume

def _resume(run_id, **kw):
    with db.db() as c:
        return resume_dispatch(c, run_id, **kw)


def test_resume_reuses_same_run_and_project(monkeypatch, tmp_path):
    run_id, pid = _make_failed_run(monkeypatch, tmp_path, shape="b")
    before = _counts()
    got_run, got_pid = _resume(run_id)
    assert (got_run, got_pid) == (run_id, pid)
    assert _counts() == before
    with db.db() as c:
        row = c.execute(
            "SELECT status, used_tokens, budget_tokens, error, finished"
            " FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
    assert row["status"] == "running"
    assert row["used_tokens"] == 377231  # cumulative spend preserved
    assert row["budget_tokens"] == 500000
    assert row["error"] == ""
    assert row["finished"] is None


def test_resume_shape_b_resets_blocked_t2_keeps_done_t1(monkeypatch, tmp_path):
    run_id, pid = _make_failed_run(monkeypatch, tmp_path, shape="b")
    _resume(run_id)
    st = _task_statuses(pid)
    assert st[0] == ("需求与验收标准", "done", 0, 0)          # T1 skipped on re-entry
    assert st[1] == ("技术方案与实现", "ready", 0, 2)          # T2 reset to ready; stage_fails preserved (v92 item 4: cross-resume accumulation)
    assert st[2][1] == "ready"                                  # T3 untouched
    assert all(s[1] == "pending" for s in st[3:])               # T4-T9 untouched


def test_resume_shape_a_resets_blocked_t1(monkeypatch, tmp_path):
    # Production run 82 / project 86: T1 blocked after 2 review fails.
    run_id, pid = _make_failed_run(monkeypatch, tmp_path, shape="a", used=158984)
    _resume(run_id)
    st = _task_statuses(pid)
    assert st[0] == ("需求与验收标准", "ready", 0, 2)  # v92 item 4: stage_fails preserved across resume (was 0)
    assert st[1][1] == "ready"  # T2 was already ready
    assert all(s[1] == "pending" for s in st[2:])


def test_resume_with_new_instruction_replaces_run_and_goal(monkeypatch, tmp_path):
    run_id, pid = _make_failed_run(monkeypatch, tmp_path, shape="b")
    new = INSTR + "（v6 修订版 10：run 82 教训）"
    _resume(run_id, instruction=new)
    with db.db() as c:
        run = c.execute("SELECT instruction FROM dispatch_runs WHERE id=?",
                        (run_id,)).fetchone()
        proj = c.execute("SELECT goal FROM projects WHERE id=?", (pid,)).fetchone()
        ev = c.execute(
            "SELECT body FROM events WHERE project_id=? ORDER BY id DESC LIMIT 1",
            (pid,)).fetchone()
    assert run["instruction"] == new
    assert proj["goal"] == new
    assert "续跑" in ev["body"] and "failed" in ev["body"]


def test_resume_without_new_instruction_keeps_old(monkeypatch, tmp_path):
    run_id, pid = _make_failed_run(monkeypatch, tmp_path, shape="b")
    _resume(run_id)
    with db.db() as c:
        run = c.execute("SELECT instruction FROM dispatch_runs WHERE id=?",
                        (run_id,)).fetchone()
    assert run["instruction"] == INSTR




def test_resume_rejects_running_run(monkeypatch, tmp_path):
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        run_id, _pid, _t = create_dispatch(c, INSTR, budget_tokens=500000)
    try:
        _resume(run_id)
        raised = None
    except ValueError as e:
        raised = e
    assert raised is not None and "终态" in str(raised)


def test_resume_rejects_cancelled_and_done_partial(monkeypatch, tmp_path):
    # A user-cancelled run stays cancelled (unified-cancel standard);
    # a delivered run is not re-entered through resume.
    for status in ("cancelled", "done_partial"):
        run_id, _pid = _make_failed_run(monkeypatch, tmp_path, shape="b")
        with db.db() as c:
            c.execute("UPDATE dispatch_runs SET status=? WHERE id=?",
                      (status, run_id))
        try:
            _resume(run_id)
            raised = None
        except ValueError as e:
            raised = e
        assert raised is not None, status
        assert "终态" in str(raised), status


def test_resume_rejects_unknown_run(monkeypatch, tmp_path):
    _tmp_db(monkeypatch, tmp_path)
    try:
        _resume(9999)
        raised = None
    except ValueError as e:
        raised = e
    assert raised is not None and "不存在" in str(raised)


def test_resume_budget_must_exceed_used(monkeypatch, tmp_path):
    run_id, _pid = _make_failed_run(monkeypatch, tmp_path, shape="b", used=377231)
    try:
        _resume(run_id, budget_tokens=100000)
        raised = None
    except ValueError as e:
        raised = e
    assert raised is not None and "已用" in str(raised)


def test_resume_budget_over_max(monkeypatch, tmp_path):
    # v86 (2026-12-06, 用户令“不要给它设置 token 上限”)：单轮上限已取消；
    # 续跑 budget_tokens=600,000 在全局剩余（1,974,583）覆盖范围内时通过，
    # run 行如实记 600,000、状态翻回 running，不新建 run/项目。
    run_id, _pid = _make_failed_run(monkeypatch, tmp_path, shape="b")
    got_run, got_pid = _resume(run_id, budget_tokens=600000)
    assert (got_run, got_pid) == (run_id, _pid)
    with db.db() as c:
        row = c.execute(
            "SELECT status, used_tokens, budget_tokens FROM dispatch_runs WHERE id=?",
            (run_id,)).fetchone()
        assert row["status"] == "running"
        assert row["used_tokens"] == 377231
        assert row["budget_tokens"] == 600000


# ---------------------------------------------------------------- v86: no per-run cap
def _make_stopped_run(monkeypatch, tmp_path, used=461045):
    """Build a stopped_budget run shaped like production run 100 after
    its second resume: used 461,045, global remaining 2,740,223."""
    _tmp_db(monkeypatch, tmp_path, total=16000000, used=13259777)
    with db.db() as c:
        run_id, pid, template = create_dispatch(c, INSTR, budget_tokens=500000)
    assert template == "自主执行"
    # The engine creates one task per run; these tests exercise the generic
    # resume logic on a multi-task project, so build that shape directly.
    from src import workflow
    with db.db() as c:
        c.execute("DELETE FROM tasks WHERE project_id=?", (pid,))
        workflow.plan(c, pid, INSTR, "功能上线")
        c.execute("UPDATE dispatch_runs SET template='功能上线' WHERE id=?", (run_id,))
    with db.db() as c:
        c.execute(
            "UPDATE dispatch_runs SET status='stopped_budget', used_tokens=?,"
            " error='派单预算已超上限', finished=CURRENT_TIMESTAMP WHERE id=?",
            (used, run_id))
        tasks = c.execute(
            "SELECT id FROM tasks WHERE project_id=? ORDER BY id",
            (pid,)).fetchall()
        assert len(tasks) == 9
        c.execute("UPDATE tasks SET status='blocked' WHERE id=?", (tasks[0]["id"],))
    return run_id, pid


def test_resume_accepts_run100_shape(monkeypatch, tmp_path):
    # v86: run 100 的形状——已用 461,045，全局剩余 2,740,223。续跑到
    # 已用 + 剩余（3,201,268）：通过，同一 run 行，已用保留，blocked
    # 任务翻回 ready。
    run_id, pid = _make_stopped_run(monkeypatch, tmp_path)
    got_run, got_pid = _resume(run_id, budget_tokens=3201268)
    assert (got_run, got_pid) == (run_id, pid)
    with db.db() as c:
        row = c.execute(
            "SELECT status, used_tokens, budget_tokens FROM dispatch_runs WHERE id=?",
            (run_id,)).fetchone()
        assert row["status"] == "running"
        assert row["used_tokens"] == 461045
        assert row["budget_tokens"] == 3201268


def test_resume_refused_over_global_remaining(monkeypatch, tmp_path):
    # v86: run 已用 461,045，全局剩余 100,000；续跑到 1,000,000 需要
    # 再花 538,955——被全局检查拒绝（不是被单轮上限拒绝）。
    run_id, _pid = _make_stopped_run(monkeypatch, tmp_path)
    (tmp_path / "one-budget.json").write_text(
        json.dumps({"budget": 16000000, "used": 15900000}), encoding="utf-8")
    try:
        _resume(run_id, budget_tokens=1000000)
        raised = None
    except ValueError as e:
        raised = e
    assert raised is not None and "超出 ONE-OS 剩余预算" in str(raised)


def test_resume_lower_bound_still_enforced(monkeypatch, tmp_path):
    # v86: ≥1000 下限仍在，续跑 nonsense 预算仍被拒绝。
    run_id, _pid = _make_stopped_run(monkeypatch, tmp_path)
    try:
        _resume(run_id, budget_tokens=999)
        raised = None
    except ValueError as e:
        raised = e
    assert raised is not None


def test_resume_budget_over_global_remaining(monkeypatch, tmp_path):
    # Global remaining is 100,000; resume needs 500,000-377,231=122,769 more.
    # The run itself was created while room remained; the file shrinks after.
    run_id, _pid = _make_failed_run(monkeypatch, tmp_path, shape="b")
    (tmp_path / "one-budget.json").write_text(
        json.dumps({"budget": 16000000, "used": 15900000}), encoding="utf-8")
    try:
        _resume(run_id)
        raised = None
    except ValueError as e:
        raised = e
    assert raised is not None and "剩余预算" in str(raised)


def test_resume_emergency_stop(monkeypatch, tmp_path):
    run_id, _pid = _make_failed_run(monkeypatch, tmp_path, shape="b")
    with db.db() as c:
        c.execute("INSERT INTO system_flags(key,value) VALUES ('emergency_stop','1')")
    try:
        _resume(run_id)
        raised = None
    except ValueError as e:
        raised = e
    assert raised is not None and "紧急停止" in str(raised)


def test_resume_reset_done_titles_redoes_listed_done_task(monkeypatch, tmp_path):
    # The coordinator may redo T1 when the new instruction revises it;
    # unlisted done tasks stay done.
    run_id, pid = _make_failed_run(monkeypatch, tmp_path, shape="b")
    _resume(run_id, reset_done_titles=["需求与验收标准"])
    st = _task_statuses(pid)
    assert st[0] == ("需求与验收标准", "ready", 0, 0)
    assert st[1] == ("技术方案与实现", "ready", 0, 2)  # v92 item 4: stage_fails preserved


def test_resume_leaves_escalated_tasks_alone(monkeypatch, tmp_path):
    # Escalated tasks need a director decision; resume must not silently
    # pull them back into the queue.
    run_id, pid = _make_failed_run(monkeypatch, tmp_path, shape="b")
    with db.db() as c:
        c.execute("UPDATE tasks SET status='escalated' WHERE project_id=?"
                  " AND title='变更说明与面板文案'", (pid,))
    _resume(run_id)
    st = _task_statuses(pid)
    assert st[2][1] == "escalated"


def test_resume_raises_project_cap(monkeypatch, tmp_path):
    # Same rule as create_dispatch: the run budget is the user's explicit
    # choice, so a higher resume budget raises the project cap.
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        run_id, pid, _t = create_dispatch(c, INSTR, budget_tokens=150000)
        c.execute("UPDATE dispatch_runs SET status='failed', used_tokens=100000"
                  " WHERE id=?", (run_id,))
    with db.db() as c:
        assert project_budget(c, pid)["budget_total"] == 150000
    _resume(run_id, budget_tokens=500000)
    with db.db() as c:
        assert project_budget(c, pid)["budget_total"] == 500000
        assert project_budget(c, pid)["used"] == 100000


def test_resume_keeps_existing_budget_when_none_given(monkeypatch, tmp_path):
    run_id, _pid = _make_failed_run(monkeypatch, tmp_path, shape="b", used=377231)
    _resume(run_id, budget_tokens=None)
    with db.db() as c:
        row = c.execute("SELECT budget_tokens FROM dispatch_runs WHERE id=?",
                        (run_id,)).fetchone()
    assert row["budget_tokens"] == 500000


def test_resume_rejects_empty_new_instruction(monkeypatch, tmp_path):
    run_id, _pid = _make_failed_run(monkeypatch, tmp_path, shape="b")
    try:
        _resume(run_id, instruction="   ")
        raised = None
    except ValueError as e:
        raised = e
    assert raised is not None and "不能为空" in str(raised)


# ---------------------------------------------------------------- (B) kind

def test_create_dispatch_default_kind_formal(monkeypatch, tmp_path):
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        _rid, pid, _t = create_dispatch(c, INSTR, budget_tokens=150000)
        row = c.execute("SELECT kind FROM projects WHERE id=?", (pid,)).fetchone()
    assert row["kind"] == "formal"


def test_create_dispatch_kind_test_stored(monkeypatch, tmp_path):
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        _rid, pid, _t = create_dispatch(c, INSTR, budget_tokens=150000, kind="test")
        row = c.execute("SELECT kind FROM projects WHERE id=?", (pid,)).fetchone()
    assert row["kind"] == "test"


def test_create_dispatch_rejects_bad_kind(monkeypatch, tmp_path):
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        try:
            create_dispatch(c, INSTR, budget_tokens=150000, kind="bogus")
            raised = None
        except ValueError as e:
            raised = e
    assert raised is not None and "kind" in str(raised)


def test_kind_migration_idempotent(monkeypatch, tmp_path):
    # db.init() twice: the kind column is added once, never duplicated,
    # and existing rows keep their values.
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        _rid, pid, _t = create_dispatch(c, INSTR, budget_tokens=150000, kind="test")
    db.init()
    db.init()
    with db.db() as c:
        cols = [r[1] for r in c.execute("PRAGMA table_info(projects)")]
        row = c.execute("SELECT kind FROM projects WHERE id=?", (pid,)).fetchone()
    assert cols.count("kind") == 1
    assert row["kind"] == "test"


def test_create_dispatch_works_on_pre_migration_db(monkeypatch, tmp_path):
    # A coordinator script that never ran db.init(): the projects table
    # has no kind column yet. Dispatch still works; the label is just
    # not stored. (Production always runs init() at service start, so
    # this is a fallback, not the normal path.)
    monkeypatch.setattr(db, "DB", tmp_path / "one.db")
    (tmp_path / "one-budget.json").write_text(
        json.dumps({"budget": 16000000, "used": 14025417}), encoding="utf-8")
    c = sqlite3.connect(str(tmp_path / "one.db"))
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE projects(id INTEGER PRIMARY KEY,name TEXT NOT NULL,goal TEXT NOT NULL,created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE tasks(id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES projects(id),dept TEXT NOT NULL,title TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',result TEXT DEFAULT '',attempts INTEGER DEFAULT 0,created TEXT DEFAULT CURRENT_TIMESTAMP, review_stage TEXT DEFAULT '', assignee TEXT DEFAULT '', user_confirm TEXT DEFAULT '', escalation_rounds INTEGER DEFAULT 0, stage_fails INTEGER DEFAULT 0, fail_stage TEXT DEFAULT '');
        CREATE TABLE dispatch_runs(id INTEGER PRIMARY KEY,project_id INTEGER NOT NULL REFERENCES projects(id),instruction TEXT NOT NULL,template TEXT NOT NULL DEFAULT '建站',status TEXT NOT NULL DEFAULT 'running',budget_tokens INTEGER NOT NULL DEFAULT 150000,used_tokens INTEGER NOT NULL DEFAULT 0,auto_deploy INTEGER NOT NULL DEFAULT 0,deliver_url TEXT DEFAULT '',error TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP,finished TEXT);
        CREATE TABLE project_budgets(project_id INTEGER PRIMARY KEY REFERENCES projects(id),budget_total INTEGER NOT NULL DEFAULT 150000,note TEXT DEFAULT '',created TEXT DEFAULT CURRENT_TIMESTAMP,updated TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE events(id INTEGER PRIMARY KEY,project_id INTEGER REFERENCES projects(id),body TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE system_flags(key TEXT PRIMARY KEY,value TEXT NOT NULL DEFAULT '0',updated TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE iteration_records(id INTEGER PRIMARY KEY, version TEXT, version_no INTEGER, category TEXT, title TEXT, kind TEXT, status TEXT, sections_json TEXT, source TEXT, created TEXT);
    """)
    # Union note (2026-12-05): iteration_records is in the real schema
    # (db.init creates it); the fixture's purpose is a projects table
    # WITHOUT the kind column, not a DB without iteration_records.
    # create_dispatch consults it via the Item 5 N4 gate
    # (check_dispatch_allowed -> failure_strikes), so the table must
    # exist for the dispatch to run at all.
    c.commit()
    c.close()
    with db.db() as c:
        run_id, pid, template = create_dispatch(
            c, INSTR, budget_tokens=150000, kind="test")
    assert run_id and pid and template == "自主执行"
    with db.db() as c:
        cols = [r[1] for r in c.execute("PRAGMA table_info(projects)")]
    assert "kind" not in cols  # fallback stored nothing; dispatch worked anyway


# ---------------------------------------------------------------- (A+) resume gate

def test_resume_refused_when_dispatch_failure_hit_three_strikes(monkeypatch, tmp_path):
    # Union merge (2026-12-05, Area 2 hard requirement): resume_dispatch
    # must consult evolution.check_dispatch_allowed before flipping a run
    # back to running -- otherwise a resume re-enters a failure kind that
    # already hit the 3-strike stop (Item 5 N4). The refusal is the same
    # ValueError shape as create_dispatch: no new row, no state flip,
    # blocked tasks untouched (the gate fires before the first mutation).
    from src import evolution as evo
    run_id, pid = _make_failed_run(monkeypatch, tmp_path, shape="b")
    before = _counts()
    with db.db() as c:
        for i in (1, 2, 3):
            evo.record_failure(c, "部门执行", "派单轮次 failed",
                               "前置任务 blocked %d" % i, evidence="run_id=%d" % (90 + i))
        assert evo.should_stop(c, None, "部门执行", "派单轮次 failed") is True
    try:
        _resume(run_id)
        raised = None
    except ValueError as e:
        raised = e
    assert raised is not None and "已达 3 次" in str(raised)
    assert _counts() == before
    with db.db() as c:
        row = c.execute("SELECT status FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
    assert row["status"] == "failed"
    st = _task_statuses(pid)
    assert st[1] == ("技术方案与实现", "blocked", 2, 2)  # T2 NOT reset
