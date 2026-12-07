"""v97 analyst-output on-demand reads, end to end (run 100 ninth
resume, observer report OBS-RUN100-RESUME9-20261206; zero Token,
zero model calls).

The ninth resume died failed (2026-12-06 19:30:51 CST, used
2,970,672/3,500,000, +208,192), task 907/908 blocked, zero
candidates. The observer's "重派前置" (9 items, §八) and the fix in
this candidate:

  1. Analyst-output on-demand reads never executed (HEAD, the
     round's top death cause): v96 only connected the
     instruction-embedded requests; the analyst's own output markers
     ([读文件:真实路径] / [搜:真实串]) had no execution path, while
     instruction line 15 promised "分析员输出的标记现在会被真正执行".
     Fix: the driver executes the first named agent's output markers
     after run_mode returns (shared executor), then asks the SAME
     analyst model once (bounded: 1 fill-in per attempt, 2 tries) to
     fill the placeholders with the executed results and return the
     complete final draft; the reviewer is re-run on the filled draft
     (best-effort). Fail-safe: a failed/empty/too-short fill-in keeps
     the ORIGINAL draft, never fails the round.
  2. Instruction-named reports missing from ref/: the resume-9
     instruction §4 named OBS-RUN100-RESUME8 + the v96 report,
     neither was in ref/, and all three rounds failed the citation
     gate on them. Fix: (a) the two files are placed by the
     coordinator (md5-verified, server-side) -- NOT a code change;
     (b) the prompt now warns the analyst NOT to cite
     instruction-named files the driver never staged; (c) the
     citation gate exempts a path the instruction itself named but
     the driver failed to stage (the staging failure is the
     driver's, not analyst fabrication).
  3. T1 completable in a shell-less MAF environment: fixed BY item 1
     (the fill-in gives the analyst real grep output via the driver);
     the acceptance is the maf_execute end-to-end test below.
  4. MAF reviewer is a placeholder (396/795/1,566-char short tails,
     no independent verification). Fix: the reviewer instructions no
     longer demand grep output it cannot produce (it has no shell);
     its boundary is now explicit (verify against the
     driver-executed results in the draft), it must give a verdict +
     itemised issues, and the fill-in re-runs it on the filled draft
     so it has real evidence to judge.
  5. Run 103 interpreter-shutdown failure: the v96 non-daemon thread
     still died with "cannot schedule new futures after interpreter
     shutdown" (maf.py's asyncio.run() in a thread that outlives the
     parent's main work) -- two MAF calls, zero metering,
     stopped_budget on two uncertain reservations (196,967). Fix:
     the diagnosis run is started as a DETACHED subprocess
     (start_new_session, fresh interpreter, log file), never a
     thread. The "reservations count into used" treatment is by
     design (V39 fail-closed: timeout/unknown reservations stay
     uncertain); the fix is preventing the interpreter error so
     calls settle normally -- no budget-accounting change.
  6. TC3-2b meta-narrative trigger: r2's assertion VALUE was 32,768
     but its list text contained "不写 8,192" and the old substring
     check flagged it. Fix: the gate only flags 8192/8,192 as a
     NUMERIC assertion value; meta-narrative mentions ("不得写
     8,192", "不写 8,192", "而非 8,192") are stripped first.
  7. ref/*.md glob in the citation gate: the analyst wrote the glob
     literal into its citations and the gate counted it as a concrete
     path. Fix: _t1_ref_citations skips any path containing `*`.

Token numbers in this file are observer-measured (calls ledger /
workdir snapshots), never copied from the resume instruction.

Run: pytest -q src/tests/test_v97_ondemand_e2e.py
"""

import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest import mock

import pytest

_HERE = Path(__file__).resolve().parent
_CANDIDATE_ROOT = _HERE.parent.parent
sys.path.insert(0, str(_CANDIDATE_ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="v97-test-"))
os.environ["ONE_DB"] = str(_TMP / "one.db")
os.environ["ONE_ENABLE_AI"] = "yes"
os.environ["ONE_FUSED_DIR"] = str(_HERE / "fake-fused")
os.environ["ONE_TOKEN"] = ""
# No budget file is written here: the six repair locks forbid any new
# budget-file reference in candidate code. Tests that need a budget
# decision stub dispatch.read_budget (same pattern as v95/v96).

