"""Approval flow (feature 7): three separate stages, hard caps, escalation.
Stages: dept (department review by a supervisor) -> quality (independent
quality acceptance, always a DIFFERENT department) -> final (authorization
by the department director). The three steps are never done by the same
person: the reviewer is chosen per stage from the org data, never hardcoded
to one model or one person. Program checks run before any model review.
Hard caps (enforced in code, visible in the UI):
  MAX_STAGE_FAILS = 3 rejections in one stage -> forced escalation to the
    department director; MAX_ESCALATIONS = 2 escalation rounds per task ->
    the task is routed to the central switchboard instead of a 3rd round.
  On the 2nd consecutive failure in a stage the supervisor MUST give
    technical guidance (the reject call is refused without it).
Only five categories ever need the USER's confirmation (final stage):
  money, permission, data_delete, safety_rule, major_production.
Everything else must not ask him.
"""
import hashlib
import json
import re
import time
from .workflow import DEPTS, director_of, supervisors_of, event, advance
from . import conflict

STAGES = {"dept": "部门审核", "quality": "独立质量验收", "final": "最终授权"}
NEXT_STAGE = {"dept": "quality", "quality": "final", "final": None}
MAX_STAGE_FAILS = 3
MAX_ESCALATIONS = 2
# v92 item 4: cumulative cross-stage fail limit. A task rejected 5 times
# in total (dept and quality alternating, so the per-stage counter never
# reaches 3) is still a task that cannot pass review -- escalate it
# instead of letting the driver block it after 3 re-executions with no
# director ever seeing it.
MAX_TOTAL_FAILS = 5


def _reset_fail_epoch(c, task_id):
    """v95 item 2: open a new escalation epoch for this task. Called on
    a director decision that sends the task back for rework and on a
    resume: escalation_rounds returns to 0 and fail_baseline moves to
    the current fail count, so later failures are counted from here.
    History is untouched (review_records are never deleted, and 1号
    cannot clear its own strikes -- only a director decision or an
    operator resume opens a new epoch). Within an epoch the old limits
    still bite: 3 same-stage fails or 5 cumulative fails still
    escalate, so a task cannot fail forever without a director seeing
    it. The v92 item 4 invariant is preserved: a resume no longer
    washes the counters to zero, it only re-bases them -- the director
    still sees the task after at most 3 more stage fails / 5 more
    cumulative fails in the new epoch."""
    n = c.execute(
        "SELECT COUNT(*) FROM review_records WHERE task_id=? AND verdict='fail'",
        (task_id,)).fetchone()[0]
    c.execute("UPDATE tasks SET escalation_rounds=0, fail_baseline=? WHERE id=?",
              (n, task_id))
USER_CATEGORIES = {
    "money": "资金增加",
    "permission": "权限扩大",
    "data_delete": "重要数据删除",
    "safety_rule": "核心安全制度修改",
    "major_production": "未经预授权的重大生产操作",
}


def default_assignee(dept):
    """The employee who does the work: first supervisor of the dept."""
    return DEPTS[dept][1][0]


def allowed_reviewers(dept, stage, assignee):
    """Who may review this stage. Always excludes the assignee (the maker
    never reviews their own work) and always differs across stages."""
    if stage == "dept":
        return [s for s in supervisors_of(dept) if s != assignee]
    if stage == "quality":
        # Independent acceptance: a different department than the task's.
        other = "quality" if dept != "quality" else "tech"
        return [s for s in supervisors_of(other) if s != assignee] + [director_of(other)]
    if stage == "final":
        return [director_of(dept)]
    return []


_GENERIC_WORDS = {"任务", "完成", "实现", "需求", "一个", "新建", "制作",
                  "进行", "工作", "项目", "内容", "通过", "以及", "这个", "那个"}
_FILE_RE = re.compile(r"[\w\-.]+\.(py|html|js|css|json|md|txt|png|jpg|jpeg|pdf)",
                      re.IGNORECASE)


def _field(task, key, default=""):
    try:
        return task[key]
    except Exception:
        return default


def _title_keywords(title):
    """Content words of a task title (len >= 2). Chinese titles without
    separators are also split into non-overlapping 2-char chunks so a
    long title still yields usable keywords. Generic words are dropped."""
    out = []
    for tok in re.split(r"[\s,，。；;：:、/\\()（）\[\]{}<>\"'!?！？·\-_]+", title or ""):
        if len(tok) < 2 or tok in _GENERIC_WORDS:
            continue
        out.append(tok)
        if len(tok) >= 4 and re.search(r"[\u4e00-\u9fff]", tok):
            for i in range(0, len(tok) - 1, 2):
                chunk = tok[i:i + 2]
                if chunk not in _GENERIC_WORDS and chunk not in out:
                    out.append(chunk)
    return out


def _links_deliverable(title, ev):
    """Evidence must tie to the deliverable: a title keyword, a file
    name, a URL/path, or (a number + a test marker) as a concrete
    verification anchor."""
    low = ev.lower()
    for w in _title_keywords(title):
        if w.lower() in low:
            return True, "命中任务关键词：" + w
    m = _FILE_RE.search(ev)
    if m:
        return True, "提及文件：" + m.group(0)
    if ("http" in low or "/api/" in low or "/deploys/" in low
            or "/root/" in low or "deploys/" in low or "one-os/" in low):
        return True, "提及路径或链接"
    if (re.search(r"\d", ev)
            and ("pytest" in low or "passed" in low or "通过" in ev)):
        return True, "含数字与测试通过标记"
    return False, "证据未提及任务关键词、文件、路径或带数字的测试结果"


