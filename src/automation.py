"""ONE-OS 自动化接入（n8n）——门禁在前、幂等执行、证据回写、待办账本。

分工（用户 2026-12-02 ~01:15 定，并入 n8n，不建原生调度器）：
- 中央总机是唯一管理中枢：权限、预算、任务状态、人事、项目隔离、审计都在 ONE-OS。
- n8n 只负责定时触发、固定工作流、自动化执行、测试、监控、事件反馈。
- 门禁在前：任何自动化执行先调门禁（权限 + 预算），拿到放行才执行；
  没有放行记录的执行一律拒绝并记账。执行完才回写账本是不允许的。
- AI 调用只走 ONE-OS 模型网关：n8n 工作流里不放任何模型密钥。
- 唯一编号、防重复执行（幂等键）、有限重试、并发限制、异常恢复、停止机制。
- 执行结果 + 真实证据统一回写 ONE-OS 任务账本；没有证据的执行不算完成。
- 多项目独立运行；公共工作流跨项目复用须有“已验证”标记（复用 n8n_templates）。

本模块是纯函数（拿连接 c 干活），不直接碰 HTTP；端点在 main.py。
复用：dispatch.project_budget / dispatch.read_budget（预算）、workflow.event
（事件）、n8n_runs / n8n_links / n8n_events / n8n_templates（已有表）。
零付费模型调用：本模块不调任何模型。
"""
import json
import time
import uuid

from . import dispatch
from .db import get_flag, set_flag
from .workflow import event

MAX_RETRIES = 3
MAX_CONCURRENT_PER_PROJECT = 2
STALE_SECONDS = 3600
ACTIVE_STATUSES = ("pending", "running")

PENDING_CATEGORIES = ("in_progress", "awaiting_decision", "dependency", "paused", "unfinished")
PENDING_STATUSES = ("open", "in_progress", "done", "cancelled", "paused")

# 凭证审计：名字/类型里出现这些词的 n8n 凭证就被标为“疑似模型密钥”。
# 注意：n8n 公共 API 不返回密钥内容，只能核对名称与类型，如实写明。
MODEL_CREDENTIAL_KEYWORDS = (
    "openai", "anthropic", "claude", "gemini", "google-ai", "deepseek",
    "grok", "qwen", "dashscope", "chatgpt", "llm", "model", "relay",
    "ohmycdn", "ohmygpt",
)


def new_run_no():
    return "AUTO-%s-%s" % (time.strftime("%Y%m%d"), uuid.uuid4().hex[:8])


def emergency_stopped(c):
    """统一门禁：全局紧急停止是否启用。旗标读失败（表不存在等）
    视为未停止（get_flag 内已处理）；写端失败由调用方报错，不静默。"""
    return get_flag(c, 'emergency_stop') == '1'


def set_emergency_stop(c, on):
    """开关全局紧急停止。重启后仍保留，须人工解除。"""
    set_flag(c, 'emergency_stop', '1' if on else '0')
    return bool(on)


def _linked(c, project_id, workflow_id):
    """工作流是否已关联到该项目（n8n_links）：门禁的权限项。"""
    return bool(c.execute(
        "SELECT 1 FROM n8n_links WHERE project_id=? AND workflow_id=?",
        (project_id, str(workflow_id))).fetchone())


