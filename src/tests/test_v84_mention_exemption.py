"""V84 mention exemption + redo desensitization (run 100 root cause,
real files only).

run 100 (project 104, task 907) FAILED 212,994/300,000: the citation
gate is a literal regex — it cannot tell a path CITED as evidence
from the same string MENTIONED to deny it. In r2/r3 the model had
already fixed its evidence citations (both snapshot files cited
separately, md5 correct) and only mentioned the rejected compound
path to say it does not exist / must not be cited; the redo prompt
fed the rejected string back verbatim, so the more carefully the
model answered the rejection, the more hits it collected — a
self-referential loop. The fix has three parts, all in dispatch.py:

  (1) Mention exemption (main fix): a fabricated path is exempt when
      EVERY line mentioning it carries a denial word and no
      evidence-assertion word; assertion wins a tie; a bare mention
      with no denial word stays fabricated. Control: the real run-100
      r1/r2/r3 docs pass, the real run-99 r2 doc still fails.
  (2) Redo desensitization: failure reasons are sanitized before
      they enter the next attempt's prompt — compound-path tokens
      are replaced with a pointer, real paths stay named. Acceptance:
      the sanitized redo text contains zero occurrences of the
      rejected string (checked via the entry extracted at runtime
      from the gate itself, never written out in this file).
  (3) Reviewer grep requirement: the reviewer role instruction now
      requires pasting real grep output; the reviewer gate stays OFF
      — no new gate logic.

Fixtures are the real run-100 r1/r2/r3 and run-99 r2 analyst docs
(md5-verified against production deploys/104/task-907/ and
deploys/103/task-898/). No mock data is used for the regression;
synthetic cases use a DIFFERENT compound path, so this file never
writes out the rejected string itself.
"""

import hashlib
import inspect
import re
from pathlib import Path

import pytest

from src import dispatch

_FIX = Path(__file__).resolve().parent / "fixtures"

_FIXTURE_MD5 = {
    "run100-r1-analyst.txt": "7c6a6001a4bbf07752fccfd6f5ec4934",
    "run100-r2-analyst.txt": "0cfacd2e66c06cad913806b9145e0831",
    "run100-r3-analyst.txt": "5779fc93da6f0e87dcfcf51fdca69ece",
    "run99-r2-analyst.txt": "5f4b4280bcf8b0724c9f91e889927813",
}

# The real run-100 ref/ set: /root/one-os/deploys/104/task-907/ref/
# (24 files, as listed on production).
_RUN100_REF_FILES = [
    "LESSON-RECORDS-DRY-RUN.md",
    "LIVE-PAGE-PROOF-RUN98-20261205.md",
    "OBS-RUN99-20261205.md",
    "PROBE-A-V81-RESULT-20261205.md",
    "ROUTE-10-V83-DEPLOY-REPORT-20261205.md",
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
    "RUN99-T1-R2-ANALYST.txt",
    "RUN99-T1-R2-REVIEWER.txt",
    "V82-CITATION-REGEX-20261205.md",
    "V83-TIMEOUT-CITATION-20261205.md",
    "platform-snapshot.json",
    "platform-snapshot.txt",
    "repro_t1_regex.py",
]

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

# Synthetic compound paths for the unit matrix — deliberately
# DIFFERENT stems from the real rejected string, so this file never
# writes it out. The gate logic is generic over the compound shape.
_SYN_A = "ref/alpha-report.md/json"
_SYN_B = "ref/beta-report.md/json"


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


def _compound_hit_lines(text):
    """(line_no_1based, ...) of lines carrying a `ref/`-prefixed
    compound-path token (a dotted segment joined to another segment
    with `/`) — the shape the gate rejects. Line numbers are the
    对照 anchors."""
    out = []
    for i, ln in enumerate((text or "").splitlines(), 1):
        for m in dispatch._REF_PATH_RE.finditer(ln):
            p = m.group(1)
            if "/" in p and "." in p.split("/", 1)[0]:
                out.append(i)
                break
    return out


_SHAPE_RE = re.compile(r"[A-Za-z0-9_.-]+\.[A-Za-z]{2,5}/[A-Za-z]{2,5}")


def _compound_shape_lines(text):
    """Same shape without the `ref/` prefix requirement — catches
    bare occurrences too (r3:165 has no `ref/` prefix, so the gate
    never sees it; r1:95 is the generic example in the grep-method
    line, not a citation)."""
    return [i for i, ln in enumerate((text or "").splitlines(), 1)
            if _SHAPE_RE.search(ln)]


# --- 0. fixtures are the real production files ---


def test_fixtures_are_real_production_files():
    for name, md5 in _FIXTURE_MD5.items():
        assert _fixture_md5(name) == md5, name


