"""V64 driver-fix tests (runs 65/66/67 resubmission preconditions).
Pure-function tests + temp dirs only, no DB, no network, no model calls.
Covers the seven v64 fixes:
(1) ref/ race - wait for ref/ to settle before (re)assembling a prompt
(_ref_citations_satisfied, _ref_wait_stable) + Codex ref/ injection
(_maf_ref_injection audience="codex", _codex_ref_block) - run 65/66/67
cause: the observer places ref/ after the workdir appears, but the
driver assembles the prompt in the same second (Codex) or 2s after
the previous round failed (MAF redo), so the scan always beats the
placement by a few seconds.
(2) redo-prompt measurement gap - the coordinator probe measured the
instruction file + feedback and missed the driver's own redo
wrappers (preserve note 65 + feedback wrapper 27 = 92 chars), so
three redos in a row (run 61: 8,134; run 65: 8,033; run 67: 8,119)
topped 8,000. Fixed by assembling through one function
(_assemble_codex_prompt) and itemising the wrappers in the breakdown
(redo_wrapper_chars). V67: the 8,000-char cap itself is removed, so
there is no overlength error any more — the breakdown itemisation
stays and is asserted in test_v67.
(3) T2 Codex injection point - v63 wired ref/ injection only into MAF
prompts; Codex prompts now get it (full / compact / declarations
fallback by remaining budget, never pushing the prompt over the
caller's budget).
(4) "report a block only once" enforced by the driver
(_is_blocking_report, _T1ContentMissingError.body) - run 66 r2
re-submitted the same section 13 block and burned 21,024 tokens
after the v7 instruction already forbade it.
(5) MAF reviewer verdict as a submission gate (_maf_reviewer_rejects,
_maf_reviewer_gate, _MAF_REVIEWER_GATE_ENABLED, default OFF -
whether it ships with v64 is for the parent to decide).
(6) T1 block-1 code fence into the program check
(_t1_block1_fence_missing, _t1_missing_format_detail) - run 65's
T1 lost its block-1 fence (0 ``` vs run 64's 2) and no review
layer noticed.
(7) "delivered N files" counted by changed_files, excluding ref/ and
the driver's own pytest-last-run.log (_codex_changed_files) -
run 65 said 10 while 11 files were on disk, run 67 said 21 while
22 were on disk; the extra file was the driver's pytest log.
Probe-driven additions (v64.1, found by the three zero-token probes):
(8) expected-md5 binding per path (_maf_ref_expected_md5) - v63 took
the first md5 in the +/-300-char window, so audit v8's three clustered
paths all got a4dd3cb5; now the md5 right after the path wins, else
the nearest before it.
(9) short-md5 citations (8 hex, e.g. b32c28c6) - recognised by unique
prefix, Codex side + wait only; the MAF side stays v63-identical
(short md5s do not activate MAF injection).
(10) phantom-md5 guards - background prose cites production/history
md5s near a "ref/" mention (Gap ④ v7: 21ace3a1 for RUN7-CANDIDATE.diff
in an old workdir; fa3a2a58 production dispatch.py in all four v7
instructions). Short md5s use a 90-char window (real citations ≤67,
phantoms ≥113); md5s directly following an absolute /.../ref/ server
path are not citations of this run's ref/.
Calibration texts are verbatim excerpts of real run 65/66/67 drafts.
"""
import hashlib
import tempfile
import threading
import time
from pathlib import Path

from src.dispatch import (
_CODEX_FEEDBACK_WRAPPER,
_CODEX_PRESERVE_NOTE,
_MAF_REVIEWER_GATE_ENABLED,
_T1ContentMissingError,
_assemble_codex_prompt,
_build_codex_prompt,
_codex_changed_files,
_codex_ref_block,
_estimate_prompt_tokens,
_is_blocking_report,
_maf_ref_expected_md5,
_maf_ref_injection,
_maf_ref_md5s,
_maf_ref_resolve_short,
_maf_ref_short_md5s,
_maf_reviewer_gate,
_maf_reviewer_rejects,
_ref_citations_satisfied,
_ref_wait_stable,
_strip_t1_section,
_t1_block1_fence_missing,
_t1_missing_format_detail,
CODE_KIND_CODE,
)

# --- calibration texts (verbatim excerpts of real drafts) ---

R66_R1_S13 = (
"## §13 尚未解决的问题\n"
"**阻塞上报**：ref/ 目录未找到 run 51 第 2 轮通过稿（分析员稿）与复核员文档，"
"两者均为指令明确要求逐字采用的素材。因此，本审计报告的 §0–§11 及 §12 无法按指令完成。"
"分析员不得自拟重写，不得假装读取，按指令第八条“run 51 通过稿未见，无法采用原文”上报阻塞。"
"本次阻塞为首次上报，材料缺失解决前不再重复提交。具体核对过程见附录 A。\n"
"\n---\n\n# 附录 A 自证记录\n"
)

