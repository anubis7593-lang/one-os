"""V83 timeout + citation fix (run 99 root causes, real files only).

run 99 (project 103, task 898) FAILED 81,256/300,000: T1 blocked
after three rounds, T2 never ran, no candidate. Two distinct causes
(observer report OBS-RUN99-20261205):

  (a) Model-side citation abbreviation (NEW mechanism, sixth of the
      T1 six-loss streak; NOT a repeat of the run 94/98 mechanism):
      the r2 analyst wrote `ref/platform-snapshot.txt/json` on line 9
      -- one glued path standing for TWO real files
      (platform-snapshot.txt + platform-snapshot.json, both present
      in ref/). The v82 regex judged it correctly: the glued path
      does not exist, so the citation gate rightly refused the doc.
      The gate was right; the model needs a repairable diagnosis,
      not a bare "does not exist". The fix: when a fabricated path
      looks like `A.ext/B` and A.ext plus the sibling file resolve
      to real files under ref/, the rejection names the two real
      files and tells the next round to cite them separately.
      IRON RULE (observer §6.3, failure standard): `/` is a legal
      path separator -- it must NEVER be added to the _REF_PATH_RE
      stop set, or every real nested path breaks. The regex is
      untouched; only the diagnosis improves.

  (b) Two MAF orchestration timeouts (r1, r3), each 0 tokens, each
      raising MafError "MAF 编排失败；未自动重试：... Request timed
      out." (APITimeoutError, client timeout 300.0s, max_retries=0
      in maf.py). The driver counted each as one of the three
      strikes, so two transient infrastructure failures ate 2/3 of
      the tolerance and the single content failure (a) became the
      killing strike. The fix: a 0-token timeout inside one attempt
      retries WITHOUT consuming the attempt, bounded at 2
      non-counting retries per attempt (a third timeout failure
      counts as the strike and the attempt ends). The bound is
      load-bearing: without it a dead relay would loop forever
      inside one attempt.

  Fixtures are the real run-99 r2 analyst doc (md5-verified against
  production /root/one-os/deploys/103/task-898/) and the real run-99
  DB instruction (md5-verified against dispatch_runs id=99). No mock
  data is used for the regression; the maf_execute end-to-end tests
  use mocked model calls only (v82 harness shape).
"""

import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from src import dispatch

_FIX = Path(__file__).resolve().parent / "fixtures"

_FIXTURE_MD5 = {
    "run99-r2-analyst.txt": "5f4b4280bcf8b0724c9f91e889927813",
    "run99-instruction.txt": "1261da0f10e2f94246008e19287579e7",
}

# The real run-99 ref/ set: /root/one-os/deploys/103/task-898/ref/
# (19 files, as listed on production).
_RUN99_REF_FILES = [
    "LESSON-RECORDS-DRY-RUN.md",
    "LIVE-PAGE-PROOF-RUN98-20261205.md",
    "PROBE-A-V81-RESULT-20261205.md",
    "RUN95-AUDIT.txt",
    "RUN95-T1-R3-ANALYST.txt",
    "RUN95-T1-R3-REVIEWER.txt",
    "RUN96-AUDIT.txt",
    "RUN96-T1-R2-ANALYST.txt",
    "RUN96-T1-R2-REPAIRED.txt",
    "RUN96-T1-R3-ANALYST.txt",
    "RUN96-T1-R3-REVIEWER.txt",
    "RUN97-AUDIT.txt",
    "RUN97-T1-R3-ANALYST.txt",
    "RUN98-T1-R2-ANALYST.txt",
    "RUN98-T1-R3-ANALYST.txt",
    "V82-CITATION-REGEX-20261205.md",
    "platform-snapshot.json",
    "platform-snapshot.txt",
    "repro_t1_regex.py",
]


def _fixture(name):
    p = _FIX / name
    assert p.exists(), "fixture 缺失：%s" % name
    return p.read_text(encoding="utf-8")


