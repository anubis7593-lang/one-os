"""AI recruitment system (ONE-OS) — hiring needs, program screening,
targeted exams, low-risk trials, assignment, promotion, manager
assessment, replacement with structured handover, and cost control.

Design rules (from the 2026-12-01 spec, enforced in code, not labels):
- No paid exam is ever run by this module. Screening is program-only:
  it reads the relay catalog (plain model ids), the fused switchboard
  role map, and the calls ledger. An exam record is a small real task
  with program-checkable pass criteria; its result is recorded, never
  auto-run. A real paid exam can only be recorded if someone ran it
  elsewhere, and then its tokens count against the recruitment cap.
- The relay catalog has NO price / capability fields (verified:
  model_catalog.json has only fetched_at / count / models, 244 plain
  string ids). Price is therefore always reported "unknown" — never
  invented. Capability evidence is only: fused role labels, ledger
  work records, and id-parsed vendor/family.
- Image/video/audio single-purpose models are execution capability,
  NEVER managers. They are excluded from appointment pools by an
  id-based rule (MEDIA_MARKERS) and only appear as execution-tool
  candidates for the image/video supervisor posts.
- Recusal: an assessor may not assess their own work. Identity is the
  model id (same rule as conflict.py): assessor != candidate and
  assessor != the producer of the exam evidence. Every check is logged
  in recruit_checks.
- Cost control: recruitment spend is the sum of calls.jsonl entries
  with role='recruit' plus tokens recorded on exam/trial results.
  Default cap 100,000 tokens (10% of the 1,000,000 ONE-OS total).
  When the cap is hit the system stops: no new exam/trial result with
  tokens > 0 is accepted, and screening stays free (program-only).
- Pools live in recruit_pool, NOT in employees. Reason (verified from
  conflict.resolve_position_models): every non-suspended employees row
  for a position is returned as a holder of that position, so backup /
  candidate rows in employees would make review endpoints demand an
  explicit reviewer_model_id and would let select_reviewer auto-pick
  unvetted candidates as reviewers. A pool entry becomes an employees
  row only through assign_from_need, after an exam/trial pass.
"""
import json, os, time
from pathlib import Path
from . import conflict
from . import db
from . import gateway
from .workflow import DEPTS

# ---- cost control ----
# V67: no independent recruit budget. The old RECRUIT_CAP_DEFAULT =
# 100,000 (10% of the obsolete 1,000,000 ONE-OS total) was an
# unauthorized hard-coded sub-budget: ensure_recruit_allowed() is
# called before an exam/trial result is recorded, so a recruit spend
# over 100,000 would have blocked #16 exam/trial recording while the
# central budget still had room. The cap now defers to the central
# budget file (read via db.read_global_budget): with no explicit
# operator setting, the recruit cap IS the central total budget
# (16,000,000); the fused reserve + the run gate are the only
# enforcement. An explicit cap_tokens setting (set via
# /api/recruit/cap) is still honoured as an operator choice.

# ---- interim director appointments (2026-12-01 spec, NOT permanent) ----
INTERIM_DIRECTORS = {
    ("strategy", "战略总监"): "google/gemini-4-argon",
    ("tech", "技术总监"): "anthropic/claude-opus-5-5",
    ("creative", "制作总监"): "openai/gpt-6.2-sol",
    ("quality", "质量总监"): "deepseek/deepseek-v4-pro",
    ("risk", "风控总监"): "xai/grok-4.7",
    ("ops", "运营总监"): "anthropic/claude-sonnet-5",
}
INTERIM_BASIS = "2026-12-01 暂定任命（interim）：能力未经验证，非永久任命；凭真实工作成绩定岗"

# ---- planned posts (mind-map posts missing from the org; NOT people) ----
# Stored in planned_posts; filled only by the recruitment system.
PLANNED_POSTS = [
    ("strategy", "需求分析", "需求理解、验收标准制定", "无专用工具（人工记录）"),
    ("strategy", "项目计划", "排期、任务拆解", "无专用工具（人工记录）"),
    ("strategy", "资源协调", "跨部门资源协调", "无专用工具（人工记录）"),
    ("risk", "合规审核", "合规判断、规则审查", "无专用工具（人工记录）"),
    ("risk", "权限审计", "权限审查、审计记录", "无专用工具（人工记录）"),
    ("creative", "素材管理", "素材整理、归档", "无专用工具（人工记录）"),
    ("quality", "兼容性测试", "多环境兼容测试", "浏览器/设备测试（待接入）"),
    ("quality", "验收交付", "验收标准、交付检查", "无专用工具（人工记录）"),
]

# ---- per-post required capability labels (subsets of conflict.ROLE_CAP
# values). These are REQUIREMENTS, not measured capability: the screening
# basis records exactly which labels matched, so a weak proxy is visible.
POST_CAPABILITY = {
    "战略总监": ["战略指挥", "财务", "审核"],
    "产品主管": ["产品", "审核"],
    "市场研究主管": ["财务", "审核"],
    "商业分析主管": ["财务", "审核"],
    "技术总监": ["技术指挥", "安全"],
    "架构主管": ["技术指挥", "安全"],
    "前端主管": ["制作", "视觉"],
    "后端主管": ["制作", "技术指挥"],
    "数据库主管": ["测试", "财务"],
    "运维主管": ["运营", "测试"],
    "制作总监": ["制作", "产品", "视觉"],
    "UI设计主管": ["视觉", "产品"],
    "图片主管": ["视觉", "图像描述"],
    "视频主管": ["视觉", "制作"],
    "文案主管": ["产品", "制作"],
    "质量总监": ["测试", "独立审核", "最终裁决"],
    "代码审核主管": ["审核", "独立审核", "测试"],
    "功能测试主管": ["测试"],
    "性能测试主管": ["测试"],
    "视觉验收主管": ["视觉", "图像描述", "审核"],
    "风控总监": ["最终裁决", "安全", "审核"],
    "安全主管": ["安全", "技术指挥"],
    "隐私主管": ["安全", "审核"],
    "业务风险主管": ["财务", "审核", "最终裁决"],
    "运营总监": ["运营", "产品"],
    "电商主管": ["运营", "产品"],
    "短视频主管": ["运营", "制作"],
    "数据主管": ["财务", "测试"],
    "客服主管": ["运营", "审核"],
    # 路线 03（审计 §6.4）：自动化主管随 E030 迁入技术部，改名自动化开发主管；
    # 工作内容不变，要求标签不变。广告投放主管（新增岗，§7.2）：授权后广告执行，
    # 要求标签取最接近的同部门岗位（电商主管：运营 + 产品），待招聘时再验证。
    "自动化开发主管": ["运营", "制作"],
    "广告投放主管": ["运营", "产品"],
    "需求分析": ["产品", "审核"],
    "项目计划": ["产品", "运营"],
    "资源协调": ["运营"],
    "合规审核": ["审核", "安全"],
    "权限审计": ["安全", "审核"],
    "素材管理": ["视觉", "产品"],
    "兼容性测试": ["测试"],
    "验收交付": ["审核", "独立审核"],
}

