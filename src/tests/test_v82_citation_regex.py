"""V82 citation-regex fix (run 98 root cause, real files only).

Root cause, proven from the real run-98 materials (production
/root/one-os/deploys/102/task-889/, task 889, run 98, project 102)
and 柒's live verification of the dispatch_steps:

  _REF_PATH_RE (dispatch.py:4332, v81) stop set contains ，。；：
  but NOT the enumeration comma 、. When the analyst lists several
  ref/ paths on one line joined by 、, the regex glues them into one
  nonexistent path and the citation check judges it fabricated:

    r2 (65,708): analyst line 11 joins 3 RUN96 paths with 、, line
        160 joins RUN95-AUDIT.txt + RUN97-AUDIT.txt; the check
        reported 5 fabricated paths (the two glued strings).
    r3 (64,901): analyst §0 quotes the r2 rejection VERBATIM to
        refute it (line 16: 5 paths glued; line 156: 3 paths glued)
        — the quoting itself re-triggered the same bug. The
        rejection message itself used 、 to join the fabrication
        list (:5926), so the feedback carried a glued string the
        next round copied.

  Both r2 and r3 docs were substantively complete (reviewer twice
  called them the T1 final draft, usable as T2 input). The
  one-path-per-line workaround was violated in both rounds — same
  as probe A run 2 — so the workaround is falsified as a control;
  the fix must be in code, not in instruction text. run 98 is the
  repeat of run 94's mechanism (run 94 r2 glued the two snapshot
  paths the same way; 柒's repro script /tmp/repro_t1_regex.py).

  The fix (this candidate):
    1. _REF_PATH_RE stop set gains 、 — 、-joined paths parse as
       separate paths.
    2. The citation error line (:5926) lists fabricated paths one
       per line (raw citation / extracted path / existence result),
       never joined with 、 — the rejection no longer carries a
       glued string for the next round to quote.
    3. No other change: T8, budget, permissions, E05 untouched.

  Punctuation audit (real evidence, not assumed): every character
  immediately following a ref/ path token in the two run-98 docs
  was enumerated — the only glue was 、; every other trailing
  character (， 。 ； ： （ ） backtick) is already a stop char.
  No other Chinese punctuation needed adding on this evidence.

  Fixtures are the real run-98 r2/r3 analyst docs (md5-verified
  against production) + the real run-94 r2 doc + 柒's repro script
  (md5 bbb376ff). No mock data is used for the regression; the
  maf_execute end-to-end test uses mocked model calls only.
"""

import hashlib
import re
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from src import dispatch

_FIX = Path(__file__).resolve().parent / "fixtures"

_FIXTURE_MD5 = {
    "run98-r2-analyst.txt": "f8210bce5b7ec794f0bfec7cebbdf3f8",
    "run98-r3-analyst.txt": "d6d0966a5d71d977e93975de65e6d1e3",
    "run94-r2-analyst.txt": "664295828c2faf7b1b81391931b04b16",
    "repro_t1_regex.py": "bbb376ff75e3cd2afb79cf3edcd8959a",
}

# The real run-98 ref/ set: /root/one-os/deploys/102/task-889/ref/
_RUN98_REF_FILES = [
    "LESSON-RECORDS-DRY-RUN.md",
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
    "platform-snapshot.json",
    "platform-snapshot.txt",
    "repro_t1_regex.py",
]

# The real run-94 ref/ set: /root/one-os/deploys/98/task-853/ref/
_RUN94_REF_FILES = [
    "LESSON-RECORDS-DRY-RUN.md",
    "LIVE-PAGE-PROOF-RUN93-20261205.md",
    "V79-EXECUTOR-FIX-20261205.md",
    "platform-snapshot.json",
    "platform-snapshot.txt",
]


def _fixture(name):
    p = _FIX / name
    assert p.exists(), "fixture 缺失：%s" % name
    return p.read_text(encoding="utf-8")


def _fixture_md5(name):
    data = (_FIX / name).read_bytes()
    return hashlib.md5(data).hexdigest()


def _make_ref_tree(root, names):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    for n in names:
        (root / n).write_text("x", encoding="utf-8")
    return root


def _cites_with(pattern, text):
    """The repro script's extraction loop, parameterised by pattern
    (same loop as dispatch._t1_ref_citations, which reads the
    module-level _REF_PATH_RE)."""
    rx = re.compile(pattern)
    out = []
    for m in rx.finditer(text or ""):
        p = m.group(1).strip().strip("`").strip()
        if not p:
            continue
        if "/" in p or re.search(r"\.\w{2,5}$", p):
            if p not in out:
                out.append(p)
    return out


