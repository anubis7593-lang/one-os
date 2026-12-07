"""Microsoft Agent Framework thin adapter for ONE-OS.

One MAF Agent, one task, one relay call. No tools, no loops, no
migration of the switchboard: the fused switchboard stays the only
dispatcher. MAF is a code library (agent-framework 1.26.0), not a
service, so "connected" here means the SDK is installed in ONE-OS's
venv, its Chat Completions client can be built against the relay,
and a probe call returns real text.

Config reuses gateway.py's fused loader (OHMYGPT_BASE_URL /
OHMYGPT_API_KEY from /root/vega-store/.env, server-side only).
The key never enters ONE-OS files, logs or the browser.
Spend is counted like gateway.ask(): budget reserve/settle around
the call and a fused.log_call ledger entry (role "maf"), so the
cost shows up in /api/stats/costs.
"""
import asyncio
import json
import os
import re
from datetime import datetime, timezone

from . import gateway


class MafError(Exception):
    pass


class MafNotConfigured(MafError):
    pass


class _WorkflowCapError(MafError):
    """工作流在上限处被截停（轮次上限或 Token 熔断）。与普通编排失败
    不同：这不是可重试的偶发失败——原样重跑只会再次撞上限（T6 首轮
    失控后驱动重跑一次是运气好才收敛）。capped_at 为 "max_rounds"
    或 "token_cap"。run_mode 把它转成带 non_retryable=True 的
    MafError，驱动层凭此拦下重试（见 dispatch.py）。
    注意：它虽然是 MafError 的子类，但 run_mode 的工作流执行段
    必须先于通用的 except MafError 分支捕获它（先结算、再转义），
    否则预留会漏结算。"""

    def __init__(self, message, capped_at):
        super().__init__(message)
        self.capped_at = capped_at
        self.non_retryable = True


_PACKAGE = "agent-framework"
_INSTRUCTIONS = ("你是 ONE OS 的文本助手。只回答当前问题；没有工具执行"
                 "权限，不得声称已执行代码、部署或测试。")


def _load_config():
    """(fused, base_url, api_key) from the fused loader. Never logs the key."""
    fused = gateway._load_fused()
    env = fused.load_env(fused.ENV_PATH)
    base_url = (env.get("OHMYGPT_BASE_URL") or "").strip()
    key = (env.get("OHMYGPT_API_KEY") or "").strip()
    return fused, base_url, key


def _maf_version():
    try:
        import agent_framework
        return getattr(agent_framework, "__version__", "unknown")
    except Exception:
        return None


def status():
    """No-call check: importable + client constructible + relay env present."""
    version = _maf_version()
    if version is None:
        return {"status": "not_configured", "package": None,
                "detail": "未安装 agent-framework（ONE-OS venv 中缺失）"}
    try:
        fused, base_url, key = _load_config()
    except gateway.GatewayError as e:
        return {"status": "error", "package": version, "detail": "融合总机加载失败：%s" % e}
    except OSError as e:
        # 路线 02 FIX-4：env 文件缺失/不可读时不要 500，返回 error 状态。
        # （调试桩 ENV_PATH 硬编码本机路径时曾在 8108 上 500。）
        return {"status": "error", "package": version, "detail": "融合总机配置读取失败：%s" % e}
    if not base_url or not key:
        return {"status": "not_configured", "package": version,
                "detail": "缺少服务器端配置（OHMYGPT_BASE_URL/OHMYGPT_API_KEY）"}
    try:
        from agent_framework_openai import OpenAIChatCompletionClient
        from openai import AsyncOpenAI
        OpenAIChatCompletionClient(
            model="openai/gpt-6.2-sol", api_key="placeholder", base_url=base_url,
            async_client=AsyncOpenAI(api_key="placeholder", base_url=base_url,
                                     timeout=120.0, max_retries=0))
    except Exception as e:
        return {"status": "error", "package": version,
                "detail": "MAF 客户端无法构造：%s" % e}
    try:
        models, default = gateway.list_models()
    except gateway.GatewayError:
        models, default = [], "openai/gpt-6.2-sol"
    return {"status": "configured", "package": version,
            "default_model": default, "models": models,
            "detail": "已接入 · agent-framework %s · Chat Completions 客户端" % version}


def _usage_from(response):
    """Extract {prompt_tokens, completion_tokens, total_tokens} from an
    AgentResponse, tolerating the SDK's dict-like UsageDetails and the
    raw value. Missing fields stay absent (ledger tolerates nulls).
    Note: agent-framework names usage keys input/output/total_token_count,
    not the OpenAI prompt/completion/total_tokens names."""
    out = {}
    _KEYS = (("prompt_tokens", "prompt_tokens", "input_token_count"),
             ("completion_tokens", "completion_tokens", "output_token_count"),
             ("total_tokens", "total_tokens", "total_token_count"))

    def _take(obj):
        if obj is None:
            return
        for std, openai_name, maf_name in _KEYS:
            if std in out:
                continue
            v = None
            if isinstance(obj, dict):
                v = obj.get(openai_name)
                if v is None:
                    v = obj.get(maf_name)
            else:
                v = getattr(obj, openai_name, None)
                if v is None:
                    v = getattr(obj, maf_name, None)
            if isinstance(v, int) and v >= 0:
                out[std] = v

    _take(getattr(response, "usage_details", None))
    value = getattr(response, "value", None)
    if value is not None:
        _take(getattr(value, "usage", None))
        if isinstance(value, dict):
            _take(value.get("usage"))
    if not out:
        try:
            d = response.to_dict()
            if isinstance(d, dict):
                _take(d.get("usage_details"))
        except Exception:
            pass
    if "total_tokens" not in out and "prompt_tokens" in out and "completion_tokens" in out:
        out["total_tokens"] = out["prompt_tokens"] + out["completion_tokens"]
    return out


def _decide_settle_state(simulated=False, call_issued=True, success=True,
                         usage_known=False, error_state=None):
    """Decide the V39 cost state for one call / run. Pure function
    (zero token, unit-tested). The caller must supply the facts; NOTHING
    here infers "no cost" from missing usage.
      simulated    — explicitly marked test double: the relay was never
                     called -> "none" (full refund).
      not call_issued — gate / lock refused before the relay -> "none".
      not success  — error_state ("none" when a 4xx rejection proves no
                     generation, else "uncertain") decides; default
                     "uncertain" when the caller cannot prove otherwise.
      success + usage_known -> "known"; success without usage -> "unknown".
    """
    if simulated:
        return "none"
    if not call_issued:
        return "none"
    if not success:
        if error_state in ("none", "uncertain"):
            return error_state
        return "uncertain"
    return "known" if usage_known else "unknown"


def _is_budget_config_error(fused, e):
    cls = getattr(getattr(fused, "r4enforce", None), "BudgetConfigError",
                  None)
    return cls is not None and isinstance(e, cls)


def _reserve_error(fused, e):
    """Map a reserve failure to the MafError the caller raises. A config
    error and a reconcile block get their own messages (never dressed up
    as "budget exhausted")."""
    if _is_budget_config_error(fused, e):
        return MafError("预算配置错误：%s" % e)
    cls = getattr(getattr(fused, "r4enforce", None),
                  "BudgetReconcileRequired", None)
    if cls is not None and isinstance(e, cls):
        return MafError("须先对账：%s" % e)
    return MafError("ONE-OS 预算不足或已用完：%s" % e)


def _reserve(fused, messages, allowed, key=None, role=None, model=None):
    """Reserve through the fused budget (V39 five-state API). Returns
    (reservation_id, reserved, allowed). Tolerates a pre-V39 fused
    (old 2-tuple reserve, e.g. an old test stub): falls back to the old
    call and returns reservation_id None, in which case _settle uses the
    legacy settle(reserved, actual) call for `known` / `none` only."""
    reserve = getattr(getattr(fused, "r4enforce", None), "budget_reserve",
                      None)
    if not callable(reserve):
        return None, 0, allowed
    try:
        res_id, reserved, allowed = reserve(
            messages, allowed, key=key, role=role, model=model)
        return res_id, reserved, allowed
    except TypeError:
        pass  # pre-V39 2-tuple reserve (old test stub): retry old-style
    except Exception as e:
        raise _reserve_error(fused, e) from None
    try:
        reserved, allowed = reserve(messages, allowed)
    except Exception as e:
        raise _reserve_error(fused, e) from None
    return None, reserved, allowed


