"""Position-conflict detection + independent review (ONE-OS).
Identity is the API model ID, never the employee number, alias, or
session. The same model holding two positions, two employee numbers,
or two aliases is the SAME identity: every check below compares
model_id. All checks run in backend code; the frontend only displays
what the backend decided.
"""
import hashlib, json, re, time
from datetime import datetime, timezone
from .workflow import DEPTS, director_of, supervisors_of
from . import gateway

RECUSAL_ROLES = {"maker", "designer", "code_modifier", "supervisor", "director"}
PARTICIPANT_ROLES = {"requirement", "designer", "maker", "code_modifier",
                     "supervisor", "director", "test_standard", "reviewer"}
ROLE_LABELS = {
    "requirement": "需求制定", "designer": "方案设计", "maker": "实际制作",
    "code_modifier": "代码修改", "supervisor": "主管实质参与",
    "director": "总监实质参与", "test_standard": "测试标准制定",
    "reviewer": "独立审核",
}
_KNOWN_FAMILIES = ("gemini", "claude", "gpt", "deepseek", "qwen", "grok")
ROLE_CAP = {
    "eyes": "图像描述", "reviewer": "审核", "tester": "测试",
    "commander-tech": "技术指挥", "commander-strategy": "战略指挥",
    "maker": "制作", "room-reviewer": "独立审核", "room-tester": "测试",
    "final": "最终裁决", "backup": "备用制作", "product": "产品",
    "visual": "视觉", "ops": "运营", "finance": "财务", "security": "安全",
}


def parse_model_id(model_id):
    """Split an API model id into vendor / family / version.
    google/gemini-3-flash-preview -> google / gemini / 3-flash-preview.
    Unknown names fall back to vendor as family, full name as version."""
    mid = (model_id or "").strip()
    vendor, _, name = mid.partition("/")
    family, version = vendor, name
    for fam in _KNOWN_FAMILIES:
        if name.startswith(fam):
            family = fam
            version = name[len(fam):].lstrip("-") or name
            break
    return {"model_id": mid, "vendor": vendor, "family": family,
            "version": version, "name": name}


def catalog():
    """Model identities from the fused switchboard's real model map.
    No model is invented here: the map is the single source of truth."""
    fused = gateway._load_fused()
    roles = {}
    for role, mid in (fused.MODELS or {}).items():
        roles.setdefault(mid, []).append(role)
    out = []
    for mid in sorted(roles):
        p = parse_model_id(mid)
        p["alias"] = sorted(roles[mid])
        p["qualifications"] = sorted({ROLE_CAP.get(r, r) for r in roles[mid]})
        out.append(p)
    return out


def _seed_models(c):
    for m in catalog():
        c.execute("INSERT OR IGNORE INTO model_identities(model_id,vendor,family,version,alias_json,qualifications_json) VALUES (?,?,?,?,?,?)",
                  (m["model_id"], m["vendor"], m["family"], m["version"],
                   json.dumps(m["alias"], ensure_ascii=False),
                   json.dumps(m["qualifications"], ensure_ascii=False)))


# 启动种子不再任命任何人（2026-12-02 治理指令 §1 + 用户 2026-12-02 ~08:35
# “有问题就修”）：init()/重启只加载基础数据（模型身份、岗位登记、规则、
# 招聘池等），已确认的岗位与员工以库里的行为准、原样保留，绝不按轮询公式、
# 目录顺序或任何未经能力验证的算法“发”一个模型；岗位可以空缺；新增岗位
# 不等于立即招聘；重启不触发招聘；删除/离职/停职的员工重启不自动恢复。
# 旧的 _seed_appointments（轮询任命）与单岗例外 _NO_AUTO_SEED 已随通用
# 规则落地而删除：广告投放主管现在由通用规则覆盖（空缺就是空缺），不再
# 需要单岗例外。任命只走两条路：人工在 /api/employees 登记，或招聘链
# need → 筛选 → 考试 → 试用 → recruit.assign_from_need 任命。