def _test_output_honest(ev):
    """Conditional: only when the evidence ASSERTS a test result does
    it have to show a pass marker and no fail marker. A bare mention
    of the word "测试" (test standards, "needs testing", "tests not
    run yet") is a description, not a result claim, and must not
    trigger the check — the old substring scan failed honest
    requirements docs that said "测试未执行" (found by the route-04
    root-cause analysis of the 8 failed dispatch rounds: run 4 task 37
    was rejected for honestly stating no test had run yet).
    A result claim is: a pytest run ("pytest 实测"), an asserted
    outcome ("测试通过/失败/未通过"), a result field with a value
    ("测试结果：通过/失败"), a counted result ("2 passed"), or a
    verdict ("判定：pass/fail"). Negated/conditional mentions
    ("无法预设'测试通过'结论", "测试结果待补充") are not claims."""
    low = ev.lower()
    _claim = re.search(
        r"pytest\s*实测|测试(已)?(通过|失败|未通过|不通过)"
        r"|测试结果[：:]\s*(通过|失败|未通过|不通过)"
        r"|\d+\s*(项|个)?\s*(passed|failed)"
        r"|\btest\s+(passed|failed|result)\b"
        r"|判定[：:]\s*(pass|fail|通过|失败)",
        ev, re.I)
    if not _claim:
        return True, "未断言测试结果，不适用"
    if re.search(r"测试(失败|未通过|不通过)|\bfailed\b|\bfail\b|(?<!\d)0\s*passed"
                 r"|测试结果[：:]\s*(失败|未通过|不通过)", ev, re.I):
        return False, "证据断言测试结果但含失败/未通过标记"
    if re.search(r"passed|测试通过|\bpass\b|通过", ev, re.I):
        return True, "含通过标记，无失败标记"
    return False, "证据断言测试结果但无通过标记"


def _has_placeholder(ev):
    """Placeholder check, scoped to placeholder-AS-CONTENT: a line
    that IS a placeholder token (bare TODO), starts with one, or has
    a field whose value is exactly the token ("内容：待补充").
    A mid-sentence mention ("页面需展示占位提示文字'数据待补充'",
    "测试结果待补充（通过/不通过需注明）") is legitimate document
    content, not unfinished work — the old substring scan rejected
    the run-8 strategy doc for exactly such a sentence."""
    for line in (ev or "").splitlines():
        s = line.strip().lstrip("#*-0123456789. \t").strip()
        if not s:
            continue
        for w in ("TODO", "待补充", "待定", "TBD"):
            if s == w or s.startswith(w + "：") or s.startswith(w + ":") \
                    or s.startswith(w + "，") or s.startswith(w + ","):
                return True, w
            if re.search(r"[：:]\s*" + re.escape(w) + r"\s*$", s):
                return True, w
    return False, ""


def _not_duplicate(ev, prev):
    if not (prev or "").strip():
        return True, "首次提交"
    norm = lambda s: re.sub(r"\s+", " ", s.strip().lower())
    if norm(ev) == norm(prev):
        return False, "证据与上次提交完全相同"
    return True, "与上次提交不同"


def _has_concrete_anchor(ev):
    if re.search(r"\d", ev):
        return True, "含数字"
    if _FILE_RE.search(ev):
        return True, "提及文件"
    if "http" in ev.lower() or "/api/" in ev or "/deploys/" in ev or "/root/" in ev:
        return True, "提及路径或链接"
    m = re.search(r"[vV]\d+", ev)
    if m:
        return True, "提及版本 " + m.group(0)
    return False, "证据无数字、文件、链接或版本号"


def program_checks(task, evidence, prev_evidence=None):
    """Objective program checks on a submission. No model is involved.
    Checks 1-4 are the original four; 5-8 are deterministic additions.
    A check that cannot apply reports pass with a 'not applicable' note
    rather than failing. Program checks catch format/consistency
    defects, never semantic truth: only a real test run or a reviewer
    can tell whether the claimed result is actually true."""
    ev = evidence or ""
    ph_bad, ph_word = _has_placeholder(ev)
    title = _field(task, "title", "")
    link_ok, link_detail = _links_deliverable(title, ev)
    test_ok, test_detail = _test_output_honest(ev)
    dup_ok, dup_detail = _not_duplicate(ev, prev_evidence)
    anchor_ok, anchor_detail = _has_concrete_anchor(ev)
    return [
        {"name": "成果与自测证据已提交", "pass": bool(ev.strip()),
         "detail": "证据 %d 字符" % len(ev.strip())},
        {"name": "证据不少于 20 字符", "pass": len(ev.strip()) >= 20,
         "detail": "当前 %d 字符" % len(ev.strip())},
        {"name": "无占位内容（TODO/待补充/待定）", "pass": not ph_bad,
         "detail": ("发现占位内容：" + ph_word) if ph_bad else "未发现占位内容"},
        {"name": "此前驳回次数", "pass": True,
         "detail": "本任务累计驳回 %d 次" % (_field(task, "attempts", 0) or 0)},
        {"name": "证据关联交付物", "pass": link_ok, "detail": link_detail},
        {"name": "测试输出真实", "pass": test_ok, "detail": test_detail},
        {"name": "证据不与上次提交重复", "pass": dup_ok, "detail": dup_detail},
        {"name": "证据包含可核查的具体依据", "pass": anchor_ok,
         "detail": anchor_detail},
    ]


# ---- shared engine (used by the HTTP endpoints in main.py AND by the
# auto-dispatch driver in dispatch.py). One implementation only: the
# endpoints are thin wrappers that map ReviewError to HTTPException.
# A ReviewError carries the HTTP status the endpoint would have used.
class ReviewError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ---- C4 final-review gate + X1 exception (approved 2026-12-02 ~08:47).
# The gate is an ALLOWLIST — only these pass final review:
#   1. a review_tests row for (task, current version) with
#      status='success' AND verdict='pass' AND evidence_sha present
#      AND equal to sha256 of the task's current submit evidence;
#   2. tech tasks whose current submit evidence carries the
#      program-generated pytest pass line (draft: a tech task must have
#      a pytest 实测通过 record; no exception for code changes);
#   3. a valid X1 exception (unused, unexpired, one task one version),
#      with the draft's three conditions verified here at consumption:
#      program_checks 8 pass on the current evidence, dept + quality
#      pass records after the latest submit, non-empty final reasons.
# Anything else — no row, failed/error/denied/not_configured row, sha
# mismatch, missing sha — is a 422. A failed test record can never be
# excepted. X2/X3 are NOT built (only X1 is approved).
X1_EXCEPTION_DAYS = 7


def _evidence_sha(evidence):
    """12-char sha256 of a submit evidence string (same shape as the
    sha conflict.trigger_review_test computes for tested evidence)."""
    return hashlib.sha256((evidence or "").encode("utf-8")).hexdigest()[:12]


def _latest_submit(c, task_id):
    """Latest submit review_record for a task (id + evidence)."""
    return c.execute("SELECT id, evidence FROM review_records WHERE task_id=? AND verdict='submit' ORDER BY id DESC LIMIT 1",
                     (task_id,)).fetchone()