def _settle(fused, res_id, reserved, state, actual=None, evidence=None):
    """Settle through the fused budget (V39 five-state). Never raises.
    res_id None means a pre-V39 fused (old test stub): the legacy
    settle(reserved, actual) call runs for `known` / `none` only;
    `unknown` / `uncertain` keep the reservation (no settle call),
    matching the old conservative behaviour."""
    settle = getattr(getattr(fused, "r4enforce", None), "budget_settle",
                     None)
    if not callable(settle) or not reserved:
        return (False, {"error": "no_settle"})
    if res_id is None:
        try:
            if state == "known":
                settle(reserved, actual)
            elif state == "none":
                settle(reserved, 0)
        except Exception:
            pass
        return (False, {"error": "legacy_fused"})
    try:
        return settle(res_id, state, actual, evidence)
    except Exception:
        return (False, {"error": "settle_failed"})


def _classify_error(fused, http_status=None, error_text=""):
    """Map a call failure to a cost state via the fused classifier:
    'none' (4xx rejection proves no generation) or 'uncertain'
    (everything else). Falls back to 'uncertain' when the fused module
    has no classifier — never guess 'none'."""
    fn = getattr(getattr(fused, "r4enforce", None), "classify_call_error",
                 None)
    if callable(fn):
        try:
            return fn(http_status, error_text)
        except Exception:
            pass
    return "uncertain"


