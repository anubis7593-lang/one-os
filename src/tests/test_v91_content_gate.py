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














# ---------------------------------------------------------------- (b) six-item check

_DISCUSSION_WORDINGS = (
    "六项检查",
    "六项定义",
    "六项误报修复",
    "六项完整性判定",
    "六项完整性检查",
    "六项/定义证据",
)








def _six_item_doc(lead, n_items=6):
    items = "".join(
        "%d. 第%s项判定条件：A；预期结果：B。\n" % (i, "一二三四五六"[i - 1])
        for i in range(1, n_items + 1))
    return "## 验收标准\n\n%s：\n\n%s" % (lead, items)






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












# ---------------------------------------------------------------- format detail



