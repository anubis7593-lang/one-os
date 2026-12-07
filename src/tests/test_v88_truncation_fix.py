"""V88 driver-fix tests (run 100: material injection truncated every file
to its first ~660 chars, so the TC3-2a/TC3-2b target lines never reached
the model and quality rejected the T1 doc three times for the same reason).
Pure-function tests + temp dirs only, no DB, no network, no model calls.

Real-evidence tests use the frozen run-100 resume-3 inputs:
fixtures/run100-resume3/instruction.txt (the real resume instruction,
10,036 chars, md5 5ae1a1ee) and ref/ (the 25 files it cites, copied
from /root/one-os/deploys/104/task-907/ref/; the three key files'
md5s match the T1 r2 doc §8 table: RUN96-T1-R3-ANALYST f095e241,
RUN96-T1-R3-REVIEWER 6492d32a).

Covers the v88 fix (_maf_ref_block head tier gains [ref/ target-line]
windows for line ranges the instruction names explicitly):
(1) the parser finds exactly the three adjacent real ranges plus the
    true prose range (REPAIRED 9-11, "该文件第 9–11 行"), and nothing else;
(2) on the real inputs the head block now contains every non-blank
    target line (TC3-2a 138-141, TC3-2b 44-45, REPAIRED 143-148 and 9-11) while
    the first-round estimate stays <= the 50,000 budget;
(3) head excerpts shrink to fund the windows (max head chars smaller
    than the no-window block) and exactly three window sections are
    emitted (the fourth range, REPAIRED 9-11, is inside the head
    excerpt and needs no window);
(4) a range inside the head excerpt is not duplicated (no window
    section, line appears once);
(5) with no line ranges cited the output keeps the v87 shape (head
    tier, no window marker) -- the v66 head/index/none tests pin the
    rest of the tier behaviour;
(6) when the room cannot fund the windows the block still degrades
    honestly (index/none) and never exceeds the budget;
(7) the second _maf_ref_block caller (continuation prompt) gets the
    windows too.
"""
import hashlib
import re
import tempfile
from pathlib import Path

import pytest

from src.dispatch import (
    _MAF_REF_FIRST_PROMPT_TOKEN_BUDGET,
    _T1_DOC_NOTE,
    _build_continuation_prompt,
    _estimate_prompt_tokens,
    _maf_ref_block,
    _maf_ref_injection,
)

BUDGET = _MAF_REF_FIRST_PROMPT_TOKEN_BUDGET
assert BUDGET == 50000

FIX = Path(__file__).resolve().parent / "fixtures" / "run100-resume3"

# Target lines from the T1 r2 doc §0.4 / §4.3 (real evidence).
TARGETS = {
    "RUN96-T1-R3-ANALYST.txt": (138, 141),    # TC3-2a
    "RUN96-T1-R3-REVIEWER.txt": (44, 45),     # TC3-2b
    "RUN96-T1-R2-REPAIRED.txt": (143, 148),   # third range named in §0.4
}


def _real_inputs():
    """(workdir, ctx) with the real ref/ dir + real instruction."""
    inst = (FIX / "instruction.txt").read_text(encoding="utf-8")
    return FIX, inst


def _real_base(ctx):
    return "任务：需求与验收标准\n%s" % ctx.strip() + _T1_DOC_NOTE


def _target_lines(wd):
    """{path: [non-blank target lines]} read from the real files."""
    out = {}
    for rel, (lo, hi) in TARGETS.items():
        lines = (wd / "ref" / rel).read_text(encoding="utf-8").splitlines()
        out[rel] = [lines[i] for i in range(lo - 1, hi) if lines[i].strip()]
    return out


def _fixture(tmp, files):
    """files: {relpath: text} -> (workdir, ctx) with real md5 citations."""
    wd = Path(tmp) / "task"
    refdir = wd / "ref"
    refdir.mkdir(parents=True)
    lines = []
    for rel, text in files.items():
        p = refdir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        md5 = hashlib.md5(text.encode("utf-8")).hexdigest()
        lines.append("ref/%s（md5 %s）" % (rel, md5))
    ctx = "任务说明。\n" + "\n".join(lines) + "\n"
    return wd, ctx


def _big_file(n_lines, marker):
    """A file of n_lines numbered lines; line 1 carries the marker."""
    return "\n".join(
        "%s line %04d %s" % (marker, i, "x" * 40) for i in range(1, n_lines + 1)
    ) + "\n"