def _has_pytest_pass(evidence):
    """True when the submit evidence carries the program-generated
    pytest pass line. codex_execute builds its evidence as
    ...\\n<pytest_note> where <pytest_note> is _run_pytest's real-run
    line, so the pass marker is always the LAST line. Checking the
    last line (not a substring) means a model merely quoting
    'pytest 实测通过' inside its deliverable text cannot fake it."""
    lines = [ln for ln in (evidence or "").splitlines() if ln.strip()]
    return bool(lines) and lines[-1].startswith("pytest 实测通过：")


def _final_gate_check(c, task, ver, reasons):
    """C4 final-review gate. Shared by apply_review (final stage) and
    apply_escalate (director overturn at final). Returns the consumed
    exception id, or None when the task passed on a test record or a
    pytest record. Raises ReviewError(422) on any refusal."""
    task_id = task["id"]
    sub = _latest_submit(c, task_id)
    cur_ev = sub["evidence"] if sub else ""
    lt = conflict.latest_review_test(c, task_id, ver)
    if lt is not None:
        if lt["status"] == "success" and (lt.get("verdict") or "") == "pass":
            sha = (lt.get("evidence_sha") or "").strip()
            if not sha:
                raise ReviewError(422, "终审前须先通过自动化测试：测试证据缺少内容哈希，无法核对，请重新测试")
            if sha != _evidence_sha(cur_ev):
                raise ReviewError(422, "终审前须先通过自动化测试：测试证据与当前提交内容不一致，请重新测试")
            return None
        raise ReviewError(422, "自动化测试未通过（n8n，%s），不得放行：%s" % (
            lt["status"], lt.get("last_error") or ""))
    if task["dept"] == "tech":
        if _has_pytest_pass(cur_ev):
            return None
        raise ReviewError(422, "技术任务须有 pytest 实测通过记录（尚无测试记录），请先执行测试")
    exc = conflict.find_valid_exception(c, task_id, ver, "X1")
    if exc is None:
        raise ReviewError(422, "终审前须先通过自动化测试（尚无测试记录）")
    # X1 conditions, verified at consumption against the CURRENT version.
    prev = c.execute("SELECT evidence FROM review_records WHERE task_id=? AND verdict='submit' ORDER BY id DESC LIMIT 1 OFFSET 1",
                     (task_id,)).fetchone()
    checks = program_checks(task, cur_ev, prev["evidence"] if prev else None)
    bad = [ch for ch in checks if not ch["pass"] and ch["name"] != "此前驳回次数"]
    if bad:
        raise ReviewError(422, "终审例外 X1 失效：程序检查未通过（%s）" % "；".join(
            "%s（%s）" % (ch["name"], ch["detail"]) for ch in bad))
    sub_id = sub["id"] if sub else 0
    for st in ("dept", "quality"):
        hit = c.execute("SELECT 1 FROM review_records WHERE task_id=? AND stage=? AND verdict='pass' AND id>? LIMIT 1",
                        (task_id, st, sub_id)).fetchone()
        if not hit:
            raise ReviewError(422, "终审例外 X1 失效：%s 阶段尚未通过" % STAGES.get(st, st))
    if not (reasons or "").strip():
        raise ReviewError(422, "终审例外 X1 失效：终审须附 reasons（已读证据原文）")
    if conflict.consume_exception(c, exc["id"]) != 1:
        raise ReviewError(422, "终审例外 X1 已被使用或失效")
    return exc["id"]


def approve_final_gate_exception(c, project_id, task_id, version, category, reason, approver_model_id):
    """Approve a final-gate exception (X1 only — X2/X3 are NOT built).
    The approver must be the quality director's model (E016).
    Eligibility is checked here; the substantive conditions (program
    checks, two reviews, final reasons) are verified at the gate when
    the exception is consumed, against the current version's actual
    state — so an exception approved before the work is done is still
    safe. Returns {'id': ..., 'expires_at': ...}. Raises ReviewError."""
    if (category or "") != "X1":
        raise ReviewError(422, "终审例外只支持 X1（纯文本任务）；%s 未实现" % (category or ""))
    task = c.execute("SELECT * FROM tasks WHERE project_id=? AND id=?",
                     (project_id, task_id)).fetchone()
    if not task:
        raise ReviewError(404, "任务不存在")
    if task["status"] == "done":
        raise ReviewError(422, "任务已完成，无需例外")
    if task["dept"] == "tech":
        raise ReviewError(422, "技术任务（有代码改动）不可走 X1 例外，须有 pytest 实测通过记录")
    if task["review_stage"] == "final_user":
        raise ReviewError(422, "需用户确认的任务不可走例外")
    if not (reason or "").strip():
        raise ReviewError(422, "例外须写明理由")
    q_models = conflict.resolve_position_models(c, "quality", director_of("quality"))
    if (approver_model_id or "") not in q_models:
        raise ReviewError(422, "终审例外须由质量总监（%s）批准" % director_of("quality"))
    # A failed/error test record can never be excepted.
    bad = c.execute("SELECT 1 FROM review_tests WHERE task_id=? AND version=? AND status IN ('failed','error') LIMIT 1",
                    (task_id, version)).fetchone()
    if bad:
        raise ReviewError(422, "该版本已有失败的测试记录，不可例外，请先修复并重新测试")
    # One task one version: the exception must be for the current
    # version (already submitted) or the next version (about to be
    # submitted); a version that can never be consumed is refused.
    cur_ver = conflict.current_version(c, task_id)
    nxt_ver = conflict.next_version(c, task_id)
    allowed = {nxt_ver} if cur_ver == "v0" else {cur_ver, nxt_ver}
    if version not in allowed:
        raise ReviewError(422, "例外版本须为当前版本 %s 或下一版本 %s" % (cur_ver, nxt_ver))
    dup = c.execute("SELECT 1 FROM final_gate_exceptions WHERE task_id=? AND version=? AND category='X1' AND status='active' AND used=0 AND expires_at>datetime('now') LIMIT 1",
                    (task_id, version)).fetchone()
    if dup:
        raise ReviewError(422, "该任务该版本已有未使用的 X1 例外")
    now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    exp = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + X1_EXCEPTION_DAYS * 86400))
    cur = c.execute(
        "INSERT INTO final_gate_exceptions(project_id,task_id,version,category,reason,approver,approved_at,expires_at,used,retest_due,status) "
        "VALUES (?,?,?,?,?,?,?,?,0,NULL,'active')",
        (project_id, task_id, version, "X1", reason, approver_model_id, now, exp))
    exc_id = cur.lastrowid
    c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
              (task_id, "final_gate_exception",
               "X1 例外已批准（id=%d，版本 %s，批准人 %s，有效期至 %s）：%s" % (exc_id, version, approver_model_id, exp, reason)))
    event(c, project_id, "%s 终审例外 X1 已批准（版本 %s，有效期 7 天，单次使用）" % (task["title"], version))
    return {"id": exc_id, "expires_at": exp}