def seed_all(c):
    """Idempotent: safe to run on every boot. Never raises out of init:
    if the fused catalog cannot be read, identities stay unseeded and
    the conflict endpoints report that honestly instead of inventing
    models. Seeding loads base data ONLY (model identities): it never
    appoints anyone, never restores a deleted/suspended employee, and
    never fills a vacant post (see the note above)."""
    try:
        _seed_models(c)
    except Exception:
        pass


def resolve_position_models(c, dept, position):
    """All model identities holding this (dept, position). Empty means the
    position has no bound model identity yet."""
    return [r[0] for r in c.execute(
        "SELECT model_id FROM employees WHERE dept=? AND position=? AND state!='suspended' AND model_id!='' ORDER BY id",
        (dept, position)).fetchall()]


def resolve_actor(c, dept, value):
    """Resolve a participant reference to (model_id, position, employee_id).
    A value containing '/' is a model id; otherwise it is a position name
    in the given department. Returns ('', value, None) when the position
    has no bound model identity (recorded as position-only)."""
    if not (value or "").strip():
        return "", "", None
    v = value.strip()
    if "/" in v:
        row = c.execute("SELECT id, position FROM employees WHERE model_id=? ORDER BY id LIMIT 1", (v,)).fetchone()
        return v, (row["position"] if row else ""), (row["id"] if row else None)
    rows = c.execute("SELECT id, model_id FROM employees WHERE dept=? AND position=? AND state!='suspended' ORDER BY id LIMIT 1",
                     (dept, v)).fetchall()
    if not rows:
        return "", v, None
    return rows[0]["model_id"] or "", v, rows[0]["id"]


def next_version(c, task_id):
    n = c.execute("SELECT COUNT(*) FROM review_records WHERE task_id=? AND verdict='submit'", (task_id,)).fetchone()[0]
    return "v%d" % (n + 1)


def current_version(c, task_id):
    n = c.execute("SELECT COUNT(*) FROM review_records WHERE task_id=? AND verdict='submit'", (task_id,)).fetchone()[0]
    return "v%d" % n if n else "v0"


def record_participation(c, task_id, version, role, model_id, position="", evidence="", employee_id=None):
    if role not in PARTICIPANT_ROLES:
        raise ValueError("未知参与角色：" + str(role))
    c.execute("""INSERT INTO participation(task_id,version,role,model_id,employee_id,position,evidence)
                 VALUES (?,?,?,?,?,?,?)""",
              (task_id, version, role, model_id or "", employee_id, position or "", evidence or ""))


def participants(c, task_id, version):
    return [dict(r) for r in c.execute(
        "SELECT * FROM participation WHERE task_id=? AND version=? ORDER BY id", (task_id, version))]


def conflict_matrix(c, task_id, version):
    """Lightweight position-conflict matrix for one deliverable version:
    model_id -> roles it played. This IS the matrix; it is derived from
    the participation records, never from prompts or the frontend."""
    m = {}
    for r in participants(c, task_id, version):
        m.setdefault(r["model_id"] or "", []).append(r["role"])
    return m


# Review capability: labels that mean the model can judge/evaluate work.
# Production-only labels (制作/备用制作/图像描述/视觉/产品/运营/财务/安全)
# do NOT qualify on their own: a maker is not automatically a reviewer.
# A position whose name is a review post (审核/测试/验收/...) qualifies
# by post, even when its inherited label is a production one (e.g. the
# 代码审核主管's label is 制作, inherited from the maker role).
# Final stage (director) is different: the director's authority comes
# from the post, so any recorded qualification suffices there; the check
# only catches a director with nothing recorded at all.
REVIEW_CAPABILITY = {"审核", "独立审核", "测试", "最终裁决", "技术指挥", "战略指挥"}
REVIEW_POSITION_KEYWORDS = ("审核", "测试", "验收", "评审", "质检", "风控", "审计", "合规")


