"""聊天总机路由：把用户一句话分到三类，再决定由谁回答。

纯函数 + 读库回答，不调模型，可用零 Token 测试覆盖。
三类：
  status —— 查状态/查账本/查预算：直接读库回答，不调模型。
  work   —— 工作指令：先报预算（估计 + 硬上限 + 到数即停），直接派单，
         不经确认；完结后交付回帖写回同一对话。预算数字是他的控制点，
         觉得不对随时叫停（紧急停止照常）。
  qa     —— 提问/闲聊：按内容选一个岗位（部门 + 主管）+ 该岗位的模型回答。
分类依据（写死在这里，测试里逐条核对）：
  先看派单意图：句首的功能新增或修复指令优先判 work，正文可带状态词和问号。
  其余含功能标记的消息沿用 R10-A4：无查询词，且含动作词或长度 > 12 字 → work。
  查询词按词切分（R10-A5）：单字“查”在“检查”里不算查询词——“检查
  权限/检查代码/检查测试”是工作动作，不是查询；“查看/查询/查一下”里
  的“查”仍是查询词。否则含“检查”的长工作指令会被一个“查”字挡掉
  （第一项自主任务逐字指令的教训：全文“查”只出现 1 次，就在“风控部
  门检查权限、预算及安全影响”的“检查”里，规则 0 被挡、规则 1 误判 status）。
  再看 status：须有状态名词（预算/账本/待办/任务/项目/员工/派单/部署/
  进度/状态/Token）且带查询词，或整句很短（<=12 字）只说名词且不含明确
  动作词（“部署”是名词与动作词的唯一交集，例外）。
  再看 work：须有动作词（做/建/改/修/加/写/发/爬/整理/生成/部署/
  开发/设计/制作/优化/处理/上架/发布/拍/剪），且句长 >= 4 字。
  其余是 qa；qa 再按领域词选部门（risk 合规类优先，其次 quality、
  tech、creative、strategy、ops；都不命中走中央总机）。
"""
import re

# ---------------------------------------------------------------- 分类词表
STATUS_NOUNS = ("预算", "账本", "待办", "任务", "项目", "员工", "派单", "部署", "进度", "状态", "token", "Token", "TOKEN")
# R10-A4：STATUS_QUERIES 里去掉“状态”——“状态”仍是状态名词，但光提“状态”
# 二字不再算查询口吻；真正的查状态查询自带查/看/多少/剩/统计/进度，或是短句。
STATUS_QUERIES = ("查", "看", "多少", "还剩", "用了", "花了", "显示", "告诉", "统计", "进度", "剩", "?", "？")
_LIVE_TASK_QUERY = re.compile(
    r"(?:请问\s*)?(?:现在|目前|当前)?\s*(?:1号|你)?\s*(?:都)?"
    r"(?:正?在(?:做|跑|执行|处理)\s*(?:些)?(?:什么|哪些)(?:任务|工作|派单)?"
    r"|有(?:什么|哪些|多少)(?:任务|派单)在(?:运行|执行)"
    r"|(?:有)?(?:正在运行|正在执行|运行中|执行中)的(?:任务|派单)(?:有)?(?:哪些|什么|多少|吗)?)"
    r"\s*[?？。]?"
)
_GLOBAL_BUDGET_QUERY = re.compile(
    r"(?:请问\s*)?(?:现在|目前|当前)?\s*(?:ONE-OS\s*)?(?:全局)?预算\s*"
    r"(?:还?剩(?:余)?多少|还有多少|(?:已(?:经)?|一共)?(?:用|花)(?:了)?多少|总额(?:是)?多少)\s*[?？。]?",
    re.IGNORECASE,
)
WORK_VERBS = ("做", "建", "改", "修", "加", "写", "发", "爬", "整理", "生成", "部署", "开发", "设计", "制作", "优化", "处理", "上架", "发布", "拍", "剪")
# 功能标记与 dispatch.parse_instruction 的“功能上线”关键词对应。
_FEATURE_COMMANDS = ("加一个功能", "加个功能", "新增功能")
DISPATCH_MARKERS = _FEATURE_COMMANDS + ("功能上线", "新功能")
_DIRECT_DISPATCH = re.compile(
    r"(?P<request>(?:请\s*)?(?:(?:帮我|给我|给\s*(?:[1一]\s*号|ONE-OS)|直接)\s*)?)"
    r"(?P<action>%s)" % "|".join(_FEATURE_COMMANDS + ("修复",)),
    re.IGNORECASE,
)
# 状态名词与动作词的唯一交集：只有“部署”既在 STATUS_NOUNS 又在 WORK_VERBS。
# 短句规则里把它当名词，不算明确动作词——“部署记录”是查状态，不是派活。
_NOUN_VERBS = ("部署",)
# 疑问词（纯提问）与直接请求标记。带“怎么/如何”问方法的是提问，
# 不是派活——除非同时有“帮我/请/给我/直接”这种明确让人干活的标记。
QUESTION_WORDS = ("怎么", "如何", "为什么", "是什么", "为啥", "怎样")
REQUEST_MARKERS = ("帮我", "请帮", "给我", "直接", "做一个", "建一个", "写一个", "改一个", "帮")

