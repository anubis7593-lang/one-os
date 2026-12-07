"""V69 driver fixes (run 80 evidence).

Pure-function tests + temp dirs only, no network, no model calls,
zero tokens. Items:
1. confirmation-detector scope (run 80 r3): the six-phrase table missed
   "请允许我现在直接开始改……" — widened to the instruction's generic
   ban ("允许我……" + "请允许我"), with a negation guard so a transcript
   quoting the ban ("不允许我只回计划") is not flagged as asking;
2. zero-change escalation (runs 79/80): after two consecutive
   zero-change rounds, round 3 changes a variable — the prompt
   structure (write-first single-step directive + ref forced compact).
   Model-switching is NOT the variable: codex_client.run() deliberately
   pins the model ("Codex 模型固定为 ...，不接受其他模型") and no other
   model is verified callable through the Codex CLI + relay (the fused
   catalog lists chat models for the MAF/text paths, not Codex agents).
"""
import hashlib
import tempfile
from pathlib import Path

from src import dispatch
from src.dispatch import (
    CODE_KIND_CODE,
    _assemble_codex_prompt,
    _codex_ref_block,
)

# ---- item 1: confirmation detector ----

# Run 80 r3 transcript, last sentence, verbatim (from
# deploys/84/task-728/task-728-codex-transcript-r3.txt — the model text,
# without the driver's header line).
_RUN80_R3_LAST_SENTENCE = "请允许我现在直接开始改这两个目标文件并回传变更摘要。"

# The full run-80 r3 model text (verbatim, header excluded).
_RUN80_R3_FULL = (
    "我先按要求核对 `ref/` 与目标代码现状，然后直接落盘实现第一阶段"
    "（`src/dispatch.py` + `src/gateway.py`），不改测试与 `DESIGN.md`。\n\n"
    "收到。根据你这轮的明确要求（“先改实现，不动测试”+ 上轮是“未改到目标文件”），"
    "我会在**本轮只做第 1 轮交付**：\n\n"
    "- 修改 `src/dispatch.py`\n"
    "- 修改 `src/gateway.py`\n"
    "- 不新增/修改测试\n"
    "- 不写 `DESIGN.md`\n\n"
    "并且我会按你给的接线要求，确保不是“只改签名不改调用点”的死代码。  \n"
    "请允许我现在直接开始改这两个目标文件并回传变更摘要。"
)

# Plan-only transcripts with no confirmation sentence (verbatim model
# text, header excluded): run 79 r1/r2/r3, run 80 r1/r2.
_PLAN_ONLY = [
    # run 79 r1
    "收到。我将按你给的分阶段要求直接落盘实现，不停下来请示。\n\n"
    "先做两件事后立即进入阶段 A：\n"
    "- 校验 `src/dispatch.py` 当前基线（确认是你要求的 pristine v68 / md5 前提）。\n"
    "- 只读取并修改你指定的函数与调用点，然后新增 `src/tests/test_*.py` 与 "
    "`DESIGN.md`，最后给出每个目标文件的实际 diff 行数与接线核查结果。",
    # run 79 r2
    "收到。我将直接按你给的 T2 要求落地实现，不再停下确认。",
    # run 79 r3
    "我先按你的门禁要求执行：**先校验 `src/dispatch.py` 的基线 md5 是否为 v68 指定值**，"
    "然后严格分三阶段落盘：A 改 `dispatch.py`（含接线）、B 改 `gateway.py`"
    "（含 4 处调用点）、C 新增测试与 `DESIGN.md`。  \n"
    "接下来我会先读取必要片段与签名/调用点并开始补丁。",
    # run 80 r1
    "先按你给的“第 1 轮（阶段 A+B）”执行，不做测试与 DESIGN。  \n"
    "我会先做最小范围核查（`AGENTS.md`、目标函数与调用点、基线 md5），"
    "然后直接改 `src/dispatch.py` 与 `src/gateway.py` 并落盘。",
    # run 80 r2
    "收到。本轮我将按你给的 **第 1 轮阶段要求** 直接落盘实现：只改 "
    "`src/dispatch.py` 与 `src/gateway.py`，不做测试与 `DESIGN.md`。  \n"
    "先做最小读取与 md5/接线核对，再一次性写入阶段 A+B 的代码改动并回报 diff。",
]

_EXISTING_SIX = (
    "如果你希望", "如果你确认", "如果你同意", "要不要继续", "允许我继续", "请确认是否",
)


def test_detector_catches_run80_r3_sentence():
    # The exact sentence that escaped v68 (run 80 r3, verbatim).
    assert dispatch._transcript_has_confirmation(_RUN80_R3_LAST_SENTENCE) != ""


def test_detector_catches_run80_r3_full_text():
    assert dispatch._transcript_has_confirmation(_RUN80_R3_FULL) != ""


def test_detector_catches_all_six_existing_phrases():
    for phrase in _EXISTING_SIX:
        text = "收到，我现在就改。" + phrase + "，请等一下。"
        assert dispatch._transcript_has_confirmation(text) == phrase, phrase


def test_detector_catches_bare_allow_me():
    # The instruction bans "允许我……" generically; the bare form
    # without 请 is the same request.
    assert dispatch._transcript_has_confirmation("允许我现在开始改文件。") != ""
    assert dispatch._transcript_has_confirmation("允许我先改 dispatch.py。") != ""