def _gate_decision(c, project_id, workflow_id, idempotency_key, estimated_tokens=None):
    """只算结论，不写库。返回 (decision, reason, project_budget_dict, global_budget_dict)。
    decision: allow / deny。检查顺序：紧急停止 → 权限（工作流必须已关联
    到该项目，n8n_links）→ 预算（项目剩余 + 全局剩余）→ 并发（项目内同时
    跑的自动化执行上限）。"""
    if emergency_stopped(c):
        return "deny", "紧急停止已启用，暂不执行", None, None
    if not _linked(c, project_id, workflow_id):
        return "deny", "工作流未关联到该项目（无执行权限）", None, None
    pb = dispatch.project_budget(c, project_id)
    gb = dispatch.read_budget()
    if pb["remaining"] <= 0:
        return "deny", "项目预算已用完（已用 %d / 上限 %d）" % (pb["used"], pb["budget_total"]), pb, gb
    if estimated_tokens is not None and int(estimated_tokens) > pb["remaining"]:
        return "deny", "预估用量 %d 超过项目剩余 %d" % (int(estimated_tokens), pb["remaining"]), pb, gb
    if gb.get("total") and int(gb.get("used", 0)) >= int(gb["total"]):
        return "deny", "全局预算已用完（已用 %d / 总额 %d）" % (gb["used"], gb["total"]), pb, gb
    running = c.execute(
        "SELECT COUNT(*) FROM n8n_runs WHERE project_id=? AND workflow_id=? AND status IN ('pending','running')",
        (project_id, str(workflow_id))).fetchone()[0]
    if running >= 1:
        return "deny", "该工作流已有一次执行在跑（同一工作流同时只跑一次）", pb, gb
    total = c.execute(
        "SELECT COUNT(*) FROM n8n_runs WHERE project_id=? AND status IN ('pending','running')",
        (project_id,)).fetchone()[0]
    if total >= MAX_CONCURRENT_PER_PROJECT:
        return "deny", "项目并发已满（同时 %d 个自动化执行，上限 %d）" % (total, MAX_CONCURRENT_PER_PROJECT), pb, gb
    return "allow", "", pb, gb


def _log_gate(c, run_no, project_id, workflow_id, idempotency_key, decision, reason, pb, gb):
    c.execute(
        "INSERT INTO automation_gate_log(run_no,project_id,workflow_id,idempotency_key,"
        "decision,reason,budget_used,budget_total,project_remaining) VALUES (?,?,?,?,?,?,?,?,?)",
        (run_no, project_id, str(workflow_id), idempotency_key, decision, reason[:500],
         int((gb or {}).get("used", 0)), int((gb or {}).get("total", 0)),
         # 路线 06：预算未查时记 NULL，不记 0——0 会被误读为“项目预算已用完”。
         pb["remaining"] if pb else None))


