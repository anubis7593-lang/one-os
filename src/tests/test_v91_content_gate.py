"""V91 content gate (12th replan, item 2: audit item 4).

Three fixes, all in dispatch.py, all pure (no model call):

  (a) content gate (b)/(d): bare-mention trigger -> promise test.
      (b)/(d) now use the same V56 _t1_promised machinery as (a)/(c):
      an item is required only when the doc declares its own
      section/content will contain it (heading / §N label /
      checklist about its own §N section / explicit 如下 claim). A passing
      mention of "TC"/"测试用例"/"附录A"/"自证" in prose, a table, or
      a restatement is not a promise. The v84 denial exemption was NOT extended instead: its word lists are
      tuned for fabricated ref/ paths, not content promises, and
      most discussion mentions carry no denial word at all, so the
      run-73/r1 false-positive class would survive. The promise test
      is the smaller change (two call sites + two regexes, machinery
      already proven since V56) and is fully programmatic.
  (b) six-item check: affirmative trigger. Only a genuine
      acceptance-list lead-in ("六项验收标准 / 六项内容 / 以下六项"
      class) followed by a numbered 1. list in the same section
      counts. Every discussion/reference wording ("六项检查" /
      "六项定义" / "六项误报修复" / "六项完整性判定" /
      "六项完整性检查") never triggers, and the whole-doc "tail"
      fallback is gone.
  (c) reviewer excerpt: only a verdict-carrying reviewer output
      contributes diagnostic lines. A keyword match alone is not a
      review.

Fixtures are real production files (md5-guarded): run-100 r1/r2/r3
+ run-99 r2 analyst docs (already in fixtures/, same md5 as the
v84 suite) and the resume-5 analyst/reviewer docs from
/root/one-os/deploys/104/task-907/ (copied here, never edited).
Synthetic docs cover the shapes the real files do not.

v91 is the SUGGESTED version slot (decided by 柒 at deploy time).
"""

import hashlib
from pathlib import Path

import pytest

from src import dispatch

_FIX = Path(__file__).resolve().parent / "fixtures"

_FIXTURE_MD5 = {
    "run100-r1-analyst.txt": "7c6a6001a4bbf07752fccfd6f5ec4934",
    "run100-r2-analyst.txt": "0cfacd2e66c06cad913806b9145e0831",
    "run100-r3-analyst.txt": "5779fc93da6f0e87dcfcf51fdca69ece",
    "run99-r2-analyst.txt": "5f4b4280bcf8b0724c9f91e889927813",
    "run100-resume5-r1-analyst.txt": "a459e9c5c2185c0d893eb8d8914e9c0b",
    "run100-resume5-r2-analyst.txt": "9bc73cb4d7b601fe4c408eedaed2f08f",
    "run100-resume5-r3-analyst.txt": "8c95ab7b132a2cc7015e552101ab5d07",
    "run100-resume5-reviewer-r1.txt": "7ae417f93a930eb9a49d619726374e12",
    "run100-resume5-reviewer-r2.txt": "6ced6d5762c94e20b141fce99ef2d821",
    "run100-resume5-reviewer-r3.txt": "16d019dd32245d02e968f2adcc6b9524",
}


def _load(name):
    p = _FIX / name
    assert p.is_file(), "missing fixture %s" % name
    data = p.read_bytes()
    assert hashlib.md5(data).hexdigest() == _FIXTURE_MD5[name], \
        "fixture %s changed (md5 mismatch)" % name
    return data.decode("utf-8")


# ---------------------------------------------------------------- fixtures

def test_fixtures_intact():
    for name in _FIXTURE_MD5:
        _load(name)


# ---------------------------------------------------------------- (a) content gate

_MENTION_ONLY_DOC = """# 需求与验收标准

## §0 背景
本文档不含测试用例列表，也不含附录A记录表；测试用例一词仅在背景中提及，附录A仅在回应上一轮时复述。

## §1 范围
范围说明文字。
"""

_RESTATEMENT_DOC = """# 需求与验收标准

## §0 回应
上一轮 quality 称附录A记录缺失；本文档在此复述该驳回：附录A 的自证记录问题已在上一轮说明，本轮不重列。

## §1 范围
范围说明文字。
"""