from src import db as _db  # noqa: E402
from src import codex_client, dispatch  # noqa: E402

_db.init()


def _conn():
    # Read the DB the code under test actually writes to: db.py
    # caches DB at import time, so in a multi-file pytest run the
    # shared DB is the FIRST-imported file's path, not this file's
    # _TMP. Reading _TMP directly hits an uninitialised file
    # ("no such table") whenever another file was imported first.
    c = sqlite3.connect(str(_db.DB))
    c.row_factory = sqlite3.Row
    return c


_AGENTS = [
    {"name": "analyst", "model": "m-analyst",
     "instructions": "你是分析员：直接写文档正文。"},
    {"name": "reviewer", "model": "m-reviewer",
     "instructions": "你是复核员：检查分析是否完整。"},
]

# A draft in the resume-9 shape: a real marker the analyst wrote
# ([搜:真实串]) plus a format-example placeholder it copied.
_DRAFT = (
    "## 需求与验收标准（草稿）\n\n"
    "核对执行器定义：[搜:_maf_execute_read_requests]。\n"
    "另见格式范例：[搜:pattern]。\n"
    "结论：以上核对已完成，待填行号与 md5。\n"
)


def _fake_run_mode(draft):
    """A run_mode result in the resume-9 shape: an analyst draft
    with a real marker, a short-tail reviewer text."""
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


def _fake_ask(draft, calls):
    """A gateway.ask fake: the fill-in (role maker) returns the
    draft with the real marker replaced by executed results; the
    re-review (role reviewer) returns a verdict on the filled draft.
    Records every call (model, role, max_tokens) in `calls`."""
    def _ask(prompt, model=None, project_id=None, role=None,
             max_tokens=None, timeout_s=None):
        calls.append({"model": model, "role": role,
                      "max_tokens": max_tokens, "timeout_s": timeout_s})
        if role == "reviewer":
            return ("结论：通过。回填处与读取结果一致，行号与 md5 相符。", 123)
        filled = draft.replace(
            "[搜:_maf_execute_read_requests]",
            "已核实：def _maf_execute_read_requests（见 src/dispatch.py，"
            "驱动执行结果原文）。")
        return (filled + "\n（回填完成：以上标记已用驱动执行结果替换。）", 1000)
    return _ask


# ================= item 1: shared executor =================

def test_execute_read_requests_real_and_placeholder(tmp_path):
    """The shared executor runs a real request and skips a format
    placeholder (executed:false), exactly like the v96
    instruction path -- the fill-in path uses the same executor."""
    results, audit = dispatch._maf_execute_read_requests(
        [("搜", "_maf_execute_read_requests"), ("搜", "pattern")],
        Path(dispatch.__file__).resolve().parent.parent)
    assert len(results) == 1
    assert "def _maf_execute_read_requests" in results[0]
    assert "src/dispatch.py:" in results[0]
    assert len(audit) == 2
    assert audit[0]["executed"] is False and audit[0]["reason"] == "placeholder"
    assert audit[1]["executed"] is True


def test_on_demand_reads_still_use_shared_executor(tmp_path):
    """The v96 instruction path is unchanged by the refactor: real
    requests execute, placeholders are skipped with the alert."""
    ctx = "核对：[搜:_maf_execute_read_requests] 与 [搜:pattern]。"
    block = dispatch._maf_on_demand_reads(ctx, str(tmp_path), 907, attempt=1)
    assert "def _maf_execute_read_requests" in block
    assert "格式范例的字面量" in block
    audit = json.loads((tmp_path / "task-907-ondemand-reads.json").read_text(encoding="utf-8"))
    assert audit["placeholders_skipped"] == 1
    assert any(r["executed"] is True for r in audit["requests"])


# ================= item 1: fill-in =================

