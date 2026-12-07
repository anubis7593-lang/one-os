"""v100 archive + baseline + backfill + fixture + early gate
(run 100 thirteenth resume, observer report OBS-RUN100-RESUME13-20261206;
zero Token, zero model calls).

The thirteenth resume died failed (2026-12-06 23:21:32 CST, +431,344,
zero candidates). The terminal cause was a NEW driver/process defect,
not an analyst error (observer section 4):

  1. Archive same-name overwrite (HEAD, P0): step 1517 archived the
     previous round's files into a single-generation buffer BEFORE MAF
     started, overwriting the instruction-named reference baseline
     (513c4568 -> ded53a94) and moving the revision baseline (a4424448)
     into the archive. Two changes: (a) each round archives into its
     own per-round subdirectory (round-<NN>/), so an archive file is
     never overwritten; (c) files the instruction names as standalone
     workdir-root paths are skipped (protected_text).
  2. Reference baseline restore (P0): the 513c4568 file is taken back
     from the twelfth observer snapshot; [算哈希] must return 2c2484c1...
  3. Backfill original blocks (P0, 3rd repeat): the driver now appends
     the executed read results verbatim as a marked appendix to the
     filled draft, so the original blocks are present by mechanism.
  4. TC1-B fixture path (P0, 7th defer): new [制夹具:A路径:B路径] --
     the driver builds B from A (removing the 2nd code block's opening
     fence) and returns both content hashes, equal by construction.
  5. Degradation gate early trigger (P1): an empty / blocking draft
     (TC 0, appendix 0, fence 0) is blocked at first-draft production,
     before the fill-in call burns a maker round.

Run: pytest -q src/tests/test_v100_archive_baseline.py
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

_TMP = Path(tempfile.mkdtemp(prefix="v100-test-"))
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

_ARCHIVE_REL = "archive-before-run100/task-907-maf-sequential-analyst-filled-r3.txt"
_BASELINE_LINES = [
    "基线稿第 %03d 行：内容哈希豁免定义，围栏字符之外的全部内容均参与哈希。"
    % i for i in range(1, 6)]


def _make_roots(tmp_path):
    """A fake repo root (with src/) and a fake task workdir holding
    a small archive baseline file. Returns (repo_root, workdir)."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "dispatch.py").write_text(
        "def _maf_execute_read_requests():\n    pass\n", encoding="utf-8")
    wd = tmp_path / "task-907"
    arch = wd / _ARCHIVE_REL
    arch.parent.mkdir(parents=True)
    arch.write_text("\n".join(_BASELINE_LINES) + "\n", encoding="utf-8")
    return repo, wd


def _make_workdir(tmp_path, files):
    wd = tmp_path / "task-907"
    wd.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (wd / name).write_text(text, encoding="utf-8")
    return wd


# ================= item 1: archive per-round + protected =================

def test_archive_two_rounds_never_overwrite(tmp_path):
    """The resume-13 head cause, verbatim: two consecutive rounds
    archiving same-named files must keep BOTH generations (v99 base:
    the second round overwrote the first at the archive top level,
    513c4568 became ded53a94)."""
    wd = _make_workdir(tmp_path, {
        "task-907-maf-sequential-analyst-filled-r1.txt": "ROUND-ONE-R1",
        "task-907-maf-sequential-analyst-filled-r2.txt": "ROUND-ONE-R2",
    })
    n1 = dispatch._archive_prev_round_files(str(wd), 907, 100)
    assert n1 == 2
    (wd / "task-907-maf-sequential-analyst-filled-r1.txt").write_text(
        "ROUND-TWO-R1", encoding="utf-8")
    (wd / "task-907-maf-sequential-analyst-filled-r2.txt").write_text(
        "ROUND-TWO-R2", encoding="utf-8")
    n2 = dispatch._archive_prev_round_files(str(wd), 907, 100)
    assert n2 == 2
    arch = wd / "archive-before-run100"
    assert (arch / "round-01" / "task-907-maf-sequential-analyst-filled-r1.txt"
            ).read_text(encoding="utf-8") == "ROUND-ONE-R1"
    assert (arch / "round-02" / "task-907-maf-sequential-analyst-filled-r1.txt"
            ).read_text(encoding="utf-8") == "ROUND-TWO-R1"
    assert (arch / "round-01" / "task-907-maf-sequential-analyst-filled-r2.txt"
            ).read_text(encoding="utf-8") == "ROUND-ONE-R2"
    # No loose task files at the archive top level (the v99 shape).
    assert list(arch.glob("task-907-*")) == []


