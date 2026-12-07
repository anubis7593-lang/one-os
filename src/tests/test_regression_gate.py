"""路线 08 回归门禁测试套件（零 Token，零模型调用）。

抓住问题的测试变永久关卡：下次改动先在隔离环境过了这一关才许上线。
每组测试对应一次真实教训（来源见各组 docstring）；改动 review /
deploy / maf / dispatch 任一模块都必须过这一关。

运行方式（两种布局都支持）：
  门禁布局：pytest -q tests            （workdir 下：tests/ + src/ + fake-fused/）
  开发布局：pytest -q src/tests       （仓库下：src/tests/ + src/）
夹具：同目录 fake-fused/ 是测试替身（call_model 返回固定 OK-TEST），
只在门禁子进程里用，绝不上生产路径。
"""
import asyncio
import os
import sqlite3
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
# src/ 定位：门禁布局 <W>/tests/test_x.py -> <W>/src；开发布局 <D>/src/tests/test_x.py -> <D>/src。
for _c in (_HERE.parent / "src", _HERE.parent):
    if (_c / "review.py").is_file():
        sys.path.insert(0, str(_c.parent))
        break
else:
    raise ImportError("找不到 src/review.py（门禁布局或开发布局都不对）")

os.environ.setdefault("ONE_ENABLE_AI", "yes")
os.environ.setdefault("ONE_FUSED_DIR", str(_HERE / "fake-fused"))
os.environ.setdefault("ONE_TOKEN", "")

from src import deploy, dispatch, maf, review  # noqa: E402

EV2 = ("MAF sequential 已执行：run_id maf-sequential-a2，共 2 条输出，合计 4275 Token；"
       "需求与验收标准分析修订版；输出文件：task-99-maf-sequential.json；"
       "字数：analyst 2610 字、reviewer 701 字")