# 领域 -> (部门 key, 默认主管, 细分规则 [(关键词元组, 主管)])
DOMAIN_RULES = [
    ("risk", "业务风险主管", ()),
    ("quality", "功能测试主管", ()),
    ("tech", "架构主管", (
        (("前端", "页面", "样式", "UI"), "前端主管"),
        (("后端", "接口", "数据库", "服务器", "部署"), "后端主管"),
    )),
    ("creative", "文案主管", (
        (("视频", "拍摄", "剪辑", "口播"), "视频主管"),
        (("设计", "图片", "UI"), "UI设计主管"),
    )),
    ("strategy", "产品主管", (
        (("市场", "比价", "选品"), "市场研究主管"),
        (("商业", "成本", "利润", "ROI", "roi"), "商业分析主管"),
    )),
    ("ops", "电商主管", ()),
]
DOMAIN_WORDS = {
    "risk": ("风险", "合规", "权限", "安全", "隐私", "违规", "超预算", "能不能"),
    "quality": ("验收", "质量", "检查", "核对"),
    "tech": ("代码", "程序", "bug", "Bug", "BUG", "报错", "部署", "服务器", "接口", "前端", "后端", "数据库", "测试", "自动化", "python", "Python"),
    "creative": ("文案", "图片", "视频", "设计", "标题", "描述", "脚本", "拍摄", "剪辑"),
    "strategy": ("需求", "产品", "市场", "选品", "比价", "方案", "建议"),
    "ops": ("上架", "发布", "运营", "店铺", "推广", "客服", "订单", "物流", "售后"),
}

# 叫停词：回这些话 = 叫停正在跑的聊天派单（只在有进行中的聊天
# 派单时生效；动作是拉紧急停止，只停新调用，在途的跑完即停）。
STOP_WORDS = {"停", "停止", "停下来", "不要做了", "别做了", "叫停", "stop", "STOP", "停！", "停止！"}

# 模型简称：气泡里写“岗位 · 模型”，不用全名。
MODEL_SHORT = {
    "openai/gpt-6.2-sol": "GPT-6.2",
    "openai/gpt-5": "GPT-5",
    "openai/gpt-5-mini": "GPT-5 Mini",
    "openai/gpt-5.3-codex": "GPT-5.3 Codex",
    "anthropic/claude-sonnet-5": "Claude Sonnet 5",
    "anthropic/claude-opus-5-5": "Claude Opus 5.5",
    "google/gemini-4-argon": "Gemini 4",
    "google/gemini-3-flash-preview": "Gemini 3 Flash",
    "deepseek/deepseek-v4-pro": "DeepSeek V4",
    "xai/grok-4.7": "Grok 4.7",
    "qwen/qwen4-max": "Qwen 4 Max",
}


def short_model(model_id):
    """'openai/gpt-6.2-sol' -> 'GPT-6.2'；未知模型去掉厂商前缀。"""
    if not model_id:
        return "未知模型"
    if model_id in MODEL_SHORT:
        return MODEL_SHORT[model_id]
    return model_id.split("/")[-1].replace("-", " ").strip() or model_id