def test_fillin_adopts_filled_draft(monkeypatch, tmp_path):
    """The analyst's real marker is executed, the draft is replaced
    by the filled text, the original is preserved, the reviewer is
    re-run on the filled draft, and the tokens are counted."""
    calls = []
    monkeypatch.setattr(dispatch.gateway, "ask", _fake_ask(_DRAFT, calls))
    res = {"outputs": [
        {"agent": "analyst", "text": _DRAFT, "usage": {"total_tokens": 100}},
        {"agent": "reviewer", "text": "复核：通过。", "usage": {"total_tokens": 50}},
    ], "total_tokens": 150}
    info, note, used = dispatch._maf_fillin_analyst_markers(
        res, _AGENTS, 1, 907, "sequential", tmp_path, 1)
    assert info is not None and note == ""
    assert info["requests_executed"] == 1
    assert info["placeholders_skipped"] == 1
    assert info["tokens"] == 1000
    assert info["rereview_tokens"] == 123
    assert used == 1123
    # The draft in res was replaced by the filled text.
    # v100 item 3: the driver-injected appendix (after the marker below)
    # pastes read results verbatim, and a grep result can legitimately
    # contain the marker string as evidence -- the "no unfilled
    # markers" invariant is scoped to the analyst's own text.
    assert "[搜:_maf_execute_read_requests]" not in res["outputs"][0]["text"].split("## 附录·驱动回填原文")[0]
    assert "已核实：def _maf_execute_read_requests" in res["outputs"][0]["text"]
    # The reviewer was re-run on the filled draft.
    assert "回填处与读取结果一致" in res["outputs"][1]["text"]
    # Files: filled + unfilled original + analyst audit.
    assert (tmp_path / "task-907-maf-sequential-analyst-filled-r1.txt").read_text(encoding="utf-8") == res["outputs"][0]["text"]
    assert "[搜:_maf_execute_read_requests]" in (tmp_path / "task-907-maf-sequential-analyst-unfilled-r1.txt").read_text(encoding="utf-8")
    audit = json.loads((tmp_path / "task-907-ondemand-reads-analyst-r1.json").read_text(encoding="utf-8"))
    assert audit["placeholders_skipped"] == 1
    assert any(r["executed"] is True for r in audit["requests"])
    # Two gateway.ask calls: fill-in (maker, analyst model, 32,768
    # cap) + re-review (reviewer, reviewer model).
    assert len(calls) == 2
    assert calls[0]["role"] == "maker" and calls[0]["model"] == "m-analyst"
    assert calls[0]["max_tokens"] == 32768
    assert calls[1]["role"] == "reviewer" and calls[1]["model"] == "m-reviewer"


def test_fillin_keeps_original_on_empty(monkeypatch, tmp_path):
    """A failed/empty fill-in keeps the ORIGINAL draft, never fails
    the round, and reports the miss in the note."""
    monkeypatch.setattr(dispatch.gateway, "ask",
                        lambda *a, **k: ("", 0))
    res = {"outputs": [
        {"agent": "analyst", "text": _DRAFT, "usage": {"total_tokens": 100}},
        {"agent": "reviewer", "text": "复核：通过。", "usage": {"total_tokens": 50}},
    ], "total_tokens": 150}
    info, note, used = dispatch._maf_fillin_analyst_markers(
        res, _AGENTS, 1, 907, "sequential", tmp_path, 1)
    assert info is None
    assert "回填未采用" in note and "原稿" in note
    assert res["outputs"][0]["text"] == _DRAFT
    assert res["outputs"][1]["text"] == "复核：通过。"


def test_fillin_keeps_original_on_too_short(monkeypatch, tmp_path):
    """A fill-in reply shorter than the original is a refusal or a
    summary, not a filled draft -- the original is kept."""
    monkeypatch.setattr(dispatch.gateway, "ask",
                        lambda *a, **k: ("已回填。", 10))
    res = {"outputs": [
        {"agent": "analyst", "text": _DRAFT, "usage": {"total_tokens": 100}},
        {"agent": "reviewer", "text": "复核：通过。", "usage": {"total_tokens": 50}},
    ], "total_tokens": 150}
    info, note, used = dispatch._maf_fillin_analyst_markers(
        res, _AGENTS, 1, 907, "sequential", tmp_path, 1)
    assert info is None
    assert "过短" in note
    assert res["outputs"][0]["text"] == _DRAFT


