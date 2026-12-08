"""Auto-dispatch pipeline (ONE-OS): one sentence in, a finished task out.

The switchboard takes a one-sentence instruction and walks it through
the whole company loop on its own: understand -> create project (from
a task template) -> assign departments -> assign employees (by dept +
capability, respecting identity recusal, capability checks and
occupancy) -> execute -> three-stage internal review -> on failure
guidance / escalation / reassignment / taskforce -> independent test
-> deploy per authorization -> deliver URL + evidence.

It reuses the existing systems only: tasks, task templates, the
three-stage review (review.py, shared with the HTTP endpoints), the
conflict checks + automatic substitute (conflict.py), Codex execution
(codex_client.py), the deploy center (deploy.py), the cost ledger and
the budget counter. It does NOT rebuild the switchboard, does NOT
open a new room, and adds NO new navigation.

Honest limits (written into the code and the report, never faked):
- Only the tech department has a real executor (Codex workspace-write).
  A task whose department has no executor is marked 'blocked' (status
  'blocked', "无执行器，待人工/工具") and left for a human; it is never
  faked as done, and it never blocks the queue (advance() skips it).
- Text that a model CAN really produce (a requirements doc, copy, a
  risk checklist, an ops checklist) is produced by ONE gateway single
  call and is labelled "模型文本草稿（未验证）" until it passes review.
- Images / video / performance tests / real test runs have NO executor
  here: those tasks are 'blocked', not faked.
- The quality task runs the project's linked n8n review-test workflow
  (a real automated test with a real verdict). No linked workflow ->
  the quality task is 'blocked' with that reason.
- Budget and stop control: every run has a token cap (default
  150,000). The driver stops (status 'stopped_budget') the moment
  the cap is hit, and never starts a Codex call when fewer than
  40,000 input tokens remain in the run budget. No infinite burn.
  Token counting is honest about what the helpers actually return:
  gateway.ask returns total tokens (input+output) and Codex returns
  input tokens, so the run counter sums gateway totals + Codex
  inputs. That over-counts true input slightly (the gateway part
  includes its output), which is conservative: the run stops no
  later than the true input cap.
- The five user-confirmation categories (money, permission, data
  delete, safety rule, major production) are NEVER auto-confirmed:
  a task reaching 'final_user' stops the run (status 'waiting_user').
"""


import base64


import hashlib


import io


import json


import os


import re


import shutil


import sqlite3


import subprocess


import sys


import threading


import time


import zipfile


from datetime import datetime, timedelta, timezone


from pathlib import Path


from .db import db, rows, DB, get_flag, read_global_budget


from .workflow import DEPTS, TEMPLATES, plan, event, advance, director_of, supervisors_of


from . import review


from . import conflict


from . import gateway


from . import codex_client


from . import deploy


from . import maf


DEFAULT_BUDGET_TOKENS = 150000


EXECUTOR_MODES = ("codex", "maf:sequential", "maf:group_chat",
                  "maf:handoff", "maf:plan", "pytest", "riskcheck",
                  "smoke", "n8n_test", "text")


def _ensure_mode_overrides(c):
    c.execute("CREATE TABLE IF NOT EXISTS task_mode_overrides("
              "task_id INTEGER PRIMARY KEY, mode TEXT NOT NULL, "
              "reason TEXT DEFAULT '', set_by TEXT DEFAULT '', "
              "updated TEXT DEFAULT CURRENT_TIMESTAMP)")


def set_mode_override(c, task_id, mode, reason="", set_by="director"):
    """Record a director/method-change executor-mode override for one
    task. Read by the driver at the next execution (executor_mode's
    override parameter). Does not touch budget, keys or gates."""
    if mode not in EXECUTOR_MODES:
        raise ValueError("无效的执行模式：%s" % mode)
    _ensure_mode_overrides(c)
    c.execute("INSERT INTO task_mode_overrides(task_id, mode, reason, set_by, updated) "
              "VALUES (?,?,?,?,CURRENT_TIMESTAMP) "
              "ON CONFLICT(task_id) DO UPDATE SET mode=excluded.mode, "
              "reason=excluded.reason, set_by=excluded.set_by, updated=CURRENT_TIMESTAMP",
              (int(task_id), mode, (reason or "")[:500], set_by))
    return mode