def test_line_range_parser_real_instruction():
    try:
        from src.dispatch import _maf_ref_line_ranges
    except ImportError:
        pytest.fail("v88 helper _maf_ref_line_ranges missing (base v87)")
    inst = (FIX / "instruction.txt").read_text(encoding="utf-8")
    got = _maf_ref_line_ranges(inst)
    # V94 prose: REPAIRED also gains (9, 11) -- the instruction's
    # "该文件第 9–11 行写明出处与截断原因" names the just-cited
    # baseline file's own lines. (The "基线第 143–148 行" restatement
    # later in the instruction stays out: it would misattribute to
    # the reviewer file.)
    assert got == {
        "RUN96-T1-R3-ANALYST.txt": [(138, 141)],
        "RUN96-T1-R3-REVIEWER.txt": [(44, 45)],
        "RUN96-T1-R2-REPAIRED.txt": [(9, 11), (143, 148)],
    }, got


def test_line_range_parser_variants():
    from src.dispatch import _maf_ref_line_ranges
    ctx = (
        "取 ref/A.txt 第 10-12 行，ref/B.md 第 5 行，"
        "ref/C.txt 第 20 至 22 行，ref/D.txt 第 30~31 行，"
        "ref/A.txt 第 11–13 行（与 10-12 重叠，须合并为 10-13），"
        "ref/E.txt 第 9–5 行（倒置，丢弃），ref/F.txt 第 0–2 行（丢弃），"
        "该文件第 7–8 行（无 ref/ 前缀，不解析）。"
    )
    got = _maf_ref_line_ranges(ctx)
    assert got == {
        "A.txt": [(10, 13)],
        "B.md": [(5, 5)],
        "C.txt": [(20, 22)],
        "D.txt": [(30, 31)],
    }, got
    assert _maf_ref_line_ranges("无任何引用。") == {}
    assert _maf_ref_line_ranges("") == {}


def test_real_resume3_target_lines_enter_block():
    wd, ctx = _real_inputs()
    block, mode = _maf_ref_block(ctx, wd, _real_base(ctx))
    assert mode == "head", mode
    assert _estimate_prompt_tokens(_real_base(ctx) + "\n\n" + block) <= BUDGET
    targets = _target_lines(wd)
    for rel, lines in targets.items():
        for ln in lines:
            assert ln in block, "%s: target line missing from block: %.80s" % (rel, ln)


def test_real_resume3_windows_labelled_and_head_shrinks():
    from src.dispatch import _maf_ref_line_ranges

    wd, ctx = _real_inputs()
    block, mode = _maf_ref_block(ctx, wd, _real_base(ctx))
    assert mode == "head"
    # Window sections start with "【ref/ 目标行】ref/"; the head notice
    # and the windowed files' truncation markers also mention the
    # marker name, so count the section headers, not the bare marker.
    # Three sections: ANALYST 138-141, REVIEWER 44-45, REPAIRED 143-148.
    # The v94 prose range REPAIRED 9-11 emits NO window section: the
    # head excerpt already covers lines 1-32 of that file, so the range
    # is inside the head (same rule as test_range_inside_head_not_duplicated).
    # Its text reaches the analyst through the head, asserted below.
    assert block.count("【ref/ 目标行】ref/") == 3, block.count("【ref/ 目标行】ref/")
    assert "【ref/ 目标行】ref/RUN96-T1-R3-ANALYST.txt" in block
    assert "第 138–141 行" in block
    assert "【ref/ 目标行】ref/RUN96-T1-R3-REVIEWER.txt" in block
    assert "第 44–45 行" in block
    assert "【ref/ 目标行】ref/RUN96-T1-R2-REPAIRED.txt" in block
    assert "第 143–148 行" in block
    assert "L138: " in block and "L44: " in block and "L148: " in block
    # Lines 9-11 of REPAIRED reach the analyst through the head excerpt
    # (raw text, no L-numbering there -- not a window section).
    rep_lines = (wd / "ref" / "RUN96-T1-R2-REPAIRED.txt").read_text(
        encoding="utf-8").splitlines()
    for ln in rep_lines[8:11]:
        assert ln.strip() and ln in block, ln[:60]
    # The heads fund the windows: with the same inputs but the range
    # phrases stripped (so no windows fire), every file's head is
    # larger. Pin the shrink relatively, not an absolute digit: the
    # absolute size moves with the first-prompt budget (v94: 50,000).
    ks = [int(k) for k in re.findall(
        r"【ref/ 文件摘录】ref/.+?仅展示前 (\d+) 字符", block)]
    assert len(ks) == 25, len(ks)
    assert min(ks) >= 200, min(ks)
    ctx_nowin = re.sub(r"第\s*\d+\s*(?:[–—\-~～至到]\s*\d+)?\s*行", "", ctx)
    assert _maf_ref_line_ranges(ctx_nowin) == {}, _maf_ref_line_ranges(ctx_nowin)
    block_nowin, mode_nowin = _maf_ref_block(ctx_nowin, wd, _real_base(ctx_nowin))
    assert mode_nowin == "head", mode_nowin
    ks_nowin = [int(k) for k in re.findall(
        r"【ref/ 文件摘录】ref/.+?仅展示前 (\d+) 字符", block_nowin)]
    assert len(ks_nowin) == 25, len(ks_nowin)
    assert max(ks) < max(ks_nowin), (max(ks), max(ks_nowin))