def submit_task(c, task, evidence, roles=None):
    """Submit a running task for review (the 'submit' action). Runs the
    program checks, records the submit + maker/role participation.
    Returns (checks, version). Raises ReviewError(422) when the program
    checks fail. The caller owns the transaction and the status change
    (running -> review); this only writes the review record."""
    roles = roles or {}
    prev = c.execute("SELECT evidence FROM review_records WHERE task_id=? AND verdict='submit' ORDER BY id DESC LIMIT 1",
                     (task["id"],)).fetchone()
    checks = program_checks(task, evidence, prev["evidence"] if prev else None)
    bad = [ch for ch in checks if not ch["pass"] and ch["name"] != "此前驳回次数"]
    if bad:
        raise ReviewError(422, "程序检查未通过：" + "；".join(
            "%s（%s）" % (ch["name"], ch["detail"]) for ch in bad))
    # 重做永远从部门审核重新开始：新提交的内容未经部门审核，而终审门禁
    # _final_gate_check 要求最新提交之后部门+质量都通过。用 fail_stage
    # （上次驳回的阶段）当提交阶段是错的——质量驳回后的重做会直接回到
    # 质量，部门永远审不到新内容，终审必然报“部门审核阶段尚未通过”
    # （run 4 任务 46、run 5 任务 55 两次实测；run 5 里 apply_review 的
    # review_stage='dept' 也被本行覆盖，证明路由决定点就在这里）。
    # fail_stage 只用于升级计数（同一阶段连续驳回），不用于路由。
    rstage = "dept"
    ver = conflict.next_version(c, task["id"])
    c.execute("INSERT INTO review_records(task_id,stage,actor_role,actor_name,verdict,evidence,checks_json) VALUES (?,?,?,?,?,?,?)",
              (task["id"], rstage, task["dept"],
               task["assignee"] or default_assignee(task["dept"]),
               "submit", evidence, json.dumps(checks, ensure_ascii=False)))
    c.execute("UPDATE tasks SET review_stage=? WHERE id=?", (rstage, task["id"]))
    maker_pos = task["assignee"] or default_assignee(task["dept"])
    mmid, _, meid = conflict.resolve_actor(c, task["dept"], maker_pos)
    conflict.record_participation(c, task["id"], ver, "maker", mmid,
                                  position=maker_pos, evidence=evidence[:500],
                                  employee_id=meid)
    for _role, _val in (("requirement", roles.get("requirement_by")),
                        ("designer", roles.get("designed_by")),
                        ("test_standard", roles.get("test_standard_by")),
                        ("code_modifier", roles.get("code_modified_by")),
                        ("supervisor", roles.get("supervisor_by")),
                        ("director", roles.get("director_by"))):
        if (_val or "").strip():
            _mid, _pos, _eid = conflict.resolve_actor(c, task["dept"], _val)
            conflict.record_participation(c, task["id"], ver, _role, _mid,
                                          position=_pos, evidence=evidence[:200],
                                          employee_id=_eid)
    return checks, ver


# --- N-2：同一驳回理由判定 ---
# 模型复述理由时措辞会变，逐字相等太严；同一错误理由的信号是：
# 同一组“标准特征词”（如“代码 diff”“测试记录”）连续出现，或理由
# 文本本身基本相同。命中即视为同一理由——再跑 T1 的评审员连续
# 两次以“无代码 diff、无测试记录”驳回同一份需求文档，纠正却要
# 等第 3 次失败触发升级后才出。
_FAIL_REASON_SIGNATURES = (
    ("代码 diff", "代码diff", "diff"),
    ("测试记录", "测试结果", "运行日志", "运行记录"),
    ("正文截断", "截断", "中断"),
    ("待确认", "可选", "缺口", "待定"),
    # v92 item 4: T1 / 门禁 / 六项 / 超时类失败也要能触发 N-2 提前升级。
    # run 94-100 的 T1 任务死在这些原因上，但旧关键词组覆盖不到，主管
    # 的连续驳回永远等不到提前升级。
    ("门禁误判", "门禁", "误判", "误报", "gate"),
    ("测试用例缺失", "TC", "验收标准", "六项", "完整性", "用例"),
    ("超时预留", "超时", "timeout", "预留", "预算"),
    ("续写截断", "续写", "continuation", "续写"),
)


def _same_fail_reason(prev_problems, prev_reasons, cur_problems, cur_reasons):
    """True when two consecutive fails at the same stage give the same
    reason (N-2): same normalized text, one containing the other, or
    keywords from the same signature group in both."""
    def _norm(s):
        return re.sub(r"\s+", "", (s or "").strip().lower())
    a = _norm((prev_problems or "") + "｜" + (prev_reasons or ""))
    b = _norm((cur_problems or "") + "｜" + (cur_reasons or ""))
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 8 and (a in b or b in a):
        return True
    _prev_text = (prev_problems or "") + (prev_reasons or "")
    _cur_text = (cur_problems or "") + (cur_reasons or "")
    for group in _FAIL_REASON_SIGNATURES:
        if any(k in _prev_text for k in group) and any(k in _cur_text for k in group):
            return True
    return False