def gate_check(c, project_id, workflow_id, idempotency_key, task_id=None, estimated_tokens=None,
               risk='normal', source='api'):
    """门禁入口。返回 {'decision': allow|deny|duplicate|needs_confirm, 'run_no': ...,
    'reason': ..., 'action': proceed|stop, 'risk': ..., 'source': ...}。
    - duplicate：同一幂等键已有未终结/已终结的执行，不建新执行，直接返回旧执行号。
      但上一轮是 gate_denied 的行不挡路：允许重新过门禁（原行就地重用，门禁日志留两条）。
    - allow/deny：都写门禁日志；allow 建 pending 执行行，deny 建 gate_denied 执行行。
    - needs_confirm：risk='high' 时只现查权限（link），预算/并发留到用户确认时
      现查；建 awaiting_confirm 执行行，不执行。
    - action：n8n 模板 IF 的判据（修 ?v=21 潜伏 bug：端侧先建 pending 行再调
      webhook 时，工作流内部门禁拿同一把 key 得 duplicate，旧模板只认 allow
      就走“已停止”，执行永远跑不起来）。allow → proceed；duplicate 且旧行
      在途（pending/running）→ proceed（继续并回写同一 run_no）；其余 → stop。
      decision 语义不变（回归断言 decision == 'duplicate' 不动）。"""
    key = (idempotency_key or "").strip()
    if not key:
        raise ValueError("幂等键不能为空")
    risk = (risk or "normal").lower()
    if risk not in ("low", "normal", "high"):
        risk = "normal"
    if task_id is not None:
        t = c.execute("SELECT 1 FROM tasks WHERE project_id=? AND id=?",
                      (project_id, task_id)).fetchone()
        if not t:
            raise ValueError("任务不存在于该项目")
    old = c.execute(
        "SELECT * FROM n8n_runs WHERE idempotency_key=? AND idempotency_key<>''",
        (key,)).fetchone()
    if old and (old["project_id"] != project_id or str(old["workflow_id"]) != str(workflow_id)):
        raise ValueError("幂等键与项目或工作流不匹配")
    if old and old["status"] != "gate_denied":
        return {"decision": "duplicate", "run_no": old["run_no"],
                "reason": "幂等键已存在（执行 %s，状态 %s），不重复执行" % (old["run_no"], old["status"]),
                "status": old["status"],
                "action": "proceed" if old["status"] in ACTIVE_STATUSES else "stop",
                "risk": risk, "source": source}
    if risk == "high":
        # 高风险：权限现查（link），预算/并发留到确认时现查。
        if not _linked(c, project_id, workflow_id):
            decision, reason, pb, gb = "deny", "工作流未关联到该项目（无执行权限）", None, None
            status = "gate_denied"
        else:
            decision, reason = "needs_confirm", "高风险操作，等待用户确认"
            pb = dispatch.project_budget(c, project_id)
            gb = dispatch.read_budget()
            status = "awaiting_confirm"
    else:
        decision, reason, pb, gb = _gate_decision(c, project_id, workflow_id, key, estimated_tokens)
        status = "pending" if decision == "allow" else "gate_denied"
    run_no = new_run_no()
    gate_json = json.dumps({"decision": decision, "reason": reason,
                            "project_remaining": pb["remaining"] if pb else None,
                            "global_used": gb.get("used", 0) if gb else 0,
                            "global_total": gb.get("total", 0) if gb else 0,
                            "risk": risk, "source": source},
                           ensure_ascii=False)
    if old:
        # 上一轮被门禁拒绝：原行就地重用，不留两条执行记录。
        c.execute("UPDATE n8n_runs SET run_no=?,workflow_id=?,status=?,gate_json=?,evidence='',"
                  "execution_id='',last_error=?,updated=CURRENT_TIMESTAMP WHERE id=?",
                  (run_no, str(workflow_id), status,
                   gate_json, "" if status in ("pending", "awaiting_confirm") else reason[:500], old["id"]))
    else:
        c.execute(
            "INSERT INTO n8n_runs(project_id,workflow_id,run_no,idempotency_key,gate_json,"
            "trigger,status,attempts,max_retries,last_error) VALUES (?,?,?,?,?,'automation',?,0,?,?)",
            (project_id, str(workflow_id), run_no, key, gate_json,
             status, MAX_RETRIES,
             "" if status in ("pending", "awaiting_confirm") else reason[:500]))
    _log_gate(c, run_no, project_id, workflow_id, key, decision, reason, pb, gb)
    event(c, project_id, "自动化门禁：工作流 %s %s（执行 %s）%s"
          % (workflow_id, {"allow": "放行", "deny": "拒绝", "needs_confirm": "待确认"}[decision], run_no,
             ("：" + reason) if reason else ""))
    return {"decision": decision, "run_no": run_no, "reason": reason,
            "project_remaining": pb["remaining"] if pb else None,
            "global_used": gb.get("used", 0) if gb else 0,
            "global_total": gb.get("total", 0) if gb else 0,
            "action": "proceed" if decision == "allow" else "stop",
            "risk": risk, "source": source}


