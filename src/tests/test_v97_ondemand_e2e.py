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





# ================= item 1: fill-in =================











# ================= items 1+3: maf_execute end to end =================



# ================= item 2: ref/ missing files =================







# ================= item 4: reviewer boundary =================



# ================= item 5: diagnosis subprocess =================



# ================= item 6: TC3-2b meta-narrative =================







# ================= item 7: ref/*.md glob =================



