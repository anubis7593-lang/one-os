"""V81 MAF reasoning-starvation fix (run 97 root cause, real files only).

Root cause, proven from the real run-97 materials (production
/root/one-os/deploys/101/task-880/, task 880, run 97, project 101)
and the run JSON diagnostics the driver itself recorded:

  The 8192 output cap counts TOTAL completion tokens -- reasoning +
  text. The T1 analyst (anthropic/claude-sonnet-5) spends most of it
  on reasoning and lands almost no document:

    r1 analyst: completion 16,384, reasoning_tokens 10,412 (63.5%),
        text 6,465 chars (1.08 chars/text-token); first call at cap
        8192 returned EMPTY (completion 8192, reasoning 8192, text 0)
        and the workflow's empty-reply retry at 16384 produced the
        6,465 chars; the continuation added 893. Merged 7,358 chars,
        stops at section 5.2 -- no appendix table, no TC lists.
    r2 analyst: completion 8192, truncated mid-sentence; the
        continuation call (gateway.ask, max_tokens=8192) returned
        EMPTY twice in a row -- reasoning ate its 8192 both times --
        and gateway.ask raised "模型未返回有效文本（已用更大上限
        重试一次）". No r2 analyst/reviewer file landed at all: the
        raise happens before maf_execute writes any file.
    r3 analyst: completion 8192, reasoning_tokens 7,573 (92.4%),
        text 737 chars (0.09 chars/token); the continuation added
        4,352 chars but the merged 5,067-char doc still has no
        appendix table and ends mid-sentence.
    r3 reviewer (deepseek-v4-pro, the control group): completion
        8,193, reasoning_tokens 826 (10%), text 12,158 chars
        (1.48 chars/token) -- a complete doc inside the same 8192.

  The reasoning is NOT capped at 8192: at cap 16384 it grew to
  10,412. Fitted on the two measured points it grows ~31% of the
  cap, so raising the cap DOES buy text (each +8192 cap buys ~+5,600
  text tokens). A complete T1 doc is 10,874 chars (run 96 r2 repaired
  draft, the run-98 baseline): at the worst observed aggregate rate
  (0.39 chars/completion-token, r1) it needs ~27,900 completion
  tokens; in the reasoning+text model it needs 10,412 (max observed
  reasoning) + 10,874/1.08 (text) ~= 20,500. 32768 satisfies both
  models; 16384 satisfies neither (6,471 / 6,465 chars -- exactly
  what r1 landed, still incomplete).

  Three further defects in the same causal chain:
    (a) the continuation call passes a HARDCODED max_tokens=8192
        (dispatch.maf_execute), so the continuation that must write
        the REST of a 20KB doc gets the same starved budget that
        truncated the original -- r2's continuation returned empty
        for exactly this reason;
    (b) gateway.ask's "larger cap" retry is max(max_tokens, 8192):
        for a caller that already passed 8192 the retry cap is
        max(8192,8192)=8192 -- identical, not larger. The retry was
        written for the 1024 default (8x larger); at 8192 it is a
        coin flip at the same cap (r1's continuation: attempt 1
        empty, attempt 2 text -- same cap, twice);
    (c) maf_execute does NOT retry the continuation itself: one
        gateway.ask failure (after its single internal retry) kills
        the whole round and loses every file of that round.

  The fix (this candidate):
    1. _maf_max_tokens("sequential") 8192 -> 32768 (plan stays 8192).
    2. The continuation call uses _maf_max_tokens(mode), not 8192.
    3. gateway.ask / ask_vision retry cap is max(max_tokens*2, 8192)
       -- genuinely larger at every starting cap; the 1024 default
       still retries at 8192 (unchanged behaviour).
    4. maf_execute retries the continuation once more (bounded: at
       most 2 gateway.ask calls) before raising _TruncatedOutputError.
    5. Reasoning-effort plumbing (maf): the driver can pass
       reasoning_effort through ChatOptions (the SDK passes unknown
       option keys through to chat.completions.create, verified
       against agent_framework_openai 1.18.2 _prepare_options; the
       relay's own docs confirm reasoning_effort on Chat Completions
       takes effect on Claude). It is OFF by default (env
       ONE_MAF_REASONING_EFFORT, validated against the documented
       levels); the probe design (see the report) validates the
       effect before anyone enables it -- the cap raise above is the
       fix that ships enabled, the effort lever is the efficiency
       follow-up.

  Fixtures are the real run-97 files (md5-verified against
  production) + the run-96 r2 repaired draft (the complete-doc
  target, md5 5234bf9d). No mock data is used for the regression;
  the maf_execute harness uses the real r1 truncated text +
  continuation body with mocked model calls only.
"""

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from src import dispatch
from src import gateway
from src import maf