def _conn():
    """Minimal in-memory DB with the tables submit_task / facts need."""
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""
        CREATE TABLE tasks(id INTEGER PRIMARY KEY, project_id INTEGER, dept TEXT,
            title TEXT, status TEXT, result TEXT, attempts INTEGER,
            review_stage TEXT, assignee TEXT, user_confirm TEXT,
            escalation_rounds INTEGER, stage_fails INTEGER, fail_stage TEXT);
        CREATE TABLE review_records(id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER, stage TEXT, actor_role TEXT, actor_name TEXT,
            verdict TEXT, problems TEXT, evidence TEXT, reasons TEXT,
            changes TEXT, guidance TEXT, reviewer TEXT, cross_dept INTEGER,
            test_failed INTEGER, checks_json TEXT);
        CREATE TABLE employees(id INTEGER PRIMARY KEY, dept TEXT, position TEXT,
            model_id TEXT, state TEXT);
        CREATE TABLE participation(id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id INTEGER, version TEXT, role TEXT, model_id TEXT,
            employee_id INTEGER, position TEXT, evidence TEXT);
        CREATE TABLE deploy_runs(id INTEGER PRIMARY KEY, target_id INTEGER,
            version TEXT, created TEXT, evidence_json TEXT, status TEXT);
        CREATE TABLE deploy_targets(id INTEGER PRIMARY KEY, kind TEXT,
            name TEXT, target_path TEXT);
    """)
    return c


def _mk_task(c, tid, dept="strategy", assignee="产品主管"):
    c.execute(
        "INSERT INTO tasks(id, project_id, dept, title, status, result, attempts,"
        " review_stage, assignee, user_confirm, escalation_rounds, stage_fails, fail_stage)"
        " VALUES (?, 1, ?, '需求与验收标准', 'review', '', 0, 'dept', ?, '', 0, 0, '')",
        (tid, dept, assignee))
    c.commit()
    return dict(c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone())


# ================================================================ A. submit_task 路由
# 教训（run 4 任务 46、run 5 任务 55 两次实测）：质量驳回后的重做直接回到
# 质量，部门审不到新内容，终审必然报“部门审核阶段尚未通过”。修复：
# submit_task 里 rstage 永远 = 'dept'；fail_stage 只用于升级计数。
def test_a1_quality_rejected_resubmit_goes_to_dept():
    c = _conn()
    t = _mk_task(c, 901)
    c.execute("UPDATE tasks SET fail_stage='quality', stage_fails=1 WHERE id=901")
    c.commit()
    t = dict(c.execute("SELECT * FROM tasks WHERE id=901").fetchone())
    review.submit_task(c, t, EV2)
    c.commit()
    row = dict(c.execute("SELECT * FROM tasks WHERE id=901").fetchone())
    sub = c.execute("SELECT stage, verdict FROM review_records WHERE task_id=901"
                    " AND verdict='submit' ORDER BY id DESC LIMIT 1").fetchone()
    assert row["review_stage"] == "dept"
    assert tuple(sub) == ("dept", "submit")


def test_a2_fail_stage_preserved_for_escalation_counting():
    c = _conn()
    t = _mk_task(c, 902)
    c.execute("UPDATE tasks SET fail_stage='quality', stage_fails=1 WHERE id=902")
    c.commit()
    t = dict(c.execute("SELECT * FROM tasks WHERE id=902").fetchone())
    review.submit_task(c, t, EV2)
    c.commit()
    row = dict(c.execute("SELECT * FROM tasks WHERE id=902").fetchone())
    assert row["fail_stage"] == "quality" and row["stage_fails"] == 1


def test_a3_second_submit_bumps_version():
    c = _conn()
    t = _mk_task(c, 903)
    _, v1 = review.submit_task(c, t, EV2)
    c.commit()
    t = dict(c.execute("SELECT * FROM tasks WHERE id=903").fetchone())
    _, v2 = review.submit_task(c, t, EV2 + "修订。")
    c.commit()
    assert (v1, v2) == ("v1", "v2")


# ================================================================ B. secret_scan
# 教训（?v=41 之前）：旧扫描把 'KEY=' + 变量名误报为硬编码密钥，又把
# 跨行匹配当真命中；修复后：值不许跨行、值后须收尾引号、已知占位值放行。
def test_b1_placeholder_value_passes(tmp_path):
    (tmp_path / "a.py").write_text(
        'OPENAI_API_KEY = "placeholder"\n', encoding="utf-8")
    assert deploy.secret_scan(tmp_path) == []


def test_b2_real_secret_flagged(tmp_path):
    # 密钥字面量绝不直接写进随代码发布的文件（否则部署时的 secret_scan
    # 会把本测试文件本身拦下——8138 自部署第 5 步实测）。密钥由片段在运行
    # 时拼出，写进临时文件后再扫：扫的是运行时内容，行为与真密钥一致。
    _key = "sk-proj-" + "AbCdEfGh" + "1234567890abcdef"
    _pw = "hunter2" + "hunter2"
    (tmp_path / "b.py").write_text('api_key = "' + _key + '"\n', encoding="utf-8")
    (tmp_path / "c.py").write_text('password = "' + _pw + '"\n', encoding="utf-8")
    hits = deploy.secret_scan(tmp_path)
    assert len(hits) == 2
    assert any(h.startswith("b.py") for h in hits)
    assert any(h.startswith("c.py") for h in hits)


def test_b3_literal_key_name_without_quoted_value_passes(tmp_path):
    # 'N8N_API_KEY=' 这类字面量（后面是变量或代码，不是引号值）不是密钥。
    (tmp_path / "d.py").write_text(
        "key = os.environ.get('N8N_API_KEY')\n", encoding="utf-8")
    assert deploy.secret_scan(tmp_path) == []


# ================================================================ C. handoff 终止条件
# 教训（3b 重跑 3,061,329 Token 失控）：agent-framework 1.26.0 的
# HandoffBuilder 没有 max_rounds，移交无限循环。修复：按实际移交计数
# 的 termination_condition（默认 3 次），返回 handoff_path=max_rounds。
class _FakeMsg:
    def __init__(self, role, author):
        self.role = role
        self.author_name = author


def _conv(*authors):
    msgs = [_FakeMsg("user", None)]
    for a in authors:
        msgs.append(_FakeMsg("assistant", a))
    return msgs


def test_c1_three_handoffs_stop_at_limit_3():
    cond = maf._handoff_termination_condition(3)
    assert cond(_conv("a", "b", "a", "b")) is True   # 3 次移交
    assert cond(_conv("a", "b", "a")) is False       # 2 次移交
    assert cond(_conv("a")) is False                # 首轮未移交


def test_c2_same_author_repeated_is_not_a_handoff():
    cond = maf._handoff_termination_condition(3)
    assert cond(_conv("a", "a", "a")) is False


def test_c3_limit_1_stops_after_one_handoff():
    cond = maf._handoff_termination_condition(1)
    assert cond(_conv("a", "b")) is True
    assert cond(_conv("a")) is False


# ================================================================ D. _MeteredClient 熔断
# 教训（同 3b 失控）：单次工作流无 Token 上限。修复：_MeteredClient 按
# run 累计 Token/轮次；显式传 max_total_tokens 时达限后下一轮调用根本
# 不发出（不是发出后被拒）。V67: 默认上限 WORKFLOW_MAX_TOKENS 已改为
# None（中央预算是唯一停表），此处 D1/D2 测的是显式上限的熔断机制本身，
# 不是默认值——机制保留，见 test_v67。
class _FakeResp:
    def __init__(self, text="", pt=None, ct=None):
        self.text = text
        self.finish_reason = "stop"
        self.messages = []
        self.usage_details = ({"prompt_tokens": pt, "completion_tokens": ct,
                               "total_tokens": pt + ct} if pt is not None else None)


class _FakeInner:
    def __init__(self, resp):
        self.resp = resp
        self.calls = 0

    async def get_response(self, messages, **kw):
        self.calls += 1
        return self.resp


def test_d1_token_cap_blocks_before_calling():
    m = {"total": 59000, "calls": 0, "turns": 0, "unknown_calls": 0,
         "max_total_tokens": 60000, "turn_limit": None}
    inner = _FakeInner(_FakeResp("ok", 800, 200))
    mc = maf._MeteredClient(inner, "openai/gpt-6.2-sol", "analyst", m)
    asyncio.run(mc.get_response([{"role": "user", "content": "p"}]))
    assert inner.calls == 1 and m["total"] == 60000
    try:
        asyncio.run(mc.get_response([{"role": "user", "content": "p"}]))
        raised = None
    except Exception as e:  # noqa: BLE001
        raised = e
    assert isinstance(raised, maf._WorkflowCapError)
    assert getattr(raised, "capped_at", None) == "token_cap"
    assert inner.calls == 1


def test_d2_turn_cap_blocks_before_calling():
    m = {"total": 0, "calls": 0, "turns": 3, "unknown_calls": 0,
         "max_total_tokens": 60000, "turn_limit": 4}
    inner = _FakeInner(_FakeResp("ok", 100, 50))
    mc = maf._MeteredClient(inner, "openai/gpt-6.2-sol", "analyst", m)
    asyncio.run(mc.get_response([{"role": "user", "content": "p"}]))
    assert inner.calls == 1 and m["turns"] == 4
    try:
        asyncio.run(mc.get_response([{"role": "user", "content": "p"}]))
        raised = None
    except Exception as e:  # noqa: BLE001
        raised = e
    assert isinstance(raised, maf._WorkflowCapError)
    assert getattr(raised, "capped_at", None) == "max_rounds"
    assert inner.calls == 1


# ================================================================ E. T8 部署事实注入
# 教训（T8 三审放行了假回滚点）：计划员凭空写备份点，核对员无据可查。
# 修复：派单时现读生产库最新成功部署记录 + 部署目标注入 ctx；无记录时
# 明说“无部署记录”，绝不编造。
def _facts_db(tmp_path, with_success=True):
    p = tmp_path / "facts.db"
    c = sqlite3.connect(str(p))
    c.executescript("""
        CREATE TABLE deploy_runs(id INTEGER PRIMARY KEY, target_id INTEGER,
            version TEXT, created TEXT, evidence_json TEXT, status TEXT);
        CREATE TABLE deploy_targets(id INTEGER PRIMARY KEY, kind TEXT,
            name TEXT, target_path TEXT);
    """)
    c.execute("INSERT INTO deploy_targets VALUES (1, 'self', 'ONE-OS 自部署', '/root/one-os')")
    if with_success:
        c.execute("INSERT INTO deploy_runs VALUES (7, 1, '20261201-002414',"
                  " '2026-12-01 00:24:14',"
                  " '{\"backup_path\": \"/root/one-os/deploys/1/ONE-OS/backups/20261201-002418\"}', 'success')")
    c.commit()
    c.close()
    return str(p)


def test_e1_success_record_injects_real_version_and_backup(tmp_path):
    ok, text = dispatch._read_prod_deploy_facts(_facts_db(tmp_path))
    assert ok is True
    assert "20261201-002414" in text
    assert "/root/one-os/deploys/1/ONE-OS/backups/20261201-002418" in text
    assert "run 7" in text


def test_e2_no_success_record_says_so_plainly(tmp_path):
    ok, text = dispatch._read_prod_deploy_facts(_facts_db(tmp_path, with_success=False))
    assert ok is True
    assert "无部署记录" in text
    assert "20261201" not in text


def test_e3_plan_mode_injects_non_plan_mode_unchanged(tmp_path):
    db = _facts_db(tmp_path)
    ctx, block = dispatch._plan_task_ctx("用户指令：做 T8", "maf:plan", db)
    assert block is None
    assert "20261201-002414" in ctx
    ctx2, block2 = dispatch._plan_task_ctx("用户指令：做 T1", "maf:sequential", db)
    assert block2 is None
    assert ctx2 == "用户指令：做 T1"


# ================================================================ F. V39 五态结算判定
# 教训（预算 18,446 幻影支出）：成功但用量未知时全额退款，把已花的
# 账抹掉。修复：五态结算——simulated / 未发出 = none；成功 + 用量已知
# = known；成功 + 用量未知 = unknown（保留预留，不退款）；失败默认
# uncertain（不盲目重试）。
def test_f1_settle_states_known_unknown_none():
    assert maf._decide_settle_state(simulated=True) == "none"
    assert maf._decide_settle_state(call_issued=False) == "none"
    assert maf._decide_settle_state(success=True, usage_known=True) == "known"
    assert maf._decide_settle_state(success=True, usage_known=False) == "unknown"


def test_f2_failure_defaults_to_uncertain():
    assert maf._decide_settle_state(success=False) == "uncertain"
    assert maf._decide_settle_state(success=False, error_state="none") == "none"
    assert maf._decide_settle_state(success=False, error_state="uncertain") == "uncertain"