DEFAULT_PROJECT_BUDGET = 150000


MIN_PROJECT_BUDGET = 1000


MAX_PROJECT_BUDGET = 500000


TEMPLATE_KEYWORDS = {
    # 路线 10：功能上线排第一——改功能意图优先。聊天派单此前永远到不了这个
    # 唯一全程实通过的模板（parse_instruction 里没有它，默认建站）；建站模板
    # 的 quality 走 n8n_test，新项目无关联工作流会诚实 blocked。关键词须与
    # 建站/短视频/选品无交集（“网站/页面/视频/选品”等词不在此列）。
    "功能上线": ("功能上线", "加一个功能", "加个功能", "新增功能", "新功能"),
    "短视频": ("短视频", "视频", "剪辑", "拍摄", "脚本", "口播", " reels", "抖音", "tiktok"),
    "选品": ("选品", "上架", "比价", "样品", "选款", "爆款"),
    "建站": ("建站", "网站", "页面", "仪表盘", "看板", "静态页", "商城", "店铺", "落地页", "值班表", "后台"),
}


def parse_instruction(instruction):
    """Route one sentence to (template, project name). Deterministic."""
    text = (instruction or "").strip()
    if not text:
        raise ValueError("指令不能为空")
    for template, words in TEMPLATE_KEYWORDS.items():
        if any(w in text for w in words):
            break
    else:
        template = "建站"
    name = re.sub(r"[\s]+", "", text)[:20] or template
    return template, name


def read_budget():
    """全局预算计数器。委托给 db.read_global_budget：同一事实来源，
    避免 dispatch/gateway 两处读法漂移。"""
    return read_global_budget()


def _ledger_project_usage(pid):
    """(used, unknown) token totals from the cost ledger (calls.jsonl).
    A record counts toward the project when its project_id matches;
    records with a missing/null project_id are 'unknown' (they predate
    the project_id fix, or were logged without one). Never raises: a
    missing/unreadable ledger is (0, 0)."""
    try:
        path = codex_client._calls_path()
    except Exception:
        return 0, 0
    used = 0
    unknown = 0
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                pt = e.get("prompt_tokens") or 0
                ct = e.get("completion_tokens") or 0
                tot = (pt if type(pt) is int else 0) + (ct if type(ct) is int else 0)
                if e.get("project_id") == pid:
                    used += tot
                elif e.get("project_id") is None:
                    unknown += tot
    except Exception:
        return 0, 0
    return used, unknown


def project_budget(c, pid):
    """Get-or-create the project's budget row. Returns {project_id,
    budget_total, used, remaining, ledger_used, ledger_unknown}.
    used = SUM(dispatch_runs.used_tokens) for the project: authoritative
    for enforcement (it counts every gateway total + Codex input the
    driver charged). ledger_used is the cost-ledger view by project_id
    (kept for the UI so the two numbers can be compared honestly)."""
    row = c.execute("SELECT * FROM project_budgets WHERE project_id=?", (pid,)).fetchone()
    if not row:
        c.execute("INSERT INTO project_budgets(project_id,budget_total) VALUES (?,?)",
                  (pid, DEFAULT_PROJECT_BUDGET))
        total = DEFAULT_PROJECT_BUDGET
    else:
        total = int(row["budget_total"])
    used = c.execute("SELECT COALESCE(SUM(used_tokens),0) FROM dispatch_runs WHERE project_id=?",
                     (pid,)).fetchone()[0]
    used = int(used or 0)
    ledger_used, ledger_unknown = _ledger_project_usage(pid)
    return {"project_id": pid, "budget_total": total, "used": used,
            "remaining": total - used, "ledger_used": ledger_used,
            "ledger_unknown": ledger_unknown}