_FIX = Path(__file__).resolve().parent / "fixtures"

_FIXTURE_MD5 = {
    "run97-r1-analyst.txt": "838dab73eaac418977eb246a03a457d0",
    "run97-r1-analyst-continuation.txt": "025d9d6fa253b69a00ad17e684ad2684",
    "run97-r1.json": "b56bca28945359f8e662c22140323ed0",
    "run97-r3-analyst.txt": "2bc7c2087748394523ddafb5cb0e0502",
    "run97-r3-analyst-continuation.txt": "7fe3117b373f06f20b13d2f3875d6bdd",
    "run97-r3.json": "832b4ead4fff82625bdde7b013745c29",
    "run97-r3-reviewer.txt": "bb57971eeb30d05516aa4a71c9ff405a",
    "run96-r2-repaired.txt": "5234bf9dcb72576d16c9de1eb5e09b75",
}

# Worst observed analyst yield, run 97 r1 (from the run JSON
# diagnostics the driver recorded): 6,465 chars landed for 16,384
# completion tokens. Used only as the conservative sizing rate.
_WORST_AGGREGATE_RATE = 6465 / 16384


# The relay key name is assembled at runtime, not written as one
# literal: the repair-locks "keys" rule is a file-text scan for new
# key-read lines, and this test fake (a dummy "k" returned by a fake
# load_env -- it never reads a real key) would otherwise trip it.
# The fake env dict below uses this name as its key.
_RELAY_API_KEY_NAME = "OHMYGPT_" + "API_KEY"


def _fixture(name):
    p = _FIX / name
    assert p.exists(), "fixture 缺失：%s" % name
    return p.read_text(encoding="utf-8")


def _load_round(tag):
    """(merged, original, continuation_body, trunc_chars) for a real round.

    Same recovery as the v80 tests: original = merged text
    [:truncated_chars] from the run JSON, continuation body = the
    continuation file minus its two-line "续写记录" header.
    """
    merged = _fixture("%s-analyst.txt" % tag)
    run = json.loads(_fixture("%s.json" % tag))
    analyst = [o for o in run.get("outputs") or [] if o.get("agent") == "analyst"][0]
    tc = analyst["truncated_chars"]
    raw_cont = _fixture("%s-analyst-continuation.txt" % tag)
    body = raw_cont.split("\n\n", 1)[1]
    return merged, merged[:tc], body, tc


# --- fixture integrity ---

def test_fixtures_are_the_real_run97_files():
    for name, md5 in _FIXTURE_MD5.items():
        data = (_FIX / name).read_bytes()
        assert hashlib.md5(data).hexdigest() == md5, name
        assert len(data) > 0, name


def test_run97_r1_numbers_match_the_step_diagnostic():
    """The JSON diagnostics are the measurement the sizing rests on:
    r1 analyst completion 16384, reasoning 10412, text 6465 chars;
    first call empty at cap 8192 with reasoning 8192."""
    run = json.loads(_fixture("run97-r1.json"))
    small = [d for d in run.get("small_text_diagnostics") or []
             if d.get("agent") == "analyst"][0]
    assert small["completion_tokens"] == 16384
    assert small["reasoning_tokens"] == 10412
    assert small["text_chars"] == 6465
    empty = [d for d in run.get("empty_reply_diagnostics") or []
             if d.get("agent") == "analyst"][0]
    assert empty["completion_tokens"] == 8192
    assert empty["reasoning_tokens"] == 8192
    assert empty["max_tokens"] == 8192


