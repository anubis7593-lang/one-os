"""V94 driver-fix tests (run 100: material injection truncated every file
to its head, so TC2/TC3/TC4 never reached the analyst and dept rejected
the T1 doc three times for the same reason; the v88 line-range windows
never fired because the resume-6 instruction writes the ranges in prose).
Pure-function tests + temp dirs only, no DB, no network, no model calls.

Real-evidence tests use the frozen run-100 resume-6 inputs:
fixtures/run100-resume6/instruction.txt (the real resume instruction,
11,222 chars, md5 666265df) and ref/ (the 4 files it cites, copied
from /root/one-os/deploys/104/task-907/ref/; the three evidence files'
md5s match the instruction's declarations: REPAIRED 5234bf9d,
RUN100-RESUME5-ANALYST 8c95ab7b, OBS-RUN100-RESUME5 8c7d3cba.
platform-snapshot.txt is the live file re-staged after resume-6, 11 chars
shorter than the resume-6-era copy; its content is not asserted.)

Covers the v94 fix:
(1) budget: on the real resume-6 inputs the first-round block is "full"
    (was "head" at 30,000), the assembled prompt estimates ~41,800
    tokens (r1) / ~41,900 (r2 with dept feedback), both < the 50,000
    budget, and the block is byte-identical to the full injection
    (nothing dropped, no truncation markers);
(2) every TC line the analyst needs is in the block (TC2-4, TC3-1/2a/2b/
    3/4, TC4-1..4-4) -- the resume-6 r1 head excerpt (4,753 chars/file)
    contained none of them;
(3) the prose range parser finds exactly the four resume-6 ranges
    (TC1 71-88, TC2 107-124, TC3 139-160, TC4 178-195) and attributes
    nothing to the wrong file (the line-43 bare-filename shape and the
    line-28 "基线第 143-148 行" shape stay out);
(4) the continuation prompt still gets the TC lines: with a full-size
    truncated draft as base the block degrades to head, but the named
    windows carry every TC line verbatim;
(5) the tier backstop is intact: a 10-file run-74-scale set still
    degrades to head (and the assembled prompt stays < 50,000).
"""
import hashlib
import re
import tempfile
from pathlib import Path

from src.dispatch import (
    _MAF_REF_FIRST_PROMPT_TOKEN_BUDGET,
    _T1_DOC_NOTE,
    _build_continuation_prompt,
    _estimate_prompt_tokens,
    _maf_ref_block,
    _maf_ref_injection,
    _maf_ref_line_ranges,
)

BUDGET = _MAF_REF_FIRST_PROMPT_TOKEN_BUDGET
assert BUDGET == 50000

FIX = Path(__file__).resolve().parent / "fixtures" / "run100-resume6"

# TC ranges the resume-6 instruction names for the baseline file.
RANGES = {
    "RUN96-T1-R2-REPAIRED.txt": [(71, 88), (107, 124), (139, 160), (178, 195)],
}

# Dept rejection of resume-6 r1 (review_records id 620, verbatim) --
# the feedback the r2 prompt carries.
FB_R1_DEPT = ("交付文档自述为'阶段性修订稿'，存在多处待补TC、未执行grep验证、"
              "附录未完整复制，结论不完整。")


def _real_inputs():
    """(workdir, ctx) with the real ref/ dir + real instruction."""
    inst = (FIX / "instruction.txt").read_text(encoding="utf-8")
    return FIX, inst


def _real_base(ctx):
    return "任务：需求与验收标准\n%s" % ctx.strip() + _T1_DOC_NOTE


def _tc_lines(wd):
    """{rel: [non-blank lines]} of the four named TC ranges."""
    out = {}
    for rel, ranges in RANGES.items():
        lines = (wd / "ref" / rel).read_text(encoding="utf-8").splitlines()
        got = []
        for lo, hi in ranges:
            got.extend(lines[i] for i in range(lo - 1, hi) if lines[i].strip())
        out[rel] = got
    return out


def test_budget_is_50000():
    assert BUDGET == 50000


def test_real_resume6_r1_full():
    wd, ctx = _real_inputs()
    block, mode = _maf_ref_block(ctx, wd, _real_base(ctx))
    assert mode == "full", mode
    assert block == _maf_ref_injection(ctx, wd)
    assert "【ref/ 文件摘录】" not in block
    assert "仅展示前" not in block
    assert "剩余内容未注入" not in block
    total = _estimate_prompt_tokens(_real_base(ctx) + "\n\n" + block)
    assert 41000 < total < BUDGET, total


def test_real_resume6_tc_lines_in_block():
    wd, ctx = _real_inputs()
    block, mode = _maf_ref_block(ctx, wd, _real_base(ctx))
    assert mode == "full"
    for rel, lines in _tc_lines(wd).items():
        assert lines, rel
        for ln in lines:
            assert ln in block, "%s: TC line missing from block: %.80s" % (rel, ln)


def test_real_resume6_r2_full_with_feedback():
    wd, ctx = _real_inputs()
    base = ("任务：需求与验收标准\n%s\n\n上轮反馈（请针对性修正）：\n%s"
            % (ctx.strip(), FB_R1_DEPT)) + _T1_DOC_NOTE
    block, mode = _maf_ref_block(ctx, wd, base)
    assert mode == "full", mode
    total = _estimate_prompt_tokens(base + "\n\n" + block)
    assert 41000 < total < BUDGET, total
    for rel, lines in _tc_lines(wd).items():
        for ln in lines:
            assert ln in block, "%s: %s" % (rel, ln[:60])