def test_fillin_skips_when_only_placeholders(monkeypatch, tmp_path):
    """A draft carrying only format-example placeholders needs no
    fill-in: no model call, no files, no tokens."""
    calls = []
    monkeypatch.setattr(dispatch.gateway, "ask", _fake_ask(_DRAFT, calls))
    draft = "草稿：[搜:pattern]、[查函数:name]，余下文字。"
    res = {"outputs": [
        {"agent": "analyst", "text": draft, "usage": {"total_tokens": 10}},
        {"agent": "reviewer", "text": "复核：通过。", "usage": {"total_tokens": 5}},
    ], "total_tokens": 15}
    info, note, used = dispatch._maf_fillin_analyst_markers(
        res, _AGENTS, 1, 907, "sequential", tmp_path, 1)
    assert info is None and note == "" and used == 0
    assert calls == []
    assert res["outputs"][0]["text"] == draft


def test_fillin_rereview_failure_keeps_original_reviewer(monkeypatch, tmp_path):
    """A failed re-review (best-effort) keeps the original reviewer
    text and notes the miss -- it never fails the round, and the
    filled draft is still adopted."""
    def _ask(prompt, model=None, project_id=None, role=None,
             max_tokens=None, timeout_s=None):
        if role == "reviewer":
            raise RuntimeError("relay down")
        filled = _DRAFT.replace(
            "[搜:_maf_execute_read_requests]",
            "已核实：def _maf_execute_read_requests（见 src/dispatch.py）。")
        return (filled + "\n（回填完成。）", 1000)
    monkeypatch.setattr(dispatch.gateway, "ask", _ask)
    res = {"outputs": [
        {"agent": "analyst", "text": _DRAFT, "usage": {"total_tokens": 100}},
        {"agent": "reviewer", "text": "复核：通过。", "usage": {"total_tokens": 50}},
    ], "total_tokens": 150}
    info, note, used = dispatch._maf_fillin_analyst_markers(
        res, _AGENTS, 1, 907, "sequential", tmp_path, 1)
    assert info is not None
    assert "rereview_error" in info
    assert res["outputs"][0]["text"].startswith("## 需求与验收标准")
    # v100 item 3: the driver-injected appendix (after the marker below)
    # pastes read results verbatim, and a grep result can legitimately
    # contain the marker string as evidence -- the "no unfilled
    # markers" invariant is scoped to the analyst's own text.
    assert "[搜:_maf_execute_read_requests]" not in res["outputs"][0]["text"].split("## 附录·驱动回填原文")[0]
    assert res["outputs"][1]["text"] == "复核：通过。"
    assert used == 1000


# ================= items 1+3: maf_execute end to end =================

def test_maf_execute_fills_analyst_markers(monkeypatch, tmp_path):
    """End to end (item 3's acceptance): a T1-style analyst draft
    with a real marker comes out of maf_execute as a FILLED draft --
    the per-agent file carries real line numbers, the evidence names
    the fill-in, and the token count includes the fill-in spend."""
    monkeypatch.setattr(dispatch.deploy, "DEPLOY_ROOT", str(tmp_path))
    monkeypatch.setattr(dispatch.maf, "run_mode", _fake_run_mode(_DRAFT))
    calls = []
    monkeypatch.setattr(dispatch.gateway, "ask", _fake_ask(_DRAFT, calls))
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("fillin-e2e", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status) VALUES (?,?,?,?)",
            (pid, "strategy", "测试任务-填空", "pending")).lastrowid
    evidence, used, detail = dispatch.maf_execute(
        pid, tid, "用户指令：测试任务-填空", "sequential", _AGENTS,
        "测试提示词", attempt=1)
    assert used == 150 + 1000 + 123
    analyst_file = tmp_path / str(pid) / ("task-%d" % tid) / (
        "task-%d-maf-sequential-analyst-r1.txt" % tid)
    assert "已核实：def _maf_execute_read_requests" in analyst_file.read_text(encoding="utf-8")
    assert "[搜:_maf_execute_read_requests]" not in analyst_file.read_text(encoding="utf-8").split("## 附录·驱动回填原文")[0]
    assert "回填" in evidence
    assert "1 项真实读取标记" in evidence
    assert len(calls) == 2