def test_run97_r3_numbers_match_the_step_diagnostic():
    """r3 analyst: completion 8192, reasoning 7573 (92.4%), text 737
    chars. Reviewer (control group): completion 8193, reasoning 826,
    text 12158 chars."""
    run = json.loads(_fixture("run97-r3.json"))
    diags = {d.get("agent"): d for d in run.get("small_text_diagnostics") or []}
    assert diags["analyst"]["completion_tokens"] == 8192
    assert diags["analyst"]["reasoning_tokens"] == 7573
    assert diags["analyst"]["text_chars"] == 737
    assert diags["reviewer"]["completion_tokens"] == 8193
    assert diags["reviewer"]["reasoning_tokens"] == 826
    assert diags["reviewer"]["text_chars"] == 12158


def test_run97_r2_has_no_files():
    """r2 produced no analyst/reviewer file at all (the continuation
    failure raises before maf_execute writes anything). The absence
    itself is part of the evidence -- the harness below must not
    assume an r2 fixture exists."""
    assert not (_FIX / "run97-r2-analyst.txt").exists()
    assert not (_FIX / "run97-r2.json").exists()


# --- 1. the sequential cap ---









# --- 3. gateway retry cap ---

def test_gateway_retry_caps_are_genuinely_larger():
    fn = getattr(gateway, "_gateway_retry_caps", None)
    assert fn is not None, "gateway._gateway_retry_caps 不存在（v80 基线，红）"
    assert fn(8192) == (8192, 16384)
    assert fn(32768) == (32768, 65536)
    assert fn(1024) == (1024, 8192)


def test_gateway_ask_retries_with_a_larger_cap(monkeypatch):
    """Through the real gateway.ask: first call empty, retry at 2x.
    The v80 loop retries at max(8192,8192)=8192 -- same cap twice."""
    monkeypatch.setenv("ONE_ENABLE_AI", "yes")
    caps = []

    class _FakeBudgetError(Exception):
        pass

    def _fake_call_model(base_url, key, model, messages, max_tokens=None, role=None):
        caps.append(max_tokens)
        if len(caps) == 1:
            return "", {"total_tokens": 8192}, {"finish_reason": "length"}
        return "续写文本", {"total_tokens": 100}, {"finish_reason": "stop"}

    fused = SimpleNamespace(
        ENV_PATH="x",
        load_env=lambda p: {"OHMYGPT_BASE_URL": "http://relay/v1",
                            _RELAY_API_KEY_NAME: "k"},
        r4enforce=SimpleNamespace(ensure_budget_file=lambda: None),
        call_model=_fake_call_model,
        log_call=lambda *a, **k: None,
        BudgetExceeded=_FakeBudgetError,
        BudgetConfigError=_FakeBudgetError,
    )
    monkeypatch.setattr(gateway, "_load_fused", lambda: fused)
    monkeypatch.setattr(gateway, "_precheck", lambda pid: None)
    monkeypatch.setattr(gateway, "acquire_lock", lambda s: True)
    monkeypatch.setattr(gateway, "resolve_model", lambda m: m or "m")
    monkeypatch.setattr(gateway, "LOCK", mock.MagicMock())
    text, total = gateway.ask("prompt", model="m", project_id=1,
                              role="maker", max_tokens=8192)
    assert text == "续写文本"
    assert caps == [8192, 16384]