def test_fixture_md5s():
    for name, want in _FIXTURE_MD5.items():
        assert _fixture_md5(name) == want, name


# --- 1. the regex splits 、-joined paths (exact glued sentences) ---


def test_ref_path_re_splits_r2_line11_three_paths():
    """run 98 r2 line 11: 3 RUN96 paths joined by 、 — the first
    glued string in the production r2 rejection."""
    lines = _fixture("run98-r2-analyst.txt").splitlines()
    got = dispatch._t1_ref_citations(lines[10])
    assert got == ["RUN96-T1-R2-REPAIRED.txt",
                   "RUN96-T1-R3-ANALYST.txt",
                   "RUN96-T1-R3-REVIEWER.txt"]


def test_ref_path_re_splits_r2_line160_two_paths():
    """run 98 r2 line 160: RUN95-AUDIT.txt + RUN97-AUDIT.txt joined
    by 、 inside （来源：…） — the second glued string."""
    lines = _fixture("run98-r2-analyst.txt").splitlines()
    got = dispatch._t1_ref_citations(lines[159])
    assert got == ["RUN95-AUDIT.txt", "RUN97-AUDIT.txt"]


def test_ref_path_re_splits_r2_line212_three_paths():
    """run 98 r2 line 212: the same 3 RUN96 paths joined by 、
    again (a numbered list item, not the §0 declaration)."""
    lines = _fixture("run98-r2-analyst.txt").splitlines()
    got = dispatch._t1_ref_citations(lines[211])
    assert got == ["RUN96-T1-R2-REPAIRED.txt",
                   "RUN96-T1-R3-ANALYST.txt",
                   "RUN96-T1-R3-REVIEWER.txt"]


def test_ref_path_re_splits_r3_line16_five_paths():
    """run 98 r3 line 16: the verbatim quote of the r2 rejection —
    5 paths glued by 、. This is the feedback-propagation trap:
    quoting the old rejection re-triggered the bug."""
    lines = _fixture("run98-r3-analyst.txt").splitlines()
    got = dispatch._t1_ref_citations(lines[15])
    assert got == ["RUN96-T1-R2-REPAIRED.txt",
                   "RUN96-T1-R3-ANALYST.txt",
                   "RUN96-T1-R3-REVIEWER.txt",
                   "RUN95-AUDIT.txt",
                   "RUN97-AUDIT.txt"]


def test_ref_path_re_splits_r3_line156_three_paths():
    """run 98 r3 line 156: RUN97-AUDIT.txt + RUN96-AUDIT.txt +
    PROBE-A-V81-RESULT-20261205.md joined by 、."""
    lines = _fixture("run98-r3-analyst.txt").splitlines()
    got = dispatch._t1_ref_citations(lines[155])
    assert got == ["RUN97-AUDIT.txt", "RUN96-AUDIT.txt",
                   "PROBE-A-V81-RESULT-20261205.md"]


def test_ref_path_re_splits_r3_line10_parenthesised_pair():
    """run 98 r3 line 10: three paths — one bare adoption plus a
    pair joined by 、 with prose between （TC3-2a 取 …、TC3-2b 取
    …） — the glue is inside parentheses, not a bare list."""
    lines = _fixture("run98-r3-analyst.txt").splitlines()
    got = dispatch._t1_ref_citations(lines[9])
    assert got == ["RUN96-T1-R2-REPAIRED.txt",
                   "RUN96-T1-R3-ANALYST.txt",
                   "RUN96-T1-R3-REVIEWER.txt"]


# --- 2. the full real docs pass the citation check ---


def test_citation_check_full_run98_r2_doc_passes(tmp_path):
    """The whole real r2 doc against the real 15-file ref/ set:
    production r2 reported 5 fabricated paths (2 glued strings);
    after the fix the check passes with fabricated == []."""
    ref_root = _make_ref_tree(tmp_path / "ref", _RUN98_REF_FILES)
    ok, fabricated = dispatch._t1_citation_check(
        _fixture("run98-r2-analyst.txt"), ref_root)
    assert ok is True
    assert fabricated == []