def _has(text, words):
    return any(w in text for w in words)


def _has_action_verb(text):
    """是否含明确动作词（R10-A4 短句规则用）：“部署”除外——它是状态名词与
    动作词的唯一交集，在“部署记录”这类短句里作名词，不算派活动作。"""
    return any(w in text for w in WORK_VERBS if w not in _NOUN_VERBS)


def _has_query_word(text):
    """是否含查询词（R10-A5，按词切分）：
    多字查询词照常子串匹配；单字“查”只在不构成“检查”时才算——
    “检查”（inspect：检查权限/检查代码/检查测试）是工作动词，不是查询；
    注意“检查”是“检”在前、“查”在后，所以判的是“查”的前一字是否
    为“检”。“查看/查询/查一下/查账”里的“查”仍是查询词，不排除：
    “查看一下功能上线的状态”仍须判 status，“检查一下预算还剩多少”
    靠另有的“还剩/多少”判 status。紧跟 v/V 和数字的问号是版本引用。"""
    for w in STATUS_QUERIES:
        if w in ("查", "?", "？"):
            continue
        if w in text:
            return True
    for q in ("?", "？"):
        start = 0
        while True:
            i = text.find(q, start)
            if i == -1:
                break
            tail = text[i:]
            if not re.match(r"^[?？][vV]\d+", tail):
                return True
            start = i + 1
    i = text.find("查")
    while i != -1:
        if i == 0 or text[i - 1] != "检":
            return True
        i = text.find("查", i + 1)
    return False


def _direct_dispatch_marker(text):
    match = _DIRECT_DISPATCH.match(text)
    if not match:
        return ""
    # 无请求前缀时，首分句的疑问措辞仍可表明用户在询问某项修复或功能。
    if not match["request"]:
        clause = re.split(r"[，,。！!；;：:\n]", text[match.end():], maxsplit=1)[0]
        clause = clause.lstrip().rstrip("?？ \t")
        if (clause.startswith("的") or clause in ("进度", "状态") or clause.endswith("吗")
                or _has(clause, QUESTION_WORDS + ("有没有", "是否"))):
            return ""
    return match["action"]


def classify(text):
    """一句话 -> {'kind','domain','position','reason','template'}。
    kind: 'status' | 'work' | 'qa'。domain: 部门 key 或 'switchboard'。
    template: work 类才有（派单模板名）；qa/work 都带 position（建议主管）。"""
    t = (text or "").strip()
    if not t:
        return {"kind": "qa", "domain": "switchboard", "position": "中央总机",
                "reason": "空消息", "template": None}
    # 0) 明确指令优先；其余功能标记保留 R10-A4 的查询词和动作检查。
    marker = _direct_dispatch_marker(t)
    if not marker:
        feature_marker = _first_hit(t, DISPATCH_MARKERS)
        if feature_marker and not _has_query_word(t) and (_has(t, WORK_VERBS) or len(t) > 12):
            marker = feature_marker
    if marker:
        return {"kind": "work", "domain": None, "position": None,
                "reason": "含明确派单标记（%s）" % marker,
                "template": None}
    # 1) status：状态名词 + 查询词，或短句只说名词且不含明确动作词。
    # “状态”已不在 STATUS_QUERIES 里（R10-A4），光提“状态”不触发查询分支；
    # 短句分支须无明确动作词（“把任务状态改成已完成”含“改”，不走 status）。
    # 明确的全局查询可以没有问号或查询词，例如询问正在做的工作。
    if _LIVE_TASK_QUERY.fullmatch(t) or _GLOBAL_BUDGET_QUERY.fullmatch(t):
        return {"kind": "status", "domain": "switchboard", "position": "中央总机",
                "reason": "全局状态查询", "template": None}
    if _has(t, STATUS_NOUNS) and (_has_query_word(t)
                                  or (len(t) <= 12 and not _has_action_verb(t))):
        return {"kind": "status", "domain": "switchboard", "position": "中央总机",
                "reason": "含状态名词（%s）且是查询口吻" % _first_hit(t, STATUS_NOUNS),
                "template": None}
    # 2) 纯提问：有疑问词且无直接请求标记 -> 不是派活，走 qa。
    if _has(t, QUESTION_WORDS) and not _has(t, REQUEST_MARKERS):
        pass  # 落到下面的 qa 领域路由
    elif _has(t, WORK_VERBS) and len(t) >= 4:
        return {"kind": "work", "domain": None, "position": None,
                "reason": "含动作词（%s）" % _first_hit(t, WORK_VERBS),
                "template": None}
    # 3) qa：按领域词选部门与主管。
    for dept, default_pos, sub_rules in DOMAIN_RULES:
        if _has(t, DOMAIN_WORDS[dept]):
            pos = default_pos
            for words, sub_pos in sub_rules:
                if _has(t, words):
                    pos = sub_pos
                    break
            return {"kind": "qa", "domain": dept, "position": pos,
                    "reason": "含%s领域词（%s）" % (dept, _first_hit(t, DOMAIN_WORDS[dept])),
                    "template": None}
    return {"kind": "qa", "domain": "switchboard", "position": "中央总机",
            "reason": "无领域词，走中央总机", "template": None}


