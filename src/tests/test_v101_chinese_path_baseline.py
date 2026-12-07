"""v101 Chinese-phrase-as-path + draft-write baseline protection
(run 100 fourteenth resume, observer report OBS-RUN100-RESUME14-20261207;
zero Token, zero model calls).

The fourteenth resume died failed (2026-12-07 00:51:25 CST, +423,371,
zero candidates). The terminal cause was a NEW driver-side gap, not an
analyst error (observer section 2):

  1. Chinese phrase executed as a path (HEAD, P0): the r1 analyst
     concatenated the Chinese phrase "参考基线路径" into a [算哈希]
     parameter and the executor ran it as a real path, returning
     "文件不存在" -- which the analyst cited as proof the baseline was
     missing, wrote a blocking report, and that report overwrote the
     root-path revision baseline. The placeholder narrow gap (v98/v99/
     v100: format-example literals + ellipsis literals + path-part
     literals) did not cover Chinese-phrase literals. Now, for the
     path-taking kinds only ([读文件]/[算哈希]/[制夹具]), a path part
     carrying CJK characters or an internal space is a placeholder:
     skipped, never executed, no "文件不存在" result to cite.
  2. Draft writes overwrite baselines (HEAD, P0): the v100 archive
     protection only covers the archive step, not in-round draft
     writes -- and the archive step had deliberately LEFT the
     instruction-named baseline at the workdir root so the analyst
     could read it, which is exactly where the new round's filled
     draft then wrote (dace61a5 -> a481520d). Now every MAF draft
     write resolves through _maf_draft_write_target: when the target
     already exists AND the run instruction names it as a standalone
     workdir-root path, the write is redirected into the current
     round's archive subdirectory (archive-before-run<id>/round-<NN>/),
     so the baseline survives the round.

Run: pytest -q src/tests/test_v101_chinese_path_baseline.py
"""

import hashlib
import os
import sys
import tempfile
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_CANDIDATE_ROOT = _HERE.parent.parent
sys.path.insert(0, str(_CANDIDATE_ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="v101-test-"))
os.environ["ONE_DB"] = str(_TMP / "one.db")
os.environ["ONE_ENABLE_AI"] = "yes"
os.environ["ONE_FUSED_DIR"] = str(_HERE / "fake-fused")
os.environ["ONE_TOKEN"] = ""

from src import db as _db  # noqa: E402
from src import dispatch  # noqa: E402

_db.init()

_AGENTS = [
    {"name": "analyst", "model": "m-analyst",
     "instructions": "你是分析员：直接写文档正文。"},
    {"name": "reviewer", "model": "m-reviewer",
     "instructions": "你是复核员：检查分析是否完整。"},
]

_BASELINE_NAME = "task-907-maf-sequential-analyst-filled-r1.txt"
_REFERENCE_REL = "archive-before-run100/task-907-maf-sequential-analyst-filled-r3.txt"
_BASELINE_LINES = [
    "基线稿第 %03d 行：内容哈希豁免定义，围栏字符之外的全部内容均参与哈希。"
    % i for i in range(1, 6)]
# The fourteenth resume's revision baseline, verbatim (16,393 bytes in
# production; here a short stand-in with the same name + md5 role).
_DACE61A5_TEXT = "修订基线 dace61a5：第十三次续跑 r1 回填稿，119 行，TC 6 条。\n"