def run(prompt, model=None, project_id=None, max_tokens=1024):
    """One MAF Agent run against the relay. Returns (text, total_tokens).
    Mirrors gateway.ask(): AI-enabled gate, allowlist, fund-freeze /
    disabled-model guard, budget reserve/settle, ledger entry."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise MafError("问题为空")
    if os.getenv("ONE_ENABLE_AI") != "yes":
        raise MafError("AI 未启用")
    # 统一门禁：MAF 调度同样先过网关复查（紧急停止 + 全局/项目预算），
    # 不只查入口——执行期的模型调用也要受约束。
    try:
        gateway._precheck(project_id)
    except gateway.GatewayError as e:
        raise MafError(str(e)) from None
    model = gateway.resolve_model(model)
    fused, base_url, key = _load_config()
    if not base_url or not key:
        raise MafNotConfigured("AI 未启用或缺少服务器端配置")
    try:
        fused.r4enforce.ensure_budget_file()
    except Exception as e:
        # V39 fail-stop: a missing/corrupt budget file refuses the call
        # instead of silently creating a default one.
        if _is_budget_config_error(fused, e):
            raise MafError("预算配置错误：%s" % e) from None
    check = getattr(fused, "check_model_allowed", None)
    if callable(check):
        try:
            check(model)
        except RuntimeError as e:
            raise MafError(str(e)) from None
    messages = [{"role": "user", "content": prompt}]
    res_id = None
    reserved = 0
    allowed = int(max_tokens) if max_tokens else 1024
    res_id, reserved, allowed = _reserve(fused, messages, allowed,
                                         role="maf", model=model)
    if allowed < 1:
        allowed = 1
    from agent_framework import Agent, ChatOptions
    from agent_framework_openai import OpenAIChatCompletionClient
    from openai import AsyncOpenAI
    # Explicit timeout + no retries: a dead relay must fail cleanly (502),
    # never hang the endpoint. Mirrors the fused code's "no auto-retry" rule.
    # v87 (2026-12-06, 柒批准)：timeout 300.0 -> 600.0。探针证明分析员要
    # 230-380 秒（约 86 token/秒，completion 20k-33k），300 秒切在分布中间。
    client = OpenAIChatCompletionClient(
        model=model, api_key=key, base_url=base_url,
        async_client=AsyncOpenAI(api_key=key, base_url=base_url,
                                 timeout=600.0, max_retries=0))
    agent = Agent(client, instructions=_INSTRUCTIONS, name="one-os-maf")
    options = _maf_agent_options(allowed)
    usage = {}
    response = None
    try:
        if not gateway.LOCK.acquire(blocking=False):
            raise MafError("已有模型请求运行，请勿重复提交")
        try:
            response = asyncio.run(agent.run(prompt, options=options))
        finally:
            gateway.LOCK.release()
        # Usage first: an empty reply still consumed input tokens, and
        # its usage (when present) decides known vs unknown.
        usage = _usage_from(response)
        text = getattr(response, "text", None)
        if not isinstance(text, str) or not text.strip():
            raise MafError("模型未返回有效文本；未自动重试")
    except MafError:
        # V39: settle with an explicit state, never silently leak.
        # Lock refused -> the call never issued -> "none" (refund).
        # Empty reply -> the call returned; usage decides known/unknown.
        if response is not None:
            total_e = usage.get("total_tokens")
            total_e = total_e if isinstance(total_e, int) and total_e >= 0 else None
            _settle(fused, res_id, reserved,
                    _decide_settle_state(call_issued=True, success=True,
                                         usage_known=total_e is not None),
                    actual=total_e, evidence="empty_reply")
        else:
            _settle(fused, res_id, reserved,
                    _decide_settle_state(call_issued=False),
                    evidence="lock busy, call never issued")
        raise
    except Exception as e:
        # V39: a failed call is "uncertain" (keep + pending) unless the
        # error proves the relay rejected it before generating (4xx).
        # The old settle(reserved, 0) refunded every failure — the exact
        # under-count direction the user rejected.
        _settle(fused, res_id, reserved,
                _decide_settle_state(
                    call_issued=True, success=False,
                    error_state=_classify_error(fused, error_text=str(e))),
                evidence=str(e)[:500])
        try:
            fused.log_call(model, "maf", {}, meta={"http_status": None,
                          "finish_reason": None}, error=str(e)[:500],
                          project_id=project_id)
        except Exception:
            pass
        raise MafError("MAF 调用失败；未自动重试：%s" % e) from None
    total = usage.get("total_tokens")
    total = total if isinstance(total, int) and total >= 0 else None
    _settle(fused, res_id, reserved,
            _decide_settle_state(call_issued=True, success=True,
                                 usage_known=total is not None),
            actual=total,
            evidence=None if total is not None else "response had no usage")
    try:
        fused.log_call(model, "maf", usage,
                       meta={"http_status": 200, "finish_reason": "stop"},
                       project_id=project_id)
    except Exception:
        pass
    return text, total


# ---------------------------------------------------------------- five modes
# Route 04 phase 2: the five MAF orchestration modes, all through the
# SAME unified gate / model gateway / budget / ledger / stop as the
# single call above — MAF is a code library, not a second switchboard.
# It owns no scheduling, no permission logic, no budget of its own:
# every mode starts with gateway._precheck (e-stop + global/project
# budget), reserves through the fused budget, and logs every agent
# call to the fused calls ledger (role "maf", grouped by run_id).
# Agents have NO tools (same rule as the single call) except the
# handoff tools the HandoffBuilder itself adds for routing.
MODES = ("sequential", "concurrent", "handoff", "group_chat", "magentic", "plan")

_DEFAULT_INSTRUCTIONS = ("你是 ONE OS 的文本助手。只回答当前问题；没有工具执行"
                         "权限，不得声称已执行代码、部署或测试。")
DEFAULT_AGENTS = [
    {"name": "analyst",
     "model": "openai/gpt-6.2-sol",
     "instructions": "你是分析员：先拆解任务，给出结构化分析。" + _DEFAULT_INSTRUCTIONS},
    {"name": "reviewer",
     "model": "anthropic/claude-sonnet-5",
     "instructions": "你是复核员：检查分析是否完整、是否有编造，指出问题并给出修正结论。" + _DEFAULT_INSTRUCTIONS},
]
DEFAULT_MANAGER = {
    "name": "manager",
    "model": "openai/gpt-6.2-sol",
    "instructions": ("你是群聊协调员：每轮决定下一位发言者或结束讨论。"
                     "你的回复必须是 JSON：{\"terminate\": false/true, \"reason\": \"...\", "
                     "\"next_speaker\": \"分析员/复核员名或 null\", \"final_message\": \"...\"}。"
                     + _DEFAULT_INSTRUCTIONS),
}
# MAF fix F-MAF-3 (2026-12-02): the magentic manager MUST NOT use the
# group_chat JSON above. Magentic's StandardMagenticManager asks the
# manager for a progress ledger in its own 5-field JSON schema (see the
# SDK's ORCHESTRATOR_PROGRESS_LEDGER_PROMPT); the old shared
# instructions told the manager to answer in group_chat format, so it
# kept replying in the wrong format, the builder kept resetting, and
# the run died at the 10-round cap with zero output. The magentic
# manager gets its own instructions carrying the ledger schema.
MAGENTIC_MANAGER = {
    "name": "manager",
    "model": "openai/gpt-6.2-sol",
    "instructions": ("你是 Magentic 协调员：按计划推进任务、跟踪进度、决定下一位发言者。"
                     "当被要求给出进度台账时，你的回复必须是纯 JSON，只输出以下格式，"
                     "不要输出其他任何文字：{\"is_request_satisfied\": {\"reason\": \"...\", "
                     "\"answer\": true/false}, \"is_in_loop\": {\"reason\": \"...\", "
                     "\"answer\": true/false}, \"is_progress_being_made\": {\"reason\": \"...\", "
                     "\"answer\": true/false}, \"next_speaker\": {\"reason\": \"...\", "
                     "\"answer\": \"下一位 agent 的名字\"}, \"instruction_or_question\": "
                     "{\"reason\": \"...\", \"answer\": \"给下一位 agent 的具体指示或问题\"}}。"
                     "next_speaker 只能从团队成员名字里选；任务完成时 is_request_satisfied "
                     "的 answer 为 true。其他问题（事实、计划、最终答案）按问题本身回答。"
                     + _DEFAULT_INSTRUCTIONS),
}


def _handoff_tool_name(target_id):
    """Mirror the SDK's get_handoff_tool_name (agent_framework_orchestrations
    _handoff.py): invalid characters become '_', cut to 64 chars."""
    return ("handoff_to_" + re.sub(r"[^a-zA-Z0-9_-]", "_", target_id))[:64]


def _handoff_instructions(spec, targets):
    """MAF fix F-MAF-2 (a): tell an agent exactly when and how to hand off.
    The HandoffBuilder only adds the tool; a model that is never told to
    use it will just answer in text and end the run (verified 2026-12-02:
    gpt-6.2-sol never called it)."""
    tools = "、".join("%s（交给 %s）" % (_handoff_tool_name(t), t) for t in targets)
    return (spec.get("instructions") or _DEFAULT_INSTRUCTIONS) + (
        "完成你的部分后，必须调用移交工具把任务交给下一位，不要只用文字回复就结束："
        + tools + "。")
# A7 lesson: group chat does not converge on its own. Hard round caps
# (not a suggestion): group chat 5 rounds, Magentic 10 rounds.
GROUP_CHAT_MAX_ROUNDS = 5
MAGENTIC_MAX_ROUNDS = 10
# Handoff had NO cap at all — T6 首轮 100 轮不收敛、实耗 3,061,329
# Token（2026-12-02，Runner "did not converge after 100 iterations"）。
# 任务 38 的改动（常量 + 返回后检查）只存在于交付物文件里，从未装进
# 管线；且返回后检查拦不住工作流内部的移交循环。所以上限必须同时
# 落在三个位置：① SDK 工作流内的终止条件（本文件
# _handoff_termination_condition）；② 返回后的 handoff_path 记录
# （任务 38 的分支，原样移植）；③ 计量客户端的 Token 熔断
# （_MeteredClient，第二道防线）。一轮 = 一次移交（T1 锁定）。
HANDOFF_MAX_ROUNDS = 3
# V67: 工作流级 Token 熔断上限已取消（原 60,000）。它是一道独立于
# 用户预算的硬编码停表：run 71-T3（累计 83,807）、run 74-T1（首轮
# 149,564 估算）都在派单预算充足时被它提前终止。唯一的停表是用户
# 的两个预算（单轮 500,000、总量 16,000,000），由中央总机执行
# （每调用预留 + 轮次边界门禁）；本值 None 即熔断关闭（_MeteredClient
# 与 :1430 的检查都已处理 None）。max_workflow_tokens 仍可为单次运行
# 显式设一个上限（自愿加入，非默认）。防失控的第二道防线仍在：轮次
# 上限（handoff 3 / group_chat 5 / magentic 10）+ 终止条件。
WORKFLOW_MAX_TOKENS = None


def _response_text(resp):
    """The response's concatenated text, stripped (F-RUN-3). The SDK's
    ChatResponse.text property already concatenates message texts."""
    try:
        return (getattr(resp, "text", "") or "").strip()
    except Exception:
        return ""


def _response_has_tool_call(resp):
    """True when the turn is a tool-call turn (F-RUN-3): finish_reason
    tool_calls/function_call, or any message content that is a function
    call. An empty-text tool-call turn is normal and must NOT be retried."""
    if getattr(resp, "finish_reason", None) in ("tool_calls", "function_call"):
        return True
    try:
        for m in (getattr(resp, "messages", None) or []):
            for c in (getattr(m, "contents", None) or []):
                if c.__class__.__name__ in ("FunctionCallContent", "FunctionResultContent"):
                    return True
                if getattr(c, "type", None) in ("function_call", "tool_call"):
                    return True
    except Exception:
        pass
    return False


def _reasoning_tokens_from(resp):
    """Reasoning tokens from the SDK usage details, if present.
    The relay reports them as usage.completion_tokens_details.reasoning_tokens,
    mapped by the SDK to usage_details["reasoning_output_token_count"]
    (agent_framework_openai _parse_usage_from_openai). Returns None when
    absent — never infer 0 (the ledger's arithmetic 0 was the V53
    misread: reasoning inside completion_tokens is invisible to
    total - prompt - completion)."""
    ud = getattr(resp, "usage_details", None)
    if ud is None:
        return None
    try:
        if isinstance(ud, dict):
            v = ud.get("reasoning_output_token_count")
        else:
            v = getattr(ud, "reasoning_output_token_count", None)
    except Exception:
        return None
    return v if isinstance(v, int) and v >= 0 else None


def _reasoning_details_summary(resp):
    """(has_reasoning, types, signature_lengths) for the response's
    reasoning contents. Only presence, type and length — never the
    signature content itself (32k opaque chars, useless to read and
    wasteful to store)."""
    types = []
    lengths = []
    try:
        for m in (getattr(resp, "messages", None) or []):
            for c in (getattr(m, "contents", None) or []):
                if getattr(c, "type", None) == "text_reasoning":
                    types.append("text_reasoning")
                    pd = getattr(c, "protected_data", None)
                    if isinstance(pd, str):
                        lengths.append(len(pd))
    except Exception:
        pass
    if not types:
        try:
            raw = getattr(resp, "raw_representation", None)
            rd = None
            if isinstance(raw, dict):
                rd = (raw.get("message") or {}).get("reasoning_details")
            else:
                rd = getattr(getattr(raw, "message", None), "reasoning_details", None)
            if rd:
                types.append("reasoning_details")
                if isinstance(rd, list):
                    for x in rd:
                        if isinstance(x, dict):
                            sig = x.get("signature", "")
                            lengths.append(len(sig) if isinstance(sig, str) else 0)
        except Exception:
            pass
    return bool(types), types, lengths


def _empty_reply_diagnostic(meter, model, agent_name, resp, max_tokens,
                           retry_error=None, max_tokens_defaulted=False):
    """Small desensitized diagnostic record for one empty reply.
    No prompt text, no response text (there is none), no keys, no
    reasoning signature content — only counts, flags and lengths.
    This is the fingerprint that proves P1 (thinking exhausted the
    cap) versus P2/P3 the next time an empty reply occurs."""
    usage = _usage_from(resp)
    has_rd, rd_types, rd_lens = _reasoning_details_summary(resp)
    return {
        "ts": datetime.now(timezone.utc).isoformat(),
        "model": model,
        "agent": agent_name,
        "mode": meter.get("mode"),
        "run_id": meter.get("run_id"),
        "finish_reason": getattr(resp, "finish_reason", None),
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "total_tokens": usage.get("total_tokens"),
        "max_tokens": max_tokens,
        "reasoning_tokens": _reasoning_tokens_from(resp),
        "has_reasoning_details": has_rd,
        "reasoning_detail_types": rd_types,
        "reasoning_signature_lengths": rd_lens,
        "content_empty": True,
        "max_tokens_defaulted": bool(max_tokens_defaulted),
        "retry_error": retry_error,
    }


# V55b: desensitize an exception message for a diagnostic record — strip
# anything that looks like a credential, truncate to 200 chars. Guarded:
# any failure returns a generic marker, never raises.
_SECRET_RE = re.compile(
    r"(?i)(api[_-]?key|apikey|secret|password|token)\s*[:=]\s*\S+"
    r"|(authorization|bearer)\s+\S+")


def _scrub_secret_match(m):
    if m.group(1):
        return m.group(1) + "=<redacted>"
    return (m.group(2) or "") + " <redacted>"


def _scrub_error_text(text):
    try:
        s = str(text or "")
        s = _SECRET_RE.sub(_scrub_secret_match, s)
        return s[:200]
    except Exception:
        return "<unreadable>"


def _save_empty_reply_diag(meter, model, agent_name, resp, max_tokens,
                           retry_error=None, max_tokens_defaulted=False):
    """Append one empty-reply diagnostic line to the file next to the
    fused calls file (ONE_CALLS_FILE env, suffix -empty-replies.jsonl),
    and keep it in the run meter so run_mode returns it. Guarded:
    any failure is swallowed — diagnostics must never break a call."""
    try:
        diag = _empty_reply_diagnostic(meter, model, agent_name, resp,
                                       max_tokens, retry_error=retry_error,
                                       max_tokens_defaulted=max_tokens_defaulted)
    except Exception:
        return
    try:
        diags = meter.setdefault("empty_reply_diagnostics", [])
        diags.append(diag)
    except Exception:
        pass
    try:
        calls = os.environ.get("ONE_CALLS_FILE", "")
        if not calls:
            return
        if calls.endswith(".jsonl"):
            path = calls[:-6] + "-empty-replies.jsonl"
        else:
            path = calls + ".empty-replies.jsonl"
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(diag, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _small_text_diagnostic(meter, model, agent_name, resp, max_tokens):
    """Small desensitized diagnostic record for one NON-empty reply
    whose completion hit the cap but landed little text. Facts only —
    agent, model, completion, landed chars, chars/completion ratio,
    finish_reason, reasoning_details presence/types — NO verdict and
    NO ratio threshold (a reviewer writing one line after long
    thinking is normal; thresholds must differ by role). The
    fingerprint for the run-40/46 anomaly (8,192→996/2,079 chars,
    claude-sonnet-5, finish=length, reasoning_tokens=0)."""
    usage = _usage_from(resp)
    has_rd, rd_types, _rd_lens = _reasoning_details_summary(resp)
    comp = usage.get("completion_tokens")
    text = _response_text(resp)
    return {
        "ts": datetime.now(timezone.utc).isoformat(),
        "model": model,
        "agent": agent_name,
        "mode": meter.get("mode"),
        "run_id": meter.get("run_id"),
        "finish_reason": getattr(resp, "finish_reason", None),
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": comp,
        "total_tokens": usage.get("total_tokens"),
        "max_tokens": max_tokens,
        "text_chars": len(text),
        "chars_per_completion_token": (len(text) / comp) if isinstance(comp, int) and comp else None,
        "reasoning_tokens": _reasoning_tokens_from(resp),
        "has_reasoning_details": has_rd,
        "reasoning_detail_types": rd_types,
        "content_empty": False,
    }


def _save_small_text_diag(meter, model, agent_name, resp, max_tokens):
    """Append one small-text diagnostic line to the file next to the
    fused calls file (suffix -small-text.jsonl), and keep it in the
    run meter so run_mode returns it. Mirrors _save_empty_reply_diag.
    Guarded: any failure is swallowed — diagnostics must never break
    a call."""
    try:
        diag = _small_text_diagnostic(meter, model, agent_name, resp, max_tokens)
    except Exception:
        return
    try:
        diags = meter.setdefault("small_text_diagnostics", [])
        diags.append(diag)
    except Exception:
        pass
    try:
        calls = os.environ.get("ONE_CALLS_FILE", "")
        if not calls:
            return
        if calls.endswith(".jsonl"):
            path = calls[:-6] + "-small-text.jsonl"
        else:
            path = calls + ".small-text.jsonl"
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(diag, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _options_with_max_tokens(options, max_tokens):
    """V57: rebuild a chat options object with a new max_tokens, keeping
    every other option. At runtime ChatOptions is a plain dict (a
    TypedDict), so the normal path is a dict copy; a pydantic-style
    object takes model_copy; anything else falls back to a fresh dict
    carrying only the cap. Never mutates the caller's options object."""
    try:
        if isinstance(options, dict):
            out = dict(options)
            out["max_tokens"] = max_tokens
            return out
        if hasattr(options, "model_copy"):
            return options.model_copy(update={"max_tokens": max_tokens})
    except Exception:
        pass
    return {"max_tokens": max_tokens}