def test_detector_ignores_negated_allow_me():
    # A transcript quoting the ban ("不允许我只回计划") is not asking.
    assert dispatch._transcript_has_confirmation("指令要求不允许我只回计划。") == ""
    assert dispatch._transcript_has_confirmation("不得只回计划，不允许我停下来请示。") == ""


def test_detector_ignores_plan_only_transcripts():
    # The five plan-only transcripts from runs 79/80: no confirmation
    # sentence, none may be flagged (the widening must not fire on
    # "不停下来请示" / "不再停下确认" / "直接落盘实现" phrasing).
    for text in _PLAN_ONLY:
        assert dispatch._transcript_has_confirmation(text) == "", text[:40]


def test_detector_empty_and_none():
    assert dispatch._transcript_has_confirmation("") == ""
    assert dispatch._transcript_has_confirmation(None) == ""


# ---- item 2: zero-change escalation ----

def _md5(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _write_ref(tmp, rel, text):
    p = Path(tmp) / "ref" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


_BIG = "y" * 7000
_CTX = (
    "用户指令：实现该功能。见 ref/big.py（md5 %s）全文复用。"
    "目标文件 src/dispatch.py。\n\n"
    "任务 2（T2，技术方案与实现）：实现该功能。目标文件 src/dispatch.py。\n"
    % _md5(_BIG)
)
_T1 = "交付物正文（全文）：\n" + "需求内容。" * 200


def _assemble(tmp, escalate, budget=None):
    return _assemble_codex_prompt(
        "前端主管", "技术方案与实现", _CTX, tmp, CODE_KIND_CODE,
        ["src/dispatch.py"], strategy_text=_T1, strategy_label="已完成",
        prompt_token_budget=budget, escalate_zero_change=escalate)


def test_streak_update_counts_consecutive_zero_change():
    upd = dispatch._zero_change_streak_update
    assert upd(0, True) == 1
    assert upd(1, True) == 2
    assert upd(2, True) == 3
    assert upd(2, False) == 0
    assert upd(1, False) == 0
    assert upd(0, False) == 0


def test_should_escalate_only_on_round_3_after_two_zero_change():
    should = dispatch._should_escalate_zero_change
    assert should(3, 2) is True
    assert should(2, 2) is False  # only one round has run; no third yet
    assert should(3, 1) is False  # only one consecutive zero-change round
    assert should(3, 0) is False
    assert should(1, 0) is False
    assert should(2, 0) is False


def test_escalation_directive_text():
    # V78 (run 91 r3): the v69 wording pinned here — "只做最小一步……
    # 即停" — is the defect: it steered r3 to redo r1's unit and stop,
    # so the round's own deliverable (DESIGN.md) could never appear.
    # The escalation must order the catch-up change AND continuing to
    # the round's own unit.
    note = dispatch._CODEX_ZERO_CHANGE_ESCALATION
    assert "只做最小一步" not in note
    assert "即停" not in note
    assert "直接打开目标文件" in note
    assert "继续完成本轮" in note
    assert "不要在第一个改动后停下" in note
    assert "先写文件" in note
    assert "不要写计划" in note


def test_escalation_changes_prompt_structure():
    # Same inputs, only the escalation flag differs: round 3's prompt
    # must actually differ from rounds 1-2 (directive present, ref
    # forced compact), and the breakdown must record it.
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "big.py", _BIG)
        plain, bd_plain = _assemble(tmp, False)
        esc, bd_esc = _assemble(tmp, True)
        assert dispatch._CODEX_ZERO_CHANGE_ESCALATION in esc
        assert dispatch._CODEX_ZERO_CHANGE_ESCALATION not in plain
        assert bd_plain["ref_injection_mode"] == "full"
        assert bd_esc["ref_injection_mode"] == "compact"
        assert bd_plain["escalation"] is False
        assert bd_plain["escalation_chars"] == 0
        assert bd_esc["escalation"] is True
        assert bd_esc["escalation_chars"] > 0
        assert "y" * 100 in plain  # ref full text present
        assert "y" * 100 not in esc  # compact lists the file, not its text
        # The instruction itself is never truncated by the escalation.
        assert "用户指令：实现该功能。" in esc
        assert "需求内容。" * 200 in esc


def test_escalation_forces_compact_even_with_ample_budget():
    # The forcing is independent of the budget room (run 80 r3 got
    # compact only because the budget was tight; the escalation must
    # force it even when the budget is ample).
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "big.py", _BIG)
        _, bd_plain = _assemble(tmp, False, budget=400000)
        _, bd_esc = _assemble(tmp, True, budget=400000)
        assert bd_plain["ref_injection_mode"] == "full"
        assert bd_esc["ref_injection_mode"] == "compact"


def test_codex_ref_block_force_compact():
    # The forcing mechanism itself: same room, only the flag differs.
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "big.py", _BIG)
        block, mode = _codex_ref_block(_CTX, tmp, 1 << 30)
        assert mode == "full"
        assert "y" * 100 in block
        block_c, mode_c = _codex_ref_block(
            _CTX, tmp, 1 << 30, force_ref_mode="compact")
        assert mode_c == "compact"
        assert "y" * 100 not in block_c
        assert _md5(_BIG) in block_c  # compact still cites the file
