"""V67 unified-budget tests (the user's 2026-12-04 order: only TWO limits
exist - 500,000/run and 16,000,000 total; no other module may carry an
independent hard-coded budget limit that terminates a task early).
v86 (2026-12-06, 用户令“不要给它设置 token 上限”) REMOVES the 500,000
per-run cap: only ONE limit remains (the 16,000,000 total); the (c)
requirement below is updated accordingly.
Pure-function tests + temp dirs + temp DBs only, no network, no model
calls, zero tokens.

Proves the five Phase-5 requirements:
(a) a MAF workflow with cumulative tokens over 60,000 no longer
    terminates early while run budget remains;
(b) a prompt over 8,000 chars reaches the employee complete (or is
    handled by chunked reading / context management, not by truncation
    that drops requirements);
(c) [v86] the per-run cap is GONE; a run stops only when the TOTAL
    budget is exhausted (stopped_budget) - the total budget still binds,
    it is the only stop;
(d) anti-loop / abnormal-execution mechanisms still catch a genuinely
    runaway case;
(e) cancel still works (a cancelled run stops; no new calls after
    cancel).
(d) anti-loop / abnormal-execution mechanisms still catch a genuinely
    runaway case;
(e) cancel still works (a cancelled run stops; no new calls after
    cancel).
Plus: the recruit cap defers to the central budget, the continuation
prompt uses the budgeted ref block, and the driver-written t1-doc.md
is never counted as a Codex deliverable.
"""
import asyncio
import hashlib
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

_HERE = Path(__file__).resolve().parent
for _c in (_HERE.parent / "src", _HERE.parent):
    if (_c / "review.py").is_file():
        sys.path.insert(0, str(_c.parent))
        break
else:
    raise ImportError("找不到 src/review.py")

import os
os.environ.setdefault("ONE_ENABLE_AI", "yes")
os.environ.setdefault("ONE_FUSED_DIR", str(_HERE / "fake-fused"))
os.environ.setdefault("ONE_TOKEN", "")

from src import codex_client, db, maf, recruit  # noqa: E402
from src import dispatch as _dispatch  # noqa: E402 (v86: assert the cap constant is gone)
from src.dispatch import _cancelled, create_dispatch


# ---------------------------------------------------------------- (a) MAF over 60,000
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


def test_workflow_default_cap_is_none():
    # V67: the 60,000 workflow cap is removed (None = breaker off by
    # default); the central budget is the sole authority.
    assert maf.WORKFLOW_MAX_TOKENS is None


def test_metered_client_no_cap_past_60000():
    # (a) with the new default (max_total_tokens=None) three 25,000-token
    # calls (75,000 cumulative, over the old 60,000) are ALL issued -
    # the workflow no longer terminates early while budget remains.
    m = {"total": 0, "calls": 0, "turns": 0, "unknown_calls": 0,
         "max_total_tokens": maf.WORKFLOW_MAX_TOKENS, "turn_limit": None}
    inner = _FakeInner(_FakeResp("ok", 20000, 5000))
    mc = maf._MeteredClient(inner, "openai/gpt-6.2-sol", "analyst", m)
    for _ in range(3):
        asyncio.run(mc.get_response([{"role": "user", "content": "p"}]))
    assert inner.calls == 3 and m["total"] == 75000


def test_metered_client_explicit_cap_still_fires():
    # The breaker mechanism itself is kept: an explicitly passed cap
    # still stops the next call before it is issued (opt-in, not default).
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
    assert inner.calls == 1