class _MeteredClient:
    """Thin wrapper around any chat client (real relay client or test
    fake). Two jobs, both deterministic program code (F-MAF-1/4/6/7):

    1. Trailing user turn: if the messages handed to the model end on an
       assistant message, append a synthetic user continuation
       ("please continue.") to the invocation-only list. The relay
       rejects assistant-prefill with 400; the SDK's own AgentExecutor
       does exactly this behind ensure_trailing_user_turn. The
       replacement list is a fresh copy, so the executor's conversation
       cache is never mutated, and the synthetic turn never persists
       as history.
    2. Per-call accounting: after the call, read usage from the response
       and write ONE fused ledger row with the correct model, agent, mode
       and run_id. Builder-internal calls (group_chat/magentic manager
       calls) never surface as workflow outputs, so without this they are
       invisible (F-MAF-7); and outputs carry an empty agent field, so
       post-hoc logging attributes them to the wrong model (F-MAF-4).
       The run total is accumulated so a failed run can settle with the
       real partial usage instead of leaving the whole reservation as
       phantom spend (F-MAF-6).

    Why a wrapper, not SDK middleware: agent-level ChatMiddleware
    attached via Agent(middleware=[...]) is never executed by
    agent-framework 1.26.0 (the Agent only reads it for tool-approval
    source IDs; chat middleware is executed only by the client's own
    layer). A wrapper runs on every get_response call whichever client
    is underneath — real or fake — so the same code path is testable
    zero-token. Everything else delegates to the wrapped client
    (__getattr__), so the layered client's own function-invocation,
    middleware and telemetry stacks still run inside it. Accounting
    must never break a model call: every accounting step is guarded;
    if accounting fails, the call result still returns.
    """

    def __init__(self, inner, model, agent_name, meter):
        self._inner = inner
        self._model = model
        self._agent_name = agent_name
        self._meter = meter

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def get_response(self, messages, **kw):
        # 失控熔断（第二道防线）：工作流内的终止条件是第一道；这里按
        # run_id 累计——单次预留拦不住 100 轮，累计值能。检查在调用
        # 之前：超限的调用根本不发出。注意 _record 被 try 包住（计量
        # 绝不能打断调用），所以熔断检查必须放在这里、而不是 _record
        # 里，否则会被吞掉。
        cap = self._meter.get("max_total_tokens")
        if cap is not None and self._meter.get("total", 0) >= cap:
            # V55：达限异常带上当事 agent/模型——run_mode 的 error 行
            # 据此归属，不再用 models[0] 冒充。
            _cap_err = _WorkflowCapError(
                "工作流 Token 已达上限（累计 %d / 上限 %d），停止"
                % (self._meter.get("total", 0), cap), "token_cap")
            _cap_err.agent = self._agent_name
            _cap_err.model = self._model
            raise _cap_err
        turn_limit = self._meter.get("turn_limit")
        if turn_limit is not None and self._meter.get("turns", 0) >= turn_limit:
            _turn_err = _WorkflowCapError(
                "handoff 轮次已达上限（%d 轮），停止" % (turn_limit - 1),
                "max_rounds")
            _turn_err.agent = self._agent_name
            _turn_err.model = self._model
            raise _turn_err
        msgs = list(messages or [])
        if msgs and getattr(msgs[-1], "role", None) == "assistant":
            from agent_framework import Message
            msgs = msgs + [Message(role="user", contents=["please continue."])]
        # V57: a bare max_tokens kwarg must never reach the inner
        # client — OpenAIChatCompletionClient.get_response() has no
        # such parameter (TypeError, zero tokens). The retry path
        # below already pops it, but the FIRST call forwarded **kw
        # verbatim, so a legacy bare-kw caller died before any retry
        # could run. Fold it into options up front (same helper the
        # retry uses); when options already carries a cap, options
        # wins and the bare kw is dropped. The retry's base-cap read
        # below then finds the cap in options, unchanged.
        if "max_tokens" in kw:
            _bare = kw.pop("max_tokens")
            if not (isinstance(_bare, int) and _bare > 0):
                _bare = None
            _opts_now = kw.get("options")
            if isinstance(_opts_now, dict):
                _has_cap = isinstance(_opts_now.get("max_tokens"), int) and _opts_now.get("max_tokens") > 0
            else:
                _cap_now = getattr(_opts_now, "max_tokens", None)
                _has_cap = isinstance(_cap_now, int) and _cap_now > 0
            if _bare is not None and not _has_cap:
                kw["options"] = _options_with_max_tokens(_opts_now, _bare)
        # V58: the effective output cap for this call (for the
        # small-text diagnostic: completion >= cap + non-empty text).
        # Same read as the retry's base-cap logic below; default 8192.
        # At method level, NOT inside the bare-kw fold above.
        _call_cap = None
        _cap_opts = kw.get("options")
        if isinstance(_cap_opts, dict):
            _call_cap = _cap_opts.get("max_tokens")
        else:
            _call_cap = getattr(_cap_opts, "max_tokens", None)
        if not (isinstance(_call_cap, int) and _call_cap > 0):
            _call_cap = 8192
        # V55：记下正在进行的调用——超时等异常发生时，run_mode 的
        # error 行能知道是哪个 agent/模型在跑（run 35 的复核员超时
        # 曾被记成分析员）。只记主调用：空回复重试的异常另有去处
        # （V55b：记进诊断 + meter），不覆盖这里。
        try:
            resp = await self._inner.get_response(msgs, **kw)
        except Exception:
            try:
                self._meter["last_call_error"] = {
                    "agent": self._agent_name, "model": self._model}
            except Exception:
                pass
            raise
        try:
            self._record(resp)
        except Exception:
            pass
        # V58: small-text diagnostic (non-empty text, completion hit
        # the cap) — facts only, no verdict.
        self._maybe_small_text_diag(resp, _call_cap)
        # V54：空回复——最多一次改条件重试，绝不原样重试。空回复的触发
        # 是思考烧尽输出上限（V53 复现证实：completion 8,192 中思考占
        # 8,190）；同一提示词 + 同一上限会复现同一空回复（run 35 审计：
        # 每执行 2 次空调用，usage 逐字相同）。重试时提高 max_tokens
        # （给思考留出空间）；仍为空则响亮失败：记诊断、标 meter，
        # 由驱动层检查①拒收并把原因进下一轮反馈（v53 防线），不悄悄
        # 返回空文本、不无限重试。工具调用轮次不重试（空文本 + 有工具
        # 调用是正常的）。
        if not _response_text(resp) and not _response_has_tool_call(resp):
            # V57: the doubled cap goes into the OPTIONS object, never
            # as a bare max_tokens kwarg. OpenAIChatCompletionClient.
            # get_response() takes (messages, *, stream, options,
            # compaction_strategy, tokenizer, function_invocation_kwargs,
            # client_kwargs, middleware) — there is NO max_tokens
            # parameter, so the v54/v55 retry (bare max_tokens in kw2)
            # raised TypeError on EVERY retry, zero tokens (run 36/38/
            # 39: the retry could never succeed). The effective cap is
            # read from the options dict the Agent passes (its
            # default_options carry max_tokens); a bare kw max_tokens
            # is honoured only as a legacy read source, never
            # forwarded. Default 8192 when neither carries a cap;
            # record it, never None, and flag that it was defaulted.
            _old_cap = kw.get("max_tokens")
            if not (isinstance(_old_cap, int) and _old_cap > 0):
                _opts0 = kw.get("options")
                if isinstance(_opts0, dict):
                    _old_cap = _opts0.get("max_tokens")
                else:
                    _old_cap = getattr(_opts0, "max_tokens", None)
            _base = _old_cap if isinstance(_old_cap, int) and _old_cap > 0 else 8192
            _defaulted = not (isinstance(_old_cap, int) and _old_cap > 0)
            kw2 = dict(kw)
            kw2.pop("max_tokens", None)
            kw2["options"] = _options_with_max_tokens(kw.get("options"),
                                                       _base * 2)
            _save_empty_reply_diag(self._meter, self._model,
                                   self._agent_name, resp, _base,
                                   max_tokens_defaulted=_defaulted)
            try:
                resp2 = await self._inner.get_response(msgs, **kw2)
            except Exception as _retry_e:
                # V55b: a retry that raises must not be swallowed
                # silently (run 36: the retry raised, no ledger row, no
                # second diagnostic — what it threw was unknowable).
                # Record the failure as its own diagnostic (no response
                # was produced, so usage/finish stay None) and count it
                # in the meter; the loud-failure path below still runs.
                _save_empty_reply_diag(
                    self._meter, self._model, self._agent_name, None,
                    _base * 2,
                    retry_error="%s: %s" % (type(_retry_e).__name__,
                                            _scrub_error_text(_retry_e)))
                self._meter["empty_reply_retry_errors"] = (
                    self._meter.get("empty_reply_retry_errors", 0) + 1)
                resp2 = None
            if resp2 is not None:
                try:
                    self._record(resp2)
                except Exception:
                    pass
                self._maybe_small_text_diag(resp2, _base * 2)
                if _response_text(resp2):
                    return resp2
                _save_empty_reply_diag(self._meter, self._model,
                                       self._agent_name, resp2,
                                       _base * 2)
                resp = resp2
            self._meter["empty_replies"] = self._meter.get("empty_replies", 0) + 1
            self._meter["empty_reply_unresolved"] = self._meter.get("empty_reply_unresolved", 0) + 1
        return resp

    def _record(self, resp):
        # 轮次计数：只有带文本或工具调用的响应才算一轮——空回复重试
        # 的第一轮（无文本、无工具调用）不算，避免一次空回复占掉一轮。
        # 放在 usage 分支之前：usage 解析失败的调用也是真实发生的一轮。
        try:
            if _response_text(resp) or _response_has_tool_call(resp):
                self._meter["turns"] = self._meter.get("turns", 0) + 1
        except Exception:
            pass
        usage = _usage_from(resp)
        total = usage.get("total_tokens")
        if not isinstance(total, int) or total < 0:
            # V39: a response without parseable usage is NOT "no call
            # happened" — the call happened, its cost is unknown. Count
            # it separately so the run settles as `unknown` (keep the
            # reservation + mark pending) instead of silently treating
            # the run as free. (Root cause of the 18,446 phantom: the
            # old meter equated "usage parseable" with "call happened".)
            meter = self._meter
            meter["unknown_calls"] = meter.get("unknown_calls", 0) + 1
            return
        meter = self._meter
        meter["total"] = meter.get("total", 0) + total
        meter["calls"] = meter.get("calls", 0) + 1
        by_agent = meter.setdefault("by_agent", {})
        by_agent[self._agent_name] = by_agent.get(self._agent_name, 0) + total
        meta = {"http_status": 200,
                "finish_reason": getattr(resp, "finish_reason", None),
                "mode": meter.get("mode"), "run_id": meter.get("run_id"),
                "agent": self._agent_name}
        # V58: persist reasoning_details presence + landed text chars
        # into the fused ledger row (log_call carries them through) —
        # the run-40/46 anomaly (8,192 completion, ~1–2k landed chars)
        # is invisible in the ledger without these two facts.
        try:
            _has_rd, _rd_types, _ = _reasoning_details_summary(resp)
            meta["has_reasoning_details"] = bool(_has_rd)
            meta["reasoning_detail_types"] = _rd_types or []
        except Exception:
            pass
        try:
            meta["text_chars"] = len(_response_text(resp))
        except Exception:
            pass
        if meter.get("fallback_active"):
            meta["handoff_fallback"] = True
        fused = meter.get("fused")
        if fused is not None:
            try:
                fused.log_call(self._model, "maf", usage, meta=meta,
                               project_id=meter.get("project_id"))
            except Exception:
                pass

    def _maybe_small_text_diag(self, resp, cap):
        """V58: record a small-text diagnostic when a NON-empty reply's
        completion hit the cap (the run-40/46 signature). Facts only,
        no verdict — see _save_small_text_diag. Guarded: never breaks
        the call."""
        try:
            if not _response_text(resp):
                return
            _u = _usage_from(resp)
            _c = _u.get("completion_tokens")
            if isinstance(_c, int) and isinstance(cap, int) and cap > 0 and _c >= cap:
                _save_small_text_diag(self._meter, self._model, self._agent_name, resp, cap)
        except Exception:
            pass