def _fixture_md5(name):
    return hashlib.md5((_FIX / name).read_bytes()).hexdigest()


def _make_ref_tree(root, names):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    for n in names:
        (root / n).write_text("x", encoding="utf-8")
    return root


def _timeout_error():
    """The exact MafError shape maf_execute raises on a relay
    timeout (maf.py: client timeout 300.0, max_retries=0; the
    re-raised message carries the APITimeoutError text, no .used,
    no settled tokens)."""
    return dispatch.maf.MafError(
        "MAF 编排失败；未自动重试："
        "(\" <class 'agent_framework_openai._chat_completion_client."
        "OpenAIChatCompletionClient'> service failed to complete the"
        " prompt: Request timed out.\", APITimeoutError('Request timed"
        " out.'))")


# --- 0. fixtures are the real production files ---

def test_fixtures_are_real_production_files():
    for name, md5 in _FIXTURE_MD5.items():
        assert _fixture_md5(name) == md5, name


# --- 1. (a) real run-99 r2 doc: exactly one fabricated path ---

def test_real_r2_doc_has_exactly_one_fabricated_path(tmp_path):
    ref = _make_ref_tree(tmp_path / "ref", _RUN99_REF_FILES)
    doc = _fixture("run99-r2-analyst.txt")
    ok, fabricated = dispatch._t1_citation_check(doc, ref)
    assert ok is False
    assert fabricated == ["ref/platform-snapshot.txt/json"]


def test_abbrev_hint_names_both_real_files(tmp_path):
    ref = _make_ref_tree(tmp_path / "ref", _RUN99_REF_FILES)
    lines = dispatch._t1_fabricated_lines(
        ["ref/platform-snapshot.txt/json"], ref)
    assert "疑似" in lines
    assert "分开引用" in lines
    assert "ref/platform-snapshot.txt" in lines
    assert "ref/platform-snapshot.json" in lines
    # One path per line (v82 discipline): no line carries two ref/
    # paths, and the two real files are never joined with 、.
    for ln in lines.splitlines():
        assert ln.count("ref/") <= 1, ln
    assert "、ref/" not in lines
    assert "ref/platform-snapshot.txt、" not in lines


def test_abbrev_hint_dot_json_form(tmp_path):
    ref = _make_ref_tree(tmp_path / "ref", _RUN99_REF_FILES)
    lines = dispatch._t1_fabricated_lines(
        ["ref/platform-snapshot.txt/.json"], ref)
    assert "疑似" in lines
    assert "ref/platform-snapshot.txt" in lines
    assert "ref/platform-snapshot.json" in lines


def test_abbrev_hint_two_named_files_form(tmp_path):
    ref = _make_ref_tree(tmp_path / "ref", _RUN99_REF_FILES)
    lines = dispatch._t1_fabricated_lines(
        ["ref/RUN96-T1-R2-ANALYST.txt/RUN96-T1-R3-ANALYST.txt"], ref)
    assert "疑似" in lines
    assert "ref/RUN96-T1-R2-ANALYST.txt" in lines
    assert "ref/RUN96-T1-R3-ANALYST.txt" in lines


def test_no_hint_for_plain_missing_file(tmp_path):
    ref = _make_ref_tree(tmp_path / "ref", _RUN99_REF_FILES)
    lines = dispatch._t1_fabricated_lines(["ref/NO-SUCH-FILE.txt"], ref)
    assert "疑似" not in lines
    assert ("  - 引用 ref/NO-SUCH-FILE.txt；提取路径 NO-SUCH-FILE.txt；"
            "不存在" in lines)


def test_no_hint_for_real_nested_path_missing(tmp_path):
    # A genuinely nested path that does not exist is NOT an
    # abbreviation: its first segment has no file extension, so no
    # sibling files can be resolved. The gate still refuses it, but
    # without a misleading hint.
    ref = _make_ref_tree(tmp_path / "ref", _RUN99_REF_FILES)
    lines = dispatch._t1_fabricated_lines(["ref/sub/dir/file.txt"], ref)
    assert "疑似" not in lines