def _make_roots(tmp_path):
    """A fake repo root (with src/) and a fake task workdir holding
    the reference baseline + the revision baseline at root + the
    current round's archive subdirectory (round-14). Returns
    (repo_root, workdir)."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "dispatch.py").write_text(
        "def _maf_execute_read_requests():\n    pass\n", encoding="utf-8")
    wd = tmp_path / "task-907"
    arch = wd / _REFERENCE_REL
    arch.parent.mkdir(parents=True)
    arch.write_text("\n".join(_BASELINE_LINES) + "\n", encoding="utf-8")
    (wd / _BASELINE_NAME).write_text(_DACE61A5_TEXT, encoding="utf-8")
    (wd / "archive-before-run100" / "round-14").mkdir(parents=True)
    return repo, wd


def _instruction_naming_baseline():
    return ("修订基线是工作目录根路径 %s（16,393 字节，119 行，"
            "md5 dace61a5），以它为准重写。" % _BASELINE_NAME)


# ================= item 1: Chinese phrase as path =================

def test_cjk_phrase_is_placeholder_hash():
    """The resume-14 head cause, verbatim: the r1 analyst's
    [算哈希:参考基线路径] must be a placeholder, never executed
    (v100 base: False -- executed as a real path, returned
    "文件不存在", and the analyst cited it as proof the baseline
    was missing)."""
    assert dispatch._maf_is_placeholder_spec("算哈希", "参考基线路径") is True


def test_cjk_phrase_is_placeholder_read():
    """[读文件:中文短语] is the same shape (a Chinese phrase as the
    path) and must also be a placeholder."""
    assert dispatch._maf_is_placeholder_spec("读文件", "中文短语") is True


def test_cjk_path_with_range_is_placeholder():
    """A CJK path carrying a range suffix is still a phrase, not a
    path ([读文件:参考基线路径:1-50] -- the path part is the phrase)."""
    assert dispatch._maf_is_placeholder_spec(
        "读文件", "参考基线路径:1-50") is True


def test_cjk_fixture_paths_are_placeholder():
    """[制夹具] carries two paths; a CJK phrase in either one names
    no real fixture (the format example "A路径:B路径" is already
    caught by the exact-pair test; a real phrase in one side must
    also be caught)."""
    assert dispatch._maf_is_placeholder_spec(
        "制夹具", "参考基线路径:另一路径") is True
    assert dispatch._maf_is_placeholder_spec(
        "制夹具", "ref/A.txt:中文路径") is True


def test_space_in_path_is_placeholder():
    """A path part with an internal space is a phrase, not a file
    path (real paths in this system carry no spaces)."""
    assert dispatch._maf_is_placeholder_spec("读文件", "my file.txt") is True
    assert dispatch._maf_is_placeholder_spec("算哈希", "基线 文件.txt") is True


def test_real_paths_still_execute():
    """Real ASCII paths are NOT placeholders -- the fix must not
    swallow the reads the analyst actually needs (the 14th resume's
    r2/r3 [算哈希] calls on the reference baseline returned the
    correct 2c2484c1... value)."""
    assert dispatch._maf_is_placeholder_spec(
        "算哈希", "archive-before-run100/task-907-maf-sequential-analyst-filled-r3.txt"
    ) is False
    assert dispatch._maf_is_placeholder_spec(
        "读文件", "task-907-maf-sequential-analyst-filled-r1.txt:1-119"
    ) is False
    assert dispatch._maf_is_placeholder_spec(
        "制夹具", "ref/A.txt:ref/B.txt") is False
    assert dispatch._maf_is_placeholder_spec(
        "读文件", "ref/RUN96-T1-R2-REPAIRED.txt:1-50") is False


def test_search_cjk_pattern_still_real():
    """Scoping: the CJK check applies to the PATH-taking kinds only.
    A [搜:...] pattern may legitimately be Chinese text (searching
    source for a Chinese string), so it must NOT be a placeholder."""
    assert dispatch._maf_is_placeholder_spec("搜", "参考基线路径") is False
    assert dispatch._maf_is_placeholder_spec("搜", "内容哈希") is False


def test_existing_placeholders_unchanged():
    """Regression: the v96/v98/v99/v100 placeholder shapes still
    hold (format-example literals, bare ellipsis literals, path-part
    literals)."""
    assert dispatch._maf_is_placeholder_spec("算哈希", "path") is True
    assert dispatch._maf_is_placeholder_spec("读文件", "path:start-end") is True
    assert dispatch._maf_is_placeholder_spec("读文件", "...:1-50") is True
    assert dispatch._maf_is_placeholder_spec("读文件", "…") is True
    assert dispatch._maf_is_placeholder_spec("搜", "pattern") is True


def test_executor_skips_cjk_hash_no_result(tmp_path):
    """Executor level: a CJK [算哈希] request produces NO result
    string and an audit entry executed=False, reason="placeholder"
    -- so the analyst has no "文件不存在" execution result to cite
    (v100 base: executed, returned "文件不存在")."""
    repo, wd = _make_roots(tmp_path)
    results, audit = dispatch._maf_execute_read_requests(
        [("算哈希", "参考基线路径")], str(repo), workdir=str(wd))
    assert results == []
    assert len(audit) == 1
    assert audit[0]["executed"] is False
    assert audit[0]["reason"] == "placeholder"
    assert audit[0]["kind"] == "算哈希"
    assert audit[0]["spec"] == "参考基线路径"


def test_executor_real_hash_still_executes(tmp_path):
    """Executor level regression: a real [算哈希] request still
    executes and returns the content hash (the reference baseline
    convention: lines joined with "\\n", no trailing newline)."""
    repo, wd = _make_roots(tmp_path)
    lines = _BASELINE_LINES
    expected = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    results, audit = dispatch._maf_execute_read_requests(
        [("算哈希", _REFERENCE_REL)], str(repo), workdir=str(wd))
    assert len(results) == 1
    assert expected in results[0]
    assert audit[0]["executed"] is True
    # And a CJK request alongside a real one: only the real one runs.
    results2, audit2 = dispatch._maf_execute_read_requests(
        [("算哈希", "参考基线路径"), ("算哈希", _REFERENCE_REL)],
        str(repo), workdir=str(wd))
    assert len(results2) == 1
    assert expected in results2[0]
    assert sum(1 for a in audit2 if a["executed"]) == 1
    assert sum(1 for a in audit2 if not a["executed"]) == 1


# ================= item 2: draft writes must not overwrite baselines =================

def test_draft_write_redirects_baseline_to_round_dir(tmp_path):
    """The resume-14 head cause, verbatim at the helper level: a
    draft write to an instruction-named baseline that already exists
    at the workdir root is redirected into the current round's
    archive subdirectory, and the baseline's md5 is unchanged
    (v100 base: no such helper -- the write went to root and
    dace61a5 became a481520d)."""
    repo, wd = _make_roots(tmp_path)
    baseline = wd / _BASELINE_NAME
    before = hashlib.md5(baseline.read_bytes()).hexdigest()
    target, display = dispatch._maf_draft_write_target(
        wd, _BASELINE_NAME, _instruction_naming_baseline())
    assert target == (wd / "archive-before-run100" / "round-14" / _BASELINE_NAME)
    assert display == "archive-before-run100/round-14/" + _BASELINE_NAME
    target.write_text("ROUND-ONE BLOCKING REPORT", encoding="utf-8")
    assert hashlib.md5(baseline.read_bytes()).hexdigest() == before
    assert baseline.read_text(encoding="utf-8") == _DACE61A5_TEXT


def test_draft_write_two_consecutive_rounds_baseline_survives(tmp_path):
    """Two consecutive rounds (the v101 acceptance): after the
    archive step creates round-15 and the next round's draft writes
    to the same baseline name, the baseline is still unchanged and
    BOTH rounds' drafts are preserved in their own round dirs
    (v100 base: the second write overwrote the first at root)."""
    repo, wd = _make_roots(tmp_path)
    baseline = wd / _BASELINE_NAME
    before = hashlib.md5(baseline.read_bytes()).hexdigest()
    instr = _instruction_naming_baseline()
    t1, _ = dispatch._maf_draft_write_target(wd, _BASELINE_NAME, instr)
    t1.write_text("ROUND-ONE BLOCKING REPORT", encoding="utf-8")
    # Simulate the next round's archive step creating round-15.
    (wd / "archive-before-run100" / "round-15").mkdir()
    t2, _ = dispatch._maf_draft_write_target(wd, _BASELINE_NAME, instr)
    assert t2 == (wd / "archive-before-run100" / "round-15" / _BASELINE_NAME)
    t2.write_text("ROUND-TWO BLOCKING REPORT", encoding="utf-8")
    assert hashlib.md5(baseline.read_bytes()).hexdigest() == before
    assert (wd / "archive-before-run100" / "round-14" / _BASELINE_NAME
            ).read_text(encoding="utf-8") == "ROUND-ONE BLOCKING REPORT"
    assert (wd / "archive-before-run100" / "round-15" / _BASELINE_NAME
            ).read_text(encoding="utf-8") == "ROUND-TWO BLOCKING REPORT"


def test_draft_write_non_baseline_stays_at_root(tmp_path):
    """A draft whose name the instruction does NOT name writes at
    the workdir root as before (the redirect only fires on an
    instruction-named baseline)."""
    repo, wd = _make_roots(tmp_path)
    target, display = dispatch._maf_draft_write_target(
        wd, "task-907-maf-sequential-analyst-filled-r2.txt",
        _instruction_naming_baseline())
    assert target == wd / "task-907-maf-sequential-analyst-filled-r2.txt"
    assert display == "task-907-maf-sequential-analyst-filled-r2.txt"


def test_draft_write_no_protected_text_no_redirect(tmp_path):
    """Without protected text there is nothing to protect: the write
    goes to root (backward compatible for callers that pass none)."""
    repo, wd = _make_roots(tmp_path)
    target, display = dispatch._maf_draft_write_target(
        wd, _BASELINE_NAME, None)
    assert target == wd / _BASELINE_NAME
    assert display == _BASELINE_NAME


def test_draft_write_nonexistent_baseline_first_write_at_root(tmp_path):
    """A baseline name that does not exist yet is a first write, not
    an overwrite: it goes to root (the guard only fires when the
    target file already exists)."""
    repo, wd = _make_roots(tmp_path)
    name = "task-907-maf-sequential-analyst-filled-r9.txt"
    instr = _instruction_naming_baseline() + " 另见根路径 %s。" % name
    target, display = dispatch._maf_draft_write_target(wd, name, instr)
    assert target == wd / name
    assert display == name


def test_draft_write_round_numbering_is_numeric(tmp_path):
    """The redirect picks the CURRENT round dir by numeric round
    number, not lexicographic order (round-10 beats round-9).
    Built on a minimal workdir (no round-14 present) so the
    comparison is purely round-9 vs round-10."""
    wd = tmp_path / "task-907"
    (wd / "archive-before-run100" / "round-9").mkdir(parents=True)
    (wd / "archive-before-run100" / "round-10").mkdir(parents=True)
    (wd / _BASELINE_NAME).write_text(_DACE61A5_TEXT, encoding="utf-8")
    target, _ = dispatch._maf_draft_write_target(
        wd, _BASELINE_NAME, _instruction_naming_baseline())
    assert target.parent.name == "round-10"


def test_fillin_redirects_filled_draft_off_baseline(monkeypatch, tmp_path):
    """End to end, the resume-14 scenario verbatim: the workdir root
    holds the revision baseline (dace61a5) named by the instruction,
    the archive step has created round-14, and the r1 analyst's
    draft carries a real read plus the CJK [算哈希:参考基线路径]
    marker. The fill-in must (a) skip the CJK hash (no
    "文件不存在" result), (b) write the filled draft into
    round-14/ (not over the baseline), and (c) leave the baseline
    byte-identical. (v100 base: the filled draft overwrote the
    baseline at root.)"""
    repo, wd = _make_roots(tmp_path)
    baseline = wd / _BASELINE_NAME
    before = hashlib.md5(baseline.read_bytes()).hexdigest()
    draft = ("## 草稿\n\n基线内容：[读文件:%s:1-3]。\n"
             "基线哈希：[算哈希:参考基线路径]。\n结论：待填。\n" % _REFERENCE_REL)
    res = {"outputs": [
        {"agent": "analyst", "text": draft,
         "usage": {"total_tokens": 100, "completion_tokens": 100}},
        {"agent": "reviewer", "text": "复核：通过。",
         "usage": {"total_tokens": 50, "completion_tokens": 50}},
    ]}

    def _fake_ask(prompt, model=None, project_id=None, role=None, **kw):
        if role == "reviewer":
            return "复核：通过。", 5
        # The analyst fills the real read and honestly marks the
        # CJK hash "未核实" (no driver result exists for it).
        filled = ("## 草稿\n\n基线内容：见附录原文。\n"
                  "基线哈希：未核实（驱动未执行该中文短语请求）。\n"
                  "结论：已填。\n" + ("补字" * 200))
        return filled, 10

    monkeypatch.setattr(dispatch.gateway, "ask", _fake_ask)
    info, note, used = dispatch._maf_fillin_analyst_markers(
        res, _AGENTS, 104, 907, "sequential", str(wd), 1,
        protected_text=_instruction_naming_baseline())
    assert info is not None
    assert info["requests_executed"] == 1
    assert info["placeholders_skipped"] == 1
    assert info["file"] == ("archive-before-run100/round-14/" + _BASELINE_NAME)
    # (a) the baseline at root is byte-identical.
    assert hashlib.md5(baseline.read_bytes()).hexdigest() == before
    assert baseline.read_text(encoding="utf-8") == _DACE61A5_TEXT
    # (b) the filled draft landed in round-14/ with the appendix.
    filled_file = wd / "archive-before-run100" / "round-14" / _BASELINE_NAME
    filled_text = filled_file.read_text(encoding="utf-8")
    assert "附录·驱动回填原文" in filled_text
    assert "基线稿第 001 行" in filled_text
    assert "文件不存在" not in filled_text
    # (c) the audit records the CJK hash as a skipped placeholder.
    import json as _json
    audit = _json.loads(
        (wd / "task-907-ondemand-reads-analyst-r1.json"
         ).read_text(encoding="utf-8"))
    cjk = [a for a in audit["requests"] if a.get("spec") == "参考基线路径"]
    assert len(cjk) == 1
    assert cjk[0]["executed"] is False
    assert cjk[0]["reason"] == "placeholder"
    # The unfilled original + reviewer files are not baselines, so
    # they still land at the workdir root as before.
    assert (wd / "task-907-maf-sequential-analyst-unfilled-r1.txt").exists()
    assert (wd / "task-907-maf-sequential-reviewer-unfilled-r1.txt").exists()


def test_fillin_without_protected_text_writes_at_root(monkeypatch, tmp_path):
    """Without protected text the fill-in keeps the pre-v101 layout
    (filled draft at the workdir root) -- the redirect is opt-in by
    the instruction, not a layout change."""
    repo, wd = _make_roots(tmp_path)
    draft = ("## 草稿\n\n基线内容：[读文件:%s:1-3]。\n结论：待填。\n"
             % _REFERENCE_REL)
    res = {"outputs": [
        {"agent": "analyst", "text": draft,
         "usage": {"total_tokens": 100, "completion_tokens": 100}},
        {"agent": "reviewer", "text": "复核：通过。",
         "usage": {"total_tokens": 50, "completion_tokens": 50}},
    ]}

    def _fake_ask(prompt, model=None, project_id=None, role=None, **kw):
        if role == "reviewer":
            return "复核：通过。", 5
        return draft + "\n已填。\n" + ("补字" * 200), 10

    monkeypatch.setattr(dispatch.gateway, "ask", _fake_ask)
    info, note, used = dispatch._maf_fillin_analyst_markers(
        res, _AGENTS, 104, 907, "sequential", str(wd), 1)
    assert info is not None
    assert info["file"] == _BASELINE_NAME
    assert (wd / _BASELINE_NAME).read_text(encoding="utf-8") != _DACE61A5_TEXT