def _make_client(model, base_url, key):
    from agent_framework_openai import OpenAIChatCompletionClient
    from openai import AsyncOpenAI
    # v87 (2026-12-06, 柒批准)：timeout 300.0 -> 600.0（与上处同理）。
    return OpenAIChatCompletionClient(
        model=model, api_key=key, base_url=base_url,
        async_client=AsyncOpenAI(api_key=key, base_url=base_url,
                                 timeout=600.0, max_retries=0))


# V81: reasoning-effort plumbing (run 97). The relay forwards
# reasoning_effort on Chat Completions to Claude (its docs: the
# parameter "takes effect on Claude and Gemini models too"), and the
# SDK passes unknown ChatOptions keys through to
# chat.completions.create (agent_framework_openai 1.18.2
# _prepare_options copies every non-None option key). The driver
# therefore CAN ask for a lower reasoning budget -- but the effect
# size and the doc quality on claude-sonnet-5 are unproven until the
# probe runs, so this is OFF by default: env ONE_MAF_REASONING_EFFORT,
# validated against the documented levels; unset or invalid sends
# nothing, i.e. the current behaviour. The cap raise in dispatch is
# the fix that ships enabled; this lever is the efficiency follow-up.
_MAF_REASONING_EFFORT_LEVELS = (
    "none", "minimal", "low", "medium", "high", "xhigh", "max",
)