def confirm_run(c, run_no):
    """用户确认高风险执行：重跑门禁（预算/并发现查）。通过 → pending
    （gate_json 决策改为 allow，之后回写按 allow 走）；不通过 → gate_denied
    + 原因。只接受 awaiting_confirm 的行。"""
    r = get_run(c, run_no)
    if r["status"] != "awaiting_confirm":
        raise ValueError("该执行不在等待确认（当前：%s）" % r["status"])
    gate = json.loads(r["gate_json"] or "{}")
    decision, reason, pb, gb = _gate_decision(c, r["project_id"], r["workflow_id"],
                                              r["idempotency_key"])
    if decision != "allow":
        gate["decision"] = "deny"
        gate["reason"] = reason
        # 拒绝结论必须落库：调用方（端点）随后抛 422 会回滚当前事务，
        # 故用独立连接写（沿用 auto_trigger 的 c2 模式），再抛错。
        from .db import db as _db
        with _db() as _c2:
            _c2.execute("UPDATE n8n_runs SET status='gate_denied',gate_json=?,last_error=?,"
                        "updated=CURRENT_TIMESTAMP WHERE run_no=?",
                        (json.dumps(gate, ensure_ascii=False), reason[:500], run_no))
            _log_gate(_c2, run_no, r["project_id"], r["workflow_id"], r["idempotency_key"],
                      "deny", "用户确认时复查未通过：" + reason, pb, gb)
            event(_c2, r["project_id"], "自动化门禁：执行 %s 用户确认时复查未通过：%s" % (run_no, reason))
        raise ValueError("确认时门禁复查未通过：" + reason)
    gate["decision"] = "allow"
    gate["reason"] = ""
    gate["confirmed"] = True
    c.execute("UPDATE n8n_runs SET status='pending',gate_json=?,last_error='',"
              "updated=CURRENT_TIMESTAMP WHERE run_no=?",
              (json.dumps(gate, ensure_ascii=False), run_no))
    _log_gate(c, run_no, r["project_id"], r["workflow_id"], r["idempotency_key"],
              "allow", "用户确认后放行", pb, gb)
    event(c, r["project_id"], "自动化门禁：执行 %s 用户确认后放行" % run_no)
    return dict(get_run(c, run_no))


def get_run(c, run_no):
    r = c.execute("SELECT * FROM n8n_runs WHERE run_no=?", (run_no,)).fetchone()
    if not r:
        raise LookupError("执行不存在：%s" % run_no)
    return r


def list_runs(c, project_id, limit=20):
    return [dict(r) for r in c.execute(
        "SELECT * FROM n8n_runs WHERE project_id=? AND trigger='automation' "
        "ORDER BY id DESC LIMIT ?", (project_id, max(1, min(int(limit), 100))))]


def complete_run(c, run_no, status, evidence, execution_id=None, task_id=None):
    """n8n 执行结果回写。没有放行记录（gate 不是 allow）的执行一律拒绝；
    success 必须带真实证据（空证据不算完成）；失败也要带证据/原因。
    回写：执行行 + n8n_events + events，关联任务时再写 task_history。"""
    r = get_run(c, run_no)
    gate = json.loads(r["gate_json"] or "{}")
    if gate.get("decision") != "allow":
        raise ValueError("该执行未经门禁放行（门禁结论：%s），拒绝回写" % (gate.get("decision") or "无记录"))
    if r["status"] not in ACTIVE_STATUSES:
        raise ValueError("该执行不在进行中（当前：%s），不能回写" % r["status"])
    if status not in ("success", "failed"):
        raise ValueError("回写状态只能是 success 或 failed")
    ev = (evidence or "").strip()
    if not ev:
        raise ValueError("回写必须带真实证据（空证据不算完成）")
    if task_id is not None:
        t = c.execute("SELECT 1 FROM tasks WHERE project_id=? AND id=?",
                      (r["project_id"], task_id)).fetchone()
        if not t:
            raise ValueError("任务不存在于该项目")
    c.execute("UPDATE n8n_runs SET status=?,evidence=?,execution_id=?,last_error='',finished=CURRENT_TIMESTAMP,"
              "updated=CURRENT_TIMESTAMP WHERE run_no=?",
              (status, ev[:4000], str(execution_id or r["execution_id"] or ""), run_no))
    c.execute("INSERT INTO n8n_events(project_id,kind,workflow_id,detail) VALUES (?,?,?,?)",
              (r["project_id"], "completed" if status == "success" else "failed",
               r["workflow_id"], "自动化执行 %s %s：%s" % (run_no, status, ev[:500])))
    event(c, r["project_id"], "自动化执行 %s %s：%s" % (run_no, "完成" if status == "success" else "失败", ev[:200]))
    if task_id is not None:
        c.execute("INSERT INTO task_history(task_id,action,evidence) VALUES (?,?,?)",
                  (task_id, "n8n_automation",
                   "自动化执行 %s %s：%s" % (run_no, status, ev[:2000])))
    return dict(get_run(c, run_no))