# ---- media / non-execution exclusion rule (id-based, conservative) ----
# Any model whose id carries one of these markers is single-purpose
# media/audio/tooling: it may execute that media work, it may never be
# appointed a manager (director or supervisor). The rule is coarse by
# design — a general model with an unmarked id is NOT proven capable;
# only an exam proves capability. Boundary cases, decided explicitly:
# - 'vision' (c4ai-aya-vision-32b): excluded — vision-specialized.
# - glm-4.5v/4.6v/5v (trailing 'v'): NOT excluded — one letter does not
#   prove image specialization; vision-capable general models stay
#   eligible for screening, capability still unverified until an exam.
# - openai/gpt-5.3-codex: excluded — Codex is an execution tool, not a
#  任命对象 (called via /api/codex/run, never appointed).
MEDIA_MARKERS = ("image", "video", "veo", "kling", "seedream", "seedance",
                 "wan", "imagine", "happyhorse", "banana", "vision",
                 "tts", "audio", "whisper", "transcribe", "speech",
                 "realtime", "live", "embed", "rerank", "moderation",
                 "ocr", "mock")
EXECUTION_TOOL_POSTS = {"图片主管", "视频主管"}  # media tools listed here only


def media_exclusion_reason(model_id):
    """'' when the model may be screened for a management post, else why not."""
    mid = (model_id or "").lower()
    if mid == "openai/gpt-5.3-codex":
        return "Codex 是执行工具（经 /api/codex/run 调用），不是任命对象"
    for m in MEDIA_MARKERS:
        if m in mid:
            return "专项模型（目录ID含 %s）：仅限执行，不任管理" % m
    return ""


def catalog_path():
    p = os.getenv("ONE_MODEL_CATALOG")
    if p:
        return Path(p)
    return Path(gateway._FUSED_DIR) / "model_catalog.json"


def load_catalog():
    """Relay catalog: {'fetched_at','count','models':[244 plain ids]}.
    Returns None when the file is absent — callers must say so honestly,
    never invent a catalog."""
    try:
        d = json.loads(catalog_path().read_text(encoding="utf-8"))
        models = d.get("models") or []
        if not isinstance(models, list):
            return None
        return {"fetched_at": d.get("fetched_at"), "count": d.get("count", len(models)),
                "models": [str(m) for m in models]}
    except Exception:
        return None


def calls_path():
    p = os.getenv("ONE_CALLS_FILE")
    if p:
        return Path(p)
    return Path(gateway._FUSED_DIR) / "calls.jsonl"


def work_records():
    """calls.jsonl aggregated per model: {model: {calls, prompt, completion,
    total, roles}}. Only the 3 models with real calls have records."""
    out = {}
    try:
        lines = calls_path().read_text(encoding="utf-8").splitlines()
    except Exception:
        return out
    for ln in lines:
        try:
            e = json.loads(ln)
        except Exception:
            continue
        if not isinstance(e, dict):
            continue
        m = str(e.get("model") or "")
        if not m:
            continue
        r = out.setdefault(m, {"calls": 0, "prompt": 0, "completion": 0,
                               "total": 0, "roles": set()})
        pt = e.get("prompt_tokens"); ct = e.get("completion_tokens")
        pt = pt if type(pt) is int else 0; ct = ct if type(ct) is int else 0
        r["calls"] += 1; r["prompt"] += pt; r["completion"] += ct
        r["total"] += pt + ct
        if e.get("role"):
            r["roles"].add(str(e["role"]))
    for r in out.values():
        r["roles"] = sorted(r["roles"])
    return out


def role_map():
    """Fused switchboard role map, reversed: model_id -> [roles].
    Empty when the fused code cannot be read (never invented)."""
    try:
        fused = gateway._load_fused()
        out = {}
        for role, mid in (fused.MODELS or {}).items():
            out.setdefault(mid, []).append(role)
        return out
    except Exception:
        return {}


def role_labels(model_id, roles=None):
    """Chinese capability labels for a model from its fused roles."""
    if roles is None:
        roles = role_map().get(model_id, [])
    return sorted({conflict.ROLE_CAP.get(r, r) for r in roles})


def all_posts():
    """[(dept, position)] for the 30 existing posts, in org order."""
    out = []
    for dept, (director, subs) in DEPTS.items():
        out.append((dept, director))
        for s in subs:
            out.append((dept, s))
    return out


def primary_model(c, dept, position):
    r = c.execute("SELECT model_id FROM employees WHERE dept=? AND position=? "
                  "AND state='primary' AND model_id!='' ORDER BY id LIMIT 1",
                  (dept, position)).fetchone()
    return r["model_id"] if r else ""


def get_required_labels(c, position):
    """岗位要求标签读 post_profiles（路线 04 阶段四，B6：招聘筛选读表
    不读代码）。表或行缺失时回退到硬编码 POST_CAPABILITY（旧库未迁移
    时仍可筛选；规划岗无 post_no，也走回退）。"""
    try:
        r = c.execute("SELECT required_labels FROM post_profiles WHERE post_no="
                      "(SELECT post_no FROM posts WHERE position=? LIMIT 1)",
                      (position,)).fetchone()
        if r and r["required_labels"]:
            labels = json.loads(r["required_labels"])
            if isinstance(labels, list):
                return [x for x in labels if isinstance(x, str)]
    except Exception:
        pass
    return list(POST_CAPABILITY.get(position, []))


def classify_capability(matched_labels, work_rec, e04_score):
    """能力三分类（用户 2026-12-02 决定）：已验证能力 / 供应商声明能力 /
    待考核能力，三类分开列，绝不并成一个分数。
    已验证：E04 评分（真实工作证据）或真实工作记录；
    供应商声明：融合角色目录匹配的标签（目录声称，未经考试/工作验证）；
    待考核：无已验证证据时，整项能力待考试验证。
    work_rec：work_records() 的一条（calls/total/roles），或 None。"""
    verified = []
    if e04_score is not None:
        verified.append("E04 能力分 %.1f（真实工作证据）" % e04_score)
    if work_rec:
        verified.append("真实工作记录：%d 次调用，%d token" % (
            work_rec["calls"], work_rec["total"]))
    vendor_declared = (["融合角色匹配：%s" % "、".join(matched_labels)]
                       if matched_labels else [])
    pending = [] if verified else ["能力待考试验证"]
    return {"verified": verified, "vendor_declared": vendor_declared,
            "pending": pending}