# ================= item 2: ref/ missing files =================

def test_ref_missing_warning_names_missing_files(tmp_path):
    """Instruction-named ref/ files the driver never staged are
    named in the warning with an explicit do-not-cite; when all are
    present the warning is empty."""
    ref = tmp_path / "ref"
    ref.mkdir()
    (ref / "OBS-RUN100-RESUME8-20261206.md").write_text("x", encoding="utf-8")
    ctx = ("材料：ref/OBS-RUN100-RESUME8-20261206.md、"
           "ref/V96-ONDEMAND-DELIVER-REPORT-20261206.md。")
    warn = dispatch._maf_ref_missing_warning(ctx, tmp_path)
    assert "ref/V96-ONDEMAND-DELIVER-REPORT-20261206.md" in warn
    assert "不得在正文中引用" in warn
    assert "OBS-RUN100-RESUME8" not in warn
    (ref / "V96-ONDEMAND-DELIVER-REPORT-20261206.md").write_text("y", encoding="utf-8")
    assert dispatch._maf_ref_missing_warning(ctx, tmp_path) == ""


def test_citation_check_exempts_instruction_named_missing(tmp_path):
    """A path the instruction itself named but the driver failed to
    stage is exempt (the staging failure is the driver's, not
    analyst fabrication); a path the instruction never named is
    still flagged when missing."""
    ref = tmp_path / "ref"
    ref.mkdir()
    instruction = "材料：ref/OBS-RUN100-RESUME8-20261206.md。"
    doc = "依据 ref/OBS-RUN100-RESUME8-20261206.md。"
    ok, fab = dispatch._t1_citation_check(doc, ref, instruction)
    assert ok is True and fab == []
    ok2, fab2 = dispatch._t1_citation_check(
        "依据 ref/OTHER-123.md。", ref, instruction)
    assert ok2 is False and "ref/OTHER-123.md" in fab2


def test_citation_check_without_instruction_still_strict(tmp_path):
    """Callers that do not pass the instruction keep the old strict
    behaviour (a missing path is fabricated)."""
    ref = tmp_path / "ref"
    ref.mkdir()
    ok, fab = dispatch._t1_citation_check("依据 ref/MISSING-123.md。", ref)
    assert ok is False and "ref/MISSING-123.md" in fab


# ================= item 4: reviewer boundary =================

def test_reviewer_instructions_state_no_shell_boundary():
    """The reviewer is no longer ordered to paste grep output it
    cannot produce (it has no shell): its boundary is explicit --
    verify against the driver-executed results in the draft -- and
    it must give a verdict plus itemised issues, not a short tail."""
    src = (_CANDIDATE_ROOT / "src" / "dispatch.py").read_text(encoding="utf-8")
    assert "贴出 grep 核实" not in src
    assert "没有 shell" in src
    assert "不得声称已执行 grep" in src
    assert "先给结论（通过/不通过）" in src


# ================= item 5: diagnosis subprocess =================