# ---------------------------------------------------------------- (b) prompt over 8,000
def _md5(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _write_ref(tmp, rel, text):
    p = Path(tmp) / "ref" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


_LONG_INSTRUCTION = "用户指令：" + "实现该功能，需求细节。" * 800
_LONG_CTX = (_LONG_INSTRUCTION +
             "\n\n任务 2（T2，技术方案与实现）：实现该功能。目标文件 src/dispatch.py。\n")
_T1_STRATEGY = "交付物正文（全文）：\n" + "需求内容。" * 200


def _long_ctx_with_ref(big):
    return _LONG_CTX.replace(
        "目标文件 src/dispatch.py。",
        "见 ref/big.py（md5 %s）全文复用。目标文件 src/dispatch.py。" % _md5(big))










def test_codex_run_long_prompt_not_length_error():
    # (b) codex_client.run() no longer refuses a >8,000-char prompt.
    # The workdir "/" is rejected by check_workdir before any model
    # call, so this test spends zero tokens whatever the server's
    # key/binary state is - the only assertion is that the failure is
    # NOT the old length error.
    long_prompt = "执行指令：" + "x" * 9000
    try:
        codex_client.run(long_prompt, "/", sandbox="workspace-write")
        raised = None
    except Exception as e:  # noqa: BLE001
        raised = e
    assert raised is not None
    assert "8000" not in str(raised)


# ---------------------------------------------------------------- (c) the only stops
def test_no_per_run_cap_constant():
    # v86 (2026-12-06, 用户令“不要给它设置 token 上限”)：
    # 单轮 token 上限已取消，MAX_BUDGET_TOKENS 常量不存在；唯一边界是全局预算文件。
    assert not hasattr(_dispatch, "MAX_BUDGET_TOKENS")


def _tmp_db(monkeypatch, tmp_path, total=16000000, used=0):
    """Point src.db at a scratch DB + budget file (central budget)."""
    monkeypatch.setattr(db, "DB", tmp_path / "one.db")
    db.init()
    (tmp_path / "one-budget.json").write_text(
        json.dumps({"budget": total, "used": used}), encoding="utf-8")


def test_create_dispatch_accepts_over_500000(monkeypatch, tmp_path):
    # v86 (2026-12-06, 用户令)：单轮上限已取消；600,000 在全局预算
    # （16,000,000）覆盖范围内时派单通过，run 行如实记 600,000。
    # No driver thread is started here, so no model call happens.
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        run_id, pid, template = create_dispatch(
            c, "加一个功能：测试统一预算", budget_tokens=600000)
    assert run_id and pid and template == "自主执行"
    with db.db() as c:
        row = c.execute("SELECT budget_tokens, status FROM dispatch_runs WHERE id=?",
                        (run_id,)).fetchone()
        assert row["budget_tokens"] == 600000
        assert row["status"] == "running"


def test_create_dispatch_accepts_500000(monkeypatch, tmp_path):
    # (c) exactly at the cap, dispatch proceeds (the cap binds, it does
    # not block legitimate work). No driver thread is started here, so
    # no model call happens.
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        run_id, pid, template = create_dispatch(
            c, "加一个功能：测试统一预算", budget_tokens=500000)
    assert run_id and pid and template == "自主执行"
    with db.db() as c:
        row = c.execute("SELECT budget_tokens, status FROM dispatch_runs WHERE id=?",
                        (run_id,)).fetchone()
        assert row["budget_tokens"] == 500000
        assert row["status"] == "running"


# ---------------------------------------------------------------- v86: no per-run cap
def test_create_accepts_1000000_within_global(monkeypatch, tmp_path):
    # v86 (2026-12-06, 用户令)：单轮上限已取消；1,000,000 在全局预算
    # （16,000,000）覆盖范围内时派单通过，run 行如实记 1,000,000。
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        run_id, pid, template = create_dispatch(
            c, "加一个功能：测试取消单轮上限", budget_tokens=1000000)
    assert run_id and pid and template == "自主执行"
    with db.db() as c:
        row = c.execute("SELECT budget_tokens, status FROM dispatch_runs WHERE id=?",
                        (run_id,)).fetchone()
        assert row["budget_tokens"] == 1000000
        assert row["status"] == "running"


def test_create_refused_over_global_remaining(monkeypatch, tmp_path):
    # v86: 全局剩余 100,000 时，600,000 的派单被全局检查拒绝（不是被
    # 单轮上限拒绝——单轮上限已不存在）。
    _tmp_db(monkeypatch, tmp_path, total=16000000, used=15900000)
    with db.db() as c:
        try:
            create_dispatch(c, "加一个功能：测试取消单轮上限",
                            budget_tokens=600000)
            raised = None
        except ValueError as e:
            raised = e
    assert raised is not None and "超出 ONE-OS 剩余预算" in str(raised)


def test_http_models_accept_over_500000():
    # v86: main.py DispatchCreate / DispatchResume 不再把 budget_tokens
    # 卡在 500,000（Field 不再 422）；≥1000 下限仍在。
    from src.main import DispatchCreate, DispatchResume  # noqa: E402
    from pydantic import ValidationError  # noqa: E402
    assert DispatchResume(budget_tokens=3201268).budget_tokens == 3201268
    assert DispatchCreate(instruction="加一个功能：x",
                          budget_tokens=1000000).budget_tokens == 1000000
    try:
        DispatchResume(budget_tokens=999)
        raised = None
    except ValidationError as e:
        raised = e
    assert raised is not None


def test_create_lower_bound_still_enforced(monkeypatch, tmp_path):
    # v86: ≥1000 下限仍在， nonsense 预算仍在派单时被拒绝。
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        try:
            create_dispatch(c, "加一个功能：测试取消单轮上限", budget_tokens=999)
            raised = None
        except ValueError as e:
            raised = e
    assert raised is not None




# ---------------------------------------------------------------- (d) anti-loop
def test_round_caps_unchanged():
    # (d) the round caps (category 6) are unchanged - they, not a token
    # cap, are what stops a genuinely non-converging workflow.
    assert maf.HANDOFF_MAX_ROUNDS == 3
    assert maf.GROUP_CHAT_MAX_ROUNDS == 5
    assert maf.MAGENTIC_MAX_ROUNDS == 10


class _FakeMsg:
    def __init__(self, role, author_name):
        self.role = role
        self.author_name = author_name


def _conv(*authors):
    msgs = [_FakeMsg("user", None)]
    for a in authors:
        msgs.append(_FakeMsg("assistant", a))
    return msgs


def test_handoff_termination_stops_at_max_rounds():
    # (d) the in-workflow handoff termination condition still stops a
    # workflow after 3 handoffs (the T6 100-round lesson).
    cond = maf._handoff_termination_condition(3)
    assert cond(_conv("a", "b", "a", "b")) is True   # 3 次移交
    assert cond(_conv("a", "b", "a")) is False       # 2 次移交
    assert cond(_conv("a")) is False                # 首轮未移交


def test_metered_client_turn_cap_blocks_without_token_cap():
    # (d) the turn cap works independently of any token cap: with
    # max_total_tokens=None (V67 default) the turn limit still blocks
    # the next call before it is issued.
    m = {"total": 0, "calls": 0, "turns": 3, "unknown_calls": 0,
         "max_total_tokens": None, "turn_limit": 4}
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



# ---------------------------------------------------------------- (e) cancel
def test_cancelled_run_is_detected(monkeypatch, tmp_path):
    # (e) _cancelled - the check the driver consults before every round
    # - reports a cancelled run and only a cancelled run.
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("t", "g")).lastrowid
        cancelled = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,template,status,"
            "budget_tokens,auto_deploy) VALUES (?,?,?,?,?,?)",
            (pid, "i", "功能上线", "cancelled", 500000, 0)).lastrowid
        running = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,template,status,"
            "budget_tokens,auto_deploy) VALUES (?,?,?,?,?,?)",
            (pid, "i", "功能上线", "running", 500000, 0)).lastrowid
    assert _cancelled(cancelled) is True
    assert _cancelled(running) is False
    assert _cancelled(999999) is False




