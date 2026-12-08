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


_MAF_REASONING_EFFORT_LEVELS = (
    "none", "minimal", "low", "medium", "high", "xhigh", "max",
)


def _maf_reasoning_effort():
    """Reasoning-effort level from the environment, or None (off).
    Invalid values are ignored (not an error) so a typo can never
    break a run -- it just means no key is sent."""
    level = (os.environ.get("ONE_MAF_REASONING_EFFORT") or "").strip().lower()
    return level if level in _MAF_REASONING_EFFORT_LEVELS else None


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