def test_no_hint_when_sibling_absent(tmp_path):
    # platform-snapshot.txt exists but platform-snapshot.yaml does
    # not: the abbreviation cannot be resolved to two real files.
    ref = _make_ref_tree(tmp_path / "ref", _RUN99_REF_FILES)
    lines = dispatch._t1_fabricated_lines(
        ["ref/platform-snapshot.txt/yaml"], ref)
    assert "疑似" not in lines


def test_fabricated_lines_without_root_keeps_v82_behavior():
    lines = dispatch._t1_fabricated_lines(
        ["ref/platform-snapshot.txt/json"])
    assert lines == ("  - 引用 ref/platform-snapshot.txt/json；"
                     "提取路径 platform-snapshot.txt/json；不存在")
    assert "疑似" not in lines


def test_fabricated_lines_empty():
    assert dispatch._t1_fabricated_lines([]) == ""
    assert dispatch._t1_fabricated_lines(None) == ""
    assert dispatch._t1_fabricated_lines([], None) == ""


# --- 2. (a) iron rule: / stays a path separator, regex untouched ---

def test_slash_is_not_a_stop_char():
    # A real nested path still extracts as ONE path: / was not added
    # to the _REF_PATH_RE stop set (adding it would break every real
    # nested ref/ path and widen the gate).
    assert dispatch._t1_ref_citations(
        "来源：ref/sub/dir/file.txt 完") == ["sub/dir/file.txt"]
    # The run-99 abbreviation still extracts as the single glued
    # string it is -- the regex does not split it, the diagnosis
    # explains it.
    assert dispatch._t1_ref_citations(
        "说明：ref/platform-snapshot.txt/json 记的行数为 7,920") == [
        "platform-snapshot.txt/json"]


# --- 3. (b) 0-token timeout classifier ---

def test_zero_token_timeout_classifier():
    assert dispatch._is_zero_token_timeout_error(_timeout_error()) is True
    assert dispatch._MAF_TIMEOUT_RETRIES == 2


def test_classifier_rejects_non_retryable():
    e = _timeout_error()
    e.non_retryable = True
    assert dispatch._is_zero_token_timeout_error(e) is False


def test_classifier_rejects_settled_tokens():
    e = _timeout_error()
    e.used = 81256
    assert dispatch._is_zero_token_timeout_error(e) is False


def test_classifier_rejects_token_cap():
    # A workflow-cap failure settles its meter total (run 71): it is
    # a limit hit, not a transient timeout -- never retried for free.
    e = dispatch.maf.MafError(
        "MAF 编排失败；token_cap；工作流 Token 已达上限"
        "（累计 83807 / 上限 60000）")
    assert dispatch._token_cap_settled_tokens(e) == 83807
    assert dispatch._is_zero_token_timeout_error(e) is False


def test_classifier_rejects_other_errors():
    assert dispatch._is_zero_token_timeout_error(
        dispatch.maf.MafError("MAF 编排失败；未配置")) is False
    assert dispatch._is_zero_token_timeout_error(
        ValueError("boom")) is False
    assert dispatch._is_zero_token_timeout_error(None) is False


# --- 4. (b) retry wrapper: bounded, non-counting, then gives up ---

def _stub_maker(monkeypatch, script):
    """Replace dispatch.maf_execute with a stub driven by `script`:
    a list of MafError to raise / ("ok", evidence, used, detail)
    tuples to return, in order. Returns the call counter."""
    calls = {"n": 0}

    def _stub(*a, **k):
        calls["n"] += 1
        step = script[calls["n"] - 1]
        if isinstance(step, Exception):
            raise step
        return step[1], step[2], step[3]

    monkeypatch.setattr(dispatch, "maf_execute", _stub)
    return calls


