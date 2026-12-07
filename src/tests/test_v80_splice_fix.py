"""V80 MAF continuation-splice fix (run 96 root cause, real files only).

Root cause, proven from the real run-96 materials (production
/root/one-os/deploys/100/task-871/, task 871, run 96, project 100):

  The driver merges a truncated MAF output with its continuation by
  unconditional string concatenation (v79 dispatch.py, maf_execute:
  ``_o["text"] = (_o.get("text") or "") + _cont_text``) -- no overlap
  detection, no dedup, no breakpoint check, no post-merge integrity
  check. The continuation prompt already tells the model to continue
  from the breakpoint and not rewrite, but the model does not always
  obey, and the driver never notices.

  r2 (analyst, trunc_chars=5703, continuation 4294 chars): the original
  was cut mid-TC3-4-assertion at "(promise 测试生". The continuation
  re-emitted the WHOLE TC3-4 assertion from its start. Blind concat
  glued the broken fragment to the full assertion, so the assertion
  sentence "构造一份正文明确承诺『见附录A』..." appears TWICE in the
  merged doc (once broken, once whole). Quality correctly failed it.

  r3 (analyst, trunc_chars=5349, continuation 2124 chars): the original
  was cut mid-TC2-3-assertion at '...不留空断言"'. The continuation
  restarted at that same tail sentence (re-emitting it), wrote TC2-4,
  section 4 and TC3-1/TC3-2a, then truncated AGAIN at the identical
  point "附录 A 降级" -- the remaining doc (sections 5-7, appendix)
  was never written. The driver merged it anyway and submitted a doc
  that ends inside an unclosed TC list item, burning 27,804 tokens
  for a rewrite that changed nothing. (Note: the brief's "续写从 §2
  重写" is imprecise -- the continuation file restarts mid-TC2-3, at
  the breakpoint, not at section 2; the real defect is the seam
  duplication plus the silent re-truncation.)

  r1 (analyst, trunc_chars=809, continuation 4186 chars) is the
  control: its continuation genuinely continues (no repeated prefix)
  and its merged doc passed dept review even though it ends mid-word
  in a prose bullet ("先在实例里复现 v"). The fix must not change r1.

The fix (dispatch._maf_merge_continuation +
dispatch._maf_merged_text_complete, wired into maf_execute):

  1. Overlap-aware splice: find where the continuation restarts inside
     the original's tail (longest continuation prefix, >=10 chars --
     the suite pins the boundary: the far-restart case splices on a
     13-char overlap, run95-r3 must not splice on an 8-char match --,
     occurring in the last 4000 chars, rightmost occurrence; up to 3
     leading junk punctuation chars such as the stray backtick r3's
     continuation starts with may be skipped) and splice there:
     merged = original[:restart] + continuation. A genuine
     continuation (no repeated prefix) falls through to plain concat.
  2. Post-merge completeness self-check on the MERGED text. The check
     is deliberately tail-scoped and structural, NOT whole-document
     parity: whole-doc backtick/bracket counting was measured on the
     real run-94/run-95 docs and FALSE-POSITIVES (run 95 r3, the
     reviewer-approved doc, has 145 backticks -- odd -- and 14 "[" vs
     15 "]"). The check therefore asserts only: (a) the last non-blank
     line does not end inside an unclosed inline-code span (odd
     backticks) or an unclosed "["; (b) no triple-backtick fence is
     left unclosed; (c) no numbered TC header "**TCn-m**" occurs
     twice (catches a restart-from-an-earlier-section the splice
     could not repair); (d) when a splice happened, the spliced
     overlap span occurs exactly once in the merged text. A prose
     mid-word cut (run 96 r1) is NOT failed: the observed reviewer
     behaviour is to pass such docs, so the driver does not invent a
     stricter standard than the gate itself applies.
  3. When the merged text still fails the check, maf_execute raises
     _TruncatedOutputError with a precise message (agent, breakpoint
     tail, merge diagnostics, failed reasons) instead of silently
     submitting the still-truncated doc. The existing retry machinery
     carries that reason into the next round; no extra continuation
     retry is attempted in-round, because the model already ignored
     the "do not rewrite" instruction twice and a second continuation
     would most likely re-truncate at the same point.

Fixtures are the real run-96 / run-95 / run-94 files (md5-verified
against production; see the report). The original truncated text is
recovered exactly as the driver had it: original = merged text
[:truncated_chars] from the run JSON, continuation body = the
continuation file minus its two-line "续写记录" header. No mock data
is used for the regression; the small synthetic strings at the end
pin edge behaviour of the pure splice function only.
"""

import json
from pathlib import Path

import pytest