_PROMISED_TC_NO_LIST_DOC = """# 需求与验收标准

## §2 验收标准（TC 列表）
本节列出全部测试用例。

## §1 范围
范围说明文字。
"""

_PROMISED_APPENDIX_NO_RECORDS_DOC = """# 需求与验收标准

## §8 附录 A
附录 A 的自证记录如下：
1. 记录一：内容一。
2. 记录二：内容二。

## §1 范围
范围说明文字。
"""

_GENUINE_TC_AND_APPENDIX_DOC = """# 需求与验收标准

## §2 验收标准（TC 列表）
- **TC1**：断言 ["a", "b"]。引用："指令原文片段一"。
- **TC2**：断言 ["c", "d"]。引用："指令原文片段二"。
- **TC3**：断言 ["e", "f"]。引用："指令原文片段三"。

## §8 附录 A
| 断言 | 核对方法 | 核对结果 | 核对人 | 日期 |
|---|---|---|---|---|
| a | grep | 通过 | 1号 | 本次 |
| b | grep | 通过 | 1号 | 本次 |
| c | grep | 通过 | 1号 | 本次 |
"""


def test_mention_only_doc_passes_content_gate():
    # Denial + prose mentions of test cases / Appendix A, no promise
    # form: the old bare-mention rule failed this with both (b) and
    # (d) missing.
    ok, missing = dispatch._t1_content_presence(_MENTION_ONLY_DOC)
    assert ok, missing
    assert missing == []


def test_restatement_mention_of_appendix_a_passes():
    # "Appendix A" mentioned only to restate the previous round's
    # rejection.
    ok, missing = dispatch._t1_content_presence(_RESTATEMENT_DOC)
    assert ok, missing
    assert missing == []


def test_promised_tc_without_list_still_fails():
    # The gate still bites when the doc DOES promise a TC list.
    ok, missing = dispatch._t1_content_presence(_PROMISED_TC_NO_LIST_DOC)
    assert ok is False
    assert missing == ["无 TC assertions 列表"]


def test_promised_appendix_without_records_still_fails():
    # The gate still bites when the doc DOES promise appendix records.
    ok, missing = dispatch._t1_content_presence(_PROMISED_APPENDIX_NO_RECORDS_DOC)
    assert ok is False
    assert missing == ["无附录A记录"]


def test_genuine_tc_list_and_appendix_table_pass():
    ok, missing = dispatch._t1_content_presence(_GENUINE_TC_AND_APPENDIX_DOC)
    assert ok, missing
    assert missing == []


def test_real_run100_fixtures_content_gate():
    # r1 CHANGES under V91: 14 TC mentions / 1 listed TC / 0 appendix
    # records, but no promise-form line -- it no longer fails check-1.
    # This is the intended trade: check-1 judges promised content,
    # not completeness; completeness is dept/quality's job (and the
    # now-affirmative six-item report's). r2/r3/run99-r2 still trigger
    # (b)/(d) via their TC-list / Appendix A headings and still pass
    # because the content is present.
    r1 = _load("run100-r1-analyst.txt")
    assert dispatch._t1_content_presence(r1) == (True, [])
    assert dispatch._t1_promised(r1, dispatch._T1_TC_RE) is False
    assert dispatch._t1_promised(r1, dispatch._T1_APP_RE) is False
    for name in ("run100-r2-analyst.txt", "run100-r3-analyst.txt",
                 "run99-r2-analyst.txt"):
        t = _load(name)
        assert dispatch._t1_content_presence(t) == (True, []), name
        assert dispatch._t1_promised(t, dispatch._T1_TC_RE) is True, name
        assert dispatch._t1_promised(t, dispatch._T1_APP_RE) is True, name


# ---------------------------------------------------------------- (b) six-item check

_DISCUSSION_WORDINGS = (
    "六项检查",
    "六项定义",
    "六项误报修复",
    "六项完整性判定",
    "六项完整性检查",
    "六项/定义证据",
)