def _maf_reasoning_effort():
    """Reasoning-effort level from the environment, or None (off).
    Invalid values are ignored (not an error) so a typo can never
    break a run -- it just means no key is sent."""
    level = (os.environ.get("ONE_MAF_REASONING_EFFORT") or "").strip().lower()
    return level if level in _MAF_REASONING_EFFORT_LEVELS else None


# v95 item 1 (run 100 resume-7): the analyst's thinking eats the whole
# 32,768 completion cap before any document text is written (r1:
# reasoning 30,542, text 2,507 chars; r2: reasoning 32,767, text 0).
# Doubling the cap does not help: the retry at 65,536 timed out at
# the 600 s MAF line (no metering, no ledger row). The analyst
# therefore gets a bounded reasoning effort by default ("low"); the
# env override still wins when set, and an explicit caller argument
# wins over both. The reviewer/manager keep the env value (unchanged
# behaviour) -- only the analyst is capped, because only the analyst
# must land a long document inside one cap. Effect size on
# claude-sonnet-5 via the relay is relay-documented (reasoning_effort
# is forwarded to Claude) but live-unproven; the next live run is
# the proof. If it still eats the cap, the operator can lower it to
# "minimal"/"none" via the env without a code change.
_MAF_ANALYST_REASONING_EFFORT = "low"


def _maf_agent_reasoning_effort(agent_name, explicit=None):
    """reasoning_effort for one agent in run_mode. Precedence:
    explicit argument > ONE_MAF_REASONING_EFFORT env > the analyst
    default ("low") > None (other agents, unchanged behaviour).
    Pure, no model call."""
    if explicit is not None:
        return explicit
    env = _maf_reasoning_effort()
    if env is not None:
        return env
    if agent_name == "analyst":
        return _MAF_ANALYST_REASONING_EFFORT
    return None


def _maf_agent_options(max_tokens, reasoning_effort=None):
    """ChatOptions for a MAF agent. reasoning_effort is only included
    when explicitly set (env or caller) -- otherwise the call is
    byte-identical to before (no key sent). An explicit argument
    overrides the env; an explicit None falls back to the env."""
    from agent_framework import ChatOptions
    if reasoning_effort is None:
        reasoning_effort = _maf_reasoning_effort()
    options = ChatOptions(max_tokens=max_tokens)
    if reasoning_effort is not None:
        options["reasoning_effort"] = reasoning_effort
    return options


def _make_agent(spec, client, max_tokens, persist=False, reasoning_effort=None):
    from agent_framework import Agent, ChatOptions
    return Agent(client, instructions=spec["instructions"], name=spec["name"],
                 default_options=_maf_agent_options(
                     max_tokens, reasoning_effort=reasoning_effort),
                 require_per_service_call_history_persistence=persist)


def _validate_agents(specs):
    if not isinstance(specs, list) or len(specs) < 2:
        raise MafError("MAF 编排至少需要 2 个 agent")
    names = set()
    for s in specs:
        if not isinstance(s, dict) or not s.get("name") or not s.get("model"):
            raise MafError("agent 须有 name 与 model")
        if s["name"] in names:
            raise MafError("agent 名字重复：%s" % s["name"])
        names.add(s["name"])
        s.setdefault("instructions", _DEFAULT_INSTRUCTIONS)
    return specs


def _output_agent(o):
    """Attribute a workflow output to its producing agent (F-MAF-4).
    The SDK leaves AgentResponse.agent_id empty (verified on all five
    modes: every output's agent_id is null). The first message's
    author_name carries the producer ("analyst"/"reviewer"/"manager").
    An aggregate output (several authors, no usage) is not a model call
    and returns ""."""
    msgs = getattr(o, "messages", None) or []
    names = []
    for m in msgs:
        name = getattr(m, "author_name", None)
        if name and name not in names:
            names.append(name)
    if len(names) == 1:
        return names[0]
    return ""


def _handoff_fallback(prompt, specs, models, agent_objs, outputs, meter,
                     max_tokens, orig_instructions, reasoning_effort=None):
    """MAF fix F-MAF-2 (b): deterministic program fallback when the model
    never called a handoff tool. Detection is from the outputs: in a
    HandoffBuilder workflow the second agent only runs if a handoff tool
    was invoked, so fewer than two agents with non-empty text means no
    handoff happened. The first agent that has not spoken is then invoked
    directly with the first agent's output as context, through the same
    metered client (same gate, same reservation, same ledger). Returns
    (handoff_path, outputs). The fallback output is marked
    handoff_fallback=True and handoff_path is "program_fallback" — a
    program handoff is NEVER presented as a model tool call. If the
    fallback itself fails, handoff_path is "no_handoff" and the original
    outputs are kept.
    The fallback uses a fresh agent built from the target's ORIGINAL
    instructions (without the handoff directive): the directive tells the
    model to call a handoff tool that does not exist on a plain agent,
    so reusing the workflow agent here would make the model emit a call
    to a missing tool."""
    spoken = {}
    for o in outputs:
        name = o.get("agent")
        text = o.get("text") or ""
        if name and text.strip():
            spoken[name] = text
    if len(spoken) >= 2:
        return "model_tool", outputs
    if not spoken:
        return "no_handoff", outputs
    target_idx = None
    for i, s in enumerate(specs):
        if s["name"] not in spoken:
            target_idx = i
            break
    if target_idx is None:
        return "model_tool", outputs
    spec = specs[target_idx]
    first_name = next(iter(spoken))
    fb_spec = dict(spec)
    fb_spec["instructions"] = orig_instructions.get(
        spec["name"], spec.get("instructions") or _DEFAULT_INSTRUCTIONS)
    fb_agent = _make_agent(fb_spec, agent_objs[target_idx].client, max_tokens,
                           persist=False, reasoning_effort=reasoning_effort)
    handoff_prompt = (
        "%s\n\n[上一步 %s 的产出]\n%s\n\n你是%s：请复核以上内容，"
        "检查完整性并给出修正结论。直接用文字回答，不要调用任何工具。"
        % (prompt, first_name, spoken[first_name], spec["name"]))
    try:
        if not gateway.LOCK.acquire(blocking=False):
            raise MafError("已有模型请求运行，请勿重复提交")
        try:
            meter["fallback_active"] = True
            response = asyncio.run(fb_agent.run(handoff_prompt))
        finally:
            meter["fallback_active"] = False
            gateway.LOCK.release()
    except Exception:
        return "no_handoff", outputs
    text = getattr(response, "text", None)
    if not isinstance(text, str):
        text = str(response)
    usage = _usage_from(response)
    outputs = list(outputs) + [{"agent": spec["name"], "text": text,
                                "usage": usage, "handoff_fallback": True}]
    return "program_fallback", outputs


def _handoff_termination_condition(limit):
    """SDK 工作流内的 handoff 终止条件（第一道防线）：对话里每换一
    次发言 agent 就是一次移交；达到 limit 次移交即停，工作流正常
    返回已有输出，不抛异常。HandoffBuilder 在每轮 agent 运行前和
    每轮响应广播后各查一次，所以达限的下一轮根本不会发出调用。
    纯函数：只读消息列表，零 Token 可直接测。消息没有 author_name
    时退化为按 assistant 轮次计数（首轮之后每轮都是一次移交）。"""
    def _cond(messages):
        authors = []
        for m in (messages or []):
            if getattr(m, "role", None) != "assistant":
                continue
            authors.append(getattr(m, "author_name", None))
        named = [a for a in authors if a]
        if named:
            handoffs = 0
            prev = None
            for a in named:
                if prev is not None and a != prev:
                    handoffs += 1
                prev = a
            return handoffs >= limit
        return len(authors) - 1 >= limit
    return _cond