def check_capability(c, dept, stage, position, model_id):
    """May this person review a task in this department at this stage?
    Reads the recorded qualifications (employees row first, then the
    model identity). Returns a plain verdict dict; never raises."""
    quals = []
    row = c.execute("SELECT qualifications_json FROM employees WHERE dept=? AND position=? AND model_id=? AND state!='suspended'",
                    (dept, position, model_id)).fetchone()
    if row and row["qualifications_json"]:
        try:
            quals = json.loads(row["qualifications_json"])
        except Exception:
            quals = []
    if not quals:
        row2 = c.execute("SELECT qualifications_json FROM model_identities WHERE model_id=?",
                         (model_id,)).fetchone()
        if row2 and row2["qualifications_json"]:
            try:
                quals = json.loads(row2["qualifications_json"])
            except Exception:
                quals = []
    quals = [q for q in (quals or []) if isinstance(q, str)]
    if not quals:
        return {"capable": False, "qualifications": [],
                "reason": "资格未登记：%s（%s）无任何已记录的资格" % (position, model_id)}
    if stage == "final":
        return {"capable": True, "qualifications": quals,
                "reason": "总监岗位授权（已记录资格：%s）" % "、".join(quals)}
    hit = sorted(set(quals) & REVIEW_CAPABILITY)
    if hit:
        return {"capable": True, "qualifications": quals,
                "reason": "具备审核资格：%s" % "、".join(hit)}
    # 路线 04 阶段四（B6）：审核岗位资格读 post_profiles.review_scope，
    # 不再只看岗位名关键词；表/行缺失时回退旧的关键词判定。
    _scope = ""
    try:
        _r = c.execute("SELECT review_scope FROM post_profiles WHERE post_no="
                       "(SELECT post_no FROM posts WHERE dept=? AND position=? LIMIT 1)",
                       (dept, position)).fetchone()
        if _r:
            _scope = _r["review_scope"] or ""
    except Exception:
        _scope = ""
    if _scope in ("quality", "final") or any(k in (position or "") for k in REVIEW_POSITION_KEYWORDS):
        return {"capable": True, "qualifications": quals,
                "reason": "审核岗位（%s），按岗位具备审核资格" % position}
    return {"capable": False, "qualifications": quals,
            "reason": "资格不足：%s 的已记录资格只有 %s，无审核/测试/裁决类资格，也不是审核岗位" % (
                position, "、".join(quals))}


def final_director_models(c, dept):
    """该部门终审总监（部门总监）持有的模型身份。终审由部门总监做，
    所以质量审核人一旦与终审总监同模型，质量验收与最终授权就是同一个人。"""
    return resolve_position_models(c, dept, director_of(dept))