def test_timeout_retry_succeeds_after_two_timeouts(monkeypatch):
    calls = _stub_maker(monkeypatch, [
        _timeout_error(), _timeout_error(),
        ("ok", "evidence", 100, "done"),
    ])
    evidence, used, detail = dispatch._maf_execute_with_timeout_retry(
        103, 898, "ctx", "sequential", [], "prompt")
    assert (evidence, used) == ("evidence", 100)
    assert calls["n"] == 3
    assert "不计振" in detail


def test_timeout_retry_exhausts_after_bound(monkeypatch):
    calls = _stub_maker(monkeypatch, [
        _timeout_error(), _timeout_error(), _timeout_error(),
        ("ok", "evidence", 100, "done"),
    ])
    with pytest.raises(dispatch.maf.MafError) as ei:
        dispatch._maf_execute_with_timeout_retry(
            103, 898, "ctx", "sequential", [], "prompt")
    # 1 original call + exactly 2 non-counting retries, then the
    # failure is re-raised (the attempt is consumed by the caller).
    assert calls["n"] == 3
    assert "不计振" in str(ei.value)


def test_timeout_retry_no_retry_for_content_error(monkeypatch):
    calls = _stub_maker(monkeypatch, [
        dispatch._T1ContentMissingError("T1 文档承诺内容缺失", 0),
        ("ok", "evidence", 100, "done"),
    ])
    with pytest.raises(dispatch._T1ContentMissingError):
        dispatch._maf_execute_with_timeout_retry(
            103, 898, "ctx", "sequential", [], "prompt")
    assert calls["n"] == 1


def test_timeout_retry_no_retry_for_non_retryable(monkeypatch):
    e = _timeout_error()
    e.non_retryable = True
    calls = _stub_maker(monkeypatch, [e, ("ok", "evidence", 100, "done")])
    with pytest.raises(dispatch.maf.MafError):
        dispatch._maf_execute_with_timeout_retry(
            103, 898, "ctx", "sequential", [], "prompt")
    assert calls["n"] == 1


def test_timeout_retry_success_first_try(monkeypatch):
    calls = _stub_maker(monkeypatch, [("ok", "evidence", 100, "done")])
    evidence, used, detail = dispatch._maf_execute_with_timeout_retry(
        103, 898, "ctx", "sequential", [], "prompt")
    assert (evidence, used, detail) == ("evidence", 100, "done")
    assert calls["n"] == 1


def test_maf_branch_calls_timeout_retry_wrapper():
    """Wiring guard: the execute loop's maf: branch must call the
    wrapper, not bare maf_execute -- otherwise the retry never runs
    in production (run 99's timeouts would burn strikes again)."""
    import inspect
    src = inspect.getsource(dispatch._run_dispatch_inner)
    assert "_maf_execute_with_timeout_retry(" in src
    assert "evidence, used, detail = maf_execute(" not in src


# --- 5. end to end: maf_execute raises the hinted error ---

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