def project_budget_view(c, pid):
    """Read-only twin of project_budget(): the same numbers, but it never
    creates a budget row. For overviews (GET) that must not write."""
    row = c.execute("SELECT * FROM project_budgets WHERE project_id=?", (pid,)).fetchone()
    total = int(row["budget_total"]) if row else DEFAULT_PROJECT_BUDGET
    used = int(c.execute("SELECT COALESCE(SUM(used_tokens),0) FROM dispatch_runs WHERE project_id=?",
                         (pid,)).fetchone()[0] or 0)
    ledger_used, ledger_unknown = _ledger_project_usage(pid)
    return {"project_id": pid, "budget_total": total, "used": used,
            "remaining": total - used, "ledger_used": ledger_used,
            "ledger_unknown": ledger_unknown}


def set_project_budget(c, pid, total):
    """Set a project's budget cap. Refuses a cap below what the project
    already spent (that would retroactively overdraw it).
    v92 item 8: also refuses a cap whose remaining headroom exceeds the
    global ONE-OS remaining budget. A project cap is a reservation
    against the global pool; without this check the endpoint was the
    one budget mutation with no global-remaining guard (create/resume
    already check the run budget against global remaining before any
    T8 raise). T8 itself is untouched -- this only bounds the manual
    cap-setting endpoint."""
    total = int(total)
    if total < MIN_PROJECT_BUDGET or total > MAX_PROJECT_BUDGET:
        raise ValueError("项目预算须在 %d~%d token 之间" % (MIN_PROJECT_BUDGET, MAX_PROJECT_BUDGET))
    cur = project_budget(c, pid)
    if total < cur["used"]:
        raise ValueError("项目预算 %d 小于已用 %d token，不能下调" % (total, cur["used"]))
    gb = read_budget()
    if gb["total"] and total - cur["used"] > gb["total"] - gb["used"]:
        raise ValueError("项目预算 %d（剩余 %d）超出 ONE-OS 剩余预算 %d" % (
            total, total - cur["used"], gb["total"] - gb["used"]))
    c.execute("UPDATE project_budgets SET budget_total=?,updated=CURRENT_TIMESTAMP WHERE project_id=?",
              (total, pid))
    return project_budget(c, pid)


def project_remaining(c, pid):
    return project_budget(c, pid)["remaining"]


def occupancy(c):
    """model_id -> [task_id, ...] for tasks currently running/review
    in a run that is still running. V58: a task whose run already
    ended (failed / stopped / cancelled / ...) no longer occupies its
    model (run 44: three zombie tasks in 'review' from terminal runs
    blocked E004/E006/E028 and the run died at 0 tokens). The
    switchboard prefers an unoccupied employee when assigning."""
    out = {}
    for r in c.execute(
            "SELECT t.id AS tid, e.model_id AS mid FROM tasks t "
            "JOIN employees e ON e.dept=t.dept AND e.position=t.assignee "
            "JOIN dispatch_runs r ON r.project_id=t.project_id AND r.status='running' "
            "WHERE t.status IN ('running','review') AND e.model_id!=''"):
        if r["mid"]:
            out.setdefault(r["mid"], []).append(r["tid"])
    return out


def active_assignments(c, model_id=None):
    """Active (run still holding the model) assignments. model_id None -> all."""
    if model_id:
        return rows(c, "SELECT * FROM project_assignments WHERE model_id=? AND status='active' ORDER BY id",
                    (model_id,))
    return rows(c, "SELECT * FROM project_assignments WHERE status='active' ORDER BY id")


def occupied_models(c, exclude_run_id=None):
    """model_id -> [assignment, ...] for models held by OTHER runs.
    A run's own assignments are excluded: one run may reuse its model
    for later tasks (tasks inside a project run sequentially)."""
    out = {}
    for a in active_assignments(c):
        if exclude_run_id is not None and a["run_id"] == exclude_run_id:
            continue
        out.setdefault(a["model_id"], []).append(dict(a))
    return out


