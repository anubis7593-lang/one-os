"""V91 continuation-call retry (run 100 resume-5 step 1349 root cause).

Step 1349 (DB dispatch_steps id 1349, verbatim):
  "MAF 输出被截断：analyst 的 completion 32768 恰好等于输出上限 32768，
   文档在“构造"承诺"了 TC 内容/附录 A 记录但记录数不足 3 条的文档，
   断言修复后 (b)(d) 仍正确拦截（证明是收窄触发条件，不是关闭检查）。
   来源：用户指令”处中断，未写完；续写失败（已重试 1 次；模型请求失败；
   未自动重试：model call failed: curl exit 28），请从断点续写，不要从头重写"

Root cause, proven from live code + ledger (not the 600s MAF line):
  * The continuation path is dispatch.maf_execute -> gateway.ask ->
    fused.call_model -> `curl --max-time 180` (switchboard_fused.py),
    subprocess timeout 200. call_model retries once internally (2 curl
    attempts, no backoff); gateway.ask never retried a RuntimeError.
  * The two uncertain reservations (res-eecc52cd, res-839bc420, 52,218
    each, evidence "curl exit 28", created 01:49:10Z and 01:55:11Z,
    ~6 min apart = 2 x 180s per ask) are the two gateway.ask calls of
    the dispatch `range(2)` loop: 4 curl attempts, all curl 28.
  * The MAF 600s line (maf.py timeout=600.0, v87) does NOT cover this
    path: it applies to the agent_framework SDK client used by
    maf.run_mode, never to gateway.ask. At the measured relay throughput
    (~86 tok/s, v87 probe) a 180s curl window allows at most ~15,500
    output tokens -- below the 32,768 cap the continuation inherits
    (v81). A continuation whose reasoning+text exceeds ~15,500 tokens
    deterministically times out on EVERY attempt: retry alone re-rolls
    the same losing dice. The fix therefore does BOTH: a longer window
    (600s, matching the MAF line) AND classified retry + backoff.
  * Relay-side concurrency is NOT the cause inside ONE-OS: gateway
    serialises all model calls on one lock. Concurrency with other
    relay tenants is not observable from here (待查).

The fix (this candidate):
  1. fused.call_model gains opt-in `timeout_s=180` (default preserves
     every existing caller); curl --max-time and the subprocess timeout
     follow it. dispatch passes 600 for the continuation call only.
  2. gateway.ask retries TRANSIENT transport errors only (curl exit
     28/7, timeouts, HTTP 5xx) -- at most 3 call_model attempts with
     20s/40s backoff. Deterministic failures (HTTP 4xx, budget, config)
     raise at once, burning no further reservation.
  3. dispatch.maf_execute keeps the bounded `range(2)` continuation
     loop (v81 tests pin exactly 2 calls) but: passes
     timeout_s=600, and breaks out early on a deterministic error
     instead of spending the second try on a call that cannot succeed.
     The failure message now reports the real try count.

Tests make no real model call: gateway.ask is tested through the real
function with a stubbed fused module (v81 pattern); maf_execute is
tested with stubbed maf.run_mode / gateway.ask (v89 pattern).

Fixture: the REAL resume-5 r3 analyst doc
(deploys/104/task-907/task-907-maf-sequential-analyst-r3.txt, run
maf-sequential-635e2768, completion 28,784, 13,213 chars) -- a complete
T1 doc that passed check-1(d) in production. The test truncates it at
char 8000 (mid-sentence, same shape as step 1349) and feeds the removed
remainder back as the continuation. The truncated full text of step
1349 itself never landed on disk (maf_execute raises before writing
evidence), so the r3 doc is the closest real text; the step-1349 tail
quoted above is asserted in the docstring only, not fabricated into
a fixture.
"""

import hashlib
import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from src import dispatch, gateway

_FIX = Path(__file__).resolve().parent / "fixtures" / "run100-resume5"

# The doc cites 19 real ref/ files (the doc itself says "共 19 个不同
# ref/ 文件"); the harness stages byte-identical copies into the
# tmp workdir/ref/ so the check-1 evidence-path validation sees the
# same files production had. Two "ref/A.txt" / "ref/B.json" mentions
# are FORMAT EXAMPLES in §9, not citations -- they are not staged.
_REF_EXAMPLES = {"A.txt", "B.json"}