INTENT_MODEL = "openai/gpt-5-mini"
INTENT_PROMPT = """你是 ONE-OS（一个 AI 公司系统）的总机。判断老板这条消息的意图，只输出一个 JSON 对象：
{{"kind": "work" | "status" | "qa"}}
- work：要求系统去做事（开发功能、修 bug、做网站/程序/文档/内容、改配置等），哪怕正文里带问号、版本号或“显示/统计/预算”之类的词。
- status：询问系统自身的状态（预算还剩多少、任务进度、哪些在运行、部署情况等），不要求做新事情。
- qa：一般性提问或闲聊，不需要系统去做事，也不是查系统状态。

消息：
<<<
{text}
>>>"""


def classify_smart(text, project_id=None):
    """Intent by a small model call; the keyword classifier is the
    fallback (AI disabled, call failed, unparseable reply) and still
    supplies domain/position for qa routing."""
    kw = classify(text)
    t = (text or "").strip()
    if not t or _LIVE_TASK_QUERY.fullmatch(t) or _GLOBAL_BUDGET_QUERY.fullmatch(t):
        return kw
    try:
        from . import gateway
        if not gateway.enabled():
            return kw
        reply, _total = gateway.ask(INTENT_PROMPT.format(text=t[:4000]), model=INTENT_MODEL,
                                    project_id=project_id, role="chat", max_tokens=400)
        import json as _json
        m = re.search(r"\{[^{}]*\}", reply or "")
        kind = _json.loads(m.group(0)).get("kind") if m else None
    except Exception:
        return kw
    if kind not in ("work", "status", "qa") or kind == kw["kind"]:
        return kw
    out = dict(kw)
    out["kind"] = kind
    out["reason"] = "模型判断为 %s（关键词规则判 %s）" % (kind, kw["kind"])
    if kind == "status":
        out.update(domain="switchboard", position="中央总机")
    if kind == "qa" and not out.get("domain"):
        out.update(domain="switchboard", position="中央总机")
    return out


def _first_hit(text, words):
    for w in words:
        if w in text:
            return w
    return ""


def is_stop(text):
    """这句话是不是在叫停。只认整句原样（去首尾空白与句末标点），
    不做模糊匹配——“停一下午”这种话不能误触发紧急停止。"""
    t = (text or "").strip().rstrip("。！!，, ")
    return t in STOP_WORDS


def responder(c, domain, position):
    """给定部门与主管，返回 (部门 key 或 None, 岗位名, 模型 id)。
    主管无人时退到该部门总监的模型；总监也无人时返回 None（调用方
    再退到网关默认模型）。岗位名跟实际回答者走，不写空岗主管的名字。"""
    from .conflict import resolve_position_models, director_of
    if domain is None or domain == "switchboard":
        return None, "中央总机", None
    models = resolve_position_models(c, domain, position)
    if models:
        return domain, position, models[0]
    director = director_of(domain)
    dmodels = resolve_position_models(c, domain, director)
    if dmodels:
        return domain, director, dmodels[0]
    return domain, position, None