R66_R2_S13 = (
"## §13 尚未解决的问题\n"
"- **阻塞原因**：工作目录 ref/ 下缺少两份必需文件——分析员通过稿"
"（md5 a4dd3cb5b55e99ed772cb652a9b3e3f6）与复核员文档"
"（md5 cff051fb71b50ff05dd9107a5b54e24f）；提示词中为此注入了两条声明。\n"
"- **影响范围**：§1–§12 无法采用原文，分析员不得自拟重写"
"（按指令 §13，阻塞上报仅此一次，材料缺失解决前不会重复提交同一阻塞稿）。\n"
"\n## 附录A 自证记录\n"
)

R51_S13 = (
"## §13 待解决事项清单（证据缺口汇总）\n\n"
"- 岗位表数据（31岗/30人/interim）与#24“不设岗位不配模型”的一致性——待取得岗位表后核实（§2、R7）。\n"
"- 总监“改方案/调资源/换人”权限的明文规则来源——当前rules表24条中无对应条文，待补充（§5、§9）。\n"
"- ENF08 test-gate 正式规则文本——待制定，并与已有18–23行例外做追溯核对（§2、R2）。\n\n"
"本报告基于当前可引用证据完成审计与建议整理，所有标注“待核实”“待补充”事项均不构成结论性判断，"
"亦非已批准的变更；是否采纳、何时取得补充证据及后续实施，需由负责人员在后续阶段另行决定。\n"
)

R66_R3_REVIEWER = (
    "# 复核意见\n\n## 四、修正结论\n\n"
    "本稿结构与格式已基本合规（14节齐全、附录A为表格且≥3条、TC为真实列表），"
    "**但存在一处实质性违规**：§13 内容应为**通过稿原文六条**，而非复核员文档的§13内容。\n\n"
    "**结论：不可直接判通过，需改后再提交**：\n"
    "1. 将§13 替换为通过稿原文六条（数字更新后）；\n"
    "2. 在§13之后补回通过稿结尾免责段落；\n"
    "3. 修正TC1的“原始指令引用”为逐字片段。\n"
    "在未补回通过稿原文六条§13、未补回免责段落、未修正TC1引用之前，本稿不得进入下一评审环节（部门/质量评审）。\n"
)

R66_R1_REVIEWER = (
    "**综合判定**：不通过，须按以上三点返工后重新提交。返工范围限定为 §0、§13 文字及附录 A 记录 4，"
    "§1–§12 判断与附录 A 其余三条记录维持原文不动，不得借机整体重写或扩大改动范围。\n"
)

R66_R2_REVIEWER = (
    "- 其余内容（§0 清单、附录A三条记录、§1–§12/§11的阻塞处理）判定为**合规、无编造**，"
    "可维持不变，无需推倒重写。\n"
    "- 建议：仅对 §13 做针对性补充（不改动其余已通过部分），即可满足本轮检查①对完整性与证据过程的要求。\n"
)

R67_R2_REVIEWER = (
    "T1 判定：**通过**。四个代码块与指令原文逐字一致，附录A 核对人归属正确，无编造来源。\n"
)

R64_T1_HEAD = (
    "```python\n"
    "def _pick_deliverable_output(outputs):\n"
    "```\n\n"
    "| 用例 | 输入 | 原始指令引用 | 预期输出 |\n"
)

R65_T1_HEAD = (
    "def _pick_deliverable_output(outputs):\n\n"
    "| 用例 | 输入 | 原始指令引用 | 预期输出 |\n"
)

FENCE_CTX = (
    "任务 1（T1，需求与验收标准）：T1 文档的全部内容是以下五个代码块，逐字抄入文档，不得改写、不得加字。"
    "块一为代码围栏内的签名行；其余四块为表格与纯文本，不另加围栏。五个代码块之间空一行。"
    "围栏要求以本指令为准：仅块一加代码围栏；质量评审按此核对。"
)

NOFENCE_CTX = (
    "任务 1（T1，需求与验收标准）：审计现有规则制度，产出 §0–§13 共 14 节，"
    "附录 A 为带表头的 Markdown 表格，≥3 条记录。"
)

SMALL_REF = (
    "def _pick_deliverable_output(outputs):\n"
    "    return outputs[0]\n"
)


def _write_ref(tmp, name, text):
    ref = Path(tmp) / "ref"
    p = ref / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _md5(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


# --- (1) ref/ race: satisfaction + wait ---

def test_ref_satisfied_no_citations():
    assert _ref_citations_satisfied("做点别的，不要 ref", "/tmp/does-not-exist") is True


def test_ref_satisfied_path_present_md5_match():
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "a.txt", SMALL_REF)
        ctx = "见 ref/a.txt（md5 %s）全文采用。" % _md5(SMALL_REF)
        assert _ref_citations_satisfied(ctx, tmp) is True