@pytest.mark.parametrize("wording", _DISCUSSION_WORDINGS)
def test_discussion_wording_does_not_trigger_six_items(wording):
    # The model-plausible discussion forms: each doc also carries an
    # unrelated numbered list in the same section -- the old code took
    # that list as the acceptance list (whole-doc "tail" fallback).
    doc = ("## §6 门禁求值顺序\n\n%s的讨论文字。\n\n"
           "1. 第一项内容文字。\n2. 第二项内容文字。\n" % wording)
    rep = dispatch._t1_completeness_report(doc, "需求与验收标准")
    assert rep["six_items"]["triggered"] is False, wording
    assert rep["six_items"]["measured_from"] == "check-name-only", wording
    assert rep["six_items"]["items"] == {}, wording
    assert rep["ok"] is True and rep["missing"] == [], wording


def test_resume5_discussion_docs_do_not_trigger_six_items():
    # Live evidence: resume-5 r1's JSON said ok=false, missing 5/6
    # (measured_from "tail"); r3's said ok=false, missing all 6 --
    # same class of program output, opposite dept treatment (dept
    # rejected r1 on it, ignored r3's). Both docs only DISCUSS the
    # six-item check.
    for name in ("run100-resume5-r1-analyst.txt",
                 "run100-resume5-r3-analyst.txt"):
        t = _load(name)
        rep = dispatch._t1_completeness_report(t, "需求与验收标准")
        assert rep["six_items"]["triggered"] is False, name
        assert rep["six_items"]["measured_from"] == "check-name-only", name
        assert rep["ok"] is True and rep["missing"] == [], name
        # and the content gate still passes these real docs
        assert dispatch._t1_content_presence(t) == (True, []), name


def test_lead_in_without_list_does_not_trigger():
    doc = "## §6 说明\n\n以下六项验收标准见附录。\n\n本节无编号列表。\n"
    rep = dispatch._t1_completeness_report(doc, "需求与验收标准")
    assert rep["six_items"]["triggered"] is False
    assert rep["ok"] is True and rep["missing"] == []


def _six_item_doc(lead, n_items=6):
    items = "".join(
        "%d. 第%s项判定条件：A；预期结果：B。\n" % (i, "一二三四五六"[i - 1])
        for i in range(1, n_items + 1))
    return "## 验收标准\n\n%s：\n\n%s" % (lead, items)


@pytest.mark.parametrize("lead", (
    "六项验收标准",
    "六项内容",
    "以下六项",
    "下列六项",
    "六项标准",
    "六项如下",
))
def test_genuine_lead_ins_still_count(lead):
    doc = _six_item_doc(lead)
    rep = dispatch._t1_completeness_report(doc, "需求与验收标准")
    assert rep["six_items"]["triggered"] is True, lead
    assert rep["six_items"]["measured_from"] == "six-item-section", lead
    assert rep["ok"] is True and rep["missing"] == [], lead


def test_genuine_lead_in_missing_item_still_fails():
    doc = _six_item_doc("以下六项验收标准").replace(
        "5. 第五项判定条件：A；预期结果：B。\n", "")
    ok, missing = dispatch._t1_completeness(doc, "需求与验收标准")
    assert not ok
    assert missing == ["缺第 5 项"], missing


# ---------------------------------------------------------------- (c) reviewer excerpt

# resume-5 r1 reviewer: a real review with verdicts. The excerpt must
# stay byte-identical to the v90 output (no regression on real reviews).
_R1_EXPECTED_LINES = (
    "一、格式违规 grep",
    "对分析员全文执行格式拼接违规检查：",
    "以提示词注入的全部 `【ref/ 文件摘录】` 与 `【ref/ 目标行】` 为\"见过\"的边界，对分析员附录 A 所列 19 个文件逐条核实：",
    '结论**：前 17 个文件的 md5 与提示词声明一致（其中序号 7 为全文注入，其余为开头摘录，均与指令描述的 md5 前 8 位吻合），可直接引用；第 18、19 号文件在本轮提示词中仅有材料清单点名、未注入任何内容，复核员未实际"见过"这两个文件，按指令硬性要求不得断言其内容——分析员对这两个文件的引用仅依据指令正文第四节清单转述，未自行编造路径，属合规引用（"依据材料清单"已标注）。',
    "三、质量驳回四点逐项审核",
)