def test_fixture_hit_lines_are_where_the_report_says():
    """The对照 anchors, locked without writing the string out: the
    run-100 docs carry the compound shape only on denial lines,
    the run-99 doc only on its line-9 evidence line. Two views:
    gate-visible (`ref/`-prefixed) lines, and all shape lines
    (r3:165's bare occurrence has no `ref/` prefix, so the gate
    never sees it; r1:95 is the generic example in the grep-method
    line, not a citation)."""
    assert _compound_hit_lines(_fixture("run100-r1-analyst.txt")) == [125]
    assert _compound_hit_lines(_fixture("run100-r2-analyst.txt")) == [25]
    assert _compound_hit_lines(_fixture("run100-r3-analyst.txt")) == [16, 141]
    assert _compound_hit_lines(_fixture("run99-r2-analyst.txt")) == [9]
    assert _compound_shape_lines(_fixture("run100-r1-analyst.txt")) == [95, 125]
    assert _compound_shape_lines(_fixture("run100-r2-analyst.txt")) == [25]
    assert _compound_shape_lines(_fixture("run100-r3-analyst.txt")) == [16, 141, 165]
    assert _compound_shape_lines(_fixture("run99-r2-analyst.txt")) == [9]


# --- 1. mention exemption on the real files (the control test) ---


def test_run100_r1_passes_citation_check(tmp_path):
    """r1's only compound hit is a denial mention (line 125)."""
    ref = _make_ref_tree(tmp_path / "ref", _RUN100_REF_FILES)
    ok, fabricated = dispatch._t1_citation_check(
        _fixture("run100-r1-analyst.txt"), ref)
    assert ok is True
    assert fabricated == []


def test_run100_r2_passes_citation_check(tmp_path):
    """r2's only compound hit is a denial mention (line 25)."""
    ref = _make_ref_tree(tmp_path / "ref", _RUN100_REF_FILES)
    ok, fabricated = dispatch._t1_citation_check(
        _fixture("run100-r2-analyst.txt"), ref)
    assert ok is True
    assert fabricated == []


def test_run100_r3_passes_citation_check(tmp_path):
    """r3's three compound hits are all denial mentions."""
    ref = _make_ref_tree(tmp_path / "ref", _RUN100_REF_FILES)
    ok, fabricated = dispatch._t1_citation_check(
        _fixture("run100-r3-analyst.txt"), ref)
    assert ok is True
    assert fabricated == []


def test_run99_r2_still_blocked(tmp_path):
    """The control that must NOT flip: run-99 r2 line 9 uses the
    compound path as the source of a line-count fact — a real
    evidence citation, no denial word on the line."""
    ref = _make_ref_tree(tmp_path / "ref", _RUN99_REF_FILES)
    doc = _fixture("run99-r2-analyst.txt")
    ok, fabricated = dispatch._t1_citation_check(doc, ref)
    assert ok is False
    assert len(fabricated) == 1
    entry = fabricated[0]
    assert entry.startswith("ref/")
    line9 = doc.splitlines()[8]
    assert entry in line9
    # Line 9 uses the path as the source of a line-count fact and
    # carries no denial word — that is why it stays fabricated
    # (the no-denial-word property is locked by test_word_lists_locked
    # together with fabricated == [entry] here).
    assert "行数" in line9


def test_cited_lists_unchanged():
    """Extraction is untouched: the same cited counts as v83."""
    assert len(dispatch._t1_ref_citations(
        _fixture("run100-r1-analyst.txt"))) == 25
    assert len(dispatch._t1_ref_citations(
        _fixture("run100-r2-analyst.txt"))) == 25
    assert len(dispatch._t1_ref_citations(
        _fixture("run100-r3-analyst.txt"))) == 25
    assert len(dispatch._t1_ref_citations(
        _fixture("run99-r2-analyst.txt"))) == 15


# --- 2. exemption unit matrix (synthetic compound paths) ---


def _syn_ref(tmp_path):
    return _make_ref_tree(tmp_path / "ref", [
        "alpha-report.md", "alpha-report.json",
        "beta-report.md", "beta-report.json",
    ])


def test_denial_only_line_exempt(tmp_path):
    ref = _syn_ref(tmp_path)
    doc = ("说明：以下写法不存在，禁止引用：%s\n"
           "另见 ref/alpha-report.md。" % _SYN_A)
    ok, fabricated = dispatch._t1_citation_check(doc, ref)
    assert ok is True
    assert fabricated == []


def test_assertion_wins_tie(tmp_path):
    ref = _syn_ref(tmp_path)
    doc = "该写法不存在，但 %s 记的行数为 12。" % _SYN_A
    ok, fabricated = dispatch._t1_citation_check(doc, ref)
    assert ok is False
    assert fabricated == [_SYN_A]