def test_ref_satisfied_path_absent():
    with tempfile.TemporaryDirectory() as tmp:
        ctx = "见 ref/a.txt（md5 %s）全文采用。" % _md5(SMALL_REF)
        assert _ref_citations_satisfied(ctx, tmp) is False


def test_ref_satisfied_path_present_md5_mismatch():
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "a.txt", "别的版本\n")
        ctx = "见 ref/a.txt（md5 %s）全文采用。" % _md5(SMALL_REF)
        assert _ref_citations_satisfied(ctx, tmp) is False


def test_ref_satisfied_md5_only():
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "task-466-maf-sequential-analyst.txt", SMALL_REF)
        ctx = "通过稿全文见 ref/，md5 %s，逐字采用。" % _md5(SMALL_REF)
        assert _ref_citations_satisfied(ctx, tmp) is True
        ctx2 = "通过稿全文见 ref/，md5 %s，逐字采用。" % ("0" * 32)
        assert _ref_citations_satisfied(ctx2, tmp) is False


def test_ref_wait_no_citations_returns_at_once():
    t0 = time.time()
    waited, ok = _ref_wait_stable("做点别的", "/tmp/does-not-exist")
    assert (waited, ok) == (0.0, True)
    assert time.time() - t0 < 0.5


def test_ref_wait_already_present_returns_at_once():
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "a.txt", SMALL_REF)
        ctx = "见 ref/a.txt（md5 %s）全文采用。" % _md5(SMALL_REF)
        waited, ok = _ref_wait_stable(ctx, tmp, timeout_s=10, poll_s=0.25)
        assert ok is True
        assert waited == 0.0


def test_ref_wait_placed_mid_wait_succeeds():
    # run 66 replay in miniature: the file lands ~1s after assembly starts.
    with tempfile.TemporaryDirectory() as tmp:
        ctx = "见 ref/a.txt（md5 %s）全文采用。" % _md5(SMALL_REF)

        def _place():
            time.sleep(1.0)
            _write_ref(tmp, "a.txt", SMALL_REF)

        th = threading.Thread(target=_place, daemon=True)
        th.start()
        waited, ok = _ref_wait_stable(ctx, tmp, timeout_s=10, poll_s=0.25)
        th.join()
        assert ok is True
        assert 0.5 <= waited <= 3.0


def test_ref_wait_timeout_returns_false_without_raise():
    with tempfile.TemporaryDirectory() as tmp:
        ctx = "见 ref/a.txt（md5 %s）全文采用。" % _md5(SMALL_REF)
        t0 = time.time()
        waited, ok = _ref_wait_stable(ctx, tmp, timeout_s=2, poll_s=0.5)
        assert ok is False
        assert waited == 2.0
        assert 1.5 <= time.time() - t0 <= 4.0


# --- (1)+(3) Codex ref/ injection ---

# --- (1)+(3) Codex ref/ injection ---

def test_maf_injection_codex_small_file_full_text():
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "a.txt", SMALL_REF)
        ctx = "见 ref/a.txt（md5 %s）全文采用。" % _md5(SMALL_REF)
        block = _maf_ref_injection(ctx, tmp, audience="codex")
        assert "供技术部员工（Codex）采用" in block
        assert SMALL_REF.strip() in block
        assert "§13 阻塞上报" not in block


def test_maf_injection_codex_missing_declaration():
    with tempfile.TemporaryDirectory() as tmp:
        ctx = "见 ref/a.txt（md5 %s）全文采用。" % _md5(SMALL_REF)
        block = _maf_ref_injection(ctx, tmp, audience="codex")
        assert "【ref/ 缺失】" in block
        assert "不得从零实现" in block
        assert "§13 阻塞上报" not in block


def test_maf_injection_default_still_v63_wording():
    # audience="maf" (default) must stay byte-identical to v63.
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "a.txt", SMALL_REF)
        ctx = "见 ref/a.txt（md5 %s）全文采用。" % _md5(SMALL_REF)
        block = _maf_ref_injection(ctx, tmp)
        assert "供分析员采用" in block
        assert SMALL_REF.strip() in block
        block2 = _maf_ref_injection("见 ref/nope.txt 全文采用。", tmp)
        assert "【ref/ 缺失】" in block2
        assert "按指令 §13 阻塞上报，不得自拟重写、不得假装已读到该文件内容。" in block2


def test_codex_ref_block_full_when_room():
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "a.txt", SMALL_REF)
        ctx = "见 ref/a.txt（md5 %s）全文采用。" % _md5(SMALL_REF)
        block, mode = _codex_ref_block(ctx, tmp, 100000)
        assert mode == "full"
        assert SMALL_REF.strip() in block


