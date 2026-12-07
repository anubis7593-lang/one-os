"""V66 driver-fix tests (run 74: MAF ref/ injection has no total budget).
Pure-function tests + temp dirs only, no DB, no network, no model calls.
Covers the v66 fix:
(1) (a) estimator calibration: _estimate_prompt_tokens never underestimates
    the fused-ledger actuals on the two real first-round prompts it was
    calibrated against (run 74 Claude 119,544; run 73 DeepSeek 2,514) --
    verified by probe_v66.py / probe_v66_run73.py on the real instruction
    + ref/ dirs; the tests below pin the estimator's arithmetic and the
    never-underestimates-the-fused-baseline property on synthetic text.
(2) (b) small reference sets are byte-identical: _maf_ref_block returns
    the _maf_ref_injection text unchanged with mode "full" (run 73 scale:
    base prompt ~15k chars + small refs still "full").
(3) (c) 10-file run-74-scale set degrades to "head": every file keeps an
    even-split head extract with an explicit truncation marker, and the
    degraded first-round prompt estimates < 50,000 tokens.
(4) (d) tiny remaining room degrades to "index" (path + md5 + char count
    only, no file text) and then to "none"; a base prompt already over
    budget yields ("", "none") -- the injection never adds to an overrun.
(5) (e) missing / md5-mismatch declarations survive degradation verbatim
    (they are the anti-fabrication safety signal, never dropped).
(6) (f) the first-round prompt estimate is < the 50,000 budget after
    degradation in every tier that emits a block.
_maf_ref_injection itself was untouched by v66: the MAF call site is
the only caller that changed, and _codex_ref_block keeps its own
three-tier fallback. V67: WORKFLOW_MAX_TOKENS (60,000) is removed
(None by default, central budget only); the first-round budget is 50,000 since V94 (calibrated on the real
resume-6 inputs; see test_v94_material_injection.py), and the per-file
30,000-char truncation in _maf_ref_injection is removed (a file is now
injected in full; total size is governed by this budget).
"""
import hashlib
import re
import tempfile
from pathlib import Path

from src.dispatch import (
    _MAF_REF_FIRST_PROMPT_TOKEN_BUDGET,
    _estimate_prompt_tokens,
    _maf_ref_block,
    _maf_ref_injection,
)

BUDGET = _MAF_REF_FIRST_PROMPT_TOKEN_BUDGET
assert BUDGET == 50000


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


def _mixed_text(n_chars, seed):
    """Deterministic Chinese/English/code mix (~1/3 CJK, 2/3 ASCII),
    the run-74 ref/ mix."""
    chunk = "这是一份参考文件，用于验证注入预算。The quick brown fox jumps. "
    chunk += "def f(x): return x + 1  # 注释 %d\n" % seed
    out = []
    total = 0
    while total < n_chars:
        out.append(chunk)
        total += len(chunk)
    return "".join(out)[:n_chars]


def test_estimator_arithmetic():
    assert _estimate_prompt_tokens("") == 0
    assert _estimate_prompt_tokens("x" * 1000) == 901  # int(1000*0.9)+1
    assert _estimate_prompt_tokens("中" * 100) == 91
    assert _estimate_prompt_tokens("ab") == 2  # int(2*0.9)+1
    # Never underestimates the live fused reservation basis (chars*0.6):
    for n in (10, 100, 1000, 100000):
        t = _mixed_text(n, 7)
        assert _estimate_prompt_tokens(t) >= int(len(t) * 0.6) + 1


def test_estimator_calibration_shape():
    # Calibration points (probe-verified against the fused ledger):
    # run 74: 166,181 chars -> est 149,563 vs actual 119,544 (1.251x,
    # conservative); run 73: 4,141 chars -> est 3,728 vs actual 2,514
    # (1.483x). Pin the arithmetic at those sizes.
    assert _estimate_prompt_tokens("x" * 166181) == 149563
    assert _estimate_prompt_tokens("x" * 4141) == 3727
    assert _estimate_prompt_tokens("x" * 166181) >= 119544
    assert _estimate_prompt_tokens("x" * 4141) >= 2514


def test_small_set_byte_identical_full():
    with tempfile.TemporaryDirectory() as tmp:
        files = {
            "A.md": "# 通过稿\n结论：通过。\n",
            "B.md": "复核意见：无问题。\n",
        }
        wd, ctx = _fixture(tmp, files)
        base = "任务：需求与验收标准\n" + ctx
        full = _maf_ref_injection(ctx, wd)
        assert full
        block, mode = _maf_ref_block(ctx, wd, base)
        assert mode == "full"
        assert block == full


def test_run73_scale_still_full():
    # Run-73-scale base (~15k chars, est ~13.5k) + small refs: still full.
    with tempfile.TemporaryDirectory() as tmp:
        files = {"R.md": "规则审计终稿。\n" * 200}
        wd, ctx = _fixture(tmp, files)
        base = "任务：需求与验收标准\n" + _mixed_text(15000, 3) + "\n" + ctx
        assert _estimate_prompt_tokens(base) < BUDGET
        block, mode = _maf_ref_block(ctx, wd, base)
        assert mode == "full"
        assert block == _maf_ref_injection(ctx, wd)