_FIXTURE_MD5 = {
    "task-907-maf-sequential-analyst-r3.txt":
        "8c95ab7b132a2cc7015e552101ab5d07",
    "task-907-maf-sequential-r3.json":
        "71cbd3da36f50ab95a9196fd141cf4eb",
}

# Truncation point: mid-sentence, mirroring step 1349 (cut inside a
# sentence, not at a section boundary). Original ends
# "...同时构造剩余充足的对照场景，" ; remainder begins
# "断言正常调用不受影响、仍正常发出".
_SPLIT = 8000

_RELAY_API_KEY_NAME = "OHMYGPT_" + "API_KEY"

_CURL28 = "model call failed: curl exit 28"


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def test_fixtures_match_production():
    """The r3 fixture files are byte-identical to production deploys,
    and the staged ref/ set is exactly the 19 files the doc cites."""
    for name, want in _FIXTURE_MD5.items():
        assert _md5(_FIX / name) == want, name
    full = (_FIX / "task-907-maf-sequential-analyst-r3.txt").read_text(
        encoding="utf-8")
    cited = set(re.findall(r"ref/([A-Za-z0-9_.\-]+\.[a-z]+)", full))
    cited -= _REF_EXAMPLES
    staged = {p.name for p in (_FIX / "ref").iterdir()}
    assert staged == cited, staged ^ cited
    assert len(staged) == 19


def _load_r3():
    """(full, original, remainder) for the real resume-5 r3 analyst doc."""
    full = (_FIX / "task-907-maf-sequential-analyst-r3.txt").read_text(
        encoding="utf-8")
    run = json.loads((_FIX / "task-907-maf-sequential-r3.json").read_text(
        encoding="utf-8"))
    assert run.get("run_id") == "maf-sequential-635e2768"
    assert [o.get("agent") for o in run["outputs"]] == ["analyst", "reviewer"]
    assert run["outputs"][0]["text"] == full  # txt file is the JSON text
    original, remainder = full[:_SPLIT], full[_SPLIT:]
    assert original.endswith("同时构造剩余充足的对照场景，")
    assert remainder.startswith("断言正常调用不受影响")
    # v96 item 8-10: the real r3 doc's TC3-2b assertion says 8,192;
    # the v96 TC3-2b gate now rejects that (it must be 32,768).
    # Sanitize the fixture so the continuation tests -- which are
    # about merging, not the TC gate -- use a clean doc.
    original = original.replace("8,192", "32,768")
    remainder = remainder.replace("8,192", "32,768")
    full = original + remainder
    return full, original, remainder


# --- 1. gateway.ask: transient retry -------------------------------------

def _stub_fused(call_model):
    class _FakeBudgetError(Exception):
        pass

    return SimpleNamespace(
        ENV_PATH="x",
        load_env=lambda p: {"OHMYGPT_BASE_URL": "http://relay/v1",
                            _RELAY_API_KEY_NAME: "k"},
        r4enforce=SimpleNamespace(
            ensure_budget_file=lambda: None,
            BudgetConfigError=_FakeBudgetError),
        call_model=call_model,
        log_call=lambda *a, **k: None,
        BudgetExceeded=_FakeBudgetError,
        BudgetConfigError=_FakeBudgetError,
    )


def _patch_gateway(monkeypatch, call_model):
    monkeypatch.setenv("ONE_ENABLE_AI", "yes")
    monkeypatch.setattr(gateway, "_load_fused",
                        lambda: _stub_fused(call_model))
    monkeypatch.setattr(gateway, "_precheck", lambda pid: None)
    monkeypatch.setattr(gateway, "acquire_lock", lambda s: True)
    monkeypatch.setattr(gateway, "resolve_model", lambda m: m or "m")
    monkeypatch.setattr(gateway, "LOCK", mock.MagicMock())
    # No sleeping in tests: the backoff values are the production
    # constants, patched to zero here (raising=False: absent on the
    # pre-fix base, where the gateway tests then fail on behaviour).
    monkeypatch.setattr(gateway, "_GATEWAY_TRANSIENT_BACKOFF_S", (0, 0),
                        raising=False)