def test_range_inside_head_not_duplicated():
    with tempfile.TemporaryDirectory() as tmp:
        files = {
            "A.txt": _big_file(400, "AAA"),
            "B.txt": _big_file(400, "BBB"),
            "C.txt": _big_file(400, "CCC"),
        }
        wd, ctx = _fixture(tmp, files)
        # A: range inside the head excerpt (lines 1-3); B: deep range.
        ctx += "另：ref/A.txt 第 1–3 行，ref/B.txt 第 300–302 行。\n"
        base = "任务：测试\n" + ctx
        block, mode = _maf_ref_block(ctx, wd, base)
        assert mode == "head", mode
        assert _estimate_prompt_tokens(base + "\n\n" + block) <= BUDGET
        # A lines 1-3 appear exactly once (head only, no window section).
        assert "【ref/ 目标行】ref/A.txt" not in block
        assert block.count("AAA line 0001") == 1
        # B deep lines appear via a window section.
        assert "【ref/ 目标行】ref/B.txt" in block
        assert "第 300–302 行" in block
        assert "BBB line 0300" in block


def test_no_ranges_keeps_v87_shape():
    with tempfile.TemporaryDirectory() as tmp:
        files = {
            "A.txt": _big_file(400, "AAA"),
            "B.txt": _big_file(400, "BBB"),
            "C.txt": _big_file(400, "CCC"),
        }
        wd, ctx = _fixture(tmp, files)
        base = "任务：测试\n" + ctx
        block, mode = _maf_ref_block(ctx, wd, base)
        assert mode == "head", mode
        assert "【ref/ 目标行】" not in block
        assert _estimate_prompt_tokens(base + "\n\n" + block) <= BUDGET
        # every file still gets an even-split head excerpt with marker.
        assert block.count("【ref/ 文件摘录】") == 3
        assert block.count("【截断：") == 3


def test_tiny_room_degrades_honestly():
    with tempfile.TemporaryDirectory() as tmp:
        files = {
            "A.txt": _big_file(400, "AAA"),
            "B.txt": _big_file(400, "BBB"),
            "C.txt": _big_file(400, "CCC"),
        }
        wd, ctx = _fixture(tmp, files)
        ctx += "另：ref/A.txt 第 300–302 行。\n"
        # Self-calibrating base: leave ~800 tokens of room. Head tier
        # needs per-file >= 200 chars (3 files: ~600 + fixed/overhead),
        # so head is refused; the index block (~530 est) still fits, so
        # the honest degradation is "index" (or "none" if a future
        # change grows the fixed parts -- either way never over budget).
        probe_base = "任务：测试\n" + ctx
        pad_chars = int(((BUDGET - 800 - 1) / 0.9) - len(probe_base))
        base = probe_base + "垫字。" * (pad_chars // 3)
        block, mode = _maf_ref_block(ctx, wd, base)
        assert mode in ("index", "none"), mode
        if block:
            assert _estimate_prompt_tokens(base + "\n\n" + block) <= BUDGET


def test_continuation_prompt_gets_windows():
    wd, ctx = _real_inputs()
    prompt = _build_continuation_prompt(
        "需求与验收标准", "截断稿开头。" * 200, ctx, wd)
    assert "【ref/ 目标行】ref/RUN96-T1-R3-ANALYST.txt" in prompt
    assert "【ref/ 目标行】ref/RUN96-T1-R3-REVIEWER.txt" in prompt
    targets = _target_lines(wd)
    for rel, lines in targets.items():
        for ln in lines:
            assert ln in prompt, "%s: %s" % (rel, ln[:60])