def test_bare_mention_not_exempt(tmp_path):
    ref = _syn_ref(tmp_path)
    doc = "文中提到 %s 这种写法。" % _SYN_A
    ok, fabricated = dispatch._t1_citation_check(doc, ref)
    assert ok is False
    assert fabricated == [_SYN_A]


def test_assertion_only_line_blocked(tmp_path):
    ref = _syn_ref(tmp_path)
    doc = "%s 记的行数为 12。" % _SYN_A
    ok, fabricated = dispatch._t1_citation_check(doc, ref)
    assert ok is False
    assert fabricated == [_SYN_A]


def test_mixed_lines_one_asserting_blocks(tmp_path):
    """All-lines rule: one denial line cannot rescue another line
    that asserts the same path."""
    ref = _syn_ref(tmp_path)
    doc = ("注：%s 不存在，禁止引用。\n"
           "但 %s 记的行数为 12。" % (_SYN_A, _SYN_A))
    ok, fabricated = dispatch._t1_citation_check(doc, ref)
    assert ok is False
    assert fabricated == [_SYN_A]


def test_two_paths_one_denied_one_asserted(tmp_path):
    """Exemption is per path: the denied one drops out, the
    asserted one stays fabricated."""
    ref = _syn_ref(tmp_path)
    doc = ("注：%s 不存在，禁止引用。\n"
           "%s 记的行数为 12。" % (_SYN_A, _SYN_B))
    ok, fabricated = dispatch._t1_citation_check(doc, ref)
    assert ok is False
    assert fabricated == [_SYN_B]


@pytest.mark.parametrize("word", [
    "不存在", "禁止引用", "禁止", "被禁止", "不采纳", "缺失",
    "已删除", "不再出现", "不要引用", "不得引用", "不引用", "未引用",
])
def test_each_denial_word_exempts(tmp_path, word):
    ref = _syn_ref(tmp_path)
    doc = "注：该写法%s，请勿使用：%s。" % (word, _SYN_A)
    ok, fabricated = dispatch._t1_citation_check(doc, ref)
    assert ok is True, word
    assert fabricated == []


@pytest.mark.parametrize("word,frag", [
    ("行数", "记的行数为 5"),
    ("记为", "记为 5"),
    ("出处", "出处是该表"),
    ("来源", "来源是该表"),
    ("引自", "引自该表"),
    ("援引", "援引该表"),
])
def test_each_assertion_word_blocks_with_denial(tmp_path, word, frag):
    ref = _syn_ref(tmp_path)
    doc = "该写法不存在，但 %s %s。" % (_SYN_A, frag)
    ok, fabricated = dispatch._t1_citation_check(doc, ref)
    assert ok is False, word
    assert fabricated == [_SYN_A]


def test_bare_reference_words_do_not_assert(tmp_path):
    """引用 / 依据 / 存在 / 出现 are NOT assertion words: they occur
    in the real run-100 denial lines in non-assertive roles, so a
    denial line carrying them must still pass."""
    ref = _syn_ref(tmp_path)
    doc = ("注：该写法不存在，本文档分别引用两个独立路径；"
           "判定依据本轮提示词注入；两份真实文件分别存在；"
           "该写法不再出现：%s。" % _SYN_A)
    ok, fabricated = dispatch._t1_citation_check(doc, ref)
    assert ok is True
    assert fabricated == []


def test_word_lists_locked():
    assert dispatch._T1_MENTION_DENIAL_WORDS == (
        "不存在", "禁止引用", "禁止", "被禁止", "不采纳", "缺失",
        "已删除", "不再出现", "不要引用", "不得引用", "不引用", "未引用",
    )
    assert dispatch._T1_MENTION_ASSERTION_WORDS == (
        "行数", "记为", "出处", "来源", "引自", "援引",
    )


# --- 3. redo desensitization ---


def test_sanitize_real_rejection_has_zero_hits(tmp_path):
    """Acceptance: the redo text built from the real run-99
    rejection carries zero occurrences of the rejected string
    (the entry is extracted at runtime, never written out here),
    while the two real files stay named."""
    ref = _make_ref_tree(tmp_path / "ref", _RUN99_REF_FILES)
    doc = _fixture("run99-r2-analyst.txt")
    ok, fabricated = dispatch._t1_citation_check(doc, ref)
    assert ok is False
    entry = fabricated[0]
    reason = ("T1 文档引用了不存在的证据路径（编造）：\n"
              + dispatch._t1_fabricated_lines(fabricated, ref)
              + "\n请删除不存在的引用，只引用你见过的文件，或标注未验证")
    assert entry in reason
    sanitized = dispatch._t1_sanitize_redo_reason(reason)
    assert entry not in sanitized
    assert sanitized.count(dispatch._T1_REDO_POINTER) == 2
    assert "ref/platform-snapshot.txt" in sanitized
    assert "ref/platform-snapshot.json" in sanitized
    assert _compound_hit_lines(sanitized) == []