def release_assignments(c, run_id):
    """Release everything this run holds. Called on every terminal path
    (done / failed / stopped / cancelled / interrupted / exception) and
    by reconcile_stale_runs for runs killed by a restart. Idempotent."""
    c.execute("UPDATE project_assignments SET status='released',finished=CURRENT_TIMESTAMP "
              "WHERE run_id=? AND status='active'", (run_id,))


def _latest_reassigned_assignee(c, task_id):
    """v95 item 4: the most recent director reassign for this task, or
    "". A director reassign is append-only evidence: performance_records
    kind='reassign' (person_name = the new assignee) is written by
    review.apply_escalate alongside the tasks.assignee update, and --
    unlike tasks.assignee -- it is never overwritten by a later
    dispatch. Reading it here is what makes "改由商业分析主管接手"
    survive the next dispatch (run 100 resume-7: the reassign was in
    the DB at 06:04:19 and gone from the task row by the 07:30:53
    dispatch). Pure DB read, no model call."""
    row = c.execute(
        "SELECT person_name FROM performance_records WHERE task_id=? AND kind='reassign' ORDER BY id DESC LIMIT 1",
        (task_id,)).fetchone()
    return (row["person_name"] or "").strip() if row else ""


def pick_assignee(c, dept, run_id=None, task_id=None):
    """(position, model_id, note, needs_confirm). Prefers the department's
    first supervisor whose model DIFFERS from the dept director's model AND
    is not held by another running dispatch run. Falls back to a free
    supervisor whose model matches the director's — but that fallback is
    NOT auto-executed: needs_confirm=True, the caller must block the task
    and get the director's confirmation first (审计 C5(c)，路线 03 B4）.
    Returns (None, None, note, False) when every eligible model is held by
    another run: the caller waits, then blocks the task honestly
    instead of double-booking an employee.
    v95 item 4: when task_id is given, a director reassign for that
    task wins over the supervisor order -- the reassigned employee is
    returned when free (with the same-director-model confirmation
    treatment when their model matches the director's); when they are
    occupied, nobody else is substituted -- the caller waits instead
    of silently undoing the director's decision."""
    occ = occupancy(c)
    held = occupied_models(c, exclude_run_id=run_id)
    director = director_of(dept)
    dmodels = conflict.resolve_position_models(c, dept, director)
    dmodel = dmodels[0] if dmodels else ""
    subs = supervisors_of(dept)

    def _mid(pos):
        ms = conflict.resolve_position_models(c, dept, pos)
        return ms[0] if ms else ""

    def _free(mid):
        return bool(mid) and mid not in occ and mid not in held

    # v95 item 4: director reassign first -- before the supervisor
    # order is even consulted.
    if task_id is not None:
        _reassigned = _latest_reassigned_assignee(c, task_id)
        if _reassigned:
            _rmid = _mid(_reassigned)
            if _rmid:
                if _free(_rmid):
                    if _rmid != dmodel:
                        return _reassigned, _rmid, "", False
                    note = "与总监同模型：%s（%s）与总监 %s 同为 %s，终审将因身份回避无法通过" % (_reassigned, _rmid, director, _rmid)
                    return _reassigned, _rmid, note, True
                return None, None, "总监改派 %s（%s）正在被占用，等待空闲" % (_reassigned, _rmid), False
    # 1st pass: differs from the director AND free.
    for pos in subs:
        mid = _mid(pos)
        if mid and mid != dmodel and _free(mid):
            return pos, mid, "", False
    # 2nd pass: free, even if it matches the director — needs the
    # director's confirmation before executing (never auto-executed).
    for pos in subs:
        mid = _mid(pos)
        if mid and _free(mid):
            note = "与总监同模型：%s（%s）与总监 %s 同为 %s，终审将因身份回避无法通过" % (pos, mid, director, mid)
            return pos, mid, note, True
    # Nobody free: name who holds them, so the wait/block reason is checkable.
    holders = []
    for pos in subs:
        mid = _mid(pos)
        if not mid:
            continue
        for a in held.get(mid, []):
            holders.append("%s（%s）在项目 #%d 轮次 #%d 占用" % (pos, mid, a["project_id"], a["run_id"]))
        if mid in occ:
            holders.append("%s（%s）正在执行任务 %s" % (pos, mid, "、".join("#%d" % x for x in occ[mid])))
    note = "本部门员工全被占用：" + "；".join(sorted(set(holders))) if holders else "本部门暂无可用员工"
    return None, None, note, False