def test_codex_ref_block_compact_when_big_file():
    with tempfile.TemporaryDirectory() as tmp:
        big = "x" * 5000
        _write_ref(tmp, "big.py", big)
        ctx = "见 ref/big.py（md5 %s）全文采用。" % _md5(big)
        block, mode = _codex_ref_block(ctx, tmp, 600)
        assert mode == "compact"
        assert "x" * 100 not in block  # full text must NOT be inlined
        assert "ref/big.py" in block
        assert _md5(big) in block
        assert "5000 字符" in block
        assert "请先读该文件全文再实现" in block


def test_codex_ref_block_declarations_when_no_room_for_list():
    with tempfile.TemporaryDirectory() as tmp:
        ctx = "见 ref/a.txt（md5 %s）全文采用。" % _md5(SMALL_REF)
        block, mode = _codex_ref_block(ctx, tmp, 260)
        assert mode == "declarations"
        assert "【ref/ 缺失】" in block
        assert "不得从零实现" in block


def test_codex_ref_block_none_when_no_room_at_all():
    with tempfile.TemporaryDirectory() as tmp:
        ctx = "见 ref/a.txt（md5 %s）全文采用。" % _md5(SMALL_REF)
        block, mode = _codex_ref_block(ctx, tmp, 10)
        assert (block, mode) == ("", "none")


def test_codex_ref_block_none_without_citations():
    with tempfile.TemporaryDirectory() as tmp:
        block, mode = _codex_ref_block("做点别的", tmp, 100000)
        assert (block, mode) == ("", "none")


# --- (2) redo-prompt measurement: one assembly function ---

def test_redo_wrapper_constants_are_92():
    assert len(_CODEX_PRESERVE_NOTE) == 65
    assert len(_CODEX_FEEDBACK_WRAPPER) == 27
    assert len(_CODEX_PRESERVE_NOTE) + len(_CODEX_FEEDBACK_WRAPPER) == 92


def test_assemble_redo_breakdown_arithmetic():
    ctx = (
        "用户指令：给1号加一个功能：测试组装。\n\n"
        "任务 1（T1，需求与验收标准）：T1 文档的全部内容是以下五个代码块。\n"
        "块一为代码围栏内的签名行。\n\n"
        "任务 2（T2，技术方案与实现）：实现该功能。目标文件 src/dispatch.py。\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        prompt, bd = _assemble_codex_prompt(
            "前端主管", "技术方案与实现", ctx, tmp, CODE_KIND_CODE,
            ["src/dispatch.py"], model_id="google/gemini-4-argon",
            feedback="反" * 273, preserve_targets=True)
        assert bd["instruction_chars"] == len(_build_codex_prompt(
            "前端主管", "技术方案与实现", _strip_t1_section(ctx), tmp,
            CODE_KIND_CODE, ["src/dispatch.py"], model_id="google/gemini-4-argon"))
        assert bd["preserve_note_chars"] == 65
        assert bd["feedback_wrapper_chars"] == 27
        assert bd["feedback_chars"] == 273
        assert bd["redo_wrapper_chars"] == 92
        assert bd["base_chars"] == bd["instruction_chars"] + 92 + 273
        assert bd["t1_excerpt_chars"] == 0
        assert bd["ref_injection_chars"] == 0
        assert bd["ref_injection_mode"] == "none"
        assert bd["total_chars"] == len(prompt) == bd["base_chars"]


def test_assemble_r1_then_redo_matches_run65_shape():
    # Same assembly, no feedback / no preserve (r1) vs redo (r2): the
    # redo is exactly r1 + 92 wrapper + feedback. This is the identity
    # the coordinator probe got wrong three times (run 61/65/67).
    ctx = (
        "用户指令：给1号加一个功能：测试组装。\n\n"
        "任务 1（T1，需求与验收标准）：T1 文档的全部内容是以下五个代码块。\n\n"
        "任务 2（T2，技术方案与实现）：实现该功能。目标文件 src/dispatch.py。\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        _, bd1 = _assemble_codex_prompt(
            "前端主管", "技术方案与实现", ctx, tmp, CODE_KIND_CODE,
            ["src/dispatch.py"], model_id="google/gemini-4-argon")
        _, bd2 = _assemble_codex_prompt(
            "前端主管", "技术方案与实现", ctx, tmp, CODE_KIND_CODE,
            ["src/dispatch.py"], model_id="google/gemini-4-argon",
            feedback="反" * 400, preserve_targets=True)
        assert bd2["total_chars"] == bd1["total_chars"] + 92 + 400
        assert bd2["base_chars"] == bd1["total_chars"] + 92 + 400


