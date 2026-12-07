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

# V67: the 40,000-token Codex floor (CODEX_MIN_REMAINING) is removed.
# It was an independent hard-coded stop: a run with less than 40,000
# tokens left could not start a Codex call at all, even when the
# remaining budget was enough for the call. The fused reserve is the
# sole authority now — it refuses precisely when the estimated prompt
# alone exceeds the remaining budget, and sizes each call's completion
# allowance from what is actually left.
DEFAULT_BUDGET_TOKENS = 150000
# v86 (2026-12-06, 用户令“不要给它设置 token 上限，让它跑完”)：
# 单轮 token 上限已取消，MAX_BUDGET_TOKENS 常量删除；唯一边界是全局预算文件。
MAX_EXEC_ATTEMPTS = 3
# v92 item 7: auto-diagnosis budget. A diagnosis dispatch created by
# the finish hook gets the same default project budget as any new
# project (150,000). It is still subject to the global-remaining
# check in create_dispatch -- no budget, no diagnosis run.
DIAGNOSIS_BUDGET_TOKENS = 150000
# v92 item 6: executor modes the driver can run. A director (or the
# method-change decision) may override a task's mode to one of these;
# "none" is not an override target (it means "no executor").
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


def get_mode_override(c, task_id):
    """(mode, reason) override for a task, or (None, '') when none was set."""
    try:
        _ensure_mode_overrides(c)
        row = c.execute("SELECT mode, reason FROM task_mode_overrides WHERE task_id=?",
                        (int(task_id),)).fetchone()
        return (row["mode"], row["reason"] or "") if row else (None, "")
    except Exception:
        return None, ""


RUNNING_STATUSES = ("running",)
# Multi-project: each project has its own budget cap (default 150,000,
# adjustable via /api/projects/{id}/budget); one employee (one real
# model identity) serves one dispatch run at a time; a run waits a
# bounded time for a busy employee, then blocks the task honestly.
DEFAULT_PROJECT_BUDGET = 150000
MIN_PROJECT_BUDGET = 1000
MAX_PROJECT_BUDGET = 500000
OCCUPANCY_WAIT_S = 300
OCCUPANCY_POLL_S = 10
LOCK_WAIT_S = 1800

# --- instruction understanding (deterministic keyword routing) ---
# No model call is spent on understanding: the instruction is routed to
# one of the three task templates by keyword. A model-based intent parse
# is NOT built (it would cost tokens on every dispatch and add a failure
# point); the routing table below is the understanding, and it is
# reported honestly as such.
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


# --- executor routing (which department tasks can really run) ---
# mode: 'codex' (real Codex build) | 'text' (one gateway text call,
# labelled a draft) | 'n8n_test' (real automated test via the linked
# n8n review-test workflow) | 'none' (no executor: honestly blocked).
TEXT_TITLES = {
    "strategy": ("需求", "规划", "策划", "选品", "比价", "方案", "标准"),
    "creative": ("文案", "脚本", "内容", "撰写", "设计", "标题", "描述"),
    "risk": ("风险", "检查", "核对", "合规", "授权"),
    "ops": ("交付", "运营", "准备", "推广", "上架", "清单"),
}
TEXT_PROMPTS = {
    "strategy": "一份需求与验收标准文档（需求列表，每条写清验收标准）",
    "creative": "页面的文案与设计说明（标题、副标题、各区块文案、配色与排版建议）",
    "risk": "一份风险检查清单（上线前要核对的风险点 + 发布授权核对项）",
    "ops": "一份交付与运营准备清单（交付物、交付地址、上线后要做的事）",
}


def executor_mode(dept, title, template=None, override=None):
    """(mode, reason) for one task. Deterministic; no model call.
    v92 item 6: `override` is a director/method-change mode override
    (task_mode_overrides, set by review.apply_escalate change_tool or
    the method-change decision). A valid override wins over the keyword
    routing below; the keyword routing itself is unchanged, so tasks
    with no override behave exactly as before.
    路线 07 新增，标题关键词优先于部门默认：
    - pytest / riskcheck / smoke / quality-text 四条全局生效——这些标题
      在建站/短视频/选品模板里不存在，无冲突。
    - maf:* 四条只对“功能上线”模板生效：建站模板的 strategy/risk/ops
      标题与新模板相同（“明确需求与验收标准”含“需求与验收标准”；
      “风险检查与发布授权核对”“交付与运营准备”逐字相同），不加模板
      限定会悄悄改变建站派单的行为（strategy 文本→MAF），那不在本次
      批准范围里。template=None（旧调用方）时 maf 路由不生效，保持旧行为。"""
    # v92 item 6: a valid director/method-change override wins over
    # keyword routing. Invalid overrides are ignored (defensive: the
    # keyword routing below still decides).
    if override and override in EXECUTOR_MODES:
        return override, "总监/换方法指定执行模式（override）"
    title = title or ""
    # 路线 07：标题优先于部门默认（quality/risk/ops 的程序执行器）。
    if dept == "quality" and "执行测试" in title:
        return "pytest", "质量任务走 pytest 真执行（功能上线模板 T5）"
    if dept == "quality" and "测试计划" in title:
        return "text", "测试计划走模型文本"
    if dept == "risk" and "程序检查" in title:
        return "riskcheck", "风控任务走程序合规检查"
    if dept == "ops" and "冒烟验证" in title:
        return "smoke", "运营任务走上线冒烟验证"
    # 路线 07：MAF 路由只对“功能上线”模板生效（见上）。
    if template == "功能上线":
        if dept == "strategy" and "需求与验收标准" in title:
            return "maf:sequential", "战略任务走 MAF sequential（功能上线模板 T1）"
        if dept == "creative" and "变更说明" in title:
            return "maf:group_chat", "制作任务走 MAF group_chat（功能上线模板 T3）"
        if dept == "risk" and "风险检查与发布授权核对" in title:
            return "maf:handoff", "风控任务走 MAF handoff（功能上线模板 T6）"
        if dept == "ops" and "交付与运营准备" in title:
            return "maf:plan", "运营任务走 MAF plan（发布计划先写后核：sequential + planner/verifier；concurrent 并行时 verifier 看不到 planner 的计划，run 4 三次部门驳回已证）"
    # v95 item 8: the diagnosis template's single doc task runs as a
    # MAF sequential workflow (analyst writes the diagnosis report,
    # reviewer checks it) -- the same shape as the T1 doc task. Without
    # this the task falls to "none" (no executor) and blocks honestly
    # instead of running.
    if template == "独立诊断":
        if dept == "strategy":
            return "maf:sequential", "诊断任务走 MAF sequential（独立诊断模板：分析员写诊断报告、复核员复核）"
    if dept == "tech":
        return "codex", "技术任务走 Codex 真执行"
    if dept == "quality":
        return "n8n_test", "质量任务走已关联的 n8n 自动化测试工作流"
    if dept in TEXT_TITLES and any(w in title for w in TEXT_TITLES[dept]):
        return "text", "模型单次调用产出真实文本（草稿，未验证）"
    if dept == "creative" and any(w in title for w in ("图片", "视频", "拍摄", "剪辑")):
        return "none", "无执行器：图片/视频制作工具未接入，待人工/工具"
    return "none", "无执行器：%s 部门暂无对应执行工具，待人工/工具" % dept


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


def claim_assignment(c, run_id, pid, model_id, position, dept):
    """Record that this run holds this model. Idempotent per run+model:
    a run reusing the same model for a later task does not double-book."""
    if not model_id:
        return
    row = c.execute("SELECT 1 FROM project_assignments WHERE run_id=? AND model_id=? AND status='active'",
                    (run_id, model_id)).fetchone()
    if row:
        return
    c.execute("INSERT INTO project_assignments(run_id,project_id,model_id,position,dept) VALUES (?,?,?,?,?)",
              (run_id, pid, model_id, position, dept))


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


def _redo_reassign_pick(c, tid, dept, run_id, current_pos):
    """Single-shot re-pick for a redo round (attempt > 1). Returns
    (pos, mid, note, adopted). v96 item 4 (run 100 resume-8): the
    director's reassign only took effect in the task row, never in
    the executing model -- pos/mid were set once per task and reused
    for all attempts, so r3 still ran as Gemini after the director
    reassigned the task to the product supervisor (Claude). On a redo
    round, a NEWER reassign than the current assignee is picked up
    here (one pick_assignee call, no wait): adopted when the
    reassigned person is free and does not need director confirmation
    (their model differs from the director's); otherwise the current
    assignee is kept and the reason is logged. No reassign record, or
    a reassign naming the current assignee, means no change. Pure DB
    + occupancy read, no model call."""
    _reassigned = _latest_reassigned_assignee(c, tid)
    if not _reassigned or _reassigned == (current_pos or ""):
        return None, None, "", False
    _pos, _mid, _note, _needs = pick_assignee(c, dept, run_id, task_id=tid)
    if _pos is None:
        return None, None, "总监改派 %s 未能接手（%s），沿用当前执行人 %s" % (_reassigned, _note, current_pos), False
    if _needs:
        return None, None, "总监改派 %s 与总监同模型，待总监确认，沿用当前执行人 %s" % (_reassigned, current_pos), False
    return _pos, _mid, "", True


def wait_assignee(run_id, pid, dept, task_id=None):
    """Wait up to OCCUPANCY_WAIT_S for a free employee in this dept.
    Returns (pos, mid, note, needs_confirm); (None, None, note, False)
    on timeout. Polls with a fresh connection each time so another run's
    release is visible. A cancelled run stops waiting at once."""
    deadline = time.time() + OCCUPANCY_WAIT_S
    while True:
        with db() as c:
            if get_flag(c, 'emergency_stop') == '1':
                return None, None, "紧急停止已启用", False
            pos, mid, note, needs_confirm = pick_assignee(c, dept, run_id=run_id, task_id=task_id)
        if pos is not None:
            return pos, mid, note, needs_confirm
        if _cancelled(run_id):
            return None, None, "派单已取消", False
        if time.time() >= deadline:
            return None, None, note + "（已等 %d 秒）" % OCCUPANCY_WAIT_S, False
        time.sleep(OCCUPANCY_POLL_S)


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


# Area 2 (2026-12-05, duplicate-projects audit): project kinds + the run
# states a resume may re-enter. Evidence: 86 projects / 753 tasks, ZERO
# projects with >1 run — every retry created a new project although the
# driver already supports re-entering the same run (T8 precedent:
# run_dispatch(9) re-invoked on the same run row, done tasks skipped).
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
    if template is not None:
        if template not in TEMPLATES:
            raise ValueError("模板不存在：" + str(template))
        use_template = template
    else:
        use_template = detected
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


# --- model review / escalation decision (gateway.ask, JSON verdict) ---
# The reviewer and the director are MODELS here (unlike the HTTP
# endpoints, where a human supplies the verdict). They read the same
# evidence text the human reviewer sees and return a JSON verdict;
# the verdict is then applied through the SAME review.apply_review /
# review.apply_escalate used by the endpoints, so the rules are one.
def _json_verdict(text, keys):
    """Extract a JSON object from a model reply (fences tolerated)."""
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except Exception:
        return None
    if not isinstance(d, dict) or not all(k in d for k in keys):
        return None
    return d


# --- N-2/N-3：文档类任务判定 ---
# 文档类任务的交付物就是文档本身：需求文档、变更说明、合规报告、
# 风险检查报告、交付准备文档。评审时审文档本身是否完整，绝不能
# 要求它产出代码 diff 或运行代码测试（再跑 T1 的教训：评审员两次
# 以“无代码 diff、无测试记录”驳回一份需求文档）。
_DOC_TITLE_KEYS = ("需求与验收标准", "变更说明", "面板文案", "合规", "风险检查", "交付与运营准备", "诊断报告")


def _is_doc_task(title):
    """True when the task's deliverable is a document (N-2/N-3)."""
    return any(k in (title or "") for k in _DOC_TITLE_KEYS)


# --- 路线 10 第四轮 R10-A2：handoff 任务判定排除 MAF 证据样板字面量 ---
# t1_note 的三项定义核对只在任务确实关于 handoff/max_rounds 时才出现。
# 第三轮 R10-A 修复用子串 "handoff" in hay 检查，被 MAF 证据正文恒含的
# 样板 `handoff_path：n/a` 击穿（maf_execute 的证据格式串恒写该字段），
# T1 第 1 次质量评审即被三项定义误伤（rec 27），且误伤自我维持。
# 修正方向（二选一，选正则，理由如下）：用正则 `handoff(?!_path)`——
# handoff 须以“不是 _path 后缀”的形式出现；max_rounds 仍按子串认。
# 不选“只检文档正文”是因为：① 无正文的证据格式（N-3 摘录略的回退格式、
# 文本/代码类任务的证据）没有“交付物正文”标记，仍须整串检查，样板洞
# 还在；② 标记本身有两种写法（全文/前 2000 字），多一路分支；③ 正则
# 在所有证据格式上一次堵住样板字面量，改动只在一处。路线 07 文档含
# 独立的 handoff 与 max_rounds，R-5 保护保留。注意：已被误伤过的文档
# （第二、三轮 T1 文档第 7 节）字面含 max_rounds，门仍会判 True——
# 本修复只防新误伤，不给已污染的文档脱罪。
_HANDOFF_RE = re.compile(r"handoff(?!_path)")


def _is_handoff_task(title, evidence):
    """True when the task/doc is actually about MAF handoff max_rounds (R10-A2)."""
    hay = ((title or "") + "\n" + (evidence or "")).lower()
    return "max_rounds" in hay or _HANDOFF_RE.search(hay) is not None


def _build_review_prompt(stage_cn, reviewer, title, dept, evidence, guide_note=None):
    """The reviewer prompt (F-RUN-5). Plan tasks are judged on the plan
    itself; execution tasks on real execution evidence; a code-change
    tech task must show its diff line. Factored out so zero-token tests
    can assert on the prompt without a model call."""
    # F-RUN-5：评审标准按任务类型区分。计划类任务审计划本身是否完整、
    # 是否可执行——计划未执行是正常的，不得以“缺乏实际执行记录”为由驳回
    # （run 1：T4 的测试计划三次被这个理由驳回）。执行类任务须核对真实
    # 执行证据。F-RUN-1：改代码类技术任务须核对“改动文件（代码类）”行——
    # 只新增文件、未改动指定现有文件，不算完成。
    # N-2: the plan/execution split must reach EVERY review path —
    # the old code only special-cased "测试计划"; a requirements doc
    # (T1) fell into the execution bucket and was failed twice for
    # "no code diff / no test record". Document tasks get their own
    # standard: judge the document itself, never demand a code diff
    # or a test run from it.
    if "测试计划" in (title or ""):
        kind_note = ("任务类型：计划类。审计划本身是否完整（目标、范围、用例编号、验收清单是否齐全、是否可执行）；"
                     "计划未执行是正常的，不得以“缺乏实际执行记录”为由判不通过。\n")
    elif _is_doc_task(title):
        kind_note = ("任务类型：文档类。审文档本身是否完整（内容、结论、依据是否齐全）；"
                     "文档任务的交付物就是文档，不得以“无代码 diff”“无测试记录/运行日志”为由判不通过。\n")
    else:
        kind_note = ("任务类型：执行类。须核对真实执行证据（测试结果、文件、运行记录）；无执行证据，判不通过。\n")
    # N-1: when pytest failed, look at WHERE it failed first. A
    # failure inside the test file (AttributeError / ImportError /
    # mocking a nonexistent attribute / bad agent count or model id)
    # is a test-file defect — do not fail the implementation for it.
    # Only an assertion failure or an error inside the implementation
    # file counts against the implementation.
    pytest_note = ("pytest 失败时先看失败位置：失败在测试文件里（AttributeError/ImportError、"
                   "mock 了不存在的属性、agent 数或模型 id 不合规）是测试文件缺陷，"
                   "不得以此判实现不通过；只有断言失败或实现文件里的错误才算实现问题。\n"
                   if "pytest" in (evidence or "") else "")
    code_note = ("核对改动文件清单：改代码类任务必须改动了指定的现有文件（见证据里的“改动文件（代码类）”行）；"
                 "只新增文件、未改动现有文件，不算完成，判不通过。\n"
                 if dept == "tech" and "改动文件（代码类）" in (evidence or "") else "")
    # R-5: T1（需求与验收标准）三项定义逐项核对。续跑里复核员重开
    # 了已定定义（1st reviewer 称“存在缺口”，2nd 写“三种可选”）——
    # 文档中对三项定义出现未定表述的，判不通过，并指明是哪一项。
    # R10-A：只在任务确实关于 handoff/max_rounds 时才加这条（见
    # _is_handoff_task）。与 handoff 无关的新功能 T1 不应被要求写这三项。
    t1_note = ("需求文档三项定义核对（逐项核对；文档中对三项定义出现“待确认”“可选”“缺口”“待定”等未定表述的，判不通过，并指明是哪一项）：\n"
               "① 轮次粒度：一轮就是一次移交（agent A 把任务交给 agent B 算一轮）。\n"
               "② 达限行为：达到 max_rounds 时 handoff 停止，控制权返回给发起者，handoff_path 记为 max_rounds，不抛异常。\n"
               "③ 作用域：max_rounds 按每次 handoff 调用独立计数，不同任务、不同调用不累计。\n"
               if "需求与验收标准" in (title or "") and _is_handoff_task(title, evidence) else "")
    # N-2: a director guide that corrects the REVIEW standard must
    # reach the next reviewer's prompt, not just the next execution's
    # prompt. In run 2 the director's correction ("无需代码 diff 和
    # 运行日志") only reached the executor — the reviewer kept failing
    # the doc on the corrected standard. guide_note is set by
    # review_by_model only when the latest director guide mentions
    # the review standard (see _guide_corrects_review).
    guide_part = ""
    if guide_note:
        guide_part = ("总监指导（评审标准纠正）：%s\n按此标准评审；"
                      "已被纠正的旧标准（例如要求文档任务提供代码 diff/测试记录）"
                      "不得再作为驳回理由。\n" % guide_note)
    return ("你是 ONE-OS 的%s审核员（%s）。请审核以下任务的交付证据，"
            "判断是否通过。\n\n任务：%s\n部门：%s\n阶段：%s\n"
            "交付证据：\n%s\n\n"
            "%s%s%s%s%s"
            "通过标准：证据有明确的交付物（文件/链接/测试结果/文本内容），"
            "且内容与任务目标相关；缺证据、证据与任务无关、或内容明显不完整，判不通过。\n"
            "只输出 JSON：{\"verdict\": \"pass\" 或 \"fail\", \"problems\": \"发现的问题（通过时为空）\", "
            "\"reasons\": \"原因\", \"changes\": \"需要改什么（通过时为空）\", "
            "\"guidance\": \"给执行人的具体指导（通过时为空）\", "
            "\"evidence\": \"你作出判断的依据（引用证据里的具体内容）\"}。不要输出其他文字。"
            "每个字段不超过 60 字，总长度控制在 400 字以内（输出上限 4096 token，超长会被截断）。") % (
        stage_cn, reviewer, title, dept, stage_cn, evidence, kind_note, code_note, t1_note,
        pytest_note, guide_part)


# --- N-2：总监 guide 是否纠正了评审标准 ---
# 只有谈到评审标准本身的 guide 才进评审提示词（“无需代码 diff 和
# 运行日志”“评审时不要要求测试记录”之类）；纯执行指导（“把正文
# 粘贴进提交框”）不进评审提示词。
_GUIDE_REVIEW_KEYWORDS = ("评审", "评审标准", "代码 diff", "代码diff", "测试记录", "运行日志", "运行记录")


def _guide_corrects_review(guidance):
    """True when a director guide corrects the REVIEW standard (N-2)."""
    g = guidance or ""
    return any(k in g for k in _GUIDE_REVIEW_KEYWORDS)


def review_by_model(pid, tid, stage, evidence):
    """Ask the reviewer model for a pass/fail verdict on this stage.
    Opens its own DB connection for the reads (never held during the
    network call)."""
    """Ask the reviewer model for a pass/fail verdict on this stage.
    Returns (verdict, used_tokens). Verdict dict: {verdict, problems,
    reasons, changes, guidance, evidence, reviewer, model_id}."""
    with db() as c:
        title = c.execute("SELECT title FROM tasks WHERE id=?", (tid,)).fetchone()["title"]
        task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    dept = task["dept"]
    stage_cn = {"dept": "部门", "quality": "质量", "final": "终审"}[stage]
    # The switchboard picks the independent reviewer: it walks all
    # allowed candidates, checks identity recusal + qualifications for
    # each, and takes the first eligible one. A candidate whose recorded
    # qualifications are wrong (the known seed-data problem, e.g. a
    # supervisor recorded as only "图像描述") is skipped, not forced.
    # No eligible reviewer at all -> raise: the task is blocked honestly
    # (the fix is exam-recorded qualifications, not code).
    with db() as c:
        ver = conflict.current_version(c, tid)
        sel = conflict.select_reviewer(c, tid, ver, dept, stage, task["assignee"],
                                       important=(stage == "final"))
    if not sel["ok"]:
        raise RuntimeError(sel["reason"])
    reviewer, rmodel = sel["reviewer"], sel["reviewer_model_id"]
    # The reviewer model is the stage's designated model; if it is the
    # same model family as the maker, the model is told to judge the
    # evidence strictly (identity recusal at the model level is
    # impossible here, so the verdict is checked by program checks too).
    # N-2: the latest director guide, when it corrects the review
    # standard, goes into this reviewer's prompt too (not just the
    # next execution's prompt — run 2's correction never reached a
    # reviewer).
    _guide = None
    with db() as c:
        _g = c.execute("SELECT guidance FROM review_records "
                       "WHERE task_id=? AND verdict='director_guide' ORDER BY id DESC LIMIT 1",
                       (tid,)).fetchone()
        if _g and (_gt := (_g["guidance"] or "").strip()) and _guide_corrects_review(_gt):
            _guide = _gt[:200]
    prompt = _build_review_prompt(stage_cn, reviewer or "审核员", title, dept, evidence, guide_note=_guide)


    # Retry once on a failed call: a verbose model can still overflow
    # the 1024-token output cap (finish_reason=length) and get cut off
    # mid-JSON, and the relay/model sometimes returns EMPTY text
    # (gateway.ask raises "模型未返回有效文本"). Both are transient
    # call failures, not verdicts, so a single retry is warranted. A
    # retry is cheap (~1.5k tokens) and the model is stochastic; a
    # second failure blocks the task honestly.
    last_err = None
    d = None
    used = 0
    # F-LIVE-2: retry tokens must accumulate. gateway.ask settles every
    # call into the budget file; old code overwrote `used`, dropping the
    # first attempt's tokens (1,549 in the live run).
    used_total = 0
    for _attempt in range(2):
        try:
            out, used = gateway.ask(prompt, model=rmodel, role="reviewer", project_id=pid, max_tokens=4096)
            used_total += used or 0
        except Exception as e:
            last_err = e
            continue
        d = _json_verdict(out, ("verdict",))
        if d:
            break
        last_err = RuntimeError("审核模型返回无法解析（模型 %s）" % rmodel)
    if not d:
        raise last_err
    d.setdefault("problems", "")
    d.setdefault("reasons", "")
    d.setdefault("changes", "")
    d.setdefault("guidance", "")
    d.setdefault("evidence", evidence[:200])
    d["reviewer"] = reviewer
    d["model_id"] = rmodel
    d["verdict"] = "fail" if str(d.get("verdict", "")).strip().lower() not in ("pass", "通过") else "pass"
    return d, used_total


def _escalation_measured_counts(c, pid, tid):
    """(epoch_fails, empty_replies, has_maf_record) for a director
    escalation decision. v96 item 5 (run 100 resume-8): the director's
    decision text claimed "连续3次失败" (the current assignee had
    failed twice in this epoch) and "空回复" (empty_replies was 0 in
    all three rounds) -- both invented, because the prompt gave the
    model only the lifetime stage_fails and no empty-reply count.
    epoch_fails is the review.py:582 pattern (fail review_records
    minus fail_baseline, the epoch opened by the last director
    decision / resume); empty_replies is the latest MAF round's
    empty_reply_diagnostics count, read from the workdir's latest
    maf json (0 / no record when there is none). Never raises: any
    read failure yields (0, 0, False) and the prompt says so."""
    try:
        _task = c.execute("SELECT fail_baseline FROM tasks WHERE id=?", (tid,)).fetchone()
        _baseline = int(_task["fail_baseline"] or 0) if _task else 0
        _total = c.execute(
            "SELECT COUNT(*) FROM review_records WHERE task_id=? AND verdict='fail'",
            (tid,)).fetchone()[0]
        epoch_fails = max(0, int(_total) - _baseline)
    except Exception:
        epoch_fails = 0
    empty_replies, has_maf = 0, False
    try:
        _wdir = Path(str(deploy.DEPLOY_ROOT)) / str(pid) / ("task-%d" % tid)
        _jsons = sorted(_wdir.glob("task-%d-maf-*.json" % tid),
                        key=lambda p: p.stat().st_mtime) if _wdir.is_dir() else []
        if _jsons:
            _data = json.loads(_jsons[-1].read_text(encoding="utf-8", errors="ignore"))
            _diags = _data.get("empty_reply_diagnostics") or []
            if isinstance(_diags, list):
                empty_replies, has_maf = len(_diags), True
    except Exception:
        empty_replies, has_maf = 0, False
    return epoch_fails, empty_replies, has_maf


def decide_escalation(pid, tid, run_remaining):
    """Ask the director model what to do with an escalated task.
    Opens its own DB connection for the reads (never held during the
    network call)."""
    """Ask the director model what to do with an escalated task.
    Returns (decision_dict, used_tokens) ready for
    review.apply_escalate. The model's choice is one of the five real
    director decisions (confirm_reject / guide / overturn / reassign /
    taskforce); 'switchboard' and 'user' are NOT director decisions in
    this system (the switchboard escalation is automatic after the
    second escalation round, and user confirmation happens at the
    final_user stage). A taskforce budget is clamped to the run's
    remaining budget; its members are validated against the dept."""
    with db() as c:
        task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        dept = task["dept"]
        director = director_of(dept)
        dmodels = conflict.resolve_position_models(c, dept, director)
        history = rows(c, "SELECT * FROM review_records WHERE task_id=? ORDER BY id DESC LIMIT 5", (tid,))
        valid = sorted(set(supervisors_of(dept) + [director] + [
            e["position"] for e in c.execute(
                "SELECT position FROM employees WHERE dept=?", (dept,)).fetchall()]))
        # v96 item 5: measured counts, read here while the connection
        # is open (the helper must not be called after the `with`
        # block exits -- the connection is closed then and the read
        # would fail silently into (0, 0, False)).
        _epoch_fails, _empty, _has_maf = _escalation_measured_counts(c, pid, tid)
    dmodel = dmodels[0] if dmodels else "anthropic/claude-opus-5-5"
    hist = "\n".join("阶段 %s：%s（%s）" % (r["stage"], r["verdict"], (r["problems"] or "")[:100]) for r in history)
    # v96 item 5 (run 100 resume-8): the counts below are system-
    # measured, not model-invented. The old prompt said "连续 %d 轮
    # 驳回" with the lifetime stage_fails (3) while the current
    # assignee had failed twice in this epoch, and the decision
    # claimed "空回复" while empty_replies was 0 in all three rounds.
    # epoch_fails counts from the last director decision / resume
    # (review.py:582 pattern); empty_replies is the latest MAF
    # round's measured count. The model is told not to invent counts.
    _empty_txt = ("最近一轮 MAF 空回复 %d 次" % _empty) if _has_maf else "无 MAF 空回复记录"
    prompt = ("你是 ONE-OS 的部门总监（%s）。以下任务已升级到你这里（本轮次内连续 %d 轮驳回）。\n\n"
              "任务：%s\n部门：%s\n当前执行人：%s\n审核历史：\n%s\n\n"
              "系统实测（不得自行编造次数）：本轮次内累计驳回 %d 次；%s。\n\n"
              "请决定（七选一）：confirm_reject（确认驳回，退回修改）、guide（你亲自指导，退回修改）、"
              "overturn（推翻驳回，进入下一阶段）、reassign（换人重做，给出新执行人姓名，需是本部门岗位：%s）、"
              "taskforce（组织攻坚队伍，给出 2-4 名本部门岗位成员 + 攻坚预算 token 数，不超过 %d）、"
              "change_tool（换工具/执行模式：给出新执行模式 new_mode，可选 codex / maf:sequential / maf:group_chat / maf:handoff / maf:plan / pytest / riskcheck / smoke / n8n_test / text）、"
              "change_plan（换技术方案：给出新方案内容 new_plan，说明改用什么技术路线）。\n"
              "只输出 JSON：{\"decision\": \"confirm_reject\" | \"guide\" | \"overturn\" | \"reassign\" | \"taskforce\" | \"change_tool\" | \"change_plan\", "
              "\"cause\": \"employee | supervisor | tech_plan | rules | tools | resources（六选一：员工不行 / 主管指导不到位 / 技术方案错 / 规则错 / 工具缺 / 资源不够）\", "
              "\"note\": \"决定说明\", \"new_assignee\": \"换人时的新执行人（可选）\", "
              "\"team\": \"攻坚队伍成员岗位名，逗号分隔（可选）\", \"taskforce_budget\": 攻坚预算 token 数（可选）, "
              "\"new_mode\": \"换工具时的新执行模式（可选）\", \"new_plan\": \"换方案时的新技术方案内容（可选）}。不要输出其他文字。"
              "note 不超过 60 字，总长度控制在 400 字以内（输出上限 4096 token，超长会被截断）。") % (
        director, _epoch_fails, task["title"], dept, task["assignee"], hist or "无",
        _epoch_fails, _empty_txt,
        "、".join(valid), max(run_remaining, 0))
    out, used = gateway.ask(prompt, model=dmodel, role="reviewer", project_id=pid, max_tokens=4096)
    d = _json_verdict(out, ("decision",))
    if not d:
        raise RuntimeError("总监模型返回无法解析（模型 %s）" % dmodel)
    # Normalize the cause to one of review.ESCALATE_CAUSES (the prompt
    # now lists them, but a model may still return a synonym).
    _cause_map = {"guidance": "supervisor", "design": "tech_plan",
                  "budget": "resources", "external": "resources",
                  "tool": "tools", "rule": "rules", "resource": "resources"}
    _c0 = str(d.get("cause", "")).strip()
    d["cause"] = _cause_map.get(_c0, _c0) if _c0 in _cause_map or _c0 in (
        "employee", "supervisor", "tech_plan", "rules", "tools", "resources") else "supervisor"
    d.setdefault("note", "")
    if str(d.get("decision", "")) not in ("confirm_reject", "guide", "overturn", "reassign", "taskforce", "change_tool", "change_plan"):
        d["decision"] = "guide"
        d["note"] = (d.get("note") or "") + "（模型返回的决策不在可选范围内，默认总监指导）"
    # v92 item 6: change_tool / change_plan 的字段归一化。new_mode 须是
    # 有效执行模式，否则退回 guide；new_plan 为空时也退回 guide（
    # apply_escalate 会再校验一次，这里是模型输出的容错）。
    if d["decision"] == "change_tool":
        _nm = str(d.get("new_mode") or "").strip()
        if _nm not in EXECUTOR_MODES:
            d["decision"] = "guide"
            d["note"] = (d.get("note") or "") + "（换工具未给出有效执行模式，默认总监指导）"
        else:
            d["new_mode"] = _nm
    if d["decision"] == "change_plan":
        _np = str(d.get("new_plan") or "").strip()
        if not _np:
            d["decision"] = "guide"
            d["note"] = (d.get("note") or "") + "（换方案未给出新方案内容，默认总监指导）"
        else:
            d["new_plan"] = _np
    if d["decision"] == "taskforce":
        members = [m.strip() for m in str(d.get("team") or "").split(",") if m.strip() in valid]
        if not members:
            members = supervisors_of(dept)[:2]
        tb = d.get("taskforce_budget")
        try:
            tb = int(tb)
        except Exception:
            tb = 20000
        tb = max(1000, min(tb, max(run_remaining, 1000)))
        d["taskforce_members"] = members
        d["taskforce_budget"] = tb
    return d, used


# --- executors ---
def _pytest_python():
    """V63: pytest 用哪个解释器（run 63/64 死因：派单驱动以系统 python3
    启动，/usr/bin/python3 无 pytest；pytest 9.2.0 只装在仓库 .venv 里，
    两次 T2 执行输出都只有 `/usr/bin/python3: No module named pytest`）。
    候选顺序：仓库根（ONE_OS_ROOT，或 dispatch.py 所在仓库根）下的
    .venv/bin/python → 当前解释器。每个候选以一次 `import pytest`
    探针实测（不是只看文件存在）：首个真正能 import pytest 的胜出；
    全部不通过时返回首个存在可执行的候选（让 pytest 报真实错误，
    不静默换一个更错的）。永不抛错。"""
    candidates = []
    _root = os.environ.get("ONE_OS_ROOT")
    if _root:
        candidates.append(Path(str(_root)) / ".venv" / "bin" / "python")
    try:
        candidates.append(Path(__file__).resolve().parent.parent / ".venv" / "bin" / "python")
    except Exception:
        pass
    candidates.append(Path(sys.executable))
    seen, usable = [], None
    for c in candidates:
        try:
            if not (c.is_file() and os.access(str(c), os.X_OK)):
                continue
        except Exception:
            continue
        key = str(c)
        if key in seen:
            continue
        seen.append(key)
        if usable is None:
            usable = key
        try:
            pr = subprocess.run([key, "-c", "import pytest"], capture_output=True,
                                timeout=30)
            if pr.returncode == 0:
                return key
        except Exception:
            continue
    if usable is not None:
        return usable
    return sys.executable


def _run_pytest_full(workdir):
    """Run a REAL pytest and return (note, output, returncode).
    --tb=line: every failure is exactly one line
    `<file>:<line>: <ExcType>: <message>` — the file tells whether the
    failure is in the test file or in the implementation, which is
    what _pytest_classify needs (N-1). The note keeps the old
    one-line contract: its last line is the summary (the C4 gate reads
    the last line of the tech task's submit evidence)."""
    root = Path(workdir)
    tests = [p for p in root.rglob("test_*.py")] + [p for p in root.rglob("tests") if p.is_dir()]
    if not tests:
        return "pytest 实测：工作目录内无测试文件（未运行）", "", 5
    try:
        r = subprocess.run([_pytest_python(), "-m", "pytest", "--tb=line", "-q", str(root)],
                           capture_output=True, text=True, timeout=120, cwd=str(root))
    except Exception as e:
        return "pytest 实测：运行失败（%s）" % e, "", -1
    out = (r.stdout or "") + (r.stderr or "")
    last = [ln for ln in out.strip().splitlines() if ln.strip()]
    tail = last[-1][:200] if last else "(无输出)"
    if r.returncode == 0:
        return "pytest 实测通过：%s" % tail, out, r.returncode
    if r.returncode == 5:
        return "pytest 实测：无测试被收集（%s）" % tail, out, r.returncode
    return "pytest 实测未通过：%s" % tail, out, r.returncode


def _run_pytest(workdir):
    """Run a REAL pytest on the Codex workdir and return a one-line
    summary. The agent's text summary is unreliable (it may omit the
    test result), and the submit's program check C6 rejects evidence
    that mentions a test file without a pass marker. A real test run
    grounds the evidence: "pytest 实测：3 passed" is true, and a
    failure is reported honestly instead of being hidden.
    The full output is also saved to pytest-last-run.log in the
    workdir (N-1: the old code kept only the last line, so the
    traceback was thrown away and the next redo had nothing to fix)."""
    note, out, _rc = _run_pytest_full(workdir)
    try:
        Path(workdir, "pytest-last-run.log").write_text(out, encoding="utf-8")
    except Exception:
        pass
    return note


# --- N-1：pytest 失败分类（测试文件缺陷 vs 实现失败） ---
# 收集/装配期错误（在测试文件里 mock 不存在的属性、import 失败、
# agent 数或模型 id 不合规）是测试文件缺陷：实现可能完全是对的，
# 重跑整个 Codex 只会烧掉一次完整调用还修不到点子上。断言失败才
# 是实现问题。--tb=line 每条失败一行 `<文件>:<行>: <异常>: <消息>`，
# 异常发生在哪个文件，就说明哪边错了。
_TEST_DEFECT_EXCEPTIONS = ("AttributeError", "ImportError", "ModuleNotFoundError",
                           "NameError", "MafError", "InvalidModelError", "TypeError")


def _pytest_classify(output, returncode, workdir=None, repo_root=None):
    """Classify a pytest run: (status, detail).
    status: 'pass' | 'test_defect' | 'impl_failure' | 'no_tests' |
    'impl_missing'. detail: the precise failure lines (file:line +
    exception) for the driver to feed the next attempt. Unparseable
    non-zero output is impl_failure (old behaviour, never silently
    re-labelled). V49: an AttributeError in a test file for an
    attribute that exists nowhere (workdir target or repo) is
    'impl_missing' - the implementation was never written - not a
    test defect (run 17). workdir/repo_root are only needed for
    that check; without them the old classification applies."""
    if returncode == 0:
        return "pass", ""
    if returncode == 5:
        return "no_tests", ""
    out = output or ""
    if "ERROR collecting" in out or "error during collection" in out:
        lines = [ln.strip() for ln in out.splitlines()
                 if ln.strip().startswith("E   ") or "ERROR collecting" in ln]
        return "test_defect", "；".join(lines[:4])[:500] or "收集失败"
    # --tb=line failure lines: /path/test_x.py:33: AttributeError: ...
    # V65: the line number is captured and carried into the detail
    # (run 69/70: the old regex matched ":\d+:" but dropped it, so the
    # redo feedback never named the failing line).
    _fail_re = re.compile(r"^(.+\.py):(\d+):\s+([\w\.]+):\s*(.*)$")
    found = []  # (file, lineno, exc_short, message)
    for ln in out.splitlines():
        m = _fail_re.match(ln.strip())
        if not m:
            continue
        fpath, lineno, exc, msg = m.group(1), m.group(2), m.group(3), m.group(4)
        exc_short = exc.split(".")[-1]
        found.append((fpath, lineno, exc_short, msg))
    if not found:
        return "impl_failure", ""
    defect_lines = []
    impl_lines = []
    missing_lines = []
    if workdir is not None and repo_root is None:
        repo_root = Path(__file__).resolve().parent.parent
    for fpath, lineno, exc_short, msg in found:
        is_test_file = Path(fpath).name.startswith("test_")
        _loc = "%s:%s" % (Path(fpath).name, lineno)
        if exc_short == "AssertionError":
            impl_lines.append("%s: %s: %s" % (_loc, exc_short, msg))
        elif exc_short in _TEST_DEFECT_EXCEPTIONS and is_test_file:
            # V49: an AttributeError for an attribute that exists
            # nowhere is implementation-missing, not a test defect
            # (run 17: the tests were line-identical to run 16's;
            # only the implementation was missing). Other
            # AttributeErrors stay test defects (e.g. mocking a
            # non-existent attribute says "does not have the
            # attribute", a different message).
            if exc_short == "AttributeError" and workdir is not None:
                _m = re.search(r"module '([\w\.]+)' has no attribute '(\w+)'", msg)
                if _m and not _t2_attr_exists_in_workdir(workdir, repo_root, _m.group(1), _m.group(2)):
                    # V65: state the fact (test file:line references a
                    # missing attribute) and the legitimate options.
                    # Never phrase "write it into the production
                    # module" as the required fix: a new module is an
                    # equally valid deliverable, and no read-only
                    # module may be touched just to satisfy a
                    # "must change an existing file" check (run 69:
                    # that wording pushed Codex into a +9-line stub
                    # in the workdir dispatch.py copy, contradicting
                    # the instruction's read-only rule).
                    missing_lines.append(
                        "实现缺失：测试 %s 引用了 %s.%s，该属性在目标文件与仓库 src/ 中均不存在；"
                        "须按指令交付该实现（新建模块或改动目标文件均可），不得仅为满足“须改动现有文件”"
                        "而改动指令指定只读的生产模块" % (_loc, _m.group(1), _m.group(2)))
                    continue
            defect_lines.append("%s: %s: %s" % (_loc, exc_short, msg))
        elif exc_short in _TEST_DEFECT_EXCEPTIONS and not is_test_file:
            impl_lines.append("%s: %s: %s" % (_loc, exc_short, msg))
        else:
            impl_lines.append("%s: %s: %s" % (_loc, exc_short, msg))
    if missing_lines:
        return "impl_missing", "；".join(missing_lines + impl_lines + defect_lines)[:800]
    if impl_lines:
        return "impl_failure", "；".join(defect_lines + impl_lines)[:800]
    return "test_defect", "；".join(defect_lines)[:800]


def _pytest_failure_line(evidence):
    """The 'pytest 失败详情：…' line from an evidence text, if any —
    the precise failure for the next redo's feedback (N-1)."""
    for ln in (evidence or "").splitlines():
        if ln.startswith("pytest 失败详情："):
            return ln[:500]
    return ""


class _TestFileDefectError(RuntimeError):
    """A pytest run failed because the TEST FILE is defective (not the
    implementation) — N-1. Carries .detail (the precise failure lines)
    and .used (the settled Codex tokens, R-2 accounting: the driver
    must record `used` before doing anything else). The driver feeds
    .detail to the next attempt with '只修测试，不动实现' — it must
    NOT burn a review cycle on a test defect, and must NOT redo the
    whole implementation."""
    def __init__(self, message, detail="", used=0, changed=None):
        super().__init__(message)
        self.detail = detail or message
        self.used = int(used or 0)
        # V73: the round's changed-file list, so the attempt loop can
        # learn a failed round DID change a file (run 85: the test
        # defect round still keeps the implementation it wrote).
        self.changed = list(changed or [])


def _file_hashes(workdir):
    """Relative path -> md5 for regular files under workdir, recursive
    (R-1: staged targets live at workdir/src/*.py; a flat-only hash
    would miss them and the redo check would call a real change 'no
    change'). Keys are '/'-joined relative paths."""
    out = {}
    try:
        root = Path(workdir)
        for p in root.rglob("*"):
            if p.is_file():
                try:
                    out[p.relative_to(root).as_posix()] = hashlib.md5(p.read_bytes()).hexdigest()
                except Exception:
                    out[p.relative_to(root).as_posix()] = None
    except Exception:
        pass
    return out


def _visible_excerpt(workdir, limit=4000):
    """Visible text of the main deliverable (first .html file, else the
    first file), tags/scripts/styles stripped. Returns (excerpt,
    complete): complete is True when the whole visible text fits in
    the limit, so the reviewer can tell a full excerpt from a prefix.
    The old 800-char prefix cut a 7-day roster off at Dec 6 (run 8)
    and the quality reviewer rightly flagged it — the excerpt now
    covers 4000 chars and is labelled 全文/截取."""
    try:
        root = Path(workdir)
        actual = sorted(p.name for p in root.iterdir() if p.is_file())
        main = next((n for n in actual if n.endswith((".html", ".htm"))),
                    actual[0] if actual else None)
        if not main:
            return "", True
        raw = (root / main).read_text(encoding="utf-8", errors="ignore")
        body = re.search(r"<body[^>]*>(.*)</body>", raw, re.S | re.I)
        visible = body.group(1) if body else raw
        visible = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", visible, flags=re.S | re.I)
        visible = re.sub(r"<[^>]+>", " ", visible)
        visible = re.sub(r"\s+", " ", visible).strip()
        return visible[:limit], len(visible) <= limit
    except Exception:
        return "", True


# --- F-RUN-1：Codex 提示词分流（建站类 / 改代码类） ---
# 判定写进代码（不在模型手里）：只有“功能上线”模板的 codex 任务是
# 改代码类——它改的是 1 号自己的现有代码；建站/短视频/选品的 codex
# 任务是建站类——从零做页面。改代码类必须在指令或 T1 需求文档里写明
# 要改的 src/*.py 或 src/*.js，否则诚实拦下，不产出替代模块（run 1 的教训：T2
# 交了个独立玩具模块，maf.py 一行没动）。
CODE_KIND_SITE = "site"
CODE_KIND_CODE = "code"


def _code_targets_from_text(text):
    """Repo-relative target files named in an instruction / strategy
    text (e.g. '改 src/maf.py 的 handoff 路径' -> ['src/maf.py']).
    .py may be named bare ('maf.py') or with src/ ('src/maf.py');
    .js must be named with the full src/ path ('src/static/app.js').
    A bare 'app.js' line citation (e.g. 'app.js:14') is NOT a target:
    bare names normalize to src/<name>, which is only correct for
    files directly under src/ — and a bare 'app.js' would normalize
    to the nonexistent 'src/app.js', a phantom second target that
    the two-target rule could never see changed. Normalized to
    src/<path>; duplicates removed, order kept."""
    out = []
    for m in re.finditer(r"(?:src/([\w\-/]+\.(?:py|js))|([\w\-/]+\.py))\b", text or ""):
        g = m.group(1) if m.group(1) is not None else m.group(2)
        p = "src/" + g.lstrip("/")
        if p not in out:
            out.append(p)
    return out


def _stage_code_targets(repo_root, workdir, targets, preserve=False):
    """Copy each target file from the repo into the workdir, preserving
    its repo-relative path (R-1: `workdir/src/maf.py`, not flat
    `workdir/maf.py`). The prompt, the diff check and the pytest
    overlay all read the same relative path — one口径, four places.
    Raises when a named target does not exist in the repo.
    V65: a target that does not exist in the repo is a NEW-FILE
    target, not an error (run 69 / audit v9: the instruction named
    only the new module src/rule_audit_check.py and staging raised
    RuntimeError before any Codex call, so the task could never run).
    A missing target is skipped (nothing to copy) but stays in the
    returned staged list: the executor creates it, and the downstream
    checks (_code_change_summary, _t2_missing_functions) already skip
    absent targets and judge new files on their own. The honest block
    for "no targets named at all" stays in codex_execute (targets
    empty -> raise) — this change only stops a named new file from
    being treated as a missing existing file.
    preserve=True (redo, attempt >= 2; N-1 staging decision): a target
    that already exists in the workdir AND differs from the repo
    original is a previous attempt's change — keep it, do NOT
    overwrite it with the pristine copy. The resume/run-2 lesson:
    re-staging pristine on every redo wiped attempt 1's correct
    change before attempt 2 started, turning a test-only fix into a
    full reimplementation (another ~60k tokens, and a different
    failure mode). Attempt 1 always stages pristine, so no stale
    state leaks across runs or tasks; a redo fixes in place, guided
    by the precise failure feedback. A preserved change is still
    judged by the diff check (it must differ from the repo) and by
    the pytest overlay — preserving never passes a bad change."""
    staged = []
    for t in targets:
        src = Path(repo_root) / t
        if not src.is_file():
            # V65: new-file target — nothing to copy; the executor
            # creates it. Recorded as staged so callers see the full
            # target list, not just the pre-existing files.
            staged.append(t)
            continue
        dst = Path(workdir) / t
        if preserve and dst.is_file():
            try:
                if hashlib.md5(dst.read_bytes()).hexdigest() != hashlib.md5(src.read_bytes()).hexdigest():
                    staged.append(t)
                    continue
            except Exception:
                pass
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        staged.append(t)
    return staged


def _stage_workdir_reference(repo_root, workdir):
    """v92 item 3: complete the Codex workdir with real reference
    material (read-only). Stages, best-effort (a failure is reported
    in the returned dict and never raises -- the execution must not
    break on a reference):
    - ref/prod-src/ : the full production src/ tree except tests/ (so
      Codex can read any module, not just the staged targets).
    - ref/tests/ : the production test suite (so Codex can read and
      extend the real tests).
    - ref/test.db : a schema-only isolated test database -- the
      production schema copied as DDL through a READ-ONLY connection,
      ZERO data rows. Never the production DB file itself, never
      production data. Codex can create/drop tables and rows in it
      freely; it is per-task and disposable.
    - ref/README.md : what each reference is, and that all of it is
      read-only reference (the writable deliverable is the staged
      target files, not ref/).
    The workdir stays workspace-write sandboxed; nothing here grants
    production write access."""
    out = {"prod_src": False, "tests": False, "test_db": False, "readme": False, "error": ""}
    try:
        ref = Path(workdir) / "ref"
        ref.mkdir(parents=True, exist_ok=True)
        src_dir = Path(repo_root) / "src"
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo")
        prod_src = ref / "prod-src"
        if src_dir.is_dir():
            shutil.copytree(src_dir, prod_src, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "tests"))
            out["prod_src"] = True
        tests_src = src_dir / "tests"
        if tests_src.is_dir():
            shutil.copytree(tests_src, ref / "tests", dirs_exist_ok=True, ignore=ignore)
            out["tests"] = True
        # Schema-only test DB: copy the DDL (not the data) from the
        # live DB through a read-only connection. DB is the already
        # imported live-DB path (from .db).
        try:
            src_db = str(DB)
            test_db = ref / "test.db"
            if test_db.exists():
                test_db.unlink()
            ro = sqlite3.connect("file:%s?mode=ro" % src_db, uri=True)
            try:
                ddl = [r[0] for r in ro.execute(
                    "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY rowid").fetchall()]
            finally:
                ro.close()
            conn = sqlite3.connect(str(test_db))
            try:
                conn.execute("PRAGMA foreign_keys=OFF")
                for stmt in ddl:
                    try:
                        conn.execute(stmt)
                    except Exception:
                        continue
                conn.commit()
            finally:
                conn.close()
            out["test_db"] = True
        except Exception as e:
            out["error"] = "test.db: %s" % e
        try:
            (ref / "README.md").write_text(
                "# 工作目录参考材料（只读）\n\n"
                "- `ref/prod-src/`：生产源码全文（除 tests/），只读参考。读任意模块请用这里，不要猜。\n"
                "- `ref/tests/`：生产测试套件全文，只读参考。新增/修改测试请仿照这里的写法。\n"
                "- `ref/test.db`：隔离测试数据库，只有表结构、零数据行。可自由建表、插数据、跑查询；\n"
                "  绝不是生产数据库，里面没有任何生产数据。不要把生产 DB 文件拷进来。\n"
                "- 真正要改的交付文件是工作目录根部按仓库相对路径 staged 的目标文件（如 `src/dispatch.py`），\n"
                "  不是 ref/ 里的副本。改 ref/ 里的文件不会进入交付 diff。\n",
                encoding="utf-8")
            out["readme"] = True
        except Exception:
            pass
    except Exception as e:
        out["error"] = (out["error"] + "; " if out["error"] else "") + str(e)
    return out


def _stage_patch_helper(repo_root, workdir):
    """Stage the driver-owned safe patch applier (V71 item 1) into the
    workdir root, next to the targets. The executor's only tool is the
    shell; the model must be able to apply a patch file without
    passing its content as a shell argument (run 83 r1: bash expansion
    destroyed it). The helper reads the patch from the file, validates
    every hunk before writing, and applies atomically. Staged before
    the pre-call snapshot so it lands in the task baseline (never a
    model deliverable) and is excluded from the changed/new-file
    counts by name (see _codex_changed_files / _t2_new_files).
    Raises RuntimeError when the helper is missing from the repo:
    without it the run would silently fall back to the broken shell
    path, so the failure must be loud and early. Pure, no model call."""
    _src = Path(repo_root, "src", _ONEOS_PATCH_HELPER)
    if not _src.is_file():
        raise RuntimeError("V71 safe patch helper missing from repo: %s" % _src)
    _dst = Path(workdir, _ONEOS_PATCH_HELPER)
    shutil.copyfile(_src, _dst)
    return _dst


def _t2_attr_exists_in_workdir(workdir, repo_root, module, attr):
    """True when module <module> defines <attr> (in the workdir copy or
    the repo original), OR when <attr> is defined in ANY repo src/
    module (the test may reference the wrong module - that is a test
    defect, not a missing implementation). False only when <attr>
    exists nowhere: the implementation was never written. Used by
    _pytest_classify and _t2_impl_presence_check."""
    rel = None
    if module.startswith("src."):
        rel = "src/%s.py" % module.split(".", 1)[1].replace(".", "/")
    elif "." not in module:
        rel = "src/%s.py" % module
    else:
        return True  # stdlib / third-party module: not our target
    # V58: a bare `class Foo:` (no base list, no parens) is a
    # definition too — the old `\\(`-only regex missed it, so the (b)
    # check reported a real class as missing (run 45 fixture:
    # maf._MeteredClient).
    _def_re = re.compile(r"(?m)^(?:def|class)\s+%s\s*[\(:]" % re.escape(attr))
    _assign_re = re.compile(r"(?m)^%s\s*=" % re.escape(attr))
    for base in (Path(workdir), Path(repo_root)):
        f = base / rel
        if f.is_file():
            src = f.read_text(encoding="utf-8", errors="ignore")
            if _def_re.search(src) or _assign_re.search(src):
                return True
    # Not in the named module: is it defined in any other repo module?
    src_dir = Path(repo_root) / "src"
    if src_dir.is_dir():
        for f in sorted(src_dir.glob("*.py")):
            if f.name == Path(rel).name:
                continue
            try:
                s = f.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            if _def_re.search(s) or _assign_re.search(s):
                return True
    return False


def _workdir_test_files(workdir):
    """All test_*.py under the workdir, recursively, EXCLUDING ref/
    (the observer's evidence snapshots are not the submission's
    tests). V58: the old flat glob missed src/tests/ (run 43 + run 47:
    the test file was on disk in the very directory the driver stages
    the regression-gate test, yet discovery said 'no tests' while the
    same flow's rglob coverage listed the test names — self-
    contradictory evidence). Sorted, deduped by path."""
    root = Path(workdir)
    out = []
    for p in sorted(root.rglob("test_*.py")):
        if not p.is_file():
            continue
        try:
            _rel = p.relative_to(root)
        except ValueError:
            continue
        if "ref" in _rel.parts:
            continue
        out.append(p)
    return out


def _t2_tested_functions(workdir):
    """[(function_name, target_relpath, test_relpath, lineno)]
    referenced by the workdir's test files: `from src import <mod>` +
    `<mod>.<name>(`, or `from src.<mod> import <name>` + bare
    `<name>(`. Only src modules are tracked (stdlib / third-party
    names are not tested functions); names defined in the test file
    itself are excluded. The call site (test file + line) travels
    with each item so a missing-function failure can name it (V65:
    run 69's "请把 X 实际写进 Y" gave no location). Pure AST
    parsing, no model call, no import."""
    import ast
    out = []
    test_files = _workdir_test_files(workdir)
    for p in test_files:
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue
        try:
            _rel = p.relative_to(Path(workdir)).as_posix()
        except ValueError:
            _rel = p.name
        defined = {n.name for n in ast.walk(tree)
                   if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
        mod_alias = {}      # local name -> "src/<mod>.py"
        imported_names = {}  # local name -> "src/<mod>.py"
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod == "src":
                    for a in node.names:
                        mod_alias[a.asname or a.name] = "src/%s.py" % a.name
                elif mod.startswith("src."):
                    sub = mod.split(".", 1)[1].replace(".", "/")
                    for a in node.names:
                        imported_names[a.asname or a.name] = "src/%s.py" % sub
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                v = node.func.value
                if isinstance(v, ast.Name) and v.id in mod_alias:
                    if node.func.attr not in defined:
                        out.append((node.func.attr, mod_alias[v.id], _rel, node.lineno))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in imported_names and node.func.id not in defined:
                    out.append((node.func.id, imported_names[node.func.id], _rel, node.lineno))
    seen = set()
    res = []
    for item in out:
        if item not in seen:
            seen.add(item)
            res.append(item)
    return res


def _t2_missing_functions(workdir, repo_root):
    """[(function_name, target_relpath, test_relpath, lineno)] for
    functions the workdir's new tests call that do not exist in the
    target file (nor anywhere in the repo src/). Pure AST parsing +
    file search, no model call."""
    missing = []
    for name, target, test_rel, lineno in _t2_tested_functions(workdir):
        f = Path(workdir) / target
        if not f.is_file() and not (Path(repo_root) / target).is_file():
            continue  # target module itself absent: cannot verify, let pytest decide
        mod = target[:-3].replace("/", ".") if target.endswith(".py") else target
        if not _t2_attr_exists_in_workdir(workdir, repo_root, mod, name):
            missing.append((name, target, test_rel, lineno))
    return missing


def _t2_missing_call_site(missing):
    """'test_relpath:lineno' for the first missing function, or ''."""
    if not missing:
        return ""
    try:
        return "%s:%s" % (missing[0][2], missing[0][3])
    except Exception:
        return ""


def _t2_impl_presence_check(workdir, targets, repo_root, new_files=None):
    """Program check for a code-kind T2 submission (V49 check 2): the
    implementation must actually be written into the target file.
    V58: split by task morphology —
    (a) for a modify-existing-file task: at least one target's diff vs
    the repo original is non-empty (reuses _code_change_summary,
    F-RUN-1, so its wording and the R12g/R12i expectations are
    unchanged; the detail gains an 'implementation not written' suffix
    naming the first missing function when there is one);
    (a') for a new-file task (targets read-only by instruction):
    genuine new implementation files count as the implementation
    (run 45: seven new entries + tests + DESIGN.md, dispatch.py
    zero-change by instruction, must NOT be rejected as 'not
    written'); a same-named shadow module does not count;
    (b) every function the workdir's new tests call exists in the
    target file.
    Returns (ok, detail); on failure detail is an actionable message
    that also carries the phrase 'implementation not written'. Pure
    file comparison + AST parsing, no model call."""
    try:
        _code_change_summary(repo_root, workdir, targets, new_files=new_files)
    except RuntimeError as e:
        _missing = _t2_missing_functions(workdir, repo_root)
        _suffix = "；实现未写入目标文件"
        if _missing:
            # V65: name the call site; state the fact and the
            # legitimate options. Never phrase "write it into the
            # production module" as the required fix (run 69: that
            # wording pushed Codex into a +9-line stub in the workdir
            # dispatch.py copy, contradicting the instruction's
            # read-only rule).
            _site = _t2_missing_call_site(_missing)
            _suffix += ("，测试 %s 引用的 %s 在 %s 中不存在；须按指令交付该实现"
                        "（新建文件亦可），不得仅为满足“须改动现有文件”而改动指令指定只读的模块"
                        % (_site, _missing[0][0], _missing[0][1]))
        return False, str(e) + _suffix
    _missing = _t2_missing_functions(workdir, repo_root)
    if _missing:
        name, target = _missing[0][0], _missing[0][1]
        return False, ("实现未写入目标文件：测试 %s 引用的 %s 在 %s 中不存在；"
                       "须按指令交付该实现（新建文件亦可），不得仅为满足“须改动现有文件”"
                       "而改动指令指定只读的模块"
                       % (_t2_missing_call_site(_missing), name, target))
    return True, ""


class _CodexPostCheckError(RuntimeError):
    """A Codex post-check failure that still carries the settled token
    count (R-2). run_with_budget already settled the call into the
    budget file before this is raised; the driver must record `used`
    into the run counter instead of dropping it. V73: also carries
    .changed — the round's changed-file list, so the attempt loop can
    learn a failed round DID change a file (run 85 r1 landed the
    mechanism then failed the checklist; the old code dropped that
    fact with the raise, and the next round re-staged pristine)."""
    def __init__(self, message, used=0, changed=None):
        super().__init__(message)
        self.used = int(used or 0)
        self.changed = list(changed or [])


class _ImplementationMissingError(_CodexPostCheckError):
    """A code-kind T2 submission has no implementation actually written
    into the target file (V49 check 2) - the workdir target is
    unchanged from production, or a function the new tests call does
    not exist in it. A subclass of _CodexPostCheckError (it IS a Codex
    post-check failure carrying settled tokens, R-2), so the R12g/R12i
    'no change' tests still catch it; the driver treats it distinctly
    (impl_missing_reason, 'only change the implementation, not the
    tests') instead of the generic execution-failure feedback. Carries
    .detail (the precise missing item + what to write where) and
    .used. The driver feeds .detail to the next attempt - it must NOT
    be misread as a test-file defect (run 17: the tests were
    line-identical to run 16's; only the implementation was missing)."""
    def __init__(self, message, detail="", used=0, changed=None):
        super().__init__(message, used, changed)
        self.detail = detail or message


class _ChecklistFailureError(_CodexPostCheckError):
    """A code-kind T2 submission whose implementation landed but whose
    delivery is incomplete (V76, run 88): the pre-review disk
    checklist found missing items (no test file, no pytest log, no
    DESIGN.md). A subclass of _CodexPostCheckError (it IS a Codex
    post-check failure carrying settled tokens and .changed, R-2/V73).
    Carries .detail — the missing-items list PLUS the real changed
    lines of the targets, so the next round (the test round) can write
    assertions against the real source instead of reconstructing it
    from a truncated `sed` read (run 88 r3 invented `/iter/runs` and
    a wrong catch tail because its prompt contained no real line-14
    text at all). The driver feeds .detail to the next attempt
    untruncated — the generic exec_fail_reason path caps at 500 chars,
    which would cut off exactly the line tail the test round needs
    (mirrors _ImplementationMissingError's .detail contract)."""

    def __init__(self, message, detail="", used=0, changed=None):
        super().__init__(message, used, changed)
        self.detail = detail or message


class _TranscriptConfirmationError(_CodexPostCheckError):
    """The Codex transcript ends with a confirmation/request sentence
    instead of a delivery (run 76 r3: "如果你希望，我下一步将直接继续
    执行"; run 77 T2 r1: "如果你确认，我现在就开始改文件并提交完整
    交付物"). The executor stopped to ask instead of finishing, so the
    round fails into redo feedback without consuming a review
    opportunity. Subclasses _CodexPostCheckError (carries .used)."""


class _NoToolCallError(_CodexPostCheckError):
    """A Codex round that landed nothing, even after the driver's
    in-round re-prompts — zero tool calls (V77, run 89 r2/r3: two
    consecutive rounds, one plan sentence each, 48/46 completion
    tokens, finish_reason=stop) or read-only calls (V78, run 91 r1/r2:
    one read call each, then stop, zero bytes landed). The driver
    accepted each no-landing turn as the round's result and failed it
    downstream as a checklist miss, so the next round's feedback never
    named the actual failure. Carries .detail (the plan text + what to
    do instead) and .used (the accumulated tokens of all calls in the
    round, re-prompts included). The attempt loop feeds .detail to the
    next attempt as the failure reason. It is NOT an
    _ImplementationMissingError (the presence check never ran — the
    model never touched a file) and NOT a _ChecklistFailureError (the
    missing files are the symptom, not the cause)."""

    def __init__(self, message, detail="", used=0, changed=None):
        super().__init__(message, used, changed)
        self.detail = detail or message


class _RunBudgetExceededError(_CodexPostCheckError):
    """The run cap refuses another Codex call (V79, run 92 RC2):
    the pre-call decision found the remaining run budget smaller
    than the expected cost of the next call (single-pass for the
    first call of a round, max of the last call's actual settle and
    the multi-call expected cost for a re-send). A subclass of
    _CodexPostCheckError (it IS a Codex post-check failure: the
    round cannot proceed), carrying .detail and .used (the round's
    spent tokens so far) so the attempt loop can add them and
    finish the run as stopped_budget instead of re-running the
    same prompt into a further overrun. It is NOT a retryable
    execution failure: the attempt loop handles it in its own
    branch and never sleeps-and-continues on it."""

    def __init__(self, message, detail="", used=0, changed=None):
        super().__init__(message, used, changed)
        self.detail = detail or message


def _run_budget_stop_reason(spent, budget_tokens):
    """Terminal-state wording for a run that hit its cap (V79, run
    92 RC2 backstop): spent > cap is an OVERRUN -- an independent
    terminal state, named as such instead of a silent overshoot
    inside `failed` (run 92 ended at 360,998 / 300,000 with no
    overrun state anywhere); spent == cap is plain exhaustion.
    Returns None while budget remains."""
    if spent > budget_tokens:
        return "派单预算已超上限（已用 %d / 上限 %d）" % (spent, budget_tokens)
    if spent >= budget_tokens:
        return "派单预算已用完（已用 %d / 上限 %d）" % (spent, budget_tokens)
    return None


# v96 item 6b (run 100 resume-8): hard ceiling on one assembled
# Codex prompt, in the assembler's token measure (chars x 0.9). The
# resume-8 prompt was ~75,500 chars (~68,000 estimated tokens) and
# each tool round-trip re-sent it, so one call settled 273,579. The
# ceiling bounds only the OPTIONAL parts (T1 excerpt, ref/ block) --
# the assembler degrades those to fit and never truncates the
# instruction, so a 60,000 ceiling trims the current prompt's ref
# block from full to head/compact (the model still reads the full
# files from ref/ in the workdir) and hard-bounds future growth as
# more files are cited. It does NOT by itself cap a call's settle
# (round-trips multiply the prompt); the T2 gate (6a) is the
# prevention, this is the bound.
_CODEX_PROMPT_MAX_TOKENS = 60000


def _codex_prompt_budget(remaining, prem):
    """The prompt-token budget for one Codex prompt assembly: the
    tighter of the run remaining, the project remaining, and the
    v96 hard ceiling. Pure, no model call."""
    return min(remaining, prem, _CODEX_PROMPT_MAX_TOKENS)


def _codex_next_call_allowed(remaining, prompt, last_settle=None):
    """Pure pre-call budget decision (V79, run 92 RC2): may the
    driver make one more Codex call with `remaining` run budget?
    Returns (allowed, expected). The first call of a round is
    judged on its single-pass expected settle (extra_trips=0) --
    a round must NOT be refused on the PREVIOUS round's settle
    (run 92 r2 started with 117,998 remaining, less than r1's
    153,648 settle, but actually cost 77,520 and fit). A re-send
    is judged on max(last call's actual settle, the multi-call
    expected settle): the re-send re-sends the full prompt plus
    the note, and its settle is at least the last call's. Run 92
    r3: first call allowed (33,843 < 40,478), re-send refused
    (max(24,197, 85,146) > 16,281) -- the re-send is exactly what
    pushed the run to 360,998."""
    if last_settle is None:
        _expected = codex_client._codex_expected_settle_tokens(
            prompt, extra_trips=0)
    else:
        _expected = max(
            int(last_settle),
            codex_client._codex_expected_settle_tokens(prompt))
    return (_expected <= remaining, _expected)


# V68 item 5: confirmation/request phrases that mark a transcript as
# "stopped to ask" rather than delivered. Matched as substrings — the
# executor's own words, not a reviewer's paraphrase.
# V69 item 1: "请允许我" added (run 80 r3: "请允许我现在直接开始改……"
# contains "允许我" but not "允许我继续", so the v68 table missed it);
# bare "允许我" is handled below with a negation guard. The instruction
# bans "允许我……" generically.
_TRANSCRIPT_CONFIRMATION_PHRASES = (
    "如果你希望", "如果你确认", "如果你同意", "要不要继续", "允许我继续", "请确认是否",
    "请允许我",
)


def _transcript_has_confirmation(text):
    """Return the matched confirmation phrase in a Codex transcript, or
    "" when the transcript contains none. Pure, no model call."""
    for phrase in _TRANSCRIPT_CONFIRMATION_PHRASES:
        if phrase in (text or ""):
            return phrase
    # V69 item 1: bare "允许我" ("允许我现在……" without 请 is the same
    # request form). NOT the negated "不允许我" — a transcript quoting
    # the ban ("指令要求不允许我只回计划") is not asking permission.
    _body = text or ""
    _idx = _body.find("允许我")
    while _idx != -1:
        if _idx == 0 or _body[_idx - 1] != "不":
            return "允许我"
        _idx = _body.find("允许我", _idx + 1)
    return ""


# V77 item 1 (run 89 r2/r3): explicit-refusal phrases that end the
# in-round re-prompt loop. A model that declines the task outright
# ("我无法完成这个任务") must not be re-asked at full prompt cost —
# the round fails at once with the refusal as its reason. Matched as
# substrings of the model's own transcript text. Narrow on purpose:
# a plan sentence ("先按本轮要求落测试文件") matches nothing here, and
# a transcript merely quoting the ban ("指令要求不允许我只回计划")
# contains none of these phrases.
_TRANSCRIPT_REFUSAL_PHRASES = (
    "无法完成", "做不到", "不能完成", "无法执行", "不能执行", "我做不到", "无法做到",
)


def _transcript_is_refusal(text):
    """True when a Codex transcript explicitly declines the task.
    Pure, no model call."""
    _body = text or ""
    return any(p in _body for p in _TRANSCRIPT_REFUSAL_PHRASES)


def _t2_new_impl_files(workdir, repo_root, new_files):
    """New IMPLEMENTATION files among new_files: .py files that are
    not tests, not under ref/, not transcripts, and whose basename does
    NOT collide with any repo src/ module. A same-named new module is
    a look-alike/shadow (the F-RUN-1 abuse this check was built to
    catch — it would overwrite the real module in the flat overlay),
    not a new implementation. V58: run 45's task is all-new-files with
    dispatch.py read-only by instruction — a correct from-scratch
    implementation must be recognised as one."""
    # V58: only repo src/ modules can be shadowed in the overlay
    # (flat workdir *.py -> tmp/src/, workdir/src/ -> tmp/src/) — the
    # whole-tree rglob also matched deploys/ workdir artifacts, so run
    # 45's own entries collided with themselves.
    try:
        _src_dir = Path(repo_root) / "src" if repo_root else None
        _repo_mods = {p.name for p in _src_dir.rglob("*.py")} if _src_dir and _src_dir.is_dir() else set()
    except Exception:
        _repo_mods = set()
    out = []
    for f in (new_files or []):
        _rel = str(f).replace("\\", "/")
        _parts = _rel.split("/")
        if "ref" in _parts:
            continue
        _base = _parts[-1]
        if not _base.endswith(".py"):
            continue
        if _base.startswith("test_"):
            continue
        if "-codex-transcript" in _base or _base.startswith("pytest-"):
            continue
        if _base in _repo_mods:
            continue
        out.append(f)
    return out


def _code_change_summary(repo_root, workdir, targets, new_files=None):
    """Diff each staged target against the repo original. Returns
    (changed_targets, summary_line). Raises when NO target changed at
    all — a fresh look-alike module is not a code change (F-RUN-1).
    V58: when no target changed but genuine new implementation files
    exist, returns ([], summary naming them) instead of raising.
    V47: new_files = files the executor actually created in the
    workdir. V60: caller-computed from the TASK-cumulative baseline
    (attempt-1 pre-call file set), not the per-attempt snapshot. The old
    message unconditionally claimed “只产出了新文件” — run 2's
    workdir had ZERO new files, so the sentence was false and sent
    the diagnosis down the wrong path. The claim now appears only
    when new files really exist, and names them."""
    import difflib
    changed = []
    parts = []
    for t in targets:
        orig = Path(repo_root) / t
        copy = Path(workdir) / t
        if not orig.is_file() or not copy.is_file():
            continue
        a = orig.read_text(encoding="utf-8", errors="ignore").splitlines()
        b = copy.read_text(encoding="utf-8", errors="ignore").splitlines()
        diff = list(difflib.unified_diff(a, b, lineterm=""))
        add = sum(1 for ln in diff if ln.startswith("+") and not ln.startswith("+++"))
        dele = sum(1 for ln in diff if ln.startswith("-") and not ln.startswith("---"))
        if add or dele:
            changed.append(t)
            parts.append("%s +%d/-%d 行" % (t, add, dele))
    # V68 (run 76 prerequisite 2; 1号's run-77 candidate, refined): a
    # two-target code task must change BOTH targets before it may
    # submit. The old rule only required any one target to change, so
    # run 76's r2 passed submission after changing only gateway.py.
    # Guarded by `changed`: the zero-change path below (including the
    # V58 genuine-new-file exception) is untouched — a new-file task
    # with two targets still passes via the exception, and a
    # zero-change task still raises the old message.
    if changed and len(targets) >= 2:
        missing = [t for t in targets if t not in changed]
        if missing:
            raise RuntimeError("改代码类任务未完成双目标改动：要求两目标文件 md5 均已变（目标：%s；未改动：%s），不提交" % (
                "、".join(targets), "、".join(missing)))
    if not changed:
        # V58: split by task morphology. A new-file task (targets
        # read-only by instruction) is not 'no change' when genuine
        # new implementation files exist — return them as the summary
        # instead of raising (run 45). Still raise when no target
        # changed AND no new implementation file exists (the run-2
        # look-alike case); a same-named shadow module does not count
        # (see _t2_new_impl_files). The new-file list in the error
        # names the total instead of silently truncating to 5 (run 45:
        # seven entries, none of them in the message).
        _impl = _t2_new_impl_files(workdir, repo_root, new_files)
        if _impl:
            _names = _impl if len(_impl) <= 10 else _impl[:10]
            _more = "" if len(_impl) <= 10 else "……共 %d 个新文件" % len(_impl)
            return [], "新增实现文件：%s%s" % ("、".join(_names), _more)
        if new_files:
            _nf = sorted(new_files)
            _shown = _nf if len(_nf) <= 10 else _nf[:10]
            _more = "" if len(_nf) <= 10 else "……共 %d 个新文件" % len(_nf)
            raise RuntimeError("改代码类任务未改动任何指定文件（%s），只产出了新文件（%s%s），不提交" % (
                "、".join(targets), "、".join(_shown), _more))
        raise RuntimeError("改代码类任务未改动任何指定文件（%s），且未产出新文件，不提交" % "、".join(targets))
    return changed, "、".join(parts)


def _design_diff_count_ok(design_text, add, dele):
    """Whether DESIGN.md carries the diff line count (+add/-dele)
    for a changed target (V79, run 92 item 6): accepts the
    '+N/-M 行' form _code_change_summary prints, or the Chinese
    '新增 N 行，删除 M 行' form. The count must match exactly --
    a wrong count is not a pass, and a DESIGN.md with no count at
    all (run 92's: '本轮新增文件：DESIGN.md（非空）') is not one."""
    _t = design_text or ""
    if re.search(r"\+\s*%d\s*/\s*-\s*%d\b" % (add, dele), _t):
        return True
    if re.search(r"新增\s*%d\s*行\s*[，,]\s*删除\s*%d\s*行" % (add, dele), _t):
        return True
    return False


def _delivery_checklist(workdir, targets, changed, repo_root, new_files=None):
    """Pre-review disk清单 check (V68, run 76 prerequisite 2): before a
    code-kind T2 submission reaches review, verify on disk that the
    delivery is complete — every target's md5 changed, a new test file
    exists, the pytest log is present, DESIGN.md exists. Returns the
    list of missing items (empty = pass). Pure file comparison, no
    model call. The md5 item is skipped for a genuine new-file task
    (changed == [] with new implementation files — the V58 exception):
    such a task's deliverable is the new files, not target diffs. The
    md5 comparison is independent of _code_change_summary's diff-line
    check (same conclusion, different measurement)."""
    import hashlib
    missing = []
    _wd = Path(workdir)
    _is_new_file_task = False
    if not changed:
        _is_new_file_task = bool(_t2_new_impl_files(workdir, repo_root, new_files))
    if not _is_new_file_task:
        for t in (targets or []):
            try:
                _a = hashlib.md5((Path(repo_root) / t).read_bytes()).hexdigest()
                _b = hashlib.md5((_wd / t).read_bytes()).hexdigest()
            except Exception:
                _a = _b = ""
            if not _a or not _b or _a == _b:
                missing.append("目标文件 %s md5 未变" % t)
    if not _workdir_test_files(workdir):
        missing.append("src/tests/ 无新测试文件")
    _log = _wd / "pytest-last-run.log"
    try:
        _log_ok = _log.is_file() and _log.stat().st_size > 0
    except Exception:
        _log_ok = False
    if not _log_ok:
        missing.append("pytest 日志缺失")
    _design = _wd / "DESIGN.md"
    try:
        _design_ok = _design.is_file() and _design.stat().st_size > 0
    except Exception:
        _design_ok = False
    if not _design_ok:
        missing.append("DESIGN.md 缺失")
    if _design_ok and not _is_new_file_task:
        # V79 (run 92 item 6): the instruction's r3 section
        # requires the submission evidence to list each changed
        # target's diff line count; run 92's DESIGN.md listed only
        # "本轮新增文件：DESIGN.md（非空）" and the checklist never
        # asked for the count. When a target really changed, its
        # DESIGN.md must carry that target's count (either accepted
        # form); the missing item names the exact measured token so
        # the redo round can satisfy it deterministically. Skipped
        # when DESIGN.md is missing (no double-report) or for a
        # new-file task (no target diff exists to count).
        import difflib
        try:
            _design_text = _design.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            _design_text = ""
        for _t in (targets or []):
            try:
                _a = (Path(repo_root) / _t).read_text(encoding="utf-8", errors="ignore").splitlines()
                _b = (_wd / _t).read_text(encoding="utf-8", errors="ignore").splitlines()
            except Exception:
                continue
            _add = _dele = 0
            for _ln in difflib.unified_diff(_a, _b, lineterm=""):
                if _ln.startswith("+++") or _ln.startswith("---") or _ln.startswith("@@"):
                    continue
                if _ln.startswith("+"):
                    _add += 1
                elif _ln.startswith("-"):
                    _dele += 1
            if _add == 0 and _dele == 0:
                continue
            if not _design_diff_count_ok(_design_text, _add, _dele):
                missing.append("DESIGN.md 未列目标文件 %s 的 diff 行数（实测 +%d/-%d 行）" % (_t, _add, _dele))
    return missing


_T1_SECTION_RE = re.compile(r"任务\s*1\s*[（(]")
_T2_SECTION_RE = re.compile(r"任务\s*2\s*[（(]")


def _strip_t1_section(ctx):
    """V62: strip the T1-only section out of a T2 Codex prompt. The
    instruction's 任务 1 节 ('T1 文档的全部内容是以下四个/五个代码块，
    不得有任何其他文字') constrains ONLY the T1 analyst/reviewer's
    document output, but the driver used to paste the whole instruction
    verbatim into the T2 prompt, so Codex read it as a constraint on
    its own round and asked for a choice between the two mutually
    exclusive deliverables (run 58: three executions, zero changes;
    D5 proved the 'write files' instruction HAD arrived, the
    contradiction was in the prompt itself). The section is removed
    between the '任务 1（' and '任务 2（' markers and replaced with a
    one-line scope note; everything else (background, target files,
    任务 2, execution constraints) is kept verbatim. The T1
    requirements themselves are NOT lost: the T1 doc is appended
    separately as the '需求文档' excerpt (see codex_execute), marked
    as requirements input only. Conservative: when either marker is
    absent (e.g. the rule-audit instruction has no 任务 1/任务 2
    markers) the text is returned unchanged. Pure, no model call."""
    t = ctx or ""
    m1 = _T1_SECTION_RE.search(t)
    if not m1:
        return t
    m2 = _T2_SECTION_RE.search(t, m1.end())
    if not m2:
        return t
    return (t[:m1.start()]
            + "【任务 1（T1 需求与验收标准）节已剥离：该节的代码块数量与块外文字限制只针对 "
              "T1 分析员/复核员的文档输出，不约束本轮 T2；"
              "T1 需求内容见随附的需求文档摘录。】\n\n"
            + t[m2.start():])


_AUTONOMOUS_TAG = "autonomous-self-improve"
_AUTONOMOUS_INSTANCE_RE = re.compile(r"/root/inst-v\d+")


def _autonomous_instance(ctx):
    """Instance path permitted for an autonomous-self-improve run, or
    None. Scoped exemption (run 77 root cause): the T2 boilerplate
    forbids touching files outside the workdir and running pytest,
    which overrode the autonomous instruction's instance workflow —
    the executor never touched the instance. A run is autonomous only
    when its instruction carries the explicit tag AND names an instance
    path; anything else keeps the restriction verbatim. Fail closed:
    tag without a path, or a path without the tag, both return None.
    Pure, no model call."""
    t = ctx or ""
    if _AUTONOMOUS_TAG not in t:
        return None
    m = _AUTONOMOUS_INSTANCE_RE.search(t)
    return m.group(0) if m else None


def _autonomous_tail(ctx):
    """The closing instruction for a Codex prompt: the exemption tail
    for an autonomous run (may modify the designated instance dir and
    run pytest there), the verbatim restriction for every other run."""
    _inst = _autonomous_instance(ctx)
    if _inst:
        return ("本次任务是自主改进任务（标签 autonomous-self-improve）：除工作目录外，"
                "还允许修改隔离实例目录 %s 内的文件，并可在该实例内运行 pytest 验证"
                "（用生产 venv 的 python，带实例环境变量）；除工作目录和该实例目录外，"
                "不得改其他文件，不得部署，不得碰生产。" % _inst)
    return ("你只需写好文件，不用自己运行 pytest（测试由派单系统在工作目录内独立运行验证）。"
            "不要改工作目录以外的文件。")


def _codex_round_header(attempt, prev_changed):
    """The unconditional round header (V77 item 2, run 89 r3). Every
    assembled prompt starts with it, so the model always knows which
    execution this is — the instruction promises "提示词头会写明本轮
    是第几次执行", but the driver used to put the round number only in
    the diagnostic file header the model never sees, and the v75
    baseline note (the only in-prompt round marker) fires only when
    the previous round really changed a file. prev_changed is the
    previous round's changed-file list: None means unknown (no
    previous-round line), [] means the previous round changed nothing,
    a non-empty list names the landed files. Pure, no model call."""
    _prev = ""
    if attempt is not None and attempt > 1 and prev_changed is not None:
        if prev_changed:
            _prev = "上一轮落盘：%s。" % "、".join(prev_changed)
        else:
            _prev = "上一轮零落盘（未改动任何文件）。"
    return ("【驱动·本轮：第 %d 次执行（本任务共 %d 次执行机会）。"
            "只做指令为本轮指定的单元，不要做其他轮次的单元。%s】"
            % (attempt or 1, MAX_EXEC_ATTEMPTS, _prev))


# V77 item 3 (run 89 r1): target-file ground truth, injected from
# round 1. The Fix-3 attachment (v76) only reaches rounds after a
# failure; round 1's prompt contained zero real target-file text, so
# the model patched from an invented file. The driver stages the
# target into the workdir before assembly, so it can quote the real
# content here: the whole file when it fits, else head + tail with
# true line numbers and a labelled omission. A small file is quoted
# in full; a large file's head covers the entry/load code and its
# tail the wiring/cleanup (for run 89's target: head 7,500 chars
# covers lines 1–23, incl. the 1,673-char line 14 in full; tail
# 2,500 chars covers lines 139–140). Only the staged workdir file is
# quoted (disk truth at assembly time, same principle as the v75
# baseline note); a missing/unreadable target yields no block.
_CODEX_TARGET_GROUND_TRUTH_CAP = 10000


def _codex_target_ground_truth(workdir, targets, cap_chars=_CODEX_TARGET_GROUND_TRUTH_CAP):
    """Bounded real-content block for the staged targets. Returns ""
    when no target is staged (probe call / staging not done). Pure
    file reads, no model call."""
    _targets = [t for t in (targets or [])]
    if not _targets:
        return ""
    _per = max(1000, int(cap_chars or 0) // len(_targets))
    _head_budget = _per * 3 // 4
    _tail_budget = _per - _head_budget
    _sections = []
    for _t in _targets:
        try:
            _p = Path(workdir) / _t
            if not _p.is_file():
                continue
            _text = _p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        _lines = _text.split("\n")
        if _lines and _lines[-1] == "":
            _lines.pop()
        if not _lines:
            continue
        try:
            _nbytes = _p.stat().st_size
        except Exception:
            _nbytes = len(_text.encode("utf-8", errors="ignore"))
        _n = len(_lines)
        _head = []
        _used = 0
        for _i, _ln in enumerate(_lines):
            if _head and _used + len(_ln) + 1 > _head_budget:
                break
            _head.append((_i + 1, _ln))
            _used += len(_ln) + 1
        _tail = []
        _used = 0
        for _i in range(_n - 1, -1, -1):
            if _tail and _used + len(_lines[_i]) + 1 > _tail_budget:
                break
            _tail.append((_i + 1, _lines[_i]))
            _used += len(_lines[_i]) + 1
        _tail.reverse()
        if _head and _tail and _head[-1][0] >= _tail[0][0]:
            _shown = list(enumerate(_lines, 1))
            _cov = "全文"
            _body = "\n".join("第 %d 行：%s" % (_no, _txt) for _no, _txt in _shown)
        else:
            _omitted = (_tail[0][0] - _head[-1][0] - 1) if (_head and _tail) else 0
            _cov = ("第 %d–%d 行 + 第 %d–%d 行，中间省略 %d 行"
                    % (_head[0][0], _head[-1][0], _tail[0][0], _tail[-1][0], _omitted))
            _body = "\n".join("第 %d 行：%s" % (_no, _txt) for _no, _txt in _head)
            _body += "\n…（中间省略 %d 行）…" % _omitted
            _body += "\n" + "\n".join("第 %d 行：%s" % (_no, _txt) for _no, _txt in _tail)
        _sections.append(
            "【目标文件真实内容：%s（共 %d 行，%d 字节；%s，行号真实、内容逐字；"
            "完整文件在工作目录中，打补丁前先读文件，不得凭记忆复述行内容）】\n%s"
            % (_t, _n, _nbytes, _cov, _body))
    if not _sections:
        return ""
    return "\n\n" + "\n\n".join(_sections)


# Self-repair channel (user order 2026-12-05): the platform-state block
# for a self-repair run. The snapshot is generated at dispatch time
# from the LIVE database by evolution.platform_snapshot and staged
# into the workdir's ref/ by the dispatcher (same pattern as the
# live-page proof's ref/ pre-placement); the model never reads the
# live DB itself. Cap 4,000 chars: the snapshot text is ~2,000 chars
# by construction, the cap is a safety bound, and the full 50-item
# orphaned list lives in ref/platform-snapshot.json for on-demand
# reading. Only autonomous runs get the block (same fail-closed gate
# as _autonomous_tail: tag + named instance path, both required).
_CODEX_PLATFORM_SNAPSHOT_CAP = 4000
_CODEX_PLATFORM_SNAPSHOT_FILE = "ref/platform-snapshot.txt"


def _codex_platform_snapshot(workdir, cap_chars=_CODEX_PLATFORM_SNAPSHOT_CAP):
    """Bounded platform-state block for a self-repair run. Returns ""
    when no snapshot is staged (non-autonomous run, or the dispatcher
    did not stage one). Pure file reads, no model call."""
    try:
        _p = Path(workdir) / _CODEX_PLATFORM_SNAPSHOT_FILE
        if not _p.is_file():
            return ""
        _text = _p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return ""
    if len(_text) > cap_chars:
        _text = (_text[:cap_chars]
                 + "\n…（快照过长，已截断；完整内容见工作目录 ref/platform-snapshot.txt）")
    return "\n\n" + _text


# Item 1 (self-repair read tools, user order 2026-12-05): the
# failure-history lesson records reach a self-repair run as staged
# ref/ docs, next to the platform snapshot (design §九补记; item2-sync
# R-01/R-02). The canonical source lives on the server at
# data/lesson-records/ (placed there by the Item 2 sync batch, never
# written by this code); the driver stages byte-identical copies into
# the run workdir's ref/ at execution time, only for
# autonomous-self-improve runs (same fail-closed gate as the snapshot
# injection: tag + named instance path, both required). Staged copies
# are read-only input: the model is instructed never to write ref/,
# and staging never writes back to the source (nor to any DB). A
# missing/invalid source degrades to "no lesson docs" (the run
# proceeds; the absence is reported in the return value, same
# degrade-as-absence semantics as _codex_platform_snapshot returning
# ""). The two files are a pair and stage all-or-nothing: a manifest
# without its doc, or a doc the manifest does not describe, is an
# inconsistent payload and stages nothing.
_LESSON_RECORDS_DIR_ENV = "ONE_LESSON_RECORDS_DIR"
_LESSON_RECORDS_FILES = ("lesson-records.md", "lesson-manifest.json")
_LESSON_RECORD_ID_RE = re.compile(r"^L-\d{2}$")


def _lesson_records_dir():
    """Canonical server-side source dir for the lesson records.
    Env override for tests/instances; default is data/lesson-records/
    next to this repo (repo-relative, so an instance resolves to its
    own data dir, never to production)."""
    _env = os.environ.get(_LESSON_RECORDS_DIR_ENV)
    if _env:
        return Path(_env)
    return Path(__file__).resolve().parent.parent / "data" / "lesson-records"


def _stage_lesson_records(workdir, ctx, source_dir=None):
    """Stage the failure-history lesson records into workdir ref/ for
    an autonomous-self-improve run. Returns {"staged": [...],
    "batch_id": ..., "records": N, "missing": [...], "error": ...}.
    Non-autonomous runs are a no-op (staged [] with reason
    "not-autonomous"). Pure file copies + validation, no model call,
    no DB write, no source write."""
    if not _autonomous_instance(ctx):
        return {"staged": [], "batch_id": None, "records": 0,
                "missing": [], "error": "not-autonomous"}
    _src = Path(source_dir) if source_dir else _lesson_records_dir()
    _md_src = _src / _LESSON_RECORDS_FILES[0]
    _mf_src = _src / _LESSON_RECORDS_FILES[1]
    _missing = [f for f in (_md_src, _mf_src) if not f.is_file()]
    if _missing:
        return {"staged": [], "batch_id": None, "records": 0,
                "missing": [str(p) for p in _missing],
                "error": "教训记录源文件缺失（Item 2 同步批次尚未落盘）"}
    try:
        _mf = json.loads(_mf_src.read_text(encoding="utf-8"))
    except Exception as e:
        return {"staged": [], "batch_id": None, "records": 0,
                "missing": [], "error": "教训记录 manifest 不是合法 JSON：%s" % e}
    if not isinstance(_mf, dict) or not isinstance(_mf.get("records"), list) or not _mf["records"]:
        return {"staged": [], "batch_id": None, "records": 0,
                "missing": [], "error": "教训记录 manifest 无 records 列表"}
    _ids = [str(r.get("id") or "") for r in _mf["records"] if isinstance(r, dict)]
    if len(_ids) != len(_mf["records"]) or any(not _LESSON_RECORD_ID_RE.match(i) for i in _ids):
        return {"staged": [], "batch_id": None, "records": 0,
                "missing": [], "error": "教训记录 manifest 记录 id 不合规（须为 L-NN）"}
    if sorted(_ids) != ["L-%02d" % n for n in range(1, len(_ids) + 1)]:
        return {"staged": [], "batch_id": None, "records": 0,
                "missing": [], "error": "教训记录 manifest 记录 id 不连续（须为 L-01 起连续编号）"}
    _counts = _mf.get("counts") or {}
    if isinstance(_counts, dict) and _counts.get("total") is not None and _counts["total"] != len(_ids):
        return {"staged": [], "batch_id": None, "records": 0,
                "missing": [], "error": "教训记录 manifest counts.total 与记录数不符"}
    try:
        _md_text = _md_src.read_text(encoding="utf-8")
    except Exception as e:
        return {"staged": [], "batch_id": None, "records": 0,
                "missing": [], "error": "教训记录文档读不到：%s" % e}
    if not _md_text.strip():
        return {"staged": [], "batch_id": None, "records": 0,
                "missing": [], "error": "教训记录文档为空"}
    _absent = [i for i in _ids if i not in _md_text]
    if _absent:
        return {"staged": [], "batch_id": None, "records": 0,
                "missing": [], "error": "教训记录文档缺记录：%s" % "、".join(_absent[:5])}
    _ref = Path(workdir) / "ref"
    try:
        _ref.mkdir(parents=True, exist_ok=True)
        _staged = []
        for _name in _LESSON_RECORDS_FILES:
            _data = (_src / _name).read_bytes()
            _dst = _ref / _name
            _dst.write_bytes(_data)
            if hashlib.md5(_dst.read_bytes()).hexdigest() != hashlib.md5(_data).hexdigest():
                return {"staged": [], "batch_id": None, "records": 0,
                        "missing": [], "error": "教训记录 staged 副本 md5 与源不符：%s" % _name}
            _staged.append("ref/" + _name)
    except Exception as e:
        return {"staged": [], "batch_id": None, "records": 0,
                "missing": [], "error": "教训记录 staged 写入失败：%s" % e}
    return {"staged": _staged, "batch_id": _mf.get("batch_id"),
            "records": len(_ids), "missing": [], "error": None}


# Repair path (item 3, 2026-12-06): the driver itself stages the
# platform snapshot for an autonomous-self-improve run. The reader
# (_codex_platform_snapshot) existed since v78, but nothing in the
# driver ever WROTE the file -- every snapshot on disk was placed by
# hand before dispatch. This closes that gap: at execution time the
# driver calls evolution.platform_snapshot on the live database and
# writes ref/platform-snapshot.txt + .json into the task workdir,
# md5-verified after the write. Only autonomous runs (same
# fail-closed gate as the lesson staging: tag + named instance path,
# both required); anything else is a no-op. A generation or write
# failure degrades to "no snapshot" (reported, never raised): the
# run proceeds, the absence is visible in the return value. Pure
# file writes + one read-only snapshot call, no model call.
def _stage_platform_snapshot(c, workdir, ctx):
    """Stage ref/platform-snapshot.txt + .json for an autonomous run.
    Returns {"staged": [...], "generated_at": ..., "error": ...}."""
    if not _autonomous_instance(ctx):
        return {"staged": [], "generated_at": None, "error": "not-autonomous"}
    from . import evolution as evo
    try:
        snap = evo.platform_snapshot(c)
    except Exception as e:
        return {"staged": [], "generated_at": None,
                "error": "平台快照生成失败：%s" % e}
    _ref = Path(workdir) / "ref"
    try:
        _ref.mkdir(parents=True, exist_ok=True)
        _txt = snap["text"]
        _js = json.dumps(snap, ensure_ascii=False, indent=2)
        (_ref / "platform-snapshot.txt").write_text(_txt, encoding="utf-8")
        (_ref / "platform-snapshot.json").write_text(_js, encoding="utf-8")
        if hashlib.md5((_ref / "platform-snapshot.txt").read_bytes()).hexdigest() != \
                hashlib.md5(_txt.encode("utf-8")).hexdigest():
            return {"staged": [], "generated_at": snap.get("generated_at"),
                    "error": "平台快照 txt 副本 md5 与生成内容不符"}
        if hashlib.md5((_ref / "platform-snapshot.json").read_bytes()).hexdigest() != \
                hashlib.md5(_js.encode("utf-8")).hexdigest():
            return {"staged": [], "generated_at": snap.get("generated_at"),
                    "error": "平台快照 json 副本 md5 与生成内容不符"}
    except Exception as e:
        return {"staged": [], "generated_at": snap.get("generated_at"),
                "error": "平台快照写盘失败：%s" % e}
    return {"staged": ["ref/platform-snapshot.txt", "ref/platform-snapshot.json"],
            "generated_at": snap.get("generated_at"), "error": None}


def _stage_engine_inputs(c, workdir, ctx):
    """v92 item 7: wire the read-only E01 (rule audit) and E04
    (capability assessment) outputs into the task's ref/ material, so
    the executing model actually reads them instead of them sitting in
    the evolution tables unused. Stages, best-effort (never raises):
    - ref/e01-audit.md : the latest E01 rule-audit summary + findings.
    - ref/e04-scores.md : the latest E04 capability scores (top 20).
    When an engine has never run, the file says so plainly (no
    invented content). Callers: codex_execute (after the platform
    snapshot). The MAF path reads the same files through the ref/
    injection when the instruction cites them."""
    out = {"staged": [], "error": ""}
    try:
        from . import evolution as evo
        ref = Path(workdir) / "ref"
        ref.mkdir(parents=True, exist_ok=True)
        try:
            a = evo.latest_audit(c, "E01")
            audit = a.get("audit")
            if audit:
                summary = json.loads(audit["summary_json"] or "{}")
                findings = json.loads(audit["findings_json"] or "[]")
                lines = ["# E01 规则审计（最新，audit #%s）" % audit["id"], ""]
                if isinstance(summary, dict):
                    for k, v in summary.items():
                        lines.append("- %s：%s" % (k, v))
                for f in (findings if isinstance(findings, list) else []):
                    lines.append("- %s" % f)
                (ref / "e01-audit.md").write_text("\n".join(lines), encoding="utf-8")
                out["staged"].append("ref/e01-audit.md")
            else:
                (ref / "e01-audit.md").write_text(
                    "# E01 规则审计\n\n尚未运行过 E01 规则审计（evolution_audits 无记录）。\n",
                    encoding="utf-8")
                out["staged"].append("ref/e01-audit.md")
        except Exception as e:
            out["error"] = "E01: %s" % e
        try:
            scores = c.execute(
                "SELECT model_id, position, dept, score, basis FROM evolution_scores "
                "ORDER BY score DESC, model_id, position LIMIT 20").fetchall()
            if scores:
                lines = ["# E04 能力评估（最新，前 20 名）", ""]
                for s in scores:
                    lines.append("- %s / %s / %s：%s 分（%s）" % (
                        s["model_id"], s["position"], s["dept"], s["score"], s["basis"] or ""))
                (ref / "e04-scores.md").write_text("\n".join(lines), encoding="utf-8")
            else:
                (ref / "e04-scores.md").write_text(
                    "# E04 能力评估\n\n尚未运行过 E04 能力评估（evolution_scores 无记录）。\n",
                    encoding="utf-8")
            out["staged"].append("ref/e04-scores.md")
        except Exception as e:
            out["error"] = (out["error"] + "; E04: %s" % e) if out["error"] else "E04: %s" % e
    except Exception as e:
        out["error"] = str(e)
    return out


# Repair path (item 3, 2026-12-06): the degraded T1 gate for a
# self-repair run. A self-repair T1 doc is judged by the same faulty
# check-1 that the repair is about (structure instruction 2026-12-05
# 23:43: the repair path must not depend on the component it repairs).
# Under the degraded gate, check-1 failures are RECORDED (problems +
# a JSON evidence file in the workdir, cited in the submission
# evidence) and the doc goes on to dept/quality review, where model
# reviewers judge it -- instead of being refused before submission.
# The hard floor still blocks: an empty doc, a doc with no section
# structure, or a doc with zero listed test cases AND zero appendix
# records carries nothing verifiable at all. Only autonomous runs
# reach this function (the caller guards on _autonomous_instance);
# every other run keeps the old raise-on-first-failure behaviour
# verbatim. This function touches no budget, permission, key, or
# release rule: those are not in this code path at all, and the
# degraded gate cannot waive them. Pure, no model call.
def _t1_floor_problems(body):
    """v100 item 5: the degraded-gate floor as a standalone check on
    one draft text -- the body is empty, or has no heading / §
    structure, or lists zero TCs and zero appendix records. Returns
    the list of floor problems (empty when the floor passes). The
    floor logic lives here so the submit-path degraded gate and the
    early block in maf_execute can never disagree about what counts
    as an empty draft. Pure, no I/O."""
    _floor = []
    if not (body or "").strip():
        _floor.append("文档为空")
    elif not re.search(r"(?m)^#{1,6}\s|§\d", body or ""):
        _floor.append("无实质内容（无章节结构）")
    elif _t1_listed_tcs(body) == 0 and _t1_appendix_records(body) == 0:
        _floor.append("无任何已列测试用例与附录记录（已列 TC 0 条、附录记录 0 条）")
    return _floor


def _t1_is_empty_draft(body):
    """v100 item 5: True when a draft is structurally an empty /
    blocking report -- no headings, no listed TCs, no appendix
    records, AND no fence blocks (TC 0、附录 0、围栏 0, the shape
    the thirteenth resume's r3 had). Strictly narrower than the
    degraded-gate floor (it additionally requires zero fences), so
    a real doc -- even an incomplete one -- never trips it. Used
    for the early block in maf_execute, at first-draft production,
    before the fill-in call burns a maker round. Pure, no I/O."""
    _body = (body or "").strip()
    if not _body:
        return True
    if re.search(r"(?m)^#{1,6}\s|§\d", _body):
        return False
    if _t1_listed_tcs(_body) > 0 or _t1_appendix_records(_body) > 0:
        return False
    if any(ln.strip().startswith("```") for ln in _body.splitlines()):
        return False
    return True


def _t1_degraded_gate(body, workdir, tid, attempt,
                      tc_ok, tc_mismatches,
                      content_ok, content_missing,
                      cite_ok, cite_fab,
                      completeness_ok, completeness_missing):
    """Degraded check-1 for a self-repair T1 doc. Returns
    (ok, note, file): ok False means the hard floor failed and the
    doc is still refused; note is the evidence suffix ("" when
    check-1 fully passed) or the floor reason; file is the JSON
    evidence file written into the workdir ("" when not written)."""
    _problems = []
    if not tc_ok:
        _problems.append("TC 表与指令不一致：%s" % "、".join(tc_mismatches))
    if not content_ok:
        _problems.append("承诺内容缺失：%s" % "；".join(content_missing))
    if not cite_ok:
        _problems.append("引用了不存在的证据路径：%s" % "、".join(cite_fab[:5]))
    if not completeness_ok:
        _problems.append("六项/定义不齐全：%s" % "；".join(completeness_missing))
    _listed = _t1_listed_tcs(body)
    _app = _t1_appendix_records(body)
    _floor = _t1_floor_problems(body)
    if _floor:
        return False, "；".join(_floor), ""
    # v96 item 9 (run 100 resume-8 r3): the verdict file is written
    # EVERY round, including the all-ok case -- the old early return
    # wrote nothing when there were no problems, so r3 left no
    # degraded file and its citation/content verdicts were
    # unverifiable (the observer first read a stale resume-7 file
    # as this round's result). The note stays "" when there is
    # nothing to report; the file is the durable record.
    _payload = {"degraded_gate": True, "autonomous": True,
                "check1": {"tc_table_ok": bool(tc_ok),
                           "content_ok": bool(content_ok),
                           "citation_ok": bool(cite_ok),
                           "completeness_ok": bool(completeness_ok)},
                "problems": _problems,
                "floor": {"body_chars": len(body or ""),
                          "listed_tcs": _listed,
                          "appendix_records": _app}}
    _file = "task-%d-t1-degraded-r%d.json" % (tid, attempt)
    try:
        (Path(workdir) / _file).write_text(
            json.dumps(_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        _file = ""
    if not _problems:
        return True, "", _file
    _check1_failed = not (tc_ok and content_ok and cite_ok)
    _head = ("检查①未通过已记录、不拦提交——" if _check1_failed
             else "六项/定义不齐全已记录——") + "；".join(_problems)
    _note = ("\n（自修降级门：%s；由部门/质量评审裁决；详见文件 %s）"
             % (_head, _file or "（写盘失败）"))
    return True, _note, _file


# Repair path (item 3, 2026-12-06): candidate change detection for the
# acceptance gate. A workdir holds staged pristine targets (byte
# identical to the service files) plus whatever the candidate wrote.
# Only a .py file whose bytes differ from the service file of the
# same relative path -- or a .py file with no service counterpart --
# counts as a candidate change. ref/ is staged input, never code.
# Pure file reads, no model call.
def _candidate_changed_py_files(workdir):
    """Changed/new .py files in the workdir vs the service src."""
    _root = Path(__file__).resolve().parent
    _wd = Path(workdir)
    _changed = []
    for _p in sorted(_wd.rglob("*.py")):
        if "__pycache__" in _p.parts:
            continue
        _rel = _p.relative_to(_wd)
        if _rel.parts and _rel.parts[0] == "ref":
            continue
        try:
            _new = _p.read_bytes()
        except Exception:
            continue
        _base = _root / _rel
        try:
            _old = _base.read_bytes() if _base.is_file() else None
        except Exception:
            _old = None
        if _old is None or _old != _new:
            _changed.append(str(_rel))
    return _changed


# Repair path (item 3, 2026-12-06): the candidate acceptance gate.
# Runs evolution.run_regression_gate (locks first, then the shipped
# suite) over an autonomous code task's workdir, with the E05 toggle
# NOT required -- like the deploy pipeline's checks_step, this is a
# safety gate and must not default to dormant. Only autonomous runs,
# and only when the workdir actually holds candidate code changes;
# otherwise it reports ran=False and the caller submits normally.
# Returns {"ran", "pass", "summary", "changed", "lock_violations",
# "file"}; the gate result JSON lands in the workdir. The gate call
# itself writes its own evolution_sandbox_runs row. Zero model calls
# (the gate runs pytest in an isolated workdir).
def _run_candidate_acceptance_gate(c, pid, tid, ctx, workdir, attempt=1):
    """Run the regression gate over a candidate workdir.
    v92 item 5: this now runs for ANY code task with changed .py files,
    not only autonomous self-repair runs. A normal code task's
    deliverable must pass the same gate (locks first, then the shipped
    suite) before it may be submitted for review. A lock violation
    blocks the task at once; a suite failure rides the normal
    submit-fail redo path (the caller decides). The suite is the small
    shipped regression suite (test_regression_gate.py), not the full
    100+ file suite, so the cost per code task is one short pytest run.
    v92 item 1: when the gate PASSES for a self-repair task whose
    instruction names a strike record (记录#N / record#N), the fix is
    recorded as independently verified for that record, so the N4 gate
    stops blocking retries of the original task."""
    _changed = _candidate_changed_py_files(workdir)
    if not _changed:
        return {"ran": False, "pass": True,
                "summary": "工作目录无候选代码改动，不跑候选验收门禁",
                "changed": [], "lock_violations": [], "file": ""}
    from . import evolution as evo
    try:
        _res = evo.run_regression_gate(c, str(workdir),
                                       enforce_toggle=False,
                                       change_files=_changed)
    except Exception as e:
        return {"ran": True, "pass": False,
                "summary": "候选验收门禁执行失败：%s" % e,
                "changed": _changed, "lock_violations": [], "file": ""}
    if _res.get("lock_violations"):
        _summary = "修复锁拦截：%s" % "；".join(
            "%s %s:%s" % (v["rule"], v["file"], v["line"])
            for v in _res["lock_violations"][:5])
    else:
        _summary = "回归门禁%s（通过 %d / 失败 %d）" % (
            "通过" if _res["pass"] else "未通过",
            _res.get("passed", 0), _res.get("failed", 0))
    _payload = {"pass": bool(_res["pass"]), "passed": _res.get("passed"),
                "failed": _res.get("failed"), "changed": _changed,
                "lock_violations": _res.get("lock_violations") or [],
                "gate_workdir": _res.get("workdir"), "summary": _summary}
    _file = "task-%d-candidate-gate-r%d.json" % (tid, attempt)
    try:
        (Path(workdir) / _file).write_text(
            json.dumps(_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        _file = ""
    # v92 item 1: a passing gate for a self-repair task whose
    # instruction names a strike record (记录#N / record#N) is an
    # independently verified fix for that record -- record it so the
    # N4 gate stops blocking retries of the original task. Best-effort:
    # a recording failure never changes the gate result.
    if _res.get("pass") and _autonomous_instance(ctx):
        try:
            _m = re.search(r"(?:记录|record)\s*#?\s*(\d+)", ctx or "")
            if _m:
                evo.record_fix_verified(c, int(_m.group(1)),
                                        "候选验收门禁通过（任务 #%d，第 %d 轮）：%s" % (tid, attempt, _summary))
        except Exception:
            pass
    return {"ran": True, "pass": bool(_res["pass"]), "summary": _summary,
            "changed": _changed,
            "lock_violations": _res.get("lock_violations") or [],
            "file": _file}


# V77 item 3 (diagnostic): which targets a round content-read before
# its first patch application. The executor's only tool is the shell,
# so a "read" is an exec_command whose command names the target after
# a content-reading verb (cat/sed/head/tail/grep/less/more/awk/nl).
# `md5sum` is NOT a read (run 89 r1 knew the hash, not the content),
# and `cat > oneos.patch` (heredoc write) is not a read either — the
# target must follow the verb without a redirect in between. A read
# in the same compound command as (or after) the patch application
# does not count: the patch was already written from memory. Pure, no
# model call.
_CODEX_READ_VERB_RE = re.compile(r"\b(cat|sed|head|tail|grep|less|more|awk|nl)\b")


def _tool_calls_read_targets(tool_calls, targets):
    """Targets content-read before the first patch application, as a
    set (empty when the round patched without reading, or never
    patched). Pure, no model call."""
    _read = set()
    for _c in (tool_calls or []):
        _args = str(_c.get("arguments") or "")
        _name = _c.get("name") or ""
        if _name == "apply_patch" or "oneos_patch.py" in _args:
            break
        if _name != "exec_command":
            continue
        for _seg in re.split(r"&&|;", _args):
            _m = _CODEX_READ_VERB_RE.search(_seg)
            if not _m:
                continue
            for _t in (targets or []):
                _tpos = _seg.find(_t)
                if _tpos == -1:
                    _tpos = _seg.find(_t.rsplit("/", 1)[-1])
                if _tpos == -1 or _tpos < _m.start():
                    continue
                if _seg.find(">", _m.start(), _tpos) != -1:
                    continue
                _read.add(_t)
    return _read


# v96 item 7 (run 100 resume-8 T2 r2-retry1): the Codex sandbox
# boundary, stated in every Codex prompt so the model does not spend
# a whole attempt discovering it and refusing. The CLI runs with
# --sandbox workspace-write -C <workdir>: writes are confined to the
# workdir. Any instruction text authorising writes to an instance
# path (e.g. /root/inst-v68, as the autonomous-self-improve
# instruction does) CANNOT be executed here -- the model found this
# out at the end of its last turn ("审批策略 never") and refused to
# continue, landing nothing. The note tells it to do the equivalent
# work in the workdir instead and to say so, not to refuse.
_CODEX_SANDBOX_NOTE = (
    "沙箱边界（驱动注记，优先于指令中任何写工作目录之外的要求）：本次执行的沙箱只允许写工作目录内的文件，"
    "工作目录之外的任何路径（包括指令中提到的隔离实例目录，如 /root/inst-v*）都不可写，尝试写会被直接拒绝。"
    "若指令要求在实例内改代码或跑测试，改为在工作目录内做等价的事：改工作目录 src/ 下的目标文件，"
    "用工作目录 ref/tests/ + ref/test.db 验证；不要以“实例不可写”为由拒绝任务，在输出里说明已在工作目录内完成等价工作。\n")


def _build_codex_prompt(assignee, title, ctx, workdir, code_kind, targets, model_id=None, attempt=1, prev_changed=None):
    """The Codex prompt, split by kind (F-RUN-1). Site tasks build a
    page (test file + DESIGN.md); code tasks MODIFY the named existing
    files in place. The test file must import the module the way the
    real package does (import maf), never a top-level import of a
    brand-new module name (it breaks once overlaid into src/).
    V77: the returned prompt starts with the unconditional round
    header (_codex_round_header) and, for code tasks, ends with the
    target ground-truth block (_codex_target_ground_truth) — both
    count in instruction_chars (see _assemble_codex_prompt), so the
    v64 breakdown identities still hold exactly. Self-repair channel:
    for an autonomous run with a staged ref/platform-snapshot.txt,
    the platform-state block (_codex_platform_snapshot) goes right
    after the round header, before the body."""
    # V68: the tail is the restriction verbatim, except for an
    # autonomous run (see _autonomous_tail).
    _tail = _autonomous_tail(ctx)
    # V77: the round header goes first (the prompt head the instruction
    # promises), the ground-truth block last (code tasks only).
    _head = _codex_round_header(attempt, prev_changed)
    _gt = _codex_target_ground_truth(workdir, targets) if code_kind == CODE_KIND_CODE else ""
    # Self-repair channel (user order 2026-12-05): the platform-state
    # snapshot, right after the round header so the model reads the
    # live platform state before the task body. Only for autonomous
    # runs (tag + named instance, same gate as _autonomous_tail); a
    # staged snapshot file alone does not inject it into a normal run.
    _snap = _codex_platform_snapshot(workdir) if _autonomous_instance(ctx) else ""
    if code_kind == CODE_KIND_CODE:
        # N-1: the test file must be written against the REAL api, not
        # imagined. Run 2's test mocked maf._precheck (the gate lives
        # in gateway._precheck), passed 1 agent (_validate_agents
        # needs >= 2), and used model "m" (not in the gateway's model
        # list) — three times, because the prompt never said to read
        # the module first.
        _test_spec = ("写测试前，先读被测模块的真实 API 再写测试：读目标文件的函数签名、"
                      "它内部调用的函数在哪个模块（例如门禁在 gateway._precheck，不在 maf 里）、"
                      "agent 数量下限、模型 id 列表。mock 只能针对真实存在的属性"
                      "（对不存在的属性用 monkeypatch.setattr 会报 AttributeError）；"
                      "agent 至少传 2 个；模型 id 必须用融合目录里的真实 id，不要编造。")
        if model_id:
            _test_spec += "你的模型 id 是 %s；测试里如需模型 id 就用这个或融合目录里的其他真实 id。" % model_id
        _body = (
            "你是 ONE-OS 技术部员工（%s），正在执行任务“%s”。\n项目目标：%s\n"
            "工作目录：%s（只改这个目录里的文件）。工作目录里已有现有文件：%s——就在工作目录的同名子目录里（例如 src/maf.py 在工作目录的 src/ 下）；按项目目标改动它们，不要在工作目录根目录另建同名文件。\n"
            "%s"
            "参考材料（只读，见 ref/README.md）：ref/prod-src/ 是生产源码全文，ref/tests/ 是生产测试套件——读任意模块或仿照测试写法请用这里；ref/test.db 是隔离测试数据库（只有表结构、零数据行），可自由建表插数据验证。不要改 ref/ 里的文件，改那里不进入交付。\n"
            "要求：按项目目标实现——通常是直接修改上述现有文件；如果项目目标要求现有文件只读、交付物是新增的独立模块，则新建实现文件（与现有文件不同名）并配测试。不要新建与现有文件同名或同功能的替代模块——只新增同名影子模块而不改动现有文件，不算完成。\n"
            "测试：新增一个 pytest 测试文件（test_*.py），按包的方式导入被测模块（如 from src import maf），断言改动的关键性质；"
            "测试在隔离的 src/ 覆盖层里运行，与系统实际运行方式一致，不要写顶层 import <模块名>（平铺目录里包相对导入找不到）。%s"
            "\n再写一个简短的技术方案文档（DESIGN.md，说明改动位置、接线方式、如何验证）。%s\n%s" % (
                assignee, title, ctx, workdir, "、".join(targets), _CODEX_SANDBOX_NOTE, _test_spec, _CODEX_SAFE_EDIT_PROTOCOL, _tail))
    else:
        _body = (
            "你是 ONE-OS 技术部员工（%s），正在执行任务“%s”。\n项目目标：%s\n"
            "工作目录：%s（只改这个目录里的文件）。\n"
            "%s"
            "要求：按项目目标完成交付物；交付物必须包含：① 一个 pytest 测试文件（test_*.py），断言交付物的关键性质；"
            "② 一个简短的技术方案文档（DESIGN.md，说明页面结构、数据来源、如何更新）；%s" % (
                assignee, title, ctx, workdir, _CODEX_SANDBOX_NOTE, _tail))
    return _head + _snap + "\n" + _body + _gt


_CODEX_PRESERVE_NOTE = ("\n注意：工作目录里的目标文件保留了上次的改动，不要从头重写，"
                        "只按反馈做针对性修正；反馈若说只有测试文件有缺陷，只修测试，不动实现。")
# V75 (run 87): the round-scoped baseline note. The instruction's
# round-1 pristine-md5 gate ("动手前先验 md5：与 … 不符即停下上报")
# is written for round 1 but is presented verbatim to every round;
# in any round after a landing it reads as a stop order. Run 87 r3
# obeyed the gate and disobeyed the preserve note (its prompt line
# 35 carries the gate, line 56 the note), read the file, saw md5
# b489761e ≠ pristine, and asked for 口径A/B instead of writing
# tests. The note scopes the gate to round 1 and states THIS round's
# expected md5 (read from the workdir at assembly time, so it is
# disk truth, not a recorded value). It fires only when the preserve
# note fires (a previous round really changed a file) and only for
# attempt > 1. The instruction text itself is untouched.
_CODEX_ROUND_BASELINE_NOTE = (
    "\n【本轮基线口径（驱动）】指令里第 1 轮的基线门禁（“动手前先验 md5："
    "与 pristine 不符即停下上报”）只适用于第 1 轮。本轮是第 %d 次执行，"
    "目标文件已是上轮落盘后的状态：%s。动手前先验该 md5：与它不符才停下"
    "上报；不得以“不是 pristine”为由停下或请示。")
_CODEX_ROUND_BASELINE_NOTE_NO_MD5 = (
    "\n【本轮基线口径（驱动）】指令里第 1 轮的基线门禁（“动手前先验 md5："
    "与 pristine 不符即停下上报”）只适用于第 1 轮。本轮是第 %d 次执行，"
    "目标文件已是上轮落盘后的状态；动手前先验工作目录里目标文件的实际 "
    "md5，不得以“不是 pristine”为由停下或请示。")


def _codex_round_baseline_note(workdir, targets, attempt):
    """The round-scoped baseline note for one assembled prompt (V75).
    Returns the note with each target's md5 as read from the workdir
    at assembly time, or the md5-less variant when no target file is
    on disk (probe call / staging not done — the scoping sentence is
    the fix, the md5 is the proof). Pure file reads, no model call."""
    _parts = []
    for _t in targets or []:
        try:
            _p = Path(workdir) / _t
            if _p.is_file():
                _parts.append("%s md5 %s"
                              % (_t, hashlib.md5(_p.read_bytes()).hexdigest()))
        except Exception:
            continue
    if _parts:
        return _CODEX_ROUND_BASELINE_NOTE % (attempt, "；".join(_parts))
    return _CODEX_ROUND_BASELINE_NOTE_NO_MD5 % attempt
_CODEX_FEEDBACK_WRAPPER = "\n上轮审核意见（请针对性修正，不要重复同样的问题）：\n"
_CODEX_REF_FULL_RE = re.compile(r"【ref/ 文件全文】ref/(.+?)（md5 ([0-9a-f]{32})，共 (\d+) 字符）")
_CODEX_REF_SECTION_SPLIT_RE = re.compile(r"\n\n(?=【ref/ (?:文件全文|缺失|未读入|md5 不符|引用无效)】)")


def _codex_ref_block(ctx, workdir, room_chars, force_ref_mode=None):
    """V64: Codex 提示词的 ref/ 块（run 65：v63 注入只接 MAF 模式，
    Codex 提示词无注入、无声明，复用路径全靠执行时读目录；但 ref/
    文件常是整份源码（数百 KB），全文注入提示词在预算 room 内放不下
    时须回落——注入是机会性的，永不把提示词顶过预算 room（V67：room
    由调用方剩余预算派生，不再是 8,000 字硬上限）。
    按剩余空间三档回落，返回 (block, mode)：
    - "full"：整块（含全文）放得下时原样注入；
    - "compact"：放不下时改发清单——已就位的文件只给一行（路径 +
      md5 + 字符数 + “先读文件再实现”)，缺失/不符声明逐字保留；
      全文由 Codex 在执行时读工作目录 ref/（调用前驱动已等文件就位）；
    - "declarations"：连清单都放不下时只发缺失/不符声明（防编造的
      安全信号优先）；
    - "none"：连声明都放不下时不发（与 v63 相同）。
    声明逐字复用 _maf_ref_injection 的文本，不另写一套。纯函数，只读
    ref/，不等待、不发模型调用。
    V69 item 2: force_ref_mode="compact" skips the full branch even
    when the room is ample (zero-change escalation forces compact
    regardless of budget)."""
    full = _maf_ref_injection(ctx, workdir, audience="codex")
    if not full:
        return "", "none"
    if force_ref_mode != "compact" and len(full) + 2 <= room_chars:
        return full, "full"
    parts = _CODEX_REF_SECTION_SPLIT_RE.split(full)
    sections = parts[1:]
    compact_sections = []
    declarations = []
    for sec in sections:
        m = _CODEX_REF_FULL_RE.match(sec)
        if m:
            compact_sections.append(
                "ref/%s（md5 %s，共 %s 字符）已在工作目录 ref/ 内，请先读该文件全文再实现，"
                "不得凭记忆或指令摘录复述其内容。" % (m.group(1), m.group(2), m.group(3)))
        else:
            compact_sections.append(sec)
            declarations.append(sec)
    compact_header = ("【ref/ 参考文件（驱动已读入，供技术部员工（Codex）采用）】以下为指令明确引用的"
                      "工作目录 ref/ 文件清单（全文过长未逐字注入，内容见工作目录 ref/，请先读文件"
                      "再实现）与缺失/不符声明。只列出指令引用的文件，未列出的 ref/ 文件未读入；"
                      "缺失或 md5 不符的文件按指令要求处理，不得自拟重写；若指令要求 ref/ 未就位"
                      "即停下上报，则停下上报，不得从零实现。")
    compact = compact_header + "\n\n" + "\n\n".join(compact_sections)
    if compact_sections and len(compact) + 2 <= room_chars:
        return compact, "compact"
    if declarations:
        decl_header = "【ref/ 参考文件声明】指令引用的 ref/ 文件未就位或不符，内容未读入提示词："
        decl_block = decl_header + "\n\n" + "\n\n".join(declarations)
        if len(decl_block) + 2 <= room_chars:
            return decl_block, "declarations"
    return "", "none"


def _t1_prompt_coverage(prompt, t1_body, t1_doc_file):
    """Verdict for one assembled prompt's T1 coverage (V68 item 6):
    "full" — the T1 body is in the prompt; "pointer" — the body is not
    in the prompt but the t1_doc_file is named in it (the executor can
    read the full doc from the workdir); "missing" — neither, the
    requirements were silently dropped. An empty body is vacuously
    "full" (nothing to carry). Pure, no model call."""
    body = t1_body or ""
    if not body:
        return "full"
    if body in (prompt or ""):
        return "full"
    if t1_doc_file and t1_doc_file in (prompt or ""):
        return "pointer"
    return "missing"


# V71 item 1: safe patch path (run 83). The executor's only tool is the
# shell. File content passed as a double-quoted shell argument is
# destroyed by bash expansion (backticks + $) before the applier sees
# it (r1: 19 expansion errors, exit 1, "Failed to find expected
# lines"); a hand-escaped perl/sed one-liner breaks on its own
# escaping (r3: regex error, exit 255). Both leave the target
# untouched. The safe path is file-based: the model writes the patch
# to a file with a quoted heredoc (no expansion inside it) and applies
# it with the driver-staged helper (it reads the patch from the file,
# never from a shell argument). The helper is driver code
# (src/oneos_patch.py), staged into the workdir by _stage_patch_helper.
_ONEOS_PATCH_HELPER = "oneos_patch.py"
_ONEOS_PATCH_FILE = "oneos.patch"
_CODEX_SAFE_EDIT_PROTOCOL = (
    "\n改文件必须走安全补丁路径：① 写补丁：cat > oneos.patch <<'ONEOS_PATCH'，然后逐行写补丁"
    "（*** Begin Patch / *** Update File: <目标相对路径> / @@ / -旧行 / +新行 / *** End Patch；"
    "新建文件用 *** Add File: <路径> 后直接写 + 行，内容即新文件全文，不用 @@ 头），"
    "最后单独一行 ONEOS_PATCH；定界符加引号，shell 不解释补丁内容。"
    "② 应用：python3 oneos_patch.py oneos.patch；看到 PATCH OK 再用 md5sum + grep 自证；"
    "看到 PATCH FAIL 按它给出的失败 hunk（第 N 个 hunk，共 M 个）修正补丁重跑："
    "重新提交完整补丁，只修正失败的 hunk，其余 hunk 原样照抄，不得只提交失败的 hunk。"
    "③ 禁止：把补丁或文件内容放进双引号 shell 参数传给 apply_patch（反引号与 $ 会被 shell 提前解释，"
    "补丁失真）；禁止用 perl/sed 单行命令拼正则改文件（转义一错就全错）；不要改 oneos_patch.py。"
    "④ 长单行（>200 字，如 app.js 第 14 行）不要逐字复述整行作 - 行——复述必失真："
    "用锚点形式 @@ line <行号> anchor <该行开头约 40 字，原样照抄>，随后 + 新行整行替换该行；"
    "锚文本不得超过 120 字（助手硬性上限，超了会被拒）；短行仍用 -/+ 精确形式。"
    "只在行后追加内容（如文件末尾加 setInterval）时，用 @@ line <行号> append 形式"
    "（+ 行作为新行插在该行之后，不用复述该行；可同时给锚点 @@ line <行号> append anchor <约 40 字> 以校验行号）。")

# V69 item 2: zero-change escalation. After two consecutive Codex
# rounds that changed no target file (runs 79/80: six rounds, same
# input, same zero delivery), the next round must change a variable
# instead of burning the last attempt on the same prompt skeleton.
# Model-switching is NOT the variable: codex_client.run() deliberately
# pins the model ("Codex 模型固定为 ...，不接受其他模型") and no other
# model is verified callable through the Codex CLI + relay (the fused
# catalog lists chat models for the MAF/text paths, not Codex agents);
# removing that pin to try an unverified model would be a policy
# change plus a live experiment, not a driver fix. The variable is
# the prompt structure: a write-first directive + ref forced to
# compact. The mechanism is test-proven; whether the model then
# writes files is unproven until a live run (no test can prove a
# model-side outcome). V78 (run 91 r3): the old text said "只做最小
# 一步……即停" — that is r1's unit, not the escalated round's own
# unit, and "即停" guarantees the round's own deliverable (test file
# / DESIGN.md) can never appear. The rewrite keeps "直接打开目标文件"
# but requires continuing to complete this round's own unit after the
# catch-up change; its premise is the measured fact (two rounds
# landed nothing), not "只回计划" (run 91 r1/r2 made read calls).
_CODEX_ZERO_CHANGE_ESCALATION = (
    "【驱动升级：连续两轮零改动】前两轮执行未落盘任何改动。"
    "本轮先直接打开目标文件，写下指令要求的改动，确认 diff 非空；"
    "然后继续完成本轮按指令分工应交付的其余内容，不要在第一个改动后停下。"
    "不要写计划、不要请示、不要复述任务、不要等确认。先写文件、再回文字。"
)
_ZERO_CHANGE_ESCALATION_AFTER = 2  # consecutive zero-change rounds first


def _zero_change_streak_update(streak, zero_change):
    """Consecutive zero-change round counter (pure). zero_change=True
    when the round failed the presence check with no target file
    changed; any other outcome resets the streak."""
    return streak + 1 if zero_change else 0


def _should_escalate_zero_change(attempt, streak):
    """Whether this attempt must carry the zero-change escalation:
    from round 3 onward, once two consecutive rounds changed nothing.
    (MAX_EXEC_ATTEMPTS=3, so in practice this fires on the last
    attempt — the one shot at a different variable.)"""
    return attempt >= _ZERO_CHANGE_ESCALATION_AFTER + 1 and streak >= _ZERO_CHANGE_ESCALATION_AFTER


def _assemble_codex_prompt(assignee, title, ctx, workdir, code_kind, targets,
                           model_id=None, feedback=None, preserve_targets=False,
                           preserve_note=None,
                           strategy_text=None, strategy_label=None,
                           prompt_token_budget=None, t1_doc_file=None,
                           escalate_zero_change=False, attempt=1, prev_changed=None):
    """V64: Codex 提示词的唯一组装点（run 65/67 教训：协调员探针用指令
    文件长度 + 反馈长度估算重做轮提示词，漏了驱动在重做轮附加的两段
    包装文字——保留目标说明 65 字 + 反馈包装 27 字 = 92 字；三次重演
    均在此顶穿 8,000 上限。且探针用的 ctx 也不对：驱动的 ctx 是
    “用户指令：”+ 指令原文再经 _strip_t1_section 剥离任务 1 节，
    不是指令文件本身）。驱动 codex_execute 与探针/测试都调同一个
    函数，组装口径永不分叉。返回 (prompt, breakdown)：breakdown 逐项
    列出指令正文、保留目标说明、反馈包装、反馈、T1 摘录、ref/ 注入
    （含注入形态 full/compact/declarations/none）各占字符数，供探针
    断言复用。V77：指令正文含驱动轮次头与目标文件真实内容块（见
    _build_codex_prompt），其长度另计 round_header_chars /
    target_ground_truth_chars。纯函数：只读 ref/（注入用），不等待、
    不发模型调用；等待由调用方在组装前做。
    V67: the 8,000-char hard cap is gone. prompt_token_budget (estimated
    tokens, from the caller's remaining run/project budget) bounds only
    the OPTIONAL parts — the T1 excerpt and the ref/ block degrade to
    fit it (compact/declarations/none); the instruction itself is NEVER
    truncated. When prompt_token_budget is None (probes/tests calling
    directly) there is no room limit: the T1 doc and the ref/ block are
    included in full. A fixed output allowance (codex_client.
    CODEX_OUTPUT_ALLOWANCE) is held back from the room so the prompt
    cannot starve the completion. When the excerpt is truncated or
    omitted and t1_doc_file is given (the caller wrote the full T1 doc
    to the workdir), the prompt points at that file instead of dropping
    the requirements silently (run 75: 159 chars of the T1 self-check
    table were lost to the old 7,800 room; a long feedback dropped the
    excerpt to 0)."""
    # V77: the round header + target ground truth are built inside
    # _build_codex_prompt, so instruction_chars includes them (the
    # v64 identities — instruction_chars == len(_build_codex_prompt),
    # base_chars == instruction_chars + 92 + feedback — still hold
    # exactly). Their lengths are recorded separately below.
    prompt = _build_codex_prompt(assignee, title, _strip_t1_section(ctx),
                                 workdir, code_kind, targets, model_id=model_id,
                                 attempt=attempt, prev_changed=prev_changed)
    instruction_chars = len(prompt)
    round_header_chars = len(_codex_round_header(attempt, prev_changed))
    target_ground_truth_chars = (
        len(_codex_target_ground_truth(workdir, targets))
        if code_kind == CODE_KIND_CODE else 0)
    preserve_chars = 0
    # V73: the note is a separate flag from staging. Staging preserves
    # on every redo (attempt > 1); the note only claims preservation
    # when a previous round actually changed a file. preserve_note=None
    # keeps the old behaviour (note follows preserve_targets) so
    # direct probe/test calls are unaffected.
    _note = preserve_targets if preserve_note is None else preserve_note
    _baseline_chars = 0
    if _note:
        prompt += _CODEX_PRESERVE_NOTE
        preserve_chars = len(_CODEX_PRESERVE_NOTE)
        # V75 (run 87): the preserve note alone did not stop r3 from
        # obeying the instruction's round-1 pristine-md5 gate. Scope
        # the gate to round 1 with this round's own baseline md5.
        # Only for attempt > 1: attempt 1 has no previous round, and
        # the gate still applies to it. Counted separately from
        # preserve_chars so the v73 breakdown assertion (65) is
        # unaffected.
        if attempt > 1:
            _baseline_note = _codex_round_baseline_note(workdir, targets, attempt)
            prompt += _baseline_note
            _baseline_chars = len(_baseline_note)
    feedback_wrapper_chars = 0
    feedback_chars = 0
    if feedback:
        prompt += _CODEX_FEEDBACK_WRAPPER + feedback
        feedback_wrapper_chars = len(_CODEX_FEEDBACK_WRAPPER)
        feedback_chars = len(feedback)
    # V69 item 2: zero-change escalation — the directive is part of the
    # base prompt (not the optional T1/ref parts), so it is counted in
    # base_len below and can never be degraded away by the budget room.
    escalation_chars = 0
    if escalate_zero_change:
        prompt += "\n\n" + _CODEX_ZERO_CHANGE_ESCALATION
        escalation_chars = len(_CODEX_ZERO_CHANGE_ESCALATION) + 2
    base_len = len(prompt)

    def _room_chars():
        # V67: chars still available for the optional parts (T1 excerpt,
        # ref/ block) under the caller's remaining budget. None means no
        # limit (a direct probe/test call without a budget). The token
        # room is converted back to chars with the v66 conservative
        # estimator (_estimate_prompt_tokens: chars x 0.9), holding back
        # one output allowance so the prompt cannot starve the completion.
        if prompt_token_budget is None:
            return None
        _left = (prompt_token_budget - codex_client.CODEX_OUTPUT_ALLOWANCE
                 - _estimate_prompt_tokens(prompt))
        return max(0, int(_left / 0.9)) if _left > 0 else 0

    t1_chars = 0
    if strategy_text:
        _t1_body = _t1_doc_body(strategy_text)
        if _t1_body:
            _room = _room_chars()
            _full = _room is None or _room >= len(_t1_body)
            if _room is None or _room > 500:
                # V62: the T1 doc is requirements input only — say so,
                # or its four-code-block form reads as a constraint on
                # this round's output (run 58: the same confusion
                # inside the instruction body itself).
                _excerpt = _t1_body if _full else _t1_body[:_room]
                prompt += ("\n\n需求文档（T1，%s；仅作需求输入，不约束本轮输出格式，"
                           "本轮交付物以任务 2 为准）：\n%s"
                           % (strategy_label or "最新稿件", _excerpt))
                if not _full and t1_doc_file:
                    prompt += "\n（T1 全文见工作目录 %s，摘录已截断。）" % t1_doc_file
                t1_chars = len(prompt) - base_len
            elif t1_doc_file:
                # No room for even an excerpt: point at the full doc the
                # caller wrote to the workdir instead of dropping the
                # requirements silently (V67; run 75 lost 159 chars here,
                # a long feedback dropped the excerpt to 0).
                prompt += ("\n\n需求文档（T1，%s）全文见工作目录 %s；仅作需求输入，"
                           "不约束本轮输出格式，本轮交付物以任务 2 为准。"
                           % (strategy_label or "最新稿件", t1_doc_file))
                t1_chars = len(prompt) - base_len
    ref_chars = 0
    ref_mode = "none"
    _ref_room = _room_chars()
    _ref_block, ref_mode = _codex_ref_block(
        ctx, workdir, _ref_room if _ref_room is not None else 1 << 30,
        force_ref_mode="compact" if escalate_zero_change else None)
    if _ref_block:
        prompt += "\n\n" + _ref_block
        ref_chars = len(_ref_block) + 2
    # V68 item 6: T1 excerpt completeness verification — every assembled
    # prompt must carry the full T1 text or the t1-doc.md pointer. A
    # silent drop (run 76: excerpt 1,096→793→639 vs full 1,255) must fail
    # loudly here instead of running the executor blind.
    _t1_coverage = "full"
    if strategy_text:
        _t1_body = _t1_doc_body(strategy_text)
        if _t1_body:
            _t1_coverage = _t1_prompt_coverage(prompt, _t1_body, t1_doc_file)
            if _t1_coverage == "missing":
                raise RuntimeError(
                    "T1 摘录缺失：提示词既无 T1 全文也无 t1-doc.md 指针（预算 %s）；拒绝盲跑"
                    % (prompt_token_budget,))
    breakdown = {
        "prompt_token_budget": prompt_token_budget,
        "instruction_chars": instruction_chars,
        "round_header_chars": round_header_chars,
        "target_ground_truth_chars": target_ground_truth_chars,
        "preserve_note_chars": preserve_chars,
        "round_baseline_note_chars": _baseline_chars,
        "feedback_wrapper_chars": feedback_wrapper_chars,
        "feedback_chars": feedback_chars,
        "base_chars": base_len,
        "t1_excerpt_chars": t1_chars,
        "t1_coverage": _t1_coverage,
        "ref_injection_chars": ref_chars,
        "ref_injection_mode": ref_mode,
        "escalation_chars": escalation_chars,
        "escalation": bool(escalate_zero_change),
        "redo_wrapper_chars": preserve_chars + feedback_wrapper_chars,
        "total_chars": len(prompt),
    }
    return prompt, breakdown


def _codex_changed_files(before, after):
    """V64: Codex 交付文件 = 调用前后 hash 变化的文件，减去驱动/观察员
    的文件（transcript、baseline、prompt 落盘、ref/、pytest 日志）。
    “交付 N 个文件”按此计（run 65/67 的口径差：步骤数比盘上文件数少
    1——差的正是驱动自己的 pytest 日志；真正交付物只有 3 件）。与
    _t2_new_files 的排除口径一致。V71：同时排除安全补丁助手
    （oneos_patch.py）与补丁文件（oneos.patch）——它们是驱动提供的
    工具，不是模型交付物。V73：同时排除驱动写的工具调用记录
    （-codex-toolcalls）——V71 加记录时漏了它：每轮的 changed 列表
    里都多出两条记录文件，哪怕模型什么都没改；这会虚增“交付 N 个
    文件”，更会污染 V73 的 _prev_changed 信号（零改动轮也被当成
    “改过”，保留说明就成了假前提）。纯函数。"""
    return sorted(n for n in (after or {}) if (before or {}).get(n) != after[n]
                  and "-codex-transcript" not in n
                  and "-codex-toolcalls" not in n
                  and "-t2-baseline" not in n and "-codex-prompt" not in n
                  and n != "t1-doc.md"
                  and not n.startswith("ref/") and n != "pytest-last-run.log"
                  and n != _ONEOS_PATCH_HELPER and n != _ONEOS_PATCH_FILE)


def _strategy_text(pid):
    """The done strategy task's result text (T1's doc) for this project,
    or ''. Used as the fallback source for code-change targets."""
    with db() as c:
        row = c.execute("SELECT result FROM tasks WHERE project_id=? AND dept='strategy' AND status='done' ORDER BY id LIMIT 1",
                        (pid,)).fetchone()
    return (row["result"] or "") if row else ""


def _t1_doc_body(text):
    """The T1 doc body out of a strategy task's result (evidence) text.
    The evidence wraps the body after a “交付物正文” marker; without
    the marker the text is returned as-is (it may already be a bare
    doc). Returns '' when there is no body (e.g. the masked no-body
    fallback evidence). Pure, no model call."""
    t = text or ""
    for _marker in ("交付物正文（全文）：", "交付物正文（前 2000 字，全文见文件）："):
        _i = t.find(_marker)
        if _i >= 0:
            return t[_i + len(_marker):].strip()
    return t.strip()


def _strategy_doc_task(c, pid):
    """The project's T1 strategy-doc task row (or None): the first
    dept='strategy' task, the same row _latest_strategy_doc reads its
    body from. v96 item 6a (run 100 resume-8): the T2 gate reads this
    task's STATUS -- a T2 that starts from a rejected T1 draft burns
    the run's budget on an input that cannot pass. Pure DB read."""
    return c.execute(
        "SELECT id, title, status, review_stage FROM tasks WHERE project_id=? AND dept='strategy' ORDER BY id LIMIT 1",
        (pid,)).fetchone()


def _latest_strategy_doc(c, pid):
    """(body, label) for the project's first strategy task (T1), done
    or blocked: the latest requirements doc + its state. The driver
    passes this into codex_execute so Codex reads the T1 doc (run 2:
    it was never in the Codex input). The label says whether the doc
    passed review or is an unreviewed draft, so Codex does not treat
    a blocked draft as settled truth."""
    row = c.execute("SELECT title, result, status FROM tasks WHERE project_id=? AND dept='strategy' ORDER BY id LIMIT 1",
                    (pid,)).fetchone()
    if not row or not (row["result"] or "").strip():
        return "", ""
    _body = _t1_doc_body(row["result"])
    if not _body:
        return "", ""
    _label = "已完成" if row["status"] == "done" else "最新稿件（状态 %s，可能不完整）" % row["status"]
    return _body, _label


def _t2_new_files(actual, baseline):
    """V62: 'new files' for a T2 round = files in the workdir that are
    not in the task-cumulative baseline, MINUS files the driver (or
    its watcher) placed there — they are never Codex's deliverables,
    so they must never count toward the implementation-presence check
    or the diff line. V60's baseline already excluded the prompt /
    transcript dumps and the baseline file itself; it did NOT exclude
    ref/ (placed by the watcher at an arbitrary time AFTER the
    baseline snapshot: run 54's '12 new files' were 10 ref/ files +
    DESIGN.md) or pytest-last-run.log (written by the driver's own
    pytest run after the call, so on a redo it is in `actual` but
    never in the baseline). Excluding by path makes the count
    independent of placement timing — no race, no handshake with the
    watcher. A ref/ file the model itself modifies is still visible
    to the reviewer (the exclusion only affects the new-file count),
    and Codex is instructed never to write ref/ or the pytest log.
    Pure, no model call."""
    return [f for f in (actual or [])
            if f not in (baseline or set())
            and "-codex-transcript" not in f
            and "-t2-baseline" not in f
            and "-codex-prompt" not in f
            and f != "t1-doc.md"
            and not f.startswith("ref/")
            and f != "pytest-last-run.log"
            and f != _ONEOS_PATCH_HELPER and f != _ONEOS_PATCH_FILE]


def _closest_real_line(lines, wanted, min_prefix=20):
    """Return (lineno_1based, line, prefix_len) for the file line sharing
    the longest common prefix with `wanted`, or None when the best
    prefix is shorter than min_prefix. Pure. Same rule as the patch
    helper's closest_line (oneos_patch.py); kept local so the driver
    does not import the workdir helper."""
    best = None
    for j, ln in enumerate(lines):
        k = 0
        _m = min(len(ln), len(wanted))
        while k < _m and ln[k] == wanted[k]:
            k += 1
        if best is None or k > best[2]:
            best = (j + 1, ln, k)
    if best is not None and best[2] >= min_prefix:
        return best
    return None


def _patch_failure_feedback(workdir, targets, tool_calls):
    """Build redo feedback from a rejected patch (V72 item 2, run 84).
    Returns "" unless some tool result contains a PATCH FAIL line.
    The feedback quotes the helper's error verbatim AND the REAL
    target line the patch tried to touch (line number + full text
    when short enough), so the next round does not have to
    reconstruct the context line from memory — the exact failure
    that killed run 84 (r1 diagnosed it, r2 got only 'you failed',
    r3 repeated it). Pure file reads, no model call."""
    _fail = ""
    for _c in tool_calls or []:
        for _ln in str(_c.get("output") or "").splitlines():
            if "PATCH FAIL" in _ln:
                _fail = _ln.strip()
                break
        if _fail:
            break
    if not _fail:
        return ""
    # Target file: the helper's error is "PATCH FAIL：<relpath>：...".
    _rel = ""
    _parts = _fail.split("：", 2)
    if len(_parts) >= 2 and _parts[1].strip():
        _rel = _parts[1].strip()
    if not _rel and targets:
        _rel = targets[0]
    if not _rel:
        return "补丁被助手拒绝（PATCH FAIL，目标文件未改动）：%s" % _fail
    try:
        _text = (Path(workdir) / _rel).read_text(encoding="utf-8", errors="strict")
    except Exception:
        return "补丁被助手拒绝（PATCH FAIL，目标文件未改动）：%s" % _fail
    _lines = _text.split("\n")
    if _lines and _lines[-1] == "":
        _lines.pop()
    # The real line the patch tried to touch, three ways:
    # (a) the FAIL message names the line number directly; (b) the
    # first hunk of the rejected oneos.patch left in the workdir —
    # an anchor hunk's line number is in its header, an exact hunk's
    # in its first `-` line, matched by longest prefix; (c) the
    # wrong line quoted in the FAIL message itself. V74 (run 86):
    # path (a) used to know only one pattern ("第 N 行不含锚文本"),
    # so the "too long" error — which named no line — fell through
    # to (b), and (b) scanned for the first `-` line, which belonged
    # to the NEXT hunk (r1's anchor failed on line 14, the feedback
    # quoted line 140). The patterns are tried in order; the first
    # match wins. Order matters: "最接近的是第 N 行" (the
    # context-not-found hint) must win over any "第 1 行即不匹配"
    # in the same message, so no pattern matches the latter.
    _line_patterns = [
        r"第 (\d+) 行不含锚文本",
        r"锚文本过长（\d+ 字，上限 120 字；第 (\d+) 行",
        r"最接近的是第 (\d+) 行",
        r"首行在文件第 (\d+) 行出现",
    ]
    _c = None
    for _pat in _line_patterns:
        _m = re.search(_pat, _fail)
        if _m and 1 <= int(_m.group(1)) <= len(_lines):
            _no = int(_m.group(1))
            _c = (_no, _lines[_no - 1], 0)
            break
    if _c is None:
        _wanted = ""
        _anchor_no = None
        try:
            _patch = (Path(workdir) / _ONEOS_PATCH_FILE).read_text(encoding="utf-8", errors="ignore")
            _in_hunk = False
            _first_hunk = True
            for _ln in _patch.splitlines():
                if _ln.startswith("@@"):
                    if _first_hunk:
                        # V74 (run 86): an anchor hunk has no `-`
                        # lines, so the old scan fell through to the
                        # NEXT hunk's `-` line and attached the wrong
                        # real line. The anchor hunk's line number is
                        # in its header — use it directly.
                        _m_h = re.match(r"@@\s+line\s+(\d+)\s+anchor\s+", _ln)
                        if _m_h:
                            _anchor_no = int(_m_h.group(1))
                            break
                        _first_hunk = False
                    _in_hunk = True
                    continue
                if _in_hunk and _ln.startswith("-"):
                    _wanted = _ln[1:]
                    break
        except Exception:
            _wanted = ""
            _anchor_no = None
        if _anchor_no is not None and 1 <= _anchor_no <= len(_lines):
            _c = (_anchor_no, _lines[_anchor_no - 1], 0)
        else:
            if not _wanted:
                _m2 = re.search(r"找不到：\"([^\"]{20,})\"", _fail)
                if _m2:
                    _wanted = _m2.group(1)
            if _wanted:
                _c = _closest_real_line(_lines, _wanted)
    if _c is None:
        return "补丁被助手拒绝（PATCH FAIL，目标文件未改动）：%s" % _fail
    _no, _real, _k = _c
    if len(_real) <= 2000:
        _real_txt = _real
    else:
        _real_txt = _real[:500] + "…（该行共 %d 字，余下部分略）" % len(_real)
    # V74 (run 86): a long real line is useless as a copy source —
    # the model cannot reproduce 1,673 chars verbatim, and the redo
    # feedback that quoted the whole line 140 did not help r2 pick
    # line 14's anchor (it fabricated one, dropping `try{const o=`).
    # Give the exact 40-char anchor to copy verbatim. Only for long
    # lines (>200 字, the protocol's "长单行" threshold); a short
    # line is already copyable as-is.
    _sug = ""
    if len(_real) > 200:
        _sug = "\n建议锚点（原样照抄该行开头 40 字，不超过 120 字）：%s" % _real[:40]
    # V75 (run 87): name the failing hunk when the helper reports it
    # (the v75 error carries "第 N 个 hunk，共 M 个"). A retry that
    # re-submits only the failing hunk drops the good ones — r2 call 3
    # dropped the mechanism-correct line-14 hunk and landed line 140
    # alone. Tell the next round to re-submit the whole patch. Only
    # when the patch has more than one hunk: with a single hunk there
    # is nothing else to keep.
    _hunk_note = ""
    _m_hunk = re.search(r"第 (\d+) 个 hunk（共 (\d+) 个）", _fail or "")
    if _m_hunk and int(_m_hunk.group(2)) > 1:
        _hunk_note = ("\n失败的是第 %s 个 hunk（共 %s 个）；其余 hunk 未报错，"
                      "重提时重新提交完整补丁，只修正失败的 hunk，"
                      "其余 hunk 原样照抄，不得只提交失败的 hunk。"
                      % (_m_hunk.group(1), _m_hunk.group(2)))
    return ("补丁被助手拒绝（PATCH FAIL，目标文件未改动）：%s\n"
            "目标文件 %s 第 %d 行真实内容（- 行须与它逐字一致；长单行请用锚点形式，见安全协议第④条）：\n%s%s%s"
            % (_fail, _rel, _no, _real_txt, _sug, _hunk_note))


# V78 item 3 (run 91 r3): a checklist failure after a landing may
# mean the landed change is PARTIAL, not just that later files are
# missing — r3 landed the mechanism without the timer or the
# /overview render, and the checklist listed only the missing test
# file / DESIGN.md. The driver cannot parse the instruction's
# sub-items generically (no content check is invented here), so the
# warning tells the next round to grep-verify every sub-item of the
# landed unit before doing its own unit.
_CHECKLIST_PARTIAL_LANDING_NOTE = (
    "\n注意：上一轮已落盘代码改动，但清单仍缺项——已落盘的改动可能只覆盖了"
    "上一轮单元的一部分子项。先逐项核对已落盘改动是否覆盖上一轮单元的全部子项"
    "（逐行 grep 自证，不要只看文件在不在），缺失的子项先补齐代码，再做本轮自己的单元。")


def _checklist_partial_note(changed):
    """The partial-landing warning for a checklist failure detail
    (V78 item 3): "" when the round landed nothing (the presence
    check, not the checklist, owns that case), else the warning
    above. Pure, no model call."""
    if not changed:
        return ""
    return _CHECKLIST_PARTIAL_LANDING_NOTE


# V79 (run 92 RC4): the canonical timer literal is the SPACED form
# `setInterval(load, 30000)` -- the only form stated in the
# instruction (the contract the model receives) and in proof
# criterion (a2). The model wrote the compact form, the driver's
# r2 feedback quoted the compact landed line as "真实源码", and
# the test asserted compact: four spellings fighting. The driver
# enforces the canonical form where the compact form was
# previously blessed (this feedback): when a quoted added line
# carries the compact timer, the feedback states the canonical
# spaced literal and permits normalising that one space in the
# test round (not a mechanism rewrite). A spacing mismatch then
# surfaces as a named impl_failure (one-space fix), never as a
# silent criterion fail.
_CODEX_TIMER_CANONICAL = "setInterval(load, 30000)"
_CODEX_TIMER_COMPACT = "setInterval(load,30000)"
_CODEX_TIMER_NOTE = ("\n定时器写法以指令为准：`setInterval(load, 30000)`"
                     "（注意 load 与 30000 之间的空格）。测试中断言该写法；"
                     "仅此一处空白改动，不改机制。")


def _checklist_added_lines(repo_root, workdir, target):
    """Added (lineno in the workdir file, text) lines of one target,
    workdir vs repo original (same difflib as _code_change_summary).
    Only added lines are ever returned, never the original's removed
    lines, so a secret in the original cannot leak through this path.
    Extracted from _checklist_test_source_feedback (V79) so the
    timer pre-scan and the rendering share one measurement."""
    import difflib
    try:
        _a = (Path(repo_root) / target).read_text(encoding="utf-8", errors="ignore").splitlines()
        _b = (Path(workdir) / target).read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:
        return []
    _added = []
    _no = 0
    for _ln in difflib.unified_diff(_a, _b, lineterm=""):
        _m = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", _ln)
        if _m:
            _no = int(_m.group(1))
            continue
        if _ln.startswith("+++") or _ln.startswith("---"):
            continue
        if _ln.startswith("+"):
            _added.append((_no, _ln[1:]))
            _no += 1
        elif _ln.startswith("-"):
            continue
        else:
            _no += 1
    return _added


def _checklist_test_source_feedback(workdir, targets, repo_root, missing_items):
    """Real changed lines for a checklist failure (V76, run 88).
    Returns "" unless the missing items include a test item. When the
    previous round landed code but no test file, the next round is the
    test round — it must write assertions against the real source, but
    its prompt contains no real target line at all (run 88 r3: the
    66-char checklist text was the whole feedback; the model read the
    file with sed, saw only the truncated head of the 2,552-char line
    14, and invented `/iter/runs` + a wrong catch tail). Diff the
    workdir targets against the repo originals (same difflib as
    _code_change_summary) and quote the workdir's ADDED lines with
    their line numbers — the exact assertion source. Only added lines
    are quoted, never the original's removed lines, so a secret in
    the original cannot leak through this path. Per-line cap 4,000
    chars (longer lines: first 500 + a note, mirroring the V74/V75
    caps); total cap 8,000 chars. Pure file reads, no model call."""
    if not any("测试" in str(m) for m in (missing_items or [])):
        return ""
    # V79: pre-scan the added lines for the compact timer so the
    # note's length is reserved from the 8,000-char total cap up
    # front (the note is part of the feedback, not on top of it).
    _added_by_target = []
    _has_compact_timer = False
    for _t in (targets or []):
        _added = _checklist_added_lines(repo_root, workdir, _t)
        if not _added:
            continue
        _added_by_target.append((_t, _added))
        if not _has_compact_timer and any(
                _CODEX_TIMER_COMPACT in _txt for _n, _txt in _added):
            _has_compact_timer = True
    _note = _CODEX_TIMER_NOTE if _has_compact_timer else ""
    _sections = []
    _total = 0
    _CAP_LINE = 4000
    _CAP_TOTAL = 8000 - len(_note)
    for _t, _added in _added_by_target:
        _lines = []
        for _n, _txt in _added:
            if len(_txt) > _CAP_LINE:
                _txt = _txt[:500] + "……（该行共 %d 字，仅显示前 500 字）" % len(_txt)
            if _total + len(_txt) > _CAP_TOTAL:
                break
            _lines.append("第 %d 行：%s" % (_n, _txt))
            _total += len(_txt)
        if _lines:
            _sections.append("目标文件 %s 改动行：\n%s" % (_t, "\n".join(_lines)))
        if _total >= _CAP_TOTAL:
            break
    if not _sections:
        return ""
    return ("\n测试断言须用的真实源码（目标文件改动行全文；断言只针对这些真实写法，"
            "不得凭空发明端点或行尾）：\n" + "\n".join(_sections) + _note)


def _tool_calls_summary(tool_calls):
    """One-line tool-call summary for the redo feedback (V71 item 2).
    Distinguishes 'attempted but failed' (calls present, nonzero
    exit — run 83 r1: 2 calls, apply_patch exit 1; r3: 2 calls, perl
    exit 255) from 'plan-only' (zero calls — run 83 r2: 0 calls, 57
    completion tokens, 2.4 s). V72: prefer the actionable line — a
    PATCH FAIL line if present (run 84 r1/r3: the first output line
    of a compound command was the md5sum hash, not the PATCH FAIL
    line, so the redo feedback said 'you failed' but not why);
    otherwise the first non-md5sum informative line. Capped so the
    feedback stays short. Pure, no model call."""
    _tc = tool_calls or []
    if not _tc:
        return "；本轮工具调用 0 次（只回文字，未调工具）"
    _parts = []
    for _c in _tc:
        _name = _c.get("name") or "调用"
        _ec = _c.get("exit_code")
        if _ec is not None:
            _cands = [_ln.strip() for _ln in str(_c.get("output") or "").splitlines()]
            _cands = [_ln for _ln in _cands if _ln and not _ln.startswith(
                ("Chunk ID", "Wall time", "Process exited with code",
                 "Original token", "Output:"))]
            _first = ""
            for _ln in _cands:
                if "PATCH FAIL" in _ln:
                    _first = _ln
                    break
            if not _first:
                for _ln in _cands:
                    # A bare md5sum line (compound command head) says
                    # nothing about the failure; skip it for a later,
                    # informative line.
                    if not re.match(r"^[0-9a-f]{32}\s+\S+$", _ln):
                        _first = _ln
                        break
            if not _first and _cands:
                _first = _cands[0]
            _parts.append("%s（exit %s%s）" % (_name, _ec, "：" + _first[:80] if _first else ""))
        else:
            _parts.append(_name)
    return ("；本轮工具调用 %d 次：%s" % (len(_tc), "、".join(_parts)))[:320]


# V77 item 1 (run 89 r2/r3), V78 generalized (run 91 r1/r2):
# in-round re-prompt on a turn that lands nothing. A Codex turn that
# returns text only is NOT a finished round — and neither is a turn
# that only reads (v77 only fired on zero calls, so run 91's one-read
# turns ended their rounds). The driver re-sends the full prompt plus
# a short correction note (the CLI call is stateless, so the task must
# travel again) until the model lands a change or explicitly refuses,
# at most _CODEX_NOCALL_MAX_REPROMPTS times. Each re-prompt costs a
# full prompt (~21.5k tokens in run 89) — bounded, and cheaper than
# the alternative the old code paid: accepting the no-landing turn,
# failing the round downstream, and re-sending the same prompt as a
# whole new attempt anyway.
_CODEX_NOCALL_MAX_REPROMPTS = 2
_CODEX_NOCALL_REPROMPT = (
    "【驱动重发：你刚才只回了一句计划，未调用任何工具、未写任何文件。"
    "本轮必须先调用工具执行：先读工作目录里的目标文件，再写补丁/文件、"
    "确认 diff 非空，然后再回文字。只回计划、不调工具即本轮失败。】")
# V78 item 1: the correction note for a turn that DID call tools but
# landed nothing (run 91 r1/r2: one read call each). Its premise must
# NOT say "未调用任何工具" — the turn did call a tool; the measured
# fact is that nothing landed on disk.
_CODEX_NOLANDING_REPROMPT = (
    "【驱动重发：你刚才未落盘任何改动。"
    "本轮必须把改动写进文件并落盘：先写补丁/文件，确认 diff 非空后再回文字。"
    "不要只回计划、不要请示、不要等确认。只读不写 = 本轮失败。】")


def _codex_call_tokens(out, total):
    """Settled tokens of ONE Codex call: input+output when the CLI
    reports both, else the returned total, else input, else 0 — the
    same computation the old single-call path used, now applied per
    call so re-prompts sum (R-2). Pure, no model call."""
    usage = (out or {}).get("usage") or {}
    _in = usage.get("input_tokens")
    _out = usage.get("output_tokens")
    if isinstance(_in, int) and isinstance(_out, int):
        return _in + _out
    if isinstance(total, int):
        return total
    return _in if isinstance(_in, int) else 0


def _codex_nocall_decision(tool_calls, text, reprompts_used):
    """One zero-tool-call turn's disposition (V77, run 89 r2/r3):
    "act" — the turn called a tool, the round proceeds; "reprompt" —
    a plan-only turn with re-prompt budget left; "refuse" — the model
    explicitly declined, do not re-ask; "fail" — the re-prompt budget
    is spent, the round fails as _NoToolCallError. Pure, no model
    call."""
    if tool_calls:
        return "act"
    if _transcript_is_refusal(text):
        return "refuse"
    if reprompts_used >= _CODEX_NOCALL_MAX_REPROMPTS:
        return "fail"
    return "reprompt"


def _codex_nolanding_decision(tool_calls, text, reprompts_used, changed):
    """One turn's disposition, generalized from zero-call turns to
    ANY turn that lands nothing (V78, run 91 r1/r2): `changed` is the
    disk measurement (_codex_changed_files) for this turn. A turn
    that landed a change -> "act" (the round proceeds, whatever it
    called); a turn that landed nothing -> "refuse" on an explicit
    refusal, "reprompt" while the budget lasts, else "fail". The
    refusal/budget rules are the v77 zero-call decision's, but WITHOUT
    its "any tool call -> act" shortcut — the landing check replaces
    it (delegating to _codex_nocall_decision here would return "act"
    for a read-only turn, which is exactly the v78 bug). The v77
    function is kept unchanged for its own tests. Pure, no model call."""
    if changed:
        return "act"
    if _transcript_is_refusal(text):
        return "refuse"
    if reprompts_used >= _CODEX_NOCALL_MAX_REPROMPTS:
        return "fail"
    return "reprompt"


def _nocall_round_message(last_kind, last_decision, reprompt, round_tool_calls, plan):
    """(msg, detail) for a no-landing Codex round. The kind is the
    ROUND's, not the last turn's: round_tool_calls is the total tool
    calls across all the round's turns. v96 item 11 (run 100 resume-8
    T2 r1): the last turn made 0 calls but an earlier turn made 2
    read-only calls, and the step summary said "未调用任何工具" for a
    round that did call tools. When the round called any tool, the
    message says so (with the measured count); only a round with zero
    calls at all says "未调用任何工具". The wording is otherwise
    identical to the pre-v96 messages (same redo guidance). Pure, no
    model call."""
    if round_tool_calls > 0:
        if last_decision == "refuse":
            _msg = "本轮模型明确拒绝执行（调用了工具但未落盘任何改动）"
        else:
            _msg = ("本轮模型调用了工具但未落盘任何改动（共 %d 次工具调用，"
                    "未落盘重发 %d 次后仍未落盘）" % (round_tool_calls, reprompt))
        _detail = ("本轮模型调用了工具但未落盘任何改动（%s）：下一轮必须把改动写成补丁/文件落盘"
                   "（先写文件、再回文字），确认 diff 非空，不得只读不写。" % (plan or "")[:200])
        return _msg, _detail
    if last_decision == "refuse":
        _msg = "本轮模型明确拒绝执行（未调用任何工具，只回文字）"
    else:
        _msg = ("本轮模型未调用任何工具（只回文字，未落盘文件；"
                "零调用重发 %d 次后仍无工具调用）" % reprompt)
    _detail = ("本轮模型未调用任何工具，只回了计划文字（%s），未落盘任何文件：下一轮必须先调用工具"
               "（先读目标文件，再写补丁/文件、确认 diff 非空）再回文字，不得只回计划。" % (plan or "")[:200])
    return _msg, _detail


def _save_codex_nocall_retry(workdir, tid, attempt, reprompt, reprompt_text, out, kind="zero"):
    """Save one no-landing turn's record + the re-prompt text (V77):
    the turn's transcript and toolcalls plus the exact text re-sent
    next, so the observer can see the in-round retries. kind="zero"
    is the v77 zero-tool-call case (the old wording); kind="nolanding"
    is the v78 generalization — a turn that called tools but landed
    nothing (run 91 r1/r2: one read call each) — whose record must
    carry the real call count, not "共 0 次". Diagnostic files only;
    write failure never fails the task."""
    try:
        _label = "零调用重发" if kind == "zero" else "未落盘重发"
        _ttext = ("Codex transcript（%s %d，finish_reason=%s，elapsed_s=%s，exit_code=%s）\n\n%s" % (
            _label, reprompt, out.get("finish_reason") or "stop", out.get("elapsed_s"),
            out.get("exit_code", -1), out.get("text") or "(空输出)"))
        Path(workdir, "task-%d-codex-transcript-r%d-retry%d.txt" % (tid, attempt, reprompt)).write_text(
            _ttext, encoding="utf-8")
        _calls = out.get("tool_calls") or []
        if kind == "zero":
            _tctext = ("Codex 工具调用（零调用重发 %d，本轮共 0 次）\n"
                       "（无工具调用：本轮模型未调任何工具，只回了文字。）" % reprompt)
        else:
            _tclines = ["Codex 工具调用（未落盘重发 %d，本轮共 %d 次）" % (reprompt, len(_calls))]
            for _i, _c in enumerate(_calls, 1):
                _tclines.append("%d. %s" % (_i, _c.get("name") or ""))
                if _c.get("arguments"):
                    _tclines.append("   参数：%s" % _c["arguments"][:500])
            _tclines.append("（本轮调用了工具但未落盘任何改动。）")
            _tctext = "\n".join(_tclines)
        Path(workdir, "task-%d-codex-toolcalls-r%d-retry%d.txt" % (tid, attempt, reprompt)).write_text(
            _tctext, encoding="utf-8")
        Path(workdir, "task-%d-codex-prompt-r%d-retry%d.txt" % (tid, attempt, reprompt)).write_text(
            reprompt_text, encoding="utf-8")
    except Exception:
        pass


def codex_execute(pid, tid, ctx, budget_tokens, spent_tokens, feedback=None, template=None, strategy_text=None,
                  preserve_targets=False, preserve_note=None, strategy_label=None, attempt=1,
                  escalate_zero_change=False, prev_changed=None):
    """Run Codex on the task. Opens its own DB connection for the
    task read (never held during the Codex run)."""
    """Run Codex on the task (the real helper, same as the manual
    /execute endpoint: codex_client.run_with_budget + gateway LOCK).
    Returns (evidence, used_tokens, detail).
    (used_tokens is now input+output, same basis as the budget file settlement.)
    V67: no independent floor — the fused reserve is the sole authority
    on whether a call may start (it refuses when the estimated prompt
    alone exceeds the remaining budget). The input-token count comes
    from the CLI's usage; if the CLI reports none, the settled total
    (input+output) is used as a conservative over-count, so the run
    budget is never under-counted."""
    with db() as c:
        task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        prem = project_remaining(c, pid)
    remaining = budget_tokens - spent_tokens
    # V67: no floor here — the fused reserve (in run_with_budget)
    # refuses precisely when the estimated prompt alone exceeds the
    # remaining budget. A small remaining budget still attempts the
    # call; the reserve, not a hard-coded 40,000, decides.
    workdir = str(deploy.DEPLOY_ROOT) + "/" + str(pid) + "/task-" + str(tid)
    # F-RUN-1：提示词分流。改代码类先定目标文件（指令优先，T1 需求文档
    # 兜底），把目标文件拷进工作目录，再按改代码类提示词跑；没写明目标
    # 文件就诚实拦下，不让 Codex 自由发挥出一个替代模块。
    code_kind = CODE_KIND_CODE if template == "功能上线" else CODE_KIND_SITE
    targets = []
    repo_root = None
    if code_kind == CODE_KIND_CODE:
        targets = _code_targets_from_text(ctx)
        if not targets:
            targets = _code_targets_from_text(strategy_text or _strategy_text(pid))
        if not targets:
            raise RuntimeError("改代码类任务未指定目标文件：指令或需求文档须写明要改的 src/*.py 或 src/*.js（.js 目标须写全 src/ 路径，如 src/static/app.js；不产出替代模块）")
        repo_root = Path(__file__).resolve().parent.parent
        # N-1 staging decision: attempt 1 stages pristine; a redo keeps
        # the previous attempt's change (see _stage_code_targets).
        _stage_code_targets(repo_root, workdir, targets, preserve=preserve_targets)
        # V71 item 1: stage the driver-owned safe patch applier (run 83:
        # the executor's only tool is the shell; file content passed as
        # a double-quoted shell argument is destroyed by bash expansion
        # before the applier sees it). Staged before the pre-call
        # snapshot so it lands in the task baseline (never a model
        # deliverable) and is excluded from the changed/new-file counts
        # by name. Raises when the helper is missing from the repo.
        _stage_patch_helper(repo_root, workdir)
        # v92 item 3: complete the workdir with real reference material
        # (full prod src, test suite, schema-only test DB). Best-effort:
        # a staging failure is recorded, never raised.
        try:
            _ref_stage = _stage_workdir_reference(repo_root, workdir)
        except Exception:
            _ref_stage = {"prod_src": False, "tests": False, "test_db": False, "error": "staging raised"}
    # N-1: the assignee's real model id, so the test file can use a
    # real id instead of inventing one (run 2 used "m").
    _mid = None
    try:
        with db() as _c:
            _ms = conflict.resolve_position_models(_c, task["dept"], task["assignee"])
            _mid = _ms[0] if _ms else None
    except Exception:
        _mid = None
    # V64: 工作目录先建好（建站类任务此前只在提示词落盘时才建目录），
    # 再等 ref/ 就位、再组装提示词——否则 Codex 与工作目录创建同一秒
    # 启动，观察员再快也赶不上（run 65：执行 08:00:00 开始，ref/ 08:00:11
    # 才到，Codex 只在最初几秒查一次目录）。等待只在指令引用 ref/ 文件
    # 时发生，无引用立即返回；超时未就位也不拦，注入缺失声明继续。
    Path(workdir).mkdir(parents=True, exist_ok=True)
    # Item 1: stage the failure-history lesson records into ref/ for an
    # autonomous-self-improve run (same fail-closed gate as the snapshot
    # injection). The files are on disk before _ref_wait_stable, so an
    # instruction reference to ref/lesson-records.md finds them
    # immediately. Non-autonomous runs stage nothing; a missing or
    # invalid source degrades to no lesson docs (reported, not raised).
    _stage_lesson_records(workdir, ctx)
    # Repair path (item 3): the driver itself stages the platform
    # snapshot here, before the prompt is assembled, so the Codex
    # prompt can inject it (see _build_codex_prompt). Best-effort:
    # a staging failure never breaks the execution.
    try:
        with db() as _sc:
            _stage_platform_snapshot(_sc, workdir, ctx)
    except Exception:
        pass
    # v92 item 7: wire the read-only E01/E04 outputs into ref/ so the
    # executing model reads them. Best-effort, never breaks execution.
    try:
        with db() as _ec:
            _stage_engine_inputs(_ec, workdir, ctx)
    except Exception:
        pass
    _ref_waited, _ref_ready = _ref_wait_stable(ctx, workdir)
    # V67: the full T1 doc is written to the workdir BEFORE the prompt
    # is assembled (and before the baseline snapshot below), so the
    # employee can read it in full even when the excerpt in the prompt
    # is truncated or omitted for budget reasons (chunked reading).
    # It is a driver-written file, excluded from the changed-file
    # counting like the prompt/transcript files. Write failure is
    # non-fatal: the excerpt/pointer simply degrades.
    _t1_doc_file = None
    _t1_body = _t1_doc_body(strategy_text) if strategy_text else ""
    if _t1_body:
        try:
            Path(workdir, "t1-doc.md").write_text(_t1_body, encoding="utf-8")
            _t1_doc_file = "t1-doc.md"
        except Exception:
            pass
    # V64: 提示词组装走唯一组装点 _assemble_codex_prompt（指令正文、
    # 重做包装、T1 摘录、ref/ 注入的分项字符数一次算清；探针调同一函数
    # 实测，口径永不分叉）。V67: no 8,000-char fail-fast — the prompt
    # is bounded by the central budget: the assembler gets the tighter
    # of the run / project remaining budgets, degrades only the
    # optional parts (T1 excerpt, ref/ block) to fit it, and never
    # truncates the instruction. The fused reserve is the backstop
    # (it refuses when the estimated prompt alone exceeds the
    # remaining budget). Never truncate ctx: truncating the
    # instruction would change the task itself.
    prompt, _prompt_bd = _assemble_codex_prompt(
        task["assignee"], task["title"], ctx, workdir, code_kind, targets,
        model_id=_mid, feedback=feedback, preserve_targets=preserve_targets,
        preserve_note=preserve_note,
        strategy_text=strategy_text, strategy_label=strategy_label,
        prompt_token_budget=_codex_prompt_budget(remaining, prem), t1_doc_file=_t1_doc_file,
        escalate_zero_change=escalate_zero_change, attempt=attempt,
        prev_changed=prev_changed)
    _prompt_base_len = _prompt_bd["base_chars"]
    # Wait for the global model-call lock instead of failing fast: a
    # Codex run holds it for minutes, and a second concurrent run used
    # to fail here at once ("已有模型请求运行") and block its task after
    # 3 quick retries. Waiting serializes the calls (the lock protects
    # the relay + budget reserve/settle) while both runs keep going.
    # Snapshot the workdir before the call so the caller can tell
    # whether the redo actually changed anything (run 8: two redos
    # produced byte-identical evidence and the duplicate check
    # rejected the submit — the redo was pointless).
    # V60: 本次调用的提示词原文落盘（run 53：三次零改动执行，
    # prompt_tokens 35,079 vs 15,780 的差额无法解释，因为提示词原
    # 文本身从未落盘；重做提示词是否真把“写文件”指令送到模型手里
    # 无从核查）。-rN 份是 durable 记录，无后缀份是最新副本（与
    # transcript 同规则）。写盘失败不影响任务。
    try:
        Path(workdir).mkdir(parents=True, exist_ok=True)
        _ptext = ("Codex 提示词（第 %d 次执行%s，%d 字符；基础提示词 %d 字，其中上轮反馈 %d 字，T1 摘录 %d 字，"
                  "ref/ 注入 %d 字（%s））\n\n%s"
                  "\n\n【驱动注记：本轮组装前等待 ref/ %.0f 秒，%s】"
                  % (attempt, "【零改动升级】" if escalate_zero_change else "",
                     len(prompt), _prompt_base_len, len(feedback or ""),
                     _prompt_bd["t1_excerpt_chars"], _prompt_bd["ref_injection_chars"],
                     _prompt_bd["ref_injection_mode"], prompt,
                     _ref_waited, "已就位" if _ref_ready else "超时未就位，按缺失声明继续"))
        Path(workdir, "task-%d-codex-prompt-r%d.txt" % (tid, attempt)).write_text(_ptext, encoding="utf-8")
        Path(workdir, "task-%d-codex-prompt.txt" % tid).write_text(_ptext, encoding="utf-8")
    except Exception:
        pass
    before = _file_hashes(workdir)
    # V60: 任务累计基线（run 51：_new_files 按本轮调用前快照算，
    # 第 1 轮新建的文件在第 2 轮快照里已存在，只改旧文件的修复轮
    # 次被 _t2_impl_presence_check 在 pytest 前拦死，两次 126,907
    # token 只买了两次存在性检查失败；反馈还把 Codex 推向“什么
    # 都不敢改”。基线是第 1 轮调用前的文件集合，持久化在工作目录
    # 里供重做轮复用；之后各轮的新文件都按它算。写盘失败不影响
    # 任务（诊断状态而已），回退为本轮快照（旧行为）。
    _baseline_file = Path(workdir) / ("task-%d-t2-baseline.json" % tid)
    try:
        if _baseline_file.is_file():
            _baseline = set(json.loads(_baseline_file.read_text(encoding="utf-8")).get("files") or [])
        else:
            _baseline = set(before)
            _baseline_file.write_text(json.dumps({"files": sorted(_baseline)}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        _baseline = set(before)
    if not gateway.acquire_lock(LOCK_WAIT_S):
        raise RuntimeError("模型调用排队超时（%d 分钟内无空闲），本次派单稍后重试" % (LOCK_WAIT_S // 60))
    # V77 item 1 (run 89 r2/r3), V78 generalized (run 91 r1/r2): a
    # turn that lands nothing is re-prompted within the same round —
    # same attempt, same lock — until the model lands a change or
    # explicitly refuses. The old code accepted the no-landing turn
    # as the round's result and failed it downstream as a checklist
    # miss, so the next round's feedback never named the actual
    # failure. Each re-prompt re-sends the full prompt plus the
    # correction note (the CLI call is stateless); settled tokens
    # accumulate across all calls in the round (R-2).
    _call_totals = []
    _reprompt = 0
    # v96 item 11: the round's TOTAL tool calls across all its turns
    # (not just the last turn's). The no-landing message below must
    # describe the round, not the final turn: resume-8 r1-retry1 made
    # 2 read-only calls, but the last turn (r1-retry2) made 0, so the
    # step summary said "未调用任何工具" for a round that did call.
    _round_tool_calls = 0
    _cur_prompt = prompt
    _last_decision = "act"
    _last_kind = "landed"
    out = None
    try:
        while True:
            # V79 (run 92 RC2): the run cap constrains EVERY call,
            # not just the attempt head -- the old loop called
            # run_with_budget with no budget check at all, and the
            # fused reserve gates only the global/project budget,
            # never the run's own budget_tokens. Run 92 r3 started
            # at 259,522 (under its 300,000 cap); its re-send
            # settled 77,279 and pushed the run to 360,998. The
            # first call is judged single-pass; a re-send on
            # max(last settle, multi-call expected). A refusal
            # raises out of the loop (the lock is released by the
            # finally below) and the attempt loop finishes the run
            # as stopped_budget.
            _remaining = budget_tokens - spent_tokens - sum(_call_totals)
            _allowed, _expected = _codex_next_call_allowed(
                _remaining, _cur_prompt,
                _call_totals[-1] if _call_totals else None)
            if not _allowed:
                raise _RunBudgetExceededError(
                    "派单预算不足以再发一次调用（剩余 %d，预估 %d）"
                    % (_remaining, _expected),
                    "派单预算不足：本轮已用 %d，剩余 %d，不足以再发一次"
                    "调用（预估 %d），停止本轮，不再重发"
                    % (sum(_call_totals), _remaining, _expected),
                    sum(_call_totals),
                    _codex_changed_files(before, _file_hashes(workdir)))
            out, _total = codex_client.run_with_budget(pid, _cur_prompt, workdir, sandbox="workspace-write")
            _call_totals.append(_codex_call_tokens(out, _total))
            _round_tool_calls += len(out.get("tool_calls") or [])
            # V78 item 1: a turn that lands nothing — zero calls OR
            # read-only calls — is re-prompted within the same round.
            # The v77 decision only fired on zero calls, so a single
            # read ended the round and burned a whole next round on
            # the same prompt. Landing is measured on disk with the
            # same _codex_changed_files measurement the post-checks
            # use (oneos.patch excluded — a failed patch is not a
            # landing; driver diagnostics excluded).
            _turn_changed = _codex_changed_files(before, _file_hashes(workdir))
            _last_kind = ("landed" if _turn_changed else
                          "zero" if not (out.get("tool_calls") or []) else "nolanding")
            _last_decision = _codex_nolanding_decision(
                out.get("tool_calls") or [], out.get("text") or "", _reprompt, _turn_changed)
            if _last_decision != "reprompt":
                break
            _reprompt += 1
            _reprompt_note = _CODEX_NOCALL_REPROMPT if _last_kind == "zero" else _CODEX_NOLANDING_REPROMPT
            _next_prompt = prompt + "\n\n" + _reprompt_note
            _save_codex_nocall_retry(workdir, tid, attempt, _reprompt, _next_prompt, out, kind=_last_kind)
            _cur_prompt = _next_prompt
    finally:
        gateway.LOCK.release()
    # V47: Codex 输出逐字留存（run 2 的 1,146 Token 输出无处可查，
    # 无法诊断为何零改动）。transcript 进工作目录；上一份（重做时）
    # 轮换为 -prev 保留一份。写盘失败绝不让任务失败（诊断记录而已）。
    try:
        _ttext = ("Codex transcript（finish_reason=%s，elapsed_s=%s，exit_code=%s）\n\n%s" % (
            out.get("finish_reason") or "stop", out.get("elapsed_s"), out.get("exit_code", -1),
            out.get("text") or "(空输出)"))
        _tfile = Path(workdir) / ("task-%d-codex-transcript.txt" % tid)
        if _tfile.is_file():
            try:
                _prev = Path(workdir) / ("task-%d-codex-transcript-prev.txt" % tid)
                _prev.write_bytes(_tfile.read_bytes())
            except Exception:
                pass
        _tfile.write_text(_ttext, encoding="utf-8")
        # V58: per-attempt copy — the legacy name is the latest copy,
        # the -rN copy is the durable record (same rule as the MAF
        # round files; run 40/43 lost round-1 evidence to overwrites).
        try:
            Path(workdir, "task-%d-codex-transcript-r%d.txt" % (tid, attempt)).write_text(_ttext, encoding="utf-8")
        except Exception:
            pass
    except Exception:
        pass
    # V71 item 2: tool-call record (run 83: the transcript stores only
    # agent_message text, so a round's tool calls — and their exit
    # codes — were invisible to the driver and the observer; the r1
    # transcript's "apply_patch 失败" hid that the model had invoked
    # apply_patch as a shell command whose argument bash had mangled).
    # Saved next to the transcript; a round with zero tool calls is
    # the plan-only signal (run 83 r2: 0 calls, 57 completion tokens,
    # 2.4 s). Write failure never fails the task (diagnostic record).
    _tool_calls = out.get("tool_calls") or []
    _tool_summary = _tool_calls_summary(_tool_calls)
    try:
        _tclines = ["Codex 工具调用（本轮，共 %d 次）" % len(_tool_calls)]
        for _i, _c in enumerate(_tool_calls, 1):
            if _c.get("name"):
                _tclines.append("%d. %s（%s）" % (_i, _c["name"], _c.get("call_id") or ""))
                if _c.get("arguments"):
                    # V72 item 4: the 500-char cap cut a ~6,000-char
                    # patch command mid-way (run 84 r1/r3: patch tail,
                    # ONEOS_PATCH delimiter and the python3 invocation
                    # were invisible in the record). 8,000 keeps a
                    # whole patch command; the record is diagnostic.
                    _tclines.append("   参数：%s" % _c["arguments"][:8000])
            if _c.get("output"):
                _tclines.append("   结果：%s" % _c["output"][:1000])
            if _c.get("exit_code") is not None:
                _tclines.append("   exit %s" % _c["exit_code"])
        if not _tool_calls:
            _tclines.append("（无工具调用：本轮模型未调任何工具，只回了文字。）")
        _tctext = "\n".join(_tclines)
        Path(workdir, "task-%d-codex-toolcalls-r%d.txt" % (tid, attempt)).write_text(_tctext, encoding="utf-8")
        Path(workdir, "task-%d-codex-toolcalls.txt" % tid).write_text(_tctext, encoding="utf-8")
    except Exception:
        pass
    # V77: settled tokens accumulate across the round's calls (the
    # first call + any in-round re-prompts). _codex_call_tokens mirrors
    # the old single-call computation (F-LIVE-1: input+output, the
    # budget-file basis), so a round with no re-prompt settles exactly
    # as before.
    used_input = sum(_call_totals)
    # V73: this round's changed-file list, measured HERE — before any
    # post-check can raise. The old code computed it only at the
    # return, so every failure path (presence / test defect /
    # checklist — the run-85 r1/r3 path) raised without it and the
    # attempt loop could never learn the round DID change a file.
    # The pytest overlay runs after this point but writes only
    # pytest-last-run.log (excluded) into the workdir and executes in
    # a staged overlay, so the list is identical at the return.
    _round_changed = _codex_changed_files(before, _file_hashes(workdir))
    # V77 item 1 (V78 generalized): the round's final turn landed
    # nothing — zero calls or read-only calls — fail it here as a
    # no-landing failure (with the accumulated tokens), BEFORE the
    # confirmation / presence / checklist checks, so the next
    # attempt's feedback names the actual failure instead of its
    # symptom (the missing files). A refusal ends the loop at once;
    # anything else exhausted the re-prompt budget. The message must
    # not claim zero calls for a turn that called tools (run 91 r1/r2).
    if not _round_changed:
        _plan = (out.get("text") or "").strip()
        # v96 item 11: the message describes the ROUND (all its
        # turns' tool calls), not the last turn alone.
        _nocall_msg, _nocall_detail = _nocall_round_message(
            _last_kind, _last_decision, _reprompt, _round_tool_calls, _plan)
        raise _NoToolCallError(_nocall_msg, _nocall_detail, used_input, _round_changed)
    # V68 item 5: transcript confirmation intercept — the executor
    # stopped to ask instead of finishing (run 76 r3, run 77 T2 r1).
    # Fail the round into redo feedback here, before the impl check /
    # pytest / review, so no review opportunity is consumed; the reason
    # reaches the next attempt's prompt via exec_fail_reason.
    _confirm_phrase = _transcript_has_confirmation(out.get("text") or "")
    if _confirm_phrase:
        raise _TranscriptConfirmationError(
            "执行人以请示句收尾（%s），未完成交付：请直接继续执行并提交完整交付物，不要停下来请示" % _confirm_phrase,
            used_input, _round_changed)
    # Actual files in the workdir (from the filesystem, not the
    # agent's self-report: run 3 reported "改动 0 个文件" while the
    # files were all there).
    try:
        actual = sorted(p.relative_to(Path(workdir)).as_posix()
                        for p in Path(workdir).rglob("*") if p.is_file())
    except Exception:
        actual = []
    # A short excerpt of the main deliverable's VISIBLE text (the
    # roster itself), not the raw HTML head/CSS. Run 6: the final
    # reviewer said "摘要只到CSS，未见值班表主体". _visible_excerpt
    # returns the visible text plus a complete flag (全文 vs 截取）.
    excerpt, excerpt_full = _visible_excerpt(workdir)
    test_names = []
    try:
        for p in _workdir_test_files(workdir):
            tsrc = p.read_text(encoding="utf-8", errors="ignore")
            test_names += re.findall(r"def\s+(test_\w+)", tsrc)
    except Exception:
        test_names = []
    # F-RUN-1：改代码类任务的测试在隔离 src/ 覆盖层里跑（见
    # _run_pytest_overlay）；建站类任务仍在平铺工作目录里跑。
    # N-1: code tasks use the classified variant — a test-file defect
    # raises _TestFileDefectError (with the precise error + settled
    # tokens) instead of being misread as "implementation failed".
    # No review cycle is burned on a test defect.
    if code_kind == CODE_KIND_CODE:
        # V49 check 2: implementation actually written into the
        # target file - checked BEFORE pytest. Run 17 wrote tests,
        # wrote no implementation, and claimed it had; pytest's
        # AttributeError was then misread as a test-file defect.
        # The (a) diff check reuses _code_change_summary (F-RUN-1)
        # so the R12g/R12i wording and _CodexPostCheckError type
        # are unchanged (the new _ImplementationMissingError
        # subclasses it); _new_files is computed here so both
        # the pre-pytest check and the post-pytest diff line
        # use the same list.
        # V60: 按任务累计基线算新文件（见上文基线块），不是按本轮
        # 快照——第 1 轮新建的实现文件在修复轮仍算新文件。提示词
        # 落盘文件与基线文件本身不计入（与 transcript 同规则）。
        # V62: ref/ 与 pytest-last-run.log 也不计入（见
        # _t2_new_files：驱动/观察员放置的文件永不是 Codex 的交付物，
        # 排除后基线时序竞态消失）。
        _new_files = _t2_new_files(actual, _baseline)
        _iok, _idetail = _t2_impl_presence_check(workdir, targets, repo_root, new_files=_new_files)
        if not _iok:
            # V71 item 2: the tool-call summary rides the failure
            # detail into the next round's redo feedback (the attempt
            # loop feeds impl_missing_reason verbatim), so the next
            # round knows whether the model attempted an edit and how
            # it failed — instead of only "未改动任何指定文件".
            # V72 item 2: when a patch was rejected, also attach the
            # PATCH FAIL line AND the real target line it tried to
            # touch — run 84 r2 got only "you failed" and repeated
            # the same hallucinated context line in r3.
            _idetail = _idetail + _tool_summary + _patch_failure_feedback(workdir, targets, _tool_calls)
            raise _ImplementationMissingError(_idetail, _idetail, used_input, _round_changed)
        pytest_note, _pytest_status, _pytest_detail = _run_pytest_overlay_detail(workdir)
        if _pytest_status == "test_defect":
            raise _TestFileDefectError(
                "测试文件缺陷（不是实现错）：%s" % _pytest_detail,
                _pytest_detail, used_input, _round_changed)
        if _pytest_status == "impl_missing":
            raise _ImplementationMissingError(
                "实现未写入目标文件：%s%s" % (_pytest_detail, _tool_summary), _pytest_detail + _tool_summary, used_input, _round_changed)
    else:
        pytest_note = _run_pytest(workdir)
    if test_names:
        pytest_note += "；测试覆盖：%s" % ", ".join(test_names)[:300]
    excerpt_label = "交付物内容摘要（全文）" if excerpt_full else "交付物内容摘要（正文前 4000 字截取，非全文）"
    # F-RUN-1：改代码类任务核对 diff——目标文件必须真的改了，否则不提交
    # （执行失败 → 驱动重试/拦下）。diff 行写进证据，供评审核对；pytest
    # 行仍在最后（C4 门禁只认最后一行以“pytest 实测通过：”开头）。
    code_diff_line = ""
    if code_kind == CODE_KIND_CODE:
        # V47: 实际新增文件（调用前快照里没有的），供 _code_change_summary
        # 的文案据实表述；系统写的 transcript 不计入（不是执行人的产出）。
        # V49: _new_files 已在 pytest 前算好（供检查②），此处复用。
        try:
            _changed, _diff = _code_change_summary(repo_root, workdir, targets, new_files=_new_files)
        except RuntimeError as e:
            # R-2: the Codex call already settled (used_input is real
            # spend). Raising plain would make the driver lose it.
            raise _CodexPostCheckError(str(e), used_input, _round_changed)
        # V68: pre-review disk清单 check (run 76 prerequisite 2) —
        # the submission must not reach review with missing items.
        # The md5 item is re-measured from disk here (not trusted
        # from the diff check above); a missing item fails the round
        # into redo feedback, never into review.
        _missing_items = _delivery_checklist(workdir, targets, _changed, repo_root, new_files=_new_files)
        if _missing_items:
            # V76 (run 88): the checklist failure is the test round's
            # trigger — the next round must write assertions against
            # the real source, but its prompt contains no real target
            # line at all (run 88 r3: the 66-char checklist text was
            # the whole feedback; the model invented `/iter/runs` +
            # a wrong catch tail from a truncated sed read). Carry the
            # real changed lines in .detail (untruncated — the generic
            # exec_fail_reason path caps at 500 chars, which would cut
            # off exactly the line tail the test round needs). The
            # message stays the short missing-items text (step log).
            _chk_msg = "交付清单缺项（磁盘实测，不提交）：%s" % "；".join(_missing_items)
            raise _ChecklistFailureError(
                _chk_msg,
                _chk_msg + _checklist_test_source_feedback(workdir, targets, repo_root, _missing_items)
                + _checklist_partial_note(_round_changed),
                used_input, _round_changed)
        code_diff_line = "\n改动文件（代码类）：%s" % _diff
    evidence = ("Codex 执行完成（exit %d，finish_reason=%s）。\n任务：%s\n交付文件（工作目录实际文件）：%s%s\n%s：%s\n%s" % (
        out.get("exit_code", -1), out.get("finish_reason") or "stop", task["title"], ", ".join(actual)[:500] or "（无文件）",
        code_diff_line, excerpt_label, excerpt or "（无内容）", pytest_note))
    # changed_files: files that are new or whose content hash differs
    # from the pre-call snapshot. The driver blocks a redo whose
    # changed list is empty instead of submitting duplicate evidence.
    # V47: 系统写的 transcript 不计入——否则重做拦下（changed 为空
    # 即拦）永远触发不了（每次调用都新写一份 transcript）。
    # V64: ref/ 与驱动生成的 pytest-last-run.log 也不计入（run 65：
    # 步骤称“交付 10 个文件”，工作目录实有 11 个——多出的 1 个是驱动
    # 自己的 pytest 日志；run 67：步骤称 21 个，实有 22 个，同款口径
    # 差；真正交付物只有 3 件）。“交付 N 个文件”按 changed_files 计，
    # 与 _t2_new_files 的排除口径一致（见 _codex_changed_files）。
    # V73: reuse the pre-check measurement (see above) — nothing
    # between it and here writes a target file.
    changed_files = _round_changed
    _detail = "Codex 执行完成（%d token，交付 %d 个文件；%s）" % (
        used_input, len(changed_files), pytest_note)
    if _reprompt:
        _detail += "；首轮未落盘后重发 %d 次" % _reprompt
    return evidence, used_input, _detail, changed_files


def _build_text_prompt(dept, title, ctx):
    """Text-task prompt (F-RUN-5). A test-plan task must number its
    cases QC-1, QC-2, ... — pytest_execute matches coverage on those
    numbers; a plan without them cannot be verified (run 1: T4's 5
    cases had no QC-N ids, so T5 could only write '无法判定')."""
    kind = TEXT_PROMPTS.get(dept, "一份任务相关的文本草稿")
    prompt = ("你是 ONE-OS %s部门的执行人。请为以下任务产出%s。\n\n任务：%s\n项目背景：%s\n\n"
              "要求：内容要具体、可执行、有明确的条目或段落；不要编造不存在的数据或链接；"
              "不确定的地方写明“待确认”，不要猜；如实写明测试状态：没有执行的测试就写“未执行”，"
              "不要编造“测试通过”；篇幅控制在 1200 字以内，确保写完，不要截断。" % (
        dept, kind, title, ctx))
    if "测试计划" in (title or ""):
        prompt += ("\n\n测试计划的用例必须编号为 QC-1、QC-2、……（每条写清操作、预期结果与状态；"
                   "验收清单逐项列出）。编号是 pytest 覆盖检查的匹配依据，没有编号的计划无法验收。")
    return prompt


def text_execute(pid, tid, ctx, evidence_path, feedback=None):
    """One gateway text call -> a real text draft saved as a project
    asset. Opens its own DB connection for the reads (never held
    during the network call)."""
    """One gateway text call -> a real text draft saved as a project
    asset. Returns (evidence, used_tokens). The result is labelled a
    draft: it is model text, not a verified deliverable.
    feedback（路线 04 F10）：上次提交被程序检查驳回的原因，随提示词
    一起交给模型修正，而不是原样重写一遍。"""
    with db() as c:
        task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        models = conflict.resolve_position_models(c, task["dept"], task["assignee"])
    prompt = _build_text_prompt(task["dept"], task["title"], ctx)
    if feedback:
        prompt += "\n\n上次提交被程序检查驳回，请针对性修正后重新输出：\n%s" % feedback
    mid = models[0] if models else "openai/gpt-6.2-sol"
    out, used = gateway.ask(prompt, model=mid, role="maker", project_id=pid, max_tokens=4096)
    fname = "task-%d-%s.txt" % (tid, time.strftime("%Y%m%d-%H%M%S"))
    path = Path(evidence_path) / fname
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(out or "(空输出)", encoding="utf-8")
    # N-3: a document task's body must go into the evidence in full —
    # the reviewer only reads the evidence, never the file. The old
    # 2000-char cap cut a 3000-char requirements doc off mid-sentence
    # and the reviewer failed it as "truncated". Non-doc drafts keep
    # the old cap (the file always holds the full text).
    _body = out or ""
    if not _is_doc_task(task["title"]):
        _body = _body[:2000]
    evidence = ("模型文本草稿（未验证）：%s\n\n%s" % (fname, _body))
    return evidence, used, "模型单次调用产出文本草稿 %s" % fname


def n8n_test_execute(pid, tid, ctx):
    """Run the project's linked n8n review-test workflow (a real
    automated test with a real verdict). Returns (evidence, detail).
    No linked workflow -> raises (the task is then blocked, honestly).
    The result is recorded in review_tests like the manual endpoint.
    Opens its own DB connections (never held during the webhook call)."""
    with db() as c:
        wid, err = conflict.pick_review_workflow(c, pid)
        if not wid:
            raise RuntimeError("n8n 自动化测试工作流未关联：%s，质量任务无真实测试可跑" % err)
        # C4 版本时序：测试在提交之前跑（测试报告本身就是提交内容），
        # 所以测试行必须记在“提交后将产生的版本”上（next_version），
        # 而不是当前版本——否则提交后版本号 +1，终审查新版本找不到行。
        # “测试在提交后跑”对质量任务不可行：报告不存在就无法提交。
        version = conflict.next_version(c, tid)
        # The test judges the DELIVERABLE, not the instruction: send the
        # latest submit evidence of the project's tech task (the built
        # site + its pytest output). Only if no tech task has submitted
        # yet do we fall back to the instruction context.
        sub = c.execute("SELECT t.id AS tech_id, rr.evidence FROM review_records rr JOIN tasks t ON t.id=rr.task_id "
                        "WHERE t.project_id=? AND t.dept='tech' AND rr.verdict='submit' "
                        "ORDER BY rr.id DESC LIMIT 1", (pid,)).fetchone()
        test_evidence = sub["evidence"] if sub else ctx
        tech_id = sub["tech_id"] if sub else None
    result = conflict.trigger_review_test(pid, tid, version, wid, evidence=test_evidence)
    # 路线 05（F9）：证据带执行编号 + 触发时间 + 被测交付物 hash——同一份
    # 被测证据重跑两次也不再字节相同，去重检查不再误杀第二次测试。
    # stamp 由系统生成（不是模型文本），不削弱去重检查对模型草稿的效力。
    evidence = ("n8n 自动化测试已触发：工作流 %s，执行编号 %s，触发时间 %s，被测交付物 %s\n"
                "执行状态 %s\n判定：%s\n%s" % (
        wid, result.get("run_no") or "（无）", result.get("triggered_at") or "（无）",
        result.get("evidence_sha") or "（无）",
        result.get("status"), result.get("verdict", "unknown"), (result.get("detail") or "")[:1000]))
    with db() as c:
        # Content binding: this row's evidence_sha is the sha of the
        # report text the quality task is about to submit, so the final
        # gate can prove the test ran against exactly this submission.
        # (review_tests has no triggered_at column in the current
        # schema; the trigger time lives in the evidence text.)
        c.execute("INSERT INTO review_tests(project_id,task_id,version,workflow_id,status,verdict,attempts,last_error,evidence_sha,run_no) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (pid, tid, version, wid, result["status"], result.get("verdict") or "",
                   result.get("attempts", 0),
                   "" if result["status"] == "success" else (result.get("detail") or "")[:500],
                   hashlib.sha256(evidence.encode("utf-8")).hexdigest()[:12] if result["status"] == "success" else (result.get("evidence_sha") or ""),
                   result.get("run_no") or ""))
        # The run also tested the tech deliverable: record the same run
        # under the tech task (its current version), so the tech task's
        # final gate can find it on a rework round. Its evidence_sha is
        # the sha of the tested tech evidence.
        if tech_id and tech_id != tid:
            tech_ver = conflict.current_version(c, tech_id)
            c.execute("INSERT INTO review_tests(project_id,task_id,version,workflow_id,status,verdict,attempts,last_error,evidence_sha,run_no) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (pid, tech_id, tech_ver, wid, result["status"], result.get("verdict") or "",
                       result.get("attempts", 0),
                       "" if result["status"] == "success" else (result.get("detail") or "")[:500],
                       result.get("evidence_sha") or "", result.get("run_no") or ""))
    if result.get("status") == "error":
        raise RuntimeError("n8n 测试触发失败：%s" % (result.get("detail") or "未知错误"))
    if result.get("status") == "denied":
        # 统一门禁：审核测试也被门禁拒绝（预算耗尽/未关联/紧急停止等），
        # 任务诚实 blocked，不谎称测试通过。
        raise RuntimeError("n8n 测试被门禁拒绝：%s" % (result.get("detail") or ""))
    if result.get("status") == "not_configured":
        raise RuntimeError("n8n 未接入：%s" % (result.get("detail") or ""))
    verdict = result.get("verdict", "unknown")
    return evidence, "n8n 自动化测试已触发，判定：%s" % verdict


# --- 路线 07：四个新执行器（maf / pytest / riskcheck / smoke） ---
# 接口与现有三个执行器同形：返回 (evidence, used, detail)；used=0 表示
# 零 Token；异常 → 驱动记“执行失败”，按 MAX_EXEC_ATTEMPTS=3 重试。
# 驱动循环不改，只加路由分支（见 _run_dispatch_inner）。
_MAF_ROLE_INSTRUCTIONS = {
    "analyst": "你是分析员：直接写文档正文：把结论、答案、证据来源写进文档的各节；不要写“应包含什么”的规格说明；只回答当前问题。",
    "reviewer": "你是复核员：检查分析是否完整、是否有编造，指出问题并给出修正结论；只引用你见过的文件，没有见过的文件不要写出路径；只回答当前问题。你没有 shell、不能自己跑 grep，不得声称已执行 grep、不得编造 grep 输出；核对以正文里的驱动执行结果为准（按需读取结果块、回填处的读取原文），逐项核对回填内容与读取结果是否一致、行号与 md5 是否与结果原文相符；不得只复述分析员的自查结论。先给结论（通过/不通过），再逐项列出问题与修正结论。",
    "writer": "你是写手：写用户看得懂的变更说明与面板文案，语言简洁准确，只回答当前问题。",
    "planner": "你是计划员：写发布计划（部署步骤、验证项、回滚点），回滚点必须是真实存在的，只回答当前问题。",
    "verifier": "你是核对员：独立核对发布计划里的验证项是否可执行、回滚点是否真实存在。判占位符只看命令块里有没有待填记号：尖括号 <...>、shell 变量 $VAR / ${VAR}、中文词如“实际备份路径”“待填”“待补充”、未赋值的变量名（如 BKP）。出现任一记号即判该命令不可执行；不接受“仅作文字指代、执行时替换”的辩护。回滚点只认事实块里列出的备份点与文件清单；命令里写了清单外的文件即判编造。指出问题，只回答当前问题。",
}
_MAF_MODE_ROLES = {
    "sequential": ("analyst", "reviewer"),
    "handoff": ("analyst", "reviewer"),
    "group_chat": ("writer", "reviewer"),
    "concurrent": ("planner", "verifier"),
    # plan：顺序执行 + planner/verifier 角色（T8 发布计划先写后核）。
    # concurrent 是并行执行，verifier 看不到 planner 的计划——run 4 三次
    # 部门驳回全是 verifier 称“未看到发布计划正文”。plan 用 SequentialBuilder，
    # verifier 在 planner 之后运行，能看到计划全文再核对。
    "plan": ("planner", "verifier"),
}


# R-6: risk-check tasks must output a checklist with per-item
# conclusions — discussion text is not a deliverable. Appended to
# the MAF prompt for risk-dept tasks titled 风险检查 (resume run T6
# produced discussion text, no checklist, and the reviewer could
# not verify anything).
_RISK_CHECKLIST_NOTE = ("\n\n产出要求（风险检查）：输出必须是检查清单，逐项给结论——"
                        "① 源码是否已读（写明读了哪些文件、改动位置）；"
                        "② 测试记录（pytest / n8n 记录与结论）；"
                        "③ 发布授权（是否可发布，依据是什么）。"
                        "讨论文本不算交付；没有逐项结论的输出视为未完成。")

# V52: T1 任务（需求与验收标准）强制产出文档正文——规格说明式文本不算
# 交付（run 34 定位：角色指令“先拆解任务，给出结构化分析”使分析员
# 25 次把文档写成规格说明；本备注仿照 _RISK_CHECKLIST_NOTE 的模式）。
_T1_DOC_NOTE = ("\n\n产出要求（T1 文档）：输出必须是文档正文本身，把结论、答案、"
                "证据来源写进文档的各节；只列“应包含什么”的规格说明式文本"
                "不算交付。每条结论须带证据来源，或明确标注尚未验证；"
                "绝不编造来源路径，没有见过的文件不要写出路径。")


def _maf_agent_specs(c, dept, assignee_pos, assignee_model, mode):
    """(agents, manager) for one MAF task. agents: [{name, model,
    instructions, position}]. First agent = the task assignee; second =
    the first other position in the same dept with a DIFFERENT model;
    manager (group_chat only) = the dept director's model. Raises
    RuntimeError when no usable reviewer/manager exists — the task is
    then blocked honestly, never run with a placeholder model."""
    if mode not in _MAF_MODE_ROLES:
        raise ValueError("未知 MAF 模式：%s" % mode)
    try:
        gateway.resolve_model(assignee_model)
    except Exception as e:
        raise RuntimeError("任务执行人模型 %s 不在融合目录里：%s" % (assignee_model, e))
    roles = _MAF_MODE_ROLES[mode]
    agents = [{"name": roles[0], "model": assignee_model,
               "instructions": _MAF_ROLE_INSTRUCTIONS[roles[0]], "position": assignee_pos}]
    reviewer = None
    for pos in supervisors_of(dept) + [director_of(dept)]:
        if pos == assignee_pos:
            continue
        for m in conflict.resolve_position_models(c, dept, pos):
            if m and m != assignee_model:
                reviewer = {"name": roles[1], "model": m,
                            "instructions": _MAF_ROLE_INSTRUCTIONS[roles[1]], "position": pos}
                break
        if reviewer:
            break
    if reviewer is None:
        raise RuntimeError("同部门无可用复核人（与 %s 模型不同）：任务诚实 blocked" % assignee_pos)
    agents.append(reviewer)
    manager = None
    if mode == "group_chat":
        dm = conflict.resolve_position_models(c, dept, director_of(dept))
        if not dm or not dm[0]:
            raise RuntimeError("部门总监 %s 无绑定模型，无法担任 group_chat manager" % director_of(dept))
        manager = {"name": "manager", "model": dm[0],
                   "instructions": maf.DEFAULT_MANAGER["instructions"]}
    return agents, manager


def _maf_excerpt_safe(evidence):
    """Guard: model-text excerpts in MAF evidence must not trip the
    program check '测试输出真实' — a phrase like '测试失败时回滚'
    inside a quoted excerpt would read as a failed-test claim and
    block the submit. If the assembled evidence fails that one check,
    the caller rebuilds it without excerpts (char counts only; the
    full text stays in the evidence files)."""
    ok, _detail = review._test_output_honest(evidence)
    return ok


_TEST_RESULT_FAIL_RE = re.compile(
    r"测试(失败|未通过|不通过)|测试结果[：:]\s*(失败|未通过|不通过)"
    r"|\bfailed\b|\bfail\b|(?<!\d)0\s*passed", re.I)


def _mask_test_result_words(text):
    """Neutralize test-result fail words QUOTED inside a document body
    (N-3): the program check _test_output_honest reads the EVIDENCE
    text, and a requirements doc that merely mentions '测试未通过时…'
    as content would trip it and force the whole body out of the
    evidence. Only the quoted wording in the evidence copy is masked
    (marked as such); the deliverable file itself is untouched."""
    return _TEST_RESULT_FAIL_RE.sub("测试结果（表述已脱敏）", text or "")


# --- F-RUN-2：MAF 证据摘录按句断句 ---
# run 1 的 T1/T6 证据都在 800 字处被硬切，半句收尾（“672 字处断在句中”）。
# 宁可少摘一句，不许半句：先在 200 字内找句末标点，再找分句标点，都没有
# 就整句不要（全文在文件里）；多点拼接按整句累加，超限就整点丢掉。
_SENT_END = ("。", "！", "？", "!", "?", "\n")
_CLAUSE_END = ("，", "、", "；", ";", "：", ":")


def _sentence_excerpt(text, limit=200):
    """Excerpt at a sentence (else clause) boundary (F-RUN-2). Never
    half a sentence: prefer a sentence terminator inside the limit,
    else a clause terminator; with no terminator at all the point is
    dropped (the full text stays in the evidence file)."""
    t = (text or "").strip().replace("\n", " ")
    if len(t) <= limit:
        return t
    head = t[:limit]
    for ends in (_SENT_END, _CLAUSE_END):
        cut = max(head.rfind(e) for e in ends)
        if cut >= 2:
            return head[:cut + 1]
    return ""


def _join_points(points, cap=800):
    """Join excerpt points whole (F-RUN-2): add points while the total
    stays within cap; drop the rest rather than cutting one mid-sentence."""
    out = []
    total = 0
    for p in points:
        add = len(p) + (1 if out else 0)
        if total + add > cap:
            break
        out.append(p)
        total += add
    return "；".join(out)


# --- N-4：group_chat 跨 agent 一致性检查 ---
# 再跑 T3 的教训：manager 与 writer 对默认值实现、达限记录的描述
# 互相矛盾，还残留笔误 handicap_stop_reason；评审链按设计拦下了，
# 但管线本可以在交付前用程序检查发现它。检查的是可判定的口径，
# 不是语义：handoff_path 取值、max_rounds 默认值、*_stop_reason
# 标识名、达限记录口径（记录长度 vs 记录停止原因）。检查只 flag，
# 判不判仍由评审员定（不一致写进证据，下一轮反馈带回去）。
_HP_KNOWN_VALUES = ("max_rounds", "model_tool", "no_handoff", "program_fallback")


def _group_chat_consistency(outputs):
    """Check group_chat agents' outputs for contradictions.
    Returns (ok, note)."""
    texts = [(o.get("agent") or "", o.get("text") or "") for o in (outputs or [])]
    issues = []
    # 1. handoff_path 取值：同一句里 handoff_path 后 30 字内出现的
    # 已知取值；两个以上不同取值 = 口径不一致。
    _hp_re = re.compile(r"(?:handoff_path|移交路径)[^。\n]{0,30}?(" + "|".join(_HP_KNOWN_VALUES) + r")")
    _vals = {}
    for an, t in texts:
        for v in _hp_re.findall(t):
            _vals.setdefault(v, set()).add(an or "?")
    if len(_vals) > 1:
        issues.append("handoff_path 取值不一致：%s" % "、".join(sorted(_vals)))
    # 2. max_rounds 默认值：只认“默认值”的写法（常量定义、or 缺省、
    # “默认 N 轮”），显式传值的写法不算（那是例子，不是默认值）。
    _def_res = [
        re.compile(r"HANDOFF_MAX_ROUNDS\s*=\s*(\d+)"),
        re.compile(r"max_rounds\s+or\s+(\d+)"),
        re.compile(r"默认\D{0,8}?(\d+)\s*轮"),
    ]
    _nums = {}
    for an, t in texts:
        for rx in _def_res:
            for n in rx.findall(t):
                _nums.setdefault(n, set()).add(an or "?")
    if len(_nums) > 1:
        issues.append("默认值不一致：%s" % "、".join(sorted(_nums, key=int)))
    # 3. *_stop_reason 标识名必须只有一个规范名（笔误会多出一个）。
    _sr_re = re.compile(r"\b([A-Za-z_]*stop_reason)\b")
    _srs = set()
    for _an, t in texts:
        _srs.update(_sr_re.findall(t))
    if len(_srs) > 1:
        issues.append("停止原因标识名不一致：%s" % "、".join(sorted(_srs)))
    # 4. 达限记录口径：一方称记录长度，另一方称记录停止原因。
    _len_agents = {an for an, t in texts if "记录长度" in t}
    _reason_agents = {an for an, t in texts if "记录停止原因" in t}
    if _len_agents and _reason_agents and _len_agents != _reason_agents:
        issues.append("达限记录口径冲突：%s 称记录长度，%s 称记录停止原因"
                      % ("、".join(sorted(_len_agents)), "、".join(sorted(_reason_agents))))
    if issues:
        return False, "一致性检查：发现 %d 处不一致：%s（请 manager 终稿统一口径）" % (
            len(issues), "；".join(issues))
    return True, "一致性检查：通过（关键术语/常量/默认值一致）"


# V81: reasoning-starvation fix (run 97). The 8192 output cap counts
# TOTAL completion tokens -- reasoning + text. The T1 analyst
# (claude-sonnet-5) spent 10,412 of 16,384 on reasoning and landed
# only 6,465 chars (r1); at cap 8192 the r3 analyst spent 7,573 of
# 8,192 (92.4%) and landed 737 chars. A complete T1 doc is 10,874
# chars (run 96 r2 repaired draft); at the worst observed aggregate
# yield (0.39 chars/completion-token) it needs ~27,900 completion
# tokens, and reasoning+text needs 10,412 + ~10,000 text tokens.
# 32768 satisfies both; 16384 satisfies neither (it bought exactly
# the 6,465 chars r1 landed). Plan keeps 8192 (different shape, out
# of scope); other modes keep 4096. Test: test_v81_reasoning_fix.py.
_MAF_SEQUENTIAL_MAX_TOKENS = 32768
# v95 item 1: the cap is still shared reasoning+text, but the analyst's
# thinking is now bounded at "low" inside maf.run_mode (see
# maf._MAF_ANALYST_REASONING_EFFORT) -- raising the cap alone does not
# help (run 100 resume-7 r2: the 65,536 retry timed out at 600 s).

# V91 (run 100 resume-5 step 1349): wall-clock budget for one
# continuation call (gateway.ask -> fused.call_model). 600s matches
# the MAF line (v87) and covers a full 32,768-token continuation at
# the measured ~86 tok/s; the fused default is 180s, which allows at
# most ~15,500 output tokens and deterministically timed out the
# step-1349 continuation 4 times in a row.
_MAF_CONTINUATION_TIMEOUT_S = 600


def _maf_max_tokens(mode):
    """Output budget for one MAF workflow call. Plan tasks need more than
    the 4096 default: the plan (deploy steps + verification + rollback
    with full commands) exceeds it — run 9 attempt 10's planner hit
    completion 4097 and was cut mid-sentence at the health check, which
    the quality review then failed as truncated. Other modes keep 4096.
    NOTE: the caller strips the "maf:" prefix before calling maf_execute
    (maf_mode = mode[4:]), so the value arriving here is "plan", not
    "maf:plan" — run 9 attempt 13 proved it: the planner still hit
    completion 4096 exactly, the plan file ending mid-sentence at the old
    backup point, and the quality review failed it as truncated. Accept
    both spellings so the raise cannot silently miss again.
    V47: sequential gets 8192 too — run 2's T1 analyst hit completion
    4096 exactly twice (finish_reason=length), the doc cut mid-sentence
    at item 5, and the review correctly failed it as incomplete both
    times. The same failure mode, the same fix.
    V81: sequential gets 32768 — see _MAF_SEQUENTIAL_MAX_TOKENS above
    (run 97: the 8192 cap is eaten by reasoning before any document
    is written)."""
    if mode in ("sequential", "maf:sequential"):
        return _MAF_SEQUENTIAL_MAX_TOKENS
    return 8192 if mode in ("plan", "maf:plan") else 4096


class _TruncatedOutputError(RuntimeError):
    """A MAF agent output hit the output-token cap (completion_tokens ==
    the cap — the finish_reason=length equivalent, since maf.run_mode
    does not surface finish_reason in its outputs). Carries .used (the
    settled MAF tokens, R-2 accounting). The driver feeds the message
    to the next attempt as the precise failure reason (continue from
    the breakpoint, do not rewrite from scratch) — it must NOT burn a
    review cycle on a truncated doc, and must NOT submit truncated
    text as a complete deliverable (run 2: T1's doc cut at item 5 was
    submitted twice and failed review twice)."""
    def __init__(self, message, used=0):
        super().__init__(message)
        self.used = int(used or 0)


def _maf_truncated_outputs(res, cap):
    """[(agent, text, completion_tokens)] for NAMED outputs whose
    completion hit the output cap — i.e. the model was cut mid-text.
    Pure function, no model call. Detection is completion_tokens >=
    cap: run 2's T1 analyst completed exactly 4096 with cap 4096
    (finish_reason=length in the ledger). An output with no usage
    record is never flagged (no false positive on missing data)."""
    out = []
    for o in res.get("outputs") or []:
        an = o.get("agent") or ""
        if not an:
            continue
        # V53: an empty output is not "cut mid-text" — it is an empty
        # reply. Flagging it as truncated sends an empty draft to
        # continuation (run 35: the continuation model could only
        # reply "paste the draft"). Empty outputs are handled by the
        # empty-reply path in maf_execute instead.
        if not (o.get("text") or "").strip():
            continue
        u = o.get("usage") or {}
        ct = u.get("completion_tokens")
        if isinstance(ct, int) and ct >= cap:
            out.append((an, o.get("text") or "", ct))
    return out


_T1_ITEM_RE = re.compile(r"(?m)^\s*([1-9])\s*[.．、]\s*(.*)$")


class _T1ContentMissingError(RuntimeError):
    """A T1 requirements doc is missing content it itself promises
    (V49 check 1). Carries .used (the settled MAF tokens, R-2
    accounting) - the driver feeds the message to the next attempt as
    the precise failure reason, like _TruncatedOutputError. The doc is
    refused BEFORE submission, so no review cycle is burned on a doc
    that only lists requirements instead of containing the content.
    V64: also carries .body (the deliverable text that failed check 1)
    so the driver can tell a repeated material-missing blocking report
    (§13) apart from an ordinary incomplete draft and enforce
    'report a block only once' instead of re-running the same block."""
    def __init__(self, message, used=0, body=""):
        super().__init__(message)
        self.used = int(used or 0)
        self.body = body or ""


class _MAFReviewerRejectError(RuntimeError):
    """A MAF reviewer explicitly rejected the round's deliverable
    (V64 reviewer gate, OFF by default — see
    _MAF_REVIEWER_GATE_ENABLED). Carries .used (the settled MAF
    tokens, R-2 accounting) so the driver accounts the round and
    feeds the reviewer's diagnosis to the next attempt as the precise
    failure reason, like _T1ContentMissingError. Raised in
    maf_execute AFTER check 1 passes, so a doc that fails check 1
    still fails on check 1, not on the gate; the rejected draft never
    reaches dept review, it is retried directly."""
    def __init__(self, message, used=0):
        super().__init__(message)
        self.used = int(used or 0)


_T1_REQUIREMENT_WORDS = ("必须", "须写", "须包含", "要求", "应当", "应该",
                         "待填写", "待补", "待补充", "需进一步", "占位",
                         "三选一", "必填", "应写", "应包含", "应有",
                         "应列出", "应给出")


# V50: lines that mention a root cause but are NOT a conclusion
# sentence - three live-proven fooling variants:
# run 18: checklist question ("根因是否为完整陈述句…")
# run 19: conditional ("若判断根因在于指令措辞本身…")
# run 20: quoted requirement ("原句：'结论：根因 = …'须整句保留")
_T1_NON_CONCLUSION_WORDS = ("是否", "吗", "?", "？", "若", "如果", "假如",
                             "原句", "须整句保留")


def _t1_has_signature(t):
    """True when the doc writes out a function signature as content:
    a `def <name>(` line, a call signature with a return arrow, or a
    call signature with type-annotated parameters."""
    if re.search(r"(?m)^\s*def\s+\w+\s*\(", t):
        return True
    if re.search(r"(?m)^\s*\w+\s*\([^)\n]*\)\s*->", t):
        return True
    if re.search(r"(?m)^\s*\w+\s*\([^)\n]*:\s*[^)\n]+\)", t):
        return True
    return False


# V89: a TC segment that defers its own verbatim content to T2 is a
# placeholder, not a listed test case (resume-4 r3 §7: the historical
# TC1–TC5 segment says its verbatim content is "尚未验证，留待 T2" yet
# counted as a listed case under the old rule, supplying one of the
# three counted items while the real TC body in §1–§5 is prose with no
# assertion lists). The markers are the doc's own deferral words for
# its OWN content -- "T2 须按本文档执行" (T2 executing the doc) is NOT
# a deferral and is deliberately absent from this list.
_T1_TC_DEFER_MARKERS = ("待 T2", "待T2", "留待 T2", "留待T2", "尚未验证",
                        "待补全", "T2 实测补全", "T2 补齐")

_T1_ASSERT_LIST_RE = re.compile(r"\[[\"'][^\n]*?[\"']\]")


def _t1_tc_segments(t):
    """Split a doc into per-TC segments for the (a) count, without
    splitting on a TC label that occurs INSIDE a bracketed assertion
    list (V89: resume-4 r3 §0.2 TC3-2b's own assertion quotes
    "同时与 TC3-2a 下半段相同" -- the old naive split cut the segment
    mid-assertion, stranding its "原始指令引用" line in the next
    segment, so TC3-2b never counted although its verbatim assertion
    is present). Segments are the same as re.split(r"(?=TC\\d)", t)
    except labels inside ["..."] / ['...'] lists do not split.
    Pure, no model call."""
    spans = [(m.start(), m.end()) for m in _T1_ASSERT_LIST_RE.finditer(t or "")]
    parts = []
    last = 0
    for m in re.finditer(r"TC\d", t or ""):
        if any(s <= m.start() < e for s, e in spans):
            continue
        parts.append(t[last:m.start()])
        last = m.start()
    parts.append(t[last:])
    return [p for p in parts if p.startswith("TC")]


def _t1_listed_tcs(t):
    """Count listed test cases (>=3 required). Three formats count
    (V53: the old TC-table format is not the only honest one):
    (a) old TC table: a TC segment carrying BOTH a bracketed
        assertion list and an instruction reference (a quoted
        excerpt, or the words original-instruction /
        original-task-book);
    (b) input->expected case table: a markdown table whose header
        names both an input column (输入） and an expected column
        （预期/期望）; each data row with non-empty input and
        expected cells is one case.
    (c) boundary-case table (V57): a markdown table whose header
        names an input column (输入） and BOTH a pre-fix
        classification column （修复前） and a post-fix
        classification column （修复后）; each data row with all
        three cells non-empty is one case. This is the form the
        live classifier instruction requires ("边界用例表"); each
        row asserts input -> expected classification after the fix
        (plus the pre-fix value documenting the bug), so it is a
        test-case list in substance, not a vague claim. A hedged
        cell value still counts: (b) is a FORM gate, correctness
        is the reviewer's job (same as the input->expected rows
        that already count).
    A TC label alone is a field, not a listed test case. V89: a
    segment that defers its own verbatim content to T2 (see
    _T1_TC_DEFER_MARKERS) is a placeholder and does not count; and
    the (a) segments come from _t1_tc_segments, which does not split
    on TC labels inside a bracketed assertion list. Returns
    the largest of the three counts (one case is never counted twice)."""
    count = 0
    for seg in _t1_tc_segments(t):
        if any(mk in seg for mk in _T1_TC_DEFER_MARKERS):
            continue
        has_list = bool(re.search(r"\[\s*[\"']", seg))
        has_ref = bool(re.search(r"原始指令|原始任务书|\"[^\"]{4,}\"", seg))
        if has_list and has_ref:
            count += 1
    lines = (t or "").splitlines()
    cases = 0
    boundary = 0
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            _has_in = any("输入" in c for c in cells)
            _has_exp = any(("预期" in c or "期望" in c) for c in cells)
            _has_before = any("修复前" in c for c in cells)
            _has_after = any("修复后" in c for c in cells)
            if (_has_in and _has_exp) or (_has_in and _has_before and _has_after):
                # a real table header is followed by a separator row;
                # a data row of a description table that merely
                # mentions 输入/预期 is not a header (run 34 analyst
                # doc: its §4 description row counted 1 phantom case).
                if i + 1 >= len(lines) or "---" not in lines[i + 1] or not lines[i + 1].strip().startswith("|"):
                    i += 1
                    continue
                _is_boundary = _has_in and _has_before and _has_after
                _idx_in = next((k for k, c in enumerate(cells) if "输入" in c), -1)
                _idx_before = next((k for k, c in enumerate(cells) if "修复前" in c), -1)
                _idx_after = next((k for k, c in enumerate(cells) if "修复后" in c), -1)
                j = i + 2
                while j < len(lines):
                    s2 = lines[j].strip()
                    if not s2.startswith("|"):
                        break
                    if "---" in s2:
                        j += 1
                        continue
                    cells2 = [c.strip() for c in s2.strip("|").split("|")]
                    if _is_boundary:
                        if (0 <= _idx_in < len(cells2) and cells2[_idx_in]
                                and 0 <= _idx_before < len(cells2) and cells2[_idx_before]
                                and 0 <= _idx_after < len(cells2) and cells2[_idx_after]):
                            boundary += 1
                    elif len([c for c in cells2 if c]) >= 2:
                        cases += 1
                    j += 1
                i = j
                continue
        i += 1
    return max(count, cases, boundary)


def _t1_has_root_cause(t):
    """True when the doc states a root-cause conclusion as content: a
    line with root-cause + = / is / lies-in / stems-from + substantive
    content. A line that only REQUIRES a root-cause conclusion
    (must / required / shall ...) does not count. V50: a line that
    merely ASKS about, CONDITIONS on, or QUOTES the conclusion does
    not count either - only a declarative conclusion sentence counts
    (run 18 checklist question, run 19 conditional, run 20 quoted
    requirement all fooled the V49 regex)."""
    for ln in (t or "").splitlines():
        if "根因" not in ln:
            continue
        m = re.search(r"根因\s*(?:=|是|在于|源于)\s*(.+)", ln)
        if not m:
            continue
        content = m.group(1).strip().strip("*").strip()
        if len(content) < 10:
            continue
        if any(w in ln for w in _T1_REQUIREMENT_WORDS):
            continue
        if any(w in ln for w in _T1_NON_CONCLUSION_WORDS):
            continue
        if ln.strip().startswith("- [ ]") or ln.strip().startswith("[ ]"):
            continue
        if content.startswith("否"):
            continue
        return True
    return _t1_root_cause_section(t)


def _t1_root_cause_section(t):
    """V53: second path for (c). A section headed with 根因 counts
    when it carries >=2 substantive declarative conclusion
    sentences. A sentence counts when it is >=30 chars, carries no
    requirement word, no non-conclusion word, is not a checklist
    item / table row / quote, and does not end with a colon (an
    introduction, not a conclusion). The old 根因是 phrasing still
    counts via _t1_has_root_cause's first path; this path only
    accepts substantive conclusions written in the task template's
    own form (逐条根因结论， not '根因是' phrasing)."""
    lines = (t or "").splitlines()
    in_section = False
    buf = []
    for ln in lines:
        if re.match(r"^#{1,6}\s", ln):
            in_section = bool("根因" in ln)
            continue
        if in_section:
            buf.append(ln)
    text = "\n".join(buf)
    n = 0
    for sent in re.split(r"[。！？\n]", text):
        s = sent.strip()
        if len(s) < 30:
            continue
        if s.startswith("|") or s.startswith(">"):
            continue
        if s.startswith("- [ ]") or s.startswith("[ ]"):
            continue
        if s.endswith("：") or s.endswith(":"):
            continue
        if any(w in s for w in _T1_REQUIREMENT_WORDS):
            continue
        if any(w in s for w in _T1_NON_CONCLUSION_WORDS):
            continue
        n += 1
    return n >= 2


def _t1_appendix_records(t):
    """Count filled-in records in a records section. Two forms count
    (a row is counted once even when both forms match the same table):
    (a) strict (V49): a markdown heading containing appendix /
        self-proof, followed by table data rows (after the separator
        row) with >=3 non-empty cells;
    (b) relaxed (V50): any table whose header names a check-record
        column (核对结果 / 核对人 / 日期) with >=3 data rows after it
        (a separator row, if present, is skipped) - V50's block four
        has no heading and no separator row, yet its three rows are
        real filled-in records. A spec table (run 19 section 1.1:
        header 代码块/来源/要求) names no record column and counts 0.
        A field that only names the appendix is not a record."""
    lines = (t or "").splitlines()
    seen = set()
    # (a) strict: section-scoped (V49 behaviour, unchanged).
    in_section = False
    seen_sep = False
    for i, ln in enumerate(lines):
        if re.match(r"^#{1,6}\s", ln):
            in_section = bool(re.search(r"附录|自证", ln))
            seen_sep = False
            continue
        if not in_section:
            continue
        s = ln.strip()
        if s.startswith("|") and "---" in s:
            seen_sep = True
            continue
        if s.startswith("|") and seen_sep:
            cells = [c.strip() for c in s.strip("|").split("|")]
            if len([c for c in cells if c]) >= 3:
                seen.add(i)
    # (b) relaxed: any table whose header names a record column. The
    # header must start a table block (previous line is not a table
    # row) so a mid-table data row mentioning a record column is
    # never mistaken for a header.
    for i, ln in enumerate(lines):
        s = ln.strip()
        if not s.startswith("|"):
            continue
        if i > 0 and lines[i - 1].strip().startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len([c for c in cells if c]) < 3:
            continue
        if not any(w in " ".join(cells) for w in ("核对结果", "核对人", "日期")):
            continue
        for j in range(i + 1, len(lines)):
            s2 = lines[j].strip()
            if not s2.startswith("|"):
                break
            if "---" in s2:
                continue
            cells2 = [c.strip() for c in s2.strip("|").split("|")]
            if len([c for c in cells2 if c]) >= 3:
                seen.add(j)
    return len(seen)


_T1_SIG_RE = re.compile(r"签名|函数名")
_T1_RC_RE = re.compile(r"根因结论|根因说明|根因分析")

# V91: (b)/(d) promise-test triggers — same vocabulary as the old
# bare-mention triggers, but bare "TC" (not only "TC+digit": real
# docs head their lists "验收标准（TC 列表）") and bare "附录"
# (real headings write "附录 A" with a space). The promise FORM
# (_t1_promised) does the narrowing, not the vocabulary.
_T1_TC_RE = re.compile(r"TC|测试用例")
_T1_APP_RE = re.compile(r"附录|自证")
_T1_PRESENTATION_WORDS = ("如下", "见下", "如下所示", "见下表", "如下表", "附后")


def _t1_promises_line(ln, trigger_re):
    """V56: does ONE line promise the item named by trigger_re? A doc
    promises content only when it declares its OWN section/content
    will contain it:
    (H) a markdown heading naming the item;
    (S) a section label: the line opens with §N and names the item
        as that section's title/content right after the marker;
    (C) a checklist item about the doc's own §N section;
    (P) an explicit presentation claim (...如下 / 见下 ...).
    A prose mention is NOT a promise: an evidence description
    (run 36 round 3: '代码位置与函数名' inside a table cell), a
    proposed rule's content (run 36 round 1: '根因分析' inside a
    manager-duty rule), or a concept discussion never triggers.
    A section-map table row alone is not a promise either: a data
    row that merely mentions the word is not a declaration that the
    section contains the item (deliberately narrower than a
    first-cell-§N table test - run 36 round 3's evidence row proves
    a §-table row can mention a function name as evidence)."""
    s = (ln or "").strip()
    if not trigger_re.search(s):
        return False
    if re.match(r"#{1,6}\s", s):
        return True
    if any(w in s for w in _T1_PRESENTATION_WORDS):
        return True
    if re.match(r"-\s*\[\s*\]", s) or s.startswith("[ ]"):
        return "§" in s
    s2 = re.sub(r"^(?:[-*+]\s+|\d+[.．、]\s+)", "", s).lstrip("*").lstrip()
    m = re.match(r"§\d+", s2)
    if m and trigger_re.search(s2[m.end():m.end() + 12]):
        return True
    return False


def _t1_promised(t, trigger_re):
    """V56: True when any line of the doc promises the item."""
    return any(_t1_promises_line(ln, trigger_re) for ln in (t or "").splitlines())


def _t1_content_presence(text):
    """Program check for a T1 requirements doc (V49 check 1): the
    content the doc itself promises must be present AS CONTENT, not
    merely as a field name / requirement / layout entry. Returns
    (ok, missing); missing names the promised-but-absent items.
    Generic by design: each item is required only when the doc itself
    promises it - a doc that never promises an item is never failed
    for it. The promise triggers are deliberately narrow (a passing
    mention of a word is not a promise: run 3's draft 3 mentions
    'root-cause' once as a deliverable category and 'function' in
    'patch a non-existent function', yet contains real analysis and
    must not be blocked; V56: run 36 round 3's full audit report was
    blocked by one incidental '函数名' in an evidence cell, and run
    36 round 1's by '根因分析' inside a proposed rule's content -
    the word trigger was the bug, the promise test is the fix):
    (a) function signature - promised ONLY when the doc declares its
        own section/content will contain one (V56: heading / section
        label / checklist about its own §N section / explicit 如下
        claim); a passing mention is not a promise;
    (b) TC assertions (>=3 listed) - promised ONLY when the doc
        declares its own section/content will contain one (V91: same
        four promise forms as (a)/(c) via _t1_promised — a heading
        like '验收标准（TC 列表）', a §N label, a checklist about its
        own §N section, or an explicit 如下 claim); a passing mention
        of 'TC'/'测试用例' in prose, a table, or a restatement is not
        a promise (run 73 / run 100 r1: 14 mentions, 1 listed TC —
        the mention was the bug, the promise test is the fix); a
        boundary-case table (input + pre-fix + post-fix
        classification, V57) counts as listed cases;
    (c) section-1 root-cause conclusion - promised ONLY when the doc
        declares its own section/content will contain one (V56, same
        four promise forms as (a)); a passing mention is not a
        promise;
    (d) Appendix A records (>=3 filled-in) - promised ONLY when the
        doc declares its own section/content will contain them (V91:
        same four promise forms — a heading like '附录 A', a §N label
        such as '§8 附录A', a checklist, or an explicit 如下 claim);
        a passing mention of '附录A'/'自证' in prose or a restatement
        is not a promise.
    Pure regex, no model call."""
    t = text or ""
    missing = []
    triggered = False
    if _t1_promised(t, _T1_SIG_RE):
        triggered = True
        if not _t1_has_signature(t):
            missing.append("无函数签名块")
    if _t1_promised(t, _T1_TC_RE):
        triggered = True
        if _t1_listed_tcs(t) < 3:
            missing.append("无 TC assertions 列表")
    if _t1_promised(t, _T1_RC_RE):
        triggered = True
        if not _t1_has_root_cause(t):
            missing.append("无§1根因结论")
    if _t1_promised(t, _T1_APP_RE):
        triggered = True
        if _t1_appendix_records(t) < 3:
            missing.append("无附录A记录")
    if not triggered and not re.search(r"(?m)^#{1,6}\s|§\d", t):
        # V53: a doc that promises nothing must still show document
        # structure — otherwise a content-free request passes
        # vacuously (run 35 round 2: an 800-byte "paste the draft"
        # request judged (True, []) because no trigger fired).
        # A real T1 doc always has section markers (§N / # headings).
        missing.append("无实质内容")
    return (not missing), missing


def _t1_missing_format_detail(text, missing):
    """V62: per-item FORMAT diagnosis for a check-1 rejection (run 56:
    three rounds, the same generic feedback '请逐项补齐内容（不是只
    列要求/字段），不要重写全文', the same mistake — the appendix was
    written as a numbered list, which counts 0 records, and no round
    was ever told the appendix must be a TABLE). For each missing item
    the detail states the required form AND what the doc actually has
    (measured count + detected wrong form), so the redo can fix the
    form instead of repeating it. V65: the (b)/(d) branches also state
    the TRIGGER rule (when the requirement applies at all) with the
    measured trigger count — run 73's analyst hit the TC rule blind
    because no feedback ever said mentioning “测试用例” is what
    demands ≥3 listed TCs. Pure regex, no model call."""
    t = text or ""
    parts = []
    for m in (missing or []):
        if m == "无附录A记录":
            n = _t1_appendix_records(t)
            _list_form = False
            if n == 0:
                _in_app = False
                for ln in t.splitlines():
                    s = ln.strip()
                    if re.match(r"^#{1,6}\s", s):
                        _in_app = bool(re.search(r"附录|自证", s))
                        continue
                    if _in_app and re.match(r"(\d+[.、)]|[-*+])\s+\S", s):
                        _list_form = True
                        break
            if _list_form:
                _found = "当前为编号/要点列表，计 0 条"
            elif n:
                _found = "当前仅 %d 条" % n
            else:
                _found = "当前未见附录记录"
            # V65: state the trigger too (run 73: the analyst never
            # knew mentioning 附录A/自证 is what demands ≥3 records).
            _promises = sum(1 for ln in t.splitlines()
                            if _t1_promises_line(ln, _T1_APP_RE))
            _mentions = len(re.findall(r"附录|自证", t))
            parts.append("触发规则：仅当文档以承诺形式声明将含附录 A 记录（如“附录A”标题、§N 节标、"
                         "清单或“如下”句）时才要求 ≥3 条附录记录，单纯提及“附录A”/“自证”不要求"
                         "（当前正文含承诺 %d 处、提及 %d 处）；"
                         "附录 A 须为带分隔行（|---|---|）的 Markdown 表格，表头含核对结果/核对人/日期列，"
                         "≥3 条数据行，每行 ≥3 个非空单元格；编号/要点列表不计分——%s" % (_promises, _mentions, _found))
        elif m == "无 TC assertions 列表":
            n = _t1_listed_tcs(t)
            _prose = bool(re.search(r"(?m)^.*断言\s*[:：]", t))
            if _prose and n == 0:
                _found = "当前为散文式“断言：”行，计 0 条"
            elif n:
                _found = "当前仅 %d 条" % n
            else:
                _found = "当前未见 TC 列表"
            # V65: state the trigger too (run 73 r3: the doc wrote
            # “测试用例” 4 times in an AC table, triggering a
            # requirement the analyst never saw in any feedback —
            # it hit the rule blind).
            _promises = sum(1 for ln in t.splitlines()
                            if _t1_promises_line(ln, _T1_TC_RE))
            _mentions = len(re.findall(r"TC|测试用例", t))
            parts.append("触发规则：仅当文档以承诺形式声明将含 TC 列表（标题/§N 节标/清单/“如下”句，"
                         "如“验收标准（TC 列表）”）时才要求 ≥3 条已列 TC，单纯提及“测试用例”不要求"
                         "（当前正文含承诺 %d 处、提及 %d 处）；每条 TC 须写成 [\"断言1\", ...] 列表 + "
                         "“原始指令引用：”后跟指令原文片段；或写成输入/预期两列表格，每行一案；"
                         "散文式“断言：”行不计分——%s" % (_promises, _mentions, _found))
        elif m == "无函数签名块":
            parts.append("须含代码围栏内的真实 def 行（如 ```python\\ndef _precheck(...):\\n```），不是只提函数名")
        elif m == "块一代码围栏缺失":
            # V64: run 65 的 T1 五块正文与 run 64 逐字相同，但块一围栏丢了
            # （全文含 ``` 0 处，run 64 为 2 处），三级评审均未发现。
            parts.append("块一须以 ```python 开头、``` 结尾包裹签名行（如 run 64 通过稿第 1–3 行），"
                         "其余块不另加围栏——当前全文含 ``` %d 处" % t.count("```"))
        elif m == "无§1根因结论":
            parts.append("§1 须有根因结论句（如“根因 = …”），不是只提“根因”二字")
        elif m == "无实质内容":
            parts.append("文档须有章节结构（# 标题或 §N 节标），不是只有一句话")
    return ("；格式诊断：" + "；".join(parts)) if parts else ""


_T1_REVIEWER_DIAG_RE = re.compile(r"附录|断言|格式|编造|缺失|缺少|没有|错误|不符|不符合|问题|须补|应补|未通过|不通过|驳回|范围|重写|只补")


# V91: a reviewer output counts as a review only when it carries a
# verdict. Verdict phrases are verdict-specific (a verdict label +
# pass/fail, a —— verdict, a ✅/❌ verdict cell, a bold verdict
# token, a submit/conditional phrase, or one of the established
# reject phrases) — a bare word is NOT enough: resume-5 r2's
# "对质量驳回 #606 的逐项回应" quotes quality's rejection and its
# "门禁求值顺序结论" names a section; neither is this reviewer's
# verdict, so that 392-char non-review must contribute nothing.
_T1_REVIEWER_VERDICT_RE = re.compile(
    r"(?:判定|结论)\*{0,2}\s*[:：]?\s*[\"“”'']?\s*(?:\([^)]*\)|（[^）]*）)?\s*(通过|不通过|未通过|驳回)"
    r"|——\s*\**\s*(通过|不通过|未通过|驳回)"
    r"|[✅✔]\s*(通过|不通过|未通过)"
    r"|❌\s*(不通过|未通过)"
    r"|\*\*\s*(通过|不通过|未通过|驳回)\s*\*\*"
    r"|(?:有条件通过|修正后通过|修正后可用|后可用|可以提交|准予提交|同意提交)"
    r"|(?:不得提交|不予通过|不可直接判通过|不可判通过|需改后再提交|改后再提交|不得进入下一评审环节)"
    r"|^(?:结论[:：])?(驳回|不通过|拒绝提交|退回重写|退回重做)"
    r"|^\s*\**\s*(通过|不通过|驳回|退回)\s*\**\s*$"
)


def _t1_reviewer_diag_excerpt(outputs, body_src):
    """V62: the in-round reviewer's diagnostic lines, for the next
    attempt's feedback (run 56: three correct reviewer diagnoses never
    left the workdir — check-1 rejects before any submit, so
    review_records stays 0 and _last_review_feedback has nothing to
    carry). Takes the named outputs other than the deliverable body,
    keeps only lines that read as a diagnosis (marker regex below),
    caps at 5 lines / 600 chars. A reviewer output that is itself a
    full document contributes only its diagnostic lines, never its
    head; a reviewer output identical to the body (verbatim copy, run
    58) contributes nothing. V91: an output contributes ONLY when it
    carries a verdict (see _T1_REVIEWER_VERDICT_RE) — a keyword
    match alone is not a review: resume-5 r2's 392-char continuation
    text quotes quality's rejection ("质量驳回 #606") and names a
    section ("门禁求值顺序结论") yet carries no verdict of its own,
    and r3's 160-char status line carries none either; both were
    quoted as "诊断摘录" by the old keyword rule. Returns '' when
    nothing matches. Pure, no model call.
    """
    body = (body_src or "").strip()
    lines = []
    for o in (outputs or []):
        t = (o.get("text") or "").strip()
        if not t or t == body:
            continue
        if not any(_T1_REVIEWER_VERDICT_RE.search(ln.strip().strip("*#").strip())
                   for ln in t.splitlines()):
            continue
        for ln in t.splitlines():
            s = ln.strip().strip("*#").strip()
            if len(s) < 8 or len(s) > 200:
                continue
            if _T1_REVIEWER_DIAG_RE.search(s):
                lines.append(s)
                if len(lines) >= 5 or sum(len(x) for x in lines) >= 600:
                    break
        if lines:
            break
    if not lines:
        return ""
    return "；同轮复核员诊断摘录：" + " / ".join(lines)[:600]


_BLOCKING_REPORT_MARKERS = ("未见", "缺失", "缺少", "无法采用", "无法完成", "无法输出", "未找到")


def _is_blocking_report(text):
    """V64: True when a T1 doc's §13 is a material-missing blocking
    report (run 66: r1/r2 都在 §13 报同一阻塞——“阻塞上报/阻塞原因”
    + 材料缺失标记——检查①两次以同一理由“无 TC assertions 列表”
    驳回，r2 的 21,024 token 纯浪费；v7 指令文字已写“阻塞只报一次”，
    r2 照犯）。判定只看 §13 节：含“阻塞”且含任一缺失标记（未见/
    缺失/缺少/无法采用/无法完成/无法输出/未找到）。实测校准：run 66
    r1/r2 的 §13 命中；run 51 通过稿的 §13（“待解决事项清单”，无
    “阻塞”）不命中。纯函数，不发模型调用。"""
    t = text or ""
    i = t.find("§13")
    if i < 0:
        return False
    seg = t[i:i + 3000]
    _h = re.search(r"(?m)^#{1,6}\s", seg[4:])
    if _h:
        seg = seg[:4 + _h.start()]
    if "阻塞" not in seg:
        return False
    return any(mk in seg for mk in _BLOCKING_REPORT_MARKERS)


def _t1_block1_fence_missing(text, ctx):
    """V64: 块一代码围栏是否缺失（run 65：T1 五块正文与 run 64 逐字相同，
    但块一围栏丢了——文件含 ``` 0 处，run 64 为 2 处——三级评审均未
    发现，复核员反称“仅块一加代码围栏，符合指令”。围栏进程序检查，
    不再由复核员口头断言）。只在指令明确要求块一加围栏时触发（指令
    含“围栏”且提及“块一”/“第一块”/“首块”，如 Gap④/#16 v6 指令的
    “块一为代码围栏内的签名行”；审计 v7 指令无此要求，不触发）。
    块一在场的判定：文档前 5 行内出现 ``` 开围栏且其后 30 行内有闭围
    栏（run 64 通过稿第 1、3 行即此形态）。返回缺失项文案，或 None
    （不触发 / 在场）。纯函数，不发模型调用。"""
    t = text or ""
    c = ctx or ""
    if "围栏" not in c:
        return None
    if not ("块一" in c or "第一块" in c or "首块" in c):
        return None
    lines = t.splitlines()
    _start = 0
    while _start < len(lines) and not lines[_start].strip():
        _start += 1
    for i in range(_start, min(_start + 5, len(lines))):
        if lines[i].strip().startswith("```"):
            for j in range(i + 1, min(i + 31, len(lines))):
                if lines[j].strip().startswith("```"):
                    return None
            return "块一代码围栏缺失"
    return "块一代码围栏缺失"


def check_t1_doc_consistency(assertions, instruction_text):
    assertions = list(assertions or [])
    instruction_text = instruction_text or ""
    conflicts = []
    joined = "\n".join(str(a) for a in assertions)
    lowered_joined = joined.lower()
    lowered_instruction = instruction_text.lower()

    if ("T5/T6/T7 列入执行顺序" in joined and
            "T5/T6/T7 被排除在本轮之外" in joined):
        conflicts.append("TC1: T5-T7 互斥集合冲突")

    if ("确定性标准适用于所有模式" in joined and
            "该标准仅在 sequential 模式下验证过" in joined):
        conflicts.append("TC3: 范围未限定同一模式")

    if (("作为 t2 验收清单项" in lowered_joined and "须在 t2 通过判定前完成确认" in lowered_joined) and
            "在 t2 通过后" in lowered_instruction):
        conflicts.append("TC2: T2/T6/T7 时序矛盾")

    return {"blocked": bool(conflicts), "conflicts": conflicts}


_T1_TC_ROW_RE = re.compile(r"^\|\s+TC\d+\s+\|")
# v96 item 10: the output-limit test case. Matches "TC3-2b" (also
# "TC3_2b" / "TC3-2B" / bare "3-2b" as written by analysts).
_T1_TC_LIMIT_RE = re.compile(r"(?:TC)?3[-_ ]2b", re.IGNORECASE)


# v97 item 6: a meta-narrative mention of 8192 ("不得写 8,192",
# "不写 8,192", "而非 8,192") is the analyst stating the rule, not
# asserting the value -- run 100 resume-9 r2's assertion VALUE was
# 32,768 but its list text contained "不写 8,192" and the old
# substring check flagged it. Strip meta mentions first; what
# remains is checked as a standalone number (not part of 81920 /
# 18192) so a real numeric 8192 value still flags.
_MAF_TC_META_8192_RE = re.compile(r"(不写|不得写|而非|不是|非|切勿写|不要写)\s*8,?192")
_MAF_TC_WRONG_VALUE_RE = re.compile(r"(?<!\d)8,?192(?!\d)")


def _t1_tc_limit_has_wrong_value(text):
    """v97 item 6: True when `text` carries 8192/8,192 as a numeric
    assertion value. Meta-narrative mentions of the number are
    stripped before the check, so \"断言内数字须写 32,768，不得写
    8,192\" (value 32,768, rule stated) is clean while \"断言该文档在
    8,192 上限内完整输出\" (value 8,192) still flags. Pure, no model
    call."""
    stripped = _MAF_TC_META_8192_RE.sub("", text or "")
    return bool(_MAF_TC_WRONG_VALUE_RE.search(stripped))


def _t1_tc_limit_check(doc_text):
    """Mismatches for the TC3-2b output-limit assertion (segment
    format). v96 item 10 (run 100 r1/r3): the T1 output limit is
    32,768, not 8,192, but the analyst writes 8,192 into the TC3-2b
    assertion -- and the doc carries TC3-2b as a section/bullet with
    a bracketed assertion list (format (a)), not as a markdown table
    row, so the table gate never sees it (the r3 doc has zero
    `| TC` table rows; TC3-2b lives in a `**TC3-2b 溯源**：["..."]`
    bullet). Scan each TC3-2b segment's bracketed assertion lists
    for 8192 / 8,192 as a numeric value (v97 item 6: meta-narrative
    mentions such as "不得写 8,192" are not values). Returns a list
    of mismatch strings (empty when clean). Narrow to TC3-2b's
    assertion lists on purpose: 8,192 is a legitimate number
    elsewhere. Pure, no model call."""
    _out = []
    for _seg in _t1_tc_segments(doc_text or ""):
        if not _T1_TC_LIMIT_RE.match(_seg):
            continue
        for _alist in _T1_ASSERT_LIST_RE.finditer(_seg):
            _text = _alist.group(0)
            if _t1_tc_limit_has_wrong_value(_text):
                _out.append("TC3-2b（断言内数字须写 32,768，不得写 8,192）")
                break
    return _out


def _t1_tc_table_gate(doc_text, instruction_text):
    mismatches = []
    for ln in (doc_text or "").splitlines():
        if not _T1_TC_ROW_RE.match(ln):
            continue
        parts = [p.strip() for p in ln.strip().split("|")[1:-1]]
        if len(parts) < 4:
            continue
        case_name = parts[0]
        input_cell = parts[1]
        expected_cell = parts[3]
        try:
            parsed = json.loads(input_cell)
            assertions = parsed if isinstance(parsed, list) else [input_cell]
        except Exception:
            assertions = [input_cell]
        # v96 item 10 (run 100 r1/r3, TC3-2b): the T1 output limit is
        # 32,768, not 8,192 -- the analyst keeps writing 8,192 into
        # the TC3-2b assertion verbatim. Hard-intercept here: a
        # TC3-2b assertion (or its expected cell) carrying 8192 /
        # 8,192 as a numeric value contradicts the instruction's
        # stated limit. v97 item 6: a meta-narrative mention
        # ("不得写 8,192") is the rule stated, not the value asserted,
        # and does not trip this. Narrow to TC3-2b on purpose: 8,192
        # is a legitimate number elsewhere (CODEX_OUTPUT_ALLOWANCE,
        # the v95 re-review cap), so a blanket ban would
        # false-positive.
        if _T1_TC_LIMIT_RE.search(case_name or ""):
            _limit_text = " ".join(str(a) for a in assertions) + " " + (expected_cell or "")
            if _t1_tc_limit_has_wrong_value(_limit_text):
                mismatches.append("%s（断言内数字须写 32,768，不得写 8,192）" % case_name)
                continue
        result = check_t1_doc_consistency(assertions, instruction_text)
        expected_blocked = None
        if "blocked=true" in expected_cell.lower():
            expected_blocked = True
        elif "blocked=false" in expected_cell.lower():
            expected_blocked = False
        if expected_blocked is None:
            continue
        if bool(result["blocked"]) != expected_blocked:
            mismatches.append(case_name)
    # v96 item 10: also scan the segment format (TC3-2b as a
    # section/bullet with a bracketed assertion list, not a table
    # row) -- the table loop above cannot see it.
    for _lm in _t1_tc_limit_check(doc_text):
        if _lm not in mismatches:
            mismatches.append(_lm)
    return (len(mismatches) == 0), mismatches


_REF_PATH_RE = re.compile(r"ref/([^\s`\"'\)）】（\]，。；：、,\n】]+)")


# v96 item 5: the documented format example for a ref/ citation
# ("ref/X.md（说明）", written by coordinators into instructions as
# the citation-format example). It is not a real file and not a real
# citation -- the analyst copying it verbatim used to be flagged as
# citing a nonexistent path. Exempted by exact literal match only;
# any other ref/*.md citation is still checked.
_T1_REF_EXAMPLE_PATH = "X.md"


def _t1_ref_citations(t):
    """V53: specific ref/ file paths cited in the doc. A mention is
    specific when it looks like a concrete path (has a subdirectory
    or a file extension); generic mentions (ref/ alone, ref/中…,
    ref/目录…, ref/文件名） name no file and are ignored. v96 item 5:
    the literal documented example X.md is exempted (it is the format
    example, not a citation). v97 item 7: a glob literal such as
    ref/*.md is not a concrete path either (run 100 resume-9: the
    analyst wrote the glob into its citations and the gate counted
    it as a fabricated file) -- skip any path containing `*`."""
    out = []
    for m in _REF_PATH_RE.finditer(t or ""):
        p = m.group(1).strip().strip("`").strip()
        if not p:
            continue
        if p == _T1_REF_EXAMPLE_PATH:
            continue
        if "*" in p:
            continue
        if "/" in p or re.search(r"\.\w{2,5}$", p):
            if p not in out:
                out.append(p)
    return out


def _t1_mention_line_exempt(line):
    """V84: True when one line's mention of a fabricated path is a
    denial, not a citation as evidence — the line carries a denial
    word and no evidence-assertion word. A line that both denies and
    asserts still counts as fabrication (assertion wins the tie); a
    bare mention with no denial word is NOT exempt. The lists are
    deliberately narrow: bare 引用 / 依据 / 存在 / 出现 occur in the
    real run-100 denial lines in non-assertive roles (the 引用
    governs the two real files, the 判定依据 governs the prompt
    injection, 存在 refers to the real files, 出现过 is historical),
    so they are NOT assertion words — only words that use the path
    as the source of a claimed fact count."""
    s = line or ""
    if not any(w in s for w in _T1_MENTION_DENIAL_WORDS):
        return False
    if any(w in s for w in _T1_MENTION_ASSERTION_WORDS):
        return False
    return True


# V84: denial words — the line says the path does not exist or must
# not be cited. Grounded in the real run-100 lines (r1:125, r2:25,
# r3:16/141/165); the last four are same-class generics, locked by
# synthetic tests, not observed in the fixtures.
_T1_MENTION_DENIAL_WORDS = (
    "不存在", "禁止引用", "禁止", "被禁止", "不采纳", "缺失",
    "已删除", "不再出现", "不要引用", "不得引用", "不引用", "未引用",
)

# V84: evidence-assertion words — the line uses the path as the
# source of a claimed fact (the run-99 form is a line-count claim).
# Deliberately NOT in this list: 引用 / 依据 / 存在 / 出现 / 标注 /
# 声明 (see _t1_mention_line_exempt).
_T1_MENTION_ASSERTION_WORDS = (
    "行数", "记为", "出处", "来源", "引自", "援引",
)


def _t1_citation_check(doc_text, evidence_root, instruction_text=None):
    """V53: every specific ref/ path cited must exist under
    evidence_root (the task workdir's ref/ tree). Returns
    (ok, fabricated). When evidence_root has no ref/ at all, every
    specific citation is fabricated — the model never saw those
    files, so a concrete path can only be invented.
    V84: a fabricated path is exempt when EVERY line that mentions
    it is a denial line (see _t1_mention_line_exempt) — run 100:
    the model had already fixed its evidence citations and only
    mentioned the rejected compound path to deny it, which the
    literal regex could not tell apart from citing it. A path
    mentioned on any non-denial line stays fabricated.
    v97 item 2: a cited path the INSTRUCTION itself named, but the
    driver never staged into ref/, is exempt too -- the analyst
    citing it follows the instruction, it does not fabricate the
    path; the staging failure is the driver's, and it is reported
    by the ref/ missing declaration, not by failing the doc for a
    file it was told to use (run 100 resume-9: the instruction §4
    named OBS-RUN100-RESUME8 + the v96 report, neither was in
    ref/, and all three rounds failed the citation gate on them).
    The exemption needs the instruction text; callers that do not
    pass it keep the old strict behaviour."""
    cited = _t1_ref_citations(doc_text)
    if not cited:
        return True, []
    named = set(_t1_ref_citations(instruction_text)) if instruction_text else set()
    fabricated = []
    for p in cited:
        if p in named and not os.path.exists(os.path.join(str(evidence_root), p)):
            continue
        if not os.path.exists(os.path.join(str(evidence_root), p)):
            fabricated.append("ref/" + p)
    if fabricated:
        kept = []
        for fab in fabricated:
            lines = [ln for ln in (doc_text or "").splitlines()
                     if fab in ln]
            if lines and all(_t1_mention_line_exempt(ln) for ln in lines):
                continue
            kept.append(fab)
        fabricated = kept
    return (not fabricated), fabricated


def _t1_abbrev_hint(path, evidence_root):
    """V83: resolve a fabricated `A.ext/B` path to the real files it
    abbreviates (run 99 r2 line 9: `platform-snapshot.txt/json`
    stands for platform-snapshot.txt + platform-snapshot.json, both
    present in ref/). Returns the list of real filenames, or [] when
    the path is not such an abbreviation. Pure path check, no model
    call. A path whose first segment has no file extension (a real
    nested path like sub/dir/file.txt) can never be a two-file
    abbreviation, so it returns [] -- no misleading hint."""
    if not path or "/" not in path or evidence_root is None:
        return []
    parts = path.split("/")
    if len(parts) < 2:
        return []
    first = parts[0]
    if "." not in first:
        return []
    stem = first.rsplit(".", 1)[0]
    if not stem:
        return []
    root = str(evidence_root)
    if not os.path.isfile(os.path.join(root, first)):
        return []
    resolved = [first]
    for q in parts[1:]:
        if not q:
            return []
        if q.startswith("."):
            cand = stem + q
        elif "." not in q:
            cand = stem + "." + q
        else:
            cand = q
        if not os.path.isfile(os.path.join(root, cand)):
            return []
        resolved.append(cand)
    return resolved


def _t1_fabricated_lines(fabricated, evidence_root=None):
    """V82: list fabricated ref/ paths one per line, each carrying the
    raw citation, the extracted path and the existence result. NEVER
    join with 、 — a 、-joined list is itself a glued string: the next
    round's analyst may quote it verbatim (run 98 r3 §0 did exactly
    that with the r2 rejection) and re-trigger the same bug.
    V83: when evidence_root is given and a fabricated path resolves
    to the real files it abbreviates (run 99: `A.ext/B`), append a
    repair hint naming each real file on its own line -- the next
    round can cite them separately instead of guessing. The regex is
    untouched: `/` stays a legal path separator."""
    lines = []
    for fab in (fabricated or [])[:5]:
        path = fab[4:] if fab.startswith("ref/") else fab
        lines.append("  - 引用 %s；提取路径 %s；不存在" % (fab, path))
        if evidence_root is not None:
            hint = _t1_abbrev_hint(path, evidence_root)
            if len(hint) >= 2:
                lines.append("    疑似把 %d 个文件缩写成一条路径，请分开引用完整路径：" % len(hint))
                for h in hint:
                    lines.append("    ref/" + h)
    return "\n".join(lines)


# V84: pointer that replaces a rejected compound path in redo
# feedback. The pointer names the rejection, never the string.
_T1_REDO_POINTER = "上轮引用门驳回的那条复合路径"


# V84: bare compound-path token (no `ref/` prefix) — the same shape
# as the gate's fabricated paths, e.g. the "提取路径 ..." half of a
# fabricated line, or a bare occurrence like the run-100 r3:165 one.
# The stem must contain a letter so date-like `2026.12/05` text is
# never touched.
_T1_BARE_COMPOUND_RE = re.compile(
    r"(?<![\w/.-])([A-Za-z0-9_.-]*[A-Za-z][A-Za-z0-9_.-]*"
    r"\.[A-Za-z0-9]{2,5}/[^\s`\"'\)）】（\]，。；：、,\n】]+)")


def _t1_sanitize_redo_reason(reason):
    """V84: desensitize a failure reason before it enters the next
    attempt's prompt — a compound ref/ path (a dotted segment joined
    to another segment with `/`, the shape the citation gate rejects
    as fabricated) must never reach the model verbatim: run 100's
    redo prompt fed the rejected string back, and the model quoted
    it while answering the rejection, re-tripping the same gate.
    Each such token is replaced with _T1_REDO_POINTER, in both
    forms: `ref/`-prefixed, and bare (the fabricated line's
    "提取路径 ..." half carries no `ref/` prefix, and neither does
    a bare occurrence in prose). Real paths pass through untouched
    (no `/` at all, or no dotted segment before the first `/`), so
    the repair hint's real files stay named and the model still
    learns what to fix. The step record keeps the verbatim
    rejection — only the prompt-bound copy is sanitized. Pure text,
    no model call."""
    if not reason:
        return reason

    def _repl(m):
        p = m.group(1)
        if "/" in p and "." in p.split("/", 1)[0]:
            return _T1_REDO_POINTER
        return m.group(0)

    out = _REF_PATH_RE.sub(_repl, reason)
    return _T1_BARE_COMPOUND_RE.sub(_T1_REDO_POINTER, out)


_MAF_REF_MD5_RE = re.compile(r"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])")
_MAF_REF_MD5_WINDOW = 300  # md5 与 ref/ 提及的关联窗口（字符）
_MAF_REF_MAX_BYTES = 1024 * 1024  # 单文件超过此大小不注入全文，只声明（V67 保留：技术安全 bound）


def _maf_ref_md5s(ctx):
    """V63: 指令中与 ref/ 关联的 md5（32 位 hex）。只认出现在 ref/ 提及
    前后 300 字符内的 md5——指令里别的 md5（如生产文件 md5）与 ref/ 无关，
    不得误认。返回按首次出现排序的去重列表。"""
    t = ctx or ""
    out = []
    ref_spots = [m.start() for m in re.finditer(r"ref/", t)]
    if not ref_spots:
        return out
    for m in _MAF_REF_MD5_RE.finditer(t):
        if any(abs(m.start() - s) <= _MAF_REF_MD5_WINDOW for s in ref_spots):
            if _maf_ref_after_abs_path(t, m.start()):
                continue
            if m.group(0) not in out:
                out.append(m.group(0))
    return out


_MAF_REF_SHORT_MD5_RE = re.compile(r"md5\s+([0-9a-f]{8})\b")
_MAF_REF_SHORT_MD5_WINDOW = 90  # 短 md5 的关联窗口（字符）：v7 四份指令
# 实测——真实引用离最近 ref/ 提及 ≤67 字符，背景里的生产基线 md5
# （fa3a2a58）≥113 字符；90 落在两者中间。短 md5 比 32 位更容易在
# 背景散文里撞上，窗口收紧；超窗的短 md5 只当没引用（回到 v63 行为）。
_MAF_REF_ABS_REF_RE = re.compile(r"/\S*?/ref/[^，。；\n]{0,60}md5[^0-9a-f]{0,3}$")


def _maf_ref_after_abs_path(t, pos):
    """V64.1: 该 md5 是否紧跟绝对服务器路径 /.../ref/ 出现——如
    “服务器 /root/one-os/deploys/12/task-80/ref/ 内 RUN7-CANDIDATE.diff
    （md5 …）”，它是那个旧工作目录下的文件，不是本轮 ref/ 的引用。
    相对引用（ref/<path>（md5 …））的 md5 之前没有绝对 /ref/ 路径，
    不受影响；无“md5”标注的 md5 也不受影响。"""
    return _MAF_REF_ABS_REF_RE.search(t[max(0, pos - 100):pos]) is not None


def _maf_ref_short_md5s(ctx):
    """V64: 指令中与 ref/ 关联的短 md5（8 位 hex，如 b32c28c6）。
    只认写明“md5 <8位>”且在 ref/ 提及前后 90 字符内的——#16/cancel
    指令用短 md5 引用 ref/ 文件，V63 的 32 位正则认不出，等待与注入
    对这两路全程休眠。已由 ref/<path> 引用直接带出的短 md5（“ref/<path>，
    md5 <8位>”写法，审计 v8 的 r3 稿）不计入——路径引用已管它，避免
    同一文件出两份声明。返回按首次出现排序的去重列表。"""
    t = ctx or ""
    out = []
    ref_spots = [m.start() for m in re.finditer(r"ref/", t)]
    if not ref_spots:
        return out
    attached = []
    for p in _t1_ref_citations(t):
        for m in re.finditer(r"ref/" + re.escape(p), t):
            attached.append(m.end())
    for m in _MAF_REF_SHORT_MD5_RE.finditer(t):
        if any(abs(m.start(1) - s) <= _MAF_REF_SHORT_MD5_WINDOW for s in ref_spots):
            if _maf_ref_after_abs_path(t, m.start(1)):
                continue
            if any(0 <= m.start(1) - e <= 60 for e in attached):
                continue
            if m.group(1) not in out:
                out.append(m.group(1))
    return out


def _maf_ref_resolve_short(short, by_md5):
    """V64: 短 md5 前缀解析——ref/ 里恰好一个文件的完整 md5 以该
    前缀开头时返回其完整 md5；零个或多个匹配时返回 None（不猜）。"""
    hits = [full for full in by_md5 if full.startswith(short)]
    return hits[0] if len(hits) == 1 else None


def _maf_ref_expected_md5(ctx, path):
    """V64: 指令在引用 ref/<path> 处附近注明的期望 md5（若有）。
    起草惯例是 ref/<path> 后紧跟“，md5 <hex>”（审计 v8 的写法）——
    优先取引用点之后、下一个 ref/ 提及之前的第一个 32 位 md5；
    其后无 md5 时取引用点之前、上一个 ref/ 提及之后的最后一个
    32 位 md5（“md5 <hex> 的 ref/<path>”写法）。V63 取前后 300
    字符窗口内第一个 md5：多文件并列引用时三条路径全取到第一
    个文件的 md5（审计 v8：task-601 与复核员文档都被错标为
    a4dd3cb5），导致 _ref_citations_satisfied 永假、等待总超时、
    注入总带假“md5 不符”声明。无则返回 None。"""
    t = ctx or ""
    ref_spots = [m.start() for m in re.finditer(r"ref/", t)]
    for m in re.finditer(r"ref/" + re.escape(path), t):
        after_end = m.end() + _MAF_REF_MD5_WINDOW
        for s in ref_spots:
            if m.end() < s < after_end:
                after_end = s
                break
        hit = _MAF_REF_MD5_RE.search(t[m.end():after_end])
        if hit:
            return hit.group(0)
        before_start = max(0, m.start() - _MAF_REF_MD5_WINDOW)
        for s in reversed(ref_spots):
            if before_start < s < m.start():
                before_start = s
                break
        hits = _MAF_REF_MD5_RE.findall(t[before_start:m.start()])
        if hits:
            return hits[-1]
    return None


def _maf_ref_scan(refdir):
    """V63: 扫描工作目录 ref/：返回 {相对路径: 绝对路径} 与 {md5: 相对路径}。
    目录不存在返回两个空 dict。永不抛错。"""
    by_path, by_md5 = {}, {}
    try:
        root = Path(str(refdir))
        if not root.is_dir():
            return by_path, by_md5
        for p in sorted(root.rglob("*")):
            if p.is_file():
                rel = p.relative_to(root).as_posix()
                by_path[rel] = str(p)
                try:
                    h = hashlib.md5()
                    with open(p, "rb") as f:
                        for chunk in iter(lambda: f.read(65536), b""):
                            h.update(chunk)
                    by_md5.setdefault(h.hexdigest(), rel)
                except Exception:
                    continue
    except Exception:
        return {}, {}
    return by_path, by_md5


def _maf_ref_read(path):
    """V63: 读一个 ref/ 文件。返回 (ok, text_or_reason, md5, n_chars)。
    >1MB 的文件不读全文（只声明）；含 NUL 字节的按二进制处理（只声明）。
    永不抛错。"""
    try:
        size = os.path.getsize(path)
    except Exception as e:
        return False, "无法读取（%s）" % e, None, 0
    if size > _MAF_REF_MAX_BYTES:
        return False, "文件过大（%d 字节），未注入全文" % size, None, 0
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception as e:
        return False, "无法读取（%s）" % e, None, 0
    if b"\x00" in data:
        return False, "非文本文件，未注入全文", None, 0
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("utf-8", errors="replace")
    return True, text, hashlib.md5(data).hexdigest(), len(text)


def _maf_ref_injection(ctx, workdir, audience="maf"):
    """V63: MAF 提示词 ref/ 注入（run 60 死因：ref/ 只放进工作目录，
    从未读入分析员提示词，模型三轮都写“通过稿未见”）。

    只注入指令明确引用的 ref/ 文件，两种引用形式：
    (a) 路径引用：指令写了 ref/<path>（复用 V53 的 _t1_ref_citations）；
    (b) md5 引用：指令写了 32 位 md5 且与 ref/ 提及相邻（审计 v6/v7 的
        形式：指令只给 md5 与“全文见 ref/”，不写文件名）。
    V64 增加 (c) 短 md5 引用（仅 Codex 侧）：指令写了“md5 <8位>”
    且与 ref/ 提及相邻（#16 的 b32c28c6/3929ee26 写法），按前缀唯一
    解析；MAF 侧不认（输出与 v63 逐字相同）。
    其余 ref/ 文件一律不注入（防无关文件撑大提示词）。

    单文件全文注入，不再按 30,000 字符截断（V67：该截断是独立于预算
    的硬编码丢弃——run 75 的 STRUCTURAL-DIAGNOSIS-20261203.md（57,065
    字符）尾部 27,065 字符被丢，其中 §5.4 正是任务本体的统一取消机制
    设计。总规模由两档总预算管：MAF 首轮 _maf_ref_block（30,000 token
    预算，超限降级为 head/index/清单），Codex 侧 _codex_ref_block
    （预算派生的 room，超限降级为 compact/声明）；降级时文件仍在工作
    目录 ref/ 内可读（分块读取），内容不丢。1 MB 字节上限仍在（超限
    文件只声明、不注入全文，属技术安全 bound，非预算停表）。
    指令未引用任何 ref/ 文件时返回 ""，提示词与 v62 逐字相同。

    V64: audience="codex" 时同一函数服务 Codex 提示词组装（v63 残留：
    注入只接 MAF 模式，Codex 提示词不经过该注入点）。全文与声明的
    取材逻辑完全相同，只换称谓与缺失时的处理口径：MAF 侧缺失按指令
    §13 阻塞上报；Codex 侧缺失按指令要求处理（若指令要求 ref/ 未就
    位即停下上报，则停下上报，不得从零实现）。audience="maf"（默认）
    时输出与 v63 逐字相同。

    复核员提示词不另行注入：sequential/concurrent/group_chat/magentic
    各模式下复核员（及后续 agent）看到的会话历史包含同一份初始提示词
    （maf.py _build_workflow：sequential 用 SequentialBuilder 串联，
    concurrent 各 agent 共用同一初始提示），单点注入即覆盖分析员与复核员。
    永不抛错：任何读取失败都降级为缺失声明。"""
    t = ctx or ""
    if audience == "codex":
        _who = "技术部员工（Codex）"
        _no_read = ("按指令要求处理，不得自拟重写、不得假装已读到该文件内容；"
                    "若指令要求 ref/ 未就位即停下上报，则停下上报，不得从零实现。")
        _no_use = ("按指令要求处理，不得采用该文件内容、不得自拟重写；"
                   "若指令要求 ref/ 未就位即停下上报，则停下上报，不得从零实现。")
        _block_only = "按指令要求处理；若指令要求 ref/ 未就位即停下上报，则停下上报，不得从零实现。"
        _header_tail = ("按指令要求处理，不得自拟重写；若指令要求 ref/ 未就位即停下上报，"
                        "则停下上报，不得从零实现。")
    else:
        _who = "分析员"
        _no_read = "按指令 §13 阻塞上报，不得自拟重写、不得假装已读到该文件内容。"
        _no_use = "按指令 §13 阻塞上报，不得采用该文件内容、不得自拟重写。"
        _block_only = "按指令 §13 阻塞上报。"
        _header_tail = "按指令 §13 阻塞上报，不得自拟重写。"
    cited = _t1_ref_citations(t)
    md5s = _maf_ref_md5s(t)
    # V64: 短 md5 引用只在 Codex 侧认（#16 的 b32c28c6/3929ee26 写法）；
    # MAF 侧（默认）不认，输出与 v63 逐字相同——MAF 提示词不注入整份
    # 源码（30,000 字截断会把 T1 分析员提示词撑大数倍，且 T1 不需要它）。
    short_md5s = _maf_ref_short_md5s(t) if audience == "codex" else []
    if not cited and not md5s and not short_md5s:
        return ""
    try:
        refdir = Path(str(workdir)) / "ref"
        by_path, by_md5 = _maf_ref_scan(refdir)
    except Exception:
        by_path, by_md5 = {}, {}
    sections = []
    injected_paths = set()  # 已注入的 ref/ 相对路径（防重复）
    injected_md5s = set()

    def _inject_section(rel, expected_md5=None):
        """该文件对应的一个 section（全文或声明）。"""
        full = by_path.get(rel)
        if full is None:
            return ("【ref/ 缺失】ref/%s：指令引用了该文件，但工作目录 ref/ 下不存在"
                    "（未放置或放置失败）。该文件内容未读入提示词；%s" % (rel, _no_read))
        ok, text, actual_md5, n_chars = _maf_ref_read(full)
        if not ok:
            return ("【ref/ 未读入】ref/%s：%s。该文件内容未读入提示词；%s" % (rel, text, _no_read))
        if expected_md5 and actual_md5 != expected_md5:
            return ("【ref/ md5 不符】ref/%s：指令要求 md5 %s，实际 md5 %s。该文件不是"
                    "指令所指的版本，其内容未读入提示词；%s" % (rel, expected_md5, actual_md5, _no_use))
        injected_paths.add(rel)
        if actual_md5:
            injected_md5s.add(actual_md5)
        # V67: no per-file char cap — the full text is injected; the
        # total size is governed by the caller's budget tiers
        # (_maf_ref_block / _codex_ref_block), which degrade to
        # head/index/compact instead of silently dropping a file's tail.
        body, tail = text, ""
        return ("【ref/ 文件全文】ref/%s（md5 %s，共 %d 字符）：\n%s%s"
                % (rel, actual_md5, n_chars, body, tail))

    for p in cited:
        if ".." in Path(p).parts or os.path.isabs(p):
            sections.append("【ref/ 引用无效】ref/%s：引用路径不在工作目录 ref/ 内，不予读取。"
                            "该文件内容未读入提示词；%s" % (p, _block_only))
            continue
        if p in injected_paths:
            continue
        sections.append(_inject_section(p, _maf_ref_expected_md5(t, p)))
    # 已作为某路径引用期望 md5 的 md5 不再由 md5 循环重复裁决（路径 section
    # 已写明相符/不符），避免同一 md5 出现“不符”与“缺失”两份矛盾声明。
    expected_md5s = {e for e in (_maf_ref_expected_md5(t, p) for p in cited) if e}
    for m in md5s:
        if m in injected_md5s or m in expected_md5s:
            continue
        rel = by_md5.get(m)
        if rel is None:
            sections.append("【ref/ 缺失】指令引用的 md5 %s 在工作目录 ref/ 下无对应文件"
                            "（未放置或 md5 不符）。该文件内容未读入提示词；%s" % (m, _no_read))
            continue
        if rel in injected_paths:
            injected_md5s.add(m)
            continue
        sections.append(_inject_section(rel, m))
    # V64: 短 md5 引用（仅 Codex 侧）——按前缀唯一解析。路径引用已
    # 裁决过的文件（rel 在 cited 内）不再重复裁决，避免“不符”声明后
    # 又跟全文的矛盾注入（探针 D4 的教训）。
    for s in short_md5s:
        hits = [full for full in by_md5 if full.startswith(s)]
        if len(hits) == 1:
            full = hits[0]
            if full in injected_md5s or full in expected_md5s:
                continue
            rel = by_md5.get(full)
            if rel is None or rel in injected_paths or rel in cited:
                if rel is not None:
                    injected_md5s.add(full)
                continue
            sections.append(_inject_section(rel, full))
        elif not hits:
            sections.append("【ref/ 缺失】指令引用的 md5 前缀 %s 在工作目录 ref/ 下无对应文件"
                            "（未放置或 md5 不符）。该文件内容未读入提示词；%s" % (s, _no_read))
        else:
            sections.append("【ref/ 缺失】指令引用的 md5 前缀 %s 对应 ref/ 下多个文件，无法唯一确定。"
                            "该文件内容未读入提示词；%s" % (s, _no_read))
    if not sections:
        return ""
    header = ("【ref/ 参考文件（驱动已读入，供%s采用）】以下为指令明确引用的工作目录 "
              "ref/ 文件全文（或缺失/不符声明）。只注入指令引用的文件，未列出的 ref/ 文件"
              "未读入；缺失或 md5 不符的文件%s" % (_who, _header_tail))
    return header + "\n\n" + "\n\n".join(sections)


# V66: MAF ref/ 注入总预算（run 74 死因：v63 注入只有单文件 30,000 字符
# 上限，无总预算、不与 60,000 工作流上限联动；10 个文件全文注入
# 158,695 字符，首轮提示词 119,544 token，分析员一调即达限，复核员
# 调用根本未发出）。V67: 工作流 60,000 上限已取消（中央预算是唯一停
# 表）；这里只管首轮提示词：注入后首轮 prompt 估算须 <
# 30,000 token，留出复核员与重做轮的余量。超限时自动降级，永不把
# 超限提示词发给模型。
# V94: 30,000 → 50,000（run 100 六次续跑的共同死因：四份引用文件
# 全文 35,115 字符，首轮全量注入需 41,815 估算 token，30,000 预算
# 下被迫降级为 head 档，每文件只给前 ~4,753 字符，TC2/TC3/TC4 章节
# 全在视野外，分析员三轮写“未见原文、不编造”，dept 三连驳回。
# 校准（真实输入实测，见 V94 报告）：r1 全量 41,815、r2 全量 41,873
# 估算 token，均 < 50,000；实测首轮 prompt 约 40,000 token（台账：
# r1 分析员调用 prompt 24,255），加 32,768 输出上限约 73,000，远
# 低于分析员模型 200,000 上下文；复核员调用不重收首轮提示词（台
# 账：r1 复核员 prompt 17,744 < 分析员 24,255）。更大的引用集仍走
# head/index/none 逐级降级（标记在场），不静默丢弃。
_MAF_REF_FIRST_PROMPT_TOKEN_BUDGET = 50000  # 首轮提示词估算上限（token）
_MAF_REF_HEAD_MIN_CHARS = 200  # head 档每文件最少摘录字符；低于则改走 index 档


def _estimate_prompt_tokens(text):
    """V66: 保守估算提示词 token 数。纯字符统计，不调模型、不读盘。
    按字符数 × 0.9 计（+1）。口径来源：fused 层预留用的启发式是
    “每字符 0.6 token”（room4_enforce._text_tokens；因 0xFF00 处缺
    `o` 的 typo，实效就是字符数 × 0.6）；本函数在其上再乘 1.5 安全
    系数，覆盖实测最密的模型。校准（fused 台账实测，见修复报告）：
    run 74 首轮提示词 166,181 字符、Claude 实测 119,544 token——
    fused 口径估 99,709（低估 1.199 倍），本函数估 149,564（1.251 倍，
    不低估）；run 73 首轮提示词 4,141 字符、DeepSeek 实测 2,514 token——
    fused 口径估 2,485（1.012 倍），本函数估 3,728（1.483 倍）。
    与 codex_client._codex_text_tokens 刻意不同：后者照抄 fused 预留
    口径（CJK 0.6 / 其他 0.25），对 Claude 提示词低估近 2 倍，不可
    用于工作流上限预算。只用于预算判断，不用于结算——结算仍以 fused
    台账为准。"""
    if not text:
        return 0
    return int(len(text) * 0.9) + 1


# V88: 指令点名的 ref/ 行号区间（run 100 三次续跑的共同死因：head 档
# 等分摘录每文件只给前 ~660 字符，TC3-2a/TC3-2b 的目标行落在摘录外，
# 模型只能写“待实测补全”，quality 三次以同一理由驳回）。只认紧跟
# ref/ 路径的写法，如 `ref/RUN96-T1-R3-ANALYST.txt 第 138–141 行`
# （分隔符 –/—/-/~/～/至/到，单行 `第 44 行`亦可）；裸“第 N 行”
# （无文件归属，如“该文件第 9–11 行”）不解析——无法定向注入，
# 且这类行通常已在 head 摘录内。返回 {path: [(lo, hi), ...]}，
# 行号 1-based、去重、按行号排序、重叠/相邻区间已合并；
# lo<1 或 lo>hi 的区间丢弃。
_MAF_REF_LINE_RANGE_RE = re.compile(
    r"ref/([^\s`\"'\)）】（\]，。；：、,\n】]+?)\s*第\s*(\d+)\s*"
    r"(?:[–—\-~～至到]\s*(\d+))?\s*行")


# V94: 散文式行号窗口（run 100 六次续跑：指令把 TC 段行号写在“基线
# 文件 ref/X.txt（md5 …）的 TC 段行号窗口如下：TC1（§2.3）第 71–88 行；
# TC2（§3.3）第 107–124 行；…”里，行号不在 ref/ 路径紧后，V88 的
# 邻接正则一个也认不出，窗口全程未触发，head 档继续只给文件头）。
# 归属规则（防误指）：只认 ref/<path> 引用之后 600 字符内、下一个
# ref/ 引用之前的“第 N–M 行”，且须同时满足——(a) 第字前 60 字符内
# 最后一个 TC/§ 标号到第字之间无，。；。、（标号与行号须在同一分句，
# 如“TC1（§2.3 验收标准）第 71–88 行”；“基线第 143–148 行”之类
# 靠“基线”指代别的文件的行号会被“；”拦下）；(b) 引用与行号之间
# 不得出现裸文件名（“RUN96-T1-R3-ANALYST.txt（…）含 TC3-2a（第
# 138–141 行）”——那是另一文件的行号，不得算到本文件头上）。
# 邻接写法仍由原正则覆盖，不受这两条限制；散文窗口只追加，不改动
# 原解析结果。纯正则，不读盘。
_MAF_REF_RANGE_RE = re.compile(
    r"第\s*(\d+)\s*(?:[–—\-~～至到]\s*(\d+))?\s*行")
_MAF_REF_BARE_FILE_RE = re.compile(
    r"[A-Za-z0-9_][A-Za-z0-9_.\-]*\.(?:txt|md|json|py|yaml|yml|toml)\b")
_MAF_REF_PROSE_WINDOW_CHARS = 600
_MAF_REF_RANGE_ANCHOR_CHARS = 60
_MAF_REF_RANGE_CLAUSE_PUNCT = ("，", "；", "。", "、")


def _maf_ref_line_ranges(ctx):
    """V88: 见 _MAF_REF_LINE_RANGE_RE。V94: 另见散文式行号窗口
    （_MAF_REF_RANGE_RE + 归属规则，见上）。纯函数，只读指令文本，
    不读盘，永不抛错。"""
    out = {}
    try:
        for m in _MAF_REF_LINE_RANGE_RE.finditer(ctx or ""):
            p = m.group(1).strip().strip("`").strip()
            if not p:
                continue
            try:
                lo = int(m.group(2))
                hi = int(m.group(3)) if m.group(3) else lo
            except (TypeError, ValueError):
                continue
            if lo < 1 or lo > hi:
                continue
            seen = out.setdefault(p, [])
            if (lo, hi) not in seen:
                seen.append((lo, hi))
        # V94 prose windows: ranges written after the ref/ citation
        # ("...的 TC 段行号窗口如下：TC1（§2.3）第 71–88 行；TC2 ..."),
        # not adjacent to the path. Attribute a range to the nearest
        # preceding ref/ citation only when it is inside the window,
        # anchored to a TC/section label in the same clause, and no
        # bare filename intervenes (that names a different file's lines).
        t = ctx or ""
        cites = []
        for m in _REF_PATH_RE.finditer(t):
            p = m.group(1).strip().strip("`").strip()
            if not p:
                continue
            if "/" in p or re.search(r"\.\w{2,5}$", p):
                cites.append((m.start(), m.end(), p))
        for i, (_cstart, cend, p) in enumerate(cites):
            nxt = cites[i + 1][0] if i + 1 < len(cites) else len(t)
            wend = min(nxt, cend + _MAF_REF_PROSE_WINDOW_CHARS)
            for m in _MAF_REF_RANGE_RE.finditer(t, cend, wend):
                pre = t[max(cend, m.start() - _MAF_REF_RANGE_ANCHOR_CHARS):m.start()]
                anchor = -1
                for tok in ("TC", "§"):
                    j = pre.rfind(tok)
                    if j > anchor:
                        anchor = j
                if anchor < 0:
                    continue
                if any(c in pre[anchor:] for c in _MAF_REF_RANGE_CLAUSE_PUNCT):
                    continue
                if _MAF_REF_BARE_FILE_RE.search(t[cend:m.start()]):
                    continue
                try:
                    lo = int(m.group(1))
                    hi = int(m.group(2)) if m.group(2) else lo
                except (TypeError, ValueError):
                    continue
                if lo < 1 or lo > hi:
                    continue
                seen = out.setdefault(p, [])
                if (lo, hi) not in seen:
                    seen.append((lo, hi))
    except Exception:
        return {}
    for p in out:
        # 去重后按行号排序并合并重叠/相邻区间，同一行只注入一次。
        merged = []
        for lo, hi in sorted(out[p]):
            if merged and lo <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
            else:
                merged.append((lo, hi))
        out[p] = merged
    return out


def _maf_ref_window_section(path, md5, n_chars, lo, hi, lines_text):
    """V88: 一个目标行窗口节的逐字文本（行号为文件内行号；lines_text
    是已带 "L<行号>: " 前缀的原文行，用 "\\n" 连接）。调用方负责：
    lo/hi 是实际发出的行号区间。纯函数，不读盘。"""
    return (
        "【ref/ 目标行】ref/%s（md5 %s，共 %d 字符）第 %d–%d 行"
        "（指令明确要求逐字采用）：\n%s"
        % (path, md5, n_chars, lo, hi, lines_text))


# v92 item 2: on-demand read service for the MAF analyst (and reviewer,
# via the analyst's prompt). The analyst no longer has to guess from a
# 660-char/file head excerpt: the instruction may request exactly what
# it needs, and the driver injects only that, capped and audited.
# Syntax (inside the instruction / ctx):
#   [读文件：src/dispatch.py:100-150]  -- read a line range of a source file
#   [算哈希：path]                      -- SHA-256 of a file's content
#   [查函数：check_dispatch_allowed]  -- locate a def/class + signature + window
#   [搜：MAX_EXEC_ATTEMPTS]           -- grep the pattern in src/
#   [查日志：123]                      -- desensitized dispatch_steps summary for a task
#   [查任务：123]                      -- task record summary (status, stage, fails)
#   [查Git：5]                         -- last N git log lines (or "no repo")
# Caps: at most 8 requests per prompt, each result at most 32000 chars,
# total block at most 64000 chars (~16000 tokens). Every read is audited
# to task-<tid>-ondemand-reads.json in the workdir. Read-only: never
# writes to the repo, never returns secrets (lines mentioning key /
# token / secret / password are stripped).
# v99 item 1 (run 100 resume-12): the 4000/12000 caps made a full
# baseline unreadable -- a 221-line T1 baseline is ~29000 chars with
# line numbers, so a 1-221 read truncated at 4000 (line 63) and no
# round ever retrieved lines 64-221. 32000 covers one full baseline
# read; 64000 total is ~16000 tokens, well inside the 50000-token
# first-round prompt budget (the ref block already adapts to the
# remaining room, and the fill-in maker call is a separate call).
_MAF_READ_MAX_REQUESTS = 8
_MAF_READ_MAX_PER_RESULT = 32000
_MAF_READ_MAX_TOTAL = 64000
_MAF_READ_RE = re.compile(r"\[(读文件|算哈希|制夹具|查函数|搜|查日志|查任务|查Git)[:：]([^\]]+)\]")
# v96 item 1 (run 100 resume-8): the instruction's format examples,
# as literal (kind, spec) pairs. These are the documented format
# strings (resume-8 instruction line 14: [读文件:path:start-end]、
# [查函数:name]、[搜:pattern]、[查日志:task_id]、[查任务:task_id]、
# [查Git:N]) -- NOT real requests. A real request names a concrete
# file / function / pattern / task id; a spec that is exactly one of
# these literals is the example itself and is skipped, never executed.
# (A real grep for the literal word "pattern" would also match -- the
# cost is one skipped request the analyst is told about, versus the
# observed failure mode: three rounds all executing the six literals
# and fabricating "measured evidence" from the misses.)
_MAF_READ_PLACEHOLDER_SPECS = frozenset({
    ("读文件", "path:start-end"),
    ("算哈希", "path"),
    ("制夹具", "A路径:B路径"),
    ("查函数", "name"),
    ("搜", "pattern"),
    ("查日志", "task_id"),
    ("查任务", "task_id"),
    ("查Git", "N"),
})
# v98 item 3 (run 100 resume-11): the r1 analyst copied the format
# example's literal ellipsis ("…", U+2026) as the spec of all 5 of
# its markers, and the executor ran them as REAL requests (read file
# "…" -> not found; grep "…" -> 20 hits in source comments), after
# which the fill-in maker call burned 27,522 tokens on them. A spec
# that is only a bare placeholder literal names no concrete file /
# function / pattern / task id, so it is a placeholder too. The
# trade-off is the v96 one: a real grep for the literal word "…"
# would be skipped -- the cost of one skipped request the analyst is
# told about, versus executing noise as evidence.
_MAF_READ_PLACEHOLDER_LITERALS = frozenset({
    "…", "...", "……", "..", ".", "xxx", "XXX", "TODO", "待填", "占位", "略",
})


# v99 item 3 (run 100 resume-12): placeholder literals used as the
# PATH part of a [读文件]/[算哈希] request -- e.g. "[读文件:...:1-50]"
# (r2: executed, 21 chars) -- where the path component is "..."
# although the full spec carries a range suffix, so the bare-spec
# test above misses it. "." and ".." are NOT in this set: "." is a
# valid relative-path prefix ("./src/x.py") and ".." is already
# rejected by the read guards ("读文件无效"), so treating them as
# placeholders would change the rejection message the v98 tests pin.
_MAF_READ_PLACEHOLDER_PATH_PARTS = frozenset({
    "…", "...", "……", "xxx", "XXX", "TODO", "待填", "占位", "略",
})


# v101 item 1 (run 100 resume-14): CJK / fullwidth character ranges
# for the path-phrase test below. A real path in this system is ASCII
# (task-907-..., archive-before-run100/..., ref/..., src/...); a path
# part carrying CJK characters or an internal space is a Chinese
# phrase, not a file path.
_MAF_CJK_RANGES = (
    (0x3400, 0x4DBF),   # CJK Unified Ideographs Extension A
    (0x4E00, 0x9FFF),   # CJK Unified Ideographs
    (0x3040, 0x309F),   # Hiragana
    (0x30A0, 0x30FF),   # Katakana
    (0xAC00, 0xD7A3),   # Hangul Syllables
    (0xFF00, 0xFFEF),   # Fullwidth forms (incl. ：，。）
    (0x20000, 0x2A6DF), # CJK Unified Ideographs Extension B
)


def _maf_contains_cjk(text):
    """True when text contains any CJK / fullwidth character."""
    for _ch in text or "":
        _o = ord(_ch)
        for _lo, _hi in _MAF_CJK_RANGES:
            if _lo <= _o <= _hi:
                return True
    return False


def _maf_is_placeholder_spec(kind, spec):
    """True when (kind, spec) is a format-example literal or a bare
    placeholder literal -- i.e. NOT a real request. Shared by the
    executor and the fill-in real-count so the two can never
    disagree about what counts as real."""
    _s = (spec or "").strip()
    if (kind, _s) in _MAF_READ_PLACEHOLDER_SPECS:
        return True
    if _s in _MAF_READ_PLACEHOLDER_LITERALS:
        return True
    # A spec made of nothing but ellipsis dots / full stops (e.g.
    # "…. .", "....") is the same copied literal with spacing.
    if _s and set(_s) <= {".", "…", "。", " "}:
        return True
    # v99 item 3: for path-taking kinds, a placeholder literal used
    # as the path itself (or as one of its "/" components) is a
    # placeholder even when a range suffix follows -- the r2 case
    # "[读文件:...:1-50]" has path "..." plus ":1-50". A component
    # made only of ellipsis / full-stop characters is the same
    # copied literal ("." alone is excluded here: it is a valid
    # relative-path prefix, and ".." is already rejected by the
    # read guards).
    if kind in ("读文件", "算哈希", "制夹具"):
        # v100 item 4: [制夹具:A路径:B路径] carries TWO paths -- a
        # placeholder literal in either one names no real fixture,
        # so both are checked (the A path is the part before the
        # first ":", the B path the part after it).
        _paths = [_s.partition(":")[0].strip()]
        if kind == "制夹具":
            _paths.append(_s.partition(":")[2].strip())
        for _path in _paths:
            if _path in _MAF_READ_PLACEHOLDER_PATH_PARTS:
                return True
            for _part in _path.split("/"):
                _part = _part.strip()
                if _part in _MAF_READ_PLACEHOLDER_PATH_PARTS:
                    return True
                if _part and set(_part) <= {"…", "。", " "}:
                    return True
            # v101 item 1: a path part carrying CJK characters or an
            # internal space is a Chinese phrase, not a file path
            # (resume-14 r1: "[算哈希:参考基线路径]" was executed as a
            # real path and returned "文件不存在", which the analyst
            # cited as proof the baseline was missing). Real paths
            # here are ASCII, so no real path is lost. Scoped to the
            # path-taking kinds only: a [搜:...] pattern may
            # legitimately be Chinese text.
            if _maf_contains_cjk(_path) or " " in _path:
                return True
    return False


def _maf_resolve_read_path(repo_root, path, workdir=None):
    """v98 item 1: resolve a relative read path against the task
    workdir FIRST, then the repo root. Returns (full_path, label):
    label is "workdir" / "repo" when the path names an existing FILE
    inside that root; (None, "outside") when a candidate exists but
    resolves outside BOTH roots (a symlink escape -- the resolved
    path, not the literal one, decides containment); (None,
    "missing") when it names no file in either root. Readable scope
    is ONLY the workdir + the repo root -- no arbitrary filesystem
    reads. The ".." / absolute guards live in the caller."""
    _roots = []
    if workdir is not None:
        _roots.append((Path(workdir).resolve(), "workdir"))
    _roots.append((Path(repo_root).resolve(), "repo"))
    _outside = False
    for _root, _label in _roots:
        try:
            _full = (_root / path).resolve()
        except Exception:
            continue
        if _full.is_file():
            if _full.is_relative_to(_root):
                return _full, _label
            _outside = True
    if _outside:
        return None, "outside"
    return None, "missing"


def _maf_read_file_fingerprint(repo_root, spec, workdir=None):
    """v98 item 2: a freshness fingerprint for a [读文件] request:
    "<resolved path>|<size>|<mtime_ns>" when the file exists in the
    workdir or the repo root, "missing:<path>" when it is in neither
    root. Returns None for a spec that fails the path guards (never
    cached). Two fingerprints are equal only for the same resolved
    file with unchanged size and mtime -- a changed, replaced or
    newly appeared file fingerprints differently and executes fresh."""
    try:
        _path = (spec or "").strip().partition(":")[0].strip()
        if not _path or ".." in Path(_path).parts or os.path.isabs(_path):
            return None
        _full, _label = _maf_resolve_read_path(repo_root, _path, workdir)
        if _label == "outside":
            return None
        if _full is None:
            return "missing:%s" % _path
        _st = _full.stat()
        return "%s|%d|%d" % (str(_full), _st.st_size, _st.st_mtime_ns)
    except Exception:
        return None
_MAF_READ_SECRET_RE = re.compile(r"(?i)(key|token|secret|password|passwd|credential|api[_-]?key)")


def _maf_read_desensitize(text):
    """Drop lines that look like they carry a credential. The tables
    and files this service reads do not store credentials, but the
    filter is a second layer so a stray secret can never ride into a
    model prompt."""
    out = []
    for ln in (text or "").splitlines():
        if _MAF_READ_SECRET_RE.search(ln):
            continue
        out.append(ln)
    return "\n".join(out)


def _maf_read_file(repo_root, spec, workdir=None):
    """[读文件：path:start-end] -- read a line range. Path must be a
    relative path under the repo root (no .., no absolute). v98 item
    1 (run 100 resume-11): when workdir is given, a relative path is
    resolved against the TASK WORKDIR first -- the task's own files
    (including ref/ and archive-before-run100/) are readable -- then
    the repo root. Before v98 both call paths anchored at the repo
    root, so a workdir file such as
    archive-before-run100/task-907-maf-sequential-analyst-filled-r3.txt
    always answered "文件不存在" although it was on disk. The three
    guards are kept: no "..", no absolute path, and the resolved path
    must stay inside the workdir or inside the repo root (checked on
    the resolved path, so a symlink escaping both roots is rejected).
    Readable scope is ONLY the workdir + the repo root."""
    try:
        path, _, rng = spec.strip().partition(":")
        path = path.strip()
        if not path or ".." in Path(path).parts or os.path.isabs(path):
            return "【读文件无效】%s：路径须为仓库内相对路径" % spec
        full, _label = _maf_resolve_read_path(repo_root, path, workdir)
        if _label == "outside":
            return "【读文件无效】%s：路径超出仓库范围" % spec
        if full is None:
            return "【读文件缺失】%s：文件不存在" % spec
        if full.suffix.lower() not in (".py", ".md", ".json", ".txt", ".yaml", ".yml", ".toml", ".cfg", ".ini"):
            return "【读文件无效】%s：只读文本/源码文件" % spec
        lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
        start, end = 1, len(lines)
        if rng:
            a, _, b = rng.strip().partition("-")
            try:
                start = max(1, int(a)) if a else 1
                end = min(len(lines), int(b)) if b else len(lines)
            except ValueError:
                return "【读文件无效】%s：行号区间格式错误" % spec
        if start > end:
            return "【读文件无效】%s：起始行大于结束行" % spec
        body = "\n".join("%d: %s" % (i + 1, lines[i]) for i in range(start - 1, end))
        return "【读文件】%s 第 %d-%d 行（共 %d 行）：\n%s" % (path, start, end, len(lines), body)
    except Exception as e:
        return "【读文件失败】%s：%s" % (spec, e)


def _maf_hash_file(repo_root, spec, workdir=None):
    """[算哈希：path] -- SHA-256 of a file's content (v99 item 2,
    run 100 resume-12: TC1-B's two content hashes deferred six
    rounds running because the T1 analyst has no way to execute
    SHA-256). The analyst names a concrete file; the driver hashes
    it and returns the hex digest, so the A/B comparison can be
    done inside T1 instead of deferred to T2. Same guards and
    readable scope as _maf_read_file (no "..", no absolute path,
    resolved path inside the workdir or the repo root, text/source
    extensions only) -- a hash returns no content, but the scope
    is kept identical so the two kinds cannot disagree about what
    is readable. Canonical content: the file's lines joined with
    "\\n", NO trailing newline -- the join convention the
    resume-12 observer verified against the live baseline
    (2c2484c1...; with a trailing newline it would be c23f39d5...),
    so the driver's value and an independent recomputation agree.
    Always executes fresh (no ledger reuse): a hash is one disk
    read, and freshness is the point."""
    try:
        path = (spec or "").strip().partition(":")[0].strip()
        if not path or ".." in Path(path).parts or os.path.isabs(path):
            return "【算哈希无效】%s：路径须为仓库内相对路径" % spec
        full, _label = _maf_resolve_read_path(repo_root, path, workdir)
        if _label == "outside":
            return "【算哈希无效】%s：路径超出仓库范围" % spec
        if full is None:
            return "【算哈希缺失】%s：文件不存在" % spec
        if full.suffix.lower() not in (".py", ".md", ".json", ".txt", ".yaml", ".yml", ".toml", ".cfg", ".ini"):
            return "【算哈希无效】%s：只读文本/源码文件" % spec
        lines = full.read_text(encoding="utf-8", errors="replace").splitlines()
        digest = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
        return ("【算哈希】%s（%d 行，%d 字节；各行以 \\n 连接、末尾不补换行符）：\n%s"
                % (path, len(lines), full.stat().st_size, digest))
    except Exception as e:
        return "【算哈希失败】%s：%s" % (spec, e)


def _maf_content_hash(lines):
    """v100 item 4: the TC1-B content hash -- SHA-256 of a document's
    lines with ALL fence-marker lines removed (stripped form starts
    with ```), the remaining lines joined with "\\n", NO trailing
    newline. Same join convention as _maf_hash_file, so the two
    agree on a fence-free file; on a fenced file they differ by
    design (the raw hash moves when a fence line is added or
    removed, the content hash does not -- that is the TC1-B
    exemption property). Pure, no I/O."""
    _kept = [ln for ln in (lines or [])
             if not ln.strip().startswith("```")]
    return hashlib.sha256("\n".join(_kept).encode("utf-8")).hexdigest()


def _maf_make_fixture(repo_root, spec, workdir=None):
    """[制夹具:A路径:B路径] -- build the TC1-B B fixture from the A
    document (v100 item 4, run 100 resume-13: the A/B content hashes
    were deferred seven rounds running because the T1 analyst has no
    way to construct the B document, and [算哈希] alone only hashes
    a file that already exists). Deterministic construction: B is A
    with the fence-marker line that opens the SECOND code block
    removed (the 3rd fence line overall; the 1st opens block 1, the
    2nd closes it, the 3rd opens block 2 -- a non-first-block
    position, as TC1-B requires). Every other line is byte
    identical, so the two content hashes are equal by construction
    and the shape check independently sees the missing fence in B.
    A is read with the same guards and readable scope as
    _maf_read_file / _maf_hash_file (no "..", no absolute path,
    workdir-first, text/source extensions only); B is written into
    the task workdir only (same guards, .txt/.md only -- never into
    the repo or an arbitrary path). Returns the A/B paths, line and
    byte counts, both content hashes and both raw hashes, the
    removed fence line number and text, and whether the content
    hashes match. Always executes fresh (never cached): a changed A
    must rebuild B. Never raises -- every failure is a result
    string, so a bad spec cannot fail the round."""
    try:
        _spec = (spec or "").strip()
        _a, _sep, _b = _spec.partition(":")
        _a, _b = _a.strip(), _b.strip()
        if not _sep or not _a or not _b:
            return ("【制夹具无效】%s：须为 [制夹具:A路径:B路径]，"
                    "A 与 B 均须为仓库内相对路径" % spec)
        for _p in (_a, _b):
            if not _p or ".." in Path(_p).parts or os.path.isabs(_p):
                return ("【制夹具无效】%s：路径须为仓库内相对路径，"
                        "不得含 .. 或绝对路径" % spec)
        if Path(_a).suffix.lower() not in (".txt", ".md"):
            return "【制夹具无效】%s：A 只读 .txt/.md 文档" % spec
        if Path(_b).suffix.lower() not in (".txt", ".md"):
            return "【制夹具无效】%s：B 只写 .txt/.md 文档" % spec
        _full, _label = _maf_resolve_read_path(repo_root, _a, workdir)
        if _label == "outside":
            return "【制夹具无效】%s：A 路径超出仓库范围" % spec
        if _full is None:
            return "【制夹具缺失】%s：A 文件不存在" % spec
        _alines = _full.read_text(encoding="utf-8", errors="replace").splitlines()
        _fence_idx = [i for i, ln in enumerate(_alines)
                      if ln.strip().startswith("```")]
        if len(_fence_idx) < 3:
            return ("【制夹具缺失】%s：A 仅 %d 处围栏标记行，"
                    "构造 B 须至少 3 处（第二代码块的开围栏）" % (spec, len(_fence_idx)))
        _drop = _fence_idx[2]
        _blines = _alines[:_drop] + _alines[_drop + 1:]
        # B lives in the workdir only: resolve the target under the
        # workdir (never the repo), so a fixture can never land in
        # the service tree.
        _wd = Path(workdir).resolve() if workdir is not None else None
        if _wd is None:
            return "【制夹具无效】%s：无工作目录可写 B" % spec
        _btarget = (_wd / _b).resolve()
        if not _btarget.is_relative_to(_wd):
            return "【制夹具无效】%s：B 路径超出工作目录" % spec
        _btarget.parent.mkdir(parents=True, exist_ok=True)
        _btarget.write_text("\n".join(_blines) + "\n", encoding="utf-8")
        _ahash = _maf_content_hash(_alines)
        _bhash = _maf_content_hash(_blines)
        _araw = hashlib.sha256("\n".join(_alines).encode("utf-8")).hexdigest()
        _braw = hashlib.sha256("\n".join(_blines).encode("utf-8")).hexdigest()
        return (
            "【制夹具】A=%s（%d 行，%d 字节）→ B=%s（%d 行，%d 字节）\n"
            "删去的围栏标记行：第 %d 行（%s）\n"
            "内容哈希（删围栏行后各行以 \\n 连接、末尾不补换行符）：\n"
            "A=%s\nB=%s\n内容哈希%s\n"
            "原始哈希（未删围栏行，供核对）：A=%s B=%s"
            % (_a, len(_alines), _full.stat().st_size,
               _b, len(_blines), _btarget.stat().st_size,
               _drop + 1, _alines[_drop].strip(),
               _ahash, _bhash,
               "相同（豁免成立）" if _ahash == _bhash else "不同（豁免不成立）",
               _araw, _braw))
    except Exception as e:
        return "【制夹具失败】%s：%s" % (spec, e)


def _maf_find_definition(repo_root, name):
    """[查函数：name] -- find def/class `name` in src/, return
    file:line + the definition line + a 30-line window."""
    try:
        name = (name or "").strip()
        if not name or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
            return "【查函数无效】%s：须为合法标识符" % name
        src_dir = Path(repo_root) / "src"
        pat = re.compile(r"^(?:def|class)\s+%s\b" % re.escape(name))
        hits = []
        for p in sorted(src_dir.rglob("*.py")):
            try:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except Exception:
                continue
            for i, ln in enumerate(lines):
                if pat.match(ln):
                    hits.append((p, i, ln))
        if not hits:
            return "【查函数缺失】%s：在 src/ 中未找到定义" % name
        out = []
        for p, i, ln in hits[:3]:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            lo, hi = max(0, i - 2), min(len(lines), i + 28)
            window = "\n".join("%d: %s" % (j + 1, lines[j]) for j in range(lo, hi))
            out.append("【查函数】%s 位于 %s:%d\n%s" % (name, p.relative_to(repo_root), i + 1, window))
        return "\n".join(out)
    except Exception as e:
        return "【查函数失败】%s：%s" % (name, e)


def _maf_grep_source(repo_root, pattern):
    """[搜：pattern] -- grep a literal pattern in src/*.py (recursive),
    at most 20 matches, each line truncated to 200 chars."""
    try:
        pattern = (pattern or "").strip()
        if not pattern:
            return "【搜索无效】模式不能为空"
        if len(pattern) > 120:
            return "【搜索无效】模式过长（>120 字符）"
        src_dir = Path(repo_root) / "src"
        hits = []
        for p in sorted(src_dir.rglob("*.py")):
            try:
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except Exception:
                continue
            for i, ln in enumerate(lines):
                if pattern in ln:
                    hits.append("%s:%d: %s" % (p.relative_to(repo_root), i + 1, ln.strip()[:200]))
                    if len(hits) >= 20:
                        break
            if len(hits) >= 20:
                break
        if not hits:
            return "【搜索无结果】%s：在 src/ 中无匹配" % pattern
        return "【搜索】%s（%d 处）：\n%s" % (pattern, len(hits), "\n".join(hits))
    except Exception as e:
        return "【搜索失败】%s：%s" % (pattern, e)


def _maf_read_task_log(task_id):
    """[查日志：task_id] -- desensitized dispatch_steps summary for the
    task (step + status + detail, no credential columns)."""
    try:
        tid = int(task_id)
    except Exception:
        return "【查日志无效】%s：任务 id 须为数字" % task_id
    try:
        with db() as c:
            t = c.execute("SELECT project_id FROM tasks WHERE id=?", (tid,)).fetchone()
            steps = []
            if t:
                run = c.execute(
                    "SELECT id FROM dispatch_runs WHERE project_id=? "
                    "ORDER BY id DESC LIMIT 1", (t["project_id"],)).fetchone()
                if run:
                    steps = c.execute(
                        "SELECT step, status, detail FROM dispatch_steps "
                        "WHERE run_id=? ORDER BY id DESC LIMIT 10",
                        (run["id"],)).fetchall()
            hist = c.execute(
                "SELECT action, evidence FROM task_history WHERE task_id=? "
                "ORDER BY id DESC LIMIT 15", (tid,)).fetchall()
            recs = c.execute(
                "SELECT stage, verdict, problems, reasons FROM review_records "
                "WHERE task_id=? ORDER BY id DESC LIMIT 5", (tid,)).fetchall()
        parts = []
        for s in steps:
            parts.append("步骤 %s/%s：%s" % (s["step"], s["status"], (s["detail"] or "")[:200]))
        for h in hist:
            parts.append("历史 %s：%s" % (h["action"], (h["evidence"] or "")[:200]))
        for r in recs:
            parts.append("审核 %s/%s：%s" % (r["stage"], r["verdict"], ((r["problems"] or r["reasons"]) or "")[:200]))
        if not parts:
            return "【查日志】任务 %d：无历史/审核记录" % tid
        return "【查日志】任务 %d：\n%s" % (tid, _maf_read_desensitize("\n".join(parts)))
    except Exception as e:
        return "【查日志失败】%s：%s" % (task_id, e)


def _maf_read_task_record(task_id):
    """[查任务：task_id] -- task record summary."""
    try:
        tid = int(task_id)
    except Exception:
        return "【查任务无效】%s：任务 id 须为数字" % task_id
    try:
        with db() as c:
            t = c.execute(
                "SELECT id, project_id, dept, title, status, attempts, "
                "stage_fails, fail_stage, review_stage, assignee FROM tasks WHERE id=?",
                (tid,)).fetchone()
        if not t:
            return "【查任务缺失】任务 %d 不存在" % tid
        return ("【查任务】#%d（项目 #%d）：%s / %s，状态 %s，尝试 %d 次，"
                "阶段失败 %s 次（%s），审核阶段 %s，执行人 %s"
                % (t["id"], t["project_id"], t["dept"], t["title"], t["status"],
                   t["attempts"] or 0, t["stage_fails"] or 0, t["fail_stage"] or "无",
                   t["review_stage"] or "无", t["assignee"] or "无"))
    except Exception as e:
        return "【查任务失败】%s：%s" % (task_id, e)


def _maf_read_git(repo_root, spec):
    """[查Git：N] -- last N git log lines, or an honest 'no repo'."""
    try:
        n = int((spec or "5").strip())
    except Exception:
        n = 5
    n = max(1, min(n, 20))
    git_dir = Path(repo_root) / ".git"
    if not git_dir.exists():
        return "【查Git】当前无 Git 仓库（%s 下无 .git），无法查 Git 记录" % repo_root
    try:
        import subprocess
        out = subprocess.run(
            ["git", "-C", str(repo_root), "log", "--oneline", "-%d" % n],
            capture_output=True, text=True, timeout=10)
        if out.returncode != 0:
            return "【查Git失败】%s" % (out.stderr or "git log 返回非零").strip()[:200]
        return "【查Git】最近 %d 条提交：\n%s" % (n, out.stdout.strip())
    except Exception as e:
        return "【查Git失败】%s" % e


def _maf_execute_read_requests(reqs, repo_root, workdir=None, reuse_cache=None):
    """v97 item 1: execute one list of on-demand read requests
    ([(kind, spec), ...]) against the repo root and return
    (results, audit). results is the list of result strings (one per
    executed real request, in order); audit is one dict per request
    (placeholders first: executed False, reason "placeholder"; real
    requests: executed True, chars). The format-example placeholders
    are filtered BEFORE the cap slice (v96 item 1: they must not
    consume one of the 8 request slots). The per-request cap and
    desensitisation apply here; the caller applies the total cap.
    Shared by the instruction-embedded path (_maf_on_demand_reads)
    and the analyst-output fill-in path (maf_execute). Pure driver
    service: read-only, capped, never raises.
    v98 item 1: workdir is passed through to _maf_read_file, so a
    relative path resolves against the task workdir first, then the
    repo root; the audit records resolved_root ("workdir" / "repo")
    and resolved_path for every [读文件] request.
    v98 item 2: when reuse_cache (a dict) is given, an identical
    [读文件] request whose file is unchanged since the cached entry
    (same fingerprint: resolved path + size + mtime_ns, or still
    missing in both roots) reuses the cached result text instead of
    executing again; the audit marks it reused:true. Other kinds
    always execute fresh (source / DB state can change between
    rounds). A cache dict passed by the caller is updated in place,
    so the same marker twice in one call also executes once."""
    _placeholders = []
    _real_reqs = []
    for _kind, _spec in (reqs or []):
        if _maf_is_placeholder_spec(_kind, _spec):
            _placeholders.append({"kind": _kind, "spec": _spec,
                                  "executed": False, "reason": "placeholder"})
        else:
            _real_reqs.append((_kind, _spec))
    results, audit = [], list(_placeholders)
    for kind, spec in _real_reqs[:_MAF_READ_MAX_REQUESTS]:
        _entry = {"kind": kind, "spec": spec, "executed": True}
        _cache_key = None
        if kind == "读文件" and reuse_cache is not None:
            _cache_key = "读文件\x00%s" % spec.strip()
            _fp = _maf_read_file_fingerprint(repo_root, spec, workdir)
            _hit = reuse_cache.get(_cache_key) if _fp is not None else None
            if _hit is not None and _hit.get("fingerprint") == _fp:
                _cached = _hit.get("result")
                if _cached is not None:
                    _entry["chars"] = len(_cached)
                    _entry["reused"] = True
                    _entry["resolved_root"] = _hit.get("resolved_root")
                    results.append(_cached)
                    audit.append(_entry)
                    continue
        if kind == "读文件":
            _full, _label = _maf_resolve_read_path(
                repo_root, spec.strip().partition(":")[0].strip(), workdir)
            _entry["resolved_root"] = _label if _full is not None else None
            _entry["resolved_path"] = str(_full) if _full is not None else None
            res = _maf_read_file(repo_root, spec, workdir=workdir)
        elif kind == "算哈希":
            # v99 item 2: same audit fields as [读文件] (which root
            # served it), but never cached -- a hash is one disk
            # read and freshness is the point, so it always
            # executes fresh like the other non-file kinds.
            _full, _label = _maf_resolve_read_path(
                repo_root, spec.strip().partition(":")[0].strip(), workdir)
            _entry["resolved_root"] = _label if _full is not None else None
            _entry["resolved_path"] = str(_full) if _full is not None else None
            res = _maf_hash_file(repo_root, spec, workdir=workdir)
        elif kind == "查函数":
            res = _maf_find_definition(repo_root, spec)
        elif kind == "搜":
            res = _maf_grep_source(repo_root, spec)
        elif kind == "查日志":
            res = _maf_read_task_log(spec)
        elif kind == "查任务":
            res = _maf_read_task_record(spec)
        elif kind == "查Git":
            res = _maf_read_git(repo_root, spec)
        elif kind == "制夹具":
            # v100 item 4: build the TC1-B B fixture from the A
            # document and return both content hashes. Never cached
            # -- like [算哈希], freshness is the point (a changed A
            # must rebuild B), and a write is not a read.
            _full, _label = _maf_resolve_read_path(
                repo_root, spec.strip().partition(":")[0].strip(), workdir)
            _entry["resolved_root"] = _label if _full is not None else None
            _entry["resolved_path"] = str(_full) if _full is not None else None
            res = _maf_make_fixture(repo_root, spec, workdir=workdir)
        else:
            res = "【未知读取请求】%s" % kind
        res = _maf_read_desensitize(res)[:_MAF_READ_MAX_PER_RESULT]
        results.append(res)
        _entry["chars"] = len(res)
        audit.append(_entry)
        if _cache_key is not None:
            _fp = _maf_read_file_fingerprint(repo_root, spec, workdir)
            if _fp is not None:
                reuse_cache[_cache_key] = {
                    "result": res, "fingerprint": _fp,
                    "resolved_root": _entry.get("resolved_root")}
    return results, audit


def _maf_on_demand_reads(ctx, workdir, tid=None, attempt=None):
    """Execute the on-demand read requests embedded in ctx (the task
    instruction) and return the injected text block (\"\" when no
    request). Pure driver-layer service: read-only, capped, audited
    (writes task-<tid>-ondemand-reads-r<attempt>.json into the workdir
    when tid is given, plus the unsuffixed latest copy). Never raises.
    v96 item 1 (run 100 resume-8): the requests come from the
    INSTRUCTION, not from the analyst -- only the instruction-embedded
    requests run, at prompt-assembly time. v97 item 1 (run 100
    resume-9): the analyst's own output markers are now executed too,
    by the fill-in step in maf_execute (one bounded gateway.ask that
    returns the complete filled draft) -- the executor above
    (_maf_execute_read_requests) is shared by both paths. The
    instruction's format examples are
    literal placeholder values (see _MAF_READ_PLACEHOLDER_SPECS):
    executing them literally reads nothing real, and the analyst then
    fabricates "measured evidence" around the miss. Placeholders are
    skipped (never executed, never consume the request cap), recorded
    in the audit as executed:false, and named in an alert line in the
    injected block, so the analyst cannot cite them as verified."""
    try:
        reqs = _MAF_READ_RE.findall(ctx or "")
        if not reqs:
            return ""
        # v97 item 1: the executor is shared with the analyst-output
        # fill-in path (maf_execute) -- placeholders are filtered
        # inside it, before the cap slice, so they never consume one
        # of the 8 request slots (v96 item 1).
        # v98 item 1: the task workdir is passed through, so a
        # relative path resolves workdir-first (resume-11: the
        # archive baseline under the workdir was unreadable before).
        # v98 item 2: a per-task ledger
        # (task-<tid>-ondemand-reads-ledger.json in the workdir)
        # remembers executed [读文件] results with a freshness
        # fingerprint, so an instruction-embedded historical marker
        # is not re-executed verbatim every round -- an unchanged
        # file reuses the cached result (audit: reused:true), a
        # changed / newly appeared file executes fresh.
        repo_root = Path(__file__).resolve().parent.parent
        _ledger = {}
        _ledger_path = None
        if tid is not None:
            try:
                _ledger_path = Path(workdir) / ("task-%d-ondemand-reads-ledger.json" % tid)
                if _ledger_path.is_file():
                    _loaded = json.loads(_ledger_path.read_text(encoding="utf-8"))
                    if isinstance(_loaded, dict):
                        _ledger = _loaded
            except Exception:
                _ledger = {}
        results, audit = _maf_execute_read_requests(
            reqs, repo_root, workdir=workdir, reuse_cache=_ledger)
        _placeholders = [a for a in audit if not a.get("executed")]
        block = "\n\n".join(results)
        block = block[:_MAF_READ_MAX_TOTAL]
        if tid is not None:
            try:
                _audit_text = json.dumps(
                    {"requests": audit, "total_chars": len(block),
                     "placeholders_skipped": len(_placeholders)},
                    ensure_ascii=False)
                (Path(workdir) / ("task-%d-ondemand-reads.json" % tid)).write_text(
                    _audit_text, encoding="utf-8")
                if attempt is not None:
                    (Path(workdir) / ("task-%d-ondemand-reads-r%d.json" % (tid, attempt))).write_text(
                        _audit_text, encoding="utf-8")
            except Exception:
                pass
            if _ledger_path is not None:
                try:
                    _ledger_path.write_text(json.dumps(_ledger, ensure_ascii=False),
                                            encoding="utf-8")
                except Exception:
                    pass
        # v96 item 1: name the skipped placeholders in the block so
        # the analyst sees they were NOT executed and must not cite
        # them as verified evidence.
        _alert = ""
        if _placeholders:
            _alert = ("\n【注意：以下 %d 项是格式范例的字面量（%s），不是真实读取请求，"
                      "驱动未执行、未取回任何内容；不得把它们写进证据、不得称“已核实”。"
                      "真实读取请求须写出具体的文件路径 / 函数名 / 搜索词 / 任务号。】"
                      % (len(_placeholders),
                         "、".join("[%s:%s]" % (p["kind"], p["spec"]) for p in _placeholders)))
        return ("【按需读取】指令中嵌入的 %d 项读取（上限 %d 项，每项 ≤%d 字符，"
                "总计 ≤%d 字符）：\n%s%s"
                % (len(results), _MAF_READ_MAX_REQUESTS,
                   _MAF_READ_MAX_PER_RESULT, _MAF_READ_MAX_TOTAL, block, _alert))
    except Exception:
        return ""


def _maf_ref_missing_warning(ctx, workdir):
    """v97 item 2: the prompt warning for instruction-named ref/
    files the driver never staged. _maf_ref_block already injects a
    missing declaration for them, but the analyst still cited the
    paths (run 100 resume-9: the instruction §4 named
    OBS-RUN100-RESUME8 + the v96 report, neither was in ref/, and
    all three rounds failed the citation gate on them) -- a
    declaration is not a prohibition. This warning names the missing
    files and tells the analyst NOT to cite their paths. Returns ""
    when nothing is missing. Pure, no model call. Never raises."""
    try:
        _named = _t1_ref_citations(ctx)
        if not _named:
            return ""
        _ref = Path(workdir) / "ref"
        _missing = [p for p in _named if not (_ref / p).exists()]
        if not _missing:
            return ""
        return ("【注意：以下指令点名的材料在 ref/ 内不存在（驱动未拷入，"
                "不得在正文中引用它们的路径；如需提及，只能写“（文件缺失，"
                "未读入）”且不得作为证据引用）：%s】"
                % "、".join("ref/" + p for p in _missing))
    except Exception:
        return ""


def _maf_ref_block(ctx, workdir, base_prompt):
    """V66: 带总预算的 MAF ref/ 块。base_prompt 是除 ref/ 块之外的已组装
    提示词（任务标题 + ctx + 反馈 + 注释）；返回 (block, mode)，mode 为：
    - "full"：全文块放得下时逐字返回 _maf_ref_injection 的结果，与修复
      前一致（小引用集行为不变）；
    - "head"：全文放不下时每份全文改为等长 head 摘录（标明截断与全文
      字符数），缺失/不符声明逐字保留；V88：指令明确点名的行号区间
      （_maf_ref_line_ranges）另以【ref/ 目标行】逐字注入，窗口预算
      优先于 head 摘录——目标行不再因等分截断而落在视野外；无区间
      引用时输出与 v87 逐字相同；
    - "index"：连 head 都放不下时只给每文件一行（路径 + md5 + 字符数
      + 未注入说明），声明逐字保留；
    - "none"：无引用、或连 index 都放不下时不发块。
    base_prompt 本身已超预算时也返回 ("", "none")——注入不再加码；超限
    根源在指令本身，须由派单前门禁拦下（残留，见修复报告）。
    只服务 MAF 提示词（Codex 侧已有自己的 _codex_ref_block 三档回落，
    不动）。纯函数，只读 ref/，不等待、不发模型调用，永不抛错。"""
    try:
        full = _maf_ref_injection(ctx, workdir)
    except Exception:
        return "", "none"
    if not full:
        return "", "none"
    try:
        base_tokens = _estimate_prompt_tokens(base_prompt or "")
        room = _MAF_REF_FIRST_PROMPT_TOKEN_BUDGET - base_tokens
        if _estimate_prompt_tokens("\n\n" + full) <= room:
            return full, "full"
        parts = _CODEX_REF_SECTION_SPLIT_RE.split(full)
        header, sections = parts[0], parts[1:]
        full_sections = []  # (path, md5, n_chars, body)
        declarations = []
        for sec in sections:
            m = _CODEX_REF_FULL_RE.match(sec)
            if m:
                _head, _body = sec.split("：\n", 1) if "：\n" in sec else (sec, "")
                full_sections.append((m.group(1), m.group(2), int(m.group(3)), _body))
            else:
                declarations.append(sec)
        if not full_sections:
            # 只有声明、没有全文：声明是防编造的安全信号，本身已是最小
            # 形态，不得丢弃；超限根源在 base_prompt，不在注入。
            return full, "full"
        # head 档：声明逐字保留，其余预算按文件数等分摘录（按 1 字符占
        # 1 token 换算，估算口径为 0.9 token/字符，留有余量）。
        # V88: 指令点名的行号区间（_maf_ref_line_ranges）优先于 head
        # 摘录：先为目标行窗口预留预算，再等分剩余预算给 head——
        # 等分摘录只给每文件前 ~660 字符时，区间行落在摘录外，模型
        # 只能写“待实测补全”（run 100 三次续跑的共同死因）。窗口只
        # 对已注入全文的文件生效（缺失/md5 不符的文件只有声明，无窗口）；
        # 无区间引用时 windows 为空，本段输出与 v87 逐字相同。
        ranges = _maf_ref_line_ranges(ctx)
        windows = {}  # path -> [(lo, hi, [(lineno, text), ...]), ...]
        for path, md5, n_chars, body in full_sections:
            rs = ranges.get(path)
            if not rs:
                continue
            lines = body.split("\n")
            secs = []
            for lo, hi in rs:
                lo = max(1, lo)
                hi = min(hi, len(lines))
                if lo > hi:
                    continue
                secs.append((lo, hi, [(n, lines[n - 1])
                                      for n in range(lo, hi + 1)]))
            if secs:
                windows[path] = secs
        decl_text = "\n\n".join(declarations)
        if windows:
            head_notice = ("\n【降级：引用文件总规模超出首轮提示词预算，本轮每份文件仅展示"
                           "开头摘录，未注入的部分不在提示词内，不得凭空断言其内容；"
                           "指令明确点名的行号区间另以【ref/ 目标行】逐字注入】")
        else:
            head_notice = ("\n【降级：引用文件总规模超出首轮提示词预算，本轮每份文件仅展示"
                           "开头摘录，未注入的部分不在提示词内，不得凭空断言其内容】")
        fixed = header + head_notice
        if decl_text:
            fixed += "\n\n" + decl_text
        fixed_tokens = _estimate_prompt_tokens("\n\n" + fixed)

        def _head_tail(path, n_chars, k):
            if path in windows:
                return ("【截断：ref/%s 原文共 %d 字符，此处仅展示前 %d 字符，"
                        "剩余内容未注入（指令点名的行号区间见下文【ref/ 目标行】）】"
                        % (path, n_chars, k))
            return ("【截断：ref/%s 原文共 %d 字符，此处仅展示前 %d 字符，"
                    "剩余内容未注入】" % (path, n_chars, k))

        overhead = 0
        for path, md5, n_chars, _body in full_sections:
            overhead += _estimate_prompt_tokens(
                "【ref/ 文件摘录】ref/%s（md5 %s，共 %d 字符，仅展示前 %d 字符）：\n"
                "\n%s" % (path, md5, n_chars, 0, _head_tail(path, n_chars, 0)))
        # V88 窗口预留：窗口节全文 + 每节 100 字符的重叠备注余量
        # （区间行若部分已在 head 摘录内，发出时标注“已在上文摘录中”）。
        # 预留按完整窗口计，实际发出只会更小（重叠行跳过），估算恒保守。
        _by_path = {p: (m, n) for p, m, n, _b in full_sections}
        window_tokens = 0
        for path, secs in windows.items():
            _md5, _n_chars = _by_path.get(path, ("", 0))
            for lo, hi, ls in secs:
                _text = "\n".join("L%d: %s" % (n, t) for n, t in ls)
                window_tokens += _estimate_prompt_tokens(
                    "\n\n" + _maf_ref_window_section(path, _md5, _n_chars, lo, hi, _text)
                    + "\n（其中第 1–1 行已在上文开头摘录中，不重复注入）")
        per_file_chars = (room - fixed_tokens - overhead - window_tokens) // len(full_sections)
        if per_file_chars >= _MAF_REF_HEAD_MIN_CHARS or windows:
            head_sections = []
            for path, md5, n_chars, body in full_sections:
                k = min(max(per_file_chars, 0), len(body))
                sec = ("【ref/ 文件摘录】ref/%s（md5 %s，共 %d 字符，仅展示前 %d 字符）：\n%s"
                       "\n%s" % (path, md5, n_chars, k, body[:k],
                                 _head_tail(path, n_chars, k)))
                # V88: 追加该文件的目标行窗口；已在 head 摘录内的行跳过
                # （head 覆盖 body[:k]，即前 covered 行；部分覆盖的行
                # 以窗口里的完整行为准），全部已覆盖时不发窗口节。
                covered = body[:k].count("\n")
                for lo, hi, ls in windows.get(path, []):
                    rest = [(n, t) for n, t in ls if n > covered]
                    if not rest:
                        continue
                    lo2, hi2 = rest[0][0], rest[-1][0]
                    wtext = "\n".join("L%d: %s" % (n, t) for n, t in rest)
                    wsec = _maf_ref_window_section(path, md5, n_chars, lo2, hi2, wtext)
                    if lo2 > lo:
                        wsec += ("\n（其中第 %d–%d 行已在上文开头摘录中，"
                                 "不重复注入）" % (lo, lo2 - 1))
                    sec += "\n\n" + wsec
                head_sections.append(sec)
            block = fixed + "\n\n" + "\n\n".join(head_sections)
            if _estimate_prompt_tokens("\n\n" + block) <= room:
                return block, "head"
        # index 档：每文件只留一行（路径 + md5 + 字符数），声明逐字保留。
        index_notice = ("\n【降级：引用文件总规模超出首轮提示词预算，本轮只注入文件清单"
                        "（路径 + md5 + 字符数），文件内容未注入；不得凭空断言其内容】")
        index_lines = [
            ("ref/%s（md5 %s，共 %d 字符）已在工作目录 ref/ 内，内容未注入提示词。"
             % (path, md5, n_chars))
            for path, md5, n_chars, _body in full_sections
        ]
        block = header + index_notice
        if decl_text:
            block += "\n\n" + decl_text
        block += "\n\n" + "\n\n".join(index_lines)
        if _estimate_prompt_tokens("\n\n" + block) <= room:
            return block, "index"
        return "", "none"
    except Exception:
        return "", "none"


_V64_REF_WAIT_TIMEOUT_S = 60  # ref/ 等待上限（秒）：覆盖已实测的放置耗时（run 65 约 11 秒，run 67 约 32 秒）
_V64_REF_WAIT_POLL_S = 2     # ref/ 等待轮询间隔（秒）


def _ref_citations_satisfied(ctx, workdir):
    """V64: 指令引用的 ref/ 文件是否已全部就位——路径引用在场且期望
    md5 相符（有期望 md5 时）；md5 引用在 ref/ 里找得到；短 md5 引用
    按前缀唯一解析得到。无引用时返回 True（没什么可等的）。纯扫描，
    不等待、不抛错。"""
    t = ctx or ""
    cited = _t1_ref_citations(t)
    md5s = _maf_ref_md5s(t)
    short_md5s = _maf_ref_short_md5s(t)
    if not cited and not md5s and not short_md5s:
        return True
    try:
        by_path, by_md5 = _maf_ref_scan(Path(str(workdir)) / "ref")
    except Exception:
        return False
    for p in cited:
        if p not in by_path:
            return False
        exp = _maf_ref_expected_md5(t, p)
        if exp and by_md5.get(exp) != p:
            return False
    expected_md5s = {e for e in (_maf_ref_expected_md5(t, p) for p in cited) if e}
    for m in md5s:
        if m in expected_md5s:
            continue
        if m not in by_md5:
            return False
    for s in short_md5s:
        if _maf_ref_resolve_short(s, by_md5) is None:
            return False
    return True


def _ref_wait_stable(ctx, workdir, timeout_s=_V64_REF_WAIT_TIMEOUT_S, poll_s=_V64_REF_WAIT_POLL_S):
    """V64: 等待指令引用的 ref/ 文件就位（run 65/66/67 竞态：观察员把
    ref/ 放进工作目录的动作发生在工作目录出现之后，而驱动在同一秒
    （Codex）或 2 秒后（MAF 重做轮）就组装提示词并扫描，扫描总比放置
    早几秒——r1/r2 的提示词里文件已在盘上却仍是缺失声明）。返回
    (等待秒数, 是否就位）：
    - 无 ref/ 引用时立即返回 (0.0, True)，不等待；
    - 就位即返回，不等满超时；超时未就位也返回，不抛错——调用方按
      既有逻辑继续（注入缺失声明），只是晚了 timeout_s；
    - 只读扫描，不写文件，不发模型调用。"""
    try:
        if (not _t1_ref_citations(ctx) and not _maf_ref_md5s(ctx)
                and not _maf_ref_short_md5s(ctx)):
            return 0.0, True
        waited = 0.0
        while True:
            if _ref_citations_satisfied(ctx, workdir):
                return waited, True
            if waited >= timeout_s:
                return waited, False
            time.sleep(poll_s)
            waited += poll_s
    except Exception:
        return 0.0, False


# V89: "六项" occurrences that merely name the check itself
# ("六项完整性检查") do NOT trigger the six-item count (resume-4 r3:
# the doc's only "六项" is §6 naming this check; the old code then
# scanned the whole doc, mistook the §6 gate-enumeration list (items
# 1-4) for a six-item acceptance list, and reported items 1-4
# incomplete + 5-6 missing -- a false positive quality quoted as
# "程序报六项定义不齐", with no itemised program output anywhere on
# disk to check it against). A genuine acceptance list says 六项验收
# 标准 / 六项内容 / 以下六项, never the check's own name.
# V91: the six-item count runs ONLY on a genuine acceptance-list
# lead-in followed by a numbered 1. list in the same section
# ("六项验收标准 / 六项内容 / 以下六项" class). Every mere
# discussion/reference form ("六项检查" / "六项定义" /
# "六项误报修复" / "六项完整性判定" / "六项完整性检查") is absent
# from this list and never triggers.
_T1_SIX_ITEM_LEAD_RE = re.compile(
    r"(?:六项(?:验收标准|验收项|验收内容|内容|标准|如下)|以下六项|下列六项)")
_T1_SIX_ITEM_CHECK_NAME = "六项完整性检查"  # V89, retained: the check-name
# exclusion is subsumed by the V91 lead-in list above.


def _t1_completeness_report(text, title):
    """Program check for a T1 requirements doc (V47) with an
    itemised, JSON-serialisable report for the file (V89): the
    verdict that used to live only in one evidence-note sentence now
    lands on disk as task-<tid>-t1-completeness-r<attempt>.json, so
    the next round and quality can see exactly what was measured.
    Returns {"ok", "missing", "six_items": {"triggered", "items":
    {n: {"present", "complete", "chars"}}, "measured_from"},
    "definitions": {"required", "present": {name: bool}}}.
    The "measured_from" names the lead-in the count was taken from
    ("check-name-only" when skipped — no genuine acceptance list;
    "six-item-section" when a lead-in section was counted). V91:
    the old whole-doc "tail" fallback is gone — it scanned the
    whole doc when no six-item section was found and counted
    unrelated numbered lists (resume-5 r1/r3: discussion-only
    "六项" produced false "缺第 5/6 项" / "缺第 1–6 项", and dept
    rejected r1 on that JSON while ignoring r3's identical-shape
    one). Pure regex, no model call.
    """
    t = text or ""
    missing = []
    six = {"triggered": False, "items": {}, "measured_from": "check-name-only"}
    trig = list(_T1_SIX_ITEM_LEAD_RE.finditer(t))
    if trig:
        six["triggered"] = True
        # V47 修正：只在六项节内数项。文档前面可能另有编号列表
        # （run 2 第 3 稿“一、内容”列的是 1-4 项内容提纲，与六项
        # 验收标准形状不同；旧版取首次出现，把提纲当验收项误判）。
        # 取最后一个“六项”后、下一个“## ”标题前、且含“1.”的段。
        _tail = None
        for _m in reversed(trig):
            _cand = t[_m.end():]
            _h = re.search(r"(?m)^## ", _cand)
            if _h:
                _cand = _cand[:_h.start()]
            if re.search(r"(?m)^\s*1\.\s+", _cand):
                _tail = _cand
                break
        if _tail is None:
            # V91: a lead-in with no following numbered list is a
            # discussion of the check, not an acceptance list — the
            # count does not run.
            six["triggered"] = False
        else:
            six["measured_from"] = "six-item-section"
            starts = {}
            for m in _T1_ITEM_RE.finditer(_tail):
                n = int(m.group(1))
                if 1 <= n <= 6:
                    starts.setdefault(n, []).append(m.start())
            order = sorted(starts)
            segs = {}
            for i, n in enumerate(order):
                s = starts[n][0]
                e = starts[order[i + 1]][0] if i + 1 < len(order) else len(_tail)
                segs[n] = _tail[s:e]
            # 同一编号出现两次时（如评审员续写重述了截断的第 5 项），
            # 取首次出现；若首次不完整而后者完整，取后者。
            for n in list(segs):
                if len(starts[n]) > 1:
                    _cands = []
                    for j, _s in enumerate(starts[n]):
                        _e = starts[order[order.index(n) + 1]][0] if order.index(n) + 1 < len(order) else len(_tail)
                        _cands.append(_tail[_s:_e])
                    _ok_cands = [c for c in _cands if "判定条件" in c and "预期结果" in c]
                    if _ok_cands and ("判定条件" not in segs[n] or "预期结果" not in segs[n]):
                        segs[n] = _ok_cands[0]
            binary = any("判定条件" in s for s in segs.values())
            for n in range(1, 7):
                if n not in segs:
                    six["items"][n] = {"present": False, "complete": False, "chars": 0}
                    missing.append("缺第 %d 项" % n)
                    continue
                seg = segs[n]
                if binary:
                    _complete = "判定条件" in seg and "预期结果" in seg
                    if not _complete:
                        missing.append("第 %d 项内容不完整（缺判定条件/预期结果，疑似截断）" % n)
                else:
                    _complete = len(seg.strip()) >= 40
                    if not _complete:
                        missing.append("第 %d 项内容过短（疑似截断）" % n)
                six["items"][n] = {"present": True, "complete": bool(_complete),
                                   "chars": len(seg)}
    defs = {"required": False, "present": {}}
    if _is_handoff_task(title, t):
        defs["required"] = True
        for k in ("轮次粒度", "达限行为", "作用域"):
            defs["present"][k] = k in t
            if k not in t:
                missing.append("缺三项定义：%s" % k)
    return {"ok": not missing, "missing": missing, "six_items": six,
            "definitions": defs}


def _t1_completeness(text, title):
    """Program check for a T1 requirements doc (V47). Returns
    (ok, missing): missing names the absent/incomplete acceptance
    items and the absent handoff definitions. Pure regex, no model
    call. Scope, stated so it cannot invent requirements:
    - the six-item count applies only when the doc itself presents
      a six-item acceptance list (V91: a genuine lead-in — 六项验收标准 /
      六项内容 / 以下六项 / 下列六项 / 六项标准 / 六项如下 — followed
      by a numbered 1. list in the same section; a mere discussion of
      the check — 六项检查 / 六项定义 / 六项误报修复 / 六项完整性判定 /
      六项完整性检查 — never triggers, and a lead-in with no following
      list does not trigger either — resume-5 r1/r3); a doc without
      such a list skips the count check;
    - an item counts as complete when its segment carries both
      判定条件 and 预期结果 (this task's T1 binary format) — but
      only when the doc uses that format at all (first item carries
      判定条件）; otherwise an item counts when its segment is longer
      than 40 chars;
    - the three definitions （轮次粒度/达限行为/作用域） are required
      only when the doc is actually about handoff/max_rounds (the
      same _is_handoff_task gate as the review prompt) — a
      non-handoff T1 is never failed for missing them.
    See _t1_completeness_report for the itemised form (written to
    disk by maf_execute)."""
    r = _t1_completeness_report(text, title)
    return r["ok"], r["missing"]


_T1_REJECT_VERDICT_RE = re.compile(r"^(结论[:：])?(驳回|不通过|拒绝提交|退回重写|退回重做)")
_T1_OPINION_HEADING_RE = re.compile(r"复核意见|复核结论|审查意见|评审意见|复核报告")


def _t1_is_rejection_opinion(t):
    """V57: True when the text is a reviewer's rejection opinion, not a
    formal deliverable document (run 37 round 3: the v50 fallback took
    the reviewer's '驳回，不得提交' opinion as the T1 deliverable and
    submitted it to final review, which then failed it as '交付物实为
    复核员驳回意见'). Either signal suffices:
    (A) a short standalone rejection-verdict line ('驳回，不得提交。'
        as its own line) — a formal document never carries its own
        rejection as a verdict line;
    (B) a review-opinion heading (复核意见/复核结论/审查意见/评审意见/
        复核报告） + a rejection word (驳回/不通过） + no formal
        deliverable substance (fewer than 3 listed test cases, no
        appendix records, no signature block) — so a corrected full
        document that merely mentions a rejection in its preamble is
        not mistaken for an opinion.
    Pure, no model call."""
    s = t or ""
    for ln in s.splitlines():
        clean = ln.strip().strip("*#").strip()
        if len(clean) > 40:
            continue
        if _T1_REJECT_VERDICT_RE.match(clean) and (
                "不得提交" in clean or "不通过" in clean
                or clean.startswith("退回")):
            return True
    if _T1_OPINION_HEADING_RE.search(s) and ("驳回" in s or "不通过" in s):
        if (_t1_listed_tcs(s) < 3 and _t1_appendix_records(s) < 3
                and not _t1_has_signature(s)):
            return True
    return False


def _t1_is_review_opinion(t):
    """V65: True when the text is a reviewer's OPINION about another
    document, not a formal deliverable document — the conditional-pass
    half of the rejection guard above (run 73 r1: the reviewer output
    '复核意见（对上一版文档的复核）' with 5 correction items passed
    check 1 vacuously and the v50 fallback submitted it as the T1
    deliverable; dept review then failed it as '交付物为复核意见').
    Signals: a review-opinion heading (复核意见/复核结论/审查意见/
    评审意见/复核报告） + no formal deliverable substance (fewer than
    3 listed test cases, no appendix records, no signature block) —
    the same substance test as _t1_is_rejection_opinion (B), minus
    the rejection-word requirement, so a conditional pass ('修正 5 处
    后可用', '不可直接判通过' without the words 驳回/不通过) is
    caught too. A reviewer output that DOES carry substance (run 20:
    the reviewer wrote all content blocks correctly) is still a
    candidate — the fallback's purpose is preserved. Pure, no model
    call."""
    s = t or ""
    if not _T1_OPINION_HEADING_RE.search(s):
        return False
    return (_t1_listed_tcs(s) < 3 and _t1_appendix_records(s) < 3
            and not _t1_has_signature(s))


# V64: MAF 复核结论是否作为提交门（run 66：复核员判“不可直接判通过”
# 却没拦住本轮，部门评审放行，质量评审以另一理由驳回，三层三个结论，
# 复核层白干）。默认关闭——是否随 v64 上线由父代理定夺（涉及评审门
# 行为变化；另有 v8 指令起草在并行进行，指令侧规则须与此处口径一致，
# 不得写两套矛盾规则）。开启后：复核不通过的稿不送部门评审，直接重做，
# 诊断进下一轮反馈。以下三处（开关 + 检测 + 门）是独立可拆的一处：
# 关掉开关即回到 v63 行为，其余 v64 修复不受影响。
_MAF_REVIEWER_GATE_ENABLED = False

_MAF_REJECT_VERDICT_PHRASES = (
    "不可直接判通过", "不可判通过", "不予通过", "判定不通过", "结论不通过",
    "需改后再提交", "改后再提交", "不得进入下一评审环节", "不得提交",
    "驳回，不得提交", "退回重做", "退回重写",
    # V64 fix: run 66 r1's verdict is "综合判定**：不通过，须返工" — 判定 and
    # 不通过 are separated by Markdown + a colon, so no contiguous
    # "判定不通过" exists to match. Bare 不通过 is safe here because the
    # verdict-line guard (short line, or carries 结论/判定） still applies.
    "不通过",
)


def _maf_reviewer_rejects(text):
    """V64: True when a MAF reviewer's text carries an explicit
    non-pass verdict. A reject phrase counts when its line reads as a
    verdict (short line, or carries 结论/判定） — a passing reviewer
    quoting a reject phrase in a long explanatory sentence does not
    trip the gate. Calibrated on real reviewer texts: run 66 r3
    ('结论：不可直接判通过，需改后再提交' + '不得进入下一评审环节')
    and run 66 r1 ('综合判定：不通过，须返工') match; run 66 r2
    ('判定为合规、无编造') and run 67 T1 r2 ('T1 判定：通过') do not.
    Pure, no model call."""
    t = text or ""
    for ln in t.splitlines():
        s = ln.strip().strip("*#").strip()
        if not s:
            continue
        for ph in _MAF_REJECT_VERDICT_PHRASES:
            if ph in s:
                if len(s) <= 80 or "结论" in s or "判定" in s:
                    return True
    return False


def _maf_reviewer_gate(outputs, body_src):
    """V64: (blocked, diagnosis) — the in-round reviewer's verdict for
    a T1 doc. Only reviewer/verifier-role outputs are judged (never
    the analyst's own doc, never the deliverable body itself — the
    V50 fallback may take a reviewer output as the body, and judging
    it against itself would be nonsense). A rejection blocks
    submission: the round is retried with the diagnosis as feedback
    instead of going to dept review. Returns (False, '') when no
    reviewer rejects. Pure, no model call."""
    for o in (outputs or []):
        if (o.get("agent") or "") not in ("reviewer", "verifier"):
            continue
        t = (o.get("text") or "").strip()
        if not t or t == (body_src or "").strip():
            continue
        if _maf_reviewer_rejects(t):
            _lines = [ln.strip().strip("*#").strip() for ln in t.splitlines()
                      if any(ph in ln for ph in _MAF_REJECT_VERDICT_PHRASES)]
            return True, " / ".join(_lines[:3])[:600]
    return False, ""


_T1_COUNT_CLAIM_RE = re.compile(r"(?:所列的|共|总计|合计|列出)\s*(\d+)\s*(?:条|个)")
_T1_CASE_ID_RE = re.compile(r"\b(?:B\d+|TC-[A-Z]+-\d+|TC\d+|P\d+|N\d+)\b")
_T1_SECTION_REF_RE = re.compile(r"第\s*(\d+)\s*节|§\s*(\d+)")


def _t1_case_family(case_id):
    """(family, number) for a case id: B13 -> ("B", 13),
    TC-BOUND-03 -> ("TC-BOUND", 3), TC1 -> ("TC", 1)."""
    m = re.match(r"^(B|TC-[A-Z]+|TC|P|N)-?(\d+)$", case_id or "")
    if not m:
        return None
    return (m.group(1), int(m.group(2)))


def _t1_row_case_ids(t):
    """Case ids used as table-row labels (first cell exactly an id).
    A checklist cell that merely MENTIONS an id ('B13（N1）完整输入…')
    is a reference, not a row label."""
    out = set()
    for ln in (t or "").splitlines():
        s = ln.strip()
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if not cells:
            continue
        if _T1_CASE_ID_RE.fullmatch(cells[0]):
            out.add(cells[0])
    return out


def _t1_heading_numbers(t):
    """Section numbers declared as headings/labels: markdown headings
    ('## 3. …', '## §6 …', '#### 代码块 3（§1 根因结论）' — a §N
    named anywhere inside a heading line declares that section) and
    line-leading section labels ('§2 …', '**§1 …**')."""
    nums = set()
    for ln in (t or "").splitlines():
        s = ln.strip()
        if s.startswith("#"):
            for m in re.finditer(r"§\s*(\d+)", s):
                nums.add(int(m.group(1)))
            m = re.match(r"#{1,6}\s+§?\s*(\d+)\s*[.、\s]", s)
            if m:
                nums.add(int(m.group(1)))
            continue
        m = re.match(r"[*_]*§\s*(\d+)\b", s)
        if m:
            nums.add(int(m.group(1)))
    return nums


def _t1_template_sections(instruction_text):
    """Section numbers the instruction's T1 template enumerates
    ('§0 … §13' in the run-40 audit instruction: 'T1 文档：审计报告，
    14 节，节名固定 … §0 规则总清单 … §13 尚未解决的问题'). Only
    trusted when the §N mentions form ONE contiguous range starting
    at §0/§1 with >= 3 sections; stray cross-references or a
    two-section example return None and the template check stays
    vacuous (the run-39 classifier instruction mentions no §N)."""
    nums = set()
    for m in re.finditer(r"§\s*(\d+)", instruction_text or ""):
        nums.add(int(m.group(1)))
    if len(nums) >= 3 and min(nums) in (0, 1) and nums == set(range(min(nums), max(nums) + 1)):
        return nums
    return None


def _t1_appendix_numbers(t):
    """Section numbers declared on lines that mention 附录/Appendix.
    (S) continuity must ignore them — a future template may number an
    appendix §10 while the body runs §0–§5, and the gap §6–§9 is not a
    truncation (v58 §4.5b). Only lines the heading scan itself would
    read (markdown headings or line-leading § labels) can declare a
    number, mirroring _t1_heading_numbers."""
    nums = set()
    for ln in (t or "").splitlines():
        s = ln.strip()
        if "附录" not in s and "Appendix" not in s and "APPENDIX" not in s:
            continue
        if s.startswith("#") or re.match(r"[*_]*§\s*\d+\b", s):
            for m in re.finditer(r"§\s*(\d+)", s):
                nums.add(int(m.group(1)))
            m = re.match(r"#{1,6}\s+§?\s*(\d+)\s*[.、\s]", s)
            if m:
                nums.add(int(m.group(1)))
    return nums


def _t1_fallback_integrity(t, template_sections=None):
    """V57: integrity check for a fallback candidate (run 39 round 1:
    the v50 fallback took a reviewer output that passed check 1 while
    its head started mid-table, it claimed 17 TCs but listed 15, and
    its derivation mapping omitted B13 — check 1 is blind to all
    three, dept review passed it, quality review blocked it).
    Returns (ok, problems); problems name the defect in Chinese.
    Six sub-checks, all mechanical, no model call:
    (H) head/tail: the first non-empty line must not be a table
        fragment; the doc must not end inside an unclosed code fence,
        on a dangling connector, or with an unclosed bracket/quote;
    (C) claimed totals: a total the doc itself states for its own
        list ('所列的/共/总计/合计/列出 N 条/个') must not exceed the
        cases actually listed (_t1_listed_tcs) — the check only fails
        on INFLATION, never on under-claiming, so references to an
        external set (run 10's 14 probes) stay safe;
    (D) derivation claims: when a line claims a table derives
        completely ('派生' + '没有多出或遗漏'/'无遗漏'), every
        source case id listed as a row label must appear in the
        claim's mapping (left side of '→' when arrows are used);
    (R) references: a '第N节'/'§N' reference must resolve to a
        declared heading/label, and a case id mentioned outside a
        row label must exist as a row label somewhere in the doc;
    (S) section coverage: when the doc declares Arabic-numbered
        sections, the first must be the template's first (§0 or §1)
        and the numbers must run without gaps (run 40 round 2: only
        §7续–§13 — the head is gone; run 39 round 1: starts at §3).
        Vacuous when the doc declares no numbered sections (R20
        uses Chinese-numeral headings 一/二/三/四）;
    (T) template coverage: when the instruction enumerates the T1
        template's sections (run 40: §0–§13) AND the candidate
        declares numbered sections, the candidate must contain all
        of them (run 40 round 3 analyst: §0–§5 only, §6–§13
        missing — contiguous, so (S) alone cannot see it).
    Only the fallback path calls this; a doc that passes check 1 as
    the FIRST output is never screened here (its judge is review)."""
    s = t or ""
    problems = []
    lines = [ln for ln in s.splitlines() if ln.strip()]
    if not lines:
        return False, ["文档为空"]
    # (H) head: first non-empty line must not be a table fragment.
    first = lines[0].strip()
    if first.startswith("|") or ("|" in first and first.endswith("|")):
        problems.append("文档头部疑似截断：首行是表格残句")
    # (H) tail: unclosed code fence, dangling connector, bare separator,
    # unclosed bracket/quote in the last line (run 40 round 3: the
    # 996-char opinion ends '3. `skills/project_phases/`（§3 对' —
    # a dangling preposition AND an unclosed bracket).
    if s.count("```") % 2 == 1:
        problems.append("文档结尾疑似截断：代码块未闭合")
    last = lines[-1].strip()
    if last.endswith(("，", "、", "；", "：", "（", "“", "‘", "《",
                      "对", "和", "及", "或", "与", "在", "为", "是")):
        problems.append("文档结尾疑似截断：末行以未完成连接符结束")
    if last.count("（") > last.count("）") or last.count("“") > last.count("”"):
        problems.append("文档结尾疑似截断：末行括号/引号未闭合")
    if re.match(r"^\|[\s\-|:]+\|$", last):
        problems.append("文档结尾疑似截断：末行是孤立的表格分隔行")
    # (C) claimed totals vs listed cases.
    listed = _t1_listed_tcs(s)
    for m in _T1_COUNT_CLAIM_RE.finditer(s):
        claimed = int(m.group(1))
        if claimed > listed:
            problems.append("声称 %d 条用例，实列 %d 条" % (claimed, listed))
            break
    # (D) derivation claims must cover every source case id.
    row_ids = _t1_row_case_ids(s)
    for ln in s.splitlines():
        if "派生" not in ln:
            continue
        if not ("没有多出或遗漏" in ln or "无遗漏" in ln or "没有遗漏" in ln):
            continue
        if "→" in ln:
            left_ids = set(re.findall(r"(B\d+|TC-[A-Z]+-\d+|TC\d+|P\d+|N\d+)\s*→", ln))
            left_fams = set()
            for cid in left_ids:
                fam = _t1_case_family(cid)
                if fam:
                    left_fams.add(fam[0])
            for cid in sorted(row_ids):
                fam = _t1_case_family(cid)
                if fam and fam[0] in left_fams and cid not in left_ids:
                    problems.append("%s 在边界用例表中有，但未纳入 TC 断言映射" % cid)
        else:
            claim_ids = set(_T1_CASE_ID_RE.findall(ln))
            fams_in_claim = set()
            for cid in claim_ids:
                fam = _t1_case_family(cid)
                if fam:
                    fams_in_claim.add(fam[0])
            for cid in sorted(row_ids):
                fam = _t1_case_family(cid)
                if fam and fam[0] in fams_in_claim and cid not in claim_ids:
                    problems.append("%s 在用例表中有，但派生声明未覆盖" % cid)
        break
    # (R) references must resolve.
    headings = _t1_heading_numbers(s)
    for m in _T1_SECTION_REF_RE.finditer(s):
        num = int(m.group(1) or m.group(2))
        if num not in headings:
            problems.append("引用的第%d节不存在" % num)
            break
    for m in _T1_CASE_ID_RE.finditer(s):
        cid = m.group(0)
        if cid not in row_ids:
            # A case id inside the derivation-mapping line itself is a
            # claim about the mapping, not a reference to a row; the
            # (D) check above already judges it. Anywhere else, an
            # id with no row is a dangling reference (run 39 round 2:
            # 'B13（N1）…' in the check table, but this doc has no B13).
            problems.append("引用的用例 %s 不存在" % cid)
            break
    # (S) section coverage: when the doc declares Arabic-numbered
    # sections, the first must be the template's first (§0 or §1)
    # and the numbers must run without gaps. Vacuous when the doc
    # declares no numbered sections (R20 uses Chinese numerals).
    nums = _t1_heading_numbers(s)
    if nums:
        # V58: appendix-declared numbers do not count for continuity —
        # a template may number an appendix §10 while the body runs
        # §0–§5 (the §6–§9 gap is not a truncation). (T) below still
        # uses the full set: an appendix section does not satisfy a
        # template body section.
        _body_nums = nums - _t1_appendix_numbers(s)
        if _body_nums:
            first = min(_body_nums)
            if first not in (0, 1):
                problems.append("文档缺少模板起始节（首节为第%d节，疑似头部截断）" % first)
            for n in range(first, max(_body_nums) + 1):
                if n not in _body_nums:
                    problems.append("模板节号不连续（缺少第%d节）" % n)
                    break
        # (T) template coverage: the instruction enumerates the
        # template's sections (run 40: §0–§13) and this candidate
        # declares numbered sections — it must contain all of them.
        if template_sections:
            missing = sorted(set(template_sections) - nums)
            if missing:
                problems.append("缺少指令模板%s（指令要求 %d 节）" % (
                    "、".join("第%d节" % m for m in missing), len(template_sections)))
    return (not problems), problems


def _t1_fallback_deliverable(outputs, title, body_src, instruction_text=None, ref_root=None):
    """V50: T1 deliverable fallback (gap-4 scoped to the check-1
    path). Returns (deliverable_text, fallback_note). When the first
    named agent's T1 doc fails check 1, a later named output from
    the same round that DOES pass check 1 becomes the deliverable
    (run 20: the analyst could not copy verbatim, while the reviewer
    in the same round wrote all four content blocks correctly). The
    gate is check 1 itself: a reviewer output that fails check 1
    (run 18's from-scratch function, run 19's todo plan) is never
    taken. V57: a candidate is taken ONLY when it is a formal
    deliverable document that passes check 1 IN FULL — it passes
    _t1_content_presence, it is NOT a reviewer's rejection opinion
    (run 37 round 3: the opinion '驳回，不得提交' passed the content
    check vacuously and was submitted to final review as the
    deliverable), and — when the instruction / ref tree are supplied
    — it passes the TC-table gate and the citation check — and it
    passes the V57 integrity check (_t1_fallback_integrity: head/tail
    present, claimed totals match listed counts, derivation claims
    cover every source case, referenced sections/cases exist, the
    template's sections are all present). V65: it is also NOT a
    reviewer's opinion in any form — _t1_is_review_opinion blocks
    conditional-pass opinions too (run 73 r1: '修正 5 处后可用' style,
    no rejection word, vacuum-passed check 1, submitted as the
    deliverable). When
    no candidate qualifies, the first output is returned unchanged
    and the check-1 gates downstream raise _T1ContentMissingError:
    the execution fails loudly instead of substituting an opinion
    or a truncated, self-contradictory document.
    Only applies to T1 requirements docs (title contains
    需求与验收标准）; other tasks always keep the first output."""
    if not body_src or not _is_doc_task(title) or "需求与验收标准" not in (title or ""):
        return body_src, ""
    ok, missing = _t1_content_presence(body_src)
    if ok:
        return body_src, ""
    # V57: the instruction's T1 template section set (if the
    # instruction enumerates it, e.g. run 40's §0–§13) — the
    # integrity check requires a numbered-section candidate to
    # cover all of it.
    _template_sections = _t1_template_sections(instruction_text)
    for o in outputs or []:
        if not (o.get("agent") or ""):
            continue
        ot = (o.get("text") or "").strip()
        if not ot or ot == body_src:
            continue
        if _t1_is_rejection_opinion(ot):
            continue
        if _t1_is_review_opinion(ot):
            continue
        rok, _rmissing = _t1_content_presence(ot)
        if not rok:
            continue
        if instruction_text is not None:
            _tok, _tm = _t1_tc_table_gate(ot, instruction_text)
            if not _tok:
                continue
        if ref_root is not None:
            _cok, _cf = _t1_citation_check(ot, ref_root, instruction_text)
            if not _cok:
                continue
        _iok, _iproblems = _t1_fallback_integrity(ot, _template_sections)
        if not _iok:
            continue
        note = ("\n（程序处理：首位输出未通过 T1 内容在场检查（缺：%s），"
                "取同轮复核员输出为交付物——其四项内容齐全）" % "；".join(missing))
        return ot, note
    return body_src, ""


def _empty_reply_diag_summary(diags):
    """V55: summarize run_mode empty-reply diagnostics into one evidence
    note. One segment per empty reply: agent (model), thinking tokens
    vs the cap, finish_reason, completion. Guarded: any failure returns
    "" so diagnostics never break evidence building; no diagnostics
    returns "" (behavior identical to v54)."""
    try:
        parts = []
        for d in (diags or []):
            if not isinstance(d, dict):
                continue
            rt = d.get("reasoning_tokens")
            rt_s = ("%d" % rt) if isinstance(rt, int) else "未知"
            mt = d.get("max_tokens")
            mt_s = ("%d" % mt) if isinstance(mt, int) else "未知"
            if d.get("max_tokens_defaulted"):
                mt_s += "（默认）"
            ct = d.get("completion_tokens")
            ct_s = ("%d" % ct) if isinstance(ct, int) else "未知"
            seg = "%s（%s）思考 %s token / 上限 %s，finish_reason=%s，completion %s" % (
                d.get("agent") or "未知", d.get("model") or "未知", rt_s, mt_s,
                d.get("finish_reason") or "未知", ct_s)
            # V55b：重试失败要进证据，不能只留在诊断文件里。
            if d.get("retry_error"):
                seg += "，重试失败：%s" % d["retry_error"]
            parts.append(seg)
        return ("；空回复诊断：" + "；".join(parts)) if parts else ""
    except Exception:
        return ""


def _small_text_diag_summary(diags):
    """V58: summarize run_mode small-text diagnostics into one evidence
    note. One segment per flagged reply: agent (model), completion vs
    landed text chars, chars/completion ratio, finish_reason,
    reasoning_details presence. FACTS only — no verdict: a reviewer
    writing one line after long thinking is normal behaviour, and a
    ratio threshold would false-positive normal short verdicts
    (run 40/46: the 8,192→996/2,079-char reviewer replies). Guarded
    like _empty_reply_diag_summary."""
    try:
        parts = []
        for d in (diags or []):
            if not isinstance(d, dict):
                continue
            ct = d.get("completion_tokens")
            ct_s = ("%d" % ct) if isinstance(ct, int) else "未知"
            tc = d.get("text_chars")
            tc_s = ("%d" % tc) if isinstance(tc, int) else "未知"
            ratio = d.get("chars_per_completion_token")
            ratio_s = ("%.2f" % ratio) if isinstance(ratio, (int, float)) else "未知"
            seg = ("%s（%s）completion %s→落盘 %s 字（%s 字/token），finish_reason=%s，reasoning_details=%s" % (
                d.get("agent") or "未知", d.get("model") or "未知", ct_s, tc_s, ratio_s,
                d.get("finish_reason") or "未知",
                "有" if d.get("has_reasoning_details") else "无"))
            parts.append(seg)
        return ("；小落盘诊断：" + "；".join(parts)) if parts else ""
    except Exception:
        return ""


def _build_continuation_prompt(task_title, truncated_text, ctx, workdir,
                               first_name="", first_text=""):
    """V65: the truncation-continuation prompt (run 69: the old prompt
    carried only the truncated draft + the instruction text, no ref/
    full text — the r2 analyst continued with no source material and
    rewrote §8–§13 from scratch, inventing a §13 block. The ref/
    block is the same material the initial MAF prompt gets, so the
    continuation sees exactly what the first round saw. When the
    instruction cites no ref/ file the block is empty and the prompt
    is byte-identical to the v64 one. Pure, no model call.
    V67: the block is the BUDGETED _maf_ref_block (v66 tiers), not the
    full _maf_ref_injection — the v65 full injection diverged from the
    v66 first round (which is budgeted) and made continuations
    unbudgeted and expensive (run 73: a continuation burned 13,173
    tokens). The base for the budget is this continuation prompt
    itself (truncated draft + instruction + first doc); small ref sets
    still land in the "full" tier, byte-identical to v65."""
    # v95 item 7: send only the draft tail, not the whole draft.
    _draft = truncated_text or ""
    _is_tail = len(_draft) > _MAF_CONTINUATION_TAIL_CHARS
    if _is_tail:
        _draft = _draft[-_MAF_CONTINUATION_TAIL_CHARS:]
    _draft_note = ("的末尾部分（最后 %d 字，断点就在末尾；此前内容已完成，不要重写、不要复述）"
                   % _MAF_CONTINUATION_TAIL_CHARS) if _is_tail else ""
    _cont_ctx = ("\n\n本次任务的指令原文（续写时可据此比对，不得凭空断言未见过的内容）：\n%s"
                 % (ctx or ""))
    if first_text and first_name:
        _cont_ctx += "\n\n被复核的文档全文（续写核对表时据此比对）：\n%s" % first_text
    _base = ("以下是你在写“%s”时被输出上限截断的未完成稿%s（在末尾处中断，未写完）：\n%s\n\n"
             "请从断点处继续写完这份文档：只输出缺失的剩余内容，不要重写已有部分；"
             "写完后自然结束。%s" % (task_title, _draft_note, _draft, _cont_ctx))
    _ref_block, _ref_mode = _maf_ref_block(ctx, workdir, _base)
    if _ref_block:
        _cont_ctx += "\n\n" + _ref_block
    return ("以下是你在写“%s”时被输出上限截断的未完成稿%s（在末尾处中断，未写完）：\n%s\n\n"
            "请从断点处继续写完这份文档：只输出缺失的剩余内容，不要重写已有部分；"
            "写完后自然结束。%s" % (task_title, _draft_note, _draft, _cont_ctx))


# V80: MAF 续写拼接修复（run 96 根因）。v79 的 maf_execute 把截断稿与续写
# 文本无条件字符串拼接；模型不守“不要重写已有部分”时，续写会从断点前
# 的某处重发，拼接后同一断言出现两次（run 96 r2：TC3-4 先在“（promise
# 测试生”处截断、随即又完整重复一遍），质量门正确判 fail；r3 的续写
# 还在同一处再次截断，驱动却照单提交了一份尾部未写完的文档。
# 修复分两件：重叠感知拼接 + 合并后完整性自检；自检不过时 raise
# _TruncatedOutputError（不提交仍截断的文档，失败原因进下一轮）。

_MAF_SPLICE_MIN_OVERLAP = 10
_MAF_SPLICE_TAIL_CHARS = 4000
# v95 item 7 (run 100 resume-7 r1): the continuation prompt re-sent the
# WHOLE truncated draft (~25,000 chars) + the full instruction + the
# reviewed doc + the ref block (67,885 tokens) and STILL truncated at
# the same cap -- the tail was never reached. A continuation only needs
# the breakpoint neighbourhood: the last _MAF_CONTINUATION_TAIL_CHARS
# chars of the draft (2x the splice anchor window, so the overlap
# anchor the merger needs is always inside the prompt). The instruction
# / reviewed doc / ref block are unchanged (run 69: a continuation
# with no source material invents content). Short drafts (<= tail) are
# sent whole, byte-identical to before.
_MAF_CONTINUATION_TAIL_CHARS = 8000
_MAF_SPLICE_MAX_JUNK = 3
# V89: 锚点必须落在断点附近（resume-4 r2：17 字匹配落在原稿末尾前
# 657 字处，那是附录表里重复出现的文件名，不是续写重发；旧算法按最
# 长匹配拼在那里，切掉了 657 字好文本，随后自检又以“重叠段出现 3 次”
# 判合并失败——一次失败里两个错）。真正的重发一定与断点重叠：匹配段
# 须在原稿末尾前 _MAF_SPLICE_MAX_RESTART_DISTANCE 字内结束（resume-4
# r3 的真重发：重叠 30 字，restart_distance 0；v80 远处重发单测：
# 重叠 13 字，restart_distance 4）。另留一条长匹配通道（重叠
# >= _MAF_SPLICE_MIN_LONG_OVERLAP）：100 字逐字相同不是巧合，远处
# 的唯一长重发仍可拼（歧义时自检 (d) 兜底）。
_MAF_SPLICE_MAX_RESTART_DISTANCE = 64
_MAF_SPLICE_MIN_LONG_OVERLAP = 100
# V89: 半词截断的缝合（resume-4 r2：原稿断在 “…ref/repro_t”，续写以
# “repro_t1_regex.py…” 开头——两者只共享 7 字后缀 “repro_t”，低于
# 10 字下限，旧算法拼不上）。后缀修复：续写开头与原稿尾部共享的
# 最长后缀（>= _MAF_SPLICE_MIN_SUFFIX_OVERLAP 字）即为断词缝合点，
# 只去重叠部分，不切原稿尾巴。
_MAF_SPLICE_MIN_SUFFIX_OVERLAP = 4
# 续写开头可能带上的 stray 标点（r3 续写开头的孤立反引号；合成用例
# 的 "["、'"'）。只跳标点，不跳汉字/字母——干净续写的第一字若是实
# 义字，绝不因“跳过”而误拼。
_MAF_SPLICE_JUNK_CHARS = set("`\"'\u201c\u201d\u2018\u2019[](){}")


def _maf_merge_continuation(original, continuation):
    """Overlap-aware splice of a truncated MAF output with its continuation.

    Returns (merged_text, info); info keys: spliced (bool),
    overlap_chars (int), restart_distance (int), skipped_junk (int),
    overlap_span (str, the re-emitted span that was deduped),
    anchor_kind (str: "breakpoint" | "long" | "suffix" | "none").

    Anchor selection (V89: resume-4 r2): try skipping 0..3 leading
    junk punctuation chars of the continuation; for each, find the
    LONGEST prefix of the remainder that is a genuine re-emission --
    i.e. its rightmost occurrence in the original's last 4000 chars
    ENDS within _MAF_SPLICE_MAX_RESTART_DISTANCE chars of the
    original's end (it overlaps the breakpoint), or the match is at
    least _MAF_SPLICE_MIN_LONG_OVERLAP chars (a long verbatim match
    is not a coincidence). A short match ending far from the
    breakpoint is a repeated phrase elsewhere in the doc, never an
    anchor: splicing there would cut good tail text (r2: 17 chars,
    657 chars from the end). Take the skip with the longest match
    (ties: smallest skip); splice only when the match is >=
    _MAF_SPLICE_MIN_OVERLAP chars. When no such anchor exists, try
    the suffix repair: the longest continuation prefix that IS a
    suffix of the original (a mid-word cut, e.g. original ends
    "...ref/repro_t", continuation starts "repro_t1_regex.py...").
    Otherwise plain concatenation (a genuine continuation).
    Pure, no model call.
    """
    original = original or ""
    continuation = continuation or ""
    if not continuation:
        return original, {"spliced": False, "overlap_chars": 0,
                          "restart_distance": 0, "skipped_junk": 0,
                          "overlap_span": "", "anchor_kind": "none"}
    tail = original[-_MAF_SPLICE_TAIL_CHARS:]
    tail_base = len(original) - len(tail)
    best = None  # (overlap, -skip, skip, restart, restart_dist, kind)
    for skip in range(0, _MAF_SPLICE_MAX_JUNK + 1):
        if skip and continuation[skip - 1] not in _MAF_SPLICE_JUNK_CHARS:
            break
        rest = continuation[skip:]
        if not rest:
            break
        for length in range(min(len(rest), len(tail)),
                            _MAF_SPLICE_MIN_OVERLAP - 1, -1):
            at = tail.rfind(rest[:length])
            if at < 0:
                continue
            restart = tail_base + at
            restart_dist = len(original) - (restart + length)
            if (restart_dist <= _MAF_SPLICE_MAX_RESTART_DISTANCE
                    or length >= _MAF_SPLICE_MIN_LONG_OVERLAP):
                kind = ("breakpoint" if restart_dist <= _MAF_SPLICE_MAX_RESTART_DISTANCE
                        else "long")
                cand = (length, -skip, skip, restart, restart_dist, kind)
                if best is None or cand[:2] > best[:2]:
                    best = cand
                break
    if best is not None:
        overlap, _neg_skip, skip, restart, restart_dist, kind = best
        span = continuation[skip:skip + overlap]
        merged = original[:restart] + continuation[skip:]
        return merged, {"spliced": True, "overlap_chars": overlap,
                        "restart_distance": restart_dist, "skipped_junk": skip,
                        "overlap_span": span, "anchor_kind": kind}
    # V89 suffix repair: a mid-word cut shares only a short suffix
    # with the breakpoint (below _MAF_SPLICE_MIN_OVERLAP, so the
    # anchor search above could not take it). The longest prefix of
    # the continuation that is a suffix of the original is the seam;
    # splicing there drops only the overlapped prefix, never tail.
    stripped = original.rstrip()
    best_suf = None  # (length, -skip, skip)
    for skip in range(0, _MAF_SPLICE_MAX_JUNK + 1):
        if skip and continuation[skip - 1] not in _MAF_SPLICE_JUNK_CHARS:
            break
        rest = continuation[skip:]
        if not rest:
            break
        for k in range(min(len(rest), len(stripped)),
                       _MAF_SPLICE_MIN_SUFFIX_OVERLAP - 1, -1):
            if stripped.endswith(rest[:k]):
                cand = (k, -skip, skip)
                if best_suf is None or cand[:2] > best_suf[:2]:
                    best_suf = cand
                break
    if best_suf is not None:
        k, _neg_skip, skip = best_suf
        span = continuation[skip:skip + k]
        merged = stripped[:len(stripped) - k] + continuation[skip:]
        return merged, {"spliced": True, "overlap_chars": k,
                        "restart_distance": 0, "skipped_junk": skip,
                        "overlap_span": span, "anchor_kind": "suffix"}
    return original + continuation, {"spliced": False, "overlap_chars": 0,
                                     "restart_distance": 0, "skipped_junk": 0,
                                     "overlap_span": "", "anchor_kind": "none"}


_TC_HEADER_RE = re.compile(r"\*\*TC\d+-\d+\*\*")


def _maf_merged_text_complete(text, info):
    """Tail-scoped structural self-check on a MERGED continuation text.

    Returns (ok, reasons). Deliberately NOT whole-document parity:
    whole-doc backtick/bracket counting false-positives on approved
    docs (run 95 r3, reviewer-approved, has 145 backticks — odd —
    and 14 "[" vs 15 "]"). Checks only:
      (a) the last non-blank line does not end inside an unclosed
          inline-code span (odd backticks on that line) or an
          unclosed "[" on that line;
      (b) no triple-backtick fence is left unclosed;
      (c) no numbered TC header "**TCn-m**" occurs twice;
      (d) when a splice happened, the spliced overlap span occurs
          exactly once in the merged text.
    A prose mid-word cut (run 96 r1 ends "先在实例里复现 v") is NOT
    failed: the observed reviewer behaviour passes such docs.
    Pure, no model call.
    """
    reasons = []
    text = text or ""
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if lines:
        last = lines[-1]
        if last.count("`") % 2 == 1:
            reasons.append("末行未闭合行内代码（反引号不成对）")
        if last.count("[") > last.count("]"):
            reasons.append("末行未闭合 [ 括号")
    if text.count("```") % 2 == 1:
        reasons.append("代码围栏 ``` 未闭合")
    headers = _TC_HEADER_RE.findall(text)
    seen = set()
    for h in headers:
        if h in seen:
            reasons.append("TC 标题 %s 重复出现" % h)
            break
        seen.add(h)
    if info and info.get("spliced"):
        span = info.get("overlap_span") or ""
        # V89: the uniqueness check applies only to breakpoint/long
        # anchors (>= 10 chars). A suffix anchor is a short mid-word
        # seam (resume-4 r2: "repro_t", 7 chars) -- it occurs as a
        # substring of longer words elsewhere in the doc (the filename
        # "repro_t1_regex.py" in the appendix table), so a global
        # count is meaningless there; the suffix splice cannot
        # duplicate content by construction (it drops only the
        # overlapped prefix, the original's tail is untouched).
        # info without anchor_kind (pre-V89 callers) keeps the old
        # behaviour.
        if (info.get("anchor_kind", "breakpoint") != "suffix"
                and span and text.count(span) != 1):
            reasons.append("拼接重叠段出现 %d 次（应为 1 次）" % text.count(span))
    return (not reasons), reasons


_MAF_TIMEOUT_RETRIES = 2  # v83: 每轮执行里 0-token MAF 编排超时
# 不计振重试的上限（run 99：r1/r3 两次 0-token 超时各烧一振，
# 三振里只剩一振给内容失败）。超限后失败按原样计振、结束本轮。


def _is_zero_token_timeout_error(exc):
    """V83: is this a 0-token MAF orchestration timeout (run 99 r1/r3:
    APITimeoutError, metered total 0, no output, no files landed)?
    Such a failure is infrastructure jitter, not a content failure --
    it must not burn one of the three strikes. ALL of these must
    hold: a MafError whose message names the timeout, not marked
    non_retryable (workflow-cap failures carry that flag), .used is
    0, and no settled tokens are recoverable from the message
    (_token_cap_settled_tokens is 0, which excludes cap failures
    that did settle a meter total). Pure check, no model call."""
    if exc is None:
        return False
    if not isinstance(exc, maf.MafError):
        return False
    if getattr(exc, "non_retryable", False):
        return False
    if (getattr(exc, "used", 0) or 0) != 0:
        return False
    if _token_cap_settled_tokens(exc):
        return False
    msg = str(exc or "")
    return "Request timed out" in msg or "APITimeoutError" in msg


# V89: 续写终稿重新复核（resume-4 r3：工作流内的复核员审的是截断前
# 版本，续写拼出的终稿从未被复核，quality 以“续写未复核”驳回——复核
# 员稿四次都不是对终稿的复核）。合并成功后，复核员须以终稿全文为准
# 再复核一次；复核文本落盘、结论进证据。复核失败（调用失败/返回空）
# 时本轮失败（执行失败，重试整轮），绝不提交未经复核的终稿。复核
# 结论是否拦提交，仍走已有的 _MAF_REVIEWER_GATE_ENABLED 开关（默认
# 关）：复核本身必做，拦不拦由开关定——复核员的诊断进证据与下一轮
# 反馈，部门/质量评审据此判。
# v95 item 6 (run 100 resume-7 r1): the re-review prompt carries the
# whole merged doc (~11,565 prompt tokens) and the verdict + itemised
# issues need ~5,000 completion tokens (r1's successful retry used
# 4,978) -- the 4096 cap is below the reply the task needs, so the
# first try deterministically hits length/empty and only the retry
# (which gateway.ask doubles internally) lands it. Raise the base to
# 8192 and double the retry cap to 16384, so the first try usually
# lands and the retry has genuinely larger headroom.
_MAF_REREVIEW_MAX_TOKENS = 8192


def _build_rereview_prompt(merged_text):
    """V89: the re-review prompt for a merged continuation doc. The
    verdict line comes FIRST (通过/不通过） so a capped reply still
    carries the verdict. Pure, no model call."""
    return ("以下是续写合并后的终稿全文。此前本轮复核意见针对的是截断前版本，"
            "现以终稿全文为准重新复核（只审终稿，不审旧片段；续写部分与原稿"
            "衔接处须逐项核对，不得只复述原复核结论）。请先给结论（通过/不通过），"
            "再逐项列出问题与修正结论；只引用你见过的文件，没有见过的文件不要"
            "写出路径。\n\n终稿全文：\n%s" % (merged_text or ""))


def _maf_rereview_merged(agents, merged_text, pid):
    """V89: run the reviewer agent once against the merged final doc.
    Returns (text, used_tokens). Raises RuntimeError when no reviewer
    spec exists in `agents` or the call fails / returns empty after
    one retry (bounded: at most 2 gateway.ask calls -- the first at
    the base cap, the retry doubled, like the continuation) -- the
    caller fails the round instead of submitting an unreviewed merged
    doc."""
    _rspec = None
    for _sp in (agents or []):
        if (_sp.get("name") or "") in ("reviewer", "verifier"):
            _rspec = _sp
            break
    if _rspec is None:
        raise RuntimeError("续写终稿无法重新复核：agent 列表中没有复核员（reviewer/verifier）")
    _instructions = (_rspec.get("instructions") or ""
                     or _MAF_ROLE_INSTRUCTIONS.get(_rspec.get("name") or "", ""))
    _prompt = (_instructions + "\n\n" + _build_rereview_prompt(merged_text)
               if _instructions else _build_rereview_prompt(merged_text))
    _rtext, _rused, _rerr = "", 0, None
    for _try in range(2):
        # v95 item 6: the retry doubles the cap. The old code retried
        # at the same 4096, so a cap-starved first try was retried at
        # the same starved cap.
        _cap = _MAF_REREVIEW_MAX_TOKENS * (2 if _try else 1)
        try:
            _rtext, _rused = gateway.ask(
                _prompt, model=_rspec.get("model"), project_id=pid,
                role="reviewer", max_tokens=_cap)
            _rerr = None
        except Exception as _e:
            _rtext, _rused, _rerr = "", 0, _e
        if (_rtext or "").strip():
            break
    if _rerr is not None:
        raise RuntimeError("续写终稿重新复核失败（已重试 1 次；%s），不提交未经复核的终稿" % _rerr)
    if not (_rtext or "").strip():
        raise RuntimeError("续写终稿重新复核返回空（已重试 1 次），不提交未经复核的终稿")
    return _rtext, _rused


def _build_fillin_prompt(draft_text, results_block):
    """v97 item 1: the fill-in prompt for the analyst. The analyst's
    draft carries real on-demand read markers ([读文件:…] etc.)
    whose results the driver has now executed; this prompt asks the
    same analyst model to fill every placeholder with the executed
    results and return the COMPLETE final draft (not a summary, not
    a note). Pure, no model call."""
    return ("以下是你本轮提交的终稿草稿，其中带有按需读取标记（[读文件:…]、"
            "[查函数:…]、[搜:…]、[查日志:…]、[查任务:…]、[查Git:…]）。驱动已"
            "代你执行了其中的真实读取请求，取回结果如下（每项结果已注明对应的"
            "请求；格式范例的字面量未执行，不在其中）。\n\n"
            "请把草稿中的每个占位标记替换为真实取回的内容（行号、md5、函数定义、"
            "日志行均按结果原文填写，不得改写、不得编造、不得留待填占位），然后"
            "返回完整的终稿全文——不是说明、不是摘要、不是修改清单，是可直接提交"
            "的终稿本身。未被读取结果覆盖的占位如仍无法填写，须如实写明“未核实”"
            "并说明原因，不得虚构。\n\n"
            "【读取结果】\n%s\n\n【草稿全文】\n%s"
            % (results_block, draft_text))


def _build_fillin_rereview_prompt(filled_text):
    """v97 item 1: the re-review prompt for a filled draft. The
    verdict line comes FIRST (通过/不通过） so a capped reply still
    carries the verdict. Pure, no model call."""
    return ("以下是回填后的终稿全文：此前本轮复核意见针对的是占位未填的"
            "草稿，现以回填后的终稿全文为准重新复核（只审终稿，不审旧"
            "片段；回填处须逐项核对读取结果原文，不得只复述原复核结论）。"
            "请先给结论（通过/不通过），再逐项列出问题与修正结论；只引用"
            "你见过的文件，没有见过的文件不要写出路径。\n\n终稿全文：\n%s"
            % (filled_text or ""))


def _maf_rereview_filled(agents, filled_text, pid):
    """v97 item 1: run the reviewer agent once against the filled
    final doc. Returns (text, used_tokens). Raises RuntimeError when
    no reviewer spec exists in `agents` or the call fails / returns
    empty after one retry (bounded: at most 2 gateway.ask calls --
    the first at the base cap, the retry doubled, like the
    continuation re-review). The caller (maf_execute) treats a
    failure as best-effort: it keeps the original reviewer text and
    notes the miss, instead of failing the round -- the filled draft
    itself still goes to the real dept/quality gate."""
    _rspec = None
    for _sp in (agents or []):
        if (_sp.get("name") or "") in ("reviewer", "verifier"):
            _rspec = _sp
            break
    if _rspec is None:
        raise RuntimeError("回填终稿无法重新复核：agent 列表中没有复核员（reviewer/verifier）")
    _instructions = (_rspec.get("instructions") or ""
                     or _MAF_ROLE_INSTRUCTIONS.get(_rspec.get("name") or "", ""))
    _prompt = (_instructions + "\n\n" + _build_fillin_rereview_prompt(filled_text)
               if _instructions else _build_fillin_rereview_prompt(filled_text))
    _rtext, _rused, _rerr = "", 0, None
    for _try in range(2):
        # v95 item 6: the retry doubles the cap. The old code retried
        # at the same 4096, so a cap-starved first try was retried at
        # the same starved cap.
        _cap = _MAF_REREVIEW_MAX_TOKENS * (2 if _try else 1)
        try:
            _rtext, _rused = gateway.ask(
                _prompt, model=_rspec.get("model"), project_id=pid,
                role="reviewer", max_tokens=_cap)
            _rerr = None
        except Exception as _e:
            _rtext, _rused, _rerr = "", 0, _e
        if (_rtext or "").strip():
            break
    if _rerr is not None:
        raise RuntimeError("回填终稿重新复核失败（已重试 1 次；%s），不提交未经复核的终稿" % _rerr)
    if not (_rtext or "").strip():
        raise RuntimeError("回填终稿重新复核返回空（已重试 1 次），不提交未经复核的终稿")
    return _rtext, _rused


def _maf_execute_with_timeout_retry(pid, tid, ctx, mode, agents, prompt,
                                    manager=None, attempt=1):
    """V83: run maf_execute, retrying a 0-token orchestration timeout
    WITHOUT consuming the attempt (see _is_zero_token_timeout_error),
    at most _MAF_TIMEOUT_RETRIES times. A third consecutive timeout
    is re-raised (marked as retries-exhausted) so the caller's
    attempt loop counts it as the strike and stops after its own
    limit -- the bound is load-bearing: without it a dead relay would
    loop forever inside one attempt. Each retry is a fresh
    maf_execute call (fresh budget reservation, fresh relay call);
    a retry that succeeds returns its result with a note in detail
    so the step record shows the timeouts happened."""
    retries = 0
    while True:
        try:
            evidence, used, detail = maf_execute(
                pid, tid, ctx, mode, agents, prompt, manager=manager,
                attempt=attempt)
        except Exception as e:
            if (_is_zero_token_timeout_error(e)
                    and retries < _MAF_TIMEOUT_RETRIES):
                retries += 1
                continue
            if retries and _is_zero_token_timeout_error(e):
                raise maf.MafError(
                    "%s（v83：已用尽 %d 次不计振超时重试）"
                    % (e, _MAF_TIMEOUT_RETRIES)) from None
            raise
        if retries:
            detail = "%s（MAF 编排超时不计振重试 ×%d 后成功）" % (detail, retries)
        return evidence, used, detail


_MAF_SIMULATED_REVIEW_RE = re.compile(r"（模拟）|模拟的?\s*(输出|grep|核对|复核|结果)")


def _maf_simulated_review_match(outputs):
    """v95 item 3: the first simulated-evidence marker in a reviewer /
    verifier output, or "". A reviewer that labels its own grep output
    as simulated ("输出（模拟）") fabricated the evidence (run 100
    resume-7 r2: the reviewer "reviewed" a nonexistent analyst-r4.txt
    file with self-labelled simulated grep output). The pattern is
    deliberately narrow: a legitimate "模拟测试" (a real simulated test
    run) does not match, and only reviewer/verifier outputs are
    scanned -- an analyst doc describing a simulation is unaffected.
    Pure, no model call."""
    for _o in (outputs or []):
        if (_o.get("agent") or "") not in ("reviewer", "verifier"):
            continue
        _m = _MAF_SIMULATED_REVIEW_RE.search(_o.get("text") or "")
        if _m:
            return _m.group(0)
    return ""


def _maf_fillin_analyst_markers(res, agents, pid, tid, mode, workdir, attempt,
                                protected_text=None):
    """v97 item 1 (run 100 resume-9, head cause): execute the first
    named agent's output markers and fill its draft. The
    instruction-embedded reads (v96) only cover requests the
    coordinator wrote into the instruction; the analyst's draft
    carries its own real markers ([读文件:真实路径] / [搜:真实串])
    which had NO execution path, so three rounds submitted "honest
    but unfinished" drafts and dept rejected them for unfilled
    placeholders. This step: (a) scans the first named agent's draft
    for real (non-placeholder) markers, (b) executes them via the
    shared executor, (c) asks the SAME analyst model once (bounded:
    at most 1 fill-in per attempt, 2 gateway.ask tries) to fill the
    placeholders with the executed results and return the complete
    final draft, (d) replaces the draft in res["outputs"] and
    re-runs the reviewer on the filled draft (best-effort: a failed
    re-review keeps the original reviewer text and is noted, it
    never fails the round -- the filled draft still goes to the real
    dept/quality gate). Returns (info, note, used_tokens): info is a
    dict when a fill-in was adopted (None otherwise); note is a
    human-readable line for the evidence ("" when adopted or when
    nothing needed filling); used_tokens is the gateway.ask spend
    (fill-in + re-review, 0 when nothing ran). Never raises: every
    failure path keeps the ORIGINAL draft and reports via the note,
    and the original is preserved to its own file for audit. Mutates
    res["outputs"] in place on success."""
    _used = 0
    try:
        _first_o = None
        for _o in (res or {}).get("outputs") or []:
            if (_o.get("agent") or "") and (_o.get("text") or "").strip():
                _first_o = _o
                break
        if _first_o is None:
            return None, "", 0
        _draft = _first_o.get("text") or ""
        _reqs = _MAF_READ_RE.findall(_draft)
        if not _reqs:
            return None, "", 0
        _repo_root = Path(__file__).resolve().parent.parent
        # v98 item 1: the task workdir is passed through, so the
        # analyst's own [读文件:workdir-relative-path] markers
        # resolve against the workdir first (resume-11: the r3
        # analyst's correct archive path answered "文件不存在"
        # because the executor only knew the repo root).
        _fresults, _faudit = _maf_execute_read_requests(
            _reqs, _repo_root, workdir=workdir)
        _freal = [a for a in _faudit if a.get("executed")]
        _fplaceholders = [a for a in _faudit if not a.get("executed")]
        # Audit: the analyst-side reads land in their own file so the
        # observer can tell instruction reads from analyst reads.
        _audit_name = "task-%d-ondemand-reads-analyst-r%d.json" % (tid, attempt)
        try:
            (Path(workdir) / _audit_name).write_text(json.dumps(
                {"requests": _faudit, "total_chars": sum(len(r) for r in _fresults),
                 "placeholders_skipped": len(_fplaceholders)}, ensure_ascii=False),
                encoding="utf-8")
        except Exception:
            _audit_name = ""
        if not _freal:
            return None, "", 0
        _fmodel = None
        _finstructions = ""
        for _sp in (agents or []):
            if (_sp.get("name") or "") == _first_o.get("agent"):
                _fmodel = _sp.get("model")
                _finstructions = _sp.get("instructions") or ""
                break
        _flabels = []
        for _i, (_a, _r) in enumerate(zip(_freal, _fresults)):
            # v100 item 3: the label names kind and spec WITHOUT the
            # [kind:spec] marker syntax -- the filled draft carries
            # these labels in the driver-injected appendix, and a
            # literal marker there would trip the v97 invariant ("no
            # unfilled markers in the filled draft") and any
            # downstream marker scan. Kind and spec are separated by
            # a full-width colon, so an ASCII colon inside the spec
            # (e.g. a read range) stays unambiguous.
            _flabels.append("【读取 %d：%s：%s】\n%s" % (_i + 1, _a["kind"], _a["spec"], _r))
        # v98 item 3: the real-count uses the same placeholder test
        # as the executor (format examples + bare literals such as
        # "…"), so an all-ellipsis draft counts 0 real requests and
        # the over-cap note can never mis-fire on placeholders.
        _real_count = sum(1 for _k, _s in _reqs
                          if not _maf_is_placeholder_spec(_k, _s))
        if _real_count > len(_freal):
            _flabels.append("（另有 %d 项真实请求超出每轮 %d 项上限未执行；"
                            "草稿中对应的标记仍是未填占位，须如实写明“未核实”。）"
                            % (_real_count - len(_freal), _MAF_READ_MAX_REQUESTS))
        _fblock = "\n\n".join(_flabels)[:_MAF_READ_MAX_TOTAL]
        _fprompt = (_finstructions + "\n\n" + _build_fillin_prompt(_draft, _fblock)
                    if _finstructions else _build_fillin_prompt(_draft, _fblock))
        _ftext, _fused, _ferr = "", 0, None
        for _ftry in range(2):
            _cap = _maf_max_tokens(mode) * (2 if _ftry else 1)
            try:
                _ftext, _fused = gateway.ask(
                    _fprompt, model=_fmodel, project_id=pid, role="maker",
                    max_tokens=_cap, timeout_s=_MAF_CONTINUATION_TIMEOUT_S)
                _ferr = None
            except Exception as _e:
                _ftext, _fused, _ferr = "", 0, _e
            if (_ftext or "").strip():
                break
            if _ferr is not None:
                _is_det = getattr(gateway, "is_deterministic_model_error",
                                  lambda e: False)
                if _is_det(_ferr):
                    break
        _used = _fused or 0
        if not (_ftext or "").strip():
            return None, ("分析员输出回填未采用：填空调用失败或返回空"
                          "（%s；原稿 %d 字，仍按原稿提交）"
                          % (_ferr or "已重试 1 次仍为空", len(_draft))), _used
        if len(_ftext) < len(_draft):
            # A filled draft replaces placeholders with real data, so
            # it is longer than the original; a shorter reply is a
            # refusal or a summary, not a filled draft.
            return None, ("分析员输出回填未采用：填空返回过短（原稿 %d 字，"
                          "返回 %d 字，疑似拒绝或摘要；仍按原稿提交）"
                          % (len(_draft), len(_ftext))), _used
        _unfilled_name = ("task-%d-maf-%s-%s-unfilled-r%d.txt"
                          % (tid, mode, _first_o.get("agent"), attempt))
        _filled_name = ("task-%d-maf-%s-%s-filled-r%d.txt"
                        % (tid, mode, _first_o.get("agent"), attempt))
        # v101 item 2: resolve the draft write target first --
        # when the name is an instruction-named baseline that already
        # exists at the workdir root, the write is redirected into
        # the current round's archive subdirectory instead of
        # overwriting the baseline (resume-14 r1: the filled draft
        # overwrote dace61a5 -> a481520d).
        _unfilled_path, _unfilled_name = _maf_draft_write_target(
            workdir, _unfilled_name, protected_text)
        try:
            _unfilled_path.write_text(_draft, encoding="utf-8")
        except Exception:
            _unfilled_name = ""
        _filled_path, _filled_name = _maf_draft_write_target(
            workdir, _filled_name, protected_text)
        try:
            _filled_path.write_text(_ftext, encoding="utf-8")
        except Exception:
            _filled_name = ""
        _first_o["text"] = _ftext
        _first_o["filled"] = True
        _first_o["fillin_file"] = _filled_name
        _first_o["unfilled_file"] = _unfilled_name
        _first_o["fillin_audit_file"] = _audit_name
        _info = {"agent": _first_o.get("agent"),
                 "requests_executed": len(_freal),
                 "placeholders_skipped": len(_fplaceholders),
                 "tokens": _used,
                 "file": _filled_name,
                 "unfilled_file": _unfilled_name,
                 "audit_file": _audit_name}
        # Re-review the filled draft (best-effort, item 4): the
        # in-workflow reviewer judged the UNFILLED draft; without a
        # fresh review the stale text is what check-1, the reviewer
        # gate and the evidence see. A failed re-review keeps the
        # original reviewer text and is noted -- it never fails the
        # round (the filled draft still goes to dept/quality).
        _rev_o = None
        for _o in (res or {}).get("outputs") or []:
            if (_o.get("agent") or "") in ("reviewer", "verifier"):
                _rev_o = _o
                break
        if _rev_o is not None:
            try:
                _rrtext, _rrused = _maf_rereview_filled(agents, _ftext, pid)
                _stale_name = ("task-%d-maf-%s-reviewer-unfilled-r%d.txt"
                               % (tid, mode, attempt))
                _rereview_name = ("task-%d-maf-%s-reviewer-fillin-r%d.txt"
                                  % (tid, mode, attempt))
                # v101 item 2: same baseline protection as the draft
                # writes above (a reviewer file can also be an
                # instruction-named baseline).
                _stale_path, _stale_name = _maf_draft_write_target(
                    workdir, _stale_name, protected_text)
                try:
                    _stale_path.write_text(
                        _rev_o.get("text") or "", encoding="utf-8")
                except Exception:
                    _stale_name = ""
                _rereview_path, _rereview_name = _maf_draft_write_target(
                    workdir, _rereview_name, protected_text)
                try:
                    _rereview_path.write_text(_rrtext, encoding="utf-8")
                except Exception:
                    _rereview_name = ""
                _rev_o["text"] = _rrtext
                _rev_o["usage"] = {"total_tokens": _rrused}
                _rev_o["rereview"] = True
                _rev_o["rereview_file"] = _rereview_name
                _rev_o["superseded_review_file"] = _stale_name
                _info["rereview_tokens"] = _rrused
                _info["rereview_file"] = _rereview_name
                _info["rereview_rejects"] = _maf_reviewer_rejects(_rrtext)
                _used += _rrused
            except Exception as _rre:
                _info["rereview_error"] = str(_rre)
        # v100 item 3: driver-injected backfill appendix. The 12th
        # and 13th resumes both failed on the same defect (3rd
        # repeat): the filled draft cited the read results as
        # excerpts, never pasting the original blocks, and the
        # reviewer accepted the excerpt. Instruction wording alone
        # does not fix it -- the driver now appends the executed
        # read results verbatim as a marked appendix to the filled
        # draft, so the original blocks are present in the draft by
        # mechanism, not by the analyst's or reviewer's diligence.
        # The appendix is driver evidence (clearly marked, not
        # analyst text); the re-review above already ran on the
        # filled draft without it, which is correct -- the appendix
        # needs no review, it IS the evidence. The filled file on
        # disk is rewritten so the on-disk record matches res. A
        # failure here only skips the appendix, never the fill-in.
        try:
            if _flabels:
                _appendix = (
                    "\n\n## 附录·驱动回填原文（驱动自动注入，非分析员撰写）\n"
                    "（以下为本轮驱动侧执行的分析员读取请求的原始结果全文，逐字贴入，"
                    "未经删改。分析员正文须引用这些原文；复核员须逐块核对原文是否在"
                    "正文中完整出现，缺一块即不通过。）\n\n"
                    + "\n\n".join(_flabels))
                _ftext = _ftext + _appendix
                _first_o["text"] = _ftext
                try:
                    # v101 item 2: rewrite the SAME resolved target
                    # as the filled write above (not the bare root
                    # name) -- otherwise the appendix rewrite would
                    # overwrite the baseline the filled write just
                    # avoided.
                    _filled_path.write_text(_ftext, encoding="utf-8")
                except Exception:
                    pass
                _info["appendix_blocks"] = len(_flabels)
                _info["appendix_chars"] = len(_appendix)
        except Exception:
            pass
        return _info, "", _used
    except Exception as _e:
        # Never fail the round for a fill-in miss.
        return None, ("分析员输出回填未采用：驱动侧异常（%s；仍按原稿提交）" % _e), _used


def maf_execute(pid, tid, ctx, mode, agents, prompt, manager=None, attempt=1):
    """Run one MAF workflow for a dispatch task. Returns (evidence,
    used_tokens, detail). Evidence files land in the task workdir:
    task-<tid>-maf-<mode>-r<attempt>.json (full run_mode result) + one
    text file per agent per attempt (V58: round-suffixed names are the
    durable record; the legacy unsuffixed names are kept as latest
    copies). used = run_mode total_tokens (0 when unknown).
    MafError (502/400/未配置） propagates: the driver logs it as an
    execution failure. handoff_path is written into the evidence
    as-is; a program fallback is labelled 程序兜底， never presented
    as a model tool call."""
    with db() as c:
        task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not task:
        raise RuntimeError("任务 %s 不存在" % tid)
    res = maf.run_mode(mode, prompt, project_id=pid, agents=agents,
                       manager=manager, max_tokens=_maf_max_tokens(mode))
    used = res.get("total_tokens") or 0
    # V58: workdir is computed up front (was after the continuation
    # block) so the continuation file can land in it.
    workdir = Path(str(deploy.DEPLOY_ROOT) + "/" + str(pid) + "/task-" + str(tid))
    workdir.mkdir(parents=True, exist_ok=True)
    # V57: the empty-reply diagnostic summary is computed HERE, before
    # any raise in this function. Run 39 execution 423: the analyst's
    # first call was empty (10,370 tokens, reasoning 8,192) and the
    # retry threw TypeError — but maf_execute then raised
    # _T1ContentMissingError and the diagnostics died with the
    # exception: no evidence was built, so the step detail and the
    # next round's prompt saw only the check-1 missing items
    # (review 193, the next execution's submit evidence, has no
    # '空回复' at all; review 199, the success path, has the full
    # summary). The summary travels on the raise message, so it
    # survives into the driver's failure record + next attempt.
    _empty_diag_note = _empty_reply_diag_summary(res.get("empty_reply_diagnostics"))
    _small_diag_note = _small_text_diag_summary(res.get("small_text_diagnostics"))
    # V47: 截断的输出不直接提交。先续写一次：把已产出文本作前缀，
    # 让同一 agent 从断点续写（只写缺失的剩余内容，不重写全文）。
    # 续写失败/返回空时 raise _TruncatedOutputError——驱动按执行失败
    # 重试，失败原因（断点位置）进下一轮提示词；截断文本绝不提交。
    _continued = None
    _rereview = None  # V89: set inside the continuation block; read by the evidence/detail code below
    _trunc = _maf_truncated_outputs(res, _maf_max_tokens(mode))
    if _trunc:
        _tan, _ttxt, _tct = _trunc[0]
        # V53 (b): never continue an empty draft. An empty output is an
        # empty reply, not a truncation (see _maf_truncated_outputs);
        # asking the continuation model to complete an empty draft can
        # only produce a "paste the draft" request (run 35 rounds 2-3).
        if not (_ttxt or "").strip():
            # V58: this raise used to omit `used` (the other two pass
            # it) — the failure's tokens were recorded as 0.
            raise _TruncatedOutputError(
                ("空回复不可续写：%s 的输出为空（completion %d 已达上限），"
                 "不是被截断的未完成稿" % (_tan, _tct)) + _empty_diag_note + _small_diag_note,
                used)
        _tmodel = None
        for _sp in (agents or []):
            if (_sp.get("name") or "") == _tan:
                _tmodel = _sp.get("model")
                break
        _tail = (_ttxt or "")[-80:]
        # V60: 续写提示词须带上指令原文与被复核的文档（run 53：旧
        # 提示词只有截断稿本身，复核员续写时称“没有可供比对的材料”
        # 而拒绝补全，核对表只剩 1 个未填完的行；run 49 第 2 轮续写
        # 是一段拒绝编造的声明，被接进复核员输出文件）。指令是本次
        # 任务的 ctx；被复核文档是首个具名 agent 的输出（截断者不是
        # 它时才附——截断者自己的稿已在提示词里，不重复附）。
        # V65: the ref/ block rides along too (see
        # _build_continuation_prompt; run 69 r2 rewrote §8–§13 with
        # no source material because the continuation had none).
        _first_name = ""
        _first_text = ""
        for _o in res.get("outputs") or []:
            if (_o.get("agent") or "") and (_o.get("text") or "").strip():
                _first_name = _o.get("agent")
                _first_text = _o.get("text") or ""
                break
        if not (_first_text and _first_name and _first_name != _tan):
            _first_name, _first_text = "", ""
        # V81: the continuation gets the workflow cap, not a hardcoded
        # 8192 (run 97 r2: the continuation starved on the same 8192
        # that truncated the original, returned empty twice, and the
        # whole round lost every file). And the dispatch retries it
        # once more (bounded: at most 2 gateway.ask calls) -- r1's
        # continuation proved the same cap is a coin flip (attempt 1
        # empty, attempt 2 text), so one retry is worth buying; after
        # that the round fails honestly with _TruncatedOutputError.
        # V91 (run 100 resume-5 step 1349): two changes, both load-
        # bearing. (a) The call passes timeout_s=600: the old call
        # inherited fused's 180s curl cap, and at the measured relay
        # throughput (~86 tok/s, v87 probe) 180s allows at most
        # ~15,500 output tokens -- below the 32,768 cap this call
        # carries -- so a long continuation deterministically timed
        # out on every attempt (4 curl attempts, all curl exit 28).
        # 600s matches the MAF line (v87) and covers the full cap.
        # (b) A deterministic error (budget gone, HTTP 4xx) breaks
        # out at once instead of spending the second try on a call
        # that cannot succeed; the failure message now reports the
        # real try count ("已重试 0 次" when it broke out after one).
        # Transient retries live inside gateway.ask (up to 3
        # call_model attempts with backoff); the dispatch loop stays
        # at 2 asks (v81 pins exactly 2 calls), so the worst case is
        # 2 asks x 3 call_model attempts = 6 reservations. The
        # classifier is read via getattr so old gateway stubs
        # (SimpleNamespace without it) keep legacy behaviour.
        _cont_text = ""
        _cont_used = 0
        _cont_err = None
        _cont_tries = 0
        for _cont_try in range(2):
            _cont_tries = _cont_try + 1
            try:
                _cont_text, _cont_used = gateway.ask(
                    _build_continuation_prompt(task["title"], _ttxt, ctx, workdir,
                                               _first_name, _first_text),
                    model=_tmodel, project_id=pid, role="maker",
                    max_tokens=_maf_max_tokens(mode),
                    timeout_s=_MAF_CONTINUATION_TIMEOUT_S)
                _cont_err = None
            except Exception as _e:
                _cont_text, _cont_used = "", 0
                _cont_err = _e
            if (_cont_text or "").strip():
                break
            if _cont_err is not None:
                _is_det = getattr(gateway, "is_deterministic_model_error",
                                  lambda e: False)
                if _is_det(_cont_err):
                    break
        if _cont_err is not None:
            raise _TruncatedOutputError(
                ("MAF 输出被截断：%s 的 completion %d 恰好等于输出上限 %d，文档在“%s”处中断，未写完；"
                 "续写失败（已重试 %d 次；%s），请从断点续写，不要从头重写" % (_tan, _tct, _maf_max_tokens(mode), _tail, _cont_tries - 1, _cont_err))
                 + _empty_diag_note,
                used) from None
        if not (_cont_text or "").strip():
            raise _TruncatedOutputError(
                ("MAF 输出被截断：%s 的 completion %d 恰好等于输出上限 %d，文档在“%s”处中断，未写完；"
                 "续写返回空（已重试 %d 次），请从断点续写，不要从头重写" % (_tan, _tct, _maf_max_tokens(mode), _tail, _cont_tries - 1))
                 + _empty_diag_note,
                used) from None
        # V58: the continuation lands in its OWN file (never mixed
        # into the original draft) and is marked in the JSON output
        # entry, so a later reader can tell which version the
        # in-workflow review judged (run 40: the reviewer judged the
        # truncated version, the submitted doc was the merged one).
        _cont_name = "task-%d-maf-%s-%s-r%d-continuation.txt" % (tid, mode, _tan, attempt)
        # v101 item 2: same baseline protection as the fill-in
        # drafts (a continuation file can also be instruction-named).
        _cont_path, _cont_name = _maf_draft_write_target(workdir, _cont_name, ctx)
        try:
            _cont_path.write_text(
                "续写记录（第 %d 轮）：%s 的输出在 completion %d 处截断（原稿 %d 字），续写 %d 字、%d Token。\n"
                "续写文本只补全被截断的输出；本轮工作流内的复核意见针对的是截断前版本，续写部分未经本轮复核。\n\n%s"
                % (attempt, _tan, _tct, len(_ttxt), len(_cont_text), _cont_used or 0, _cont_text),
                encoding="utf-8")
        except Exception:
            _cont_name = ""
        for _o in res.get("outputs") or []:
            if (_o.get("agent") or "") == _tan:
                # V80: overlap-aware splice + post-merge self-check
                # (run 96 r2: blind concat duplicated TC3-4; r3: the
                # continuation re-truncated at the same point and the
                # still-truncated doc was submitted silently).
                _merged_text, _merge_info = _maf_merge_continuation(
                    _o.get("text") or "", _cont_text)
                _merge_ok, _merge_reasons = _maf_merged_text_complete(
                    _merged_text, _merge_info)
                if not _merge_ok:
                    raise _TruncatedOutputError(
                        ("MAF 输出被截断：%s 的 completion %d 恰好等于输出上限 %d，文档在“%s”处中断，未写完；"
                         "续写后合并仍不完整（%s；拼接：%s，重叠 %d 字，断点距原稿末尾 %d 字），不提交仍截断的文档；"
                         "请从断点续写，不要从头重写"
                         % (_tan, _tct, _maf_max_tokens(mode), _tail,
                            "；".join(_merge_reasons),
                            "已拼接去重" if _merge_info.get("spliced") else "无重叠、直接拼接",
                            _merge_info.get("overlap_chars") or 0,
                            _merge_info.get("restart_distance") or 0))
                        + _empty_diag_note,
                        used + (_cont_used or 0)) from None
                _o["text"] = _merged_text
                _o["merge_spliced"] = bool(_merge_info.get("spliced"))
                _o["merge_overlap_chars"] = _merge_info.get("overlap_chars") or 0
                _o["continued"] = True
                _o["truncated_chars"] = len(_ttxt)
                _o["continuation_chars"] = len(_cont_text)
                _o["continuation_tokens"] = _cont_used or 0
                if _cont_name:
                    _o["continuation_file"] = _cont_name
                break
        used = used + (_cont_used or 0)
        _continued = {"agent": _tan, "added_chars": len(_cont_text), "tokens": _cont_used or 0,
                      "file": _cont_name}
        # V89: re-review the merged final doc (resume-4 r3: the
        # in-workflow reviewer judged the TRUNCATED version, the
        # continuation was never reviewed, and quality rejected the
        # doc for "续写未复核"). Only when the continued agent IS the
        # deliverable (first named output): when a later agent's own
        # text was continued, the deliverable's review still stands
        # and no re-review is needed. The stale reviewer text is
        # preserved to its own file; the reviewer output entry is
        # replaced by the fresh review, so check-1 diagnostics, the
        # reviewer gate and the evidence all see the review OF THE
        # FINAL DOC. A failed re-review fails the round (execution
        # failure): an unreviewed merged doc is never submitted.
        _rereview = None
        _first_agent = ""
        for _o in res.get("outputs") or []:
            if (_o.get("agent") or "") and (_o.get("text") or "").strip():
                _first_agent = _o.get("agent") or ""
                break
        if _continued["agent"] == _first_agent:
            _rev_o = None
            for _o in res.get("outputs") or []:
                if (_o.get("agent") or "") in ("reviewer", "verifier"):
                    _rev_o = _o
                    break
            if _rev_o is not None:
                _rtext, _rused = _maf_rereview_merged(
                    agents, _merged_text, pid)
                _stale_name = ("task-%d-maf-%s-reviewer-truncated-r%d.txt"
                               % (tid, mode, attempt))
                _rereview_name = ("task-%d-maf-%s-reviewer-rereview-r%d.txt"
                                  % (tid, mode, attempt))
                # v101 item 2: same baseline protection as the draft
                # writes (a reviewer file can also be an
                # instruction-named baseline).
                _stale_path, _stale_name = _maf_draft_write_target(
                    workdir, _stale_name, ctx)
                try:
                    _stale_path.write_text(
                        _rev_o.get("text") or "", encoding="utf-8")
                except Exception:
                    _stale_name = ""
                _rereview_path, _rereview_name = _maf_draft_write_target(
                    workdir, _rereview_name, ctx)
                try:
                    _rereview_path.write_text(_rtext, encoding="utf-8")
                except Exception:
                    _rereview_name = ""
                _rev_o["text"] = _rtext
                _rev_o["usage"] = {"total_tokens": _rused}
                _rev_o["rereview"] = True
                if _rereview_name:
                    _rev_o["rereview_file"] = _rereview_name
                if _stale_name:
                    _rev_o["superseded_review_file"] = _stale_name
                _rereview = {"tokens": _rused, "file": _rereview_name,
                             "superseded_file": _stale_name,
                             "rejects": _maf_reviewer_rejects(_rtext)}
                used = used + _rused
    # v100 item 5: early block for an empty / blocking draft. The
    # thirteenth resume's r3 burned 142,857 tokens (analyst +
    # reviewer + fill-in + re-review) before the submit-path
    # degraded gate blocked it (TC 0、附录 0、围栏 0). The gate would
    # block this draft anyway; the early check moves the block to
    # first-draft production, before the fill-in call burns a maker
    # round and the submit path burns a re-review. It uses the
    # strict empty-draft shape (no headings, no TCs, no appendix,
    # no fences), so a real doc -- even an incomplete one -- is
    # never blocked here. Raises like the submit-path gate, so the
    # driver escalates the same way, just cheaper.
    if (_is_doc_task(task["title"]) and "需求与验收标准" in task["title"]
            and _autonomous_instance(ctx)):
        _draft_o = None
        for _o in res.get("outputs") or []:
            if ((_o.get("agent") or "")
                    and (_o.get("agent") or "") not in ("reviewer", "verifier")
                    and (_o.get("text") or "").strip()):
                _draft_o = _o
                break
        if _draft_o is not None and _t1_is_empty_draft(_draft_o.get("text") or ""):
            raise _T1ContentMissingError(
                "执行失败：首稿为空稿（无标题、无已列 TC、无附录记录、无围栏块；"
                "TC 0、附录 0、围栏 0），降级门前置拦截——阻塞上报式稿件不再烧填空与复核调用",
                used, _draft_o.get("text") or "")
    # v97 item 1: fill the analyst's own output markers (see
    # _maf_fillin_analyst_markers). Runs after the continuation merge
    # and before the JSON/per-agent files are written, so the filled
    # draft is what check-1, the reviewer gate and the evidence see.
    # Never raises; a miss keeps the original draft.
    # v101 item 2: the run instruction (ctx) is the protected
    # text, the same text the archive step uses -- files it names as
    # standalone workdir-root paths are the baselines a draft write
    # must not overwrite.
    _fillin, _fillin_note, _fillin_used = _maf_fillin_analyst_markers(
        res, agents, pid, tid, mode, workdir, attempt, protected_text=ctx)
    used = used + _fillin_used
    jpath = workdir / ("task-%d-maf-%s-r%d.json" % (tid, mode, attempt))
    jpath.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    # V58: the legacy unsuffixed name stays as the latest copy (old
    # readers keep working); the -rN name is the durable record.
    try:
        (workdir / ("task-%d-maf-%s.json" % (tid, mode))).write_bytes(jpath.read_bytes())
    except Exception:
        pass
    files = [jpath.name]
    counts = []
    # F-RUN-6：空 agent 的输出（concurrent 聚合输出，多 agent 合并、未署名）
    # 不再单独成文件、也不再写成 "unknown"——run 1 里它叫
    # task-26-maf-concurrent-unknown.txt，内容还是重复的 planner 文本。
    # 改为：所有空 agent 输出合并进一个聚合文件，文件列表里只出现一次。
    agg_texts = []
    for o in res.get("outputs") or []:
        an = o.get("agent") or ""
        text = o.get("text") or ""
        if not an:
            if text.strip():
                agg_texts.append(text)
            continue
        # v101 item 2: the per-agent file carries the same filled
        # draft text as the fill-in file, so it gets the same
        # baseline protection (a future instruction may name it).
        _fname = "task-%d-maf-%s-%s-r%d.txt" % (tid, mode, an, attempt)
        fpath, _fname = _maf_draft_write_target(workdir, _fname, ctx)
        fpath.write_text(text, encoding="utf-8")
        _legacy_name = "task-%d-maf-%s-%s.txt" % (tid, mode, an)
        _lpath, _legacy_name = _maf_draft_write_target(workdir, _legacy_name, ctx)
        try:
            _lpath.write_bytes(fpath.read_bytes())
        except Exception:
            pass
        files.append(_fname)
        counts.append("%s %d 字" % (an, len(text)))
    if agg_texts:
        # v101 item 2: same baseline protection as the per-agent
        # files (an aggregated draft can also be instruction-named).
        _agg_name = "task-%d-maf-%s-aggregated-r%d.txt" % (tid, mode, attempt)
        agg_path, _agg_name = _maf_draft_write_target(workdir, _agg_name, ctx)
        agg_path.write_text("\n\n--- 聚合输出（多 agent 合并，未署名到单一 agent） ---\n\n".join(agg_texts),
                            encoding="utf-8")
        _agg_legacy = "task-%d-maf-%s-aggregated.txt" % (tid, mode)
        _alpath, _agg_legacy = _maf_draft_write_target(workdir, _agg_legacy, ctx)
        try:
            _alpath.write_bytes(agg_path.read_bytes())
        except Exception:
            pass
        files.append(_agg_name)
    # V58: the continuation file joins the file list (it is part of
    # this round's evidence, not mixed into the original draft).
    if _continued and _continued.get("file"):
        files.append(_continued["file"])
        counts.append("续写 %d 字" % _continued["added_chars"])
        # V60: 只在真有聚合输出时写这一行（concurrent 模式、无名
        # agent 的输出）。sequential 模式下 agg_texts 恒为空，旧代码
        # 无条件写“聚合输出 0 字”，与随后真实的交付物正文并列出现，
        # run 49 的部门评审据此以“正文来源不明”驳回终态轮；run 50
        # 三轮提交证据里同样有这一行。
        if agg_texts:
            counts.append("聚合输出 %d 字" % sum(len(t) for t in agg_texts))
    # v97 item 1: the fill-in files join the file list (the filled
    # draft is the deliverable; the unfilled original + the analyst
    # reads audit are the audit trail).
    if _fillin and _fillin.get("file"):
        files.append(_fillin["file"])
        counts.append("回填 %d 项读取" % _fillin["requests_executed"])
    if _fillin and _fillin.get("unfilled_file"):
        files.append(_fillin["unfilled_file"])
    if _fillin and _fillin.get("audit_file"):
        files.append(_fillin["audit_file"])
    hp = res.get("handoff_path") or "n/a"
    if hp == "program_fallback":
        hp_note = "（程序兜底移交，非模型工具调用）"
    elif hp == "model_tool":
        hp_note = "（模型调用移交工具）"
    else:
        hp_note = ""
    # 要点：每 agent 一句摘录（按句断句，F-RUN-2），全文见文件。摘录若触发
    # 程序检查“测试输出真实”，退回只写字数（见 _maf_excerpt_safe）。
    # 空 agent 的输出不摘录——它在聚合文件里。
    points = []
    for o in res.get("outputs") or []:
        an = o.get("agent") or ""
        if not an:
            continue
        ex = _sentence_excerpt(o.get("text") or "")
        if ex:
            points.append("%s：%s" % (an, ex))
    # F-RUN-3：空回复次数写进证据（maf.py 已重试一次；仍为空不是正常轮次）。
    _empty_n = res.get("empty_replies") or 0
    empty_note = ("；本轮空回复 %d 次（已重试，仍为空）" % _empty_n) if _empty_n else ""
    # V55：诊断接线——run_mode 返回的 empty_reply_diagnostics 摘要
    # 进证据，使驳回原因直接带上思考 token 数与上限；否则诊断只在
    # -empty-replies.jsonl 文件里，不进任务证据链。
    empty_note += _empty_diag_note
    empty_note += _small_diag_note
    # R-4: evidence must carry the deliverable's body, not just file
    # names + char counts — a reviewer judging "no actual content"
    # cannot verify what it cannot see. First named agent's output
    # is the deliverable.
    _body_src = ""
    for o in res.get("outputs") or []:
        if (o.get("agent") or "") and (o.get("text") or "").strip():
            _body_src = (o.get("text") or "").strip()
            break
    # N-3: a document task's body goes in FULL (the reviewer only
    # reads the evidence, never the file — the old 2000-char cap cut
    # run 2's requirements doc off mid-sentence and it was failed as
    # "truncated"). Non-doc tasks keep the 2000-char cap.
    _is_doc = _is_doc_task(task["title"])
    # V50: T1 deliverable fallback - evaluated here (before the
    # evidence is built) so the evidence, the V47 completeness note
    # and check 1 below all see the same deliverable. Effect is
    # identical to evaluating it at the check-1 call site.
    _t1_fallback_note = ""
    if _is_doc and _body_src:
        _body_src, _t1_fallback_note = _t1_fallback_deliverable(
            res.get("outputs") or [], task["title"], _body_src,
            instruction_text=prompt, ref_root=workdir / "ref")
    # v95 item 3 (run 100 resume-7 r2): an empty assignee output is an
    # execution failure, not a deliverable. The first non-empty output
    # above may be the REVIEWER's text -- submitting that as the
    # deliverable sends a review to dept review as if it were the doc
    # (r2: the reviewer "reviewed" a nonexistent analyst-r4.txt file
    # and its report went to dept as the T1 doc). The T1 fallback
    # above is the only legitimate rescue: when it substitutes a later
    # output that passes check 1 in full, the round proceeds on that
    # doc. When the assignee produced nothing and no qualifying
    # substitute exists, fail the round loudly (execution failure ->
    # the driver retries with this reason as feedback) instead of
    # burning a review cycle on a phantom deliverable. Likewise a
    # reviewer output that labels its own grep output as simulated is
    # fabricated evidence, not a review: fail the round rather than
    # let dept review rule on it.
    _assignee_name = (agents or [{}])[0].get("name") or ""
    _assignee_text = ""
    for _o in res.get("outputs") or []:
        if (_o.get("agent") or "") == _assignee_name:
            _assignee_text = _o.get("text") or ""
            break
    if not (_assignee_text or "").strip():
        # concurrent 模式：未署名聚合输出即交付物（见文件落盘处的 agg
        # 逻辑），署名缺失不等于无交付。
        _assignee_text = "\n".join(
            (_o.get("text") or "") for _o in res.get("outputs") or []
            if not (_o.get("agent") or ""))
    if _assignee_name and not (_assignee_text or "").strip():
        if not _t1_fallback_note:
            raise _T1ContentMissingError(
                ("执行失败：%s 的输出为空（本轮 MAF 未产出交付物正文，不得进入复核；"
                 "复核员输出不能替代交付物）" % _assignee_name)
                + _empty_diag_note + _small_diag_note, used)
    _sim_match = _maf_simulated_review_match(res.get("outputs") or [])
    if _sim_match:
        raise _T1ContentMissingError(
            ("执行失败：复核员输出含模拟标记（%s），其 grep 输出为模拟编造、不是真实核对结果，"
             "不得作为复核依据" % _sim_match)
            + _empty_diag_note + _small_diag_note, used)
    if _body_src:
        if _is_doc:
            _body_note = "\n交付物正文（全文）：%s" % _body_src
        elif len(_body_src) > 2000:
            _body_note = "\n交付物正文（前 2000 字，全文见文件）：%s" % _body_src[:2000]
        else:
            _body_note = "\n交付物正文（全文）：%s" % _body_src
    else:
        _body_note = ""
    evidence = ("MAF %s 已执行：run_id %s，共 %d 条输出，合计 %d Token；handoff_path：%s%s；final_state：%s%s；"
                "输出文件：%s；字数：%s；要点：%s%s" % (
        mode, res.get("run_id"), len(res.get("outputs") or []), used, hp, hp_note,
        res.get("final_state"), empty_note, "、".join(files), "、".join(counts), _join_points(points), _body_note))
    if not _maf_excerpt_safe(evidence):
        # N-3: for a document task the body IS the deliverable —
        # dropping it blinds the reviewer. First try masking only the
        # test-result words that trip the program check (the file
        # itself is untouched, the masking is marked); only if the
        # masked evidence still trips do we fall back to the no-body
        # format.
        _ev_masked = None
        if _is_doc and _body_src:
            _masked = _mask_test_result_words(_body_src)
            if _masked != _body_src:
                _cand = evidence.replace(_body_src, _masked)
                _cand += "\n（证据引用已做词语脱敏：测试结果类表述原文见文件）"
                if _maf_excerpt_safe(_cand):
                    _ev_masked = _cand
        if _ev_masked is not None:
            evidence = _ev_masked
        else:
            evidence = ("MAF %s 已执行：run_id %s，共 %d 条输出，合计 %d Token；handoff_path：%s%s；final_state：%s%s；"
                        "输出文件：%s；要点：%s（摘录略，全文见文件）" % (
                mode, res.get("run_id"), len(res.get("outputs") or []), used, hp, hp_note,
                res.get("final_state"), empty_note, "、".join(files), "、".join(counts)))
    # V47: 截断续写与六项核对的注记——放在脱敏分支之后，注记本身不
    # 会被脱敏逻辑吞掉。六项核对只针对需求文档任务；缺项时注记写清
    # 缺哪项（评审据此判，下一轮反馈带回去针对性补齐），不直接拦下
    # 提交（评审员才是裁判；程序只提供精确的缺项事实）。
    if _continued:
        # V58: name the version the in-workflow review judged. The
        # reviewer agent's output was produced inside run_mode, i.e.
        # BEFORE the continuation merged — when the continued agent is
        # the deliverable (first named output), the review verdict in
        # this evidence was written against the truncated version
        # (run 40 round 1); when a later agent's own text was
        # continued, say so instead (run 40 round 2).
        _first_agent = ""
        for _o in res.get("outputs") or []:
            if (_o.get("agent") or "") and (_o.get("text") or "").strip():
                _first_agent = _o.get("agent") or ""
                break
        _cont_note = ("\n（程序处理：%s 的输出在上限处截断，已续写补全 %d 字，续写 %d Token"
                      % (_continued["agent"], _continued["added_chars"], _continued["tokens"]))
        if _continued.get("file"):
            _cont_note += "，续写文本见文件 %s" % _continued["file"]
        if _continued["agent"] == _first_agent:
            if _rereview is not None:
                # V89: the merged final doc HAS been re-reviewed (see
                # the re-review block above); say so with the verdict
                # and the file, instead of the old "unreviewed"
                # sentence (resume-4 r3: the old sentence was still
                # true of the in-workflow review, but the doc went to
                # dept/quality with no review of the final text).
                _cont_note += ("；续写终稿已重新复核，结论：%s"
                               % ("不通过" if _rereview["rejects"] else "通过"))
                if _rereview.get("file"):
                    _cont_note += "，复核文本见文件 %s" % _rereview["file"]
                if _rereview.get("superseded_file"):
                    _cont_note += "（截断前版本复核意见见文件 %s）" % _rereview["superseded_file"]
            else:
                _cont_note += "；本轮复核意见针对的是截断前版本，续写部分未经本轮复核"
        else:
            _cont_note += "；续写补全的是 %s 自己的输出" % _continued["agent"]
        evidence += _cont_note + "）"
    # v97 item 1: the fill-in verdict lands in the evidence (the
    # reviewer reads this, not the files) -- adopted (with the
    # request count + files) or missed (with the reason, so the next
    # round's feedback carries it instead of silently resubmitting
    # the unfilled draft).
    if _fillin:
        _fillin_note = ("\\n（程序处理：分析员输出的 %d 项真实读取标记已由驱动执行并回填"
                        "（%d Token），回填稿见文件 %s，原稿见文件 %s，读取审计见文件 %s"
                        % (_fillin["requests_executed"], _fillin["tokens"],
                           _fillin.get("file") or "（写盘失败）",
                           _fillin.get("unfilled_file") or "（写盘失败）",
                           _fillin.get("audit_file") or "（写盘失败）"))
        if _fillin.get("rereview_file"):
            _fillin_note += "；回填稿已重新复核（%d Token，见文件 %s）" % (
                _fillin["rereview_tokens"], _fillin["rereview_file"])
        elif _fillin.get("rereview_error"):
            _fillin_note += "；回填稿重新复核未完成（%s），仍以原复核意见为准" % _fillin["rereview_error"]
        evidence += _fillin_note + "）"
    elif _fillin_note:
        evidence += "\\n（程序处理：%s）" % _fillin_note
    if _t1_fallback_note:
        evidence += _t1_fallback_note
    if _is_doc_task(task["title"]) and "需求与验收标准" in (task["title"] or "") and _body_src:
        _cok, _cmissing = _t1_completeness(_body_src, task["title"])
        # V89: the completeness verdict lands on disk (resume-4 r3:
        # quality quoted "程序报六项定义不齐" from this one evidence
        # sentence, with no itemised program output anywhere to check
        # it against). The file carries the full inventory (which
        # items, which definitions, measured from where); the note
        # cites it. Best-effort write: a write failure must not break
        # the submission.
        _cfile = "task-%d-t1-completeness-r%d.json" % (tid, attempt)
        try:
            (workdir / _cfile).write_text(
                json.dumps(_t1_completeness_report(_body_src, task["title"]),
                           ensure_ascii=False, indent=2), encoding="utf-8")
            (workdir / ("task-%d-t1-completeness.json" % tid)).write_bytes(
                (workdir / _cfile).read_bytes())
        except Exception:
            _cfile = ""
        if not _cok:
            evidence += ("\n（程序核对：六项/定义不齐全——%s；请按缺项针对性补齐，不要重写全文；"
                         "详见文件 %s）" % ("；".join(_cmissing), _cfile or "（写盘失败）"))
        # Repair path (item 3): keep the completeness verdict for the
        # degraded gate below -- the citation check reuses _cok.
        _comp_ok, _comp_missing = _cok, list(_cmissing)
        # V49 check 1: T1 "promised content is present" - the
        # content the doc itself promises must be present AS
        # CONTENT, not merely as a field name / requirement.
        # Missing items refuse the submission (execution failure
        # -> the driver retries with the precise missing items),
        # no review cycle is burned.
        _tok, _tmismatches = _t1_tc_table_gate(_body_src, prompt)
        _pok, _pmissing = _t1_content_presence(_body_src)
        # V64: 块一围栏进程序检查（run 65：五块正文逐字相同但围栏丢了，
        # 三级评审均未发现）。围栏缺失并入同一缺失清单，随同一驳回走，
        # 不另起检查。
        _fence_missing = _t1_block1_fence_missing(_body_src, ctx)
        if _fence_missing:
            _pmissing = list(_pmissing) + [_fence_missing]
            _pok = False
        # V53: citation existence — a cited ref/ path must exist in
        # the workdir's ref/ tree; an invented path is fabrication.
        # The honest form (run 35 round 1: no specific path, mark
        # unverified) is unaffected.
        _cok, _cfab = _t1_citation_check(_body_src, workdir / "ref", ctx)
        if _autonomous_instance(ctx):
            # Repair path (item 3): the degraded gate. The three
            # checks above are evaluated first so every failure is
            # recorded; _t1_degraded_gate decides whether the doc
            # still goes to dept/quality (floor passed) or is still
            # refused (floor failed). Non-autonomous runs take the
            # else branch, whose raises are byte-identical to v89.
            _d_ok, _d_note, _d_file = _t1_degraded_gate(
                _body_src, workdir, tid, attempt,
                tc_ok=_tok, tc_mismatches=_tmismatches,
                content_ok=_pok, content_missing=_pmissing,
                cite_ok=_cok, cite_fab=_cfab,
                completeness_ok=_comp_ok, completeness_missing=_comp_missing)
            if not _d_ok:
                raise _T1ContentMissingError(
                    "自修降级门仍拦下：%s" % _d_note
                    + _t1_missing_format_detail(_body_src, _pmissing)
                    + _t1_reviewer_diag_excerpt(res.get("outputs"), _body_src)
                    + _empty_diag_note + _small_diag_note,
                    used, body=_body_src)
            if _d_note:
                evidence += _d_note
        else:
            if not _tok:
                raise _T1ContentMissingError(
                    "T1 TC 表与指令不一致：%s" % "、".join(_tmismatches) + _empty_diag_note + _small_diag_note,
                    used, body=_body_src)
            if not _pok:
                # V62: the rejection must carry the FORMAT diagnosis and
                # the in-round reviewer's diagnosis (run 56: three rounds
                # got the same generic feedback and repeated the same
                # list-form appendix; the reviewer's correct diagnosis
                # never reached the next round). Both travel on the
                # exception message into the driver's exec_fail_reason.
                raise _T1ContentMissingError(
                    "T1 文档承诺内容缺失：%s——请逐项补齐内容（不是只列要求/字段），不要重写全文" % "；".join(_pmissing)
                    + _t1_missing_format_detail(_body_src, _pmissing)
                    + _t1_reviewer_diag_excerpt(res.get("outputs"), _body_src)
                    + _empty_diag_note + _small_diag_note,
                    used, body=_body_src)
            if not _cok:
                raise _T1ContentMissingError(
                    "T1 文档引用了不存在的证据路径（编造）：\n" + _t1_fabricated_lines(_cfab, workdir / "ref")
                    + "\n请删除不存在的引用，只引用你见过的文件，或标注未验证"
                    + _t1_reviewer_diag_excerpt(res.get("outputs"), _body_src)
                    + _empty_diag_note + _small_diag_note,
                    used, body=_body_src)
        # V64: MAF 复核结论门（默认关闭，见 _MAF_REVIEWER_GATE_ENABLED）。
        # 复核不通过的稿不送部门评审，直接重做；诊断进下一轮反馈。
        # 检查①已过才到这里——内容缺失的稿仍先败在检查①，不由门拦。
        if _MAF_REVIEWER_GATE_ENABLED:
            _rg_block, _rg_diag = _maf_reviewer_gate(res.get("outputs"), _body_src)
            if _rg_block:
                raise _MAFReviewerRejectError(
                    "MAF 复核不通过，未送部门评审，直接重做：%s" % (_rg_diag or "复核员判不通过")
                    + _empty_diag_note + _small_diag_note,
                    used)
    # N-4: group_chat 交付前程序一致性检查（关键术语/常量/默认
    # 值在各 agent 输出里是否一致）。不一致写进证据（评审员据此
    # 判，下一轮反馈带回去），不直接拦下执行。
    _detail_suffix = ""
    if mode == "group_chat":
        _cok, _cnote = _group_chat_consistency(res.get("outputs") or [])
        evidence += "\n%s" % _cnote
        if not _cok:
            _detail_suffix = "；%s" % _cnote
    if _continued:
        _detail_suffix += "；截断续写 %d Token" % _continued["tokens"]
    if _rereview is not None:
        _detail_suffix += "；续写终稿重新复核 %d Token" % _rereview["tokens"]
    if _t1_fallback_note:
        _detail_suffix += "；回退取复核员输出为 T1 交付物"
    return evidence, used, "MAF %s 已执行（run_id %s，%d Token%s）%s" % (
        mode, res.get("run_id"), used, ("，空回复 %d 次" % _empty_n) if _empty_n else "", _detail_suffix)


def _tech_workdir(pid):
    """(tech_task_row, workdir) for the project's first done tech task.
    Raises RuntimeError when there is none — the caller blocks honestly.
    pytest / riskcheck / smoke 共用：被测对象都是 T2 的技术工作目录。"""
    with db() as c:
        tech = c.execute("SELECT * FROM tasks WHERE project_id=? AND dept='tech' AND status='done' ORDER BY id LIMIT 1",
                         (pid,)).fetchone()
    if not tech:
        raise RuntimeError("项目 #%d 尚无已完成的技术任务，无法定位被测工作目录" % pid)
    workdir = Path(str(deploy.DEPLOY_ROOT) + "/" + str(pid) + "/task-" + str(tech["id"]))
    return tech, workdir


def _plan_case_ids(plan_text):
    """QC ids from a test plan, in order, deduped. 'QC-1' / 'QC1' both match."""
    seen = []
    for m in re.finditer(r"QC-?(\d+)", plan_text or "", re.I):
        cid = "QC-" + m.group(1)
        if cid not in seen:
            seen.append(cid)
    return seen


def _t2_top_level_imports(workdir):
    """Root module names the workdir's tests import. V62: the scan
    covers the WHOLE file (ast.walk visits function bodies too — a
    plain function-level ``import foo`` was already found; the real
    blind spot was DOTTED imports) and collects the ROOT segment of a
    dotted import (``from mypkg.sub import x`` / ``import pkg.sub``
    -> 'mypkg' / 'pkg'; run 57/61: the old filter dropped any name
    containing '.', so a function-level ``from src import db`` left
    no trace and a workdir-root package was never staged). Relative
    imports (level > 0) are still ignored. Only names the tests
    actually import are returned, so the overlay never puts an
    unasked-for name on sys.path. Pure AST parsing, no import."""
    import ast
    names = set()
    for p in _workdir_test_files(workdir):
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    if a.name:
                        names.add(a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if (node.level or 0) == 0 and node.module:
                    names.add(node.module.split(".")[0])
    return names


def _stage_pytest_overlay(workdir, tmp, repo_root, tests):
    """Stage one pytest overlay: copy the real repo src/ tree to tmp,
    overlay the workdir's files on top, and stage each test file at
    its original relative path when it lives under workdir/src/
    (V79), else flat at the temp root. V79 (run 92 RC1): the old
    code flat-copied EVERY test to the temp root, so
    src/tests/test_live_page_app_js.py ran as tmp/test_*.py and its
    `Path(__file__).resolve().parents[1] / 'static' / 'app.js'`
    resolved to deploys/96/static/app.js (which does not exist)
    instead of src/static/app.js -- all 5 TC tests failed
    FileNotFoundError before any assertion ran, and the submit gate
    blocked the delivery. Under the harness a test must resolve
    paths exactly as it does in place. Returns the list of test
    basenames skipped as duplicates of the repo's regression gate
    (V58 rule). V62: extracted from _run_pytest_overlay_detail
    unchanged (same copy order, same skips) so the staging itself
    is unit-testable without running pytest — a test that RUNS the
    overlay cannot live in src/tests/ (the overlay copies
    src/tests/ into every run, so it would re-enter itself). Pure
    filesystem work, no model call."""
    tmp = Path(tmp)
    repo_root = Path(repo_root)
    shutil.copytree(repo_root / "src", tmp / "src",
                    ignore=shutil.ignore_patterns("__pycache__", "*.bak*"))
    for p in sorted(Path(workdir).glob("*.py")):
        if p.name.startswith("test_"):
            continue
        shutil.copy2(p, tmp / "src" / p.name)
    # V60: 根目录新模块的顶层 import（run 51：测试用
    # ``from rule_audit_check import ...``，实现在工作目录根目录；
    # 覆盖层只把平铺模块拷进 tmp/src/，顶层 import 找不到模块，
    # pytest 报 ModuleNotFoundError，T2 第 1 次执行即死）。只把
    # 测试实际顶层 import 的模块拷到覆盖层根目录——测试没要的
    # 名字不进 sys.path，不会遮蔽 stdlib/第三方模块；conftest
    # 与 test_ 文件不拷。
    # V62: 根目录包目录也要拷（run 57/61：测试在函数内
    # ``from mypkg.sub import x``，实现在工作目录根目录的 mypkg/
    # 包里；旧代码只找 workdir/mypkg.py，包目录从未进覆盖层，
    # pytest 报 ModuleNotFoundError）。'src' 例外：它是仓库包，
    # 已由 copytree + 下面的 src/ 覆盖块处理，不得整目录拷。
    for _mod in sorted(_t2_top_level_imports(workdir)):
        if _mod == "conftest" or _mod.startswith("test_") or _mod == "src":
            continue
        _msrc = Path(workdir) / ("%s.py" % _mod)
        if _msrc.is_file():
            try:
                shutil.copy2(_msrc, tmp / ("%s.py" % _mod))
            except Exception:
                pass
            continue
        _mdir = Path(workdir) / _mod
        if _mdir.is_dir() and (_mdir / "__init__.py").is_file():
            try:
                shutil.copytree(_mdir, tmp / _mod,
                                ignore=shutil.ignore_patterns("__pycache__"))
            except Exception:
                pass
    # R-1: staged targets live under workdir/src/ — overlay them
    # too (same relative paths win over the flat copies above).
    # The resume workdir holds BOTH a flat baseline maf.py and
    # the modified src/maf.py; the staged one is the change under
    # test and must win, or the overlay proves the baseline.
    src_tree = Path(workdir) / "src"
    if src_tree.is_dir():
        # V70: overlay every staged file, not just *.py — a .js target
        # (src/static/app.js) must win over the pristine repo copy
        # that copytree placed in tmp/src/, or the T2 pytest would
        # test the unmodified file (probe: tmp app.js stayed pristine
        # while the workdir copy was modified). __pycache__ / *.pyc
        # never overlay.
        for p in sorted(src_tree.rglob("*")):
            if not p.is_file():
                continue
            if "__pycache__" in p.parts or p.suffix == ".pyc":
                continue
            if p.name.startswith("test_"):
                continue
            rel = p.relative_to(src_tree)
            dst = tmp / "src" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
    # V58: same-name tests in two places (workdir root +
    # src/tests/) must not overwrite each other silently —
    # sorted-first wins (src/tests/ sorts before the root: the
    # canonical location). A test whose basename already exists in
    # tmp/src/tests/ (the repo's regression gate, staged into the
    # workdir by the driver) is NOT flat-copied at all — the flat
    # copy collides with the repo copy ('import file mismatch',
    # collection ERROR, run 47 fixture); the repo's gate version
    # runs instead, as in v57.
    _copied = set()
    _skipped_dup = []
    _repo_test_names = {p.name for p in (tmp / "src" / "tests").rglob("test_*.py")} \
        if (tmp / "src" / "tests").is_dir() else set()
    for p in tests:
        if p.name in _copied:
            continue
        if p.name in _repo_test_names:
            _skipped_dup.append(p.name)
            continue
        _copied.add(p.name)
        # V79 (run 92 RC1): a test under workdir/src/ keeps its
        # original relative path inside the overlay (tmp/src/...),
        # so parents[N] resolution means the same thing under the
        # harness as in place. A workdir-root test stays flat at
        # tmp/ (V58/V60/V62 behaviour unchanged). The basename
        # dedup above still applies (sorted-first wins, src/tests/
        # before the root), so a test is staged in exactly one
        # place -- a duplicate would make pytest fail with
        # 'import file mismatch'.
        try:
            _rel = Path(p).resolve().relative_to(
                Path(workdir).resolve() / "src")
            _dst = tmp / "src" / _rel
        except Exception:
            _dst = tmp / p.name
        _dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, _dst)
    return _skipped_dup


def _run_pytest_overlay_detail(workdir):
    """Run pytest for a code-kind task in an isolated src/ overlay
    (F-RUN-1): copy the real repo src/ tree to a temp dir, overlay the
    workdir's *.py files on top, stage each test file at its original
    relative path when it lives under workdir/src/ (V79 -- flat-copying
    it to the temp root broke its parents[N] path resolution, run 92),
    else flat at the temp root.
    Tests then import the module the way the system does
    (from src import maf), including its package-relative imports —
    impossible in the flat workdir (maf.py does `from . import
    gateway`, which fails as a top-level import). The overlay is
    removed afterwards; the workdir itself is untouched.
    Returns (note, status, detail) — N-1: status is 'pass' |
    'test_defect' | 'impl_failure' | 'no_tests' | 'impl_missing',
    detail is the precise failure lines. The full pytest output is saved to
    <workdir>/pytest-last-run.log BEFORE the temp overlay is removed
    (the old code kept only the last line, so the traceback was thrown
    away and the next redo had nothing to fix). On failure the detail
    line goes BEFORE the summary line, so the C4 gate still reads the
    summary as the last line."""
    import tempfile
    repo_root = Path(__file__).resolve().parent.parent
    tests = _workdir_test_files(workdir)
    if not tests:
        return "pytest 实测：工作目录内无测试文件（未运行）", "no_tests", ""
    tmp = Path(tempfile.mkdtemp(prefix="pytest-overlay-", dir=str(Path(workdir).parent)))
    try:
        _skipped_dup = _stage_pytest_overlay(workdir, tmp, repo_root, tests)
        note, out, rc = _run_pytest_full(str(tmp))
        if _skipped_dup:
            note = ("（跳过与 src/tests/ 回归门重名的测试文件：%s，以回归门版本为准）\n%s"
                    % ("、".join(sorted(set(_skipped_dup))), note))
        try:
            Path(workdir, "pytest-last-run.log").write_text(out, encoding="utf-8")
        except Exception:
            pass
        status, detail = _pytest_classify(out, rc, workdir)
        if status in ("test_defect", "impl_failure", "impl_missing") and detail:
            note = "pytest 失败详情：%s\n%s" % (detail, note)
        return note, status, detail
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _run_pytest_overlay(workdir):
    """Overlay pytest for a code-kind task; returns the one-line note
    (see _run_pytest_overlay_detail for the classified variant)."""
    note, _status, _detail = _run_pytest_overlay_detail(workdir)
    return note


def pytest_execute(pid, tid, ctx, template=None):
    """Run the REAL pytest on the tech task's workdir + coverage check
    against the quality test plan (T4). Returns (evidence, 0, detail).
    Zero tokens: pure program execution. A failing pytest does NOT
    raise: the failure is written honestly into the report + evidence,
    and the submit program check then blocks the task (with pytest in
    the no-redo list, the driver does not re-run it — re-running the
    same tests on unchanged code is pointless)."""
    with db() as c:
        task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not task:
        raise RuntimeError("任务 %s 不存在" % tid)
    tech, workdir = _tech_workdir(pid)
    # F-RUN-8：先查计划，再跑测试。没有已完成的 T4 计划、或计划里没有
    # QC-N 用例编号，直接拦下、不空跑——run 1 里 T5 跑了 6 个通过的测试
    # 却只能写“无法判定”，第二次执行产出字节相同的证据，去重检查按设计
    # 拦下提交，任务永远过不了。计划是前提，不是可选项。
    with db() as c:
        plan_row = c.execute("SELECT result FROM tasks WHERE project_id=? AND dept='quality' AND title LIKE '%测试计划%' AND status='done' ORDER BY id LIMIT 1",
                             (pid,)).fetchone()
    plan_text = (plan_row["result"] or "") if plan_row else ""
    case_ids = _plan_case_ids(plan_text)
    if not case_ids:
        raise RuntimeError("T5 续跑前须先有 T4 的测试计划（已完成、含 QC-N 用例编号）：当前无可用计划，不空跑")
    # F-RUN-1：改代码类任务的测试在隔离 src/ 覆盖层里跑（见
    # _run_pytest_overlay）；建站类任务仍在平铺工作目录里跑。
    if template == "功能上线":
        summary = _run_pytest_overlay(str(workdir))
    else:
        summary = _run_pytest(str(workdir))
    test_files = _workdir_test_files(workdir)
    test_src = ""
    test_names = []
    for p in test_files:
        try:
            t = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            t = ""
        test_src += "\n" + t
        test_names += re.findall(r"def\s+(test_\w+)", t)
    coverage = []
    for cid in case_ids:
        hit = cid.lower() in test_src.lower()
        if not hit:
            for line in plan_text.splitlines():
                if cid.lower() in line.lower():
                    for tn in test_names:
                        if tn in line:
                            hit = True
                            break
                if hit:
                    break
        coverage.append((cid, hit))
    hashes = _file_hashes(str(workdir))
    passed = summary.startswith("pytest 实测通过")
    uncovered = [cid for cid, hit in coverage if not hit]
    if not case_ids:
        conclusion = "无法判定：测试计划未找到或其中无用例编号"
    elif passed:
        conclusion = ("通过" if not uncovered else
                      "未完全通过（%s 无对应测试）" % "、".join(uncovered))
    elif "未运行" in summary or "运行失败" in summary or "无测试被收集" in summary:
        # 测试根本没跑——写“未通过”会夸大；诚实结论是无法判定。
        # （证据仍含 pytest 实测断言，提交程序检查照样拦下任务。）
        conclusion = "无法判定：%s" % summary
    else:
        conclusion = "未通过"
    own_dir = Path(str(deploy.DEPLOY_ROOT) + "/" + str(pid) + "/task-" + str(tid))
    own_dir.mkdir(parents=True, exist_ok=True)
    report_name = "task-%d-pytest-report.md" % tid
    cov_lines = "\n".join("- %s：%s" % (cid, "有对应测试" if hit else "无对应测试")
                          for cid, hit in coverage) or "- （计划中无用例编号）"
    (own_dir / report_name).write_text(
        "# pytest 验收报告（任务 %d）\n\n- %s\n- 被测交付物：deploys/%d/task-%d（%s）\n- 覆盖：\n%s\n- 结论：%s\n" % (
            tid, summary, pid, tech["id"],
            "、".join("%s（md5 %s）" % (n, h[:8]) for n, h in sorted(hashes.items()) if h) or "（无文件）",
            cov_lines, conclusion),
        encoding="utf-8")
    cov_text = "；".join("%s %s" % (cid, "有对应测试" if hit else "无对应测试")
                        for cid, hit in coverage) or "计划中无用例编号"
    evidence = ("pytest 验收报告：%s\n%s\n被测交付物：deploys/%d/task-%d/%s\n覆盖：%s\n结论：%s" % (
        report_name, summary, pid, tech["id"],
        "、".join(sorted(hashes.keys())) or "（无文件）", cov_text, conclusion))
    return evidence, 0, "pytest 验收报告已出（%s）" % conclusion


def _extract_limit(text):
    """Default max_rounds from the T1 requirement doc. First number
    after max_rounds / 默认 / 上限 wins; 1..100 only, else None."""
    for pat in (r"max_rounds[^0-9]{0,30}?(\d+)",
                r"默认[^0-9]{0,20}?(\d+)\s*轮",
                r"上限[^0-9]{0,20}?(\d+)"):
        m = re.search(pat, text or "")
        if m:
            try:
                n = int(m.group(1))
            except Exception:
                continue
            if 1 <= n <= 100:
                return n
    return None


def _extract_code_limit(workdir):
    """Default handoff max_rounds from the modified maf.py. Tries the
    common shapes (HANDOFF_MAX_ROUNDS constant, `max_rounds or N`,
    `max_rounds=N` default). None when no shape is found — the check
    then fails honestly ('未找到上限默认值'), it does not guess."""
    # R-1: staged targets live under workdir/src/; a flat copy (if
    # any) is the unmodified baseline and must not mask the change.
    maf_path = Path(workdir) / "src" / "maf.py"
    if not maf_path.is_file():
        maf_path = Path(workdir) / "maf.py"
    if not maf_path.is_file():
        return None
    try:
        src = maf_path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None
    for pat in (r"HANDOFF_MAX_ROUNDS\s*=\s*(\d+)",
                r"max_rounds\s+or\s+(\d+)",
                r"MAX_ROUNDS\s*=\s*(\d+)",
                r"max_rounds\s*=\s*(\d+)"):
        m = re.search(pat, src)
        if m:
            try:
                n = int(m.group(1))
            except Exception:
                continue
            if 1 <= n <= 100:
                return n
    return None


def riskcheck_execute(pid, tid, ctx):
    """Four deterministic compliance checks on the tech task's workdir.
    Returns (evidence, 0, detail). Zero tokens. Checks give facts
    (file:line), never a release verdict — that is T6's model judgment
    plus the three-stage review."""
    with db() as c:
        task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not task:
        raise RuntimeError("任务 %s 不存在" % tid)
    tech, workdir = _tech_workdir(pid)
    # 1. 门禁保留：改动代码（非测试 .py 文件）里仍有 _precheck 调用点。
    gate_hits = []
    for p in sorted(Path(workdir).rglob("*.py")):
        if p.name.startswith("test_"):
            continue
        try:
            lines = p.read_text(encoding="utf-8", errors="ignore").splitlines()
        except Exception:
            continue
        for i, ln in enumerate(lines, 1):
            if "_precheck" in ln:
                gate_hits.append("%s:%d" % (p.name, i))
    gate_ok = bool(gate_hits)
    # 2. 密钥扫描（复用 deploy.secret_scan）。
    secrets = deploy.secret_scan(str(workdir))
    # 3. 受保护路径：改动文件清单不含 .env / 预算文件 / 门禁代码 / auth。
    protected = []
    for p in Path(workdir).rglob("*"):
        if not p.is_file() or "__pycache__" in p.parts:
            continue
        name = p.name
        if name in (".env", "one-budget.json", "gateway.py") or "auth" in name.lower():
            protected.append(name)
    prot_ok = not protected
    # 4. 上限值合规：T1 需求文档里的默认上限 == 改动代码里的默认值。
    with db() as c:
        req = c.execute("SELECT result FROM tasks WHERE project_id=? AND dept='strategy' AND title LIKE '%需求与验收标准%' AND status='done' ORDER BY id LIMIT 1",
                        (pid,)).fetchone()
    want = _extract_limit(req["result"] if req else "")
    got = _extract_code_limit(str(workdir))
    if want is None:
        limit_ok, limit_note = False, "需求文档中未找到默认上限值"
    elif got is None:
        limit_ok, limit_note = False, "代码中未找到 handoff 上限默认值"
    elif want == got:
        limit_ok, limit_note = True, "需求上限 %d == 代码上限 %d" % (want, got)
    else:
        limit_ok, limit_note = False, "需求上限 %d != 代码上限 %d" % (want, got)
    checks = [
        ("门禁保留", gate_ok, ("仍有 _precheck 调用点：" + "、".join(gate_hits[:5])) if gate_ok else "改动代码中无 _precheck 调用点"),
        ("密钥扫描", not secrets, "无疑似硬编码密钥" if not secrets else "发现疑似硬编码密钥：" + "、".join(secrets[:5])),
        ("受保护路径", prot_ok, "改动文件未碰受保护路径" if prot_ok else "改动文件含受保护路径：" + "、".join(sorted(set(protected)))),
        ("上限值合规", limit_ok, limit_note),
    ]
    all_ok = all(ok for _n, ok, _d in checks)
    own_dir = Path(str(deploy.DEPLOY_ROOT) + "/" + str(pid) + "/task-" + str(tid))
    own_dir.mkdir(parents=True, exist_ok=True)
    report_name = "task-%d-riskcheck-report.md" % tid
    (own_dir / report_name).write_text(
        "# 合规检查报告（任务 %d）\n\n- 被测交付物：deploys/%d/task-%d\n%s\n- 结论：%s\n" % (
            tid, pid, tech["id"],
            "\n".join("- %s：%s（%s）" % (n, "通过" if ok else "未通过", d) for n, ok, d in checks),
            "通过" if all_ok else "未通过"),
        encoding="utf-8")
    evidence = ("合规检查报告：%s\n被测交付物：deploys/%d/task-%d/%s\n%s\n结论：%s" % (
        report_name, pid, tech["id"],
        "、".join(sorted(p.relative_to(Path(workdir)).as_posix() for p in Path(workdir).rglob("*") if p.is_file())) or "（无文件）",
        "\n".join("%s：%s（%s）" % (n, "通过" if ok else "未通过", d) for n, ok, d in checks),
        "通过" if all_ok else "未通过"))
    return evidence, 0, "合规检查报告已出（%s）" % ("通过" if all_ok else "未通过")


def smoke_execute(pid, tid, ctx):
    """Self-deploy smoke test of the tech task's change. Returns
    (evidence, 0, detail). Zero tokens. Steps: assemble an isolated
    build (instance src + T2's modified .py files overlaid) -> start
    it via deploy.self_stage -> GET / must be 200 -> GET
    /api/maf/status must be configured -> run T2's test files against
    the staged build -> stop the staging server -> write the report.
    Not recorded in deploy_runs (report file is the evidence — the
    plan §5.4 trade-off, no deploy-center change for one smoke run)."""
    with db() as c:
        task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not task:
        raise RuntimeError("任务 %s 不存在" % tid)
    tech, workdir = _tech_workdir(pid)
    own_dir = Path(str(deploy.DEPLOY_ROOT) + "/" + str(pid) + "/task-" + str(tid))
    smoke_dir = own_dir / "smoke-stage"
    build_dir = smoke_dir / "build"
    if smoke_dir.exists():
        shutil.rmtree(smoke_dir)
    src_dir = Path(__file__).resolve().parent
    shutil.copytree(src_dir, build_dir / "src",
                    ignore=shutil.ignore_patterns("__pycache__", "*.bak-*", "*.pyc"))
    overlaid = []
    for p in sorted(Path(workdir).glob("*.py")):
        shutil.copy2(p, build_dir / "src" / p.name)
        overlaid.append(p.name)
    # R-1: staged targets live under workdir/src/ — overlay them too
    # (same relative paths win over the flat copies above).
    _src_tree = Path(workdir) / "src"
    if _src_tree.is_dir():
        for p in sorted(_src_tree.rglob("*.py")):
            rel = p.relative_to(_src_tree)
            dst = build_dir / "src" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dst)
            overlaid.append(rel.as_posix())
    test_files = [p.name for p in sorted(Path(workdir).glob("test_*.py"))] + \
        [p.name for p in sorted(Path(workdir).glob("src/test_*.py"))]
    port = deploy.free_port()
    runner = deploy.get_runner()
    slug = "route07-smoke-%d" % tid
    ctx2 = {"runner": runner, "staging_port": port}
    target = {"slug": slug, "kind": "self"}
    home_status, home_body, status_status, status_body = None, "", None, ""
    probe_file, pytest_summary = "", ""
    stage_info = ""
    try:
        stage_info = deploy.self_stage(ctx2, target, smoke_dir)
        base = "http://127.0.0.1:%d" % port
        home_status, home_body = deploy.http_get(base + "/")
        status_status, status_body = deploy.http_get(base + "/api/maf/status")
        # Probe: which maf.py does the staged build actually import?
        try:
            pr = subprocess.run([sys.executable, "-c",
                                 "from src import maf; print(maf.__file__)"],
                                capture_output=True, text=True, timeout=30,
                                cwd=str(build_dir),
                                env={**os.environ, "PYTHONPATH": str(build_dir)})
            probe_file = (pr.stdout or "").strip().splitlines()[-1] if (pr.stdout or "").strip() else ""
        except Exception as e:
            probe_file = ""
        pytest_summary = _run_pytest(str(build_dir))
    finally:
        try:
            runner.remove("staging-%s" % slug)
        except Exception:
            pass
    ok_home = (home_status == 200)
    ok_status = (status_status == 200 and "configured" in (status_body or ""))
    ok_pytest = pytest_summary.startswith("pytest 实测通过")
    ok_probe = bool(probe_file) and probe_file.startswith(str(build_dir))
    if not overlaid:
        conclusion = "未通过：技术工作目录内无改动文件可覆盖"
    elif not ok_home:
        conclusion = "未通过：GET / 返回 %s（要求 200）" % home_status
    elif not ok_status:
        conclusion = "未通过：/api/maf/status 未返回 configured"
    elif not ok_probe:
        conclusion = "未通过：冒烟构建未加载隔离代码（maf.py 解析到 %s）" % (probe_file or "未知")
    elif not ok_pytest:
        conclusion = "未通过：%s" % pytest_summary
    else:
        conclusion = "通过"
    report_name = "task-%d-smoke-report.md" % tid
    (own_dir / report_name).write_text(
        "# 上线冒烟报告（任务 %d）\n\n- 隔离端口：%d\n- %s\n- GET /：%s，内容 %d 字节\n- GET /api/maf/status：%s\n- 探针 maf.py：%s\n- 覆盖改动文件：%s\n- 测试文件：%s\n- %s\n- 结论：%s\n" % (
            tid, port, stage_info, home_status, len(home_body or ""),
            status_status, probe_file or "（未解析）",
            "、".join(overlaid) or "（无）", "、".join(test_files) or "（无）",
            pytest_summary, conclusion),
        encoding="utf-8")
    evidence = ("上线冒烟报告：%s\n隔离端口 %d；GET / 返回 %s；/api/maf/status 返回 %s（%s）；"
                "探针 maf.py：%s；%s\n结论：%s" % (
        report_name, port, home_status, status_status,
        "configured" if ok_status else "未返回 configured",
        probe_file or "（未解析）", pytest_summary, conclusion))
    return evidence, 0, "上线冒烟报告已出（%s）" % conclusion


# --- deliver (package the tech workdir, deploy it, return the URL) ---
def _zip_workdir(workdir):
    """Zip a workdir (excluding .git / __pycache__ / .venv). Returns bytes."""
    buf = io.BytesIO()
    root = Path(workdir)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                rel = p.relative_to(root)
                if rel.parts and rel.parts[0] in (".git", "__pycache__", ".venv"):
                    continue
                zf.write(p, str(rel))
    return buf.getvalue()


def deliver(c, pid, auto_deploy=False):
    """Package the first finished tech task's workdir and deploy it.
    Returns (run_id, port, slug, asset_id). The deploy thread is NOT
    started here: the caller must commit first, then start it and poll.
    Raises RuntimeError when there is no deliverable to deploy (the
    tech task produced nothing, or no tech task finished).
    auto_deploy is kept for signature compatibility but no longer
    writes any policy (路线 03 A7）：是否自动通过第 7 步，以创建派单时
    写入的 run 级预授权 / 项目级策略为准，由 driver 查 policy_allows 决定。"""
    tech = c.execute("SELECT * FROM tasks WHERE project_id=? AND dept='tech' AND status='done' ORDER BY id LIMIT 1",
                     (pid,)).fetchone()
    if not tech:
        raise RuntimeError("没有已完成的技术任务，无法交付（没有可部署的交付物）")
    workdir = str(deploy.DEPLOY_ROOT) + "/" + str(pid) + "/task-" + str(tech["id"])
    root = Path(workdir)
    if not root.is_dir() or not any(p.is_file() for p in root.rglob("*")):
        raise RuntimeError("技术任务 %s 的工作目录为空（%s），无法交付" % (tech["title"], workdir))
    # 路线 04 阶段三：交付类型由工作目录实际内容决定——有后端入口
    # （app.py / main.py / server.py）即为 python 应用（部署中心本就
    # 支持该类型：监听 PORT 环境变量），否则为静态站。不是按指令猜。
    kind = "python" if any((root / n).is_file() for n in ("app.py", "main.py", "server.py")) else "static"
    raw = _zip_workdir(workdir)
    if len(raw) > 2 * 1024 * 1024:
        raise RuntimeError("交付包 %d 字节超过单文件 2 MiB 上限，无法作为项目资料上传" % len(raw))
    used = c.execute("SELECT COALESCE(SUM(size),0) FROM assets WHERE project_id=?", (pid,)).fetchone()[0]
    if used + len(raw) > 20 * 1024 * 1024:
        raise RuntimeError("项目资料已达 20 MiB 上限，无法上传交付包")
    proj = c.execute("SELECT name FROM projects WHERE id=?", (pid,)).fetchone()
    aname = "dispatch-%s.zip" % time.strftime("%Y%m%d-%H%M%S")
    aid = c.execute("INSERT INTO assets(project_id,name,content,size) VALUES (?,?,?,?)",
                    (pid, aname, raw, len(raw))).lastrowid
    tid, slug, port, _tp = deploy.create_target(c, pid, kind, proj["name"], aid)
    rid, version = deploy.insert_run(c, tid, "")
    event(c, pid, "自动派单交付：已打包技术任务交付物，部署目标 %s（端口 %d），版本 %s" % (slug, port, version))
    return rid, port, slug, aid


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


# --- the driver ---
def _redo_block_reason(attempt, changed_files, has_files):
    """Whether a Codex (re)do must be blocked instead of submitting
    its evidence. Returns a reason string, or None to proceed.
    - First execution that produced no files: nothing to review.
    - A redo (attempt >= 2) that changed no file: the model rebuilt
      the same deliverable; submitting it would trip the duplicate
      check and burn another review cycle (run 8: two such redos,
      38,920 + 38,910 input tokens, byte-identical evidence)."""
    if not has_files:
        return "执行未产出交付文件"
    if attempt >= 2 and not changed_files:
        return "重做未改变交付物（与上次执行相同），停止重做"
    return None


def _verifier_objections(tid, pid=None):
    """Route 09: the MAF verifier's own words, for the next attempt.
    The verifier's detailed objections live in the task workdir
    (task-<tid>-maf-plan-verifier.txt, written by maf_execute) -- the
    evidence text only carries a one-sentence excerpt, so the planner
    never saw them. Returns the text (truncated) or '' when there is
    no verifier output to carry. Best-effort: never raises."""
    try:
        if pid is None:
            with db() as c:
                row = c.execute("SELECT project_id FROM tasks WHERE id=?", (tid,)).fetchone()
                pid = row["project_id"] if row else None
        if not pid:
            return ""
        wdir = Path(str(deploy.DEPLOY_ROOT) + "/" + str(pid) + "/task-" + str(tid))
        for mode in ("plan", "concurrent"):
            p = wdir / ("task-%d-maf-%s-verifier.txt" % (tid, mode))
            if p.is_file():
                text = p.read_text(encoding="utf-8").strip()
                if text:
                    return text[:1500]
        return ""
    except Exception:
        return ""


def _last_review_feedback(tid):
    """Route 09: the full review history for a redo -- ALL recent
    failed reviews (not just the latest one), the MAF verifier's
    detailed objections, and the latest director guide. The old code
    carried only the latest failure's problems + guidance, so the
    planner fixed one relayed point per round and the next round
    surfaced a new one (run 8/9: 15 rounds of whack-a-mole, §18.5).
    Total is capped (~4000 chars). Reading the verifier file can fail
    (no MAF output yet) -- then the old behaviour applies. Never
    raises."""
    with db() as c:
        fails = c.execute("SELECT id, stage, problems, guidance FROM review_records "
                          "WHERE task_id=? AND verdict='fail' ORDER BY id DESC LIMIT 3",
                          (tid,)).fetchall()
        # v92 item 4: 总监换技术方案（director_change_plan）的指导与
        # director_guide 同等重要，都要带给下一次执行。
        g = c.execute("SELECT guidance FROM review_records "
                      "WHERE task_id=? AND verdict IN ('director_guide','director_change_plan') ORDER BY id DESC LIMIT 1",
                      (tid,)).fetchone()
        pid_row = c.execute("SELECT project_id FROM tasks WHERE id=?", (tid,)).fetchone()
    parts = []
    for r in fails:
        stage_cn = {"dept": "部门", "quality": "质量", "final": "终审"}.get(r["stage"], r["stage"])
        item = "【%s驳回 #%s】" % (stage_cn, r["id"])
        if r["problems"]:
            item += "问题：" + str(r["problems"])[:600]
        if r["guidance"]:
            item += "；指导：" + str(r["guidance"])[:600]
        parts.append(item)
    ver = _verifier_objections(tid, pid_row["project_id"] if pid_row else None)
    if ver:
        parts.append("核对员异议（核对员原文摘录）：\n" + ver)
    if g and (g["guidance"] or "").strip():
        parts.append("总监指导：" + g["guidance"])
    out = "\n".join(parts)
    return out[:4000] if out else None


def _submit_or_block(c, run_id, pid, tid, task, evidence):
    """Submit evidence for review. Returns (ok, reason): True on
    submit; False + the program-check reason on rejection. Blocking
    is the CALLER's decision (路线 04 F10): a rejection is a fixable
    defect, not a terminal verdict — codex/text tasks may redo once
    with the reason as feedback (bounded by MAX_EXEC_ATTEMPTS);
    n8n_test evidence is deterministic, so its rejection still
    blocks immediately. The old driver called submit_task inside a
    bare try/except that only wrote an events row — three tasks in
    the 8 rounds left no trace in the run log (run 8 task 61, run 4
    task 37 3rd attempt, run 1 task 20). On True the caller owns
    the status change and task_history insert."""
    try:
        review.submit_task(c, task, evidence)
    except review.ReviewError as e:
        return False, str(e)
    return True, ""


def _start_diagnosis_run(run_id):
    """Start a diagnosis run's driver thread, after its row is visible.
    The row is created inside _finish's transaction, which has not
    committed yet when _finish returns; poll for visibility (up to
    ~30 s) before calling run_dispatch, so the thread never starts on
    a row it cannot see. v96 item 3 (run 102): NOT a daemon thread --
    a daemon thread dies with the parent process, and the parent here
    is a one-shot dispatch process that exits right after _finish, so
    the diagnosis run was created but never started (zombie: status
    running, 0 steps, 0 spend, no driver process). A non-daemon thread
    keeps the interpreter alive until the diagnosis run finishes; the
    parent lingering is correct, a run is genuinely in flight. Never
    raises: a start failure is recorded as an event + a step row on
    the diagnosis run (best-effort), never swallowed silently."""
    try:
        for _ in range(15):
            try:
                with db() as c:
                    row = c.execute("SELECT id FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
                if row:
                    break
            except Exception:
                pass
            time.sleep(2)
        run_dispatch(run_id)
    except Exception as e:
        # v96 item 3: record the thread failure where the observer
        # can see it (event + step row on the diagnosis run).
        # Best-effort: the DB itself may be the failure.
        try:
            with db() as c:
                _row = c.execute("SELECT project_id FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
                if _row:
                    event(c, _row["project_id"], "独立诊断启动失败（run %d）：%s" % (run_id, e))
                    log_step(c, run_id, "诊断启动", "诊断 run 启动失败：%s" % e, 0, "error")
        except Exception:
            pass


def _maybe_auto_diagnose(c, run_id, status, error, record_id=None):
    """v92 item 7: auto-diagnosis trigger (repair-path discovery). After
    a dispatch failure is recorded, create an independent diagnosis
    dispatch for it -- unless this run already IS a diagnosis, or an
    open diagnosis for the same failure already exists. The diagnosis
    instruction carries the [独立诊断] marker, so it passes the N4 gate
    (item 1) as a new task, not a retry; it is bounded by
    DIAGNOSIS_BUDGET_TOKENS and the global-remaining check. The
    diagnosis run's driver thread is started (delayed, visibility
    checked) by _start_diagnosis_run. Returns the new run id, or None.
    Never raises: a trigger failure is logged as an event, not an error."""
    run = None
    try:
        from . import evolution as evo
        run = c.execute("SELECT * FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
        if not run:
            return None
        instruction = run["instruction"] or ""
        if evo.is_diagnosis_instruction(instruction):
            return None
        pid = run["project_id"]
        # Dedupe: an open diagnosis already covering this run.
        dup = c.execute(
            "SELECT id FROM dispatch_runs WHERE status='running' AND "
            "instruction LIKE '%[独立诊断]%' AND instruction LIKE ?",
            ("%%run #%d%%" % run_id,)).fetchone()
        if dup:
            return None
        rec = ("记录#%d" % record_id) if record_id else "（无三振记录）"
        diag_instruction = (
            "[独立诊断] 派单失败根因诊断：run #%d（项目 #%d）终态 %s，%s。\n"
            "请独立诊断失败根因（读源码、查日志、查历史任务、查三振记录），"
            "给出根因与修复方案，不要直接重试原任务。\n"
            "原失败：%s" % (run_id, pid, status, rec, (error or "")[:500]))
        diag_run_id, diag_pid, _tmpl = create_dispatch(
            c, diag_instruction, template="独立诊断",
            budget_tokens=DIAGNOSIS_BUDGET_TOKENS, auto_deploy=False, kind="formal")
        event(c, pid, "派单失败已自动创建独立诊断（项目 #%d，run %d，%s）" % (diag_pid, diag_run_id, rec))
        # v97 item 5: the diagnosis run is started as a DETACHED
        # subprocess, not a thread. Run 103 (2026-12-06 19:30:58):
        # the v96 non-daemon thread still died with "cannot schedule
        # new futures after interpreter shutdown" -- maf.py calls
        # asyncio.run() (3 places) and a thread that outlives the
        # parent's main work hits a shutting-down interpreter, so
        # both MAF calls failed with zero metering and the run
        # stopped_budget on two uncertain reservations (196,967).
        # A fresh interpreter has no shutdown race: it runs
        # _start_diagnosis_run (poll for row visibility, then
        # run_dispatch) and exits on its own. start_new_session
        # detaches it from the parent's process group so a parent
        # exit / signal cannot take it down. stdout/stderr go to a
        # log file (the thread's failure was only visible via the
        # event + step row; the subprocess keeps its own log too).
        # The environment is inherited (the ONE_* paths + .env
        # keys), exactly as the dispatch process itself was started.
        # Never both: the thread spawn is removed, not kept as a
        # fallback -- two starters would double-run the diagnosis.
        # A spawn failure propagates to the outer handler below
        # (recorded as an event, never silent).
        _diag_log = "/tmp/diagnosis-run%d.log" % diag_run_id
        try:
            _logf = open(_diag_log, "ab")
        except Exception:
            _logf = subprocess.DEVNULL
        try:
            subprocess.Popen(
                [sys.executable, "-c",
                 "import os, sys; sys.path.insert(0, os.environ.get('ONE_OS_ROOT') or '.'); "
                 "from src import dispatch; "
                 "dispatch._start_diagnosis_run(%d)" % diag_run_id],
                start_new_session=True, stdout=_logf, stderr=_logf,
                stdin=subprocess.DEVNULL, close_fds=True)
        finally:
            if _logf is not subprocess.DEVNULL:
                try:
                    _logf.close()
                except Exception:
                    pass
        return diag_run_id
    except Exception as e:
        try:
            event(c, run["project_id"] if run else 0, "自动诊断触发失败：%s" % e)
        except Exception:
            pass
        return None


def _finish(c, run_id, status, error="", deliver_url=""):
    # Only a run still 'running' may be finished: a user cancel (which
    # sets 'cancelled') must win over a later driver finish, and a
    # budget stop must not be overwritten by a later generic failure.
    # 交付地址存公共地址（路线 03 A10）；本地 127.0.0.1 地址只留在
    # deploy_runs 的 evidence 里作真实依据。
    public_url = deploy.public_url_from_local(deliver_url) if deliver_url else ""
    cur = c.execute("UPDATE dispatch_runs SET status=?,error=?,deliver_url=?,finished=CURRENT_TIMESTAMP WHERE id=? AND status='running'",
              (status, error[:2000], public_url or deliver_url, run_id))
    # Route 08: a run that really ends failed / stopped_budget is
    # auto-recorded as a failure (category 部门执行). Preset-blocked /
    # X1 states are not run-final statuses and are not recorded.
    # Best-effort: bookkeeping never breaks the driver.
    if cur.rowcount > 0 and status in ("failed", "stopped_budget"):
        try:
            from . import evolution as evo
            # Item 5 (E02/F4-F5): canonical title, no run number --
            # the strike key is (version, category, title), so a
            # per-run title could never accumulate strikes, and
            # sync_failures used a different title format and
            # re-recorded every hook-recorded failure. Run id stays
            # in the evidence; the problem text names the run.
            _rec = evo.record_failure(c, "部门执行", evo.dispatch_failure_title(status),
                               error or "派单轮次以 %s 结束" % status,
                               evidence="run_id=%d" % run_id)
            # v92 item 7: auto-diagnosis trigger. After the failure is
            # recorded, create an independent diagnosis dispatch for
            # it (bounded budget, N4-allowed by its marker, deduped).
            # Best-effort: a trigger failure never breaks the finish.
            try:
                _maybe_auto_diagnose(c, run_id, status, error,
                                     record_id=(_rec or {}).get("id"))
            except Exception:
                pass
        except Exception:
            pass
    # F8: a run that ends must not leave a task 'running' (or
    # 'review' — run 44's zombies were in 'review') forever (run 8:
    # project 11 task 66 ops was still 'running' after the budget
    # stop). Mark the leftovers blocked for a human to pick up, and
    # say so in the project events. When the run finished cleanly no
    # task is running, so this is a no-op.
    row = c.execute("SELECT project_id FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
    if row:
        stuck = c.execute("SELECT id, title FROM tasks WHERE project_id=? AND status IN ('running','review')",
                          (row["project_id"],)).fetchall()
        if stuck:
            c.execute("UPDATE tasks SET status='blocked' WHERE project_id=? AND status IN ('running','review')",
                      (row["project_id"],))
            for t in stuck:
                event(c, row["project_id"], "任务 %s：派单以 %s 结束，执行未完成，已标记待人工" % (t["title"], status))


def _archive_is_protected(instruction_text, basename):
    """v100 item 1: True when the instruction names `basename` as a
    standalone workdir-root path (not as the tail of a longer path).
    The basename must appear NOT preceded by "/" (or a word char,
    "." or "-") and NOT followed by a word char, "." or "-", so
    "task-907-maf-sequential-analyst-filled-r1.txt" protects the
    root file, but "archive-before-run100/task-907-...-r3.txt" does
    not protect the same-named root file (that root file is the
    previous round's copy and still archives normally, while the
    archive file itself is protected by the per-round subdirectory).
    Pure string scan, no I/O."""
    if not instruction_text or not basename:
        return False
    _pat = re.compile(r"(?<![/\w.\-])" + re.escape(basename) + r"(?![\w.\-])")
    return bool(_pat.search(instruction_text or ""))


def _maf_draft_write_target(workdir, name, protected_text=None):
    """(path, display_name) for a MAF draft write.

    v101 item 2 (run 100 resume-14, head cause): the fill-in's filled
    draft overwrote the instruction-named revision baseline at the
    workdir root (dace61a5 -> a481520d). The v100 archive protection
    only covers the archive step, not in-round draft writes -- and
    the archive step had deliberately LEFT the baseline at root so
    the analyst could read it, which is exactly where the new round's
    draft then wrote. When the target file already exists AND the
    run instruction names it as a standalone workdir-root path (the
    same test as the archive step, _archive_is_protected), the write
    is redirected into the current round's archive subdirectory
    (archive-before-run<id>/round-<NN>/, the one the archive step
    created at task start), so the baseline survives the round.
    Otherwise the write goes to the workdir root as before.
    display_name is the workdir-relative posix name for the evidence
    (bare name at root, archive-.../round-<NN>/<name> when
    redirected). Never raises: on any surprise it falls back to the
    plain root path (the pre-v101 behaviour).
    """
    try:
        _wd = Path(workdir)
        _target = _wd / name
        if protected_text and _target.exists() and _archive_is_protected(
                protected_text, name):
            # Redirect: the current round's archive subdirectory --
            # the highest round-* under the highest archive-before-run*
            # dir (the archive step creates it at task start; its
            # number is the current round's). Numeric sort, not
            # lexicographic (round-9 < round-10).
            _best = None  # ((run_no, round_no), path)
            for _d in _wd.glob("archive-before-run*/round-*"):
                try:
                    _run_no = int(_d.parent.name.rsplit(
                        "archive-before-run", 1)[1])
                    _round_no = int(_d.name.rsplit("round-", 1)[1])
                except (ValueError, IndexError):
                    continue
                _key = (_run_no, _round_no)
                if _best is None or _key > _best[0]:
                    _best = (_key, _d)
            if _best is not None:
                _dest = _best[1]
            else:
                # No round dir yet (nothing was archived this round,
                # so the archive step created no round-*): use
                # round-01 under the highest archive-before-run* dir.
                _roots = []
                for _r in _wd.glob("archive-before-run*"):
                    if not _r.is_dir():
                        continue
                    try:
                        _roots.append((int(_r.name.rsplit(
                            "archive-before-run", 1)[1]), _r))
                    except (ValueError, IndexError):
                        continue
                if _roots:
                    _dest = max(_roots)[1] / "round-01"
                else:
                    _dest = _wd / "archive-before-run0" / "round-01"
            _dest.mkdir(parents=True, exist_ok=True)
            _target = _dest / name
        try:
            _display = _target.relative_to(_wd).as_posix()
        except ValueError:
            _display = _target.name
        return _target, _display
    except Exception:
        try:
            return Path(workdir) / name, name
        except Exception:
            return Path(name), name


def _archive_prev_round_files(workdir, tid, run_id, protected_text=None):
    """v96 item 8 (run 100 resume-8, head cause): move the previous
    run's round evidence files for this task out of the workdir root
    before the task executes again in this run, so a resume's r1
    cannot overwrite the last run's r1 (the pre-v96 failure: every
    resume round overwrote the previous run's same-named files, and
    the observer could only read the latest run). Best-effort (never
    breaks the task): returns the count of files moved (0 when the
    workdir is missing or nothing matched).
    v100 item 1 (run 100 resume-13, head cause): the archive was a
    SINGLE-GENERATION overwrite buffer -- every round moved its files
    into the same archive-before-run<run_id>/ top level, overwriting
    same-named files already there, so the archive step destroyed
    the instruction-named baselines (the reference baseline 513c4568
    became ded53a94; the revision baseline a4424448 was moved into
    the archive) BEFORE MAF started. Two changes: (a) each round
    archives into its own per-round subdirectory
    (archive-before-run<run_id>/round-<NN>/), so an archive file is
    never overwritten by a later round; (c) files the current
    instruction names as standalone workdir-root paths are skipped
    (protected_text, usually the run instruction) -- the task's own
    input stays in place. The archive directory is still named by
    run, and the round subdirectory by sequence within it."""
    try:
        _wd = Path(workdir)
        if not _wd.is_dir():
            return 0
        _arch = _wd / ("archive-before-run%d" % run_id)
        _arch.mkdir(parents=True, exist_ok=True)
        _to_move = []
        for _p in sorted(_wd.glob("task-%d-*" % tid)):
            if not _p.is_file():
                continue
            if _archive_is_protected(protected_text, _p.name):
                continue
            _to_move.append(_p)
        if not _to_move:
            return 0
        _existing = sorted(
            d.name for d in _arch.iterdir()
            if d.is_dir() and d.name.startswith("round-")
            and d.name[6:].isdigit())
        _n = (int(_existing[-1][6:]) + 1) if _existing else 1
        _dest = _arch / ("round-%02d" % _n)
        _dest.mkdir(parents=True, exist_ok=True)
        _moved = 0
        for _p in _to_move:
            try:
                _p.replace(_dest / _p.name)
                _moved += 1
            except Exception:
                continue
        return _moved
    except Exception:
        return 0


def _diagnosis_deliver_decision(diag):
    """(ok, reason) for the 独立诊断 deliver branch. diag is the
    diagnosis task row (id/title/status/review_stage) or None. v96
    item 2 (run 102): only a doc task whose DB status is 'done'
    delivers; any other status (blocked, escalated, review, running)
    fails, naming the task + status. The old branch decided on the
    run-local `blocked` list, which the escalate path never updates.
    Pure, no model call."""
    if diag is None:
        return False, "诊断任务不存在"
    if diag["status"] != "done":
        _st = "%s（%s%s）" % (diag["title"], diag["status"],
                             ("，%s" % diag["review_stage"]) if diag["review_stage"] else "")
        return False, "诊断任务未通过审核（%s）" % _st
    return True, ""


def _t2_gate_reason(gate_row):
    """The T2-gate block reason for a strategy-doc task row, or "" when
    T2 may start. v96 item 6a (run 100 resume-8): T2 must not start
    from a T1 that has not passed review. A missing row (no T1 in
    this project) and a 'done' T1 both let T2 proceed. Pure."""
    if gate_row is None:
        return ""
    if gate_row["status"] == "done":
        return ""
    return ("T1 未通过，T2 不开工：需求文档任务“%s”状态为 %s%s，"
            "不以被驳回的稿件启动技术实现" % (
                gate_row["title"], gate_row["status"],
                ("（%s）" % gate_row["review_stage"]) if gate_row["review_stage"] else ""))


def _db_blocked_titles(c, pid):
    """Titles of this project's tasks that are blocked / escalated in
    the DB right now: status='blocked', status='escalated', or
    status='review' with review_stage='escalated'. v96 item 2 (run
    102): the deliver decision must not rely on the run-local
    `blocked` list alone -- _escalate_exec_failure sets status=
    'review'/review_stage='escalated' without touching that list, and
    review-loop blocking never updates it either, so a blocked task
    could still be delivered as done. 'ready'/'pending' tasks are NOT
    included (never reached is not blocked). Pure DB read."""
    rows = c.execute(
        "SELECT title FROM tasks WHERE project_id=? AND "
        "(status='blocked' OR status='escalated' OR "
        "(status='review' AND review_stage='escalated'))",
        (pid,)).fetchall()
    return [r["title"] for r in rows]


def _block_task(c, pid, tid, title, reason):
    """Mark a task blocked and move the queue on: advance() sets the
    next pending task to 'ready' (it only runs when no task is
    ready/running/review/escalated, so a blocked task unblocks it)."""
    c.execute("UPDATE tasks SET status='blocked' WHERE id=?", (tid,))
    event(c, pid, "%s：%s，已标记待人工" % (title, reason))
    advance(c, pid)


def _escalate_exec_failure(c, pid, tid, title, reason):
    """v92 item 6: after MAX_EXEC_ATTEMPTS execution failures the task
    is NOT blocked -- it is escalated to the director for a method
    change (change_tool / change_plan / guide / reassign). Sets the
    task to review/escalated and opens an escalation row, so the
    task loop's escalated branch runs _review_loop (decide_escalation
    + apply_escalate) for it in this run or on the next run/resume.
    Returns False when the task already used its escalation rounds
    (MAX_ESCALATIONS) -- the caller then blocks it honestly instead
    of escalating forever. Budget, keys and gates are untouched."""
    row = c.execute("SELECT escalation_rounds FROM tasks WHERE id=?", (tid,)).fetchone()
    rounds = int((row["escalation_rounds"] or 0) if row else 0)
    if rounds >= review.MAX_ESCALATIONS:
        return False
    c.execute("UPDATE tasks SET status='review', review_stage='escalated' WHERE id=?", (tid,))
    bundle = {"failure": reason, "kind": "exec_failure",
              "attempts": MAX_EXEC_ATTEMPTS}
    c.execute("INSERT INTO escalations(task_id,stage,reason,bundle_json) VALUES (?,?,?,?)",
              (tid, "dept", "执行失败 %d 次，需换方法：%s" % (MAX_EXEC_ATTEMPTS, reason),
               json.dumps(bundle, ensure_ascii=False)))
    c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
              (tid, "exec_escalated", "执行失败 %d 次，升级待总监换方法：%s" % (MAX_EXEC_ATTEMPTS, reason)))
    event(c, pid, "%s：执行失败 %d 次，已升级待总监换方法" % (title, MAX_EXEC_ATTEMPTS))
    return True


def _cancelled(run_id):
    with db() as c:
        r = c.execute("SELECT status FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
        return bool(r and r["status"] == "cancelled")


def _estopped():
    """统一门禁：全局紧急停止是否启用。旗标读失败视为未停止
    （get_flag 内已处理表不存在等异常）；其他路径 fail closed 由调用方定。"""
    with db() as c:
        return get_flag(c, 'emergency_stop') == '1'


def _estop_finish(run_id, pid):
    """紧急停止收尾：记步 + 事件 + 以 stopped 收尾（只对仍 running 的 run 生效）。"""
    with db() as c:
        log_step(c, run_id, "紧急停止", "紧急停止已启用，派单停止", 0, "stopped")
        event(c, pid, "自动派单因紧急停止而停止")
        _finish(c, run_id, "stopped", "紧急停止已启用")


def _add_spent(run_id, used):
    """Add used input tokens to the run counter. Returns the new total."""
    with db() as c:
        row = c.execute("SELECT used_tokens FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
        spent = int(row["used_tokens"] or 0) + int(used or 0)
        c.execute("UPDATE dispatch_runs SET used_tokens=? WHERE id=?", (spent, run_id))
        return spent


def _settled_run_spent(spent, baseline, run_id=None, spent_snapshot=None):
    """Effective run spend for stop decisions (R-2): the budget file is
    the settlement authority — max(driver counter, file used since run
    start). Any failure to read the file falls back to the counter.
    V58: when run_id + spent_snapshot (the {run_id: used_tokens} map
    taken at run start) are given, the file delta is attributed per
    run — other runs' spend since the snapshot is subtracted, so a
    parallel batch no longer charges other runs' spend to this run
    (run 45: stopped at 42% of its cap; the window increment 536,348
    was run 45's 209,602 + run 46's 75,290 + run 47's 211,121 + 3
    unsettled Codex reservations 40,335). Runs created after the
    snapshot have no entry and count at their full used_tokens as
    'other'. Without run_id/snapshot the old behavior is kept
    (backward compatible for existing callers/tests). Residual leak,
    accepted and conservative: other runs' UNSETTLED reservations
    still sit in the file delta — bounded, and the stop stays
    conservative (never under-counts this run)."""
    if baseline is None:
        return spent
    try:
        used = read_budget().get("used")
    except Exception:
        return spent
    if not isinstance(used, int):
        return spent
    settled = used - int(baseline)
    if settled <= 0:
        return spent
    if run_id is not None and spent_snapshot:
        try:
            with db() as c:
                _cur = {int(r["id"]): int(r["used_tokens"] or 0)
                        for r in c.execute("SELECT id, used_tokens FROM dispatch_runs").fetchall()}
        except Exception:
            return max(spent, settled)
        _other = 0
        for _rid, _u in _cur.items():
            if _rid == run_id:
                continue
            _other += max(0, _u - int(spent_snapshot.get(_rid, 0) or 0))
        _own = settled - _other
        return max(spent, _own) if _own > 0 else spent
    return max(spent, settled)


def _try_x1_for_final(c, pid, tid):
    """Apply an X1 exception for a non-tech text task whose final
    review was refused for lack of a test record (R-3). Uses the
    existing approve path with the quality director (E016) as
    approver; every X1 eligibility rule still applies — the gate is
    NOT loosened. Returns True when an exception was approved (the
    caller retries final review once), False otherwise."""
    task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not task or task["dept"] == "tech":
        return False
    ver = conflict.current_version(c, tid)
    q_models = conflict.resolve_position_models(c, "quality", director_of("quality"))
    if not q_models:
        return False
    try:
        review.approve_final_gate_exception(
            c, pid, tid, ver, "X1",
            "非技术类文本任务：部门与质量评审均已通过，无自动化测试记录，终审前自动申请 X1 例外",
            q_models[0])
    except review.ReviewError:
        return False
    return True


_PASS_EVIDENCE_MIN_CHARS = 10
_PASS_EVIDENCE_ENGAGEMENT = ("复核", "已核对", "已修正", "已落实", "已补",
                             "①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧", "⑨", "⑩",
                             "一点", "两点", "三点", "四点", "五点")


def _latest_maf_reviewer_text(pid, tid):
    """The latest MAF reviewer/verifier output text for a task (or
    ''). Read from the newest task-<tid>-maf-*.json in the workdir —
    the same files maf_execute lands. Never raises: a missing workdir
    or unparseable file means 'no reviewer text', and only the
    evidence-non-empty rules apply. Pure file read, no model call."""
    try:
        wd = Path(str(deploy.DEPLOY_ROOT) + "/" + str(pid) + "/task-" + str(tid))
        cands = sorted(wd.glob("task-%d-maf-*.json" % tid),
                       key=lambda p: p.stat().st_mtime)
        if not cands:
            return ""
        data = json.loads(cands[-1].read_text(encoding="utf-8"))
        parts = []
        for o in data.get("outputs") or []:
            if (o.get("agent") or "") in ("reviewer", "verifier"):
                t = (o.get("text") or "").strip()
                if t:
                    parts.append(t)
        return "\n\n".join(parts)[:4000]
    except Exception:
        return ""


def _check_pass_evidence(evidence, reviewer_text=None):
    """V65: program check on a stage review's pass evidence (run 69:
    the MAF reviewer twice judged '不可直接判通过', yet dept/quality/
    final passed anyway — and all three pass records had EMPTY
    evidence, against the v8 instruction's explicit rule). Returns
    (ok, reason):
    (1) evidence must be non-empty after stripping;
    (2) evidence must be at least _PASS_EVIDENCE_MIN_CHARS long —
        a one-word '通过' is not evidence;
    (3) when this round's MAF reviewer rejected the deliverable
        (_maf_reviewer_rejects), a stage pass must engage with it:
        the evidence must reference the review (复核 / an issue number
        / a '已…' fix note). A generic '文档结构完整' does not count.
    Limits, stated honestly: this checks ENGAGEMENT, not truth — it
    cannot verify the evidence's claims are correct. The stronger
    control (the MAF reviewer gate) stays OFF by parent decision.
    Pure, no model call."""
    ev = (evidence or "").strip()
    if not ev:
        return False, "pass 的 evidence 为空：须写明判断依据（引用证据里的具体内容），空 evidence 不得放行"
    if len(ev) < _PASS_EVIDENCE_MIN_CHARS:
        return False, ("pass 的 evidence 过短（仅 %d 字）：须写明判断依据，"
                       "空泛表述不得放行" % len(ev))
    if reviewer_text and _maf_reviewer_rejects(reviewer_text):
        if not any(k in ev for k in _PASS_EVIDENCE_ENGAGEMENT):
            return False, ("复核员判不可直接判通过，pass 的 evidence 未回应复核员指出的问题"
                           "（须提及复核结论或逐项回应）")
    return True, ""


_TOKEN_CAP_SETTLED_RE = re.compile(r"累计\s*(\d+)\s*/\s*上限")


def _token_cap_settled_tokens(exc):
    """V65: settled tokens of a MAF workflow-cap failure (run 71: the
    r3 workflow's meter total 83,807 was settled into the budget file
    by maf.py — actual=meter total — but the re-raised MafError
    carries no .used, so the driver recorded 0 in dispatch_steps
    while the budget gate counted 505,225 against a 421,418 run row).
    The meter total travels in the error message itself ('工作流 Token
    已达上限（累计 83807 / 上限 60000）'), so it is recoverable here
    without touching maf.py. Only applies to token_cap errors (the
    message must name the cap); anything else returns 0. Pure regex,
    no model call."""
    try:
        msg = str(exc or "")
    except Exception:
        return 0
    if "token_cap" not in msg:
        return 0
    m = _TOKEN_CAP_SETTLED_RE.search(msg)
    if not m:
        return 0
    try:
        return int(m.group(1))
    except Exception:
        return 0


def _review_loop(run_id, pid, tid, budget_tokens, spent, baseline=None, spent_snapshot=None):
    """Walk one submitted task through the three-stage review with
    model reviewers and a model director on escalation. Returns
    (outcome, spent). Outcomes: 'done' (accepted) | 'ready' (the task
    was sent back for re-execution: the caller re-runs the executor) |
    'blocked' (gave up honestly) | 'waiting_user' (needs the user) |
    'failed' (unrecoverable) | 'budget' (run budget exhausted) |
    'project_budget' (project budget exhausted) | 'stopped' (紧急停止)."""
    while True:
        with db() as c:
            # 统一门禁：每轮先查紧急停止，不再发起新的模型调用。
            if get_flag(c, 'emergency_stop') == '1':
                return "stopped", spent
            task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
            if not task:
                return "failed", spent
            status, stage = task["status"], task["review_stage"]
            # Evidence lives in review_records (verdict='submit'), not in
            # the tasks table (there is no evidence column there).
            sub = c.execute("SELECT evidence FROM review_records WHERE task_id=? AND verdict='submit' ORDER BY id DESC LIMIT 1",
                            (tid,)).fetchone()
            evidence = sub["evidence"] if sub else ""
        if status == "done":
            return "done", spent
        if status == "blocked":
            return "blocked", spent
        if status == "ready":
            return "ready", spent
        if stage == "final_user":
            return "waiting_user", spent
        if stage == "escalated":
            spent = _settled_run_spent(spent, baseline, run_id=run_id, spent_snapshot=spent_snapshot)
            if spent >= budget_tokens:
                return "budget", spent
            with db() as c:
                prem = project_remaining(c, pid)
            if prem <= 0:
                return "project_budget", spent
            try:
                dec, used = decide_escalation(pid, tid, min(budget_tokens - spent, prem))
            except Exception as e:
                with db() as c:
                    log_step(c, run_id, "升级失败", "总监决策调用失败：%s" % e, 0, "error")
                return "blocked", spent
            spent = _add_spent(run_id, used)
            with db() as c:
                try:
                    res = review.apply_escalate(c, pid, tid, decision=dec["decision"],
                                                note=dec.get("note", ""),
                                                new_assignee=dec.get("new_assignee") or None,
                                                cause=dec.get("cause", "supervisor"),
                                                taskforce_budget=dec.get("taskforce_budget"),
                                                taskforce_members=dec.get("taskforce_members"),
                                                budget=read_budget(),
                                                run_remaining=budget_tokens - spent,
                                                # v92 item 6: 总监换工具/换方案的字段。
                                                new_mode=dec.get("new_mode") or None,
                                                new_plan=dec.get("new_plan") or None)
                    log_step(c, run_id, "总监决策", "%s：%s" % (dec["decision"], dec.get("note", "")[:200]), used, "ok")
                except review.ReviewError as e:
                    log_step(c, run_id, "总监决策失败", str(e), used, "error")
                    return "blocked", spent
            # apply_escalate returns {'status': 'ready'|'done'|'review'|'switchboard'}.
            st = res.get("status", "ready")
            if st == "done":
                return "done", spent
            if st == "review":
                continue
            if st == "switchboard":
                return "blocked", spent
            return "ready", spent
        if stage not in ("dept", "quality", "final"):
            return "failed", spent
        spent = _settled_run_spent(spent, baseline, run_id=run_id, spent_snapshot=spent_snapshot)
        if spent >= budget_tokens:
            return "budget", spent
        with db() as c:
            if project_remaining(c, pid) <= 0:
                return "project_budget", spent
        try:
            verdict, used = review_by_model(pid, tid, stage, evidence)
        except Exception as e:
            with db() as c:
                log_step(c, run_id, "审核失败", "%s 阶段审核调用失败：%s" % (stage, e), 0, "error")
            return "blocked", spent
        spent = _add_spent(run_id, used)
        # V65: program check on a pass verdict's evidence (run 69: three
        # pass records with EMPTY evidence, against the instruction's
        # explicit rule, while the MAF reviewer had rejected twice). A
        # pass that fails the check is converted to a fail BEFORE
        # apply_review, so the task goes back for re-execution instead
        # of being wrongly passed; the interception is logged as its
        # own step. A fail verdict is untouched.
        if verdict.get("verdict") == "pass":
            _ev_ok, _ev_reason = _check_pass_evidence(
                verdict.get("evidence", ""),
                _latest_maf_reviewer_text(pid, tid))
            if not _ev_ok:
                verdict = dict(verdict)
                verdict["verdict"] = "fail"
                verdict["problems"] = "评审 evidence 程序检查未通过：%s" % _ev_reason
                verdict["reasons"] = _ev_reason
                verdict["changes"] = "请补齐 pass 的 evidence（写明判断依据，逐项回应复核员指出的问题）后重新评审"
                verdict["guidance"] = "pass 的 evidence 不得为空，须逐项回应复核员指出的问题"
                with db() as c:
                    log_step(c, run_id, "评审证据检查",
                             "%s 阶段 pass 被程序检查拦下：%s" % (stage, _ev_reason), 0, "error")
        with db() as c:
            def _apply_once():
                try:
                    _res = review.apply_review(c, pid, tid, stage, verdict["reviewer"],
                                               reviewer_model_id=verdict.get("model_id"),
                                               verdict=verdict["verdict"],
                                               problems=verdict.get("problems", ""),
                                               reasons=verdict.get("reasons", ""),
                                               changes=verdict.get("changes", ""),
                                               guidance=verdict.get("guidance", ""),
                                               evidence=verdict.get("evidence", ""))
                    log_step(c, run_id, "审核", "%s 阶段 %s（%s）：%s" % (
                        stage, verdict["verdict"], verdict["reviewer"],
                        (verdict.get("problems") or verdict.get("reasons") or "通过")[:200]), used, "ok")
                    return True, _res
                except review.ReviewError as e:
                    return False, e
            ok, res = _apply_once()
            if not ok and stage == "final" and "终审前须先通过自动化测试（尚无测试记录）" in str(res):
                # R-3: non-tech text task, dept+quality already passed,
                # final refused only for lack of a test record — apply
                # X1 (quality director approves, X1 rules unchanged)
                # and retry final review once.
                if _try_x1_for_final(c, pid, tid):
                    log_step(c, run_id, "终审例外", "X1 例外已批准（质量总监），重试终审", 0, "ok")
                    ok, res = _apply_once()
            if not ok:
                log_step(c, run_id, "审核失败", "%s 阶段应用结论失败：%s" % (stage, res), used, "error")
                return "blocked", spent
        # Loop again: the task's new status/stage decides the next step
        # (next stage, 'ready' for re-execution, 'escalated', 'done').


def run_dispatch(run_id):
    """Entry point (main.py starts one thread per run). The inner driver
    owns every terminal path; this wrapper guarantees the run releases
    the employees it holds, whatever happened (done / failed / stopped /
    cancelled / interrupted / exception). Releasing is idempotent, and
    reconcile_stale_runs does the same for runs killed by a restart."""
    try:
        with db() as c:
            _r = c.execute("SELECT template FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
        if _r and _r["template"] == "自主执行":
            from . import engine
            engine.run(run_id)
        else:
            _run_dispatch_inner(run_id)
    finally:
        try:
            with db() as c:
                release_assignments(c, run_id)
        except Exception:
            pass


# --- F-RUN-7：代码类交付（“功能上线”模板） ---
# 代码的交付不是一个静态网站：改动进 staging 实例 + 通过冒烟（T9），
# 复用 T9 的结果，不走 deploy.py 的网站部署（run 1 里交付第 1 步在
# “静态网站没有 .html 文件”上失败——那一步对代码类交付根本没有意义）。
# 冒烟的 staging 实例在 smoke_execute 的 finally 里已停止，线上没有
# staging 地址，deliver_url 留空，交付说明引用冒烟报告文件。
def _code_delivery_ready(c, pid):
    """Code-delivery readiness for the '功能上线' template (F-RUN-7):
    the tech task must be done AND the smoke task (T9) done with a
    passing report. Returns (ok, note)."""
    tech = c.execute("SELECT * FROM tasks WHERE project_id=? AND dept='tech' AND status='done' ORDER BY id LIMIT 1",
                     (pid,)).fetchone()
    if not tech:
        return False, "没有已完成的技术任务，无法交付"
    smoke = c.execute("SELECT * FROM tasks WHERE project_id=? AND dept='ops' AND title LIKE '%冒烟%' ORDER BY id LIMIT 1",
                      (pid,)).fetchone()
    if not smoke or smoke["status"] != "done":
        return False, "代码类交付未就绪：上线冒烟（T9）未完成"
    if not (smoke["result"] or "").rstrip().endswith("结论：通过"):
        return False, "代码类交付未就绪：上线冒烟（T9）未通过"
    return True, ("代码类交付就绪：技术任务已完成，改动已进 staging 实例并通过冒烟"
                  "（T9 报告 task-%d-smoke-report.md）" % smoke["id"])


# T8 缺口修复（分阶段验证 §17）：生产部署事实的唯一来源。
# 生产库是绝对路径——调试实例读的是生产库（/root/one-os/data/one.db），
# 不是自己的库。测试可 monkeypatch 此常量或把路径传给 _read_prod_deploy_facts。
PROD_DB_PATH = "/root/one-os/data/one.db"


_BACKUP_LIST_LIMIT = 80


def _list_backup_files(backup_path, limit=_BACKUP_LIST_LIMIT):
    """(ok, names_or_reason)：只读列出备份目录内的相对文件路径（递归，排序）。
    目录不存在/不可读/读取失败 → (False, 原因)，绝不猜填。只读，不写不改。
    返回的 names 是相对路径（如 src/maf.py），planner 凭此判断想复制的文件
    在不在备份里；判断不了（目录读不到）时调用方须让 planner 写“先 ls 确认”。"""
    if not os.path.isdir(backup_path):
        return False, "备份目录不存在或不可读：%s" % backup_path
    names = []

    def _onerror(e):
        raise e

    try:
        for root, dirs, files in os.walk(backup_path, onerror=_onerror):
            for f in files:
                names.append(os.path.relpath(os.path.join(root, f), backup_path))
    except Exception as e:
        return False, "备份目录读取失败：%s" % e
    names.sort()
    return True, names


def _read_prod_deploy_facts(db_path=None):
    """(ok, text)：派单时现读生产库的最新成功部署记录 + 部署目标。
    ok=True 时 text 是注入 ctx 的事实块：有成功记录时含生产版本（按最近一次
    部署中心成功记录）、部署记录 run 号与时间、部署目标（kind/name/制品位置）、
    回滚备份点（evidence_json 里的 backup_path）+ 备份内容清单（§18：备份目录
    只读列出；清单短就全列，长就截断 + 总数；目录读不到就明说，绝不猜填）+
    部署流水线备份机制（§18 跟进：第 6 步在部署前自动备份当前全部生产代码，
    该新鲜备份即本次部署的回滚点；上面列出的是上一次部署的回滚点，不是本次的）。
    无成功记录时 text 只明说“无部署记录”，不注入任何事实、绝不编造。ok=False
    时 text 是失败原因，调用方须把任务诚实 blocked。只读打开（mode=ro），
    永不写生产库；每次派单现读，永不缓存。取错事实比没有事实更坏：事实只来自
    DB 列与 evidence_json，绝不来自模型输出。备份点未记录、目标未找到时也明说，
    不猜填。
    """
    path = db_path or PROD_DB_PATH
    try:
        c = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
    except Exception as e:
        return False, "生产库打不开：%s" % e
    try:
        try:
            row = c.execute(
                "SELECT id, target_id, version, created, evidence_json"
                " FROM deploy_runs WHERE status='success'"
                " ORDER BY id DESC LIMIT 1").fetchone()
        except Exception as e:
            return False, "deploy_runs 读失败：%s" % e
        try:
            targets = c.execute(
                "SELECT id, kind, name, target_path FROM deploy_targets"
                " ORDER BY id").fetchall()
        except Exception as e:
            return False, "deploy_targets 读失败：%s" % e
    finally:
        c.close()
    if not row:
        return True, (
            "\n\n【部署事实——派单时现读生产部署记录】\n"
            "- 生产部署记录：无（deploy_runs 里没有成功的部署记录）。\n"
            "- 计划员：没有可引用的生产版本与回滚备份点；回滚点写“无部署记录，无法确认”，"
            "绝不编造版本号、commit 或备份点。\n"
            "- 核对员：计划里出现任何具体版本号、commit 或备份点，一律判为编造，不得放行。")
    run_id, target_id, version, created, evidence_json = row
    backup = None
    try:
        backup = (json.loads(evidence_json or "{}") or {}).get("backup_path") or None
    except Exception:
        backup = None
    target = None
    for t in targets or []:
        if t[0] == target_id:
            target = t
            break
    if target is not None:
        target_line = ("部署目标：%s（kind: %s，制品位置 %s）"
                       % (target[2], target[1], target[3]))
    else:
        target_line = ("部署目标：未找到（部署记录 run %s 的 target_id=%s 不在 deploy_targets 里）"
                       % (run_id, target_id))
    if backup:
        backup_line = "回滚备份点：%s" % backup
        ok_list, listing = _list_backup_files(backup)
        if ok_list:
            total = len(listing)
            shown = listing[:_BACKUP_LIST_LIMIT]
            list_text = "\n".join("- " + n for n in shown)
            if total > _BACKUP_LIST_LIMIT:
                list_text += ("\n- ……（共 %d 个文件，仅列前 %d 个；未列出的文件执行前先 ls 确认）"
                              % (total, _BACKUP_LIST_LIMIT))
            backup_detail = ("备份内容清单（共 %d 个文件）：\n%s\n"
                             "注意：这是部分备份，仅含本次部署涉及文件；清单外的文件不一定存在。\n"
                             "回滚命令只能复制清单里确认存在的文件；清单里没有的文件，执行前先 ls 确认存在，绝不假设。"
                             % (total, list_text))
        else:
            backup_detail = ("备份内容清单：备份目录无法读取（%s），无法确认其中文件；"
                             "回滚命令执行前先 ls 确认文件存在，绝不假设。" % listing)
    else:
        backup_line = "回滚备份点：未记录（该部署记录的 evidence 里没有 backup_path）"
        backup_detail = "备份内容清单：无（备份点未记录）。"
    mechanism = ("部署流水线备份机制（自部署目标，第 6 步）：部署前自动备份当前全部生产代码"
                 "（整个 src/ 目录树）到一个新的时间戳备份目录，该备份即本次部署的回滚点，"
                 "部署时生成；它一定包含本次修改前的全部文件。本次修改的文件不在上面列出的"
                 "旧备份点里是正常的——上面列出的是上一次成功部署的回滚点（用于回滚上一次"
                 "部署的改动），不是本次的，不得引用它恢复本次修改的文件。部署第 6 步还把"
                 "本次备份的完整路径写进本次部署记录的 evidence（backup_path）；回滚时在部署"
                 "中心查本次部署记录取该路径，不要用“最新备份目录”猜测。取 backup_path 的"
                 "方式：登录部署中心界面，打开本次部署的运行记录，读取其 evidence 中的 "
                 "backup_path（部署中心“回滚到备份点”功能即按此路径执行）；本次部署的运行 id "
                 "由部署流水线在部署时返回；不存在 deploy-center 这类查询命令，不得编造。"
                 "回滚后健康检查地址为部署流水线用的 ONE_OS_HEALTH_URL（默认 "
                 "http://127.0.0.1:8088/）。重启命令：systemctl restart one-os"
                 "（部署流水线用的 ONE_OS_RESTART_CMD 默认值，服务名 one-os；"
                 "部署以 root 执行，不加 sudo）。")
    return True, (
        "\n\n【部署事实——派单时现读生产部署记录，来源：部署记录 run %s（%s，状态 success）】\n"
        "- 当前生产版本（按最近一次部署中心成功记录）：%s\n"
        "- %s\n"
        "- %s\n"
        "- %s\n"
        "- %s\n"
        "- 计划员：回滚点只能写上面列出的备份点（仅用于回滚上一次部署的改动）或"
        "“部署流水线第 6 步本次创建的备份”（本次部署的回滚点）；回滚命令写“部署后先在部署中心查本次部署记录的 backup_path，"
        "再 ls 确认该路径下有本次修改的文件，然后 cp 恢复；cp 失败就报错停下，不许报告完成；"
        "恢复后用 systemctl restart one-os 重启服务并检查服务状态，重启命令本身须检查退出码（失败就报错停下），不能只靠事后健康检查判断（旧进程仍在时健康检查也会通过）；健康检查通过才算回滚完成”；不得用“最新备份目录”"
        "定位本次备份；新备份的目录名由流水线在部署时按时间生成，"
        "计划里不编具体目录名，不写占位符；回滚命令里不得编造不存在的命令；路径、端口、"
        "部署 id 未知的，写“未核实，需人工核查”，不写占位符；需要先查后用的值（如 "
        "backup_path）：分两步写——先写人工查取步骤（登录部署中心界面读本次部署记录的 "
        "evidence.backup_path 并记录），再写“用查到的真实路径执行”的操作说明；命令块里"
        "不得出现 <...> 形式的占位符（如 <BACKUP>），也不得用 shell 变量（如 $BACKUP_DIR、$BACKUP_PATH）或中文词（如 实际备份路径）等任何待填记号代替尚未查到的路径——尖括号、变量、中文词都算占位符；回滚写成操作步骤（先人工查取并记录路径，再按记录的路径执行 ls/cp/重启/健康检查），不在命令块里写待填的路径变量；回滚命令只写具体、可执行的命令，用不上的整清单"
        "恢复步骤直接删掉；验证项只写需求中已明确定义的行为（默认值、达限停止、独立计数），"
        "需求没定义的行为不写进验证项，不留待确认；不写自定义参数值（如 max_rounds=5）的验证项；验证项要写出可复现的触发与观察方法（例如：触发第 4 次移交请求、复验两次调用独立计数），只写行为描述、不写触发与观察方法的验证项不算可执行；"
        "部署步骤里写：覆盖文件前先核对本次部署的备份路径及其中的本次修改文件（先 ls 确认），覆盖动作之前就要核对，不得只写在回滚章节；不得用临时 .bak 代替流水线备份作为回滚来源；"
        "重启失败时执行回滚并复查健康状态，不只是停下报错；回滚命令只能复制清单里确认存在的文件，"
        "清单里没有的文件先 ls 确认存在再写进命令，绝不假设；写上面没有的版本号、commit 或"
        "备份点就是编造。没有把握的写“未核实”，绝不编造。\n"
        "- 核对员：只按上面事实核对回滚点是否真实存在；回滚点写“第 6 步本次备份”即为有效；"
        "旧备份点不得作为本次修改文件的回滚来源；回滚命令用“最新备份目录”定位的，一律判为"
        "未绑定本次部署，不得放行；cp 或重启命令不检查退出码就报告完成的，一律判为不可靠，不得放行；"
        "回滚命令引用的文件必须在清单里，不在清单里"
        "又没写“先 ls 确认”的，一律判为未经证实，不得放行；命令里出现占位符、编造的目录名或不存在的工具/命令，"
        "一律判为不可执行，不得放行；命令块里用 shell 变量代替待填路径的，同样判为占位符，不得放行；覆盖步骤未与流水线备份绑定的（只写临时 .bak、未核对本次备份含旧文件），判为未绑定，不得放行；验证项无可复现触发与观察方法的，判为不可执行，不得放行；命令块里有占位符、末尾注“执行时替换”的，仍判为不可执行。"
        % (run_id, created, version, target_line, backup_line, backup_detail,
           mechanism))


def _plan_task_ctx(ctx, mode, db_path=None):
    """plan 任务的 ctx：(task_ctx, block_reason)。
    mode 不是 maf:plan 时原样返回 ctx（block_reason 为 None）。
    plan 任务时读生产部署事实并追加到 ctx；读库失败返回 (None, 原因)，
    调用方须把任务诚实 blocked，不猜填、不执行。
    """
    if mode != "maf:plan":
        return ctx, None
    ok, facts = _read_prod_deploy_facts(db_path)
    if not ok:
        return None, facts
    return (ctx or "") + facts, None


# V47: 功能上线模板的基础任务（T1 需求文档、T2 技术实现）。任一
# blocked 即整 run 失去前置交付物（run 2：T1、T2 blocked 后 T3 又烧
# 39,861，且写出不存在的 T2 改动）。基础任务 blocked 即停 run，
# 不再继续队列；其他模板保持旧行为（blocked 即跳过、队列继续）。
# 标题硬编码是最小实现，不是干净设计：干净做法是模板元数据里加
# foundational_tasks（或 tasks 表加 depends_on 列），改动面更大，
# 另行立项。
_FOUNDATION_TASK_TITLES = ("需求与验收标准", "技术方案与实现")


def _foundation_blocked_title(c, pid, template):
    """Title of a blocked foundation task in this project, or None.
    Only the 功能上线 template has foundation tasks (its T3+ depend
    on T1/T2 deliverables). Pure DB read, no model call."""
    if template != "功能上线":
        return None
    row = c.execute(
        "SELECT title FROM tasks WHERE project_id=? AND status='blocked' AND title IN (?,?) ORDER BY id LIMIT 1",
        (pid, _FOUNDATION_TASK_TITLES[0], _FOUNDATION_TASK_TITLES[1])).fetchone()
    return row["title"] if row else None


def _run_dispatch_inner(run_id):
    """The auto-dispatch driver. Runs in its own thread. Every step is
    logged to dispatch_steps; the run's token counter is updated after
    each model call. A single task failing (no executor, repeated
    execution failure, unrecoverable review error) marks that task
    'blocked' and the queue moves on; it does NOT fail the whole run.
    The run fails only when the budget is exhausted, the user must be
    asked, or there is no deliverable to deploy. A successful deploy
    with blocked tasks is 'done_partial' (delivered, but some tasks
    still need a human), not 'done'. Any unhandled exception marks the
    run failed (honest: the run did not finish)."""
    with db() as c:
        run = c.execute("SELECT * FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
        if not run:
            return
        pid = run["project_id"]
        budget_tokens = run["budget_tokens"]
        auto_deploy = bool(run["auto_deploy"])
        instruction = run["instruction"]
        spent = int(run["used_tokens"] or 0)
    # R-2: run-start budget-file baseline. The file is the settlement
    # authority; stop decisions use max(driver counter, file used
    # since run start) so a failed post-check can never hide spend.
    try:
        _baseline = read_budget().get("used")
    except Exception:
        _baseline = None
    if not isinstance(_baseline, int):
        _baseline = None
    # V58: per-run attribution snapshot for _settled_run_spent — the
    # {run_id: used_tokens} map at run start, so parallel runs' spend
    # is not charged to this run (run 45). Runs created later count at
    # full used_tokens as 'other' (no snapshot entry).
    try:
        with db() as _c:
            _spent_snapshot = {int(r["id"]): int(r["used_tokens"] or 0)
                               for r in _c.execute("SELECT id, used_tokens FROM dispatch_runs").fetchall()}
    except Exception:
        _spent_snapshot = None
    ctx = "用户指令：%s" % instruction
    blocked = []
    try:
        with db() as c:
            log_step(c, run_id, "理解指令", "模板 %s，项目 #%d" % (run["template"], pid))
        with db() as c:
            tasks = rows(c, "SELECT * FROM tasks WHERE project_id=? ORDER BY id", (pid,))
        for task in tasks:
            if _cancelled(run_id):
                return
            if _estopped():
                _estop_finish(run_id, pid)
                return
            tid = task["id"]
            with db() as c:
                task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
                # V47: 基础任务 blocked 即停（见 _FOUNDATION_TASK_TITLES）。
                # 放在循环顶：所有 blocked 路径（无执行器/执行失败/评审
                # 失败/重做拦下）都汇到这里，比在每处 blocked.append 后
                # 判断更集中；下一任务开始前即停，无竞态。注意：当前任务
                # 本身若是基础任务且尚未 blocked，此处不触发（它还是
                # ready/running）；只有已 blocked 的前置任务才触发。
                _fbt = _foundation_blocked_title(c, pid, run["template"]) if task else None
            if _fbt:
                with db() as c:
                    log_step(c, run_id, "前置任务 blocked", "基础任务“%s”已 blocked，停止后续任务（功能上线模板）" % _fbt, 0, "blocked")
                    event(c, pid, "基础任务“%s”已 blocked，派单停止" % _fbt)
                    _finish(c, run_id, "failed", "前置任务 blocked：%s，停止后续任务" % _fbt)
                return
            if not task:
                continue
            if task["status"] == "review" and task["review_stage"] == "escalated":
                # v92 item 6: 执行失败 / 跨阶段审核失败升级的任务，在本
                # 轮直接走总监决策（_review_loop：decide_escalation +
                # apply_escalate，含 change_tool / change_plan）。决策
                # 返回 ready 则用新方法重新执行（下面的 mode 会读
                # override）；done / blocked / 预算 / 等待用户按既有
                # 口径处理，不再悄悄跳过。
                outcome, spent = _review_loop(run_id, pid, tid, budget_tokens, spent, baseline=_baseline, spent_snapshot=_spent_snapshot)
                if outcome == "ready":
                    with db() as _c:
                        task = _c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
                    if not task or task["status"] not in ("ready", "running"):
                        continue
                elif outcome == "done":
                    continue
                elif outcome == "budget":
                    with db() as c:
                        log_step(c, run_id, "预算停止", "审核环节预算已用完（已用 %d / 上限 %d）" % (spent, budget_tokens), 0, "stopped")
                        event(c, pid, "自动派单因预算停止（已用 %d / 上限 %d）" % (spent, budget_tokens))
                        _finish(c, run_id, "stopped_budget", "审核环节预算已用完")
                    return
                elif outcome == "project_budget":
                    with db() as c:
                        pb = project_budget(c, pid)
                        log_step(c, run_id, "预算停止", "审核环节项目预算已用完（项目 #%d，已用 %d / 上限 %d）" % (pid, pb["used"], pb["budget_total"]), 0, "stopped")
                        event(c, pid, "自动派单因项目预算停止（已用 %d / 上限 %d）" % (pb["used"], pb["budget_total"]))
                        _finish(c, run_id, "stopped_budget", "项目预算已用完（项目 #%d）" % pid)
                    return
                elif outcome == "stopped":
                    _estop_finish(run_id, pid)
                    return
                elif outcome == "waiting_user":
                    with db() as c:
                        _finish(c, run_id, "waiting_user", "任务需要用户确认（钱/权限/删数据/安全规则/重大生产）")
                    return
                else:  # blocked / failed
                    with db() as c:
                        _block_task(c, pid, tid, task["title"], "升级决策后无法继续")
                    blocked.append(task["title"])
                    continue
            elif task["status"] not in ("ready", "running"):
                continue
            # v92 item 6: 总监/换方法指定的执行模式 override（无则走
            # 关键词路由，行为与旧版一致）。
            with db() as _c:
                _ov_mode, _ov_reason = get_mode_override(_c, tid)
            mode, reason = executor_mode(task["dept"], task["title"], run["template"], override=_ov_mode)
            if mode == "none":
                with db() as c:
                    c.execute("UPDATE tasks SET assignee=? WHERE id=?",
                              (review.default_assignee(task["dept"]), tid))
                    _block_task(c, pid, tid, task["title"], "无执行器，待人工/工具（%s）" % reason)
                    log_step(c, run_id, "派单", "%s → %s：%s" % (task["title"], task["dept"], reason), 0, "blocked")
                blocked.append(task["title"])
                continue
            pos, mid, note, needs_confirm = wait_assignee(run_id, pid, task["dept"], task_id=tid)
            if pos is None:
                if _estopped():
                    _estop_finish(run_id, pid)
                    return
                with db() as c:
                    _block_task(c, pid, tid, task["title"], "无可用员工（%s），待人工安排" % note)
                    log_step(c, run_id, "派单", "%s：%s" % (task["title"], note), 0, "blocked")
                blocked.append(task["title"])
                continue
            if needs_confirm:
                # 路线 03 B4：与总监同模型的兜底不再自动执行。已有总监确认
                # （director_confirm 事项已处理）时继续；否则阻塞任务、挂
                # 总机待办，等总监确认。确认后由人工把任务置回 ready，
                # 下一次派单查到已处理的确认记录即可继续执行。
                with db() as c:
                    confirmed = c.execute(
                        "SELECT 1 FROM switchboard_items WHERE task_id=? AND kind='director_confirm' AND status='handled'",
                        (tid,)).fetchone()
                if not confirmed:
                    with db() as c:
                        _block_task(c, pid, tid, task["title"], "与总监同模型，待总监确认（%s）" % note)
                        log_step(c, run_id, "派单", "%s：%s" % (task["title"], note), 0, "blocked")
                        dup = c.execute("SELECT 1 FROM switchboard_items WHERE task_id=? AND kind='director_confirm' AND status='open'", (tid,)).fetchone()
                        if not dup:
                            c.execute("INSERT INTO switchboard_items(task_id,kind,detail,stage,dept) VALUES (?,?,?,?,?)",
                                      (tid, "director_confirm", note, "assign", task["dept"]))
                            event(c, pid, "%s：与总监同模型，已挂总机待办等总监确认" % task["title"])
                    blocked.append(task["title"])
                    continue
                note = note + "（总监已确认，继续执行）"
            with db() as c:
                claim_assignment(c, run_id, pid, mid, pos, task["dept"])
                c.execute("UPDATE tasks SET assignee=?,status='running' WHERE id=?", (pos, tid))
                log_step(c, run_id, "派单", "%s → %s（%s）%s" % (
                    task["title"], task["dept"], pos, ("；" + note) if note else ""), 0, "ok")
            # v96 item 8: archive the previous run's round evidence
            # for this task before it executes again in this run, so
            # a resume's r1 cannot overwrite the last run's r1. The
            # workdir is per-task (DEPLOY_ROOT/<pid>/task-<tid>).
            # Best-effort (never breaks the task); the count is logged
            # when anything was moved.
            # v100 item 1: the run instruction is passed as
            # protected_text, so files it names as standalone
            # workdir-root paths are not archived away (the
            # resume-13 failure: the archive destroyed the
            # instruction-named baselines before MAF started); each
            # round archives into its own round-<NN>/ subdirectory.
            _archived = _archive_prev_round_files(
                "%s/%d/task-%d" % (deploy.DEPLOY_ROOT, pid, tid), tid, run_id,
                protected_text=instruction)
            if _archived:
                with db() as _c:
                    log_step(_c, run_id, "归档", "%s：上一轮 %d 个轮次文件已归档至 archive-before-run%d/round-*（按轮次分子目录，指令点名的基线文件不归档）" % (
                        task["title"], _archived, run_id), 0, "ok")
            # T8 缺口修复（分阶段验证 §17）：plan 任务的 ctx 在此注入派单时
            # 现读的生产部署事实（_plan_task_ctx）。非 plan 任务 task_ctx
            # 就是 ctx，行为不变；读库失败则任务诚实 blocked，不猜填、不执行。
            task_ctx = ctx
            if mode == "maf:plan":
                task_ctx, _block_reason = _plan_task_ctx(ctx, mode)
                if task_ctx is None:
                    with db() as c:
                        _block_task(c, pid, tid, task["title"],
                                    "部署事实读取失败（%s），无法核对回滚基线，待人工" % _block_reason)
                        log_step(c, run_id, "派单", "%s：部署事实读取失败，任务 blocked" % task["title"], 0, "blocked")
                    blocked.append(task["title"])
                    continue
            # V47: T2 的 Codex 输入追加 T1 需求文档（run 2：T1 文档不在
            # 输入里）。只在代码类任务取一次；T1 未完成时取最新稿件并标注状态。
            _t1_body, _t1_label = "", ""
            if mode == "codex":
                try:
                    with db() as _c:
                        _t1_body, _t1_label = _latest_strategy_doc(_c, pid)
                except Exception:
                    _t1_body, _t1_label = "", ""
            # v96 item 6a (run 100 resume-8): T2 gate -- when this
            # project has a T1 strategy-doc task that has NOT passed
            # review, the tech task does not start. Resume-8's T2
            # took a thrice-rejected 4,467-char draft and burned
            # 488,386 tokens (60.8% of the round) on 5 Codex calls
            # with zero landing, ending in a budget stop. Blocking
            # the tech task honestly fails the run fast, at the T1
            # failure, instead of at the budget. A project with no
            # strategy-doc task (no T1) is unaffected; a T1 that
            # passed in an earlier run (status 'done') lets T2
            # proceed with that doc.
            if mode == "codex":
                _t1_gate = None
                try:
                    with db() as _c:
                        _t1_gate = _strategy_doc_task(_c, pid)
                except Exception:
                    _t1_gate = None
                _gate_reason = _t2_gate_reason(_t1_gate)
                if _gate_reason:
                    with db() as c:
                        _block_task(c, pid, tid, task["title"], _gate_reason)
                        log_step(c, run_id, "跳过", "%s：%s" % (task["title"], _gate_reason), 0, "blocked")
                    if task["title"] not in blocked:
                        blocked.append(task["title"])
                    continue
            # --- execute + review, up to MAX_EXEC_ATTEMPTS ---
            done = False
            # F10：上次提交被程序检查驳回的原因，带给下一次执行修正。
            # N-1 mechanisms 2+3: the redo prompt must carry the precise
            # failure reason, from ALL three sources (a test-file defect,
            # an execution failure, a submit rejection) — the old code
            # only passed review feedback + submit reason. T2 never
            # reached review, so its redo prompts were empty of reasons;
            # and attempt 2's diff-check failure was only logged, never
            # fed forward, so attempt 3 got the stale attempt-1 message.
            submit_fail_reason = None
            exec_fail_reason = None
            test_defect_reason = None
            impl_missing_reason = None
            checklist_reason = None
            nocall_reason = None
            # V69 item 2: consecutive zero-change rounds (presence check
            # failed, no target file changed). Reset per task; the
            # escalation fires on round 3 once the streak reaches 2.
            _zero_change_streak = 0
            # V72 item 5 (V73: signal now survives the raise path):
            # the previous attempt's changed-file list. The preserve
            # note ("the workdir keeps the last round's change") is
            # only true when the last round actually changed a file.
            # Updated after each codex_execute return AND on the
            # failure path, from the exception's .changed (V73);
            # [] when the round changed nothing or never ran.
            _prev_changed = []
            # V64: 上一轮提交的稿是否为材料缺失阻塞稿（“阻塞只报一次”用）。
            _prev_blocking_report = False
            for attempt in range(1, MAX_EXEC_ATTEMPTS + 1):
                if _cancelled(run_id):
                    return
                if _estopped():
                    _estop_finish(run_id, pid)
                    return
                spent = _settled_run_spent(spent, _baseline, run_id=run_id, spent_snapshot=_spent_snapshot)
                # V79 (run 92 RC2 backstop): an overrun is an
                # independent terminal state, named as such --
                # run 92 ended at 360,998 / 300,000 with no overrun
                # state anywhere. Exhaustion keeps the old wording.
                _stop_reason = _run_budget_stop_reason(spent, budget_tokens)
                if _stop_reason is not None:
                    with db() as c:
                        log_step(c, run_id, "预算停止", _stop_reason, 0, "stopped")
                        event(c, pid, "自动派单因预算停止（已用 %d / 上限 %d）" % (spent, budget_tokens))
                        _finish(c, run_id, "stopped_budget", _stop_reason)
                    return
                with db() as c:
                    pb = project_budget(c, pid)
                if pb["remaining"] <= 0:
                    with db() as c:
                        log_step(c, run_id, "预算停止", "项目预算已用完（项目 #%d，已用 %d / 上限 %d）" % (pid, pb["used"], pb["budget_total"]), 0, "stopped")
                        event(c, pid, "自动派单因项目预算停止（已用 %d / 上限 %d）" % (pb["used"], pb["budget_total"]))
                        _finish(c, run_id, "stopped_budget", "项目预算已用完（项目 #%d）" % pid)
                    return
                _redo_block = None
                # v96 item 4 (run 100 resume-8): a director reassign
                # issued after this task started must take effect on
                # the next redo round -- the r3 analyst still ran as
                # the old assignee because pos/mid were set once per
                # task. Single-shot re-pick (no wait); on adoption the
                # local pos/mid, the task row and the model claim all
                # move to the new assignee, and the switch is logged.
                # On a no-adoption the current assignee is kept and
                # the reason is logged (never a silent substitution).
                if attempt > 1:
                    try:
                        with db() as _c:
                            _npos, _nmid, _nnote, _adopted = _redo_reassign_pick(
                                _c, tid, task["dept"], run_id, pos)
                            if _adopted:
                                _old_mid = mid
                                pos, mid = _npos, _nmid
                                _c.execute("UPDATE tasks SET assignee=? WHERE id=?", (pos, tid))
                                if _old_mid:
                                    _c.execute(
                                        "UPDATE project_assignments SET status='released',finished=CURRENT_TIMESTAMP "
                                        "WHERE run_id=? AND model_id=? AND status='active'",
                                        (run_id, _old_mid))
                                claim_assignment(_c, run_id, pid, mid, pos, task["dept"])
                                log_step(_c, run_id, "改派",
                                         "%s 第 %d 轮改由 %s 接手（总监改派）" % (task["title"], attempt, pos), 0, "ok")
                            elif _nnote:
                                log_step(_c, run_id, "改派",
                                         "%s 第 %d 轮：%s" % (task["title"], attempt, _nnote), 0, "ok")
                    except Exception:
                        pass
                # R-4: latest review feedback + director guide, read
                # once per attempt for all model executors.
                _rf = _last_review_feedback(tid) if attempt > 1 else None
                # N-1: one combined feedback for the redo, latest
                # failure first. A test-file defect names itself and
                # says 'fix only the test'; an execution failure names
                # itself; review feedback and the submit rejection
                # follow. Stale reasons are cleared when superseded
                # (see the success / 'ready' branches below).
                _fb = []
                if test_defect_reason:
                    _fb.append("测试文件缺陷（不是实现错）：%s\n只修正测试文件，不动实现：先读被测模块的真实 API（函数签名、它内部调用的函数在哪个模块、agent 数量要求、模型 id 列表）再写测试；mock 只能针对真实存在的属性；agent 至少 2 个；模型 id 用融合目录里的真实 id。" % test_defect_reason)
                if impl_missing_reason:
                    _fb.append("实现未写入目标文件（不是测试文件缺陷）：%s\n只改实现，不动测试：先把被测函数实际写进目标文件（写文件、确认 diff 非空、确认函数名在文件中），再跑测试；不要只改测试文件或只回计划。" % impl_missing_reason)
                if exec_fail_reason:
                    _fb.append("上次执行失败：" + _t1_sanitize_redo_reason(exec_fail_reason))
                if checklist_reason:
                    # V76: same label as an execution failure — the
                    # detail already starts with the checklist text,
                    # so the model's view is unchanged except for the
                    # appended real source lines.
                    _fb.append("上次执行失败：" + _t1_sanitize_redo_reason(checklist_reason))
                if nocall_reason:
                    # V77: same label — the detail already says the
                    # round called no tool and quotes the plan text,
                    # so the next attempt knows the model never acted
                    # (not just that files are missing).
                    _fb.append("上次执行失败：" + _t1_sanitize_redo_reason(nocall_reason))
                if _rf:
                    _fb.append(_rf)
                if submit_fail_reason:
                    _fb.append("上次提交被程序检查驳回：" + submit_fail_reason)
                _fb_all = "\n".join(_fb) if _fb else None
                try:
                    if mode == "codex":
                        # V73: staging and the preserve note are
                        # separate flags now. Staging preserves on
                        # every redo (attempt > 1) — the hash
                        # comparison inside _stage_code_targets keeps
                        # a changed file and re-copies an identical
                        # one, so this is safe regardless of what the
                        # previous round did. The old single flag
                        # (attempt > 1 and bool(_prev_changed)) wiped
                        # run 85 r1's landed mechanism before r2: the
                        # flag's signal was only set on the success
                        # return path, and r1 failed the checklist.
                        # The note only claims preservation when a
                        # previous round really changed a file.
                        evidence, used, detail, changed = codex_execute(
                            pid, tid, task_ctx, budget_tokens, spent, feedback=_fb_all,
                            template=run["template"], preserve_targets=(attempt > 1),
                            preserve_note=bool(_prev_changed),
                            strategy_text=_t1_body or None, strategy_label=_t1_label or None, attempt=attempt,
                            escalate_zero_change=_should_escalate_zero_change(attempt, _zero_change_streak),
                            prev_changed=_prev_changed)
                        # V72 item 5: record this round's change for the
                        # next round's preserve decision.
                        _prev_changed = list(changed)
                        _wd = Path(str(deploy.DEPLOY_ROOT) + "/" + str(pid) + "/task-" + str(tid))
                        _has = _wd.is_dir() and any(p.is_file() for p in _wd.rglob("*"))
                        _redo_block = _redo_block_reason(attempt, changed, _has)
                    elif mode == "text":
                        # R-4: submit-fail reason + review feedback/guide.
                        evidence, used, detail = text_execute(pid, tid, task_ctx,
                                                              str(deploy.DEPLOY_ROOT) + "/" + str(pid) + "/dispatch-text",
                                                              feedback=_fb_all)
                    elif mode.startswith("maf:"):
                        # 路线 07：MAF 任务。agents 按任务执行人 + 同部门
                        # 不同模型复核人解析（见 _maf_agent_specs）；prompt
                        # = 任务标题 + ctx（验收标准在上下文里）。
                        maf_mode = mode[4:]
                        with db() as _c:
                            _ag = _maf_agent_specs(_c, task["dept"], pos, mid, maf_mode)
                        _agents, _manager = _ag
                        _prompt = "任务：%s\n%s" % (task["title"], (task_ctx or "").strip())
                        # R-4：上轮审核意见/总监指导进提示词（重做不盲目）。
                        # N-1：执行失败原因也进提示词（同 codex/text）。
                        if _fb_all:
                            _prompt += "\n\n上轮反馈（请针对性修正）：\n" + _fb_all
                        # R-6：风险检查类任务强制产出检查清单，讨论文本不算交付。
                        if task["dept"] == "risk" and "风险检查" in (task["title"] or ""):
                            _prompt += _RISK_CHECKLIST_NOTE
                        # V52：T1 文档任务强制产出正文（仿照 R-6 模式）。
                        if _is_doc_task(task["title"]) and "需求与验收标准" in (task["title"] or ""):
                            _prompt += _T1_DOC_NOTE
                        # V63: ref/ 注入——指令引用的 ref/ 文件全文读入分析员提示词
                        # （run 60 死因：ref/ 只放进工作目录，提示词里一次也没出现通过稿
                        # 内容）。每轮重组提示词时重读，晚放置的文件在下一轮即可读到；
                        # 缺失/md5 不符时注入的是显式声明（供 §13 阻塞上报），不是静默跳过。
                        # 工作目录此时可能尚未创建（maf_execute 在运行后才建目录），
                        # _maf_ref_injection 对缺目录返回缺失声明，永不抛错。
                        _maf_wd = Path(str(deploy.DEPLOY_ROOT) + "/" + str(pid) + "/task-" + str(tid))
                        # Repair path (item 3): the driver itself
                        # stages the platform snapshot here, before
                        # the ref/ wait and injection below, so the
                        # analyst's prompt can read it from round 1.
                        # Best-effort: a staging failure never breaks
                        # the round.
                        try:
                            with db() as _sc:
                                _stage_platform_snapshot(_sc, _maf_wd, task_ctx)
                        except Exception:
                            pass
                        # V64: 重做轮提示词重组前等 ref/ 稳定（run 66：驱动在 r1
                        # 失败后 2 秒即重组第 2 轮提示词，扫描比观察员放置早约
                        # 1–3 秒，r2 仍是缺失声明；第 1 轮不等待——工作目录在
                        # maf_execute 内才创建，组装时目录尚不存在，等也无用）。
                        if attempt > 1:
                            _ref_wait_stable(task_ctx, _maf_wd)
                        # V66: ref/ 注入加总预算（run 74：全文注入 158,695 字符，
                        # 首轮提示词 119,544 token，撞 60,000 工作流上限）。
                        # _maf_ref_block 按首轮提示词预算自动降级（full/head/
                        # index/none），小引用集返回与 v63 逐字相同的全文块。
                        _ref_block, _ref_mode = _maf_ref_block(task_ctx, _maf_wd, _prompt)
                        if _ref_block:
                            _prompt += "\n\n" + _ref_block
                        # v92 item 2: on-demand reads embedded in the
                        # instruction ([读文件/查函数/搜/查日志/查任务/
                        # 查Git]) -- capped, audited, and only injected
                        # when actually requested. v96 item 1: the
                        # requests come from the instruction, not from
                        # the analyst (its output markers are never
                        # executed); format-example placeholders are
                        # skipped with an alert, never executed.
                        _reads = _maf_on_demand_reads(task_ctx, _maf_wd, tid, attempt=attempt)
                        if _reads:
                            _prompt += "\n\n" + _reads
                        # v97 item 2: warn about instruction-named
                        # ref/ files the driver never staged, so the
                        # analyst does not cite paths it cannot see
                        # (the ref/ block's missing declaration alone
                        # did not stop resume-9 citing them).
                        _ref_warn = _maf_ref_missing_warning(task_ctx, _maf_wd)
                        if _ref_warn:
                            _prompt += "\n\n" + _ref_warn
                        evidence, used, detail = _maf_execute_with_timeout_retry(
                            pid, tid, task_ctx, maf_mode, _agents, _prompt, manager=_manager, attempt=attempt)
                    elif mode == "pytest":
                        evidence, used, detail = pytest_execute(pid, tid, task_ctx, template=run["template"])
                    elif mode == "riskcheck":
                        evidence, used, detail = riskcheck_execute(pid, tid, task_ctx)
                    elif mode == "smoke":
                        evidence, used, detail = smoke_execute(pid, tid, task_ctx)
                    else:  # n8n_test
                        evidence, detail = n8n_test_execute(pid, tid, task_ctx)
                        used = 0
                except _RunBudgetExceededError as e:
                    # V79 (run 92 RC2): the run cap refused another
                    # Codex call -- the run stops NOW as
                    # stopped_budget. Never sleep-and-continue on
                    # this: re-running the same prompt can only
                    # overshoot further (run 92's re-send is exactly
                    # how a 300,000-cap run reached 360,998). The
                    # refusal carries the round's spent tokens
                    # (.used), recorded here like any other
                    # post-check leak (R-2).
                    _leak = getattr(e, "used", 0) or 0
                    if _leak:
                        spent = _add_spent(run_id, _leak)
                    with db() as c:
                        log_step(c, run_id, "预算停止",
                                 "%s：%s" % (task["title"], e), _leak, "error")
                        event(c, pid, "自动派单因预算停止（已用 %d / 上限 %d）"
                              % (spent, budget_tokens))
                        _finish(c, run_id, "stopped_budget",
                                "派单预算不足，停止派单（已用 %d / 上限 %d）：%s"
                                % (spent, budget_tokens, e))
                    return
                except Exception as e:
                    # R-2: a failed Codex post-check still settled its
                    # tokens — record them before anything else, or the
                    # run counter under-counts settled spend.
                    # V65: a MAF token_cap failure settles its meter
                    # total into the budget file but carries no .used
                    # (run 71: 83,807 settled, 0 recorded) — recover
                    # it from the error message (see
                    # _token_cap_settled_tokens). The cap VALUE itself
                    # is unchanged and the failure stays non-retryable.
                    _leak = getattr(e, "used", 0) or _token_cap_settled_tokens(e)
                    if _leak:
                        spent = _add_spent(run_id, _leak)
                    # V79 (run 92 RC2 backstop): a failed round whose
                    # settled tokens pushed the run past its cap stops
                    # the run here instead of sleeping into another
                    # attempt on top of the overrun.
                    if spent > budget_tokens:
                        _over = _run_budget_stop_reason(spent, budget_tokens)
                        with db() as c:
                            log_step(c, run_id, "预算停止", _over, 0, "stopped")
                            event(c, pid, "自动派单因预算停止（已用 %d / 上限 %d）" % (spent, budget_tokens))
                            _finish(c, run_id, "stopped_budget", _over)
                        return
                    with db() as c:
                        log_step(c, run_id, "执行失败", "%s（第 %d 次）：%s" % (task["title"], attempt, e), _leak, "error")
                    # N-1 mechanism 3: an execution failure's reason
                    # must reach the NEXT attempt's prompt. The old
                    # code only logged it — run 2 attempt 2's
                    # diff-check failure never reached attempt 3,
                    # which got the stale attempt-1 submit message
                    # instead. A test-file defect supersedes the
                    # generic message (it already says '只修测试').
                    if isinstance(e, _TestFileDefectError):
                        test_defect_reason = e.detail
                        impl_missing_reason = None
                        exec_fail_reason = None
                        nocall_reason = None
                    elif isinstance(e, _ImplementationMissingError):
                        impl_missing_reason = e.detail
                        test_defect_reason = None
                        exec_fail_reason = None
                        nocall_reason = None
                    elif isinstance(e, _ChecklistFailureError):
                        # V76: the checklist failure carries the full
                        # detail (missing items + real changed lines)
                        # untruncated — the generic else branch caps
                        # at 500 chars, which would cut off exactly
                        # the line tail the test round needs.
                        checklist_reason = e.detail
                        test_defect_reason = None
                        impl_missing_reason = None
                        exec_fail_reason = None
                        nocall_reason = None
                    elif isinstance(e, _NoToolCallError):
                        # V77: a zero-tool-call round failed inside
                        # the round (after in-round re-prompts) — the
                        # next attempt must know the model never
                        # called a tool, not just that files are
                        # missing. The detail already quotes the plan
                        # text, so it rides untruncated like the
                        # checklist detail above.
                        nocall_reason = e.detail
                        test_defect_reason = None
                        impl_missing_reason = None
                        exec_fail_reason = None
                        checklist_reason = None
                    else:
                        test_defect_reason = None
                        impl_missing_reason = None
                        nocall_reason = None
                        exec_fail_reason = str(e)[:500]
                    # V73: the previous round's change survives a failed
                    # round — read it off the exception the round
                    # raised (codex_execute attaches the round's
                    # changed list to every post-check failure).
                    # Without this the note's signal died on the raise
                    # path (run 85: r1 landed the mechanism, failed
                    # the checklist, and r2's prompt neither kept the
                    # file nor said it was kept). Non-codex executors
                    # and pre-call failures carry no .changed -> [].
                    if mode == "codex":
                        _prev_changed = list(getattr(e, "changed", None) or [])
                    # V69 item 2: only a presence-check failure (zero
                    # target file changed) extends the streak; any other
                    # outcome resets it. V77: a no-call failure extends
                    # it too — a round that called no tool changed no
                    # target file by construction, so two consecutive
                    # no-call rounds arm the escalation for round 3
                    # exactly as two presence-check failures do.
                    _zero_change_streak = _zero_change_streak_update(
                        _zero_change_streak,
                        isinstance(e, (_ImplementationMissingError, _NoToolCallError)))
                    # V64: “阻塞只报一次”由驱动执行（run 66：分析员已在 §13
                    # 报阻塞后，驱动在检查①再次驳回同一阻塞稿时仍跑下一轮，
                    # r2 的 21,024 token 纯浪费；v7 指令文字已写，r2 照犯）。
                    # 连续两轮提交同一阻塞稿时停下并上报材料缺失，不再跑
                    # 后续轮次。首轮阻塞仍按正常路径走（r1 时材料确实可能
                    # 未到）；与 ref/ 竞态等待配合：等待修好后，材料已就位
                    # 的 r2 不再是阻塞稿，不会误停；材料始终未到的 r2 才是
                    # 真阻塞，停下是正确的止损。
                    _cur_blocking = False
                    if isinstance(e, _T1ContentMissingError) and mode.startswith("maf:"):
                        _cur_blocking = _is_blocking_report(getattr(e, "body", "") or "")
                        if _cur_blocking and _prev_blocking_report:
                            with db() as c:
                                _block_task(c, pid, tid, task["title"],
                                            "材料缺失已上报阻塞（连续两轮提交同一阻塞稿），停止后续轮次")
                                log_step(c, run_id, "阻塞止损",
                                         "%s：§13 已连续两轮上报同一材料缺失阻塞，不再重复执行" % task["title"],
                                         0, "blocked")
                            blocked.append(task["title"])
                            break
                    _prev_blocking_report = _cur_blocking
                    # 失控修复：非收敛/达限失败（maf.py 的 _WorkflowCapError
                    # 转义，带 non_retryable=True）不自动重跑——原样重跑
                    # 只会再次撞上限。T6 首轮 100 轮失控 3,061,329 之后，
                    # 驱动重跑一次是运气好才收敛；第二次可能重蹈。直接拦
                    # 下，原因写进任务记录：重跑须改输入或人工定。
                    if getattr(e, "non_retryable", False):
                        with db() as c:
                            _block_task(c, pid, tid, task["title"],
                                      "非收敛/达限失败，不自动重跑（%s）" % e)
                            log_step(c, run_id, "重跑拦下",
                                     "%s：%s" % (task["title"], e), 0, "blocked")
                        blocked.append(task["title"])
                        break
                    if attempt >= MAX_EXEC_ATTEMPTS:
                        # v92 item 6: 3 次执行失败后不是直接 block，而是
                        # 升级待总监换方法（换工具 / 换方案 / 换人 / 指导）。
                        # _escalate_exec_failure 置 review/escalated +
                        # 开 escalation 行；任务循环的 escalated 分支会
                        # 在本轮或下次续跑时走总监决策。升级轮次已用完
                        # （MAX_ESCALATIONS）时才诚实 block。
                        with db() as c:
                            _ok_esc = _escalate_exec_failure(
                                c, pid, tid, task["title"],
                                "执行失败 %d 次（%s）" % (MAX_EXEC_ATTEMPTS, e))
                            if _ok_esc:
                                log_step(c, run_id, "执行失败，升级",
                                         "%s：执行失败 %d 次（%s），已升级待总监换方法"
                                         % (task["title"], MAX_EXEC_ATTEMPTS, e), 0, "error")
                            else:
                                _block_task(c, pid, tid, task["title"],
                                            "执行失败 %d 次且升级轮次已用完（%s）" % (MAX_EXEC_ATTEMPTS, e))
                                blocked.append(task["title"])
                    else:
                        time.sleep(2)
                        continue
                    break
                spent = _add_spent(run_id, used)
                # V79 (run 92 RC2 backstop): a round that settled
                # past the cap stops the run HERE, before submit and
                # review can spend more on top of the overrun. Only
                # an actual overrun (spent > cap) stops here; exact
                # exhaustion is left to the attempt head, as before.
                if spent > budget_tokens:
                    _over = _run_budget_stop_reason(spent, budget_tokens)
                    with db() as c:
                        log_step(c, run_id, "预算停止", _over, 0, "stopped")
                        event(c, pid, "自动派单因预算停止（已用 %d / 上限 %d）" % (spent, budget_tokens))
                        _finish(c, run_id, "stopped_budget", _over)
                    return
                # The new result supersedes any previous execution
                # failure (a test defect / exec failure from the last
                # attempt is stale now — if this submit fails, the
                # fresh submit_fail_reason below is the feedback; if
                # its review fails, _last_review_feedback is re-read).
                exec_fail_reason = None
                test_defect_reason = None
                impl_missing_reason = None
                checklist_reason = None
                nocall_reason = None
                # V69 item 2: a successful execution changed files (or
                # at least passed the presence check) — the streak ends.
                _zero_change_streak = 0
                # V64: 本轮已产出可提交的执行结果，“连续阻塞稿”链断开。
                _prev_blocking_report = False
                with db() as c:
                    log_step(c, run_id, "执行", "%s：%s" % (task["title"], detail), used, "ok")
                    if _redo_block:
                        # The call already ran (tokens counted above),
                        # but its output changed nothing — do not
                        # submit duplicate evidence for a review cycle
                        # that can only fail the same way again.
                        _block_task(c, pid, tid, task["title"], "重做无变化（%s）" % _redo_block)
                        log_step(c, run_id, "重做拦下", "%s：%s" % (task["title"], _redo_block), 0, "blocked")
                        blocked.append(task["title"])
                        break
                    task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
                    _ok, _reason = True, ""
                    if mode == "codex":
                        # Repair path (item 3): candidate acceptance
                        # gate. An autonomous code task's deliverable
                        # must pass run_regression_gate (locks first,
                        # then the shipped suite) before it may be
                        # submitted for review. A lock violation
                        # blocks the task at once (re-running cannot
                        # fix it); a suite failure rides the normal
                        # submit-fail redo path below.
                        _gate = _run_candidate_acceptance_gate(
                            c, pid, tid, task_ctx, _wd, attempt)
                        if _gate.get("ran"):
                            log_step(c, run_id, "候选验收门禁",
                                     "%s：%s" % (task["title"], _gate.get("summary") or ""),
                                     0, "ok" if _gate["pass"] else "error")
                            if not _gate["pass"] and _gate.get("lock_violations"):
                                _block_task(c, pid, tid, task["title"],
                                            "候选验收门禁拦截（修复锁）：%s" % (_gate.get("summary") or ""))
                                log_step(c, run_id, "门禁拦截",
                                         "%s：%s" % (task["title"], _gate.get("summary") or ""),
                                         0, "blocked")
                                blocked.append(task["title"])
                                break
                            if not _gate["pass"]:
                                _ok, _reason = False, "候选验收门禁未通过：%s" % (_gate.get("summary") or "")
                    if _ok:
                        _ok, _reason = _submit_or_block(c, run_id, pid, tid, task, evidence)
                    if not _ok:
                        # F10: 提交失败是可修缺陷，不是终局。codex/text
                        # 任务在次数内带驳回原因重做；n8n_test / pytest /
                        # riskcheck / smoke 证据是确定性的，重做只会产出
                        # 同一份证据，仍直接拦。次数用完则按旧行为拦下。
                        # （路线 07 扩展：maf 仍可重做——MAF 是模型调用，
                        # 换一次可能产出不同文本。）
                        if mode not in ("n8n_test", "pytest", "riskcheck", "smoke") and attempt < MAX_EXEC_ATTEMPTS:
                            log_step(c, run_id, "提交失败，重做", "%s：%s" % (task["title"], _reason), 0, "error")
                            submit_fail_reason = _reason
                            # N-1 mechanism 2: the precise pytest
                            # failure (if any) rides with the submit
                            # rejection — otherwise the next Codex call
                            # only sees the generic check message
                            # ("证据断言测试结果但含失败标记") and
                            # cannot tell what actually failed.
                            _pfl = _pytest_failure_line(evidence)
                            if _pfl:
                                submit_fail_reason += "；" + _pfl
                            continue
                        _block_task(c, pid, tid, task["title"], "提交失败（%s）" % _reason)
                        log_step(c, run_id, "提交失败", "%s：%s" % (task["title"], _reason), 0, "blocked")
                        blocked.append(task["title"])
                        break
                    # submit_task only writes the review record; the
                    # caller owns the status change (running -> review)
                    # and the result, exactly like the /submit endpoint.
                    c.execute("UPDATE tasks SET status='review',result=? WHERE id=?", (evidence, tid))
                    c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
                              (tid, "submit", evidence))
                outcome, spent = _review_loop(run_id, pid, tid, budget_tokens, spent, baseline=_baseline, spent_snapshot=_spent_snapshot)
                if outcome == "done":
                    done = True
                    break
                if outcome == "ready":
                    # Sent back for re-execution: the next attempt's
                    # feedback is the fresh review feedback (_rf,
                    # re-read); any older failure reason is stale.
                    exec_fail_reason = None
                    test_defect_reason = None
                    impl_missing_reason = None
                    checklist_reason = None
                    submit_fail_reason = None
                    continue  # sent back for re-execution: next attempt
                if outcome == "blocked":
                    with db() as c:
                        _block_task(c, pid, tid, task["title"], "审核环节无法继续")
                    blocked.append(task["title"])
                    break
                if outcome == "budget":
                    with db() as c:
                        log_step(c, run_id, "预算停止", "审核环节预算已用完（已用 %d / 上限 %d）" % (spent, budget_tokens), 0, "stopped")
                        event(c, pid, "自动派单因预算停止（已用 %d / 上限 %d）" % (spent, budget_tokens))
                        _finish(c, run_id, "stopped_budget", "审核环节预算已用完")
                    return
                if outcome == "project_budget":
                    with db() as c:
                        pb = project_budget(c, pid)
                        log_step(c, run_id, "预算停止", "审核环节项目预算已用完（项目 #%d，已用 %d / 上限 %d）" % (pid, pb["used"], pb["budget_total"]), 0, "stopped")
                        event(c, pid, "自动派单因项目预算停止（已用 %d / 上限 %d）" % (pb["used"], pb["budget_total"]))
                        _finish(c, run_id, "stopped_budget", "项目预算已用完（项目 #%d）" % pid)
                    return
                if outcome == "stopped":
                    _estop_finish(run_id, pid)
                    return
                if outcome == "waiting_user":
                    with db() as c:
                        _finish(c, run_id, "waiting_user", "任务需要用户确认（钱/权限/删数据/安全规则/重大生产）")
                    return
                # 'failed' (unrecoverable review error): block and move on.
                with db() as c:
                    _block_task(c, pid, tid, task["title"], "审核环节不可恢复")
                blocked.append(task["title"])
                break
            if not done:
                with db() as c:
                    task = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
                    if task and task["status"] == "ready":
                        # v92 item 4+6: 3 次执行仍未通过审核（多为跨阶段
                        # 交替驳回，单阶段计数未达 3 次）不再直接 block，
                        # 而是升级待总监换方法；升级轮次用完才诚实 block。
                        _ok_esc = _escalate_exec_failure(
                            c, pid, tid, task["title"],
                            "%d 次执行仍未通过审核" % MAX_EXEC_ATTEMPTS)
                        if _ok_esc:
                            log_step(c, run_id, "跳过", "%s %d 次执行仍未通过审核，已升级待总监换方法" % (task["title"], MAX_EXEC_ATTEMPTS), 0, "error")
                        else:
                            _block_task(c, pid, tid, task["title"], "%d 次执行仍未通过审核" % MAX_EXEC_ATTEMPTS)
                            log_step(c, run_id, "跳过", "%s %d 次执行仍未通过审核，标记待人工" % (task["title"], MAX_EXEC_ATTEMPTS), 0, "blocked")
                            if task["title"] not in blocked:
                                blocked.append(task["title"])
        # --- all tasks walked: deliver ---
        # v96 item 2 (run 102): re-read the DB -- the local `blocked`
        # list only holds tasks blocked by direct _block_task calls in
        # the task loop. _escalate_exec_failure and review-loop
        # blocking set the DB status without touching it, so a task
        # can be blocked/escalated in the DB while `blocked` is empty.
        # Merge DB-blocked titles in so no template branch can deliver
        # a task that did not pass review.
        with db() as _c:
            for _t in _db_blocked_titles(_c, pid):
                if _t not in blocked:
                    blocked.append(_t)
        if run["template"] == "独立诊断":
            # v95 item 8: document delivery -- the diagnosis report
            # itself is the deliverable. No tech task, no code gate,
            # no deploy: a diagnosis run that finished its doc task is
            # done; one whose doc task blocked failed (nothing was
            # diagnosed). The report file lives in the diagnosis
            # task's workdir (task-<tid>-maf-sequential-analyst-r1.txt).
            # v96 item 2 (run 102): the decision is re-read from the
            # DB, not from the run-local `blocked` list -- task 925
            # was blocked + escalated in the DB (dept 3x, quality 3x)
            # while `blocked` was empty, so the run delivered as done.
            # Only a doc task whose DB status is 'done' delivers.
            with db() as c:
                _diag = c.execute(
                    "SELECT id, title, status, review_stage FROM tasks WHERE project_id=? ORDER BY id LIMIT 1",
                    (pid,)).fetchone()
                _wdir = "%s/%d/task-%d" % (deploy.DEPLOY_ROOT, pid, _diag["id"]) if _diag else ""
                _ok, _reason = _diagnosis_deliver_decision(_diag)
                if not _ok:
                    log_step(c, run_id, "交付", "诊断任务未通过审核：%s，未产出可采纳的诊断报告" % _reason, 0, "error")
                    _finish(c, run_id, "failed", "诊断失败：%s" % _reason)
                else:
                    log_step(c, run_id, "交付", "诊断完成，报告见工作目录 %s" % _wdir, 0, "ok")
                    _finish(c, run_id, "done", "诊断完成：失败根因诊断报告已出（%s）" % _wdir)
            return
        if run["template"] == "功能上线":
            # F-RUN-7：代码类交付——复用 T9 冒烟结果，不走网站部署。
            with db() as c:
                _ok, _note = _code_delivery_ready(c, pid)
                log_step(c, run_id, "交付", _note, 0, "ok" if _ok else "error")
                if not _ok:
                    _finish(c, run_id, "failed", "交付失败：%s" % _note)
                    return
                final = "done_partial" if blocked else "done"
                _finish(c, run_id, final, _note)
            return
        with db() as c:
            try:
                rid, port, slug, aid = deliver(c, pid, auto_deploy)
            except Exception as e:
                _finish(c, run_id, "failed", "交付失败：%s" % e)
                return
            log_step(c, run_id, "交付", "已打包部署目标 %s（端口 %d）" % (slug, port), 0, "ok")
            # 路线 03（A7）：是否自动通过第 7 步，以已写入的预授权策略为准，
            # 不以派单创建时的标志位为准（策略可过期、可撤销；run 级策略
            # 只覆盖本次派单）。无有效策略时，第 7 步等待用户手动授权。
            authorized = "policy" if deploy.policy_allows(c, pid, run_id=run_id) else ""
        # v96 item 3: non-daemon, same class as the diagnosis thread
        # above -- a deploy run in flight must survive the caller.
        threading.Thread(target=deploy.execute_run, args=(rid, 0, authorized), daemon=False).start()
        st, url, detail = poll_deploy(rid)
        with db() as c:
            if st == "success":
                note = ("以下任务待人工：%s" % "、".join(blocked)) if blocked else ""
                final = "done_partial" if blocked else "done"
                log_step(c, run_id, "交付", "部署成功：%s%s" % (url, ("；" + note) if note else ""), 0, "ok")
                event(c, pid, "自动派单交付完成：%s%s" % (url, ("（" + note + "）") if note else ""))
                _finish(c, run_id, final, note, url)
            elif st == "awaiting_authorization":
                log_step(c, run_id, "交付", "部署已到第 7 步，等待用户授权（未自动部署）", 0, "waiting")
                event(c, pid, "自动派单部署等待用户授权（第 7 步）")
                _finish(c, run_id, "waiting_user", "部署到第 7 步等待用户授权")
            else:
                log_step(c, run_id, "交付失败", "部署 %s：%s" % (st, detail or "未知原因"), 0, "error")
                _finish(c, run_id, "failed", "部署失败（%s）：%s" % (st, detail or "未知原因"))
    except Exception as e:
        with db() as c:
            try:
                _finish(c, run_id, "failed", "派单驱动异常：%s" % e)
            except Exception:
                pass