def log_step(c, run_id, step, detail="", tokens=0, status="ok"):
    c.execute("INSERT INTO dispatch_steps(run_id,step,detail,tokens,status) VALUES (?,?,?,?,?)",
              (run_id, step, detail[:2000], tokens, status))


def reconcile_stale_runs():
    """Boot: a run left 'running' means the service restarted mid-run;
    mark it interrupted (honest: it did not finish) and release the
    employees it held, so a restart never leaves a model booked forever."""
    with db() as c:
        rows_ = c.execute("SELECT id, project_id FROM dispatch_runs WHERE status='running'").fetchall()
        for r in rows_:
            c.execute("UPDATE dispatch_runs SET status='interrupted',error='服务重启，派单中断（未完成）',finished=CURRENT_TIMESTAMP WHERE id=?",
                      (r["id"],))
            release_assignments(c, r["id"])
            # F8: a stale run also leaves its tasks 'running' (or
            # 'review' — run 44's zombies were in 'review'); reset
            # them to blocked so they are visible as unfinished work,
            # not stuck in limbo.
            c.execute("UPDATE tasks SET status='blocked' WHERE project_id=? AND status IN ('running','review')",
                      (r["project_id"],))
        return len(rows_)


def close_orphaned_tasks(c, project_id):
    """V77 (Fix 4, cancel path): a cancelled run leaves its tasks
    'running'/'review' — the cancel endpoint only closed the run row
    and released assignments (run 90: task 817 orphaned 'running',
    hand-closed afterwards). Close them the same way reconcile_stale_runs
    F8 does: 'blocked', so they stay visible as unfinished work, not
    stuck in limbo. Same status set, same project scope, same status.
    Called by main.dispatch_cancel; F8's own copy is left untouched."""
    c.execute("UPDATE tasks SET status='blocked' WHERE project_id=? AND status IN ('running','review')",
              (project_id,))


def grant_run_policy(c, pid, rid):
    """路线 03（A7）：给本次派单写 run 级预授权（24 小时有效），
    仅当本项目无有效项目级策略时。返回 True=已写入，False=已有策略未动。"""
    if deploy.policy_allows(c, pid):
        return False
    exp = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
    c.execute("INSERT OR REPLACE INTO deploy_policies(project_id,auto_deploy,authorized_by,expires_at,scope,revoked) "
              "VALUES (?,?,?,?,'run:%s',0)" % rid, (pid, 1, "dispatch", exp))
    event(c, pid, "自动部署预授权：仅本次派单有效（24 小时内，过期需手动授权）")
    return True


PROJECT_KINDS = ("formal", "test")


RESUME_TERMINAL_STATUSES = ("failed", "stopped_budget", "interrupted")