def test_assemble_with_small_ref_injects_full_text():
    ctx = (
        "用户指令：实现该功能，见 ref/a.txt（md5 %s）全文复用。\n\n"
        "任务 2（T2，技术方案与实现）：实现该功能。目标文件 src/dispatch.py。\n"
    ) % _md5(SMALL_REF)
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "a.txt", SMALL_REF)
        prompt, bd = _assemble_codex_prompt(
            "前端主管", "技术方案与实现", ctx, tmp, CODE_KIND_CODE,
            ["src/dispatch.py"])
        assert bd["ref_injection_mode"] == "full"
        assert SMALL_REF.strip() in prompt
        assert bd["total_chars"] == len(prompt)
        # V67: no 8,000-char cap any more — the length assertion is removed.


def test_assemble_with_big_ref_falls_back_to_compact():
    big = "y" * 7000
    ctx = (
        "用户指令：实现该功能，见 ref/big.py（md5 %s）全文复用。\n\n"
        "任务 2（T2，技术方案与实现）：实现该功能。目标文件 src/dispatch.py。\n"
    ) % _md5(big)
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "big.py", big)
        # V67: the fallback is now driven by the caller's remaining
        # budget, not the 8,000-char cap — a small budget forces the
        # compact tier (file list + "read it from the workdir").
        prompt, bd = _assemble_codex_prompt(
            "前端主管", "技术方案与实现", ctx, tmp, CODE_KIND_CODE,
            ["src/dispatch.py"], prompt_token_budget=11000)
        assert bd["ref_injection_mode"] == "compact"
        assert "y" * 100 not in prompt
        assert "ref/big.py" in prompt
        assert "7000 字符" in prompt
        # The assembled prompt respects the budget it was given.
        assert _estimate_prompt_tokens(prompt) < 11000


def test_assemble_with_t1_excerpt_counts_it():
    ctx = (
        "用户指令：实现该功能。\n\n"
        "任务 2（T2，技术方案与实现）：实现该功能。目标文件 src/dispatch.py。\n"
    )
    strategy = "交付物正文（全文）：\n" + "需求内容。" * 200
    with tempfile.TemporaryDirectory() as tmp:
        prompt, bd = _assemble_codex_prompt(
            "前端主管", "技术方案与实现", ctx, tmp, CODE_KIND_CODE,
            ["src/dispatch.py"], strategy_text=strategy, strategy_label="已完成")
        assert bd["t1_excerpt_chars"] > 500
        assert bd["total_chars"] == bd["base_chars"] + bd["t1_excerpt_chars"]
        # V67: with no budget limit the excerpt is the COMPLETE T1 body
        # (the old 7,800 room truncated it); no 8,000-char assertion.
        assert "需求内容。" * 200 in prompt


# V67: test_prompt_too_long_message_itemises_92 is deleted with the
# function it tested (_prompt_too_long_message is removed — there is no
# 8,000-char overlength error any more). The 92-char redo-wrapper
# itemisation it guarded (preserve note 65 + feedback wrapper 27)
# still lives in the _assemble_codex_prompt breakdown and is asserted
# in test_v67_unified_budget.py.


# --- (4) "report a block only once" ---

def test_is_blocking_report_run66_r1():
    assert _is_blocking_report(R66_R1_S13) is True


def test_is_blocking_report_run66_r2():
    assert _is_blocking_report(R66_R2_S13) is True


def test_is_blocking_report_run51_passing_doc_is_not():
    assert _is_blocking_report(R51_S13) is False


def test_is_blocking_report_no_s13():
    assert _is_blocking_report("就是一份普通文档，没有第十三节。") is False


def test_is_blocking_report_block_word_without_material_marker():
    doc = "## §13 尚未解决的问题\n- 本节讨论阻塞点：某流程阻塞，待排期解决。\n"
    assert _is_blocking_report(doc) is False


def test_t1_content_missing_error_carries_body():
    e = _T1ContentMissingError("T1 文档承诺内容缺失：无 TC assertions 列表", 1234, body=R66_R1_S13)
    assert e.used == 1234
    assert e.body == R66_R1_S13
    assert _is_blocking_report(e.body) is True
    e2 = _T1ContentMissingError("msg", 0)
    assert e2.body == ""


# --- (5) MAF reviewer gate (default OFF) ---

def test_reviewer_gate_flag_defaults_off():
    assert _MAF_REVIEWER_GATE_ENABLED is False


def test_maf_reviewer_rejects_run66_r3():
    assert _maf_reviewer_rejects(R66_R3_REVIEWER) is True


def test_maf_reviewer_rejects_run66_r1():
    assert _maf_reviewer_rejects(R66_R1_REVIEWER) is True


def test_maf_reviewer_rejects_run66_r2_passes():
    assert _maf_reviewer_rejects(R66_R2_REVIEWER) is False


