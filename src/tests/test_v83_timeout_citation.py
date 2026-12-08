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



















# --- 2. (a) iron rule: / stays a path separator, regex untouched ---



# --- 3. (b) 0-token timeout classifier ---











# --- 4. (b) retry wrapper: bounded, non-counting, then gives up ---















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