def test_maybe_auto_diagnose_spawns_detached_subprocess(monkeypatch):
    """The diagnosis run is started by a DETACHED subprocess (fresh
    interpreter, start_new_session), never a thread -- run 103's
    thread died with 'cannot schedule new futures after interpreter
    shutdown' and burned two uncertain reservations."""
    monkeypatch.setattr(dispatch, "read_budget",
                        lambda: {"used": 0, "total": 100000000})
    spawned = {}
    def _fake_popen(args, **kwargs):
        spawned["args"] = args
        spawned["kwargs"] = kwargs
        return mock.Mock()
    monkeypatch.setattr(dispatch.subprocess, "Popen", _fake_popen)
    thread_mock = mock.Mock()
    monkeypatch.setattr(dispatch.threading, "Thread", thread_mock)
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("diag-subproc-test", "x")).lastrowid
        rid = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,used_tokens) "
            "VALUES (?,?,?,'failed',150000,0)",
            (pid, "原任务失败", "功能上线")).lastrowid
    with _db.db() as c:
        diag_id = dispatch._maybe_auto_diagnose(c, rid, "failed", "boom")
    assert diag_id is not None
    assert "args" in spawned
    assert spawned["kwargs"].get("start_new_session") is True
    cmd = " ".join(spawned["args"])
    assert "_start_diagnosis_run" in cmd
    assert str(diag_id) in cmd
    assert spawned["kwargs"].get("stdin") is dispatch.subprocess.DEVNULL
    # No thread was started at all.
    thread_mock.assert_not_called()


# ================= item 6: TC3-2b meta-narrative =================

def test_tc_limit_has_wrong_value_meta_narrative():
    """A meta-narrative mention of 8192 is the rule stated, not the
    value asserted (run 100 resume-9 r2: value 32,768, text '不写
    8,192'); a real numeric 8192 value still flags; a larger number
    (81920) is not 8192."""
    assert dispatch._t1_tc_limit_has_wrong_value("断言内数字须写 32,768，不得写 8,192") is False
    assert dispatch._t1_tc_limit_has_wrong_value("不写 8,192，改为 32,768") is False
    assert dispatch._t1_tc_limit_has_wrong_value("断言该文档在 8,192 上限内完整输出") is True
    assert dispatch._t1_tc_limit_has_wrong_value("断言该文档在 8192 上限内完整输出") is True
    assert dispatch._t1_tc_limit_has_wrong_value("断言上限 32,768") is False
    assert dispatch._t1_tc_limit_has_wrong_value("断言上限 81920") is False


def test_tc_limit_check_ignores_meta_narrative_8192():
    """The r2 shape (bullet, bracketed assertion list, value
    32,768, meta '不写 8,192') is no longer flagged; the r3 shape
    (real value 8,192) still is."""
    r2 = ("- **TC3-2b**：`[\"断言内数字须写 32,768，不写 8,192\"]`。\n")
    assert dispatch._t1_tc_limit_check(r2) == []
    r3 = ("- **TC3-2b 溯源**：`[\"修复后，用精简版文档输入输出限制函数，"
          "断言该文档在 8,192 上限内完整输出、无截断\"]`。\n")
    assert dispatch._t1_tc_limit_check(r3) == [
        "TC3-2b（断言内数字须写 32,768，不得写 8,192）"]


def test_tc_table_gate_ignores_meta_narrative_8192():
    """The table-row form with a meta-narrative 8192 is clean; a
    row asserting 8192 as the value still flags."""
    meta = ("| TC3-2b | [\"断言内数字须写 32,768，不得写 8,192\"] | x | blocked=false |\n")
    ok, mm = dispatch._t1_tc_table_gate(meta, "指令：上限 32,768")
    assert ok is True
    assert not any("8,192" in m for m in mm)
    real = ("| TC3-2b | [\"断言该文档在 8192 上限内完整输出\"] | x | blocked=false |\n")
    ok2, mm2 = dispatch._t1_tc_table_gate(real, "指令：上限 32,768")
    assert ok2 is False
    assert any("32,768" in m for m in mm2)


# ================= item 7: ref/*.md glob =================

def test_ref_citations_skip_glob():
    """A glob literal (ref/*.md) is not a concrete path and is not
    counted as a citation; real paths still are."""
    assert dispatch._t1_ref_citations("见 ref/*.md 与 ref/FOO.md") == ["FOO.md"]
    assert dispatch._t1_ref_citations("材料见 ref/*.md。") == []


def test_citation_check_ignores_glob(tmp_path):
    """A doc citing only the glob passes the citation gate."""
    ref = tmp_path / "ref"
    ref.mkdir()
    ok, fab = dispatch._t1_citation_check("材料见 ref/*.md。", ref)
    assert ok is True and fab == []