def test_maf_reviewer_rejects_run67_r2_passes():
    assert _maf_reviewer_rejects(R67_R2_REVIEWER) is False


def test_maf_reviewer_gate_blocks_on_reject():
    body = "## §0 规则总清单\n- #1（enforced）：核心安全。\n"
    outputs = [
        {"agent": "analyst", "text": body},
        {"agent": "reviewer", "text": R66_R3_REVIEWER},
    ]
    blocked, diag = _maf_reviewer_gate(outputs, body)
    assert blocked is True
    assert "不可直接判通过" in diag


def test_maf_reviewer_gate_passes_on_approval():
    body = "```python\ndef f():\n```\n"
    outputs = [
        {"agent": "analyst", "text": body},
        {"agent": "reviewer", "text": R67_R2_REVIEWER},
    ]
    assert _maf_reviewer_gate(outputs, body) == (False, "")


def test_maf_reviewer_gate_ignores_analyst_text_and_body():
    # A reject phrase in the ANALYST's own doc (or in the body itself)
    # must not trip the gate: only reviewer/verifier outputs are judged.
    body = "某旧方案判定不通过，见 §2。\n"
    outputs = [
        {"agent": "analyst", "text": body},
        {"agent": "reviewer", "text": R67_R2_REVIEWER},
    ]
    assert _maf_reviewer_gate(outputs, body) == (False, "")
    outputs2 = [
        {"agent": "analyst", "text": body},
        {"agent": "reviewer", "text": body},
    ]
    assert _maf_reviewer_gate(outputs2, body) == (False, "")


# --- (6) T1 block-1 fence into the program check ---

def test_fence_missing_run65_head():
    assert _t1_block1_fence_missing(R65_T1_HEAD, FENCE_CTX) == "块一代码围栏缺失"


def test_fence_present_run64_head():
    assert _t1_block1_fence_missing(R64_T1_HEAD, FENCE_CTX) is None


def test_fence_not_required_without_fence_instruction():
    assert _t1_block1_fence_missing(R65_T1_HEAD, NOFENCE_CTX) is None


def test_fence_unclosed_is_missing():
    doc = "```python\ndef _pick_deliverable_output(outputs):\n\n| 用例 | 输入 |\n"
    assert _t1_block1_fence_missing(doc, FENCE_CTX) == "块一代码围栏缺失"


def test_fence_late_opener_is_missing():
    doc = ("def _pick_deliverable_output(outputs):\n\n"
           "| 用例 | 输入 |\n| TC1 | x |\n| TC2 | y |\n| TC3 | z |\n"
           "```python\ndef g():\n```\n")
    assert _t1_block1_fence_missing(doc, FENCE_CTX) == "块一代码围栏缺失"


def test_fence_format_detail_names_count():
    detail = _t1_missing_format_detail(R65_T1_HEAD, ["块一代码围栏缺失"])
    assert "块一须以" in detail
    assert "``` 0 处" in detail
    detail2 = _t1_missing_format_detail(R64_T1_HEAD, ["块一代码围栏缺失"])
    assert "``` 2 处" in detail2


# --- (7) delivered-file count by changed_files ---

def test_codex_changed_files_counts_only_real_deliverables():
    # run 67 shape: 21 files at listing time + pytest log written later.
    before = {
        "src/recruit.py": "old",
        "task-611-codex-prompt.txt": "p",
        "task-611-t2-baseline.json": "b",
    }
    after = dict(before)
    after["src/recruit.py"] = "new"          # real change
    after["src/tests/test_x.py"] = "t"        # real new file
    after["DESIGN.md"] = "d"                  # real new file
    after["ref/recruit.py"] = "r"             # observer-placed, not a deliverable
    after["pytest-last-run.log"] = "log"      # driver's own log
    after["task-611-codex-transcript.txt"] = "tr"  # driver's own transcript
    after["task-611-codex-prompt.txt"] = "p2"      # driver rewrote the prompt dump
    assert _codex_changed_files(before, after) == [
        "DESIGN.md", "src/recruit.py", "src/tests/test_x.py",
    ]


def test_codex_changed_files_empty_when_only_ref_placed():
    # A redo during which Codex changed nothing but the observer placed
    # ref/ mid-run must count as "no change" (redo block), not as a delivery.
    before = {"src/dispatch.py": "a"}
    after = dict(before)
    after["ref/dispatch.py"] = "r"
    after["pytest-last-run.log"] = "log"
    assert _codex_changed_files(before, after) == []


def test_codex_changed_files_empty_inputs():
    assert _codex_changed_files({}, {}) == []
    assert _codex_changed_files(None, None) == []

