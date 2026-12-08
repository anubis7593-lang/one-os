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









# ================= item 2: deliver =================





# ================= item 3: daemon threads =================





# ================= item 5: X.md example =================





# ================= item 6: T2 gate + prompt cap + estimate =================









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



# ================= item 8-4: redo re-pick =================







# ================= item 8-5: measured escalation counts =================

def _seed_fail_epoch(c, pid, tid, baseline, fails):
    c.execute("UPDATE tasks SET fail_baseline=? WHERE id=?", (baseline, tid))
    for _i in range(fails):
        c.execute(
            "INSERT INTO review_records(task_id,stage,verdict,problems) VALUES (?,?,?,?)",
            (tid, "dept", "fail", "x"))






# ================= item 8-8: archive round files =================



# ================= item 8-9: degraded file every round =================





# ================= item 8-10: TC3-2b 8192 =================

_R3_TC3_2B = (
    "- **TC3-2b 溯源**：`[\"修复后，用精简版文档输入输出限制函数，"
    "断言该文档在 8,192 上限内完整输出、无截断；同时用不合格文档验证三振能力\"]`"
    "（来源：`ref/RUN96-T1-R3-REVIEWER.txt`）。\n"
    "- **核对结论**：TC3-2b 已收窄为 promise 测试。\n")










# ================= item 8-11: no-landing message =================