def test_prose_parser_real_resume6():
    _wd, ctx = _real_inputs()
    got = _maf_ref_line_ranges(ctx)
    assert got == RANGES, got


def test_prose_parser_variants():
    ctx = (
        "基线文件 ref/A.txt（md5 0123456789abcdef0123456789abcdef，221 行）的 "
        "TC 段行号窗口如下：TC1（§2.3 验收标准）第 71–88 行；"
        "TC2（§3.3）第 107-124 行；TC3（§4.3）第 139 至 160 行；"
        "TC4（§5.3）第 178~195 行。"
    )
    got = _maf_ref_line_ranges(ctx)
    assert got == {"A.txt": [(71, 88), (107, 124), (139, 160), (178, 195)]}, got
    # Single line, inverted and out-of-range intervals are dropped.
    ctx2 = ("ref/B.txt 的 TC 段：第 44 行，ref/B.txt 第 9–5 行（倒置），"
            "ref/B.txt 第 0–2 行（越界）。")
    assert _maf_ref_line_ranges(ctx2) == {"B.txt": [(44, 44)]}
    assert _maf_ref_line_ranges("无任何引用。") == {}
    assert _maf_ref_line_ranges("") == {}


def test_prose_parser_no_misattribution():
    # (a) line-28 shape: "基线第 143–148 行" -- the range belongs to the
    # baseline file cited earlier by role, not to the nearest citation
    # (the reviewer file). The clause punctuation blocks the attribution.
    ctx_a = (
        "TC3-2a 取 ref/A.txt 第 1–2 行原文，TC3-2b 取 ref/B.txt 第 3–4 行完整版；"
        "分析员稿第 5 行的 TC3-2b 是截断的，不得抄；基线第 6–7 行已是拆分后的完整文本。"
    )
    assert _maf_ref_line_ranges(ctx_a) == {"A.txt": [(1, 2)], "B.txt": [(3, 4)]}
    # (b) line-43 shape: a bare filename intervenes -- the range belongs
    # to that file, not to the ref/ citation before it.
    ctx_b = (
        "ref/A.txt（md5 0123456789abcdef0123456789abcdef）的 TC 段如下："
        "RUN96-T1-R3-ANALYST.txt（f095e241）含 TC3-2a（第 10–12 行）。"
    )
    assert _maf_ref_line_ranges(ctx_b) == {}
    # (c) no TC/section anchor -- "run 100 r1 第 125 行" is some other
    # document's line number, not a target range for the cited file.
    ctx_c = (
        "ref/A.txt 是基线。触发串以文件:行号指针指代"
        "（run 100 r1 第 125 行、r2 第 25 行）。"
    )
    assert _maf_ref_line_ranges(ctx_c) == {}
    # (d) adjacent syntax is untouched by the prose rules.
    ctx_d = "取 ref/A.txt 第 10-12 行，ref/B.md 第 5 行。"
    assert _maf_ref_line_ranges(ctx_d) == {"A.txt": [(10, 12)], "B.md": [(5, 5)]}


def test_continuation_prompt_gets_tc_windows():
    wd, ctx = _real_inputs()
    # A full-size truncated draft (~30k chars) as base: the ref block
    # degrades to head, but the named windows must carry every TC line.
    draft = "截断稿正文。" * 5000
    assert len(draft) >= 30000
    prompt = _build_continuation_prompt("需求与验收标准", draft, ctx, wd)
    assert _estimate_prompt_tokens(prompt) <= BUDGET, _estimate_prompt_tokens(prompt)
    # v95 item 7: the continuation sends only the draft tail (8,000
    # chars), so the ref-budget base shrinks and the ref block may
    # upgrade from head to full -- the window headers then disappear
    # because the whole files are injected instead ("【ref/ 文件全文】").
    # The invariant is the TC lines, not the tier mechanism (the
    # windows mechanism itself is pinned in test_v88): every named TC
    # line must be in the prompt either way.
    _windows = prompt.count("【ref/ 目标行】ref/RUN96-T1-R2-REPAIRED.txt")
    assert _windows == 4 or "【ref/ 文件全文】ref/RUN96-T1-R2-REPAIRED.txt" in prompt, _windows
    for rel, lines in _tc_lines(wd).items():
        for ln in lines:
            assert ln in prompt, "%s: TC line missing from continuation: %.60s" % (rel, ln)


def test_ten_file_run74_scale_still_head():
    # Backstop: a 10-file run-74-scale set still degrades to head at the
    # new budget (total full injection ~135k est tokens), never over it.
    chunk = "这是一份参考文件，用于验证注入预算。The quick brown fox jumps. "
    chunk += "def f(x): return x + 1  # 注释 7\n"
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp) / "task"
        refdir = wd / "ref"
        refdir.mkdir(parents=True)
        lines = []
        for i in range(10):
            text = ""
            while len(text) < 15000:
                text += chunk
            text = text[:15000]
            p = refdir / ("F%02d.md" % i)
            p.write_text(text, encoding="utf-8")
            md5 = hashlib.md5(text.encode("utf-8")).hexdigest()
            lines.append("ref/F%02d.md（md5 %s）" % (i, md5))
        ctx = "任务说明。\n" + "\n".join(lines) + "\n"
        base = "任务：需求与验收标准\n" + ctx[:200]
        full = _maf_ref_injection(ctx, wd)
        assert len(full) > 100000
        block, mode = _maf_ref_block(ctx, wd, base)
        assert mode == "head", mode
        assert "剩余内容未注入" in block
        total = _estimate_prompt_tokens(base + "\n\n" + block)
        assert total < BUDGET, total