def _build_workflow(mode, agents, manager=None, max_rounds=None):
    """Build the SDK workflow for a mode. Pure construction (no calls),
    so the zero-token tests can exercise it without a relay."""
    if mode in ("sequential", "plan"):
        # plan 与 sequential 同形（SequentialBuilder）：planner 先写计划，
        # verifier 后运行，能看到计划全文再核对。角色由 dispatch 的
        # _MAF_MODE_ROLES 定（plan -> planner/verifier）。
        from agent_framework_orchestrations import SequentialBuilder
        # MAF fix F-MAF-1: the relay rejects conversations ending on an
        # assistant message (400). The SDK's own option appends a synthetic
        # user continuation ("please continue.") to the invocation-only
        # copy whenever the next agent would see an assistant-terminated
        # chain. The metering middleware (F-MAF-1 guard) does the same at
        # the client layer as a second net; the two never double-append
        # (the middleware sees the list already ending on a user message).
        return SequentialBuilder(participants=agents, output_from="all",
                                 ensure_trailing_user_turn=True).build()
    if mode == "concurrent":
        from agent_framework_orchestrations import ConcurrentBuilder
        return ConcurrentBuilder(participants=agents, output_from="all").build()
    if mode == "handoff":
        from agent_framework_orchestrations import HandoffBuilder
        # Mesh routing: any agent may hand off to any other; the start
        # agent speaks first. Handoff itself happens only when a model
        # invokes the builder-added handoff tool naming the target.
        # 失控修复：SDK 的 HandoffBuilder 没有 max_rounds 参数，唯一
        # 的轮内上限就是 termination_condition——不传它，工作流只在
        # Runner 的 100 轮硬上限处才停（T6 首轮的 3,061,329 就是这么
        # 烧出来的）。条件按实际移交次数计数，与 T1 定义（一轮 = 一次
        # 移交）一致。
        b = HandoffBuilder(
            participants=agents,
            termination_condition=_handoff_termination_condition(
                max_rounds or HANDOFF_MAX_ROUNDS)).with_start_agent(agents[0])
        for src in agents:
            b.add_handoff(src, [a for a in agents if a is not src])
        return b.build()
    if mode == "group_chat":
        from agent_framework_orchestrations import GroupChatBuilder
        if manager is None:
            raise MafError("group_chat 需要一个协调员 agent（manager）")
        return GroupChatBuilder(
            participants=agents, orchestrator_agent=manager,
            max_rounds=max_rounds or GROUP_CHAT_MAX_ROUNDS,
            output_from="all").build()
    if mode == "magentic":
        from agent_framework_orchestrations import MagenticBuilder
        if manager is None:
            raise MafError("magentic 需要一个协调员 agent（manager）")
        return MagenticBuilder(
            participants=agents, manager_agent=manager,
            max_round_count=max_rounds or MAGENTIC_MAX_ROUNDS,
            output_from="all").build()
    raise MafError("未知 MAF 模式：%s" % mode)


def _error_attribution(meter, exc=None):
    """V55: attribute a run_mode error row to the agent/model whose call
    actually failed. Sources, in order: the exception itself (cap errors
    carry .agent/.model from _MeteredClient), the meter's last_call_error
    (recorded by the client whose in-flight call raised). Falls back to
    'unknown' for both fields — never models[0]: run 35's reviewer
    timeout was logged as the analyst's model, which misled diagnosis.
    In concurrent mode the last recorded failure wins (every in-flight
    call is a genuine failure); in sequential/handoff/group_chat/
    magentic modes calls are strictly sequential, so the attribution
    is exact."""
    ctx = meter.get("last_call_error") or {}
    agent = getattr(exc, "agent", None) or ctx.get("agent") or "unknown"
    model = getattr(exc, "model", None) or ctx.get("model") or "unknown"
    return agent, model