def test_sanitize_leaves_real_paths_untouched():
    reason = ("上次执行失败：引用 ref/sub/dir/file.txt 不存在；"
              "另见 ref/NO-SUCH-FILE.txt 与 ref/alpha-report.md。")
    assert dispatch._t1_sanitize_redo_reason(reason) == reason


def test_sanitize_empty_and_none():
    assert dispatch._t1_sanitize_redo_reason("") == ""
    assert dispatch._t1_sanitize_redo_reason(None) is None


def test_sanitize_synthetic_compound_forms():
    """Mirror the real fabricated-line format: the first half
    carries the `ref/` prefix, the "提取路径" half does not — both
    halves must be redacted."""
    for prefixed, bare in (
            ("ref/alpha-report.md/json", "alpha-report.md/json"),
            ("ref/alpha-report.md/.json", "alpha-report.md/.json"),
            ("ref/alpha-report.md/alpha-report.json",
             "alpha-report.md/alpha-report.json")):
        out = dispatch._t1_sanitize_redo_reason(
            "引用 %s；提取路径 %s；不存在" % (prefixed, bare))
        assert prefixed not in out
        assert bare not in out
        assert out.count(dispatch._T1_REDO_POINTER) == 2, prefixed


def test_sanitize_leaves_date_like_text_untouched():
    reason = "版本 2026.12/05 的说明。"
    assert dispatch._t1_sanitize_redo_reason(reason) == reason


def test_redo_feedback_wiring_in_source():
    """The three execution-failure entries into the redo prompt all
    pass through the sanitizer (source guard — the assembly itself
    lives inside _run_dispatch_inner)."""
    src = inspect.getsource(dispatch._run_dispatch_inner)
    assert src.count("_t1_sanitize_redo_reason(") == 3
    assert "_t1_sanitize_redo_reason(exec_fail_reason)" in src
    assert "_t1_sanitize_redo_reason(checklist_reason)" in src
    assert "_t1_sanitize_redo_reason(nocall_reason)" in src


# --- 4. reviewer grep requirement (acceptance only, gate stays OFF) ---


def test_reviewer_spec_states_no_shell_boundary():
    """v97 item 4 (run 100 resume-9): the reviewer no longer demands
    grep output it cannot produce (it has no shell -- the old
    '贴出 grep 核实' order is what produced the 396/795/1,566-char
    short tails). Its boundary is now explicit: no shell, never
    claim a grep run, verify against the driver-executed results in
    the draft, verdict first plus itemised issues. (Replaces
    test_reviewer_spec_requires_grep: the old expectation is
    inverted by this fix, not preserved.)"""
    spec = dispatch._MAF_ROLE_INSTRUCTIONS["reviewer"]
    assert "grep" in spec
    assert "没有 shell" in spec
    assert "不得声称已执行 grep" in spec
    assert "先给结论（通过/不通过）" in spec
    assert "不得只复述分析员的自查结论" in spec
    # The analyst spec is untouched by this change.
    assert "grep" not in dispatch._MAF_ROLE_INSTRUCTIONS["analyst"]


def test_reviewer_gate_still_off():
    assert dispatch._MAF_REVIEWER_GATE_ENABLED is False


# --- 5. regression guards: nothing else moved ---


def test_ref_path_regex_untouched():
    assert dispatch._REF_PATH_RE.pattern == (
        r"ref/([^\s`\"'\)）】（\]，。；：、,\n】]+)")


def test_fabricated_lines_format_unchanged():
    out = dispatch._t1_fabricated_lines(["ref/NO-SUCH-FILE.txt"])
    assert out == ("  - 引用 ref/NO-SUCH-FILE.txt；"
                   "提取路径 NO-SUCH-FILE.txt；不存在")


def test_citation_check_signature_extended_backward_compatible():
    """v97 item 2: the citation check takes an OPTIONAL third
    parameter (the instruction text, for the instruction-named
    exemption). The old two-arg call still works (the new parameter
    defaults to None); the signature is extended, not broken.
    (Replaces test_citation_check_signature_unchanged.)"""
    params = inspect.signature(dispatch._t1_citation_check).parameters
    assert list(params) == ["doc_text", "evidence_root", "instruction_text"]
    assert params["instruction_text"].default is None