# ---------------------------------------------------------------- 查状态回答（读库，0 Token）
def status_topic(text):
    t = (text or "").strip()
    if "预算" in t or "token" in t.lower():
        return "budget"
    if "账本" in t or "待办" in t:
        return "pending"
    if _LIVE_TASK_QUERY.fullmatch(t):
        return "tasks"
    if "派单" in t:
        return "dispatch"
    if "部署" in t:
        return "deploys"
    if "任务" in t:
        return "tasks"
    if "项目" in t:
        return "projects"
    if "员工" in t:
        return "employees"
    return "overview"


def _one_sentence(text):
    sentence = re.split(r"[\r\n。！？]", (text or "").strip(), maxsplit=1)[0]
    return sentence if len(sentence) <= 120 else sentence[:120] + "…"


def _execution_status(c):
    from .db import rows

    runs = rows(c, """
        SELECT r.id, r.instruction, r.used_tokens, s.step, m.detail AS model_detail,
               (SELECT GROUP_CONCAT(DISTINCT a.model_id) FROM project_assignments a
                WHERE a.run_id=r.id AND a.status='active') AS assigned_models
        FROM dispatch_runs r
        LEFT JOIN dispatch_steps s ON s.id=(
            SELECT id FROM dispatch_steps WHERE run_id=r.id ORDER BY id DESC LIMIT 1)
        LEFT JOIN dispatch_steps m ON m.id=(
            SELECT id FROM dispatch_steps WHERE run_id=r.id
              AND (step LIKE 'Codex 第 % 轮' OR step LIKE '独立复核 第 % 轮'
                   OR step IN ('规划', '换方法'))
            ORDER BY id DESC LIMIT 1)
        WHERE r.status='running'
        ORDER BY r.id DESC
    """)
    if runs:
        lines = ["全局有 %d 个任务在运行：" % len(runs)]
        for run in runs:
            # The engine logs the chosen coder in planning and the model used
            # in Codex and review steps. Active assignments cover older runs.
            model = re.search(r"(?:^|→\s*|（|下一轮用 )([\w.-]+/[\w.-]+)", run["model_detail"] or "")
            model_name = model[1] if model else run["assigned_models"] or "待记录"
            lines.append("run #%d：%s，已用 %d Token，模型 %s，当前步骤（最近记录）%s。" % (
                run["id"], _one_sentence(run["instruction"]), run["used_tokens"] or 0,
                model_name, run["step"] or "待记录"))
        return "\n".join(lines)

    placeholders = ",".join("?" for _ in TERMINAL_RUN)
    recent = rows(c, "SELECT id,status,used_tokens,error,deliver_url FROM dispatch_runs "
                  f"WHERE status IN ({placeholders}) ORDER BY COALESCE(finished,created) DESC,id DESC LIMIT 3",
                  TERMINAL_RUN)
    lines = ["没有在运行的任务。"]
    if recent:
        lines.append("最近结束的任务：")
        for run in recent:
            result = _RUN_RESULTS[run["status"]]
            detail = _one_sentence(run["error"]) or run["deliver_url"]
            if detail:
                result += "（%s）" % detail
            lines.append("run #%d：%s，已用 %d Token。" % (run["id"], result, run["used_tokens"] or 0))
    return "\n".join(lines)