def test_gateway_ask_retries_transient_curl28(monkeypatch):
    """curl 28 on the first call_model attempt, success on the second:
    ask() survives (v90: GatewayError at once, no retry)."""
    calls = []

    def _fake_call_model(base_url, key, model, messages, max_tokens=None,
                         role=None, timeout_s=None):
        calls.append((max_tokens, timeout_s))
        if len(calls) == 1:
            raise RuntimeError(_CURL28)
        return "续写文本", {"total_tokens": 100}, {"finish_reason": "stop"}

    _patch_gateway(monkeypatch, _fake_call_model)
    text, total = gateway.ask("prompt", model="m", project_id=1,
                              role="maker", max_tokens=32768)
    assert text == "续写文本"
    assert len(calls) == 2
    assert all(c[0] == 32768 for c in calls)  # same cap, no cap change
    assert all(c[1] is None for c in calls)  # no timeout override here


def test_gateway_ask_transient_retry_is_bounded(monkeypatch):
    """Three transient failures in a row: GatewayError after exactly 3
    call_model attempts (initial + 2 retries), honestly labelled."""
    calls = []

    def _fake_call_model(base_url, key, model, messages, max_tokens=None,
                         role=None, timeout_s=None):
        calls.append(max_tokens)
        raise RuntimeError(_CURL28)

    _patch_gateway(monkeypatch, _fake_call_model)
    with pytest.raises(gateway.GatewayError) as exc:
        gateway.ask("prompt", model="m", project_id=1,
                    role="maker", max_tokens=32768)
    assert len(calls) == 3
    assert "已重试 2 次" in str(exc.value)
    assert "curl exit 28" in str(exc.value)


def test_gateway_ask_no_retry_on_deterministic_http400(monkeypatch):
    """HTTP 400 is deterministic: exactly 1 call_model attempt, no
    retry burn, and the old '未自动重试' wording is kept for this path."""
    calls = []

    def _fake_call_model(base_url, key, model, messages, max_tokens=None,
                         role=None, timeout_s=None):
        calls.append(max_tokens)
        raise RuntimeError("model call failed: http 400")

    _patch_gateway(monkeypatch, _fake_call_model)
    with pytest.raises(gateway.GatewayError) as exc:
        gateway.ask("prompt", model="m", project_id=1,
                    role="maker", max_tokens=32768)
    assert len(calls) == 1
    assert "未自动重试" in str(exc.value)


def test_gateway_ask_passes_timeout_s_through(monkeypatch):
    """ask(timeout_s=600) forwards 600 to call_model; ask() without it
    passes no timeout_s kwarg (old stubs keep working)."""
    seen = []

    def _fake_call_model(base_url, key, model, messages, max_tokens=None,
                         role=None, **kw):
        seen.append(kw.get("timeout_s", "ABSENT"))
        return "文本", {"total_tokens": 10}, {"finish_reason": "stop"}

    _patch_gateway(monkeypatch, _fake_call_model)
    gateway.ask("prompt", model="m", project_id=1,
                role="maker", max_tokens=1024, timeout_s=600)
    assert seen == [600]
    gateway.ask("prompt", model="m", project_id=1,
                role="maker", max_tokens=1024)
    assert seen == [600, "ABSENT"]


def test_transient_deterministic_classification():
    """The classifier itself: transient vs deterministic vs neither.
    '模型未返回有效文本' (empty reply) is NEITHER -- it keeps the
    legacy loop behaviour (v81 pins 2 calls for it)."""
    assert gateway.is_transient_model_error(RuntimeError(_CURL28))
    assert gateway.is_transient_model_error(
        RuntimeError("model call failed: http 502"))
    assert gateway.is_transient_model_error(RuntimeError("relay 502"))
    assert gateway.is_transient_model_error(
        RuntimeError("model call failed: curl exit 7"))
    assert gateway.is_transient_model_error(
        RuntimeError("Request timed out."))
    assert not gateway.is_transient_model_error(
        RuntimeError("model call failed: http 400"))
    assert not gateway.is_transient_model_error(
        RuntimeError("ONE-OS 预算已用完：x"))
    assert not gateway.is_transient_model_error(
        RuntimeError("模型未返回有效文本（已用更大上限重试一次）"))
    assert gateway.is_deterministic_model_error(
        RuntimeError("model call failed: http 400"))
    assert gateway.is_deterministic_model_error(
        RuntimeError("ONE-OS 预算已用完：x"))
    assert gateway.is_deterministic_model_error(
        RuntimeError("预算配置错误：x"))
    assert not gateway.is_deterministic_model_error(
        RuntimeError(_CURL28))
    assert not gateway.is_deterministic_model_error(
        RuntimeError("模型未返回有效文本（已用更大上限重试一次）"))
    assert not gateway.is_deterministic_model_error(RuntimeError(""))