def cancel_run(c, run_no):
    """停止机制：进行中的执行可取消；已终结的不能取消。"""
    r = get_run(c, run_no)
    if r["status"] not in ACTIVE_STATUSES:
        raise ValueError("该执行不在进行中（当前：%s），不能取消" % r["status"])
    c.execute("UPDATE n8n_runs SET status='cancelled',finished=CURRENT_TIMESTAMP,"
              "updated=CURRENT_TIMESTAMP WHERE run_no=?", (run_no,))
    event(c, r["project_id"], "自动化执行 %s 已取消" % run_no)
    return dict(get_run(c, run_no))


def retry_run(c, run_no):
    """有限重试：只对 failed/error 的执行；attempts < max_retries（默认 3）才行。
    重试前重新过门禁（预算/并发）：不过就拒绝，不烧新的执行。"""
    r = get_run(c, run_no)
    if r["status"] not in ("failed", "error"):
        raise ValueError("只有失败的执行能重试（当前：%s）" % r["status"])
    if int(r["attempts"] or 0) >= int(r["max_retries"] or MAX_RETRIES):
        raise ValueError("已达重试上限（%d 次），不再重试" % int(r["max_retries"] or MAX_RETRIES))
    decision, reason, pb, gb = _gate_decision(c, r["project_id"], r["workflow_id"],
                                              r["idempotency_key"])
    if decision != "allow":
        raise ValueError("重试门禁未通过：" + reason)
    gate_json = json.dumps({"decision": "allow", "reason": "",
                            "project_remaining": pb["remaining"] if pb else 0,
                            "global_used": gb.get("used", 0) if gb else 0,
                            "global_total": gb.get("total", 0) if gb else 0},
                           ensure_ascii=False)
    c.execute("UPDATE n8n_runs SET status='pending',attempts=attempts+1,gate_json=?,"
              "evidence='',finished='',updated=CURRENT_TIMESTAMP WHERE run_no=?",
              (gate_json, run_no))
    _log_gate(c, run_no, r["project_id"], r["workflow_id"], r["idempotency_key"],
              "allow", "重试第 %d 次" % (int(r["attempts"] or 0) + 1), pb, gb)
    event(c, r["project_id"], "自动化执行 %s 重试第 %d 次（已重新过门禁）"
          % (run_no, int(r["attempts"] or 0) + 1))
    return dict(get_run(c, run_no))


def reconcile_stale_runs():
    """启动对账：服务重启时，把卡在 running/pending 超过 1 小时的自动化执行
    标为 interrupted（诚实：它没有完成），并写事件；不然并发槽永远占着。
    返回处理条数。只动 trigger='automation' 的行，不碰 review-tests 的旧行。"""
    from .db import db as _db
    with _db() as c:
        stale = c.execute(
            "SELECT run_no,project_id FROM n8n_runs WHERE trigger='automation' "
            "AND status IN ('pending','running') "
            "AND created < datetime('now','-%d seconds')" % STALE_SECONDS).fetchall()
        for r in stale:
            c.execute("UPDATE n8n_runs SET status='interrupted',"
                      "last_error='服务重启，自动化执行中断（未完成）',"
                      "finished=CURRENT_TIMESTAMP,updated=CURRENT_TIMESTAMP WHERE run_no=?",
                      (r["run_no"],))
            event(c, r["project_id"], "自动化执行 %s 因服务重启中断（未完成）" % r["run_no"])
        return len(stale)