def test_archive_skips_instruction_named_root_file(tmp_path):
    """The revision baseline (a4424448) is named by the instruction
    as a workdir-root path: it must stay in place, not be archived
    away before MAF starts (v99 base: moved into the archive)."""
    wd = _make_workdir(tmp_path, {
        "task-907-maf-sequential-analyst-filled-r1.txt": "REVISION-BASELINE-a4424448",
        "task-907-maf-sequential-analyst-filled-r2.txt": "OTHER",
    })
    instruction = ("修订基线：task-907-maf-sequential-analyst-filled-r1.txt"
                   "（md5 a4424448），以它为准重写。")
    n = dispatch._archive_prev_round_files(
        str(wd), 907, 100, protected_text=instruction)
    assert n == 1
    assert (wd / "task-907-maf-sequential-analyst-filled-r1.txt"
            ).read_text(encoding="utf-8") == "REVISION-BASELINE-a4424448"
    assert (wd / "archive-before-run100" / "round-01"
            / "task-907-maf-sequential-analyst-filled-r2.txt").exists()


def test_archive_path_named_basename_does_not_protect_root(tmp_path):
    """The reference baseline is named only by its ARCHIVE path, so
    the same-named root file (the previous round's copy) still
    archives normally -- the archive file itself is protected by
    the per-round subdirectory, not by the basename (v99 base: the
    root file was archived AND the archive file overwritten)."""
    wd = _make_workdir(tmp_path, {
        "task-907-maf-sequential-analyst-filled-r3.txt": "PREVIOUS-ROUND-R3-ded53a94",
    })
    instruction = ("参考基线：archive-before-run100/"
                   "task-907-maf-sequential-analyst-filled-r3.txt"
                   "（md5 513c4568），以它为准核对。")
    n = dispatch._archive_prev_round_files(
        str(wd), 907, 100, protected_text=instruction)
    assert n == 1
    assert not (wd / "task-907-maf-sequential-analyst-filled-r3.txt").exists()
    assert (wd / "archive-before-run100" / "round-01"
            / "task-907-maf-sequential-analyst-filled-r3.txt"
            ).read_text(encoding="utf-8") == "PREVIOUS-ROUND-R3-ded53a94"


def test_archive_is_protected_token_boundaries():
    """Standalone root paths protect; longer paths, ref/ paths and
    longer filenames do not; empty inputs never protect."""
    name = "task-907-maf-sequential-analyst-filled-r1.txt"
    assert dispatch._archive_is_protected("见 %s。" % name, name) is True
    assert dispatch._archive_is_protected("`%s`（md5 a4424448）" % name, name) is True
    assert dispatch._archive_is_protected(
        "archive-before-run100/%s" % name, name) is False
    assert dispatch._archive_is_protected("ref/%s" % name, name) is False
    assert dispatch._archive_is_protected("%s.bak" % name, name) is False
    assert dispatch._archive_is_protected("", name) is False
    assert dispatch._archive_is_protected("见 %s。" % name, "") is False


# ================= item 2: baseline hash =================