def apply_review(c, project_id, task_id, stage, reviewer, reviewer_model_id=None,
                 verdict="pass", problems="", evidence="", reasons="", changes="",
                 guidance="", category=None, cross_dept=False, test_failed=False):
    """One stage of the three-stage review (dept -> quality -> final).
    Mirrors the old review_task endpoint exactly; the endpoint is now a
    thin wrapper around this. Returns a result dict:
    {'status': 'review'|'ready'|'done'|'escalated', 'stage': ..., 'detail': ...}
    Raises ReviewError(status, message) on any refusal."""
    r = c.execute("SELECT * FROM tasks WHERE project_id=? AND id=?",
                  (project_id, task_id)).fetchone()
    if not r:
        raise ReviewError(404, "任务不存在")
    if r["status"] != "review":
        raise ReviewError(409, "任务不在待审核状态")
    cur = r["review_stage"] or "dept"
    if cur in ("escalated", "switchboard"):
        raise ReviewError(409, "任务已升级，请总监处理或转中央总机")
    if cur == "final_user":
        raise ReviewError(409, "任务等待用户确认最终授权")
    if stage != cur:
        raise ReviewError(422, "当前审核阶段是 %s，不是 %s" % (
            STAGES.get(cur, cur), STAGES.get(stage, stage)))
    assignee = r["assignee"] or default_assignee(r["dept"])
    allowed = allowed_reviewers(r["dept"], stage, assignee)
    if reviewer not in allowed:
        raise ReviewError(422, "该阶段的审核人必须是 %s（制作人不能审核自己的成果）" % "、".join(allowed))
    ver = conflict.current_version(c, task_id)
    rdept = conflict.reviewer_dept(r["dept"], stage, reviewer)
    if rdept is None:
        raise ReviewError(422, "审核人不在本阶段允许的审核人名单中")
    rev_models = conflict.resolve_position_models(c, rdept, reviewer)
    if not rev_models:
        raise ReviewError(422, "审核岗位 %s 未绑定模型身份，请先登记员工" % reviewer)
    if reviewer_model_id:
        if reviewer_model_id not in rev_models:
            raise ReviewError(422, "该模型身份不属于审核岗位 %s" % reviewer)
        rev_model = reviewer_model_id
    elif len(rev_models) > 1:
        raise ReviewError(422, "审核岗位 %s 有多名员工，请指定模型身份（reviewer_model_id）" % reviewer)
    else:
        rev_model = rev_models[0]
    elig = conflict.check_eligibility(c, task_id, ver, rev_model,
                                      dept=rdept, stage=stage, position=reviewer,
                                      task_dept=r["dept"])
    if not elig["eligible"]:
        raise ReviewError(422, "审核回避：" + elig["reason"])
    if verdict == "fail":
        for name, val in (("具体问题", problems), ("驳回证据", evidence),
                          ("驳回理由", reasons), ("修改要求", changes)):
            if not val.strip():
                raise ReviewError(422, "驳回必须填写%s" % name)
        fails = (r["stage_fails"] or 0) + 1 if (r["fail_stage"] or "") == stage else 1
        if fails >= 2 and not guidance.strip():
            raise ReviewError(422, "连续失败，主管必须提供有效技术指导（guidance 必填）")
        # N-2: same fail reason twice in a row at the same stage
        # escalates early — no waiting for the 3rd failure. The
        # previous fail is read BEFORE this one is inserted.
        _prev_fail = c.execute(
            "SELECT problems, reasons FROM review_records "
            "WHERE task_id=? AND stage=? AND verdict='fail' ORDER BY id DESC LIMIT 1",
            (task_id, stage)).fetchone()
        _early = bool(fails >= 2 and _prev_fail is not None and _same_fail_reason(
            _prev_fail["problems"], _prev_fail["reasons"], problems, reasons))
        c.execute("INSERT INTO review_records(task_id,stage,actor_role,actor_name,verdict,problems,evidence,reasons,changes,guidance,reviewer,cross_dept,test_failed) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (task_id, stage, r["dept"], assignee, "fail", problems, evidence,
                   reasons, changes, guidance, reviewer, 1 if cross_dept else 0,
                   1 if test_failed else 0))
        _erow = c.execute("SELECT id FROM employees WHERE dept=? AND position=? AND model_id=?",
                          (rdept, reviewer, rev_model)).fetchone()
        conflict.record_participation(c, task_id, ver, "reviewer", rev_model,
                                      position=reviewer,
                                      evidence=("%s 不通过" % STAGES[stage]),
                                      employee_id=_erow["id"] if _erow else None)
        c.execute("INSERT INTO performance_records(person_role,person_name,dept,kind,detail,task_id) VALUES (?,?,?,?,?,?)",
                  (r["dept"], assignee, r["dept"], "employee_error",
                   "%s 驳回：%s" % (STAGES[stage], problems[:200]), task_id))
        if guidance.strip():
            c.execute("INSERT INTO performance_records(person_role,person_name,dept,kind,detail,task_id) VALUES (?,?,?,?,?,?)",
                      (r["dept"], reviewer, r["dept"], "guidance_given", guidance[:500], task_id))
        if cross_dept:
            c.execute("INSERT INTO switchboard_items(task_id,kind,detail,stage,dept) VALUES (?,?,?,?,?)",
                      (task_id, "cross_dept",
                       "跨部门问题（%s）：%s" % (STAGES[stage], reasons[:500]), stage, r["dept"]))
        c.execute("UPDATE tasks SET attempts=attempts+1,stage_fails=?,fail_stage=? WHERE id=?",
                  (fails, stage, task_id))
        c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
                  (task_id, "review_fail", "%s 不通过：%s" % (STAGES[stage], reasons[:500])))
        # v92 item 4: cumulative cross-stage escalation. The per-stage
        # counter resets when dept/quality alternate, so a task rejected
        # 5 times in total (but never 3 times in one stage) previously
        # never escalated -- the driver blocked it after 3 re-executions
        # with no director ever seeing it. Count ALL fail records for
        # the task (the current one was just inserted above) and
        # escalate on the cumulative total too.
        # v95 item 2: the cumulative count is per epoch, not per task
        # lifetime -- subtract the baseline set at the last director
        # decision / resume. The COUNT itself is still over all history
        # (nothing is deleted); only the epoch window moves.
        _baseline = int(r["fail_baseline"] or 0) if "fail_baseline" in r.keys() else 0
        total_fails = c.execute(
            "SELECT COUNT(*) FROM review_records WHERE task_id=? AND verdict='fail'",
            (task_id,)).fetchone()[0] - _baseline
        if fails >= MAX_STAGE_FAILS or total_fails >= MAX_TOTAL_FAILS or _early:
            rounds = (r["escalation_rounds"] or 0) + 1
            if rounds > MAX_ESCALATIONS:
                c.execute("UPDATE tasks SET status='escalated',review_stage='switchboard',escalation_rounds=? WHERE id=?",
                          (rounds, task_id))
                c.execute("INSERT INTO switchboard_items(task_id,kind,detail,stage,dept) VALUES (?,?,?,?,?)",
                          (task_id, "escalated", "升级 %d 轮仍未解决，转中央总机处理" % rounds, stage, r["dept"]))
                event(c, project_id, "%s 升级 %d 轮未解决，转中央总机" % (r["title"], rounds))
                return {"status": "escalated", "stage": "switchboard",
                        "detail": "已达升级上限，转中央总机处理"}
            bundle = {"goal": r["title"], "result": r["result"],
                      "fails": [dict(x) for x in c.execute(
                          "SELECT * FROM review_records WHERE task_id=? AND verdict='fail' ORDER BY id",
                          (task_id,)).fetchall()],
                      "history": [dict(x) for x in c.execute(
                          "SELECT * FROM task_history WHERE task_id=? ORDER BY id",
                          (task_id,)).fetchall()]}
            if _early:
                _esc_reason = "同一驳回理由连续出现 2 次，提前升级"
            elif total_fails >= MAX_TOTAL_FAILS:
                _esc_reason = "跨阶段累计驳回 %d 次（同阶段最多 %d 次）" % (total_fails, fails)
            else:
                _esc_reason = "同一阶段连续驳回 %d 次" % fails
            c.execute("INSERT INTO escalations(task_id,stage,reason,bundle_json) VALUES (?,?,?,?)",
                      (task_id, stage, _esc_reason,
                       json.dumps(bundle, ensure_ascii=False)))
            c.execute("UPDATE tasks SET review_stage='escalated',escalation_rounds=? WHERE id=?",
                      (rounds, task_id))
            event(c, project_id, "%s %s，升级至%s" % (r["title"], _esc_reason, director_of(r["dept"])))
            return {"status": "review", "stage": "escalated", "detail": "已升级至部门总监"}
        c.execute("UPDATE tasks SET status='ready' WHERE id=?", (task_id,))
        event(c, project_id, "%s %s不通过，退回修改" % (r["title"], STAGES[stage]))
        return {"status": "ready", "stage": stage, "stage_fails": fails}
    if stage == "final" and verdict == "pass" and (category or "normal") == "normal":
        # C4+X1 终审门禁（肯定清单）：在写通过记录之前查。需用户确认
        # 的任务（category != normal）不走门禁，由用户确认。
        exc_id = _final_gate_check(c, r, ver, reasons)
    else:
        exc_id = None
    c.execute("INSERT INTO review_records(task_id,stage,actor_role,actor_name,verdict,reviewer,cross_dept,reasons,exception_id) VALUES (?,?,?,?,?,?,?,?,?)",
              (task_id, stage, r["dept"], assignee, "pass", reviewer, 1 if cross_dept else 0, reasons, exc_id))
    _erow = c.execute("SELECT id FROM employees WHERE dept=? AND position=? AND model_id=?",
                      (rdept, reviewer, rev_model)).fetchone()
    conflict.record_participation(c, task_id, ver, "reviewer", rev_model,
                                  position=reviewer,
                                  evidence=("%s 通过" % STAGES[stage]),
                                  employee_id=_erow["id"] if _erow else None)
    if cross_dept:
        c.execute("INSERT INTO switchboard_items(task_id,kind,detail,stage,dept) VALUES (?,?,?,?,?)",
                  (task_id, "cross_dept", "跨部门问题（%s），已通过本阶段" % STAGES[stage], stage, r["dept"]))
    c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
              (task_id, "review_pass", "%s 通过（审核人：%s）" % (STAGES[stage], reviewer)))
    nxt = NEXT_STAGE[stage]
    if nxt is None:
        cat = category or "normal"
        if cat != "normal":
            if cat not in USER_CATEGORIES:
                raise ReviewError(422, "授权类别不存在")
            c.execute("UPDATE tasks SET review_stage='final_user',user_confirm='pending',stage_fails=0,fail_stage='' WHERE id=?",
                      (task_id,))
            event(c, project_id, "%s 最终授权需用户确认：%s" % (r["title"], USER_CATEGORIES[cat]))
            return {"status": "review", "stage": "final_user",
                    "detail": "需用户确认：" + USER_CATEGORIES[cat]}
        c.execute("UPDATE tasks SET status='done',review_stage='',stage_fails=0,fail_stage='' WHERE id=?",
                  (task_id,))
        event(c, project_id, "%s 最终授权通过，已验收" % r["title"])
        advance(c, project_id)
        return {"status": "done"}
    c.execute("UPDATE tasks SET review_stage=?,stage_fails=0,fail_stage=? WHERE id=?",
              (nxt, "", task_id))
    event(c, project_id, "%s %s通过，进入%s" % (r["title"], STAGES[stage], STAGES[nxt]))
    return {"status": "review", "stage": nxt}