# ---- 统一待办任务账本 ----
# 种子清单：~/workspace/one-os-debug/pending-ledger-seed.md（23 项，2026-12-02 01:17 编制）。
# 顺序规则：先做完目前能完成的（E01–E08 → n8n 接入），再做被跳过的；
# 被跳过项的卡点不变（多为等他定），只是不再遗忘。状态跟踪直到完成/取消/明确暂停。
PENDING_SEED = [
    ("E01–E08 进化引擎（规则审计、自主纠错、流程优化、能力评估、代码研发、成本优化、独立验收、版本升级）",
     "coordinator 已建成并上线 ?v=20；程序测试零付费调用", "in_progress", "done", "seed#1"),
    ("自动化接入 n8n（10 条分工规则）",
     "已定并入 n8n；本次建造中；含待办任务账本本身", "in_progress", "in_progress", "seed#2"),
    ("n8n 16/16 测试覆盖核查",
     "随 n8n 建造核查：真实执行、重复触发、预算超限、权限拦截、服务重启、失败恢复；没验证的不标通过", "in_progress", "in_progress", "seed#3"),
    ("自动派单第 9 轮真实验证",
     "4 个选项已给（再跑一轮 15 万上限 / 先停复盘 / 直接上线 / 给 1 号自己跑），等他选；8 轮 0 交付", "awaiting_decision", "open", "seed#4"),
    ("L1997 爬取范围",
     "需他定品牌/品类或前 N 鞋款；12,078 件全下要 40GB+，没定不敢动", "awaiting_decision", "open", "seed#5"),
    ("szwego 图片范围 + 标题清理",
     "keepers-only 首图约 30.4GB，全图 261.4GB；12 月 30 日复筛", "awaiting_decision", "open", "seed#6"),
    ("动态站 staging 验收",
     "等他手机上看完给 verdict；他更喜欢旧静态布局，未经他同意不切 live", "awaiting_decision", "open", "seed#7"),
    ("LV Trainer Maxi 29 款发布 + 尺码",
     "胖墩墩 = LV Trainer Maxi 已验证，等他定发布", "awaiting_decision", "open", "seed#8"),
    ("4 个空品牌格（Versace / YSL / Loro Piana / Maison Margiela）",
     "其他品牌只有诚实空态，无编造产品", "awaiting_decision", "open", "seed#9"),
    ("ONE-OS 首屏视觉确认",
     "等他手机上看", "awaiting_decision", "open", "seed#12"),
    ("相册 tile-swap 路线",
     "方案未定", "awaiting_decision", "open", "seed#14"),
    ("8 名主管资格不足",
     "种子标签数据问题，修法是经考试记真实资格；依赖招聘考试跑起来", "dependency", "open", "seed#16"),
    ("统一背景 30 张测试",
     "他 2026-11-25 说“先别制作这个。我考虑一下”，重启只等他一句话", "paused", "paused", "seed#17"),
    ("WeCatalog 自动同步",
     "cron 已停用（2026-11-27），等他重启；与 szwego 一次性爬取不是一回事", "paused", "paused", "seed#18"),
    ("自回滚验证",
     "部署中心自回滚路径从未验证过", "unfinished", "open", "seed#19"),
    ("交付 URL 手机打不开",
     "派单交付地址是 127.0.0.1，无 nginx 代理，需加 location", "unfinished", "open", "seed#20"),
    ("手动“调用 AI”不走项目预算",
     "已闭合：?v=22 给 ask/maf 加项目预算预查（gateway._precheck），?v=23 FIX-1 给 Codex 补同一预查；三路共用同一 choke 点", "unfinished", "done", "seed#21"),
    ("取消与进行中 Codex 重叠窗口",
     "驱动不在 _review_loop 与 poll_deploy 内检查 _cancelled", "unfinished", "open", "seed#22"),
    ("生产 review_records 仍 0",
     "三段流程从未在生产库走过", "unfinished", "open", "seed#23"),
]