def check_eligibility(c, task_id, version, candidate_model_id, log=True,
                      dept=None, stage=None, position=None, task_dept=None):
    """Backend check: may this model independently review this
    deliverable version? Identity is the model id: a different employee
    number, alias or session does not help. Every check is logged.
    task_dept：任务所属部门（与 dept=审核人所在部门不同）。stage='quality'
    时加查：质量审核人不得与该任务部门的终审总监同模型（审计 C5②）。"""
    cand = parse_model_id(candidate_model_id)
    try:
        known = {m["model_id"] for m in catalog()}
    except Exception:
        known = set()
    result = {"eligible": False, "candidate": cand, "conflicts": [], "reason": "",
              "capability": None}
    if not candidate_model_id or candidate_model_id not in known:
        result["reason"] = "未知模型身份：%s 未在融合总机模型目录中" % (candidate_model_id or "（空）")
    else:
        matrix = conflict_matrix(c, task_id, version)
        bad = [r for r in (matrix.get(candidate_model_id) or []) if r in RECUSAL_ROLES]
        if bad:
            result["conflicts"] = [{"role": r, "label": ROLE_LABELS.get(r, r)} for r in bad]
            result["reason"] = "冲突：该模型以%s参与了本成果 %s，须回避" % (
                "、".join(ROLE_LABELS.get(r, r) for r in bad), version)
        elif stage == "quality" and task_dept:
            # 审计 C5②：质量审核人不得与终审总监同模型。终审总监是任务部门的总监。
            dmodels = final_director_models(c, task_dept)
            if candidate_model_id in dmodels:
                result["conflicts"] = [{"role": "final_director", "label": "终审总监"}]
                result["reason"] = "冲突：该模型与 %s 终审总监（%s）同模型，质量验收与最终授权将是同一个人，须回避" % (
                    task_dept, director_of(task_dept))
            elif dept and position:
                cap = check_capability(c, dept, stage, position, candidate_model_id)
                result["capability"] = cap
                if not cap["capable"]:
                    result["reason"] = "资格不足：%s" % cap["reason"]
                else:
                    result["eligible"] = True
                    result["reason"] = "合格：未参与本成果 %s 的制作/设计/修改；%s" % (
                        version, cap["reason"])
            else:
                result["eligible"] = True
                result["reason"] = "合格：未参与本成果 %s 的制作/设计/修改" % version
        elif dept and position:
            cap = check_capability(c, dept, stage, position, candidate_model_id)
            result["capability"] = cap
            if not cap["capable"]:
                result["reason"] = "资格不足：%s" % cap["reason"]
            else:
                result["eligible"] = True
                result["reason"] = "合格：未参与本成果 %s 的制作/设计/修改；%s" % (
                    version, cap["reason"])
        else:
            result["eligible"] = True
            result["reason"] = "合格：未参与本成果 %s 的制作/设计/修改" % version
    if log:
        try:
            c.execute("""INSERT INTO conflict_checks(task_id,version,candidate_model_id,eligible,reason)
                         VALUES (?,?,?,?,?)""",
                      (task_id, version, candidate_model_id or "", 1 if result["eligible"] else 0,
                       result["reason"][:500]))
        except Exception:
            pass
    return result


def _stage_candidates(dept, stage, assignee):
    """Mirror review.allowed_reviewers, but keep the department of each
    position (the quality stage draws from a DIFFERENT department)."""
    if stage == "dept":
        return [(dept, s) for s in supervisors_of(dept) if s != assignee]
    if stage == "quality":
        other = "quality" if dept != "quality" else "tech"
        return ([(other, s) for s in supervisors_of(other) if s != assignee]
                + [(other, director_of(other))])
    if stage == "final":
        return [(dept, director_of(dept))]
    return []


def reviewer_dept(dept, stage, reviewer_position):
    """Which department a reviewer position belongs to in this stage."""
    for dpt, pos in _stage_candidates(dept, stage, ""):
        if pos == reviewer_position:
            return dpt
    return None


def select_reviewer(c, task_id, version, dept, stage, assignee, important=False):
    """The switchboard picks the independent reviewer. Returns the chosen
    (position, model_id) or an honest missing-reviewer report: no
    qualified reviewer means the task is NOT passed, it is reported."""
    matrix = conflict_matrix(c, task_id, version)
    maker_families = {parse_model_id(m)["family"] for m, roles in matrix.items()
                      if m and any(r in RECUSAL_ROLES for r in roles)}
    eligible, checked = [], []
    for dpt, pos in _stage_candidates(dept, stage, assignee):
        for mid in resolve_position_models(c, dpt, pos):
            res = check_eligibility(c, task_id, version, mid,
                                    dept=dpt, stage=stage, position=pos,
                                    task_dept=dept)
            checked.append({"position": pos, "dept": dpt, "model_id": mid,
                            "eligible": res["eligible"], "reason": res["reason"]})
            if res["eligible"]:
                eligible.append({"position": pos, "dept": dpt, "model_id": mid,
                                 "family": res["candidate"]["family"]})
    if not eligible:
        detail = "；".join("%s（%s）：%s" % (x["position"], x["model_id"], x["reason"])
                           for x in checked) or "本阶段无候选审核岗位"
        return {"ok": False, "reviewer": None, "reviewer_model_id": None,
                "reason": "缺少合格审核人员：%s" % detail, "checked": checked,
                "missing": True, "substituted": False}
    first_conflicted = bool(checked) and not checked[0]["eligible"]
    if important:
        eligible.sort(key=lambda e: (e["family"] in maker_families, e["position"]))
    pick = eligible[0]
    return {"ok": True, "reviewer": pick["position"], "reviewer_model_id": pick["model_id"],
            "family": pick["family"], "substituted": first_conflicted,
            "reason": "总机自动选择：%s（%s），未参与本成果 %s" % (
                pick["position"], pick["model_id"], version),
            "checked": checked, "missing": False}