def screen_for_post(c, dept, position, limit=10, diverse=True):
    """Program-only screening of the full relay catalog for one post.
    No model call, no price (the catalog has none). Returns
    {'catalog': {...}|None, 'shortlist': [...], 'execution_tools': [...],
     'excluded': n, 'price_note': str}. Rank: role-label matches, then
    work record, then E04 capability score, then model id (deterministic).
    E04 scores come from evolution_scores (real ledger / review / delivery
    evidence only); a model with no score stays unscored — never invented.
    With diverse=True the zero-evidence tail is filled round-robin by vendor,
    so the shortlist is a genuine cross-catalog view (Kimi, GLM, Doubao, ...)
    instead of the alphabetically-first vendors only. Pools seed with
    diverse=False (evidence-first standing backups)."""
    cat = load_catalog()
    roles = role_map()
    work = work_records()
    required = get_required_labels(c, position)
    # E04 评分（同一部门同一岗位）：model_id -> (score, basis)。
    e04 = {}
    try:
        for r in c.execute("SELECT model_id,score,basis FROM evolution_scores "
                           "WHERE dept=? AND position=?", (dept, position)):
            e04[r["model_id"]] = (r["score"], r["basis"])
    except Exception:
        e04 = {}
    price_note = "价格未知（中转目录无价格字段）"
    if cat is None:
        return {"catalog": None, "shortlist": [], "execution_tools": [],
                "excluded": 0, "price_note": price_note,
                "detail": "未读取到中转模型目录（%s 不存在），无法筛选" % catalog_path()}
    primary = primary_model(c, dept, position)
    ranked, tools, excluded = [], [], 0
    for mid in cat["models"]:
        reason = media_exclusion_reason(mid)
        if reason:
            excluded += 1
            if position in EXECUTION_TOOL_POSTS and any(
                    k in mid.lower() for k in ("image", "video", "veo", "kling",
                                               "seedream", "seedance", "wan",
                                               "imagine", "happyhorse", "banana")):
                tools.append({"model_id": mid,
                              "basis": "图像/视频专项执行（目录ID），仅限执行、不任管理；%s" % price_note})
            continue
        labels = role_labels(mid, roles.get(mid, []))
        matched = [l for l in required if l in labels]
        rec = work.get(mid)
        parts = []
        if matched:
            parts.append("融合角色匹配：%s（%d 项）" % ("、".join(matched), len(matched)))
        else:
            parts.append("无融合角色匹配")
        if rec:
            parts.append("工作记录：%d 次调用，%d token（%s）" % (
                rec["calls"], rec["total"], "、".join(rec["roles"])))
        else:
            parts.append("无工作记录")
        e04s, e04b = e04.get(mid, (None, ""))
        if e04s is not None:
            parts.append("E04 能力分 %.1f（%s）" % (e04s, e04b))
        else:
            parts.append("能力待考试验证")
        ranked.append({
            "model_id": mid, "vendor": conflict.parse_model_id(mid)["vendor"],
            "family": conflict.parse_model_id(mid)["family"],
            # score 仅作内部排序键，不对外呈现为“能力分”：三类能力
            # 见 capability_classes，分开列，绝不并成一个分数。
            "score": 10 * len(matched) + (2 if rec else 0),
            "matched_labels": matched, "labels": labels,
            "has_work_record": bool(rec),
            "work_calls": rec["calls"] if rec else 0,
            "work_tokens": rec["total"] if rec else 0,
            "basis": "；".join(parts) + "；" + price_note,
            "capability_classes": classify_capability(matched, rec, e04s),
            "price_note": price_note,
            "is_primary": mid == primary,
            "e04_score": e04s,
            "e04_basis": e04b or "能力待考试验证（无 E04 评分）",
        })
    # 排序：标签分 → E04 分（无分者垫底）→ 模型号。
    ranked.sort(key=lambda x: (-x["score"],
                               -(x["e04_score"] if x["e04_score"] is not None else -1),
                               x["model_id"]))
    scored = [r for r in ranked if r["score"] > 0 and not r["is_primary"]]
    short = scored[:limit]
    if diverse and len(short) < limit:
        # Zero-evidence tail: round-robin by vendor so every vendor's
        # models get a chance instead of only the alphabetically-first.
        rest = [r for r in ranked if r["score"] == 0 and not r["is_primary"]]
        by_vendor = {}
        for r in rest:
            by_vendor.setdefault(r["vendor"], []).append(r)
        order = list(by_vendor.keys())
        i = 0
        while len(short) < limit and any(by_vendor.values()):
            v = order[i % len(order)]
            if by_vendor[v]:
                short.append(by_vendor[v].pop(0))
            i += 1
    else:
        short = [r for r in ranked if not r["is_primary"]][:limit]
    # One best model per vendor: the compact proof that the screening
    # evaluated the whole catalog, not just the known brands.
    vendor_sample = []
    seen_vendors = set()
    for r in ranked:
        if r["is_primary"] or r["vendor"] in seen_vendors:
            continue
        seen_vendors.add(r["vendor"])
        vendor_sample.append({"vendor": r["vendor"], "model_id": r["model_id"],
                              "score": r["score"], "basis": r["basis"]})
    return {"catalog": {"fetched_at": cat["fetched_at"], "count": cat["count"],
                        "models_total": len(cat["models"])},
            "shortlist": short, "execution_tools": tools[:3],
            "excluded": excluded, "price_note": price_note,
            "required_labels": required,
            "ranked_total": len(ranked),
            "shortlist_vendors": sorted({r["vendor"] for r in short}),
            "vendor_sample": vendor_sample,
            "detail": "程序筛选：目录 %d 个模型，排除专项/工具模型 %d 个，"
                      "主力 %s 不在候选内" % (len(cat["models"]), excluded, primary or "（空）")}


# ---- budget / cost control ----
def get_cap(c):
    """V67: the recruit cap defers to the central budget. An explicit
    cap_tokens setting (operator-set via /api/recruit/cap) is honoured;
    with no setting, the cap IS the central total budget, so
    recruitment can never be stopped by its own sub-budget while the
    central budget remains. Returns None only when the central budget
    file cannot be read (then the fused gate, not this cap, is the
    backstop — see ensure_recruit_allowed)."""
    r = c.execute("SELECT value FROM recruit_settings WHERE key='cap_tokens'").fetchone()
    if r:
        try:
            return int(r["value"])
        except Exception:
            pass
    try:
        gb = db.read_global_budget()
        if not gb.get("error"):
            return int(gb["total"])
    except Exception:
        pass
    return None