def seed_pending_tasks(c):
    """账本空时才写入 19 项种子；已有数据时不动（幂等，可反复调用）。返回写入条数。"""
    n = c.execute("SELECT COUNT(*) FROM pending_tasks").fetchone()[0]
    if n:
        return 0
    for title, detail, category, status, ref in PENDING_SEED:
        c.execute("INSERT INTO pending_tasks(title,detail,category,status,source,ref) "
                  "VALUES (?,?,?,?,'seed',?)", (title, detail, category, status, ref))
    return len(PENDING_SEED)


def list_pending(c, status=None, category=None, project_id=None):
    q = "SELECT * FROM pending_tasks WHERE 1=1"
    args = []
    if status:
        q += " AND status=?"; args.append(status)
    if category:
        q += " AND category=?"; args.append(category)
    if project_id is not None:
        q += " AND project_id=?"; args.append(project_id)
    q += " ORDER BY CASE status WHEN 'in_progress' THEN 0 WHEN 'open' THEN 1 WHEN 'paused' THEN 2 ELSE 3 END, id"
    return [dict(r) for r in c.execute(q, args)]


def pending_stats(c):
    by_status = {r["status"]: r["n"] for r in c.execute(
        "SELECT status,COUNT(*) n FROM pending_tasks GROUP BY status")}
    by_category = {r["category"]: r["n"] for r in c.execute(
        "SELECT category,COUNT(*) n FROM pending_tasks GROUP BY category")}
    total = c.execute("SELECT COUNT(*) FROM pending_tasks").fetchone()[0]
    open_n = sum(v for k, v in by_status.items() if k in ("open", "in_progress"))
    return {"total": total, "open": open_n, "by_status": by_status, "by_category": by_category}


def set_pending_status(c, tid, status):
    if status not in PENDING_STATUSES:
        raise ValueError("未知状态：%s" % status)
    r = c.execute("SELECT * FROM pending_tasks WHERE id=?", (tid,)).fetchone()
    if not r:
        raise ValueError("待办不存在")
    c.execute("UPDATE pending_tasks SET status=?,updated=CURRENT_TIMESTAMP WHERE id=?",
              (status, tid))
    return dict(c.execute("SELECT * FROM pending_tasks WHERE id=?", (tid,)).fetchone())


def add_pending(c, title, detail="", category="unfinished", project_id=None):
    if category not in PENDING_CATEGORIES:
        raise ValueError("未知分类：%s" % category)
    title = (title or "").strip()
    if not title:
        raise ValueError("标题不能为空")
    cur = c.execute("INSERT INTO pending_tasks(title,detail,category,status,source,project_id) "
                    "VALUES (?,?,?,'open','manual',?)", (title, detail, category, project_id))
    row = c.execute("SELECT * FROM pending_tasks WHERE id=?",
                    (cur.lastrowid,)).fetchone()
    return dict(row)


# ---- n8n 凭证审计（规则 5） ----
def audit_credentials(client):
    """列出 n8n 里的凭证（只取名称与类型；公共 API 本来就不返回密钥内容）。
    名字/类型命中模型关键词的标 suspicious，并如实说明审计的边界：
    只能证明“没有登记为模型类型的凭证”，不能证明 n8n 工作流节点里
    没有人手写进节点的密钥——节点内嵌密钥要靠工作流定义检查（见 gated
    模板：模板里不含任何密钥字段，工作流创建时也不写凭证）。"""
    data = client.list_credentials()
    items = data.get("data") if isinstance(data, dict) else None
    out = []
    for it in items or []:
        name = str(it.get("name") or "")
        typ = str(it.get("type") or "")
        hay = (name + " " + typ).lower()
        suspicious = any(k in hay for k in MODEL_CREDENTIAL_KEYWORDS)
        out.append({"id": str(it.get("id") or ""), "name": name, "type": typ,
                    "suspicious": suspicious})
    return {"credentials": out,
            "suspicious": [x for x in out if x["suspicious"]],
            "note": "n8n 公共 API 不返回凭证密钥内容；本次只核对了凭证名称与类型。"
                    "工作流节点内嵌密钥不在此列，须另查工作流定义。"}