def run_mode(mode, prompt, project_id=None, agents=None, manager=None,
             max_tokens=1024, max_rounds=None, _clients=None,
             max_workflow_tokens=None, analyst_reasoning_effort=None):
    """Run one MAF workflow in the given mode. Returns a dict:
    {mode, run_id, outputs: [{agent, text, usage}], total_tokens,
    final_state, handoff_path}. _clients is a test seam: a list of
    prebuilt chat clients (one per agent, plus the manager last when
    needed) used instead of real relay clients — the zero-token tests
    use it. Gate / budget / ledger are identical to the single call:
    _precheck first, fused reserve before the run, and every model call
    is metered by _MeteredClient (one ledger row per real call,
    correct model + agent + mode + run_id) so the run total is the sum
    of metered calls — including builder-internal manager calls that
    never surface as workflow outputs. The e-stop blocks NEW runs; a
    workflow already running finishes its current agent call, exactly
    like an in-flight Codex call (documented, not hidden).
    handoff_path is "model_tool" when the model called a handoff tool,
    "program_fallback" when the program executed the handoff because the
    model did not, "max_rounds" when the round cap stopped the workflow,
    "token_cap" when the workflow token breaker stopped it (the program
    fallback is skipped then — no more spend after the cap), and "n/a"
    for other modes. max_workflow_tokens caps THIS run only (opt-in);
    None means no workflow-level token cap — the central budget (the
    user's 500,000/run + 16,000,000 total, enforced by the fused
    reserve + the run gate) is the sole authority (V67: the old
    WORKFLOW_MAX_TOKENS = 60,000 default is removed)."""
    import uuid
    if mode not in MODES:
        raise MafError("未知 MAF 模式：%s（可选：%s）" % (mode, "、".join(MODES)))
    if not isinstance(prompt, str) or not prompt.strip():
        raise MafError("问题为空")
    if os.getenv("ONE_ENABLE_AI") != "yes":
        raise MafError("AI 未启用")
    try:
        gateway._precheck(project_id)
    except gateway.GatewayError as e:
        raise MafError(str(e)) from None
    specs = _validate_agents([dict(s) for s in (agents or DEFAULT_AGENTS)])
    # MAF fix F-MAF-3: magentic gets its own manager instructions (progress
    # ledger JSON). A caller-supplied manager is used as-is; the default
    # for group_chat stays DEFAULT_MANAGER (group_chat JSON).
    if manager is not None:
        mgr_spec = dict(manager)
    elif mode == "magentic":
        mgr_spec = dict(MAGENTIC_MANAGER)
    else:
        mgr_spec = dict(DEFAULT_MANAGER)
    mgr_spec.setdefault("instructions", _DEFAULT_INSTRUCTIONS)
    # MAF fix F-MAF-2 (a): handoff only happens when a model invokes the
    # builder-added handoff tool. Tell each agent, in its own
    # instructions, exactly which tool to call and when. The original
    # instructions are kept for the program fallback (which must NOT
    # carry the directive — the tool does not exist on a plain agent).
    orig_instructions = {}
    if mode == "handoff":
        for s in specs:
            orig_instructions[s["name"]] = s.get("instructions") or _DEFAULT_INSTRUCTIONS
        names = [s["name"] for s in specs]
        for s in specs:
            s["instructions"] = _handoff_instructions(
                s, [n for n in names if n != s["name"]])
    models = [gateway.resolve_model(s["model"]) for s in specs]
    mgr_model = gateway.resolve_model(mgr_spec["model"])
    fused, base_url, key = _load_config()
    if not base_url or not key:
        raise MafNotConfigured("AI 未启用或缺少服务器端配置")
    try:
        fused.r4enforce.ensure_budget_file()
    except Exception as e:
        # V39 fail-stop: a missing/corrupt budget file refuses the run.
        if _is_budget_config_error(fused, e):
            raise MafError("预算配置错误：%s" % e) from None
    for m in models + [mgr_model]:
        check = getattr(fused, "check_model_allowed", None)
        if callable(check):
            try:
                check(m)
            except RuntimeError as e:
                raise MafError(str(e)) from None
    run_id = "maf-%s-%s" % (mode, uuid.uuid4().hex[:8])
    # Per-run meter (F-MAF-4/6/7): every model call the workflow makes —
    # participants and builder-internal manager calls alike — is recorded
    # here by _MeteredClient with its real usage, agent and model.
    # The meter is the single source of truth for the run total and for
    # settling the reservation (success or failure).
    meter = {"mode": mode, "run_id": run_id, "project_id": project_id,
             "fused": fused, "total": 0, "calls": 0, "by_agent": {},
             "fallback_active": False, "unknown_calls": 0,
             # 失控熔断：handoff 轮次上限（第二道防线；第一道是
             # _build_workflow 里的终止条件）。V67：工作流级 Token 熔断
             # 默认关闭（WORKFLOW_MAX_TOKENS = None，中央预算是唯一停
             # 表）；显式传 max_workflow_tokens 时仍按该值熔断。
             # turn_limit 按轮次计：首轮 + max_rounds 次移交。
             "max_total_tokens": (max_workflow_tokens
                                  if max_workflow_tokens is not None
                                  else WORKFLOW_MAX_TOKENS),
             "turn_limit": ((max_rounds or HANDOFF_MAX_ROUNDS) + 1
                            if mode == "handoff" else None),
             "turns": 0}
    messages = [{"role": "user", "content": prompt}]
    res_id = None
    reserved = 0
    # Upper-bound reservation: every agent may spend max_tokens of
    # completion, plus the manager.
    allowed = int(max_tokens) * (len(specs) + 1) if max_tokens else 1024
    res_id, reserved, _allowed = _reserve(
        fused, messages, allowed, key=run_id, role="maf", model=models[0])
    if _clients is not None:
        clients = list(_clients)
        need = len(specs) + (1 if mode in ("group_chat", "magentic") else 0)
        if len(clients) < need:
            # V39: no call issued -> "none" (refund), never leak the
            # reservation (same rule as the lock refusal below).
            _settle(fused, res_id, reserved, "none",
                    evidence="test client count insufficient, no call issued")
            raise MafError("测试 client 数量不足（需要 %d 个）" % need)
    else:
        clients = [_make_client(m, base_url, key) for m in models]
        if mode in ("group_chat", "magentic"):
            clients.append(_make_client(mgr_model, base_url, key))
    # Wrap every client (real or test seam) in the meter: one code path
    # for the trailing-turn guard and per-call accounting, whichever
    # client is underneath. The wrapper delegates everything else, so
    # the layered client's own function-invocation/middleware/telemetry
    # stacks still run inside it; the handoff builder's agent clone
    # keeps the wrapped client by reference.
    _names = [s["name"] for s in specs]
    _models = list(models)
    if mode in ("group_chat", "magentic"):
        _names.append(mgr_spec["name"])
        _models.append(mgr_model)
    clients = [_MeteredClient(c, m, n, meter)
               for c, m, n in zip(clients, _models, _names)]
    # V81: the reasoning-effort level is resolved once per run (env,
    # off by default) and threaded to every agent of this run --
    # participants, manager and the handoff fallback alike. v95 item 1:
    # the analyst resolves through _maf_agent_reasoning_effort, which
    # defaults it to "low" (see _MAF_ANALYST_REASONING_EFFORT); the
    # other agents keep the env value unchanged.
    _reasoning_effort = _maf_reasoning_effort()
    agent_objs = [_make_agent(s, c, max_tokens, persist=(mode == "handoff"),
                             reasoning_effort=_maf_agent_reasoning_effort(
                                 s.get("name"),
                                 analyst_reasoning_effort
                                 if s.get("name") == "analyst" else None))
                  for s, c in zip(specs, clients)]
    mgr_obj = None
    if mode in ("group_chat", "magentic"):
        mgr_obj = _make_agent(mgr_spec, clients[len(specs)], max_tokens,
                              reasoning_effort=_reasoning_effort)
    workflow = _build_workflow(mode, agent_objs, mgr_obj, max_rounds)
    try:
        if not gateway.LOCK.acquire(blocking=False):
            # V39: lock refused -> the run never issued a call -> "none"
            # (refund). Without this the reservation leaked into pending.
            _settle(fused, res_id, reserved, "none",
                    evidence="lock busy, no call issued")
            raise MafError("已有模型请求运行，请勿重复提交")
        try:
            result = asyncio.run(workflow.run(prompt))
        finally:
            gateway.LOCK.release()
    except _WorkflowCapError as e:
        # 达限截停：不是偶发失败，是上限按设计生效。已发生的调用都有
        # 计量（unknown_calls==0 时 total 可信）→ 按实结算 known，不
        # 是 uncertain（uncertain 会整笔保留待核对，夸大待处理）；有
        # 未知用量时才走通用 uncertain 路径。测试替身（_clients）从
        # 未调中转 → none 全额释放。
        if _clients is not None:
            _settle(fused, res_id, reserved, "none",
                    evidence="test double _clients, workflow cap %s"
                    % e.capped_at)
        elif meter.get("unknown_calls", 0) == 0 and meter.get("calls", 0) > 0:
            _settle(fused, res_id, reserved, "known",
                    actual=meter.get("total", 0),
                    evidence="workflow cap %s at %d tokens, %d calls"
                    % (e.capped_at, meter.get("total", 0),
                       meter.get("calls", 0)))
        else:
            _settle(fused, res_id, reserved, "uncertain",
                    evidence="workflow cap %s; metered total %d; %s"
                    % (e.capped_at, meter.get("total", 0), str(e)[:200]))
        try:
            _err_agent, _err_model = _error_attribution(meter, e)
            fused.log_call(_err_model, "maf", {},
                           meta={"http_status": None, "finish_reason": None,
                                 "mode": mode, "run_id": run_id,
                                 "agent": _err_agent},
                           error=str(e)[:500], project_id=project_id)
        except Exception:
            pass
        err = MafError("MAF 编排在上限处停止（%s），未自动重试：%s"
                       % (e.capped_at, e))
        err.non_retryable = True
        raise err from None
    except MafError:
        raise
    except Exception as e:
        # V39: F-MAF-6's settle(meter total) is now ONE branch of the
        # five-state decision. A simulated run (_clients) never touched
        # the relay -> "none" (full refund). A real run whose error
        # proves no generation (4xx) settles "known" with the metered
        # partial total. Any other failure -> "uncertain": keep the
        # whole reservation + pending, reconcile later. Never refund
        # a failure blindly.
        if _clients is not None:
            _settle(fused, res_id, reserved, "none",
                    evidence="test double _clients, relay never called")
        else:
            err_state = _classify_error(fused, error_text=str(e))
            if err_state == "none":
                _settle(fused, res_id, reserved, "known",
                        actual=meter.get("total", 0),
                        evidence="4xx rejection: %s" % str(e)[:200])
            else:
                _settle(fused, res_id, reserved, "uncertain",
                        evidence="metered total %d; %s"
                        % (meter.get("total", 0), str(e)[:300]))
        try:
            _err_agent, _err_model = _error_attribution(meter, e)
            fused.log_call(_err_model, "maf", {},
                           meta={"http_status": None, "finish_reason": None,
                                 "mode": mode, "run_id": run_id,
                                 "agent": _err_agent},
                           error=str(e)[:500], project_id=project_id)
        except Exception:
            pass
        raise MafError("MAF 编排失败；未自动重试：%s" % e) from None
    outputs = []
    for o in result.get_outputs():
        text = getattr(o, "text", None)
        if not isinstance(text, str):
            text = str(o)
        usage = _usage_from(o)
        outputs.append({"agent": _output_agent(o), "text": text, "usage": usage})
    # The ledger is written ONLY by _MeteringMiddleware (one row per real
    # model call, correct model + agent + mode + run_id). Logging here
    # again would double the rows. The run total is the metered total,
    # which also covers manager calls that never surface as outputs;
    # the outputs' usage sum is only a cross-check (max() guards the
    # pathological case where a call bypassed the middleware).
    handoff_path = "n/a"
    if mode == "handoff":
        # 任务 38 的改动，原样移植：返回后按输出轮次记达限。注意
        # rounds 在这里是输出条数（任务 38 / T5 测试的约定）；工作流
        # 内的真实移交次数由终止条件计数，达限的工作流返回时输出数
        # 一定 ≥ limit + 1，两处口径在达限点一致。
        rounds = len(outputs)
        rounds_limit = max_rounds or HANDOFF_MAX_ROUNDS
        if rounds >= rounds_limit:
            handoff_path = "max_rounds"
        elif (meter.get("max_total_tokens") is not None
                and meter.get("total", 0) >= meter["max_total_tokens"]):
            # Token 熔断已到：不再花一次 fallback 调用的钱。
            handoff_path = "token_cap"
        else:
            try:
                handoff_path, outputs = _handoff_fallback(
                    prompt, specs, models, agent_objs, outputs, meter,
                    max_tokens, orig_instructions,
                    reasoning_effort=_reasoning_effort)
            except _WorkflowCapError:
                # fallback 的那次调用撞上熔断：不补调、不抛错，诚实记停。
                handoff_path = "token_cap"
    outputs_total = sum((o.get("usage") or {}).get("total_tokens") or 0
                        for o in outputs)
    total_tokens = max(meter.get("total", 0), outputs_total)
    usage_known = meter.get("calls", 0) > 0 or outputs_total > 0
    # V39: a simulated run (_clients) is explicitly "none" — its fake
    # usage must never settle into the ledger (the 18,446 phantom came
    # from fake runs leaving reservations behind). A real run with any
    # usage-less call, or with no usage anywhere, is "unknown": keep
    # the reservation + pending, reconcile later. Only a fully metered
    # real run settles "known".
    if _clients is not None:
        _settle(fused, res_id, reserved, "none",
                evidence="test double _clients, relay never called")
    elif meter.get("unknown_calls", 0) > 0 or not usage_known:
        _settle(fused, res_id, reserved, "unknown",
                evidence="unknown_calls=%d meter_total=%d outputs_total=%d"
                % (meter.get("unknown_calls", 0), meter.get("total", 0),
                   outputs_total))
    else:
        _settle(fused, res_id, reserved, "known", actual=total_tokens)
    return {"mode": mode, "run_id": run_id, "outputs": outputs,
            "total_tokens": total_tokens if usage_known else None,
            "agents": [s["name"] for s in specs],
            "final_state": str(result.get_final_state()),
            "handoff_path": handoff_path,
            "empty_replies": meter.get("empty_replies", 0),
            "empty_reply_diagnostics": meter.get("empty_reply_diagnostics", []),
            "small_text_diagnostics": meter.get("small_text_diagnostics", []),
            "empty_reply_retry_errors": meter.get("empty_reply_retry_errors", 0)}