# Director cause, structured (loop gap 3): the director must judge where
# the problem lies, six options, required on every escalation decision.
ESCALATE_CAUSES = {"employee": "员工不行", "supervisor": "主管指导不到位",
                   "tech_plan": "技术方案错", "rules": "规则错",
                   "tools": "工具缺", "resources": "资源不够"}


def apply_escalate(c, project_id, task_id, decision, note="", new_assignee=None,
                   cause=None, taskforce_budget=None, taskforce_members=None,
                   budget=None, run_remaining=None, new_mode=None, new_plan=None):
    """Director's decision on an open escalation. Mirrors the old
    escalate_task endpoint exactly. `budget` is {'total': int, 'used': int}
    (global ONE-OS budget, for the taskforce cap check); `run_remaining`
    is the dispatch run's remaining token budget, checked as well when
    given. `new_mode` (change_tool) is the executor mode the director
    switches the task to; `new_plan` (change_plan) is the new technical
    approach, carried to the next executor as director guidance.
    Returns a result dict. Raises ReviewError on any refusal."""
    r = c.execute("SELECT * FROM tasks WHERE project_id=? AND id=?",
                  (project_id, task_id)).fetchone()
    if not r:
        raise ReviewError(404, "任务不存在")
    esc = c.execute("SELECT * FROM escalations WHERE task_id=? AND status='open' ORDER BY id DESC LIMIT 1",
                    (task_id,)).fetchone()
    if not esc:
        raise ReviewError(409, "该任务没有待处理的升级")
    director = director_of(r["dept"])
    # v92 item 4: change_tool / change_plan also need a director note
    # (what to change to, and why).
    if decision in ("confirm_reject", "guide", "overturn", "taskforce", "change_tool", "change_plan") and not (note or "").strip():
        raise ReviewError(422, "请填写总监处理说明")
    if decision == "change_tool":
        # The mode override lives in dispatch (executor routing); review
        # reaches it through a lazy import (dispatch imports review at
        # module level, so a top-level import here would be circular).
        from . import dispatch as _dispatch
        if not (new_mode or "").strip() or new_mode not in _dispatch.EXECUTOR_MODES:
            raise ReviewError(422, "换工具须指定有效的执行模式：%s" % "、".join(_dispatch.EXECUTOR_MODES))
    if decision == "change_plan":
        if not (new_plan or "").strip():
            raise ReviewError(422, "换技术方案须填写新方案内容")
    if decision == "reassign":
        if not (new_assignee or "").strip():
            raise ReviewError(422, "请指定接手员工")
        valid = sorted(set(supervisors_of(r["dept"]) + [director] + [
            e["position"] for e in c.execute(
                "SELECT position FROM employees WHERE dept=?", (r["dept"],)).fetchall()]))
        if new_assignee not in valid:
            raise ReviewError(422, "接手员工必须是本部门岗位：" + "、".join(valid))
    last_fail = c.execute("SELECT reviewer FROM review_records WHERE task_id=? AND stage=? AND verdict='fail' ORDER BY id DESC LIMIT 1",
                          (task_id, esc["stage"])).fetchone()
    wrong_reviewer = last_fail["reviewer"] if last_fail else ""
    if not (cause or "").strip() or cause not in ESCALATE_CAUSES:
        raise ReviewError(422, "总监必须填写判因（六选一：员工不行 / 主管指导不到位 / 技术方案错 / 规则错 / 工具缺 / 资源不够）")
    c.execute("UPDATE escalations SET status='resolved',director_decision=?,director_note=?,cause=?,resolved=CURRENT_TIMESTAMP WHERE id=?",
              (decision, note, cause, esc["id"]))
    dir_cur = c.execute("INSERT INTO review_records(task_id,stage,actor_role,actor_name,verdict,evidence,guidance,reviewer) VALUES (?,?,?,?,?,?,?,?)",
              (task_id, esc["stage"], r["dept"], director, "director_" + decision, note,
               # v92 item 4: a change_plan's new approach rides as director
               # guidance so the next executor sees it in
               # _last_review_feedback (which also reads director_change_plan).
               note if decision == "guide" else ((new_plan or "") if decision == "change_plan" else ""), director))
    dir_rec_id = dir_cur.lastrowid
    if decision == "confirm_reject":
        c.execute("UPDATE tasks SET status='ready',review_stage='',stage_fails=0,fail_stage='' WHERE id=?", (task_id,))
        c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
                  (task_id, "director_confirm_reject", "总监确认驳回：" + note))
        _reset_fail_epoch(c, task_id)
        event(c, project_id, "%s 总监确认驳回，退回修改" % r["title"])
    elif decision == "overturn":
        lf = c.execute("SELECT test_failed FROM review_records WHERE task_id=? AND stage=? AND verdict='fail' ORDER BY id DESC LIMIT 1",
                       (task_id, esc["stage"])).fetchone()
        if lf and lf["test_failed"]:
            raise ReviewError(422, "真实测试失败不可由总监推翻，请先修复并重新提交")
        if wrong_reviewer:
            c.execute("INSERT INTO performance_records(person_role,person_name,dept,kind,detail,task_id) VALUES (?,?,?,?,?,?)",
                      (r["dept"], wrong_reviewer, r["dept"], "supervisor_error",
                       "总监推翻错误驳回：" + note[:500], task_id))
        nxt = NEXT_STAGE[esc["stage"]]
        if nxt is None:
            ver = conflict.current_version(c, task_id)
            exc_id = _final_gate_check(c, r, ver, note)
            if exc_id:
                c.execute("UPDATE review_records SET exception_id=? WHERE id=?", (exc_id, dir_rec_id))
            c.execute("UPDATE tasks SET status='done',review_stage='',stage_fails=0,fail_stage='' WHERE id=?",
                      (task_id,))
            c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
                      (task_id, "director_overturn", "总监推翻驳回，最终授权通过"))
            event(c, project_id, "%s 总监推翻驳回，已验收" % r["title"])
            advance(c, project_id)
            return {"status": "done"}
        c.execute("UPDATE tasks SET review_stage=?,stage_fails=0,fail_stage=? WHERE id=?",
                  (nxt, "", task_id))
        c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
                  (task_id, "director_overturn", "总监推翻驳回，进入%s：%s" % (STAGES[nxt], note)))
        _reset_fail_epoch(c, task_id)
        event(c, project_id, "%s 总监推翻驳回，进入%s" % (r["title"], STAGES[nxt]))
        return {"status": "review", "stage": nxt}
    elif decision == "guide":
        c.execute("INSERT INTO performance_records(person_role,person_name,dept,kind,detail,task_id) VALUES (?,?,?,?,?,?)",
                  (r["dept"], director, r["dept"], "guidance_given", note[:500], task_id))
        c.execute("UPDATE tasks SET status='ready',review_stage='',stage_fails=0,fail_stage='' WHERE id=?", (task_id,))
        c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
                  (task_id, "director_guide", "总监亲自指导：" + note))
        _reset_fail_epoch(c, task_id)
        event(c, project_id, "%s 总监亲自指导，退回修改" % r["title"])
    elif decision == "reassign":
        old_assignee = r["assignee"] or ""
        c.execute("INSERT INTO performance_records(person_role,person_name,dept,kind,detail,task_id) VALUES (?,?,?,?,?,?)",
                  (r["dept"], new_assignee, r["dept"], "reassign",
                   "由 %s 接手（原 %s）" % (new_assignee, old_assignee), task_id))
        c.execute("UPDATE tasks SET status='ready',review_stage='',stage_fails=0,fail_stage='',attempts=0,assignee=? WHERE id=?",
                  (new_assignee, task_id))
        _reset_fail_epoch(c, task_id)
        c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
                  (task_id, "director_reassign", "总监安排 %s 接手：%s" % (new_assignee, note)))
        _fails = [dict(x) for x in c.execute(
            "SELECT stage,reviewer,problems,reasons,changes,guidance,created FROM review_records WHERE task_id=? AND verdict='fail' ORDER BY id",
            (task_id,)).fetchall()]
        _subs = c.execute("SELECT evidence FROM review_records WHERE task_id=? AND verdict='submit' ORDER BY id DESC LIMIT 1",
                          (task_id,)).fetchone()
        _execs = c.execute("SELECT evidence FROM task_history WHERE task_id=? AND action='codex_execute' ORDER BY id DESC LIMIT 1",
                           (task_id,)).fetchone()
        _proj = c.execute("SELECT goal FROM projects WHERE id=?", (project_id,)).fetchone()
        _handover = {"task": r["title"], "dept": r["dept"],
                     "project_goal": _proj["goal"] if _proj else "",
                     "source": {"result": r["result"] or "",
                                "last_execute": (_execs["evidence"][:500] if _execs else "")},
                     "experience": [f["guidance"] for f in _fails if (f["guidance"] or "").strip()],
                     "test_evidence": (_subs["evidence"] if _subs else ""),
                     "unsolved": [{"problem": f["problems"], "changes": f["changes"], "stage": f["stage"]} for f in _fails]}
        c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
                  (task_id, "handover", json.dumps(_handover, ensure_ascii=False)))
        event(c, project_id, "%s 总监安排 %s 接手" % (r["title"], new_assignee))
    elif decision == "change_tool":
        # v92 item 4+6: director switches the executor (tool/model). The
        # override is read by the driver at the next execution (see
        # dispatch.executor_mode + get_mode_override); the task goes back
        # to ready with its review counters cleared so the new tool gets
        # a fresh attempt window. Budget/keys/gates are untouched.
        from . import dispatch as _dispatch
        _dispatch.set_mode_override(c, task_id, new_mode, "总监换工具：%s" % note)
        c.execute("INSERT INTO performance_records(person_role,person_name,dept,kind,detail,task_id) VALUES (?,?,?,?,?,?)",
                  (r["dept"], director, r["dept"], "change_tool",
                   "总监换工具为 %s：%s" % (new_mode, note[:300]), task_id))
        c.execute("UPDATE tasks SET status='ready',review_stage='',stage_fails=0,fail_stage='' WHERE id=?", (task_id,))
        c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
                  (task_id, "director_change_tool", "总监换工具为 %s：%s" % (new_mode, note)))
        _reset_fail_epoch(c, task_id)
        event(c, project_id, "%s 总监换工具为 %s" % (r["title"], new_mode))
        return {"status": "ready", "new_mode": new_mode}
    elif decision == "change_plan":
        # v92 item 4+6: director changes the technical approach. The new
        # plan is stored as director guidance (review_records, verdict
        # director_change_plan) so the next executor reads it in
        # _last_review_feedback, plus a task_history entry.
        c.execute("INSERT INTO performance_records(person_role,person_name,dept,kind,detail,task_id) VALUES (?,?,?,?,?,?)",
                  (r["dept"], director, r["dept"], "change_plan",
                   "总监换技术方案：%s" % (new_plan[:300]), task_id))
        c.execute("UPDATE tasks SET status='ready',review_stage='',stage_fails=0,fail_stage='' WHERE id=?", (task_id,))
        c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
                  (task_id, "director_change_plan", "总监换技术方案：%s（%s）" % (new_plan, note)))
        _reset_fail_epoch(c, task_id)
        event(c, project_id, "%s 总监换技术方案" % r["title"])
        return {"status": "ready", "new_plan": new_plan}
    else:
        # Taskforce (gap 17): a real team with a real budget. The budget
        # is checked against the remaining global budget (and the run's
        # remaining budget when given) BEFORE anything is written.
        if taskforce_budget is None or taskforce_budget <= 0:
            raise ReviewError(422, "组织攻坚必须填写预算（token 数，大于 0）")
        members = [m.strip() for m in (taskforce_members or []) if m and m.strip()]
        if not members:
            raise ReviewError(422, "组织攻坚至少需要 1 名成员（岗位名）")
        valid = sorted(set(supervisors_of(r["dept"]) + [director] + [
            e["position"] for e in c.execute(
                "SELECT position FROM employees WHERE dept=?", (r["dept"],)).fetchall()]))
        bad_m = [m for m in members if m not in valid]
        if bad_m:
            raise ReviewError(422, "攻坚成员必须是本部门岗位：" + "、".join(bad_m) + "（可选：" + "、".join(valid) + "）")
        if budget is not None:
            remaining = budget["total"] - budget["used"]
            if taskforce_budget > remaining:
                raise ReviewError(422, "攻坚预算 %d 超出剩余预算 %d（总预算 %d，已用 %d）" % (
                    taskforce_budget, remaining, budget["total"], budget["used"]))
        if run_remaining is not None and taskforce_budget > run_remaining:
            raise ReviewError(422, "攻坚预算 %d 超出本次派单剩余预算 %d" % (taskforce_budget, run_remaining))
        tfid = c.execute("INSERT INTO taskforces(escalation_id,task_id,project_id,name,budget_tokens,members_json) VALUES (?,?,?,?,?,?)",
                         (esc["id"], task_id, project_id, "%s 攻坚组" % r["title"],
                          taskforce_budget, json.dumps(members, ensure_ascii=False))).lastrowid
        c.execute("INSERT INTO performance_records(person_role,person_name,dept,kind,detail,task_id) VALUES (?,?,?,?,?,?)",
                  (r["dept"], director, r["dept"], "taskforce",
                   "组织专项攻坚（预算 %d token，成员 %s）：%s" % (
                       taskforce_budget, "、".join(members), note[:300]), task_id))
        c.execute("UPDATE tasks SET status='ready',review_stage='',stage_fails=0,fail_stage='' WHERE id=?", (task_id,))
        c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
                  (task_id, "director_taskforce",
                   "总监组织专项攻坚（攻坚组 #%d，预算 %d token，成员 %s）：%s" % (
                       tfid, taskforce_budget, "、".join(members), note)))
        event(c, project_id, "%s 总监组织专项攻坚（预算 %d，成员 %s）" % (r["title"], taskforce_budget, "、".join(members)))
        _reset_fail_epoch(c, task_id)
        return {"status": "ready", "taskforce_id": tfid, "budget": taskforce_budget, "members": members}
    return {"status": "ready"}