def test_citation_check_full_run98_r3_doc_passes(tmp_path):
    """The whole real r3 doc against the real 15-file ref/ set:
    production r3 reported 8 fabricated paths (2 glued strings,
    RUN97-AUDIT.txt twice); after the fix the check passes."""
    ref_root = _make_ref_tree(tmp_path / "ref", _RUN98_REF_FILES)
    ok, fabricated = dispatch._t1_citation_check(
        _fixture("run98-r3-analyst.txt"), ref_root)
    assert ok is True
    assert fabricated == []


def test_citation_check_cited_lists_are_exact(tmp_path):
    """Pin the exact cited lists (first-appearance order) so a
    future regex change cannot silently merge or drop a path."""
    r2 = dispatch._t1_ref_citations(_fixture("run98-r2-analyst.txt"))
    assert r2 == ["platform-snapshot.txt", "platform-snapshot.json",
                  "RUN96-T1-R2-REPAIRED.txt", "RUN96-T1-R3-ANALYST.txt",
                  "RUN96-T1-R3-REVIEWER.txt",
                  "PROBE-A-V81-RESULT-20261205.md",
                  "LESSON-RECORDS-DRY-RUN.md", "RUN97-T1-R3-ANALYST.txt",
                  "repro_t1_regex.py", "RUN97-AUDIT.txt",
                  "RUN95-T1-R3-ANALYST.txt", "RUN95-AUDIT.txt"]
    r3 = dispatch._t1_ref_citations(_fixture("run98-r3-analyst.txt"))
    assert r3 == ["platform-snapshot.txt", "platform-snapshot.json",
                  "RUN96-T1-R2-REPAIRED.txt", "RUN96-T1-R3-ANALYST.txt",
                  "RUN96-T1-R3-REVIEWER.txt", "RUN95-AUDIT.txt",
                  "RUN97-AUDIT.txt", "LESSON-RECORDS-DRY-RUN.md",
                  "RUN96-T1-R2-ANALYST.txt", "RUN96-AUDIT.txt",
                  "RUN97-T1-R3-ANALYST.txt", "RUN95-T1-R3-ANALYST.txt",
                  "RUN95-T1-R3-REVIEWER.txt", "repro_t1_regex.py",
                  "PROBE-A-V81-RESULT-20261205.md"]


# --- 3. the run-94 repro as control (old pattern vs live pattern) ---


def test_repro_script_control_run94(tmp_path):
    """柒's repro script (/tmp/repro_t1_regex.py, fixture md5
    bbb376ff) run against the real run-94 r2 doc: the OLD pattern
    (parsed out of the repro script itself) reproduces the bug —
    one glued fabricated string; the LIVE pattern fixes it —
    both snapshot paths exist in the real task-853 ref/ set."""
    repro_src = _fixture("repro_t1_regex.py")
    m = re.search(r'^pat = r"(.*)"$', repro_src, re.M)
    assert m, "repro fixture 里找不到 pat = 行"
    old_pattern = m.group(1)
    doc = _fixture("run94-r2-analyst.txt")
    ref_root = _make_ref_tree(tmp_path / "ref", _RUN94_REF_FILES)

    old_cited = _cites_with(old_pattern, doc)
    old_fab = [p for p in old_cited
               if not (ref_root / p).exists()]
    assert old_fab == ["platform-snapshot.txt、ref/platform-snapshot.json"]

    ok, fabricated = dispatch._t1_citation_check(doc, ref_root)
    assert ok is True
    assert fabricated == []
    assert dispatch._t1_ref_citations(doc)[:2] == [
        "platform-snapshot.txt", "platform-snapshot.json"]


# --- 4. negative: a truly nonexistent path is still fabricated ---


def test_citation_check_real_nonexistent_still_fabricated(tmp_path):
    """The fix must not whitelist anything: a path that really does
    not exist is still reported, and a mixed doc reports only it."""
    ref_root = _make_ref_tree(tmp_path / "ref", _RUN98_REF_FILES)
    # Paths separated by a space (not 、) so this guard passes on
    # the v81 baseline too: it proves the fix whitelists nothing,
    # independent of the 、 regression.
    doc = ("来源：ref/RUN96-T1-R2-REPAIRED.txt ref/NO-SUCH-FILE.txt\n"
           "另见 ref/RUN97-AUDIT.txt。")
    ok, fabricated = dispatch._t1_citation_check(doc, ref_root)
    assert ok is False
    assert fabricated == ["ref/NO-SUCH-FILE.txt"]


def test_citation_check_no_citations_passes(tmp_path):
    ref_root = _make_ref_tree(tmp_path / "ref", _RUN98_REF_FILES)
    ok, fabricated = dispatch._t1_citation_check(
        "本文档未引用任何 ref/ 路径。", ref_root)
    assert ok is True
    assert fabricated == []