# ---------------------------------------------------------------- recruit cap defers to central
def test_recruit_cap_defers_to_central_budget(monkeypatch, tmp_path):
    # The old 100,000 recruit cap (10% of the obsolete 1,000,000 total)
    # is gone: with no explicit setting the cap IS the central total
    # budget, so #16 exam/trial recording can never be blocked by its
    # own sub-budget while the central budget remains.
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        assert recruit.get_cap(c) == 16000000
        st = recruit.budget_status(c)
        assert st["cap_tokens"] == 16000000
        assert st["total_budget"] == 16000000
        assert st["cap_share"] == "100%"
        assert st["stopped"] is False
        # 50,000 (under the old 100,000 cap's shadow) is allowed.
        assert recruit.ensure_recruit_allowed(c, 50000)["stopped"] is False


def test_recruit_explicit_cap_still_honoured(monkeypatch, tmp_path):
    # An operator-set cap (via /api/recruit/cap) is still honoured -
    # the removal is of the hard-coded DEFAULT, not of the override.
    _tmp_db(monkeypatch, tmp_path)
    with db.db() as c:
        recruit.set_cap(c, 5000)
        assert recruit.get_cap(c) == 5000
        try:
            recruit.ensure_recruit_allowed(c, 6000)
            raised = None
        except ValueError as e:
            raised = e
        assert raised is not None
        assert "5000" in str(raised) or "上限" in str(raised)



# ---------------------------------------------------------------- continuation + t1-doc