def latest_review_test(c, task_id, version):
    row = c.execute("SELECT * FROM review_tests WHERE task_id=? AND version=? ORDER BY id DESC LIMIT 1",
                    (task_id, version)).fetchone()
    return dict(row) if row else None


def find_valid_exception(c, task_id, version, category="X1"):
    """The unused, unexpired final-gate exception for
    (task_id, version, category), or None. Expiry is compared in UTC
    (SQLite 'now' is UTC; approved_at/expires_at are stored UTC)."""
    row = c.execute(
        "SELECT * FROM final_gate_exceptions WHERE task_id=? AND version=? AND category=? "
        "AND status='active' AND used=0 AND expires_at>datetime('now') "
        "ORDER BY id DESC LIMIT 1",
        (task_id, version, category)).fetchone()
    return dict(row) if row else None


def consume_exception(c, exc_id):
    """Mark an exception used (single use). Returns the rowcount
    (0 when the exception was already used — the caller must refuse)."""
    cur = c.execute("UPDATE final_gate_exceptions SET used=1, status='used' WHERE id=? AND used=0",
                    (exc_id,))
    return cur.rowcount


def pick_review_workflow(c, project_id, workflow_id=None):
    """Which n8n workflow runs the automated tests for this project.
    Explicit workflow_id wins; otherwise the single linked workflow is
    used; several linked workflows without an explicit choice is
    ambiguous and must be decided, not guessed."""
    if workflow_id:
        row = c.execute("SELECT workflow_id FROM n8n_links WHERE project_id=? AND workflow_id=?",
                        (project_id, workflow_id)).fetchone()
        if not row:
            return None, "工作流 %s 未关联本项目" % workflow_id
        return workflow_id, ""
    rows = c.execute("SELECT workflow_id FROM n8n_links WHERE project_id=? ORDER BY id",
                     (project_id,)).fetchall()
    if not rows:
        return None, "本项目未关联 n8n 测试工作流"
    if len(rows) > 1:
        return None, "本项目关联了 %d 个工作流，请指定 workflow_id" % len(rows)
    return rows[0]["workflow_id"], ""


def _parse_workflow_verdict(body):
    """Read the workflow's own verdict out of the webhook response body.
    The response may be a bare object, a one-item array, or an n8n-wrapped
    {"json": {...}} object. Returns (verdict, reason) with verdict in
    {"pass", "fail"} or (None, explanation) when no verdict can be read.
    A missing verdict is NOT a pass: the gate must not release on it."""
    raw = (body or "").strip()
    if not raw:
        return None, "工作流返回空结果"
    try:
        data = json.loads(raw)
    except Exception:
        return None, "工作流返回的不是 JSON"
    if isinstance(data, list):
        data = data[0] if data else {}
    if isinstance(data, dict) and isinstance(data.get("json"), dict):
        data = data["json"]
    if not isinstance(data, dict):
        return None, "工作流返回的 JSON 里没有结论对象"
    v = str(data.get("verdict") or data.get("result") or "").strip().lower()
    reason = str(data.get("reason") or data.get("detail") or "")[:300]
    if v in ("pass", "passed", "success", "ok"):
        return "pass", reason or "工作流结论：通过"
    if v in ("fail", "failed", "failure", "error"):
        return "fail", reason or "工作流结论：未通过"
    return None, "工作流返回了结果但无明确结论（verdict 缺失）"