def create_dispatch(c, instruction, template=None, budget_tokens=DEFAULT_BUDGET_TOKENS,
                    auto_deploy=False, kind="formal"):
    """Create the project (template tasks) + the dispatch run. Returns
    (run_id, project_id, template). The driver thread is started by the
    caller (main.py) after this transaction commits.
    kind: 'formal' (正式研发项目) or 'test' (协调员/测试用的独立验证实例);
    stored on projects.kind (Area 2, 2026-12-05)."""
    detected, name = parse_instruction(instruction)
    if template is not None and template not in TEMPLATES:
        raise ValueError("模板不存在：" + str(template))
    # 2026-12-08: all work runs on the execution engine (one task; the
    # engine plans the work itself). Old template names are still accepted
    # by the API for compatibility.
    use_template = "自主执行"
    if budget_tokens is None:
        budget_tokens = DEFAULT_BUDGET_TOKENS
    budget_tokens = int(budget_tokens)
    # v86 (2026-12-06, 用户令)：单轮 token 上限已取消；唯一边界是下方的全局预算检查。
    if budget_tokens < 1000:
        raise ValueError("派单预算须 ≥ 1000 token")
    gb = read_budget()
    if gb["total"] and budget_tokens > gb["total"] - gb["used"]:
        raise ValueError("派单预算 %d 超出 ONE-OS 剩余预算 %d" % (
            budget_tokens, gb["total"] - gb["used"]))
    # 统一门禁：紧急停止期间不接受新派单（端点已把 ValueError 映射为 422）。
    if get_flag(c, 'emergency_stop') == '1':
        raise ValueError("紧急停止已启用，暂不接受新派单")
    # Item 5 follow-up (N4, 2026-12-05): 3-strike anti-loop gate. The
    # strike mechanism used to be write-only -- no caller anywhere in
    # the running flow. A dispatch whose failure kind already hit 3
    # strikes is refused BEFORE any project/run row is created (same
    # shape as the emergency-stop gate above: the endpoint maps
    # ValueError to 422; the chat path persists the refusal as an
    # event + message row). Visibility contract + the resume wiring
    # point are documented on evolution.check_dispatch_allowed.
    from . import evolution as evo
    # v92 item 1: graded N4 allow. An instruction carrying a diagnosis
    # marker is an independent diagnosis/repair task (new task, not a
    # retry) and passes the gate inside controlled budget/permissions;
    # a plain retry carries no marker and stays blocked.
    evo.check_dispatch_allowed(c, allow_diagnosis=evo.is_diagnosis_instruction(instruction))
    if kind not in PROJECT_KINDS:
        raise ValueError("项目类型 kind 须为 formal 或 test：%s" % kind)
    # Area 2 (2026-12-05): store the project kind. A pre-migration DB
    # (e.g. a coordinator script that never ran db.init()) still
    # dispatches; the label is just not stored there.
    _pcols = [r[1] for r in c.execute("PRAGMA table_info(projects)")]
    if "kind" in _pcols:
        pid = c.execute("INSERT INTO projects(name,goal,kind) VALUES (?,?,?)",
                        (name, instruction.strip(), kind)).lastrowid
    else:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        (name, instruction.strip())).lastrowid
    plan(c, pid, instruction.strip(), use_template)
    # The project budget is real from birth: a new project starts at the
    # default cap, and a run whose budget exceeds the default raises the
    # project cap to the run budget (the run budget is the user's
    # explicit choice for this project). Later runs on the same project
    # are capped by what the project has left, not by a fresh default.
    pb = project_budget(c, pid)
    if budget_tokens > pb["budget_total"]:
        c.execute("UPDATE project_budgets SET budget_total=?,updated=CURRENT_TIMESTAMP WHERE project_id=?",
                  (budget_tokens, pid))
    rid = c.execute("INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,auto_deploy) VALUES (?,?,?,?,?,?)",
                    (pid, instruction.strip(), use_template, "running", budget_tokens,
                     1 if auto_deploy else 0)).lastrowid
    if auto_deploy:
        # 路线 03（A7）：自动部署不再写永久项目级策略；只写本次派单的
        # run 级预授权（24 小时有效），且仅当本项目无有效项目级策略时。
        # 过期或被撤销后，第 7 步改为等待用户手动授权。
        grant_run_policy(c, pid, rid)
    event(c, pid, "自动派单启动（模板 %s，预算 %d token）" % (use_template, budget_tokens))
    return rid, pid, use_template