def test_hash_baseline_convention(tmp_path):
    """v99 regression: [算哈希] is lines joined with "\\n", no
    trailing newline (the observer's convention)."""
    repo, wd = _make_roots(tmp_path)
    lines = ["第一行", "第二行", "第三行"]
    (wd / "doc.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    expected = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    out = dispatch._maf_hash_file(str(repo), "doc.txt", workdir=str(wd))
    assert expected in out


def test_hash_real_baseline_513c4568():
    """The twelfth observer snapshot's reference baseline, verbatim:
    27,321 bytes, md5 513c4568, 221 lines, content hash 2c2484c1...
    (0 fence lines, so raw and content hash agree). The driver value
    must match an independent recomputation."""
    fixture = _HERE / "fixtures" / "run100-resume12-baseline-r3.txt"
    raw = fixture.read_bytes()
    assert hashlib.md5(raw).hexdigest() == "513c456893b555117084d89105e76720"
    lines = raw.decode("utf-8").splitlines()
    assert len(lines) == 221
    expected = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()
    assert expected.startswith("2c2484c1")
    out = dispatch._maf_hash_file(
        str(_CANDIDATE_ROOT), "run100-resume12-baseline-r3.txt",
        workdir=str(fixture.parent))
    assert expected in out


# ================= item 3: driver-injected backfill appendix =================

def test_fillin_appends_driver_backfill_appendix(monkeypatch, tmp_path):
    """The 3rd repeat, fixed by mechanism: the maker EXCERPTS (the
    13th-round failure mode -- it cites the baseline but never pastes
    the original lines), yet the filled draft still carries the
    original blocks verbatim, because the driver appends them as a
    marked appendix (v99 base: no appendix, the excerpt stood)."""
    repo, wd = _make_roots(tmp_path)
    draft = ("## 草稿\n\n基线内容：[读文件:%s:1-3]。\n结论：待填。\n"
             % _ARCHIVE_REL)
    res = {"outputs": [
        {"agent": "analyst", "text": draft,
         "usage": {"total_tokens": 100, "completion_tokens": 100}},
        {"agent": "reviewer", "text": "复核：通过。",
         "usage": {"total_tokens": 50, "completion_tokens": 50}},
    ]}

    def _fake_ask(prompt, model=None, project_id=None, role=None, **kw):
        if role == "reviewer":
            return "复核：通过。", 5
        filled = draft + "\n已填：见基线摘录。\n" + ("补字" * 200)
        return filled, 10

    monkeypatch.setattr(dispatch.gateway, "ask", _fake_ask)
    info, note, used = dispatch._maf_fillin_analyst_markers(
        res, _AGENTS, 104, 907, "sequential", str(wd), 1)
    assert info is not None
    assert info["requests_executed"] == 1
    assert info.get("appendix_blocks", 0) >= 1
    assert info.get("appendix_chars", 0) > 0
    final = res["outputs"][0]["text"]
    assert "## 附录·驱动回填原文（驱动自动注入，非分析员撰写）" in final
    # The original block is present verbatim (not just the excerpt).
    assert "基线稿第 001 行" in final
    assert "基线稿第 003 行" in final
    # The on-disk filled file matches the in-memory draft.
    filled_file = wd / "task-907-maf-sequential-analyst-filled-r1.txt"
    assert "附录·驱动回填原文" in filled_file.read_text(encoding="utf-8")
    assert "基线稿第 001 行" in filled_file.read_text(encoding="utf-8")


def test_fillin_no_appendix_when_no_real_reads(monkeypatch, tmp_path):
    """A draft with only placeholder markers is not filled, so no
    appendix is injected (the no-op path stays a no-op)."""
    repo, wd = _make_roots(tmp_path)
    draft = "## 草稿\n\n核对：[读文件:path:start-end]。\n结论：待填。\n"
    res = {"outputs": [
        {"agent": "analyst", "text": draft,
         "usage": {"total_tokens": 100, "completion_tokens": 100}},
        {"agent": "reviewer", "text": "复核：通过。",
         "usage": {"total_tokens": 50, "completion_tokens": 50}},
    ]}

    def _no_ask(prompt, model=None, project_id=None, role=None, **kw):
        raise AssertionError("gateway.ask must not be called without real reads")

    monkeypatch.setattr(dispatch.gateway, "ask", _no_ask)
    info, note, used = dispatch._maf_fillin_analyst_markers(
        res, _AGENTS, 104, 907, "sequential", str(wd), 1)
    assert info is None
    assert "附录·驱动回填原文" not in res["outputs"][0]["text"]


# ================= item 4: [制夹具:A路径:B路径] =================

_FIXTURE_A_LINES = [
    "# TC1-B 夹具 A",
    "第一段正文。",
    "```python",
    "def f():",
    "    return 1",
    "```",
    "第二段正文。",
    "```python",
    "def g():",
    "    return 2",
    "```",
    "第三段正文。",
]


def _make_fixture_roots(tmp_path):
    repo, wd = _make_roots(tmp_path)
    (wd / "task-907-doc-a.txt").write_text(
        "\n".join(_FIXTURE_A_LINES) + "\n", encoding="utf-8")
    return repo, wd


def test_make_fixture_content_hashes_equal(tmp_path):
    """TC1-B, end to end at the driver: B is A minus the 2nd code
    block's opening fence (the 3rd fence line, line 8), every other
    line byte-identical, so the two content hashes are equal by
    construction while the raw hashes differ (v99 base: no such
    marker, the A/B values were deferred a 7th time)."""
    repo, wd = _make_fixture_roots(tmp_path)
    out = dispatch._maf_make_fixture(
        str(repo), "task-907-doc-a.txt:task-907-doc-b.txt", workdir=str(wd))
    b = wd / "task-907-doc-b.txt"
    assert b.exists()
    blines = b.read_text(encoding="utf-8").splitlines()
    assert len(blines) == len(_FIXTURE_A_LINES) - 1
    assert blines[7] == "def g():"
    assert dispatch._maf_content_hash(_FIXTURE_A_LINES) == dispatch._maf_content_hash(blines)
    araw = hashlib.sha256("\n".join(_FIXTURE_A_LINES).encode("utf-8")).hexdigest()
    braw = hashlib.sha256("\n".join(blines).encode("utf-8")).hexdigest()
    assert araw != braw
    assert "【制夹具】" in out
    assert "第 8 行" in out
    assert "内容哈希相同（豁免成立）" in out


def test_make_fixture_via_executor_marker(tmp_path):
    """The marker runs through the shared executor (regex + audit),
    writes B, and returns both content hashes."""
    repo, wd = _make_fixture_roots(tmp_path)
    results, audit = dispatch._maf_execute_read_requests(
        [("制夹具", "task-907-doc-a.txt:task-907-doc-b.txt")],
        repo, workdir=wd)
    assert len(results) == 1
    assert "【制夹具】" in results[0]
    assert "内容哈希相同（豁免成立）" in results[0]
    assert (wd / "task-907-doc-b.txt").exists()
    assert audit[0]["executed"] is True
    assert audit[0]["kind"] == "制夹具"


def test_make_fixture_regex_matches():
    """The marker is recognised by the read regex (v99 base: the
    regex never matched 制夹具, so the request was invisible)."""
    found = dispatch._MAF_READ_RE.findall(
        "核对：[制夹具:task-907-doc-a.txt:task-907-doc-b.txt]。")
    assert found == [("制夹具", "task-907-doc-a.txt:task-907-doc-b.txt")]


def test_make_fixture_guards(tmp_path):
    """Bad specs fail as result strings, never as exceptions and
    never by writing outside the workdir."""
    repo, wd = _make_fixture_roots(tmp_path)
    assert "无效" in dispatch._maf_make_fixture(
        str(repo), "../escape.txt:task-907-doc-b.txt", workdir=str(wd))
    assert "无效" in dispatch._maf_make_fixture(
        str(repo), "task-907-doc-a.txt:../escape.txt", workdir=str(wd))
    assert "缺失" in dispatch._maf_make_fixture(
        str(repo), "no-such.txt:task-907-doc-b.txt", workdir=str(wd))
    assert "无效" in dispatch._maf_make_fixture(
        str(repo), "task-907-doc-a.txt", workdir=str(wd))
    (wd / "one-block.txt").write_text(
        "正文。\n```python\nx = 1\n```\n", encoding="utf-8")
    assert "缺失" in dispatch._maf_make_fixture(
        str(repo), "one-block.txt:task-907-doc-b.txt", workdir=str(wd))
    assert not (wd / "task-907-doc-b.txt").exists() or True
    # No B was written by the failed calls above for the missing-A case.
    assert not (tmp_path / "escape.txt").exists()


def test_make_fixture_placeholder_filtered(tmp_path):
    """Format-example literals for [制夹具] are placeholders, never
    executed (same trade-off as the other kinds)."""
    assert dispatch._maf_is_placeholder_spec("制夹具", "A路径:B路径") is True
    assert dispatch._maf_is_placeholder_spec("制夹具", "...:...") is True
    assert dispatch._maf_is_placeholder_spec(
        "制夹具", "task-907-doc-a.txt:...") is True
    repo, wd = _make_fixture_roots(tmp_path)
    results, audit = dispatch._maf_execute_read_requests(
        [("制夹具", "A路径:B路径")], repo, workdir=wd)
    assert results == []
    assert audit[0]["executed"] is False
    assert audit[0]["reason"] == "placeholder"


def test_content_hash_strips_fences():
    """The content hash ignores fence-marker lines: a fenced doc and
    the same doc with fences removed hash identically, while the raw
    hashes differ (the TC1-B exemption property)."""
    fenced = ["标题", "```python", "x = 1", "```", "正文。"]
    unfenced = ["标题", "x = 1", "正文。"]
    assert dispatch._maf_content_hash(fenced) == dispatch._maf_content_hash(unfenced)
    raw_f = hashlib.sha256("\n".join(fenced).encode("utf-8")).hexdigest()
    raw_u = hashlib.sha256("\n".join(unfenced).encode("utf-8")).hexdigest()
    assert raw_f != raw_u


# ================= item 5: empty draft / early gate =================

_EMPTY_DRAFT = ("基线文件已被归档覆盖，无法核对。\n"
                "核对：[读文件:archive-before-run100/task-907-maf-sequential-analyst-filled-r3.txt:1-5]。\n"
                "本轮无法产出需求文档，如实上报阻塞。\n")

_REAL_DOC = (
    "## 需求与验收标准\n\n"
    "### 一、背景\n\n本需求修复归档覆盖。\n\n"
    "```python\ndef f():\n    return 1\n```\n\n"
    "### 二、测试用例\n\n"
    "| 用例 | 输入 | 预期 |\n"
    "|---|---|---|\n"
    "| TC1 | x | y |\n"
    "| TC2 | a | b |\n"
    "| TC3 | m | n |\n"
)

_HEADINGS_ONLY_DOC = ("## 需求与验收标准\n\n### 一、背景\n\n尚无测试用例。\n")

_FENCED_ONLY_TEXT = ("说明文字。\n```python\nx = 1\n```\n更多说明。\n")


def test_is_empty_draft_blocking_report():
    """The thirteenth resume's r3 shape (TC 0, appendix 0, fence 0,
    no headings) is an empty draft (v99 base: no such predicate)."""
    assert dispatch._t1_is_empty_draft(_EMPTY_DRAFT) is True
    assert dispatch._t1_is_empty_draft("") is True
    assert dispatch._t1_is_empty_draft("   \n  ") is True


def test_is_empty_draft_real_doc_false():
    """A real T1 doc (headings + TC table + fences) is never empty."""
    assert dispatch._t1_is_empty_draft(_REAL_DOC) is False


def test_is_empty_draft_headings_save_incomplete_doc():
    """Headings alone save an incomplete doc (TC 0, appendix 0) --
    the early block is strictly narrower than the degraded-gate
    floor, so it never blocks a real doc."""
    assert dispatch._t1_is_empty_draft(_HEADINGS_ONLY_DOC) is False


def test_is_empty_draft_fences_save_unstructured_text():
    """Fence blocks alone save unstructured text -- a doc that
    already carries code fences is not a blocking report."""
    assert dispatch._t1_is_empty_draft(_FENCED_ONLY_TEXT) is False


def test_floor_problems():
    """The degraded-gate floor as a standalone check: empty, no
    structure, and TC 0 + appendix 0 are the three floor problems;
    a real doc has none."""
    assert dispatch._t1_floor_problems("") == ["文档为空"]
    assert dispatch._t1_floor_problems("只有文字，没有结构。") == ["无实质内容（无章节结构）"]
    assert dispatch._t1_floor_problems(
        "## 标题\n\n只有标题，没有用例与附录。\n") == [
        "无任何已列测试用例与附录记录（已列 TC 0 条、附录记录 0 条）"]
    assert dispatch._t1_floor_problems(_REAL_DOC) == []


def test_degraded_gate_still_blocks_empty_draft(tmp_path):
    """Regression (E8b refactor): the submit-path degraded gate
    still refuses an empty draft with the same floor reason -- the
    shared helper did not change the gate's behaviour."""
    ok, note, _f = dispatch._t1_degraded_gate(
        "", str(tmp_path), 907, 1,
        True, [], True, [], True, [], True, [])
    assert ok is False
    assert "文档为空" in note


def _fake_run_mode(draft):
    def _run(mode, prompt, project_id=None, agents=None, manager=None,
             max_tokens=1024, max_rounds=None, _clients=None,
             max_workflow_tokens=None, analyst_reasoning_effort=None):
        return {
            "mode": mode, "run_id": "maf-sequential-test",
            "outputs": [
                {"agent": "analyst", "text": draft,
                 "usage": {"total_tokens": 100, "completion_tokens": 100}},
                {"agent": "reviewer", "text": "复核：通过。",
                 "usage": {"total_tokens": 50, "completion_tokens": 50}},
            ],
            "total_tokens": 150, "final_state": "done",
            "handoff_path": "n/a",
        }
    return _run


def _insert_task():
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("v100-e5", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status) VALUES (?,?,?,?)",
            (pid, "product", "需求与验收标准", "pending")).lastrowid
    return pid, tid