# --- v64.1 (探针补测发现)：期望 md5 绑定与短 md5 引用 ---
# 探针 A/C 发现：(i) 审计 v8 三文件并列引用时，V63 的 _maf_ref_expected_md5
# 取窗口内第一个 md5，三条路径全被标为 a4dd3cb5，_ref_citations_satisfied
# 永假、等待总超时、注入总带假“md5 不符”声明；(ii) #16 v7/cancel v6-rev
# 用短 md5（b32c28c6）或只写文件名引用 ref/，V63 的 32 位正则认不出，
# 等待与注入对这两路全程休眠。

def test_expected_md5_clustered_paths_each_get_own_md5():
    # 审计 v8 实况：r3 稿的 md5 只写了短形式 014c6fee（期望 None，不拦），
    # 通过稿与复核员文档各取各的 32 位 md5。
    a = "a" * 32
    c = "c" * 32
    ctx = (
        "ref/ 清单：r3 稿（ref/task-601-maf-sequential-analyst.txt，md5 014c6fee，"
        "/root/one-os/deploys/70/task-601/）、run 51 第 2 轮通过稿"
        "（ref/task-466-maf-sequential-analyst.txt，md5 %s）与 r2 复核员文档"
        "（ref/task-466-maf-sequential-reviewer.txt，md5 %s，/root/one-os/deploys/55/task-466/）。"
        % (a, c)
    )
    assert _maf_ref_expected_md5(ctx, "task-601-maf-sequential-analyst.txt") is None
    assert _maf_ref_expected_md5(ctx, "task-466-maf-sequential-analyst.txt") == a
    assert _maf_ref_expected_md5(ctx, "task-466-maf-sequential-reviewer.txt") == c


def test_expected_md5_md5_before_path_still_resolves():
    ctx = "通过稿（md5 %s）的原文见 ref/doc.txt，逐字采用。" % ("d" * 32)
    assert _maf_ref_expected_md5(ctx, "doc.txt") == "d" * 32


def test_expected_md5_audit_v8_satisfied_with_all_files_placed():
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "task-601-maf-sequential-analyst.txt", "R3 稿正文\n")
        _write_ref(tmp, "task-466-maf-sequential-analyst.txt", "通过稿正文\n")
        _write_ref(tmp, "task-466-maf-sequential-reviewer.txt", "复核员文档正文\n")
        a = _md5("通过稿正文\n")
        c = _md5("复核员文档正文\n")
        ctx = (
            "ref/ 清单：r3 稿（ref/task-601-maf-sequential-analyst.txt，md5 014c6fee）、"
            "通过稿（ref/task-466-maf-sequential-analyst.txt，md5 %s）与复核员文档"
            "（ref/task-466-maf-sequential-reviewer.txt，md5 %s）。"
            % (a, c)
        )
        assert _ref_citations_satisfied(ctx, tmp) is True
        inj = _maf_ref_injection(ctx, tmp)
        assert "【ref/ md5 不符】" not in inj  # 声明标记，不是 header 里的“md5 不符”字样
        assert "R3 稿正文" in inj and "通过稿正文" in inj and "复核员文档正文" in inj


def test_short_md5_extraction_and_prefix_resolution():
    ctx = (
        "ref/ 清单：本轮候选 recruit.py（md5 b32c28c6，1,306 行）与测试文件"
        "（md5 3929ee26）；读 ref/ 里的候选实现。"
    )
    assert _maf_ref_short_md5s(ctx) == ["b32c28c6", "3929ee26"]
    # 32 位 md5 不被当作短 md5；无 ref/ 提及时返回空
    assert _maf_ref_short_md5s("生产 dispatch md5 " + "a" * 32) == []
    assert _maf_ref_short_md5s("md5 b32c28c6 但无 ref 提及") == []
    # 附在 ref/<path> 后的短 md5 由路径引用管，不计入
    ctx2 = "r3 稿（ref/task-601-maf-sequential-analyst.txt，md5 014c6fee）。"
    assert _maf_ref_short_md5s(ctx2) == []
    by_md5 = {"b32c28c6" + "0" * 24: "recruit.py"}
    assert _maf_ref_resolve_short("b32c28c6", by_md5) == "b32c28c6" + "0" * 24
    assert _maf_ref_resolve_short("deadbeef", by_md5) is None
    assert _maf_ref_resolve_short("b32c28c6", {"b32c28c6" + "0" * 24: "x.py",
                                               "b32c28c6" + "1" * 24: "y.py"}) is None