def status_answer(c, project_id, text):
    """读库回答状态问题。返回一段短文本；不调模型。"""
    from .db import rows, read_global_budget
    topic = status_topic(text)
    if topic == "budget":
        gb = read_global_budget()
        used, total = gb["used"], gb["total"]
        return "ONE-OS 全局预算已用 %d Token，总额 %d Token，剩余 %d Token。" % (
            used, total, max(0, total - used))
    if topic == "pending":
        by = {r["status"]: r["n"] for r in rows(c,
            "SELECT status,COUNT(*) n FROM pending_tasks GROUP BY status")}
        open_n = by.get("open", 0) + by.get("in_progress", 0)
        items = rows(c, "SELECT id,title FROM pending_tasks WHERE status IN ('open','in_progress') ORDER BY id LIMIT 5")
        lines = ["待办账本共 %d 项，待处理 %d 项（完成 %d，暂停 %d）。" % (
            sum(by.values()), open_n, by.get("done", 0), by.get("paused", 0))]
        for it in items:
            lines.append("#%d %s" % (it["id"], it["title"]))
        return "\n".join(lines)
    if topic == "tasks":
        return _execution_status(c)
    if topic == "projects":
        items = rows(c, "SELECT id,name FROM projects ORDER BY id")
        lines = ["项目 %d 个：" % len(items)]
        for it in items:
            lines.append("#%d %s" % (it["id"], it["name"]))
        return "\n".join(lines)
    if topic == "employees":
        total = c.execute("SELECT COUNT(*) FROM employees").fetchone()[0]
        by = rows(c, "SELECT dept,COUNT(*) n FROM employees GROUP BY dept ORDER BY dept")
        dept_names = {"strategy": "战略", "tech": "技术", "creative": "制作",
                      "quality": "质量", "risk": "风控", "ops": "运营"}
        parts = ["%s %d 人" % (dept_names.get(r["dept"], r["dept"]), r["n"]) for r in by]
        return "员工共 %d 人（%s），全部暂定任命。" % (total, "、".join(parts))
    if topic == "dispatch":
        items = rows(c, "SELECT id,status,used_tokens,budget_tokens FROM dispatch_runs ORDER BY id DESC LIMIT 3")
        if not items:
            return "还没有派单记录（生产 dispatch_runs 为 0）。"
        lines = ["最近派单："]
        for it in items:
            lines.append("run #%d：%s，已用 %d / 上限 %d Token" % (
                it["id"], it["status"], it["used_tokens"] or 0, it["budget_tokens"] or 0))
        return "\n".join(lines)
    if topic == "deploys":
        items = rows(c, "SELECT id,version,status FROM deploy_runs ORDER BY id DESC LIMIT 3")
        if not items:
            return "还没有部署记录。"
        lines = ["最近部署："]
        for it in items:
            lines.append("#%d %s：%s" % (it["id"], it["version"], it["status"]))
        return "\n".join(lines)
    # overview
    gb = read_global_budget()
    nproj = c.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
    ntask = c.execute("SELECT COUNT(*) FROM tasks WHERE project_id=?", (project_id,)).fetchone()[0]
    nopen = c.execute("SELECT COUNT(*) FROM pending_tasks WHERE status IN ('open','in_progress')").fetchone()[0]
    return ("当前：项目 %d 个，本项目任务 %d 个，待办账本待处理 %d 项，"
            "全局预算已用 %d / %d Token。" % (nproj, ntask, nopen, gb.get("used", 0), gb.get("total", 0)))


# ---------------------------------------------------------------- 派单通知与交付回帖
# 工作指令不用他确认：先报预算（估计 + 硬上限 + 到数即停），直接派单；
# 完结后交付回帖写回同一对话。预算数字是他的控制点，觉得不对随时叫停。
def dispatch_notice(user_body, template, est_lo, est_hi, cap, run_id):
    """派单已发起的通知文本：复述用户原话（不编造理解），写明估计、
    硬上限、到数即停、交给了谁、派单编号、怎么叫停。"""
    from .workflow import TEMPLATES
    steps = TEMPLATES.get(template) or []
    depts = []
    for d, _t in steps:
        if d not in depts:
            depts.append(d)
    dept_names = {"strategy": "战略", "tech": "技术", "creative": "制作",
                  "quality": "质量", "risk": "风控", "ops": "运营"}
    echo = (user_body or "").strip()
    if len(echo) > 120:
        echo = echo[:120] + "…"
    if template == "自主执行":
        return ("收到：%s。\n已交给执行引擎（run #%d）：先规划，再由 Codex 动手，程序跑测试验收，"
                "另一个模型独立复核，通过后交付。预算上限 %d Token（估计 %d–%d 万），到数即停，可续跑。"
                "\n觉得不对随时回一句「停」。" % (echo, run_id, cap, est_lo, est_hi))
    return ("收到：%s。\n预算：估计 %d–%d 万 Token，硬上限 %d Token，到数即停"
            "（按以往整轮实测估算：建站跑单 10.7 万、13.2 万；实际以派单结算为准）。"
            "\n已交给%s，模板「%s」，派单 run #%d。觉得不对随时回一句「停」，"
            "或在系统设置里点紧急停止。" % (
                echo, est_lo, est_hi, cap,
                "、".join(dept_names.get(d, d) for d in depts),
                template, run_id))