def resume_dispatch(c, run_id, instruction=None, budget_tokens=None,
                    reset_done_titles=None):
    """Resume a terminal dispatch run on its OWN project (Area 2).

    Returns (run_id, project_id). Creates no project and no run row:
    the same run re-enters the driver, done tasks are skipped (the T8
    precedent), blocked tasks are reset to 'ready' with their review
    counters cleared so the V47 foundation-block can pass, and the run
    keeps its cumulative used_tokens (honest accounting: the driver
    stops when spent reaches budget_tokens).

    Only terminal failure states may resume: 'failed', 'stopped_budget',
    'interrupted'. A user-cancelled run stays cancelled (unified-cancel
    standard: cancel is final unless a new dispatch is ordered), and a
    'done_partial' run already delivered something, so it is not
    re-entered here. 'escalated' tasks are NOT reset: they need a
    director decision. Tasks in other states are left alone.

    instruction: a revised instruction replaces the run's instruction
    and the project's goal (the reason every unified-cancel retry
    existed: rev2..rev9 each carried a new revision). reset_done_titles:
    done tasks to redo (e.g. T1 when the new instruction revises it).
    budget_tokens: new cap; must exceed used_tokens. v86 (2026-12-06,
    用户令)：no per-run ceiling — the only bound is the global
    remaining (checked below). The caller starts
    the driver thread after commit, exactly like create_dispatch.
    """
    run = c.execute("SELECT * FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
    if not run:
        raise ValueError("派单记录不存在")
    if run["status"] not in RESUME_TERMINAL_STATUSES:
        raise ValueError("该派单不在终态，无法续跑（当前：%s）" % run["status"])
    pid = run["project_id"]
    other = c.execute(
        "SELECT id FROM dispatch_runs WHERE project_id=? AND status='running'"
        " AND id<>?", (pid, run_id)).fetchone()
    if other:
        raise ValueError("该项目已有进行中的派单（run %s），无法续跑" % other["id"])
    if get_flag(c, 'emergency_stop') == '1':
        raise ValueError("紧急停止已启用，暂不接受续跑")
    used = int(run["used_tokens"] or 0)
    if budget_tokens is None:
        budget_tokens = int(run["budget_tokens"])
    budget_tokens = int(budget_tokens)
    # v86 (2026-12-06, 用户令)：单轮 token 上限已取消；唯一边界是下方的全局预算检查。
    if budget_tokens < 1000:
        raise ValueError("续跑预算须 ≥ 1000 token")
    if budget_tokens <= used:
        raise ValueError("续跑预算 %d 须大于已用 %d token" % (budget_tokens, used))
    gb = read_budget()
    if gb["total"] and budget_tokens - used > gb["total"] - gb["used"]:
        raise ValueError("续跑还需 %d token，超出 ONE-OS 剩余预算 %d" % (
            budget_tokens - used, gb["total"] - gb["used"]))
    # Union merge (2026-12-05, Area 2 hard requirement): the 3-strike
    # anti-loop gate applies to resumes exactly as to fresh dispatches
    # (evolution.check_dispatch_allowed, Item 5 N4). A run whose failure
    # kind already hit 3 strikes is refused BEFORE any task reset or
    # state flip, same ValueError shape as create_dispatch. Placed here
    # -- the last check before the first mutation (instruction update),
    # mirroring create_dispatch's gate-before-INSERT.
    from . import evolution as evo
    # v92 item 1: resumes are retries by definition -- never a
    # diagnosis allow. A resume of the original failed task stays
    # blocked until its strike record is resolved or its root-cause
    # fix is independently verified (fix_verifications).
    evo.check_dispatch_allowed(c, allow_diagnosis=False)
    if instruction is not None:
        instruction = instruction.strip()
        if not instruction:
            raise ValueError("续跑指令不能为空")
        c.execute("UPDATE dispatch_runs SET instruction=? WHERE id=?",
                  (instruction, run_id))
        c.execute("UPDATE projects SET goal=? WHERE id=?", (instruction, pid))
    # Blocked tasks go back to 'ready' so the driver's V47 foundation
    # check can pass and the task re-runs (attempt loop is
    # per-invocation). v92 item 4: review counters (stage_fails /
    # fail_stage) are NO LONGER cleared here -- they are the cross-run
    # escalation counters; clearing them let a task fail 3 times, get
    # resumed, and fail 3 more times with no director ever seeing it.
    # The V47 check only reads status='blocked', not these counters.
    # Done tasks listed by the caller
    # are redone the same way; all other tasks keep their state.
    # v92 item 4: resume resets status + attempts only. stage_fails /
    # fail_stage are PRESERVED across a resume: they are the cross-run
    # escalation counters, and clearing them let a task fail 3 times,
    # get resumed, and fail 3 more times without any director ever
    # seeing it (run 94-100 pattern). The V47 foundation check only
    # reads status='blocked', not these counters, so keeping them does
    # not block the re-run.
    for t in c.execute(
            "SELECT id FROM tasks WHERE project_id=? AND status='blocked'",
            (pid,)).fetchall():
        c.execute("UPDATE tasks SET status='ready', attempts=0 WHERE id=?", (t["id"],))
        # v95 item 2: a resume is an operator-initiated new epoch --
        # the escalation counters re-base (see review._reset_fail_epoch),
        # while stage_fails / fail_stage stay preserved (v92 item 4).
        review._reset_fail_epoch(c, t["id"])
    for title in (reset_done_titles or []):
        for t in c.execute(
                "SELECT id FROM tasks WHERE project_id=? AND title=? AND status='done'",
                (pid, title)).fetchall():
            c.execute("UPDATE tasks SET status='ready', attempts=0 WHERE id=?", (t["id"],))
            # v95 item 2: same epoch re-base as the blocked tasks above.
            review._reset_fail_epoch(c, t["id"])
    # Same cap rule as create_dispatch: the run budget is the user's
    # explicit choice, so a higher resume budget raises the project cap.
    pb = project_budget(c, pid)
    if budget_tokens > pb["budget_total"]:
        c.execute("UPDATE project_budgets SET budget_total=?,updated=CURRENT_TIMESTAMP WHERE project_id=?",
                  (budget_tokens, pid))
    c.execute("UPDATE dispatch_runs SET budget_tokens=?, status='running',"
              " error='', finished=NULL WHERE id=?", (budget_tokens, run_id))
    event(c, pid, "续跑派单 run %d（原状态 %s，已用 %d token，预算 %d）" % (
        run_id, run["status"], used, budget_tokens))
    return run_id, pid


def poll_deploy(rid, timeout_s=600):
    """Wait for a deploy run to reach a terminal status. Returns
    (status, prod_url, detail). Terminal: success / failed /
    awaiting_authorization (step 7, needs the user) / awaiting_verification."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        with db() as c:
            row = c.execute("SELECT status,evidence_json,steps_json FROM deploy_runs WHERE id=?", (rid,)).fetchone()
        if not row:
            return "failed", "", "部署记录不存在"
        st = row["status"]
        if st in ("success", "failed", "awaiting_authorization", "awaiting_verification"):
            try:
                ev = json.loads(row["evidence_json"] or "{}")
            except Exception:
                ev = {}
            url = deploy.public_url_from_local(ev.get("prod_url") or "")
            try:
                steps = json.loads(row["steps_json"] or "[]")
            except Exception:
                steps = []
            detail = ""
            if st == "failed" and steps:
                detail = "; ".join("%s：%s" % (x.get("name", ""), x.get("detail", "")) for x in steps if x.get("status") == "fail")
            return st, url, detail
        time.sleep(3)
    return "failed", "", "部署超时（%d 秒未结束）" % timeout_s


def _cancelled(run_id):
    with db() as c:
        r = c.execute("SELECT status FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
        return bool(r and r["status"] == "cancelled")


def _estopped():
    """统一门禁：全局紧急停止是否启用。旗标读失败视为未停止
    （get_flag 内已处理表不存在等异常）；其他路径 fail closed 由调用方定。"""
    with db() as c:
        return get_flag(c, 'emergency_stop') == '1'


def run_dispatch(run_id):
    """Entry point (one thread per run). Every run goes through the
    execution engine (src/engine.py); the old nine-step driver was removed
    on 2026-12-08. Assignments are released whatever happened."""
    try:
        from . import engine
        engine.run(run_id)
    finally:
        try:
            with db() as c:
                release_assignments(c, run_id)
        except Exception:
            pass