def set_cap(c, n):
    if not isinstance(n, int) or n <= 0:
        raise ValueError("招聘预算上限必须是正整数 token")
    c.execute("INSERT INTO recruit_settings(key,value) VALUES ('cap_tokens',?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(n),))


def recruit_spend():
    """Tokens spent on recruitment: calls.jsonl role='recruit' entries.
    The ledger is authoritative; exam/trial rows record the same tokens
    for traceability, they are not added twice."""
    total = 0
    try:
        lines = calls_path().read_text(encoding="utf-8").splitlines()
    except Exception:
        return 0
    for ln in lines:
        try:
            e = json.loads(ln)
        except Exception:
            continue
        if isinstance(e, dict) and e.get("role") == "recruit":
            pt = e.get("prompt_tokens"); ct = e.get("completion_tokens")
            total += (pt if type(pt) is int else 0) + (ct if type(ct) is int else 0)
    return total


def budget_status(c):
    cap = get_cap(c)
    used = recruit_spend()
    try:
        gb = db.read_global_budget()
        total = int(gb["total"]) if not gb.get("error") else 0
    except Exception:
        total = 0
    if cap is None:
        return {"cap_tokens": None, "used_tokens": used,
                "remaining_tokens": None,
                "total_budget": total,
                "cap_share": "—",
                "stopped": False,
                "detail": "招聘上限服从中央预算（中央预算文件不可读，"
                          "本次不设独立上限；已用 %d）" % used}
    return {"cap_tokens": cap, "used_tokens": used,
            "remaining_tokens": max(0, cap - used),
            "total_budget": total,
            "cap_share": "%d%%" % round(100 * cap / total) if total else "—",
            "stopped": used >= cap,
            "detail": "招聘上限 %d token（中央总预算 %d 的 %s），已用 %d，剩余 %d%s"
                      % (cap, total, "%d%%" % round(100 * cap / total) if total else "—",
                         used, max(0, cap - used),
                         "；已达上限，招聘考试/试用已停止" if used >= cap else "")}


def ensure_recruit_allowed(c, extra_tokens=0):
    st = budget_status(c)
    # V67: no central budget readable (cap None) — allow; the fused
    # reserve refuses calls when the budget file is missing/corrupt,
    # so this never silently bypasses the real gate.
    if st["cap_tokens"] is None:
        return st
    if st["stopped"]:
        raise ValueError("招聘预算已达上限（%d token），招聘考试/试用已停止" % st["cap_tokens"])
    if extra_tokens and st["used_tokens"] + extra_tokens > st["cap_tokens"]:
        raise ValueError("本次 %d token 将超出招聘上限（剩余 %d token）"
                         % (extra_tokens, st["remaining_tokens"]))
    return st


# ---- interim appointments (phase 1A) ----
def apply_interim_directors(c, roles):
    """Apply the 6 interim director appointments IN PLACE (keep employee
    numbers, dept, position, state=primary). roles = fused MODELS dict
    (role -> model id). alias = first fused role of the new model
    (sorted), qualifications = that model's fused role labels.
    Appends the change to appointment_json['history']; writes an event
    row on the archive project (id 2). Returns the change list."""
    by_model = {}
    for role, mid in (roles or {}).items():
        by_model.setdefault(mid, []).append(role)
    changes = []
    for (dept, position), mid in INTERIM_DIRECTORS.items():
        row = c.execute("SELECT * FROM employees WHERE dept=? AND position=? "
                        "AND state='primary' ORDER BY id LIMIT 1",
                        (dept, position)).fetchone()
        if not row:
            raise ValueError("找不到在任总监行：%s %s" % (dept, position))
        old = row["model_id"]
        if old == mid:
            changes.append({"dept": dept, "position": position, "employee_no": row["employee_no"],
                            "from": old, "to": mid, "changed": False})
            continue
        rroles = sorted(by_model.get(mid, []))
        alias = rroles[0] if rroles else ""
        quals = sorted({conflict.ROLE_CAP.get(r, r) for r in rroles})
        p = conflict.parse_model_id(mid)
        try:
            appt = json.loads(row["appointment_json"] or "{}")
        except Exception:
            appt = {}
        hist = appt.get("history") or []
        hist.append({"date": time.strftime("%Y-%m-%d"), "from_model": old,
                     "to_model": mid, "basis": INTERIM_BASIS, "interim": True})
        appt.update({"dept": dept, "position": position, "state": "primary",
                     "since": time.strftime("%Y-%m-%d"),
                     "basis": INTERIM_BASIS, "interim": True, "history": hist})
        c.execute("""UPDATE employees SET model=?,model_id=?,vendor=?,family=?,
                     version=?,alias=?,qualifications_json=?,appointment_json=?,
                     reports_to='switchboard' WHERE id=?""",
                  (mid, mid, p["vendor"], p["family"], p["version"], alias,
                   json.dumps(quals, ensure_ascii=False),
                   json.dumps(appt, ensure_ascii=False), row["id"]))
        _reseed_post_pool(c, dept, position)
        changes.append({"dept": dept, "position": position, "employee_no": row["employee_no"],
                        "from": old, "to": mid, "changed": True,
                        "alias": alias, "qualifications": quals})
    c.execute("INSERT INTO events(project_id,body) VALUES (2,?)",
              ("暂定任命 6 位总监（2026-12-01，非永久，能力待验证）："
               + "、".join("%s→%s" % (ch["position"], ch["to"])
                           for ch in changes if ch["changed"]),))
    return changes


def _reseed_post_pool(c, dept, position):
    """Re-screen one post's pool after its primary changes, so the new
    primary is never its own backup/candidate. Progressed rows (exam /
    trial / assigned) for OTHER models are kept; 'screened' rows are
    replaced by a fresh screening."""
    c.execute("DELETE FROM recruit_pool WHERE dept=? AND position=? AND "
              "(status='screened' OR model_id=?)",
              (dept, position, primary_model(c, dept, position)))
    res = screen_for_post(c, dept, position, limit=3)
    for i, cand in enumerate(res["shortlist"]):
        c.execute("INSERT OR IGNORE INTO recruit_pool(dept,position,model_id,vendor,"
                  "family,kind,basis,capability_json,source,status,reports_to) "
                  "VALUES (?,?,?,?,?,?,?,?,?,'screened',?)",
                  (dept, position, cand["model_id"], cand["vendor"], cand["family"],
                   "backup" if i == 0 else "candidate", cand["basis"],
                   json.dumps(cand["capability_classes"], ensure_ascii=False),
                   "role_map+work_record" if cand["matched_labels"] or cand["has_work_record"]
                   else "catalog", _pool_reports_to(dept, position)))


def model_posts_map(c):
    """model_id -> [positions] after the appointment change."""
    out = {}
    for r in c.execute("SELECT model_id,position FROM employees "
                       "WHERE state='primary' AND model_id!='' ORDER BY id"):
        out.setdefault(r["model_id"], []).append(r["position"])
    return out


# ---- reporting lines (phase 2A) + planned posts (phase 2C) ----
def seed_reporting_lines(c):
    """reports_to, set only where empty (never overwrites a manual value):
    directors -> 'switchboard'; supervisors -> their dept director's
    position name. The boss (Watanabe) is NOT an employee row; he is the
    root node of the hierarchy endpoint, above the switchboard."""
    for dept, (director, subs) in DEPTS.items():
        c.execute("UPDATE employees SET reports_to='switchboard' WHERE dept=? "
                  "AND position=? AND (reports_to IS NULL OR reports_to='')",
                  (dept, director))
        for s in subs:
            c.execute("UPDATE employees SET reports_to=? WHERE dept=? AND position=? "
                      "AND (reports_to IS NULL OR reports_to='')",
                      (director, dept, s))


def seed_planned_posts(c):
    for dept, pos, cap, tool in PLANNED_POSTS:
        c.execute("INSERT OR IGNORE INTO planned_posts(dept,position,required_capability,"
                  "tool_capability,status) VALUES (?,?,?,?, 'planned')",
                  (dept, pos, cap, tool))


def seed_pools(c):
    """Initial backup/candidate pools for the 30 posts, from program
    screening only (catalog + role map + ledger). 1 backup + up to 2
    candidates per post, each with a stated basis. Idempotent: existing
    pool rows (including rejected ones) are never overwritten."""
    seeded = 0
    for dept, position in all_posts():
        # Pools are evidence-first standing backups (diverse=False): the
        # top-3 by score, i.e. the models with role labels / work records.
        res = screen_for_post(c, dept, position, limit=3, diverse=False)
        if not res["shortlist"]:
            continue
        # Keep the initial shape (1 backup + up to 2 candidates): never
        # grow a post's pool past 3 rows on boot seeding.
        total = c.execute("SELECT COUNT(*) FROM recruit_pool WHERE dept=? AND position=?",
                          (dept, position)).fetchone()[0]
        have_backup = bool(c.execute("SELECT 1 FROM recruit_pool WHERE dept=? AND position=? "
                                     "AND kind='backup'", (dept, position)).fetchone())
        for cand in res["shortlist"]:
            if total >= 3:
                break
            kind = "backup" if not have_backup else "candidate"
            cur = c.execute("INSERT OR IGNORE INTO recruit_pool(dept,position,model_id,"
                            "vendor,family,kind,basis,capability_json,source,status,reports_to) "
                            "VALUES (?,?,?,?,?,?,?,?,?,'screened',?)",
                            (dept, position, cand["model_id"], cand["vendor"],
                             cand["family"], kind, cand["basis"],
                             json.dumps(cand["capability_classes"], ensure_ascii=False),
                             "role_map+work_record" if cand["matched_labels"] or cand["has_work_record"]
                             else "catalog",
                             _pool_reports_to(dept, position)))
            if cur.rowcount:
                seeded += cur.rowcount
                total += 1
                have_backup = True
    return seeded


def _pool_reports_to(dept, position):
    """A pool row reports to its post's supervisor line: a director post's
    pool reports to the switchboard; a supervisor post's pool reports to
    its department director."""
    director = DEPTS[dept][0]
    return "switchboard" if position == director else director


def seed_recruit_data(c):
    """Called from db.init() (best-effort, never breaks boot)."""
    seed_reporting_lines(c)
    seed_planned_posts(c)
    seed_pools(c)


# ---- hiring needs ----
NEED_REASONS = {"new_post": "新增岗位", "capability_shortfall": "能力不足",
                "replacement": "替换"}
NEED_STATUSES = {"open", "screening", "exam", "trial", "assigned", "closed", "cancelled"}


def valid_need_position(c, dept, position):
    if dept not in DEPTS:
        return False
    posts = [DEPTS[dept][0]] + list(DEPTS[dept][1])
    if position in posts:
        return True
    r = c.execute("SELECT 1 FROM planned_posts WHERE dept=? AND position=?",
                  (dept, position)).fetchone()
    if r:
        return True
    # 路线 03：岗位登记表里的岗（含待招的广告投放主管）也可立招聘需求。
    try:
        r = c.execute("SELECT 1 FROM posts WHERE dept=? AND position=?",
                      (dept, position)).fetchone()
    except Exception:
        return False
    return bool(r)


def file_need(c, dept, position, reason, required_capability, tool_capability,
              filed_by_role="", filed_by_model_id=""):
    if reason not in NEED_REASONS:
        raise ValueError("招聘原因不存在：%s" % reason)
    if not valid_need_position(c, dept, position):
        raise ValueError("岗位不存在：%s %s（须是现有岗位或待招规划岗）" % (dept, position))
    if not (required_capability or "").strip():
        raise ValueError("必须写明所需能力")
    cur = c.execute("""INSERT INTO recruit_needs(dept,position,reason,required_capability,
                     tool_capability,filed_by_role,filed_by_model_id,status)
                     VALUES (?,?,?,?,?,?,?,'open')""",
                    (dept, position, reason, required_capability,
                     tool_capability or "", filed_by_role or "",
                     filed_by_model_id or ""))
    return cur.lastrowid


def run_screening(c, need_id):
    """Program screening for a need. Writes recruit_screenings (replaces
    the need's previous screening rows) and returns the result. Free:
    no model call, no budget involved."""
    need = c.execute("SELECT * FROM recruit_needs WHERE id=?", (need_id,)).fetchone()
    if not need:
        raise ValueError("招聘需求不存在")
    if need["status"] in ("assigned", "closed", "cancelled"):
        raise ValueError("该需求已结束（%s），不能再筛选" % need["status"])
    res = screen_for_post(c, need["dept"], need["position"], limit=10)
    if res["catalog"] is None:
        raise ValueError(res["detail"])
    c.execute("DELETE FROM recruit_screenings WHERE need_id=?", (need_id,))
    for i, cand in enumerate(res["shortlist"]):
        c.execute("""INSERT INTO recruit_screenings(need_id,model_id,vendor,family,rank,
                     score,basis,capability_json,price_note) VALUES (?,?,?,?,?,?,?,?,?)""",
                  (need_id, cand["model_id"], cand["vendor"], cand["family"], i + 1,
                   cand["score"], cand["basis"],
                   json.dumps(cand["capability_classes"], ensure_ascii=False),
                   cand["price_note"]))
    c.execute("UPDATE recruit_needs SET status='screening' WHERE id=? AND status='open'",
              (need_id,))
    res["need_id"] = need_id
    return res


# ---- exams & trials (records only; nothing here calls a model) ----
def create_exam(c, need_id, candidate_model_id, task_desc, pass_criteria,
                assessor_model_id="", simulated=True):
    need = c.execute("SELECT * FROM recruit_needs WHERE id=?", (need_id,)).fetchone()
    if not need:
        raise ValueError("招聘需求不存在")
    if need["status"] in ("assigned", "closed", "cancelled"):
        raise ValueError("该需求已结束，不能再考试")
    screened = c.execute("SELECT 1 FROM recruit_screenings WHERE need_id=? AND model_id=?",
                         (need_id, candidate_model_id)).fetchone()
    pooled = c.execute("SELECT 1 FROM recruit_pool WHERE dept=? AND position=? AND model_id=?",
                       (need["dept"], need["position"], candidate_model_id)).fetchone()
    if not screened and not pooled:
        raise ValueError("该模型未经本岗位筛选/人才池，不得直接考试（先筛选）")
    if media_exclusion_reason(candidate_model_id):
        raise ValueError("该模型不得任管理岗：" + media_exclusion_reason(candidate_model_id))
    if not (task_desc or "").strip() or not (pass_criteria or "").strip():
        raise ValueError("考试必须写明任务描述与程序可判的通过标准")
    cur = c.execute("""INSERT INTO recruit_exams(need_id,candidate_model_id,task_desc,
                     pass_criteria,result,simulated,assessor_model_id)
                     VALUES (?,?,?,?,'pending',?,?)""",
                    (need_id, candidate_model_id, task_desc, pass_criteria,
                     1 if simulated else 0, assessor_model_id or ""))
    c.execute("UPDATE recruit_needs SET status='exam' WHERE id=? AND status IN ('open','screening')",
              (need_id,))
    return cur.lastrowid


def check_assessor(c, kind, ref_id, candidate_model_id, assessor_model_id,
                   producer_model_id="", log=True):
    """Recusal for recruitment assessment. Identity is the model id:
    the assessor must not be the candidate, nor the producer of the
    evidence being assessed, under any alias/number/post. Logged."""
    cand = conflict.parse_model_id(candidate_model_id)
    known = set()
    try:
        known = {m["model_id"] for m in conflict.catalog()}
    except Exception:
        pass
    cat = load_catalog()
    if cat:
        known |= set(cat["models"])
    result = {"eligible": False, "reason": ""}
    if not assessor_model_id:
        result["reason"] = "未指定考核人模型身份"
    elif assessor_model_id not in known:
        result["reason"] = "未知模型身份：%s 未在模型目录中" % assessor_model_id
    elif assessor_model_id == candidate_model_id:
        result["reason"] = "回避：考核人 %s 就是应聘模型本人，不得自评" % assessor_model_id
    elif producer_model_id and assessor_model_id == producer_model_id:
        result["reason"] = "回避：考核人 %s 制作了本次考试证据，不得自评" % assessor_model_id
    else:
        result["eligible"] = True
        result["reason"] = "合格：考核人与应聘模型、证据制作人均不是同一模型身份"
    if log:
        try:
            c.execute("""INSERT INTO recruit_checks(kind,ref_id,candidate_model_id,
                         assessor_model_id,eligible,reason) VALUES (?,?,?,?,?,?)""",
                      (kind, ref_id, candidate_model_id or "",
                       assessor_model_id or "", 1 if result["eligible"] else 0,
                       result["reason"][:500]))
        except Exception:
            pass
    return result


def record_exam_result(c, exam_id, result, evidence, assessor_model_id,
                       producer_model_id="", tokens_used=0):
    """Record an exam outcome. Simulated (program) results cost 0 tokens.
    A real paid exam result must report its tokens; the recruitment cap
    is enforced before accepting them."""
    if result not in ("pass", "fail"):
        raise ValueError("考试结果只能是 pass 或 fail")
    ex = c.execute("SELECT * FROM recruit_exams WHERE id=?", (exam_id,)).fetchone()
    if not ex:
        raise ValueError("考试不存在")
    if ex["result"] != "pending":
        raise ValueError("该考试已出结果（%s），不得重复记录" % ex["result"])
    if not (evidence or "").strip():
        raise ValueError("必须填写考试证据")
    chk = check_assessor(c, "exam", exam_id, ex["candidate_model_id"],
                         assessor_model_id, producer_model_id)
    if not chk["eligible"]:
        raise ValueError("考核回避：" + chk["reason"])
    tokens_used = int(tokens_used or 0)
    if tokens_used < 0:
        raise ValueError("token 数不能为负")
    if tokens_used:
        if ex["simulated"]:
            raise ValueError("模拟/程序考试不得上报 token 花费（应为 0）")
        ensure_recruit_allowed(c, tokens_used)
    c.execute("""UPDATE recruit_exams SET result=?,evidence=?,assessor_model_id=?,
                 producer_model_id=?,tokens_used=? WHERE id=?""",
              (result, evidence, assessor_model_id, producer_model_id or "",
               tokens_used, exam_id))
    if result == "pass":
        c.execute("UPDATE recruit_pool SET status='exam_pending' WHERE dept="
                  "(SELECT dept FROM recruit_needs WHERE id=?) AND position="
                  "(SELECT position FROM recruit_needs WHERE id=?) AND model_id=?",
                  (ex["need_id"], ex["need_id"], ex["candidate_model_id"]))
        c.execute("UPDATE recruit_needs SET status='exam' WHERE id=? AND status='screening'",
                  (ex["need_id"],))
    _record_knowledge(c, ex["need_id"], "招聘考试：%s %s %s" % (
        _need_post(c, ex["need_id"]), ex["candidate_model_id"],
        "通过" if result == "pass" else "未通过"),
        "考试任务：%s\n通过标准：%s\n结果：%s\n证据：%s\n考核人：%s%s" % (
            ex["task_desc"], ex["pass_criteria"], result, evidence,
            assessor_model_id, "（模拟/程序考试，0 token）" if ex["simulated"] else
            "（实付考试，%d token，计入招聘预算）" % tokens_used))
    return {"ok": True, "exam_id": exam_id, "result": result,
            "assessor_check": chk["reason"]}


def _need_post(c, need_id):
    r = c.execute("SELECT dept,position FROM recruit_needs WHERE id=?", (need_id,)).fetchone()
    return ("%s %s" % (r["dept"], r["position"])) if r else ""


def _record_knowledge(c, need_id, title, body):
    """Exam/trial outcomes belong to the company: write them into the
    existing knowledge table (shared, archive project 2) so the existing
    knowledge endpoints can retrieve them."""
    c.execute("INSERT INTO knowledge(project_id,title,body,scope) VALUES (2,?,?,'shared')",
              (title, body))
    c.execute("INSERT INTO events(project_id,body) VALUES (2,?)", ("招聘记录：" + title,))


def create_trial(c, need_id, candidate_model_id, task_id=None, note=""):
    need = c.execute("SELECT * FROM recruit_needs WHERE id=?", (need_id,)).fetchone()
    if not need:
        raise ValueError("招聘需求不存在")
    if need["status"] in ("assigned", "closed", "cancelled"):
        raise ValueError("该需求已结束，不能再试用")
    passed = c.execute("""SELECT 1 FROM recruit_exams WHERE need_id=? AND
                        candidate_model_id=? AND result='pass'""",
                       (need_id, candidate_model_id)).fetchone()
    if not passed:
        raise ValueError("试用须先通过针对性考试（该模型尚无通过记录）")
    if task_id is not None:
        t = c.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not t:
            raise ValueError("试用关联的任务不存在")
    cur = c.execute("""INSERT INTO recruit_trials(need_id,candidate_model_id,task_id,
                     result,evidence) VALUES (?,?,?,'pending','')""",
                    (need_id, candidate_model_id, task_id))
    c.execute("UPDATE recruit_needs SET status='trial' WHERE id=? AND status IN ('open','screening','exam')",
              (need_id,))
    return cur.lastrowid


def record_trial_result(c, trial_id, result, evidence, assessor_model_id,
                        producer_model_id="", tokens_used=0):
    if result not in ("pass", "fail"):
        raise ValueError("试用结果只能是 pass 或 fail")
    tr = c.execute("SELECT * FROM recruit_trials WHERE id=?", (trial_id,)).fetchone()
    if not tr:
        raise ValueError("试用不存在")
    if tr["result"] != "pending":
        raise ValueError("该试用已出结果（%s），不得重复记录" % tr["result"])
    if not (evidence or "").strip():
        raise ValueError("必须填写试用证据")
    chk = check_assessor(c, "trial", trial_id, tr["candidate_model_id"],
                         assessor_model_id, producer_model_id)
    if not chk["eligible"]:
        raise ValueError("考核回避：" + chk["reason"])
    tokens_used = int(tokens_used or 0)
    if tokens_used < 0:
        raise ValueError("token 数不能为负")
    if tokens_used:
        ensure_recruit_allowed(c, tokens_used)
    c.execute("""UPDATE recruit_trials SET result=?,evidence=?,assessor_model_id=?,
                 producer_model_id=?,tokens_used=? WHERE id=?""",
              (result, evidence, assessor_model_id, producer_model_id or "",
               tokens_used, trial_id))
    if result == "pass":
        c.execute("UPDATE recruit_pool SET status='trial' WHERE dept="
                  "(SELECT dept FROM recruit_needs WHERE id=?) AND position="
                  "(SELECT position FROM recruit_needs WHERE id=?) AND model_id=?",
                  (tr["need_id"], tr["need_id"], tr["candidate_model_id"]))
    _record_knowledge(c, tr["need_id"], "招聘试用：%s %s %s" % (
        _need_post(c, tr["need_id"]), tr["candidate_model_id"],
        "通过" if result == "pass" else "未通过"),
        "试用任务：%s\n结果：%s\n证据：%s\n考核人：%s%s" % (
            ("任务 #%d" % tr["task_id"]) if tr["task_id"] else "低风险试用任务（未关联系统任务）",
            result, evidence, assessor_model_id,
            "" if not tokens_used else "（%d token，计入招聘预算）" % tokens_used))
    return {"ok": True, "trial_id": trial_id, "result": result,
            "assessor_check": chk["reason"]}


# ---- assignment / promotion ----
def _exam_passed(c, need_id, model_id):
    return bool(c.execute("""SELECT 1 FROM recruit_exams WHERE need_id=? AND
                           candidate_model_id=? AND result='pass'""",
                          (need_id, model_id)).fetchone())


def _trial_passed(c, need_id, model_id):
    return bool(c.execute("""SELECT 1 FROM recruit_trials WHERE need_id=? AND
                           candidate_model_id=? AND result='pass'""",
                          (need_id, model_id)).fetchone())


def assign_from_need(c, need_id, model_id, new_state):
    """Assign from exam + real work results. Rules (enforced):
    candidate <- screened for the need (no exam needed);
    trial    <- exam pass; backup <- exam pass;
    primary  <- exam pass + trial pass.
    The model must not be media-specialized (managers only). Assigning a
    new primary demotes the old primary to backup (history kept).
    appointment_status (2026-12-02 seed fix): 'qualified' (正式考核合格)
    only when appointed primary here — the exam+trial gate above has
    already passed at that point. Any other appointment (trial/backup/
    candidate) is 'interim' (暂定任命). No other code path writes
    'qualified'. A demoted ex-primary keeps its own appointment_status
    (it passed exam+trial for this post once); its state becomes backup."""
    if new_state not in ("candidate", "trial", "primary", "backup"):
        raise ValueError("任命状态不存在：%s" % new_state)
    need = c.execute("SELECT * FROM recruit_needs WHERE id=?", (need_id,)).fetchone()
    if not need:
        raise ValueError("招聘需求不存在")
    if need["status"] in ("closed", "cancelled"):
        raise ValueError("该需求已结束，不能再任命")
    if media_exclusion_reason(model_id):
        raise ValueError("该模型不得任管理岗：" + media_exclusion_reason(model_id))
    screened = c.execute("SELECT 1 FROM recruit_screenings WHERE need_id=? AND model_id=?",
                         (need_id, model_id)).fetchone()
    pooled = c.execute("SELECT 1 FROM recruit_pool WHERE dept=? AND position=? AND model_id=?",
                       (need["dept"], need["position"], model_id)).fetchone()
    if not screened and not pooled:
        raise ValueError("该模型未经本岗位筛选/人才池，不得任命")
    if new_state in ("trial", "backup") and not _exam_passed(c, need_id, model_id):
        raise ValueError("任命为 %s 须先通过针对性考试" % new_state)
    if new_state == "primary" and not (_exam_passed(c, need_id, model_id)
                                       and _trial_passed(c, need_id, model_id)):
        raise ValueError("任命为主力须先通过针对性考试 + 低风险试用")
    dept, position = need["dept"], need["position"]
    roles = role_map()
    rroles = sorted(roles.get(model_id, []))
    alias = rroles[0] if rroles else ""
    quals = sorted({conflict.ROLE_CAP.get(r, r) for r in rroles})
    p = conflict.parse_model_id(model_id)
    old_primary = c.execute("SELECT * FROM employees WHERE dept=? AND position=? "
                            "AND state='primary' ORDER BY id LIMIT 1",
                            (dept, position)).fetchone()
    demoted = None
    if new_state == "primary" and old_primary and old_primary["model_id"] != model_id:
        try:
            appt = json.loads(old_primary["appointment_json"] or "{}")
        except Exception:
            appt = {}
        hist = appt.get("history") or []
        hist.append({"date": time.strftime("%Y-%m-%d"), "from_model": old_primary["model_id"],
                     "to_model": model_id, "basis": "招聘任命：新主力上任，原主力转替补",
                     "interim": False})
        appt.update({"state": "backup", "history": hist})
        c.execute("UPDATE employees SET state='backup',appointment_json=? WHERE id=?",
                  (json.dumps(appt, ensure_ascii=False), old_primary["id"]))
        demoted = old_primary["model_id"]
        c.execute("INSERT OR IGNORE INTO recruit_pool(dept,position,model_id,vendor,family,"
                  "kind,basis,source,status,reports_to) VALUES (?,?,?,?,?, 'backup',"
                  "'原主力转替补（招聘任命）','assignment','screened',?)",
                  (dept, position, old_primary["model_id"], old_primary["vendor"],
                   old_primary["family"], _pool_reports_to(dept, position)))
    row = c.execute("SELECT * FROM employees WHERE dept=? AND position=? AND model=?",
                    (dept, position, model_id)).fetchone()
    if row:
        try:
            appt = json.loads(row["appointment_json"] or "{}")
        except Exception:
            appt = {}
        hist = appt.get("history") or []
        hist.append({"date": time.strftime("%Y-%m-%d"), "from_model": row["model_id"],
                     "to_model": model_id, "basis": "招聘任命：%s（需求 #%d）" % (new_state, need_id),
                     "interim": False})
        appt.update({"dept": dept, "position": position, "state": new_state,
                     "since": time.strftime("%Y-%m-%d"), "history": hist})
        c.execute("""UPDATE employees SET state=?,model_id=?,vendor=?,family=?,version=?,
                     alias=?,qualifications_json=?,appointment_json=?,
                     appointment_status=? WHERE id=?""",
                  (new_state, model_id, p["vendor"], p["family"], p["version"], alias,
                   json.dumps(quals, ensure_ascii=False),
                   json.dumps(appt, ensure_ascii=False),
                   "qualified" if new_state == "primary" else "interim", row["id"]))
        employee_no = row["employee_no"]
    else:
        cur = c.execute("""INSERT INTO employees(dept,position,model,state,model_id,vendor,
                         family,version,alias,qualifications_json,appointment_json,
                         employee_no,reports_to,appointment_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (dept, position, model_id, new_state, model_id, p["vendor"],
                         p["family"], p["version"], alias,
                         json.dumps(quals, ensure_ascii=False),
                         json.dumps({"dept": dept, "position": position, "state": new_state,
                                     "since": time.strftime("%Y-%m-%d"),
                                     "basis": "招聘任命：%s（需求 #%d）" % (new_state, need_id),
                                     "history": [{"date": time.strftime("%Y-%m-%d"),
                                                  "from_model": "", "to_model": model_id,
                                                  "basis": "招聘任命：%s" % new_state,
                                                  "interim": False}]},
                                    ensure_ascii=False),
                         "", _pool_reports_to(dept, position),
                         "qualified" if new_state == "primary" else "interim"))
        employee_no = "E%03d" % cur.lastrowid
        c.execute("UPDATE employees SET employee_no=? WHERE id=?", (employee_no, cur.lastrowid))
    c.execute("""INSERT INTO recruit_assignments(need_id,model_id,dept,position,new_state,
                 basis) VALUES (?,?,?,?,?,?)""",
              (need_id, model_id, dept, position, new_state,
               "考试通过：%s；试用通过：%s；依据见考试/试用记录" % (
                   "是" if _exam_passed(c, need_id, model_id) else "否",
                   "是" if _trial_passed(c, need_id, model_id) else "否")))
    c.execute("UPDATE recruit_pool SET status='assigned' WHERE dept=? AND position=? "
              "AND model_id=?", (dept, position, model_id))
    if new_state == "primary":
        c.execute("UPDATE recruit_needs SET status='assigned' WHERE id=?", (need_id,))
    c.execute("INSERT INTO events(project_id,body) VALUES (2,?)",
              ("招聘任命：%s %s ← %s（%s，需求 #%d）" % (dept, position, model_id, new_state, need_id),))
    return {"ok": True, "employee_no": employee_no, "demoted_to_backup": demoted}


# ---- manager / employee assessment, promotion, replacement ----
ASSESS_KINDS = {"manager": "管理者考核", "employee": "员工考核", "promotion": "晋升考核"}
ASSESS_VERDICTS = {"good": "优秀", "improve": "待改进", "replace": "替换"}
HANDOVER_KEYS = ("tasks", "source", "experience", "test_evidence", "unsolved")


def record_assessment(c, employee_id=None, model_id="", dept="", position="", kind="manager",
                      guidance="", problem_solving="", error_finding="",
                      error_correction="", verdict="good", detail="",
                      handover=None, assessor_model_id=""):
    """Managers are assessed too: guidance, hard-problem solving,
    error-finding, error-correction. A grassroots employee can be
    promoted via a promotion assessment. Long-term poor performance
    (verdict=replace) requires a structured handover."""
    if kind not in ASSESS_KINDS:
        raise ValueError("考核类型不存在：%s" % kind)
    if verdict not in ASSESS_VERDICTS:
        raise ValueError("考核结论不存在：%s" % verdict)
    emp = None
    if employee_id:
        emp = c.execute("SELECT * FROM employees WHERE id=?", (employee_id,)).fetchone()
        if not emp:
            raise ValueError("员工不存在")
    elif model_id and dept and position:
        emp = c.execute("SELECT * FROM employees WHERE dept=? AND position=? AND model_id=?",
                        (dept, position, model_id)).fetchone()
        if not emp:
            raise ValueError("该岗位上找不到该模型")
    else:
        raise ValueError("须指定员工（编号，或部门+岗位+模型）")
    if kind == "manager":
        for name, val in (("指导", guidance), ("解疑难", problem_solving),
                          ("发现错误", error_finding), ("纠正错误", error_correction)):
            if not (val or "").strip():
                raise ValueError("管理者考核必须填写%s" % name)
    if assessor_model_id:
        chk = check_assessor(c, "assessment", 0, emp["model_id"], assessor_model_id)
        if not chk["eligible"]:
            raise ValueError("考核回避：" + chk["reason"])
    handover_json = ""
    if verdict == "replace":
        handover = handover or {}
        missing = [k for k in HANDOVER_KEYS if not (handover.get(k) or "").strip()]
        if missing:
            raise ValueError("替换须附结构化交接，缺：%s（任务/源码/经验/测试证据/未解决问题）"
                             % "、".join(missing))
        handover_json = json.dumps({k: handover[k] for k in HANDOVER_KEYS},
                                   ensure_ascii=False)
    cur = c.execute("""INSERT INTO recruit_assessments(employee_id,model_id,dept,position,
                     kind,guidance,problem_solving,error_finding,error_correction,
                     verdict,detail,handover_json,assessor_model_id)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (emp["id"], emp["model_id"], emp["dept"], emp["position"], kind,
                     guidance or "", problem_solving or "", error_finding or "",
                     error_correction or "", verdict, detail or "", handover_json,
                     assessor_model_id or ""))
    c.execute("INSERT INTO events(project_id,body) VALUES (2,?)",
              ("考核：%s %s %s（%s）" % (emp["dept"], emp["position"],
                                        ASSESS_KINDS[kind], ASSESS_VERDICTS[verdict]),))
    return {"ok": True, "assessment_id": cur.lastrowid}


# ---- hierarchy + dept working lights (phase 2) ----
def hierarchy(c):
    """Boss (Watanabe, NOT an employee row) -> switchboard -> 6 directors
    -> supervisors -> pool members; plus planned posts per department.
    Built from real DB rows only. post_no comes from the posts registry
    (路线 03，岗位编号与员工编号独立管理）；vacant 列出已登记、无持有人
    的岗位（当前只有广告投放主管 POST-OPS-SUP-05）。"""
    emps = [dict(r) for r in c.execute("SELECT * FROM employees ORDER BY id")]
    pools = [dict(r) for r in c.execute("SELECT * FROM recruit_pool ORDER BY id")]
    # 路线 04 阶段四：已合并的规划岗（status='merged'）不再是待招岗，只列 planned。
    planned = [dict(r) for r in c.execute(
        "SELECT * FROM planned_posts WHERE status='planned' ORDER BY id")]
    try:
        post_no = {(r["dept"], r["position"]): r["post_no"]
                   for r in c.execute("SELECT dept,position,post_no FROM posts")}
    except Exception:
        post_no = {}
    by_post = {}
    for e in emps:
        by_post.setdefault((e["dept"], e["position"]), []).append(e)
    pool_by_post = {}
    for p in pools:
        pool_by_post.setdefault((p["dept"], p["position"]), []).append(p)
    planned_by_dept = {}
    for p in planned:
        planned_by_dept.setdefault(p["dept"], []).append(p)
    vacant = [{"post_no": pn, "dept": d, "position": pos}
              for (d, pos), pn in sorted(post_no.items())
              if (d, pos) not in by_post]
    directors = []
    for dept, (director, subs) in DEPTS.items():
        drows = by_post.get((dept, director), [])
        directors.append({
            "dept": dept, "position": director, "reports_to": "switchboard",
            "post_no": post_no.get((dept, director), ""),
            "holders": drows,
            "pool": pool_by_post.get((dept, director), []),
            "supervisors": [{
                "position": s, "reports_to": director,
                "post_no": post_no.get((dept, s), ""),
                "holders": by_post.get((dept, s), []),
                "pool": pool_by_post.get((dept, s), []),
            } for s in subs],
            "planned": planned_by_dept.get(dept, []),
        })
    return {"boss": {"node": "boss", "label": "老板", "name": "Watanabe",
                     "note": "最终决策 · 最终授权确认人"},
            "switchboard": {"node": "switchboard", "label": "中央总机",
                            "note": "程序化管理中枢：派活、回避、预算、招聘筛选"},
            "vacant": vacant,
            "directors": directors}


def dept_working(c):
    """Per-department working light from REAL task records across ALL
    projects (not just the selected one): working when any task is
    running / review / escalated. Route 05: blocked / pending / ready
    counts added (additive: existing keys untouched)."""
    out = {}
    for dept in DEPTS:
        out[dept] = {"working": False, "running": 0, "review": 0, "escalated": 0,
                     "done": 0, "blocked": 0, "pending": 0, "ready": 0}
    for r in c.execute("SELECT dept,status,COUNT(*) n FROM tasks GROUP BY dept,status"):
        d = out.get(r["dept"])
        if not d:
            continue
        if r["status"] == "running":
            d["running"] = r["n"]; d["working"] = True
        elif r["status"] == "review":
            d["review"] = r["n"]; d["working"] = True
        elif r["status"] == "escalated":
            d["escalated"] = r["n"]; d["working"] = True
        elif r["status"] == "done":
            d["done"] = r["n"]
        elif r["status"] == "blocked":
            d["blocked"] = r["n"]
        elif r["status"] == "pending":
            d["pending"] = r["n"]
        elif r["status"] == "ready":
            d["ready"] = r["n"]
    return out


def rows(c, sql, args=()):
    return [dict(r) for r in c.execute(sql, args)]