_RUN_RESULTS = {
    "done": "完成", "done_partial": "部分完成", "failed": "失败",
    "stopped_budget": "预算用尽", "cancelled": "已取消", "stopped": "已停止",
    "interrupted": "已中断",
}
TERMINAL_RUN = tuple(_RUN_RESULTS)


def check_deliveries(c):
    """把已完结的聊天派单的交付回帖写回同一对话。返回写了几条。
    修订任务等待部署授权时先提示，部署结束后再发最终结果。"""
    from . import deploy
    from .db import rows
    jobs = rows(c, "SELECT * FROM chat_jobs WHERE status IN ('dispatched','awaiting_deploy') AND run_id IS NOT NULL")
    n = 0
    for job in jobs:
        run = c.execute("SELECT * FROM dispatch_runs WHERE id=?", (job["run_id"],)).fetchone()
        if not run or run["status"] not in TERMINAL_RUN:
            continue
        url = run["deliver_url"]
        deployment_detail = ""
        if job["revision_deploy_run_id"] and not url:
            deployment = c.execute("SELECT * FROM deploy_runs WHERE id=?",
                                   (job["revision_deploy_run_id"],)).fetchone()
            if deployment and deployment["status"] == "awaiting_authorization":
                if job["status"] == "dispatched":
                    body = ("成品修改已通过验收。请在项目 #%d 的部署中心授权部署记录 #%d，授权后会更新原网址。"
                            % (deployment["project_id"], deployment["id"]))
                    c.execute("INSERT INTO messages(project_id,role,body,sender) VALUES (?,?,?,?)",
                              (job["project_id"], "assistant", body, "中央总机"))
                    c.execute("UPDATE chat_jobs SET status='awaiting_deploy' WHERE id=?", (job["id"],))
                    n += 1
                continue
            if deployment and deployment["status"] in ("running", "awaiting_verification"):
                continue
            if deployment and deployment["status"] == "success":
                url = deploy.deployed_url(deployment["evidence_json"])
            deployment_detail = "" if url else "原站点更新未通过部署流程，请查看部署记录 #%d。" % job["revision_deploy_run_id"]
            c.execute("UPDATE dispatch_runs SET deliver_url=?, error=? WHERE id=?", (url, deployment_detail, run["id"]))
            result = "成品已完成并上线：%s" % url if url else deployment_detail
            c.execute("UPDATE tasks SET result=? WHERE id=(SELECT MIN(id) FROM tasks WHERE project_id=?)",
                      (result, run["project_id"]))
        ok = run["status"] in ("done", "done_partial")
        echo = (job["user_body"] or "").strip()
        if len(echo) > 120:
            echo = echo[:120] + "…"
        lines = []
        if ok:
            lines.append("任务完成了：%s" % echo)
        else:
            lines.append("任务没能完成（%s）：%s" % (run["status"], echo))
        if url:
            lines.append("交付链接：%s" % url)
        elif deployment_detail:
            lines.append(deployment_detail)
        else:
            lines.append("交付：见“任务调度” run #%d（没有可用的交付链接）。" % run["id"])
        if run["status"] == "done":
            verdict = "通过"
        elif run["status"] == "done_partial":
            verdict = "部分交付（其余待人工）"
        else:
            verdict = "未通过（%s）" % run["status"]
        lines.append("验收：%s；Token 用了 %d / 上限 %d。" % (
            verdict, run["used_tokens"] or 0, run["budget_tokens"] or 0))
        c.execute('INSERT INTO messages(project_id,role,body,sender) VALUES (?,?,?,?)',
                  (job["project_id"], 'assistant', "\n".join(lines), '中央总机'))
        c.execute("UPDATE chat_jobs SET status=? WHERE id=?",
                  ('delivered' if ok else 'failed', job["id"]))
        n += 1
    return n