def test_short_md5_satisfied_and_wait():
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "recruit.py", SMALL_REF)
        _write_ref(tmp, "test_recruit.py", "test\n")
        ctx = (
            "ref/ 清单：候选 recruit.py（md5 %s）与测试文件（md5 %s）；读 ref/ 里的候选实现。"
            % (_md5(SMALL_REF)[:8], _md5("test\n")[:8])
        )
        assert _ref_citations_satisfied(ctx, tmp) is True
        waited, ok = _ref_wait_stable(ctx, tmp, timeout_s=5, poll_s=0.25)
        assert (waited, ok) == (0.0, True)
    with tempfile.TemporaryDirectory() as tmp:
        ctx = "ref/ 清单：候选 recruit.py（md5 b32c28c6）；读 ref/ 里的候选实现。"
        assert _ref_citations_satisfied(ctx, tmp) is False
        waited, ok = _ref_wait_stable(ctx, tmp, timeout_s=1, poll_s=0.25)
        assert ok is False and waited == 1.0


def test_short_md5_codex_injects_maf_does_not():
    with tempfile.TemporaryDirectory() as tmp:
        _write_ref(tmp, "recruit.py", SMALL_REF)
        ctx = "ref/ 清单：候选 recruit.py（md5 %s）；读 ref/ 里的候选实现。" % _md5(SMALL_REF)[:8]
        block = _maf_ref_injection(ctx, tmp, audience="codex")
        assert SMALL_REF.strip() in block
        assert _maf_ref_injection(ctx, tmp) == ""  # MAF 侧与 v63 相同：短 md5 不认
        block2, mode = _codex_ref_block(ctx, tmp, 100000)
        assert mode == "full" and SMALL_REF.strip() in block2


def test_short_md5_missing_declares_in_codex_only():
    with tempfile.TemporaryDirectory() as tmp:
        ctx = "ref/ 清单：候选 recruit.py（md5 b32c28c6）；读 ref/ 里的候选实现。"
        block = _maf_ref_injection(ctx, tmp, audience="codex")
        assert "【ref/ 缺失】" in block and "b32c28c6" in block
        assert _maf_ref_injection(ctx, tmp) == ""


def test_short_md5_window_excludes_distant_production_md5():
    # v7 实测校准：真实短 md5 引用离最近 ref/ ≤67 字符，背景里的生产
    # 基线 md5（fa3a2a58）≥113 字符；90 的窗口把后者排除在外。
    ctx = (
        "ref/ 清单：本轮候选 recruit.py（md5 b32c28c6）与测试文件（md5 3929ee26）。"
        + "垫" * 60 +
        "背景：生产 dispatch.py md5 fa3a2a58（v63，5,282 行）。"
    )
    assert _maf_ref_short_md5s(ctx) == ["b32c28c6", "3929ee26"]
    # 背景里的生产 md5 离任何 ref/ 提及都 >90 字符时不算引用
    ctx2 = ("背景：生产 dispatch.py md5 fa3a2a58（v63，5,282 行）。"
            + "垫" * 100 + " ref/ 时序说明。")
    assert _maf_ref_short_md5s(ctx2) == []


def test_md5s_ignore_absolute_server_path_ref():
    # Gap ④ v7 幻影 md5：21ace3a1 只在绝对服务器路径
    # /root/one-os/deploys/12/task-80/ref/ 内出现，那是历史位置说明，
    # 不是本轮工作目录 ref/ 的引用，不得当作引用。
    ctx = (
        "ref/ 清单：run 54 候选 dispatch.py（md5 993282f0）与测试文件"
        "（md5 1f0a13ca08fbc7616f8e1586f8babb35）。"
        "服务器 /root/one-os/deploys/12/task-80/ref/ 内 RUN7-CANDIDATE.diff"
        "（md5 21ace3a13d0e47aa2bfeb5ab4357fdf5）是至今唯一真实产出的候选。"
    )
    assert _maf_ref_md5s(ctx) == ["1f0a13ca08fbc7616f8e1586f8babb35"]
    assert "21ace3a13d0e47aa2bfeb5ab4357fdf5" not in _maf_ref_md5s(ctx)
    # 相对 ref/ 提及仍正常识别
    assert _maf_ref_md5s("通过稿全文见 ref/，md5 %s。" % ("e" * 32)) == ["e" * 32]


def test_short_md5_with_template_path_anchor():
    # 回归：#16 v7 真实 ref/ 清单句——“deploys/<项目号>/task-<T2 任务号>/ref/”
    # 是模板路径，不是绝对服务器路径；3929ee26 离它仅 67 字符，
    # 必须认作引用（v64.1 初版曾把“/”前的 ref/ 一律排除，误杀了它）。
    ctx = (
        "ref/ 清单（派单门禁：派单方在建 run 前预放并验 md5——预判项目号/任务号，"
        "先建 deploys/<项目号>/task-<T2 任务号>/ref/ 并逐个核对 md5；"
        "预放失败不得建 run）：本轮候选 recruit.py（md5 b32c28c6）"
        "与测试文件（md5 3929ee26）；AUTONOMOUS-CONTINUOUS-PROGRAM-20261203.md §2.5。"
    )
    assert _maf_ref_short_md5s(ctx) == ["b32c28c6", "3929ee26"]
