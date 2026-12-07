"""v96 on-demand reads + deliver fixes (run 100 eighth resume, observer
report OBS-RUN100-RESUME8-20261206; run 102 drive report
OBS-RUN102-DRIVE-20261206; zero Token, zero model calls).

The eighth resume died stopped_budget (2026-12-06 17:37:09 CST, used
2,762,480/3,000,000), task 907 blocked, zero candidates. The observer's
"重派前置" (11 items, by lethality) and the fix in this candidate:

  1. On-demand reads never connected (headliner): all three rounds'
     analysts called the tools with verbatim placeholder literals
     ([搜:pattern], [查函数:name], [读文件:path:start-end]...) copied
     from the instruction's format examples; all 6 calls failed and
     all "measured evidence" was fabricated. Fix: the driver skips the
     six literal example specs (never executed, never consuming the
     request cap), records them as executed:false in the audit, names
     them in an alert line in the injected block, and writes a
     per-round audit file. Real instruction-embedded requests still
     execute and return real content (line numbers, md5s).
  2. deliver only delivers what passed review: run 102's diagnosis
     task was blocked + escalated in the DB (dept 3x, quality 3x) yet
     the run delivered as done, because the deliver branch decided on
     the run-local `blocked` list, which the escalate path never
     updates. Fix: the deliver point re-reads the DB (merge
     DB-blocked titles) and the diagnosis branch requires the doc
     task's DB status to be 'done'.
  3. Diagnosis daemon thread: run 102 was created but never started
     (zombie: running, 0 steps, 0 spend, no driver process) because
     the thread that starts it was daemon=True and died with the
     one-shot parent process. Fix: non-daemon for both the diagnosis
     thread and the deploy.execute_run thread; a start failure is
     recorded as an event + step row, never swallowed silently.
  4. ref/ materials: the two reports named in the resume-8 instruction
     were never in the workdir ref/. Fix: placed by the coordinator
     (md5-verified, server-side) -- NOT a code change; the injection
     selection rules are verified by the existing v94/v95 tests.
  5. Instruction example triggers the citation gate: the format
     example `ref/X.md（说明）` was counted as a citation of a
     nonexistent path. Fix: the literal example string X.md is
     exempted from _t1_ref_citations (exact match only).
  6. T2 gate + prompt cap + estimate: T1 failed 3x, yet T2 burned
     488,386 tokens (60.8%) on 5 Codex calls with zero landing; the
     last prompt settled 273,579 (the CLI re-sends the prompt once
     per tool round-trip: 6 tool calls -> ~7.8x the ~35k prompt).
     Fix: (a) T2 does not start when the T1 strategy-doc task has not
     passed review; (b) one assembled Codex prompt is capped at
     60,000 tokens (optional parts degrade, instruction never
     truncated); (c) the round-trip allowance is raised 2 -> 3 trips,
     so the pre-call estimate covers the observed 6-call settle
     (274,636 <= 325,324 for the 75,508-char prompt).
  7. Codex sandbox write boundary: the last T2 call refused to
     continue because /root/inst-v68 is not writable (approval
     never) -- the instruction authorised instance writes the
     workspace-write sandbox forbids. Fix: every Codex prompt carries
     a fixed driver note stating the boundary and telling the model
     to do the equivalent work in the workdir, not to refuse.
  8. Remaining preconditions (observer §8 items 4/5/8/9/10/11):
     redo rounds re-run pick_assignee after a director reassign;
     the director decision prompt carries measured epoch fail counts
     + MAF empty-reply counts; round files are archived before a
     resume overwrites them; the degraded verdict file is written
     every round; TC3-2b assertions containing 8192 are hard-flagged;
     the no-landing message describes the round's total tool calls,
     not the last turn's.

Token numbers in this file are observer-measured (calls ledger /
workdir snapshots), never copied from the resume instruction.

Run: pytest -q src/tests/test_v96_ondemand_deliver.py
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

_TMP = Path(tempfile.mkdtemp(prefix="v96-test-"))
os.environ["ONE_DB"] = str(_TMP / "one.db")
os.environ["ONE_ENABLE_AI"] = "yes"
os.environ["ONE_FUSED_DIR"] = str(_HERE / "fake-fused")
os.environ["ONE_TOKEN"] = ""
# No budget file is written here: the six repair locks forbid any new
# budget-file reference in candidate code. Tests that need a budget
# decision stub dispatch.read_budget (same pattern as v95).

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


def _seed_strategy_team(c, pid):
    """Four distinct positions with four distinct models; the director
    is 战略总监 on opus (so sonnet/gemini models need no confirmation).
    Same seed shape as the v95 item-4 tests."""
    for pos, model in [
            ("战略总监", "anthropic/claude-opus-5-5"),
            ("产品主管", "anthropic/claude-sonnet-5"),
            ("市场研究主管", "google/gemini-3-flash-preview"),
            ("商业分析主管", "google/gemini-3-pro-preview")]:
        row = c.execute(
            "SELECT id FROM employees WHERE dept='strategy' AND position=? ORDER BY id LIMIT 1",
            (pos,)).fetchone()
        if row:
            c.execute(
                "UPDATE employees SET model=?, model_id=? WHERE id=?",
                (model, model, row["id"]))
        else:
            c.execute(
                "INSERT INTO employees(dept,position,model,model_id,state,qualifications_json) VALUES (?,?,?,?,?,?)",
                ("strategy", pos, model, model, "active", '["制作"]'))


def _seed_reassign(c, tid, person, detail="由 商业分析主管 接手（原 产品主管）"):
    c.execute(
        "INSERT INTO performance_records(person_role,person_name,dept,kind,detail,task_id) "
        "VALUES (?,?,?,?,?,?)",
        ("strategy", person, "strategy", "reassign", detail, tid))


# The six literal format-example specs from the resume-8 instruction
# line 14 (the exact strings the analysts copied verbatim).
_SIX_PLACEHOLDERS = (
    "[读文件:path:start-end]、[查函数:name]、[搜:pattern]、"
    "[查日志:task_id]、[查任务:task_id]、[查Git:N]")


# ================= item 1: on-demand reads =================

def test_placeholder_specs_are_skipped_with_alert_and_audit(tmp_path):
    """The six literal example specs are never executed, never consume
    the cap, are recorded executed:false, and are named in an alert
    the analyst cannot miss. (Resume-8: all three rounds executed
    them literally and fabricated evidence from the misses.)"""
    ctx = "请用按需读取工具（%s）实际取回内容。" % _SIX_PLACEHOLDERS
    block = dispatch._maf_on_demand_reads(ctx, str(tmp_path), 907, attempt=1)
    # No real read ran, so the results section is empty -- but the
    # block still carries the alert naming the skipped placeholders.
    assert "格式范例的字面量" in block
    assert "不得称“已核实”" in block
    for _ph in ["[读文件:path:start-end]", "[查函数:name]", "[搜:pattern]",
                "[查日志:task_id]", "[查任务:task_id]", "[查Git:N]"]:
        assert _ph in block
    audit = json.loads((tmp_path / "task-907-ondemand-reads.json").read_text(encoding="utf-8"))
    assert audit["placeholders_skipped"] == 6
    assert len(audit["requests"]) == 6
    assert all(r["executed"] is False and r["reason"] == "placeholder"
               for r in audit["requests"])
    # Per-round file (v96): the r1 audit survives a later round.
    assert (tmp_path / "task-907-ondemand-reads-r1.json").exists()


def test_real_requests_execute_and_return_real_content(tmp_path):
    """A real instruction-embedded request returns real content: the
    grep finds the actual definition line, the function lookup finds
    the actual def. (Resume-8 analysts never got any of this.)"""
    ctx = "核对：[搜:_maf_on_demand_reads] 与 [查函数:_maf_on_demand_reads]。"
    block = dispatch._maf_on_demand_reads(ctx, str(tmp_path), 907, attempt=2)
    assert "def _maf_on_demand_reads" in block
    assert "src/dispatch.py:" in block
    audit = json.loads((tmp_path / "task-907-ondemand-reads.json").read_text(encoding="utf-8"))
    assert audit["placeholders_skipped"] == 0
    assert all(r["executed"] is True for r in audit["requests"])
    assert (tmp_path / "task-907-ondemand-reads-r2.json").exists()


def test_placeholders_do_not_consume_the_request_cap(tmp_path):
    """6 placeholders + 3 real requests: all 3 real requests execute.
    (Before v96 the placeholders filled 6 of the 8 slots, so only 2
    real requests could run.)"""
    ctx = ("请用按需读取工具（%s）实际取回内容。"
           "另：[搜:_maf_on_demand_reads]、[搜:_t1_tc_table_gate]、"
           "[查函数:_codex_next_call_allowed]。" % _SIX_PLACEHOLDERS)
    block = dispatch._maf_on_demand_reads(ctx, str(tmp_path), 907, attempt=1)
    audit = json.loads((tmp_path / "task-907-ondemand-reads.json").read_text(encoding="utf-8"))
    real = [r for r in audit["requests"] if r["executed"] is True]
    assert len(real) == 3
    assert audit["placeholders_skipped"] == 6
    assert "_maf_on_demand_reads" in block
    assert "_t1_tc_table_gate" in block
    assert "_codex_next_call_allowed" in block


def test_no_requests_returns_empty_and_writes_nothing(tmp_path):
    assert dispatch._maf_on_demand_reads("没有读取请求。", str(tmp_path), 907) == ""
    assert not (tmp_path / "task-907-ondemand-reads.json").exists()


# ================= item 2: deliver =================

def test_db_blocked_titles_covers_blocked_and_escalated():
    """_db_blocked_titles returns blocked + escalated tasks, never
    done / ready ones. (Run 102: task 925 was blocked + escalated in
    the DB while the run-local list was empty.)"""
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("deliver-test", "x")).lastrowid
        for title, status, stage in [
                ("诊断", "blocked", ""),
                ("升级中", "review", "escalated"),
                ("已转总机", "escalated", "switchboard"),
                ("已完成", "done", ""),
                ("未开始", "ready", "")]:
            c.execute(
                "INSERT INTO tasks(project_id,dept,title,status,review_stage) VALUES (?,?,?,?,?)",
                (pid, "strategy", title, status, stage))
        got = dispatch._db_blocked_titles(c, pid)
    assert got == ["诊断", "升级中", "已转总机"]


def test_diagnosis_deliver_decision():
    """Only a doc task whose DB status is 'done' delivers."""
    assert dispatch._diagnosis_deliver_decision(None) == (False, "诊断任务不存在")
    _blocked = {"id": 925, "title": "诊断", "status": "blocked", "review_stage": "escalated"}
    ok, reason = dispatch._diagnosis_deliver_decision(_blocked)
    assert ok is False
    assert "诊断" in reason and "blocked" in reason and "escalated" in reason
    _review = {"id": 925, "title": "诊断", "status": "review", "review_stage": "escalated"}
    assert dispatch._diagnosis_deliver_decision(_review)[0] is False
    _done = {"id": 925, "title": "诊断", "status": "done", "review_stage": ""}
    assert dispatch._diagnosis_deliver_decision(_done) == (True, "")


# ================= item 3: daemon threads =================

def test_diagnosis_and_deploy_threads_are_not_daemon():
    """v97 item 5 (run 103): the diagnosis run is started as a
    DETACHED subprocess, not a thread -- the v96 non-daemon thread
    still died with "cannot schedule new futures after interpreter
    shutdown" (maf.py's asyncio.run() in a thread that outlives the
    parent's main work). The deploy thread stays non-daemon (run
    102: daemon=True let the one-shot parent exit kill the run
    before it started)."""
    src = (_CANDIDATE_ROOT / "src" / "dispatch.py").read_text(encoding="utf-8")
    assert "threading.Thread(target=_start_diagnosis_run" not in src
    assert "subprocess.Popen(" in src
    assert "start_new_session=True" in src
    assert "_start_diagnosis_run" in src
    assert "threading.Thread(target=deploy.execute_run, args=(rid, 0, authorized), daemon=False).start()" in src
    assert "daemon=True" not in src


def test_start_diagnosis_run_records_thread_failure(monkeypatch):
    """A _start_diagnosis_run failure is recorded as an event + a step
    row on the diagnosis run (best-effort), never swallowed silently.
    The run row exists (so the visibility poll passes at once); the
    driver itself is stubbed to raise."""
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("diag-thread-test", "x")).lastrowid
        rid = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,used_tokens) "
            "VALUES (?,?,?,'running',150000,0)",
            (pid, "[独立诊断] 测试", "独立诊断")).lastrowid
    # The run row must be COMMITTED before _start_diagnosis_run polls
    # for it on its own connection; calling it inside the `with`
    # block would see nothing (uncommitted) and record nothing.
    monkeypatch.setattr(dispatch.time, "sleep", lambda s: None)
    monkeypatch.setattr(dispatch, "run_dispatch",
                        mock.Mock(side_effect=RuntimeError("boom")))
    dispatch._start_diagnosis_run(rid)
    with _conn() as c:
        ev = c.execute(
            "SELECT body FROM events WHERE project_id=? AND body LIKE '%独立诊断启动失败%'",
            (pid,)).fetchone()
        assert ev is not None and "boom" in ev["body"]
        step = c.execute(
            "SELECT * FROM dispatch_steps WHERE run_id=? AND step='诊断启动'",
            (rid,)).fetchone()
        assert step is not None and step["status"] == "error"


# ================= item 5: X.md example =================

def test_ref_example_xmd_is_exempt_but_real_paths_count():
    """The literal format example X.md is not a citation; a real
    ref/ path still is."""
    assert dispatch._t1_ref_citations("见 ref/X.md（说明）") == []
    assert dispatch._t1_ref_citations("见 ref/X.md（说明）与 ref/FOO.md") == ["FOO.md"]
    assert dispatch._t1_ref_citations("依据 ref/RUN96-AUDIT.txt 第 3 行") == ["RUN96-AUDIT.txt"]


def test_citation_check_ignores_the_example(tmp_path):
    """A doc citing only the format example passes the citation gate;
    a doc citing a real missing file still fails it."""
    ref = tmp_path / "ref"
    ref.mkdir()
    ok, _fab = dispatch._t1_citation_check("格式如 ref/X.md（说明）。", ref)
    assert ok is True
    ok, fab = dispatch._t1_citation_check("依据 ref/MISSING-123.md。", ref)
    assert ok is False
    assert "ref/MISSING-123.md" in fab


# ================= item 6: T2 gate + prompt cap + estimate =================

def test_t2_gate_reason():
    """The gate blocks on any non-done T1, lets a done T1 (or no T1)
    through."""
    assert dispatch._t2_gate_reason(None) == ""
    assert dispatch._t2_gate_reason(
        {"title": "需求与验收标准", "status": "done", "review_stage": ""}) == ""
    reason = dispatch._t2_gate_reason(
        {"title": "需求与验收标准", "status": "blocked", "review_stage": "escalated"})
    assert "T1 未通过，T2 不开工" in reason
    assert "blocked" in reason
    assert dispatch._t2_gate_reason(
        {"title": "需求与验收标准", "status": "ready", "review_stage": ""}) != ""


def test_strategy_doc_task_reads_first_strategy_task():
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("t2-gate-test", "x")).lastrowid
        c.execute(
            "INSERT INTO tasks(project_id,dept,title,status,review_stage) VALUES (?,?,?,'blocked','escalated')",
            (pid, "strategy", "需求与验收标准"))
        c.execute(
            "INSERT INTO tasks(project_id,dept,title,status) VALUES (?,?,?,'ready')",
            (pid, "tech", "技术实现"))
        row = dispatch._strategy_doc_task(c, pid)
        assert row["title"] == "需求与验收标准"
        assert row["status"] == "blocked"


def test_codex_prompt_budget_caps_at_60000():
    """One assembled Codex prompt never budgets above the v96 ceiling,
    whatever the run/project remaining is."""
    assert dispatch._codex_prompt_budget(500000, 500000) == 60000
    assert dispatch._codex_prompt_budget(30000, 500000) == 30000
    assert dispatch._codex_prompt_budget(500000, 40000) == 40000
    assert dispatch._CODEX_PROMPT_MAX_TOKENS == 60000


def test_assemble_prompt_degrades_ref_block_to_fit_cap(tmp_path):
    """A 100KB cited ref file with a 60,000-token budget degrades the
    ref block (not full) and the assembled prompt stays within the
    ceiling (assembler measure, chars x 0.9)."""
    ref = tmp_path / "ref"
    ref.mkdir()
    (ref / "BIG.md").write_text("x" * 100000, encoding="utf-8")
    ctx = "任务：修 X。见 ref/BIG.md（说明）。"
    prompt, bd = dispatch._assemble_codex_prompt(
        "产品主管", "修 X", ctx, str(tmp_path), dispatch.CODE_KIND_CODE, [],
        prompt_token_budget=60000)
    assert bd["ref_injection_mode"] != "full"
    assert int(len(prompt) * 0.9) <= 60000


def test_expected_settle_covers_resume8_spike():
    """The 3-trip estimate covers the observed 6-call settle (274,636
    for the 75,508-char prompt); the 2-trip estimate did not (246,041)."""
    assert codex_client._CODEX_EXPECTED_EXTRA_ROUND_TRIPS == 3
    est = codex_client._codex_expected_settle_tokens("x" * 75508)
    assert est >= 274636
    assert est == 325325
    assert codex_client._codex_expected_settle_tokens("x" * 75508, extra_trips=2) == 246042


def test_round_trip_allowance_uses_three_trips():
    assert codex_client._codex_round_trip_allowance("x" * 1000) == 3 * int(1000 * 1.05)


# ================= item 7: sandbox boundary =================

def test_codex_prompt_carries_sandbox_boundary(tmp_path):
    """Every Codex prompt states the write boundary (workdir only;
    instance paths not writable) and tells the model to do the
    workdir equivalent instead of refusing."""
    for kind in (dispatch.CODE_KIND_CODE, dispatch.CODE_KIND_SITE):
        prompt = dispatch._build_codex_prompt(
            "产品主管", "修 X", "任务：修 X，要求在实例 /root/inst-v68 内改代码。",
            str(tmp_path), kind, [])
        assert "沙箱边界" in prompt
        assert "inst-v" in prompt
        assert "只允许写工作目录内的文件" in prompt
        assert "不要以“实例不可写”为由拒绝任务" in prompt


# ================= item 8-4: redo re-pick =================

def test_redo_reassign_pick_adopts_newer_reassign():
    """A redo round picks up a director reassign issued after the task
    started. (Resume-8 r3 still ran as the old assignee.)"""
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("redo-pick-test", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status,assignee) VALUES (?,?,?,'running','商业分析主管')",
            (pid, "strategy", "需求与验收标准")).lastrowid
        _seed_strategy_team(c, pid)
        _seed_reassign(c, tid, "产品主管", detail="改由 产品主管 接手")
        pos, mid, _note, adopted = dispatch._redo_reassign_pick(
            c, tid, "strategy", run_id=1, current_pos="商业分析主管")
        assert adopted is True
        assert pos == "产品主管"
        assert mid == "anthropic/claude-sonnet-5"


def test_redo_reassign_pick_no_change_without_reassign():
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("redo-pick-test", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status,assignee) VALUES (?,?,?,'running','商业分析主管')",
            (pid, "strategy", "需求与验收标准")).lastrowid
        _seed_strategy_team(c, pid)
        pos, mid, _note, adopted = dispatch._redo_reassign_pick(
            c, tid, "strategy", run_id=1, current_pos="商业分析主管")
        assert adopted is False
        assert pos is None and mid is None


def test_redo_reassign_pick_keeps_current_when_reassignee_occupied():
    """The reassigned person is occupied: keep the current assignee
    and say why (never a silent substitution)."""
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("redo-pick-test", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status,assignee) VALUES (?,?,?,'running','商业分析主管')",
            (pid, "strategy", "需求与验收标准")).lastrowid
        _seed_strategy_team(c, pid)
        _seed_reassign(c, tid, "产品主管", detail="改由 产品主管 接手")
        holder_rid = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,used_tokens) "
            "VALUES (?,?,?,'running',150000,1000)",
            (pid, "占用测试", "建站")).lastrowid
        c.execute(
            "INSERT INTO project_assignments(run_id,project_id,model_id,position,dept,status) "
            "VALUES (?,?,?,?,?,'active')",
            (holder_rid, pid, "anthropic/claude-sonnet-5", "产品主管", "strategy"))
        pos, mid, note, adopted = dispatch._redo_reassign_pick(
            c, tid, "strategy", run_id=999, current_pos="商业分析主管")
        assert adopted is False
        assert "未能接手" in note


# ================= item 8-5: measured escalation counts =================

def _seed_fail_epoch(c, pid, tid, baseline, fails):
    c.execute("UPDATE tasks SET fail_baseline=? WHERE id=?", (baseline, tid))
    for _i in range(fails):
        c.execute(
            "INSERT INTO review_records(task_id,stage,verdict,problems) VALUES (?,?,?,?)",
            (tid, "dept", "fail", "x"))


def test_escalation_measured_counts_epoch_and_empty(monkeypatch, tmp_path):
    """Epoch fails = fail records minus baseline (review.py:582
    pattern); empty replies = the latest MAF round's measured count.
    (Resume-8: the director was told 3 fails / empty replies; the
    epoch had 2 fails and 0 empty replies.)"""
    monkeypatch.setattr(dispatch.deploy, "DEPLOY_ROOT", str(tmp_path))
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("esc-count-test", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status,fail_baseline) VALUES (?,?,?,'review',10)",
            (pid, "strategy", "需求与验收标准")).lastrowid
        _seed_fail_epoch(c, pid, tid, baseline=10, fails=12)
        wdir = tmp_path / str(pid) / ("task-%d" % tid)
        wdir.mkdir(parents=True)
        (wdir / ("task-%d-maf-sequential-r3.json" % tid)).write_text(
            json.dumps({"empty_reply_diagnostics": []}), encoding="utf-8")
        epoch, empty, has_maf = dispatch._escalation_measured_counts(c, pid, tid)
        assert epoch == 2
        assert empty == 0
        assert has_maf is True
        # No MAF record at all: no record, not a measured zero.
        (wdir / ("task-%d-maf-sequential-r3.json" % tid)).unlink()
        _e2, _m2, has2 = dispatch._escalation_measured_counts(c, pid, tid)
        assert (_e2, _m2, has2) == (2, 0, False)


def test_decide_escalation_prompt_carries_measured_counts(monkeypatch, tmp_path):
    """The director prompt states the epoch fail count and the MAF
    empty-reply count as system-measured numbers, and tells the model
    not to invent counts."""
    monkeypatch.setattr(dispatch.deploy, "DEPLOY_ROOT", str(tmp_path))
    with _db.db() as c:
        pid = c.execute("INSERT INTO projects(name,goal) VALUES (?,?)",
                        ("esc-prompt-test", "x")).lastrowid
        tid = c.execute(
            "INSERT INTO tasks(project_id,dept,title,status,assignee,stage_fails,fail_baseline) "
            "VALUES (?,?,?,'review','商业分析主管',3,10)",
            (pid, "strategy", "需求与验收标准")).lastrowid
        _seed_strategy_team(c, pid)
        _seed_fail_epoch(c, pid, tid, baseline=10, fails=12)
    # Commit first: decide_escalation reads on its own connection.
    wdir = tmp_path / str(pid) / ("task-%d" % tid)
    wdir.mkdir(parents=True)
    (wdir / ("task-%d-maf-sequential-r3.json" % tid)).write_text(
        json.dumps({"empty_reply_diagnostics": []}), encoding="utf-8")
    captured = {}

    def _fake_ask(prompt, model=None, role=None, project_id=None, max_tokens=None):
        captured["prompt"] = prompt
        return ('{"decision": "guide", "cause": "supervisor", "note": "test"}', 100)

    monkeypatch.setattr(dispatch.gateway, "ask", _fake_ask)
    dec, _used = dispatch.decide_escalation(pid, tid, 100000)
    prompt = captured["prompt"]
    assert "本轮次内连续 2 轮驳回" in prompt
    assert "本轮次内累计驳回 2 次" in prompt
    assert "最近一轮 MAF 空回复 0 次" in prompt
    assert "不得自行编造次数" in prompt
    # The lifetime stage_fails (3) must not appear as the round count.
    assert "连续 3 轮驳回" not in prompt
    assert dec["decision"] == "guide"


# ================= item 8-8: archive round files =================

def test_archive_prev_round_files(tmp_path):
    """Previous-run round files move to archive-before-run<N>/; ref/
    and src/ staging are untouched; a second call moves nothing.
    v100 item 1: each round archives into its own round-<NN>/
    subdirectory, so the files land in round-01/ (the v96 layout
    put them at the archive top level, where the next round
    overwrote them)."""
    wdir = tmp_path / "task-907"
    (wdir / "ref").mkdir(parents=True)
    (wdir / "src").mkdir(parents=True)
    for name in ["task-907-maf-sequential-analyst-r1.txt",
                 "task-907-t1-degraded-r1.json",
                 "task-907-maf-sequential-analyst.txt",
                 "task-907-t1-completeness-r1.json"]:
        (wdir / name).write_text("old", encoding="utf-8")
    (wdir / "ref" / "keep.txt").write_text("keep", encoding="utf-8")
    (wdir / "src" / "dispatch.py").write_text("keep", encoding="utf-8")
    moved = dispatch._archive_prev_round_files(str(wdir), 907, run_id=123)
    assert moved == 4
    dest = wdir / "archive-before-run123" / "round-01"
    assert sorted(p.name for p in dest.iterdir()) == [
        "task-907-maf-sequential-analyst-r1.txt",
        "task-907-maf-sequential-analyst.txt",
        "task-907-t1-completeness-r1.json",
        "task-907-t1-degraded-r1.json"]
    assert (wdir / "ref" / "keep.txt").read_text() == "keep"
    assert (wdir / "src" / "dispatch.py").read_text() == "keep"
    assert dispatch._archive_prev_round_files(str(wdir), 907, run_id=123) == 0
    assert dispatch._archive_prev_round_files(str(tmp_path / "no-such-dir"), 907, run_id=1) == 0


# ================= item 8-9: degraded file every round =================

def test_degraded_gate_writes_file_when_all_ok(tmp_path):
    """An all-ok round still writes its verdict file (the r3 file was
    missing, so the observer first read a stale resume-7 file)."""
    body = "## §1 标题\nTC1： [\"a\"] （原始指令引用）\n附录 A：记录 1"
    ok, note, fname = dispatch._t1_degraded_gate(
        body, str(tmp_path), 907, 3,
        True, [], True, [], True, [], True, [])
    assert ok is True
    assert note == ""
    assert fname == "task-907-t1-degraded-r3.json"
    data = json.loads((tmp_path / fname).read_text(encoding="utf-8"))
    assert data["check1"] == {"tc_table_ok": True, "content_ok": True,
                              "citation_ok": True, "completeness_ok": True}
    assert data["problems"] == []
    assert data["floor"]["body_chars"] == len(body)


def test_degraded_gate_still_writes_file_when_problems(tmp_path):
    body = "## §1 标题\nTC1： [\"a\"] （原始指令引用）\n附录 A：记录 1"
    ok, note, fname = dispatch._t1_degraded_gate(
        body, str(tmp_path), 907, 1,
        True, [], True, [], False, ["ref/MISSING.md"], True, [])
    assert ok is True
    assert "MISSING.md" in note
    assert fname == "task-907-t1-degraded-r1.json"
    data = json.loads((tmp_path / fname).read_text(encoding="utf-8"))
    assert data["check1"]["citation_ok"] is False


# ================= item 8-10: TC3-2b 8192 =================

_R3_TC3_2B = (
    "- **TC3-2b 溯源**：`[\"修复后，用精简版文档输入输出限制函数，"
    "断言该文档在 8,192 上限内完整输出、无截断；同时用不合格文档验证三振能力\"]`"
    "（来源：`ref/RUN96-T1-R3-REVIEWER.txt`）。\n"
    "- **核对结论**：TC3-2b 已收窄为 promise 测试。\n")


def test_tc_limit_check_flags_8192_in_real_r3_shape():
    """The r3 doc's actual shape (a bullet with a bracketed assertion
    list, no table row) is flagged."""
    found = dispatch._t1_tc_limit_check(_R3_TC3_2B)
    assert found == ["TC3-2b（断言内数字须写 32,768，不得写 8,192）"]


def test_tc_table_gate_flags_8192_and_passes_32768():
    ok, mm = dispatch._t1_tc_table_gate(_R3_TC3_2B, "指令：上限 32,768")
    assert ok is False
    assert any("32,768" in m for m in mm)
    fixed = _R3_TC3_2B.replace("8,192", "32,768")
    assert dispatch._t1_tc_limit_check(fixed) == []
    ok2, mm2 = dispatch._t1_tc_table_gate(fixed, "指令：上限 32,768")
    assert not any("8,192" in m for m in mm2)


def test_tc_limit_check_ignores_8192_outside_tc3_2b():
    """8192 in another TC's assertion, or in prose outside the TC3-2b
    assertion list, is not this check's business (it is a legitimate
    number elsewhere: CODEX_OUTPUT_ALLOWANCE, the re-review cap)."""
    other = ("- **TC2-3**：`[\"断言在 8192 上限内完整输出\"]`。\n"
             "- **TC3-2a**：`[\"断言同一份文档在 32,768 上限内完整输出\"]`。\n")
    assert dispatch._t1_tc_limit_check(other) == []
    prose = "- **TC3-2b 溯源**：本段文字提到 8192 但断言在别处。\n"
    assert dispatch._t1_tc_limit_check(prose) == []


def test_tc_table_gate_still_flags_table_rows_with_8192():
    """The table-row form is flagged too."""
    table = ("| TC3-2b | [\"断言该文档在 8192 上限内完整输出\"] | x | blocked=false |\n")
    ok, mm = dispatch._t1_tc_table_gate(table, "指令：上限 32,768")
    assert ok is False
    assert any("32,768" in m for m in mm)


# ================= item 8-11: no-landing message =================

def test_nocall_round_message_uses_round_total_not_last_turn():
    """Resume-8 T2 r1: the last turn made 0 calls but an earlier turn
    made 2 read-only calls -- the step summary must not say the round
    called no tool at all."""
    msg, detail = dispatch._nocall_round_message("zero", "fail", 2, 2, "只回了计划")
    assert "调用了工具" in msg
    assert "共 2 次工具调用" in msg
    assert "未调用任何工具" not in msg
    assert "下一轮必须把改动写成补丁" in detail


def test_nocall_round_message_zero_calls_still_says_so():
    msg, _d = dispatch._nocall_round_message("zero", "fail", 2, 0, "只回了计划")
    assert "未调用任何工具" in msg
    msg2, _d2 = dispatch._nocall_round_message("zero", "refuse", 0, 0, "拒绝")
    assert "明确拒绝执行" in msg2 and "未调用任何工具" in msg2


def test_nocall_round_message_refuse_with_calls():
    msg, _d = dispatch._nocall_round_message("nolanding", "refuse", 2, 6, "拒绝")
    assert "明确拒绝执行" in msg
    assert "调用了工具" in msg