def trigger_review_test(project_id, task_id, version, workflow_id, evidence=""):
    """Run the linked n8n test workflow (webhook trigger, ≤3 attempts).
    The latest submit evidence is sent along so the workflow can judge
    real input; the workflow's own verdict (pass/fail) decides the
    status: 'success' only when the workflow ran AND said pass,
    'failed' when it ran and said fail, 'error' when it could not be
    triggered or returned no readable verdict, 'denied' when the unified
    gate refused (budget/link/emergency stop). Returns a plain result
    dict; recording is the caller's job so no DB connection is held
    during network I/O. No key -> not_configured.
    统一门禁：本函数是审核测试的唯一 choke 点（手动端点与 dispatch
    n8n_test_execute 同走）。门禁先行：建执行行并拿幂等键，webhook 载荷
    带同一把 key，工作流内部门禁认同一把 key（duplicate 在途 → 继续），
    不建第二行、不双重执行。
    路线 05（F9）：每次触发的返回都带执行编号 run_no、触发时间
    triggered_at、被测证据 hash evidence_sha——同一份被测证据重跑两次，
    证据文本也不再字节相同，去重检查不再把“刚跑完的第二次测试”当重复
    提交拒掉。stamp 由系统生成（不是模型文本），不削弱去重检查对模型
    草稿的效力；run_no 为空串时表示门禁前就失败、尚无执行编号。"""
    from . import n8n_client
    _triggered_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _evidence_sha = hashlib.sha256((evidence or "").encode("utf-8")).hexdigest()[:12]
    _, key = n8n_client.config()
    if not key:
        return {"status": "not_configured", "run_no": "", "triggered_at": _triggered_at,
                "evidence_sha": _evidence_sha,
                "detail": "未配置 n8n API Key：请在 n8n 界面（设置 → n8n API）创建密钥后写入服务器后端 /root/one-os/.env（0600）"}
    try:
        client = n8n_client.Client()
    except n8n_client.N8nError as e:
        return {"status": "not_configured", "run_no": "", "triggered_at": _triggered_at,
                "evidence_sha": _evidence_sha, "detail": str(e)}
    try:
        wf = client.get_workflow(workflow_id)
    except n8n_client.N8nError as e:
        return {"status": "error", "run_no": "", "triggered_at": _triggered_at,
                "evidence_sha": _evidence_sha, "detail": "读取工作流失败：%s" % e}
    info = n8n_client.Client.webhook_info(wf)
    if not info:
        return {"status": "error", "run_no": "", "triggered_at": _triggered_at,
                "evidence_sha": _evidence_sha,
                "detail": "该工作流没有 Webhook 触发器，无法从 ONE-OS 直接执行（n8n 公共 API 2.8.4 没有直接运行接口）；请使用定时触发，或在 n8n 中为工作流添加 Webhook 节点"}
    # 统一门禁（先过门禁再触发）：risk='low'，0 token 预估，来源 review。
    # 注意：“审核测试判定”工作流本身是 webhook → 代码判定（结论在响应里，
    # 不回写 complete），不要用门禁模板重建它——重建会改 lastNode 响应，
    # 结论解析就读不到了。门禁模板的新 IF（action 判据）只影响经门禁模板
    # 建的工作流（走 auto_trigger/手动触发时）。
    from .db import db as _db
    from . import automation as _automation
    import uuid as _uuid
    _key = "review-" + _uuid.uuid4().hex[:12]
    with _db() as _c:
        _gate = _automation.gate_check(_c, project_id, workflow_id, _key,
                                       task_id=task_id, estimated_tokens=0,
                                       risk='low', source='review')
    if _gate["decision"] != "allow":
        return {"status": "denied", "attempts": 0, "http_status": None,
                "verdict": None, "run_no": _gate["run_no"],
                "triggered_at": _triggered_at, "evidence_sha": _evidence_sha,
                "detail": "审核测试被门禁拒绝：%s（执行 %s）" % (_gate["reason"], _gate["run_no"]),
                "response": ""}
    _run_no = _gate["run_no"]
    with _db() as _c:
        _c.execute("UPDATE n8n_runs SET status='running',updated=CURRENT_TIMESTAMP "
                   "WHERE run_no=? AND status='pending'", (_run_no,))
    def _finalize(status, detail):
        """同步收尾门禁行：审核测试是同步调用（结论在 webhook 响应里），
        工作流本身不回写 complete——调用方按结论收尾，不留 pending 行
        占住并发槽（否则同一工作流的后续门禁全被并发限制挡住）。
        门禁模板工作流已自行回写时不重复收尾（状态已终态）。
        收尾失败不掩盖结论本身（best-effort）。"""
        try:
            with _db() as _c2:
                _r = _automation.get_run(_c2, _run_no)
                if _r["status"] not in ("pending", "running"):
                    return
                if status in ("success", "failed"):
                    _automation.complete_run(_c2, _run_no, status, detail or "审核测试判定")
                else:
                    _c2.execute("UPDATE n8n_runs SET status='error',last_error=?,"
                                "updated=CURRENT_TIMESTAMP WHERE run_no=?",
                                ((detail or "")[:500], _run_no))
        except Exception:
            pass
    attempts, last_status, last_body, last_err = 0, None, "", ""
    for i in range(3):
        attempts += 1
        try:
            last_status, last_body = client.trigger_webhook(
                wf, {"project_id": project_id, "task_id": task_id, "version": version,
                     "kind": "review_test", "evidence": (evidence or "")[:2000],
                     "idempotency_key": _key})
            if 200 <= last_status < 300:
                break
            last_err = "webhook 返回 HTTP %s" % last_status
        except n8n_client.N8nError as e:
            last_err = str(e)
        if i < 2:
            time.sleep(1 * (2 ** i))
    ok = last_status is not None and 200 <= last_status < 300
    if not ok:
        _detail = "触发失败（已重试 3 次）：%s" % last_err
        _finalize("error", _detail)
        return {"status": "error", "attempts": attempts, "http_status": last_status,
                "verdict": None, "run_no": _run_no,
                "triggered_at": _triggered_at, "evidence_sha": _evidence_sha,
                "detail": _detail,
                "response": (last_body or "")[:2000]}
    verdict, vreason = _parse_workflow_verdict(last_body)
    if verdict == "pass":
        _detail = "工作流 %s 触发成功，结论：通过（%s）" % (
            wf.get("name") or workflow_id, vreason)
        _finalize("success", _detail)
        return {"status": "success", "attempts": attempts, "http_status": last_status,
                "verdict": "pass", "run_no": _run_no,
                "triggered_at": _triggered_at, "evidence_sha": _evidence_sha,
                "detail": _detail,
                "response": (last_body or "")[:2000]}
    if verdict == "fail":
        _detail = "工作流 %s 结论：未通过（%s）" % (
            wf.get("name") or workflow_id, vreason)
        _finalize("failed", _detail)
        return {"status": "failed", "attempts": attempts, "http_status": last_status,
                "verdict": "fail", "run_no": _run_no,
                "triggered_at": _triggered_at, "evidence_sha": _evidence_sha,
                "detail": _detail,
                "response": (last_body or "")[:2000]}
    _detail = "工作流 %s 触发成功但无明确结论，不得放行：%s" % (
        wf.get("name") or workflow_id, vreason)
    _finalize("error", _detail)
    return {"status": "error", "attempts": attempts, "http_status": last_status,
            "verdict": None, "run_no": _run_no,
            "triggered_at": _triggered_at, "evidence_sha": _evidence_sha,
            "detail": _detail,
            "response": (last_body or "")[:2000]}