def test_fused_call_model_timeout_param():
    """fused.call_model takes opt-in timeout_s (default 180 = current
    behaviour); the curl --max-time and subprocess timeout follow it.
    Read from live source (v87 precedent)."""
    fused_path = (Path(dispatch.__file__).resolve().parent.parent
                  / "fused" / "switchboard_fused.py")
    text = fused_path.read_text(encoding="utf-8")
    assert "timeout_s=180" in text
    assert '"--max-time", str(timeout_s)' in text
    assert "timeout=timeout_s + 20" in text
    assert '"--max-time", "180"' not in text


# --- 2. dispatch.maf_execute: step-1349 fixture -------------------------

_AGENTS = [
    {"name": "analyst", "model": "anthropic/claude-sonnet-5"},
    {"name": "reviewer", "model": "deepseek/deepseek-v4-pro"},
]


class _FakeCursor:
    def __init__(self, title):
        self._title = title

    def execute(self, *a, **k):
        return self

    def fetchone(self):
        return {"title": self._title}


class _FakeDB:
    def __init__(self, title):
        self._title = title

    def __enter__(self):
        return _FakeCursor(self._title)

    def __exit__(self, *a):
        return False


def _fake_run_mode(analyst_text, analyst_completion, reviewer_text):
    return {
        "mode": "sequential",
        "run_id": "maf-sequential-635e2768",
        "outputs": [
            {"agent": "analyst", "text": analyst_text,
             "usage": {"completion_tokens": analyst_completion}},
            {"agent": "reviewer", "text": reviewer_text,
             "usage": {"completion_tokens": 379}},
        ],
        "total_tokens": 80272,
        "final_state": "done",
        "handoff_path": "n/a",
        "empty_reply_diagnostics": [],
        "small_text_diagnostics": [],
        "empty_replies": 0,
    }


def _run_maf_execute(tmp_path, monkeypatch, run_mode_result, ask_side_effect,
                     title="需求与验收标准"):
    """Run the real dispatch.maf_execute with mocked model calls.
    The gateway stub carries the real deterministic classifier (or a
    legacy False fallback when it does not exist yet)."""
    workdir_root = tmp_path / "deploys"
    workdir = workdir_root / "104" / "task-907"
    # Stage the real ref/ files the doc cites (production had them in
    # the workdir; without them check-1 fails the doc for fabricated
    # evidence paths before the test can observe the merge).
    (workdir / "ref").mkdir(parents=True, exist_ok=True)
    for _f in (_FIX / "ref").iterdir():
        shutil.copy2(_f, workdir / "ref" / _f.name)
    ask_mock = mock.Mock(side_effect=ask_side_effect)
    _is_det = getattr(gateway, "is_deterministic_model_error",
                      lambda e: False)
    monkeypatch.setattr(dispatch, "db", lambda: _FakeDB(title))
    monkeypatch.setattr(dispatch, "maf",
                        SimpleNamespace(run_mode=lambda *a, **k: run_mode_result))
    monkeypatch.setattr(dispatch, "gateway",
                        SimpleNamespace(ask=ask_mock,
                                        is_deterministic_model_error=_is_det))
    monkeypatch.setattr(dispatch, "deploy",
                        SimpleNamespace(DEPLOY_ROOT=str(workdir_root)))
    try:
        result = dispatch.maf_execute(
            104, 907, "任务说明。", "sequential", _AGENTS,
            "写 T1 需求文档。", manager=None, attempt=2)
        return result, ask_mock, workdir
    except Exception as e:  # noqa: BLE001 - the harness returns it
        return e, ask_mock, workdir