def _fake_run_mode(text):
    return {
        "mode": "sequential",
        "run_id": "maf-sequential-test",
        "outputs": [
            {"agent": "analyst", "text": text,
             "usage": {"completion_tokens": 5000}},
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


def _run_maf_execute(monkeypatch, workdir_root, text, prompt):
    res = _fake_run_mode(text)
    ask_mock = mock.Mock(side_effect=[])
    monkeypatch.setattr(dispatch, "db", lambda: _FakeDB())
    monkeypatch.setattr(dispatch, "maf",
                        SimpleNamespace(run_mode=lambda *a, **k: res))
    monkeypatch.setattr(dispatch, "gateway",
                        SimpleNamespace(ask=ask_mock))
    monkeypatch.setattr(dispatch, "deploy",
                        SimpleNamespace(DEPLOY_ROOT=str(workdir_root)))
    try:
        result = dispatch.maf_execute(
            103, 898, "任务说明。", "sequential", _AGENTS,
            prompt, manager=None, attempt=1)
    except Exception as e:  # noqa: BLE001 - the harness returns it
        result = e
    return result


_E2E_DOC = """§1 概述
本稿为 T1 需求文档定稿，覆盖本次修复的两项内容。

TC1：["停用字符集加入顿号后，顿号分隔的两个独立路径被正确拆分", "回归测试覆盖真实引用句"]，原始指令引用："写 T1 需求文档。"
TC2：["报错行分行列出编造路径，每行仅含一条路径", "真正不存在的路径仍被判编造"]，原始指令引用："写 T1 需求文档。"
TC3：["引用检查对已存在路径返回通过", "引用检查对不存在路径返回不通过"]，原始指令引用："写 T1 需求文档。"

附录A：材料核对表
| 材料 | 核对结果 | 核对人 | 日期 |
|---|---|---|---|
| ref/platform-snapshot.txt | 已见 | analyst | 2026-12-05 |
| ref/platform-snapshot.json | 已见 | analyst | 2026-12-05 |
| ref/V82-CITATION-REGEX-20261205.md | 已见 | analyst | 2026-12-05 |

说明（如实标注不一致，不强行调和）：ref/platform-snapshot.txt/json 记的行数为 7,920，ref/V82-CITATION-REGEX-20261205.md 记为 7,919。
"""


def test_citation_error_carries_abbrev_hint_e2e(tmp_path, monkeypatch):
    """Minimal doc through the real dispatch.maf_execute (mocked
    model calls, v82 harness shape): the abbreviated citation must
    raise _T1ContentMissingError whose message names BOTH real files
    and tells the next round to cite them separately -- one path per
    line, never a 、-joined string."""
    workdir_root = tmp_path / "deploys"
    ref_dir = workdir_root / "103" / "task-898" / "ref"
    _make_ref_tree(ref_dir, ["platform-snapshot.txt",
                             "platform-snapshot.json",
                             "V82-CITATION-REGEX-20261205.md"])
    result = _run_maf_execute(monkeypatch, workdir_root, _E2E_DOC,
                              "写 T1 需求文档。")
    assert isinstance(result, dispatch._T1ContentMissingError), result
    msg = str(result)
    assert msg.startswith("T1 文档引用了不存在的证据路径（编造）：\n")
    assert "ref/platform-snapshot.txt/json" in msg
    assert "疑似" in msg and "分开引用" in msg
    assert "ref/platform-snapshot.txt" in msg
    assert "ref/platform-snapshot.json" in msg
    for ln in msg.splitlines():
        assert ln.count("ref/") <= 1, ln


def test_real_r2_doc_carries_abbrev_hint_e2e(tmp_path, monkeypatch):
    """The REAL run-99 r2 analyst doc, through the real
    dispatch.maf_execute with the REAL run-99 instruction as the
    prompt: content gate passes (as in production r2), the citation
    gate refuses the one abbreviated path, and the rejection carries
    the repair hint naming both snapshot files."""
    workdir_root = tmp_path / "deploys"
    ref_dir = workdir_root / "103" / "task-898" / "ref"
    _make_ref_tree(ref_dir, _RUN99_REF_FILES)
    doc = _fixture("run99-r2-analyst.txt")
    instruction = _fixture("run99-instruction.txt")
    result = _run_maf_execute(monkeypatch, workdir_root, doc, instruction)
    assert isinstance(result, dispatch._T1ContentMissingError), result
    msg = str(result)
    assert "T1 文档引用了不存在的证据路径（编造）" in msg
    assert "ref/platform-snapshot.txt/json" in msg
    assert "疑似" in msg and "分开引用" in msg
    assert "ref/platform-snapshot.txt" in msg
    assert "ref/platform-snapshot.json" in msg
    for ln in msg.splitlines():
        assert ln.count("ref/") <= 1, ln