def test_resume5_reviewer_with_verdict_keeps_excerpt():
    rev = _load("run100-resume5-reviewer-r1.txt")
    body = _load("run100-resume5-r1-analyst.txt")
    ex = dispatch._t1_reviewer_diag_excerpt([{"text": rev}], body)
    expected = "；同轮复核员诊断摘录：" + " / ".join(_R1_EXPECTED_LINES)
    assert ex == expected
    assert len(ex) == 331


def test_resume5_reviewers_without_verdict_return_empty():
    # r2 is 392 chars of continuation text (not a review); r3 is a
    # 160-char status line. The old keyword rule quoted both.
    for rev_name, body_name in (
            ("run100-resume5-reviewer-r2.txt", "run100-resume5-r2-analyst.txt"),
            ("run100-resume5-reviewer-r3.txt", "run100-resume5-r3-analyst.txt")):
        rev = _load(rev_name)
        body = _load(body_name)
        assert dispatch._t1_reviewer_diag_excerpt(
            [{"text": rev}], body) == "", rev_name


def test_synthetic_reviewer_without_verdict_returns_empty():
    body = _GENUINE_TC_AND_APPENDIX_DOC
    reviewer = (
        "## 复核意见\n"
        "附录A 两条记录被写成泛化套话，格式不完整，缺少核对人列。\n"
        "TC 格式要求断言列表加原始指令引用，上一轮没有引用指令原文。\n")
    assert dispatch._t1_reviewer_diag_excerpt(
        [{"agent": "reviewer", "text": reviewer}], body) == ""


def test_synthetic_reviewer_with_verdict_quotes_diagnosis():
    body = _GENUINE_TC_AND_APPENDIX_DOC
    reviewer = (
        "## 复核意见\n"
        "结论：不通过。\n"
        "附录A 两条记录被写成泛化套话，格式不完整，缺少核对人列。\n"
        "TC 格式要求断言列表加原始指令引用，上一轮没有引用指令原文。\n")
    ex = dispatch._t1_reviewer_diag_excerpt(
        [{"agent": "reviewer", "text": reviewer}], body)
    assert "附录A 两条记录被写成泛化套话" in ex
    assert "断言列表加原始指令引用" in ex


def test_verdict_reference_is_not_a_verdict():
    # The r2 shape in synthetic form: "reject" / "conclusion" appear
    # only as references to someone else's rejection / a section name.
    body = _GENUINE_TC_AND_APPENDIX_DOC
    reviewer = (
        "本文档作为 T1 定稿交付，对质量驳回 #606 的逐项回应见第 0 节，"
        "门禁求值顺序结论见第 0.4 节，附录 A 引用存在性核对表共 27 条。\n"
        "TC 数量逐条清点见第 7 节，格式问题已在正文修正。\n")
    assert dispatch._t1_reviewer_diag_excerpt(
        [{"agent": "reviewer", "text": reviewer}], body) == ""


# ---------------------------------------------------------------- format detail

def test_format_detail_states_promise_trigger_tc():
    doc = ("# 需求与验收标准\n\n§0 背景\n\n"
           "### 验收标准（TC 列表）\n\n"
           "AC 表：测试用例一、测试用例二；另见测试用例三与测试用例四。\n\n"
           "§1 结论\n")
    ok, missing = dispatch._t1_content_presence(doc)
    assert ok is False and missing == ["无 TC assertions 列表"]
    detail = dispatch._t1_missing_format_detail(doc, missing)
    assert "触发规则" in detail
    assert "承诺 1 处" in detail
    assert "提及 5 处" in detail
    assert "单纯提及" in detail
    assert "正文出现" not in detail
    assert "[\"断言1\"" in detail


def test_format_detail_states_promise_trigger_appendix():
    doc = "# 需求与验收标准\n\n§0 背景\n\n# 附录A 自证记录\n\n1. 第一条\n2. 第二条\n"
    ok, missing = dispatch._t1_content_presence(doc)
    assert ok is False and missing == ["无附录A记录"]
    detail = dispatch._t1_missing_format_detail(doc, missing)
    assert "触发规则" in detail
    assert "附录A" in detail
    assert "承诺 1 处" in detail
    assert "编号/要点列表不计分" in detail
    assert "正文出现" not in detail