from src import dispatch

_merge = getattr(dispatch, "_maf_merge_continuation", None)
_complete = getattr(dispatch, "_maf_merged_text_complete", None)

_FIX = Path(__file__).resolve().parent / "fixtures"

_TC34_ASSERT = "构造一份正文明确承诺『见附录A』但附录A实际为 0 条数据行的文档"
_TC23_TAIL = "若审计后确认无需新增其他标点，须在测试中写明审计结论与依据，不留空断言"


def _load_round(tag):
    """(merged, original, continuation_body, trunc_chars) for a real round.

    tag like "run96-r2": files run96-r2-analyst.txt (the merged doc the
    driver submitted), run96-r2.json (truncated_chars), and
    run96-r2-analyst-continuation.txt (header + raw continuation).
    """
    merged = (_FIX / ("%s-analyst.txt" % tag)).read_text(encoding="utf-8")
    run = json.loads((_FIX / ("%s.json" % tag)).read_text(encoding="utf-8"))
    analyst = [o for o in run.get("outputs") or [] if o.get("agent") == "analyst"][0]
    tc = analyst["truncated_chars"]
    raw_cont = (_FIX / ("%s-analyst-continuation.txt" % tag)).read_text(encoding="utf-8")
    body = raw_cont.split("\n\n", 1)[1]
    return merged, merged[:tc], body, tc


def _require_fix():
    assert _merge is not None, "dispatch._maf_merge_continuation 不存在（v79 基线，红）"
    assert _complete is not None, "dispatch._maf_merged_text_complete 不存在（v79 基线，红）"


def _v79_blind_concat(original, continuation):
    """The v79 merge: unconditional string concatenation, exactly as
    maf_execute did it. Used only to pin the bug's reproduction."""
    return (original or "") + continuation


# --- fixture integrity: the split must reconstruct the real files ---

def test_fixture_r2_split_is_real():
    merged, orig, cont, tc = _load_round("run96-r2")
    assert tc == 5703
    assert len(merged) == tc + len(cont)
    assert merged[tc:] == cont
    assert orig.endswith("（promise 测试生")
    assert cont.startswith('`["构造一份正文明确承诺')


def test_fixture_r3_split_is_real():
    merged, orig, cont, tc = _load_round("run96-r3")
    assert tc == 5349
    assert len(merged) == tc + len(cont)
    assert merged[tc:] == cont
    assert orig.endswith('不留空断言"')
    assert cont.startswith('`"若审计后确认')


def test_fixture_r1_split_is_real():
    merged, orig, cont, tc = _load_round("run96-r1")
    assert tc == 809
    assert len(merged) == tc + len(cont)
    assert merged[tc:] == cont


# --- r2: the duplicated TC3-4 (bug reproduction + fix) ---

def test_r2_v79_blind_concat_reproduces_the_bug():
    merged, orig, cont, _tc = _load_round("run96-r2")
    blind = _v79_blind_concat(orig, cont)
    assert blind == merged  # the file on disk IS the blind concat
    assert merged.count(_TC34_ASSERT) == 2
    assert '（promise 测试生`["' in merged  # broken fragment glued to full assertion


def test_r2_merge_dedups_tc34():
    _require_fix()
    _merged, orig, cont, _tc = _load_round("run96-r2")
    fixed, info = _merge(orig, cont)
    assert info["spliced"] is True
    assert info["overlap_chars"] == 67
    assert info["restart_distance"] == 0
    assert fixed.count(_TC34_ASSERT) == 1
    assert '（promise 测试生`["' not in fixed
    assert fixed.count("**TC3-4**") == 1
    assert len(fixed) == len(_merged) - 67  # exactly the duplicated fragment removed


def test_r2_merged_doc_passes_completeness():
    _require_fix()
    _merged, orig, cont, _tc = _load_round("run96-r2")
    fixed, info = _merge(orig, cont)
    ok, reasons = _complete(fixed, info)
    assert ok, reasons


# --- r3: the duplicated tail sentence + silent re-truncation ---

def test_r3_v79_blind_concat_reproduces_the_bug():
    merged, orig, cont, _tc = _load_round("run96-r3")
    blind = _v79_blind_concat(orig, cont)
    assert blind == merged
    assert merged.count(_TC23_TAIL) == 2
    assert merged.rstrip().endswith("附录 A 降级")  # ends mid-TC3-2b, sections 5+ never written