# --- 5. the error-line format (one path per line) ---


def test_fabricated_lines_one_path_per_line():
    """Each fabricated path gets its own line carrying raw citation
    / extracted path / existence result; no line holds two ref/
    tokens and no 、 joins two paths."""
    out = dispatch._t1_fabricated_lines([
        "ref/RUN96-T1-R2-REPAIRED.txt",
        "ref/RUN96-T1-R3-ANALYST.txt",
        "ref/NO-SUCH-FILE.txt"])
    lines = out.splitlines()
    assert len(lines) == 3
    for ln in lines:
        assert ln.count("ref/") == 1, ln
        assert "提取路径" in ln and "不存在" in ln
    assert "、ref/" not in out
    assert lines[0] == ("  - 引用 ref/RUN96-T1-R2-REPAIRED.txt；"
                        "提取路径 RUN96-T1-R2-REPAIRED.txt；不存在")


def test_fabricated_lines_capped_at_five():
    out = dispatch._t1_fabricated_lines(
        ["ref/F%d.txt" % i for i in range(8)])
    assert len(out.splitlines()) == 5


def test_fabricated_lines_empty():
    assert dispatch._t1_fabricated_lines([]) == ""
    assert dispatch._t1_fabricated_lines(None) == ""


# --- 6. end to end: maf_execute raises the new-format error ---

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


# A minimal doc that passes check-1 presence (≥3 listed TCs in
# ["..."] form + 原始指令引用, ≥3 Appendix A records) and the TC
# table gate (no | TCn | rows), so it reaches the citation check —
# where its one fabricated citation must fail it, in the new
# per-line format.
_E2E_DOC = """§1 概述
本稿为 T1 需求文档定稿，覆盖本次修复的两项内容。

TC1：["停用字符集加入顿号后，顿号分隔的两个独立路径被正确拆分", "回归测试覆盖真实引用句"]，原始指令引用："写 T1 需求文档。"
TC2：["报错行分行列出编造路径，每行仅含一条路径", "真正不存在的路径仍被判编造"]，原始指令引用："写 T1 需求文档。"
TC3：["引用检查对已存在路径返回通过", "引用检查对不存在路径返回不通过"]，原始指令引用："写 T1 需求文档。"

附录A：材料核对表
| 材料 | 核对结果 | 核对人 | 日期 |
|---|---|---|---|
| ref/RUN96-T1-R2-REPAIRED.txt | 已见 | analyst | 2026-12-05 |
| ref/NO-SUCH-FILE.txt | 未见 | analyst | 2026-12-05 |
| ref/PROBE-A-V81-RESULT-20261205.md | 已见 | analyst | 2026-12-05 |

来源：ref/NO-SUCH-FILE.txt
"""


def test_citation_error_message_lists_paths_one_per_line_e2e(
        tmp_path, monkeypatch):
    """Through the real dispatch.maf_execute (mocked model calls,
    v81 harness shape): a doc that passes presence but cites one
    fabricated path must raise _T1ContentMissingError whose message
    lists the fabricated path on its own line — never a 、-joined
    string the next round could quote back (run 98 r3 §0)."""
    workdir_root = tmp_path / "deploys"
    ref_dir = workdir_root / "101" / "task-880" / "ref"
    _make_ref_tree(ref_dir, ["RUN96-T1-R2-REPAIRED.txt",
                             "PROBE-A-V81-RESULT-20261205.md"])
    res = _fake_run_mode(_E2E_DOC)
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
            101, 880, "任务说明。", "sequential", _AGENTS,
            "写 T1 需求文档。", manager=None, attempt=1)
    except Exception as e:  # noqa: BLE001 - the harness returns it
        result = e
    assert isinstance(result, dispatch._T1ContentMissingError), result
    msg = str(result)
    assert msg.startswith("T1 文档引用了不存在的证据路径（编造）：\n")
    assert ("  - 引用 ref/NO-SUCH-FILE.txt；提取路径 NO-SUCH-FILE.txt；"
            "不存在" in msg)
    assert "\n请删除不存在的引用，只引用你见过的文件，或标注未验证" in msg
    for ln in msg.splitlines():
        assert ln.count("ref/") <= 1, ln
    assert "ref/NO-SUCH-FILE.txt、ref/" not in msg
    assert "、ref/" not in msg