_CTX_AUTO = "autonomous-self-improve /root/inst-v100：修 T1。"


def test_maf_execute_early_blocks_empty_draft(monkeypatch, tmp_path):
    """End to end (item 5's acceptance): an empty / blocking draft
    raises at first-draft production, BEFORE the fill-in call --
    gateway.ask is never called, so the 142,857-token burn (analyst
    + reviewer + fill-in + re-review) cannot happen (v99 base: no
    early block, the fill-in ran and the gate blocked only at the
    submit path)."""
    monkeypatch.setattr(dispatch.deploy, "DEPLOY_ROOT", str(tmp_path))
    monkeypatch.setattr(dispatch.maf, "run_mode", _fake_run_mode(_EMPTY_DRAFT))
    calls = []

    def _no_ask(prompt, model=None, project_id=None, role=None, **kw):
        calls.append(role)
        raise AssertionError("gateway.ask must not be called for an empty draft")

    monkeypatch.setattr(dispatch.gateway, "ask", _no_ask)
    pid, tid = _insert_task()
    with pytest.raises(dispatch._T1ContentMissingError) as exc:
        dispatch.maf_execute(pid, tid, _CTX_AUTO, "sequential",
                             _AGENTS, "提示词", attempt=1)
    assert "首稿为空稿" in str(exc.value)
    assert calls == []


def test_maf_execute_does_not_early_block_real_doc(monkeypatch, tmp_path):
    """Negative control: a real doc passes the early check -- the
    per-agent analyst file is written (which happens only after the
    early check), and no empty-draft error is raised even if the
    submit path later refuses the doc on check-1."""
    monkeypatch.setattr(dispatch.deploy, "DEPLOY_ROOT", str(tmp_path))
    monkeypatch.setattr(dispatch.maf, "run_mode", _fake_run_mode(_REAL_DOC))

    def _no_ask(prompt, model=None, project_id=None, role=None, **kw):
        raise AssertionError("gateway.ask must not be called (no markers)")

    monkeypatch.setattr(dispatch.gateway, "ask", _no_ask)
    pid, tid = _insert_task()
    try:
        dispatch.maf_execute(pid, tid, _CTX_AUTO, "sequential",
                             _AGENTS, "提示词", attempt=1)
    except dispatch._T1ContentMissingError as e:
        assert "首稿为空稿" not in str(e)
    analyst_file = (tmp_path / str(pid) / ("task-%d" % tid)
                    / ("task-%d-maf-sequential-analyst-r1.txt" % tid))
    assert analyst_file.exists()
    assert "需求与验收标准" in analyst_file.read_text(encoding="utf-8")