def test_no_refs_none():
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp) / "task"
        (wd / "ref").mkdir(parents=True)
        block, mode = _maf_ref_block("任务说明，无引用。", wd, "任务：需求与验收标准\n")
        assert (block, mode) == ("", "none")


def _ten_file_fixture(tmp):
    files = {}
    for i in range(10):
        files["F%02d.md" % i] = _mixed_text(15000, i)
    return _fixture(tmp, files)


def test_ten_file_run74_scale_head():
    with tempfile.TemporaryDirectory() as tmp:
        wd, ctx = _ten_file_fixture(tmp)
        base = "任务：需求与验收标准\n" + ctx[:200]
        full = _maf_ref_injection(ctx, wd)
        assert len(full) > 100000  # run-74 scale: ~150k chars
        block, mode = _maf_ref_block(ctx, wd, base)
        assert mode == "head"
        assert block != full
        # Every cited file keeps a head extract with an explicit marker.
        for i in range(10):
            assert "ref/F%02d.md" % i in block
            assert "【ref/ 文件摘录】ref/F%02d.md" % i in block
            assert "剩余内容未注入" in block
        assert "【ref/ 文件全文】" not in block
        total = _estimate_prompt_tokens(base + "\n\n" + block)
        assert total < BUDGET, total


def test_head_extracts_even_split():
    with tempfile.TemporaryDirectory() as tmp:
        wd, ctx = _ten_file_fixture(tmp)
        base = "任务：需求与验收标准\n"
        block, mode = _maf_ref_block(ctx, wd, base)
        assert mode == "head"
        ks = [int(k) for k in re.findall(r"仅展示前 (\d+) 字符", block)]
        assert ks
        # Header line + truncation marker per section: same k twice each.
        assert len(set(ks)) == 1, ks
        assert 200 <= ks[0] <= 15000
        # Markers state the true full char count (15,000).
        assert block.count("共 15000 字符") >= 10


def test_declarations_preserved_under_degradation():
    with tempfile.TemporaryDirectory() as tmp:
        files = {}
        for i in range(8):
            files["F%02d.md" % i] = _mixed_text(15000, i)
        wd, ctx = _fixture(tmp, files)
        # One cited-but-missing file + one md5-mismatch file.
        ctx += "ref/MISSING.md（md5 %s）\n" % ("0" * 32)
        bad = "被篡改的内容。"
        (wd / "ref" / "BAD.md").write_text(bad, encoding="utf-8")
        ctx += "ref/BAD.md（md5 %s）\n" % ("1" * 32)
        base = "任务：需求与验收标准\n"
        full = _maf_ref_injection(ctx, wd)
        assert "【ref/ 缺失】ref/MISSING.md" in full
        assert "【ref/ md5 不符】ref/BAD.md" in full
        block, mode = _maf_ref_block(ctx, wd, base)
        assert mode == "head"
        # Declarations survive degradation verbatim.
        for decl in ("【ref/ 缺失】ref/MISSING.md", "【ref/ md5 不符】ref/BAD.md"):
            assert decl in block, decl
        total = _estimate_prompt_tokens(base + "\n\n" + block)
        assert total < BUDGET, total


def test_tiny_room_index_then_none():
    with tempfile.TemporaryDirectory() as tmp:
        wd, ctx = _ten_file_fixture(tmp)
        # Room ~1,500 tokens: head floor (200 chars x 10 files) unreachable.
        base = "任" * 53823  # est ~48,441; room ~1,559
        assert 1000 < BUDGET - _estimate_prompt_tokens(base) < 2000
        block, mode = _maf_ref_block(ctx, wd, base)
        assert mode == "index", mode
        assert "【ref/ 文件全文】" not in block
        assert "【ref/ 文件摘录】" not in block
        for i in range(10):
            assert "ref/F%02d.md" % i in block
        total = _estimate_prompt_tokens(base + "\n\n" + block)
        assert total < BUDGET, total


def test_base_over_budget_none():
    with tempfile.TemporaryDirectory() as tmp:
        wd, ctx = _ten_file_fixture(tmp)
        base = "任" * 60000  # est 54,001 > 50,000: injection cannot fix this
        assert _estimate_prompt_tokens(base) >= BUDGET
        block, mode = _maf_ref_block(ctx, wd, base)
        assert (block, mode) == ("", "none")


def test_first_round_prompt_under_budget_all_tiers():
    with tempfile.TemporaryDirectory() as tmp:
        wd, ctx = _ten_file_fixture(tmp)
        for base_chars in (100, 10000, 20000, 28000, 45000):
            base = "任务：需求与验收标准\n" + "说" * base_chars
            block, mode = _maf_ref_block(ctx, wd, base)
            if block:
                total = _estimate_prompt_tokens(base + "\n\n" + block)
                assert total < BUDGET, (base_chars, mode, total)
                assert mode in ("full", "head", "index")
            else:
                assert mode == "none"