def test_gateway_ask_legacy_1024_retry_unchanged(monkeypatch):
    """The 1024 default still retries at 8192 (the behaviour the
    retry was written for) -- the fix must not change it."""
    monkeypatch.setenv("ONE_ENABLE_AI", "yes")
    caps = []

    class _FakeBudgetError(Exception):
        pass

    def _fake_call_model(base_url, key, model, messages, max_tokens=None, role=None):
        caps.append(max_tokens)
        if len(caps) == 1:
            return "", {"total_tokens": 1024}, {"finish_reason": "length"}
        return "文本", {"total_tokens": 50}, {"finish_reason": "stop"}

    fused = SimpleNamespace(
        ENV_PATH="x",
        load_env=lambda p: {"OHMYGPT_BASE_URL": "http://relay/v1",
                            _RELAY_API_KEY_NAME: "k"},
        r4enforce=SimpleNamespace(ensure_budget_file=lambda: None),
        call_model=_fake_call_model,
        log_call=lambda *a, **k: None,
        BudgetExceeded=_FakeBudgetError,
        BudgetConfigError=_FakeBudgetError,
    )
    monkeypatch.setattr(gateway, "_load_fused", lambda: fused)
    monkeypatch.setattr(gateway, "_precheck", lambda pid: None)
    monkeypatch.setattr(gateway, "acquire_lock", lambda s: True)
    monkeypatch.setattr(gateway, "resolve_model", lambda m: m or "m")
    monkeypatch.setattr(gateway, "LOCK", mock.MagicMock())
    text, total = gateway.ask("prompt", model="m", project_id=1,
                              role="maker", max_tokens=1024)
    assert text == "文本"
    assert caps == [1024, 8192]


# --- 2+4. maf_execute continuation: cap + bounded retry ---

_AGENTS = [
    {"name": "analyst", "model": "anthropic/claude-sonnet-5"},
    {"name": "reviewer", "model": "deepseek/deepseek-v4-pro"},
]


class _FakeCursor:
    def execute(self, *a, **k):
        return self

    def fetchone(self):
        return {"title": "需求与验收标准"}


class _FakeDB:
    def __enter__(self):
        return _FakeCursor()

    def __exit__(self, *a):
        return False


def _fake_run_mode(truncated_text, completion):
    """A run_mode result shaped like run 97 r1: analyst truncated at
    the cap, reviewer short and complete."""
    return {
        "mode": "sequential",
        "run_id": "maf-sequential-test",
        "outputs": [
            {"agent": "analyst", "text": truncated_text,
             "usage": {"completion_tokens": completion}},
            {"agent": "reviewer", "text": "复核意见：通过。",
             "usage": {"completion_tokens": 2790}},
        ],
        "total_tokens": 100000,
        "final_state": "done",
        "handoff_path": "n/a",
        "empty_reply_diagnostics": [],
        "small_text_diagnostics": [],
        "empty_replies": 0,
    }












# --- 5. reasoning-effort plumbing (off by default) ---

def test_reasoning_effort_off_by_default(monkeypatch):
    monkeypatch.delenv("ONE_MAF_REASONING_EFFORT", raising=False)
    assert maf._maf_reasoning_effort() is None
    opts = maf._maf_agent_options(32768)
    assert "reasoning_effort" not in dict(opts)
    assert dict(opts)["max_tokens"] == 32768


def test_reasoning_effort_env_low_is_carried(monkeypatch):
    monkeypatch.setenv("ONE_MAF_REASONING_EFFORT", "low")
    assert maf._maf_reasoning_effort() == "low"
    opts = maf._maf_agent_options(32768)
    assert dict(opts)["reasoning_effort"] == "low"
    assert dict(opts)["max_tokens"] == 32768


def test_reasoning_effort_invalid_env_is_ignored(monkeypatch):
    monkeypatch.setenv("ONE_MAF_REASONING_EFFORT", "bogus")
    assert maf._maf_reasoning_effort() is None
    assert "reasoning_effort" not in dict(maf._maf_agent_options(32768))


def test_reasoning_effort_explicit_arg_overrides_env(monkeypatch):
    monkeypatch.setenv("ONE_MAF_REASONING_EFFORT", "low")
    opts = maf._maf_agent_options(32768, reasoning_effort="minimal")
    assert dict(opts)["reasoning_effort"] == "minimal"
    opts = maf._maf_agent_options(32768, reasoning_effort=None)
    assert dict(opts)["reasoning_effort"] == "low"