def test_r3_merge_dedups_tail_sentence():
    _require_fix()
    _merged, orig, cont, _tc = _load_round("run96-r3")
    fixed, info = _merge(orig, cont)
    assert info["spliced"] is True
    assert info["overlap_chars"] == 37
    assert info["skipped_junk"] == 1  # the stray leading backtick of the continuation
    assert info["restart_distance"] == 0
    assert fixed.count(_TC23_TAIL) == 1
    assert len(fixed) == len(_merged) - 38  # 37 overlap chars + 1 junk backtick


def test_r3_merged_doc_is_explicitly_incomplete():
    """The dedup repairs the seam, but the continuation itself truncated
    again at TC3-2b -- the merged doc must FAIL the self-check (explicit
    failure) instead of being silently submitted as complete."""
    _require_fix()
    _merged, orig, cont, _tc = _load_round("run96-r3")
    fixed, info = _merge(orig, cont)
    ok, reasons = _complete(fixed, info)
    assert not ok
    assert any("末行" in r for r in reasons), reasons
    assert fixed.rstrip().endswith("附录 A 降级")


# --- r1: the good continuation must be untouched ---

def test_r1_merge_is_identity_and_complete():
    _require_fix()
    merged, orig, cont, _tc = _load_round("run96-r1")
    fixed, info = _merge(orig, cont)
    assert info["spliced"] is False
    assert fixed == merged
    ok, reasons = _complete(fixed, info)
    assert ok, reasons


# --- no false positives: approved / complete continued docs ---

def test_run95_r3_approved_doc_passes_completeness():
    """Run 95 r3 is the reviewer-APPROVED doc (T2 input). It has 145
    backticks (odd) and 14 "[" vs 15 "]" -- a whole-document parity
    check would wrongly reject it. The refined check must pass it."""
    _require_fix()
    merged = (_FIX / "run95-r3-analyst.txt").read_text(encoding="utf-8")
    assert merged.count("`") % 2 == 1
    assert merged.count("[") != merged.count("]")
    ok, reasons = _complete(merged, None)
    assert ok, reasons
    _m, orig, cont, _tc = _load_round("run95-r3")
    fixed, info = _merge(orig, cont)
    assert info["spliced"] is False
    assert fixed == merged


@pytest.mark.parametrize("tag", ["run94-r2", "run95-r1", "run95-r2"])
def test_clean_continuations_do_not_splice(tag):
    _require_fix()
    merged, orig, cont, _tc = _load_round(tag)
    fixed, info = _merge(orig, cont)
    assert info["spliced"] is False
    assert fixed == merged
    ok, reasons = _complete(fixed, info)
    assert ok, reasons


# --- pure-function edge cases (synthetic strings, not regression data) ---

def test_splice_unit_midword_restart():
    _require_fix()
    orig = "前文。" + "TC 断言：[" + "构造一份文档，修复后仍判定不合格（promise 测试生"
    cont = '["构造一份文档，修复后仍判定不合格（promise 测试生效后仍须校验）", "第二断言"]'
    fixed, info = _merge(orig, cont)
    assert info["spliced"] is True
    assert "测试生效后仍须校验" in fixed
    assert fixed.count("构造一份文档") == 1


def test_splice_unit_clean_continuation():
    _require_fix()
    fixed, info = _merge("第一段。", "第二段。")
    assert info["spliced"] is False
    assert fixed == "第一段。第二段。"


def test_splice_unit_empty_continuation():
    _require_fix()
    fixed, info = _merge("第一段。", "")
    assert fixed == "第一段。"
    assert info["spliced"] is False


def test_splice_unit_far_restart():
    _require_fix()
    orig = "## 1. 第一节\n内容一。\n\n## 2. 第二节\n内容二被截断"
    cont = "## 2. 第二节\n内容二完整版。\n\n## 3. 第三节\n内容三。"
    fixed, info = _merge(orig, cont)
    assert info["spliced"] is True
    assert info["restart_distance"] > 0
    assert fixed.count("## 2. 第二节") == 1
    assert fixed.endswith("内容三。")


def test_completeness_unit_cases():
    _require_fix()
    ok, _rs = _complete("正文完整。\n\n末行正常结束。", None)
    assert ok
    ok, rs = _complete("正文。\n\n- `[\"断言未闭合", None)
    assert not ok and any("末行" in r for r in rs)
    ok, rs = _complete("正文。\n\n**TC1-1**\n内容。\n\n**TC1-1**\n重复。", None)
    assert not ok and any("重复" in r for r in rs)
    # Whole-document odd backticks alone must NOT fail: run 95 r3 proves
    # models write odd backtick counts in approved docs.
    ok, _rs = _complete("正文含 `单个 反引号，全文奇数个。\n\n末行正常。", None)
    assert ok
    ok, rs = _complete("正文。\n\n```python\n未闭合的围栏", None)
    assert not ok