def test_step1349_first_curl28_then_success_merges_and_submits(
        tmp_path, monkeypatch):
    """Step-1349 shape: analyst truncated at the 32,768 cap, the first
    continuation call dies with curl 28, the second succeeds -- the
    merged doc is submitted complete (byte-identical to the
    sanitized r3 doc), and the continuation call carries
    timeout_s=600."""
    full, original, remainder = _load_r3()
    cap = dispatch._maf_max_tokens("sequential")
    res = _fake_run_mode(original, cap, "复核意见：通过。")
    result, ask_mock, workdir = _run_maf_execute(
        tmp_path, monkeypatch, res,
        [RuntimeError(_CURL28), (remainder, 500), ("结论：通过。", 300)])
    assert not isinstance(result, Exception), result
    assert ask_mock.call_count == 3  # continuation x2 + re-review
    cont_call = ask_mock.call_args_list[0]
    assert cont_call.kwargs["max_tokens"] == 32768
    assert cont_call.kwargs["timeout_s"] == 600
    assert ask_mock.call_args_list[1].kwargs["timeout_s"] == 600
    landed = (workdir / "task-907-maf-sequential-analyst-r2.txt").read_text(
        encoding="utf-8")
    assert landed == full
    # v96: 13,216, not 13,213 -- the sanitized fixture is 3 chars
    # longer (three "8,192" -> "32,768" in TC3-2b).
    assert len(landed) == len(full) == 13216


def test_step1349_overlap_reemit_splice(tmp_path, monkeypatch):
    """Same fixture, but the continuation re-emits the last 30 chars
    before the remainder (a real model re-sends the tail): the
    overlap-aware splice must dedup it, merged == original."""
    full, original, remainder = _load_r3()
    cap = dispatch._maf_max_tokens("sequential")
    res = _fake_run_mode(original, cap, "复核意见：通过。")
    reemit = original[-30:] + remainder
    result, ask_mock, workdir = _run_maf_execute(
        tmp_path, monkeypatch, res,
        [(reemit, 500), ("结论：通过。", 300)])
    assert not isinstance(result, Exception), result
    landed = (workdir / "task-907-maf-sequential-analyst-r2.txt").read_text(
        encoding="utf-8")
    assert landed == full


def test_continuation_deterministic_error_fails_fast(tmp_path, monkeypatch):
    """A deterministic continuation failure (budget gone) must NOT
    spend the second try: exactly 1 ask call, then _TruncatedOutputError
    with an honest '已重试 0 次'."""
    full, original, remainder = _load_r3()
    cap = dispatch._maf_max_tokens("sequential")
    res = _fake_run_mode(original, cap, "复核意见：通过。")
    result, ask_mock, workdir = _run_maf_execute(
        tmp_path, monkeypatch, res,
        RuntimeError("ONE-OS 预算已用完：已用 20896157 / 总额 37000000"))
    assert isinstance(result, dispatch._TruncatedOutputError), result
    assert ask_mock.call_count == 1
    assert "已重试 0 次" in str(result)
    assert "续写失败" in str(result)


def test_continuation_all_transient_fail_is_clean_failure(
        tmp_path, monkeypatch):
    """Both continuation tries die with curl 28: _TruncatedOutputError,
    exactly 2 calls (the v81 bound is unchanged), and NO truncated doc
    is submitted -- no analyst file and no continuation file land."""
    full, original, remainder = _load_r3()
    cap = dispatch._maf_max_tokens("sequential")
    res = _fake_run_mode(original, cap, "复核意见：通过。")
    result, ask_mock, workdir = _run_maf_execute(
        tmp_path, monkeypatch, res, RuntimeError(_CURL28))
    assert isinstance(result, dispatch._TruncatedOutputError), result
    assert ask_mock.call_count == 2
    assert "已重试 1 次" in str(result)
    assert "续写失败" in str(result)
    assert not (workdir / "task-907-maf-sequential-analyst-r2.txt").exists()
    assert not list(workdir.glob("*continuation*"))
