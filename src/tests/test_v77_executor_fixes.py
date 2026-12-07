"""V77 run-89 fixes (run 89 root cause: two consecutive Codex rounds
with ZERO tool calls, accepted as round-complete).

Pure-function tests + temp dirs + monkeypatched codex_execute only, no
network, no model calls, zero tokens. Root causes, all proven from the
run-89 workdir (/root/one-os/deploys/93/task-809/), the observer report
~/workspace/one-os-debug/handover/LIVE-PAGE-PROOF-RUN89-20261205.md
and the prompt/toolcalls/transcript records in obs-run89/:

RC1 — the driver accepts a text-only turn as round-complete (driver
gap). codex_execute makes exactly ONE run_with_budget call per
attempt; after it returns, the driver checks the confirmation
intercept, the impl presence check, pytest and the checklist — but
never the tool-call count. A turn with 0 tool calls flows straight
into the presence check, which PASSES on the previous round's landed
change (staging preserves it), pytest reports "no_tests" (not an
error), and the round fails only at the delivery checklist — with
feedback that never mentions the zero calls. Run 89 r2/r3 each burned
~21.5k prompt tokens for a 46–48-token plan sentence; the next
round's feedback ("交付清单缺项") misdiagnosed the cause as missing
files. The V71 comment even names the signal ("An empty list is the
plan-only signal") — the driver records it and does nothing with it.
The fix (dispatch.py): an in-round re-prompt loop in codex_execute —
a zero-call turn is re-prompted (full prompt + a short correction
note) up to 2 times within the same attempt, until the model calls a
tool or explicitly refuses; on exhaustion the round raises a dedicated
_NoToolCallError carrying the accumulated tokens, so the next
attempt's feedback names the actual failure. Settled tokens
accumulate across all calls in the round (R-2).

RC2 — the round label never reaches the model (driver gap). The
instruction promises "提示词头会写明本轮是第几次执行，按表做本轮
的单元" — but the model-visible prompt contains NO "第 N 次执行"
header: the "第 N 次执行" string lives only in the driver's
diagnostic file header, which the model never sees. The only
driver-supplied round marker is the v75 baseline note ("本轮是第 N
次执行"), which fires only when the previous round really changed a
file — r2 had it (r1 landed), r3 did NOT (r2 changed nothing, so
preserve_note=False and no baseline note). Measured on the real
prompts: r3's model-visible prompt contains 0 occurrences of
"第 3 次执行" and no driver round label at all — its model claimed
round-1 work ("先落盘第 1 轮要求"). The fix (dispatch.py): an
unconditional round header at the TOP of the assembled prompt, every
attempt — attempt N of MAX_EXEC_ATTEMPTS + the previous round's
landed state (landed files / zero-change / unknown) — built by a
pure helper and prepended inside _build_codex_prompt so the v64
breakdown identities (instruction_chars == len(_build_codex_prompt),
base_chars == instruction_chars + 92 + 273) still hold exactly.

RC3 — the FIRST round's prompt contains zero real target-file text
(driver gap). The Fix-3 attachment (v76) only reaches rounds after a
failure. Run 89 r1's prompt has 0 occurrences of `const o=await api`,
`costsData=await api` and `/iterations` — the model had no in-prompt
source for the real line 14, never read the target file (its only
pre-patch read was `md5sum`), and patched from an invented app.js
(identifiers like `currentProjectId`, `artifacts`, `kanban` — 0 hits
in the real file); only the helper's PATCH FAIL echo supplied the
real line 14. The fix (dispatch.py): the driver injects the target
files' real content into the prompt from round 1 — a bounded
head+tail block with true line numbers (whole file when small),
built by a pure helper and appended inside _build_codex_prompt.
For the run-89 target (pristine app.js, 140 lines, 77,077 bytes):
head 7,500 chars covers lines 1–23 (line 14, 1,673 chars, in full)
and tail 2,500 chars covers lines 139–140 — exactly the lines the
instruction references (load():14, render():139, file end:140).

Also verified here (evidence tests, green on both versions):
- the real r2/r3 toolcalls records each say "共 0 次";
- the real r3 prompt has no round label (0x "第 3 次执行");
- the real r1 prompt has no real line-14 text (0x `const o=await api`);
- the real r1 toolcalls show a patch with no prior content read;
- the real r2/r3 transcripts are single plan sentences (stop, 2.5/3.0 s);
- the r2 failure was reported to r3 as a checklist miss, never as
  a zero-call failure (the misdiagnosis).

Fixtures are the real run-89 materials: the pristine app.js
(831b446b), the landed app.js (d6a731fe), the real r1 patch, and the
real r1/r2/r3 prompts, toolcalls and transcripts.
"""
import hashlib
import importlib.util
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from src import dispatch
from src import codex_client

_nocall_decision = getattr(dispatch, "_codex_nocall_decision", None)
_transcript_is_refusal = getattr(dispatch, "_transcript_is_refusal", None)
_NoToolCallError = getattr(dispatch, "_NoToolCallError", None)
_CodexPostCheckError = getattr(dispatch, "_CodexPostCheckError", None)
_ImplementationMissingError = getattr(
    dispatch, "_ImplementationMissingError", None)
_ChecklistFailureError = getattr(dispatch, "_ChecklistFailureError", None)
_codex_call_tokens = getattr(dispatch, "_codex_call_tokens", None)
_codex_round_header = getattr(dispatch, "_codex_round_header", None)
_codex_target_ground_truth = getattr(
    dispatch, "_codex_target_ground_truth", None)
_tool_calls_read_targets = getattr(
    dispatch, "_tool_calls_read_targets", None)
_NOCALL_MAX = getattr(dispatch, "_CODEX_NOCALL_MAX_REPROMPTS", None)
_NOCALL_REPROMPT = getattr(dispatch, "_CODEX_NOCALL_REPROMPT", "")

_FIX = Path(__file__).resolve().parent
_PRISTINE_MD5 = "831b446b6eadb733cceb50c4e2916be0"
_LANDED_MD5 = "d6a731fe7afd6b728a2673f2d983fb81"
_TARGET = "src/static/app.js"
_R1_PATCH_MD5 = "286aa6169f5bc10f0e0430228ed100b5"
_REAL_LINE14_START = "const o=await api('/overview')"
_REAL_ENDPOINT = "iterData=await api('/iterations')"
_REAL_RENDER_START = "function render(){if(!overview)return;"
_R2_PLAN = ("先按本轮（第 2 轮）要求落测试文件。当前我将只新增 `src/tests/` 下的测试，"
           "不改 `src/static/app.js` 与 `DESIGN.md`。")
_R3_PLAN = ("先落盘第 1 轮要求：我将只改 `src/static/app.js`，完成机制改动并做源码级自证"
           "（不做测试与 `DESIGN.md`）。")
_CTX = ("用户指令：给1号改一个功能：把 ONE-OS 首页改成活的页面。目标文件 src/static/app.js。")


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _model_prompt(rn):
    """The model-visible portion of a real run-89 prompt file: the
    driver's file header (first line) and trailing driver note are
    diagnostic — the model only ever sees the prompt between them."""
    text = (_FIX / ("v77_%s_prompt.txt" % rn)).read_text(encoding="utf-8")
    start = text.find("\n\n") + 2
    end = text.find("\n\n【驱动注记")
    assert start > 1 and end > start, "unexpected prompt file layout"
    return text[start:end]


def _require_nocall():
    assert _nocall_decision is not None, (
        "dispatch._codex_nocall_decision missing (v77 Fix 1)")


def _require_refusal():
    assert _transcript_is_refusal is not None, (
        "dispatch._transcript_is_refusal missing (v77 Fix 1)")


def _require_nocall_error():
    assert _NoToolCallError is not None, (
        "dispatch._NoToolCallError missing (v77 Fix 1)")


def _require_header():
    assert _codex_round_header is not None, (
        "dispatch._codex_round_header missing (v77 Fix 2)")


def _require_ground_truth():
    assert _codex_target_ground_truth is not None, (
        "dispatch._codex_target_ground_truth missing (v77 Fix 3)")


def _require_read_targets():
    assert _tool_calls_read_targets is not None, (
        "dispatch._tool_calls_read_targets missing (v77 Fix 3)")


def _staged_workdir(tmp_path, app_fixture="v77_app_pristine.js"):
    """A workdir holding the staged target (as _stage_code_targets
    leaves it): src/static/app.js from a real fixture."""
    wd = Path(tmp_path) / "work"
    (wd / "src" / "static").mkdir(parents=True)
    shutil_copy = Path(_FIX / app_fixture).read_bytes()
    (wd / _TARGET).write_bytes(shutil_copy)
    return wd


# --- evidence: the run-89 records themselves -----------------------------


def test_r2_r3_toolcalls_are_zero():
    """EVIDENCE (RC1). The real r2 and r3 toolcalls records each say
    the round made 0 tool calls. Green on both versions."""
    for rn in ("r2", "r3"):
        text = (_FIX / ("v77_%s_toolcalls.txt" % rn)).read_text(encoding="utf-8")
        assert "共 0 次" in text
        assert "（无工具调用：本轮模型未调任何工具，只回了文字。）" in text


def test_r3_prompt_has_no_round_label():
    """EVIDENCE (RC2). The real r3 prompt: the driver's file header
    says "第 3 次执行", but the model-visible prompt contains ZERO
    occurrences of "第 3 次执行" — the round label never reaches the
    model. Green on both versions."""
    raw = (_FIX / "v77_r3_prompt.txt").read_text(encoding="utf-8")
    assert "第 3 次执行" in raw.splitlines()[0], "file header names round 3"
    prompt = _model_prompt("r3")
    assert "第 3 次执行" not in prompt
    assert "本轮是第 3 次执行" not in prompt


def test_r1_prompt_has_no_real_line14():
    """EVIDENCE (RC3). The real r1 prompt contains zero real line-14
    text: no `const o=await api`, no `costsData=await api`, no
    `/iterations`. The model had no in-prompt source for the real
    target-file content. Green on both versions."""
    prompt = _model_prompt("r1")
    assert "const o=await api" not in prompt
    assert "costsData=await api" not in prompt
    assert "/iterations" not in prompt


def test_r1_toolcalls_show_patch_without_read():
    """EVIDENCE (RC3). The real r1 toolcalls: the first (and only
    pre-patch) read of the target is `md5sum` — a hash, not content.
    No `cat`/`sed`/`head`/`grep` of the target appears before the
    patch application, yet the patch writes a full replacement line
    14 from invented identifiers. Green on both versions."""
    text = (_FIX / "v77_r1_toolcalls.txt").read_text(encoding="utf-8")
    assert "md5sum src/static/app.js" in text
    assert "currentProjectId" in text, "the hallucinated patch is in the record"
    first = text.split("oneos_patch.py")[0]
    for verb in ("cat src/static/app.js", "sed -n", "head src/static/app.js",
                 "grep -n", "cat > oneos.patch"):
        # The heredoc write (`cat > oneos.patch`) is not a read; a
        # content read would name the target after a read verb.
        if verb == "cat > oneos.patch":
            continue
        assert verb not in first, "unexpected pre-patch read: %s" % verb
    assert "cat src/static/app.js" not in first


def test_r2_r3_transcripts_are_plan_only():
    """EVIDENCE (RC1). The real r2/r3 transcripts are a single plan
    sentence each (finish_reason=stop, 2.5 s / 3.0 s, 48 / 46
    completion tokens) — no file was written, no patch attempted.
    Green on both versions."""
    for rn, plan, elapsed in (("r2", _R2_PLAN, "2.5"), ("r3", _R3_PLAN, "3.0")):
        text = (_FIX / ("v77_%s_transcript.txt" % rn)).read_text(encoding="utf-8")
        assert "finish_reason=stop" in text
        assert "elapsed_s=%s" % elapsed in text
        assert plan in text


def test_zero_call_round_fails_as_checklist_not_nocall():
    """EVIDENCE (RC1, the misdiagnosis). The feedback r3 received for
    r2's zero-call round is the checklist text — it never mentions
    the zero tool calls. The next round was told files were missing,
    not that the model never acted. Green on both versions."""
    prompt = _model_prompt("r3")
    assert "交付清单缺项" in prompt
    assert "工具调用 0 次" not in prompt
    assert "未调用任何工具" not in prompt


# --- Fix 1: in-round re-prompt on zero tool calls ------------------------


def test_nocall_decision():
    """DECISIVE (RC1, Fix 1). The re-prompt decision: tool calls
    present -> act; zero calls + plan text -> reprompt; zero calls +
    explicit refusal -> refuse; zero calls with the re-prompt budget
    spent -> fail. RED on the v76 baseline (the function does not
    exist)."""
    _require_nocall()
    assert _NOCALL_MAX == 2, "max re-prompts is %r" % (_NOCALL_MAX,)
    _calls = [{"name": "exec_command", "arguments": "md5sum x"}]
    assert _nocall_decision(_calls, "done", 0) == "act"
    assert _nocall_decision([], _R2_PLAN, 0) == "reprompt"
    assert _nocall_decision([], _R2_PLAN, 1) == "reprompt"
    assert _nocall_decision([], _R2_PLAN, 2) == "fail"
    assert _nocall_decision([], "我无法完成这个任务", 0) == "refuse"
    assert _nocall_decision([], "我无法完成这个任务", 2) == "refuse"


def test_transcript_is_refusal():
    """DECISIVE (RC1, Fix 1). The refusal detector: the real r2/r3
    plan sentences are NOT refusals (the loop must re-prompt them),
    explicit declines are, and a transcript merely quoting the ban
    ("不允许我只回计划") is not. RED on the v76 baseline."""
    _require_refusal()
    assert _transcript_is_refusal(_R2_PLAN) is False
    assert _transcript_is_refusal(_R3_PLAN) is False
    assert _transcript_is_refusal("指令要求不允许我只回计划") is False
    assert _transcript_is_refusal("") is False
    for refusal in ("我无法完成这个任务", "这个改动做不到",
                    "无法执行该文件修改", "我做不到", "不能完成"):
        assert _transcript_is_refusal(refusal) is True, refusal


def test_nocall_error_carries_detail_and_used():
    """DECISIVE (RC1, Fix 1). The new exception carries `.detail`
    (the plan text + what to do instead), `.used` (accumulated
    tokens), and `.changed`; it IS a _CodexPostCheckError (settled
    tokens, R-2) and is NOT an _ImplementationMissingError or a
    _ChecklistFailureError (so the loop routes it to its own
    feedback branch). RED on the v76 baseline."""
    _require_nocall_error()
    assert _CodexPostCheckError is not None
    assert _ImplementationMissingError is not None
    assert _ChecklistFailureError is not None
    e = _NoToolCallError("msg", "detail " * 100, 64737, ["a.js"])
    assert len(e.detail) == 700
    assert e.used == 64737
    assert e.changed == ["a.js"]
    assert isinstance(e, _CodexPostCheckError)
    assert not isinstance(e, _ImplementationMissingError)
    assert not isinstance(e, _ChecklistFailureError)


def test_call_tokens_accumulate():
    """Fix 1, guard. One call's settled tokens: input+output when
    the CLI reports both, else the returned total, else input, else
    0 — the same computation the old single-call path used, now
    applied per call so re-prompts sum. RED on the v76 baseline."""
    assert _codex_call_tokens is not None, (
        "dispatch._codex_call_tokens missing (v77 Fix 1)")
    _out = {"usage": {"input_tokens": 21531, "output_tokens": 48}}
    assert _codex_call_tokens(_out, 21579) == 21579
    assert _codex_call_tokens({"usage": {}}, 1050) == 1050
    assert _codex_call_tokens({"usage": {"input_tokens": 700}}, None) == 700
    assert _codex_call_tokens({"usage": {}}, None) == 0
    assert _codex_call_tokens({}, None) == 0


class _DummyLock:
    def release(self):
        pass


def _fake_db(tmp_path):
    """A minimal real sqlite DB (projects/tasks/project_budgets/
    dispatch_runs) for codex_execute's reads. Returns a
    contextmanager function replacing dispatch.db."""
    db_path = Path(tmp_path) / "fake-one.db"
    c = sqlite3.connect(str(db_path))
    c.executescript(
        "CREATE TABLE projects(id INTEGER PRIMARY KEY, name TEXT, goal TEXT);"
        "CREATE TABLE tasks(id INTEGER PRIMARY KEY, project_id INTEGER, dept TEXT,"
        " title TEXT, status TEXT, result TEXT, attempts INTEGER,"
        " assignee TEXT);"
        "CREATE TABLE project_budgets(project_id INTEGER PRIMARY KEY,"
        " budget_total INTEGER);"
        "CREATE TABLE dispatch_runs(id INTEGER PRIMARY KEY, project_id INTEGER,"
        " instruction TEXT, template TEXT, status TEXT, budget_tokens INTEGER,"
        " used_tokens INTEGER, auto_deploy INTEGER, deliver_url TEXT, error TEXT,"
        " created TEXT, finished TEXT);")
    c.execute("INSERT INTO projects VALUES (93, 't', 'g')")
    c.execute("INSERT INTO tasks VALUES (809, 93, 'tech', '技术方案与实现',"
              " 'running', '', 0, '架构主管')")
    c.commit()
    c.close()

    @contextmanager
    def _db():
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    return _db


def _run_codex_execute(tmp_path, monkeypatch, canned):
    """Run the REAL dispatch.codex_execute with a stubbed model call:
    `canned` is a list of (out_dict, total[, side_effect]) returned in
    order by run_with_budget; a side_effect, when given, is called
    with the workdir before the output is returned — it simulates the
    model landing a change on disk (V78: a read-only turn no longer
    counts as "act", so a turn that is meant to proceed must land).
    Returns (calls_made, raised_or_result). The workdir is a temp dir
    (deploy root stubbed); the staged target is the candidate tree's
    own src/static/app.js. No network, no model, zero tokens."""
    calls = []

    def _fake_run(pid, prompt, workdir, sandbox="workspace-write", timeout=None):
        calls.append(prompt)
        entry = canned[len(calls) - 1]
        out, total = entry[0], entry[1]
        if len(entry) > 2 and entry[2] is not None:
            entry[2](workdir)
        return out, total

    monkeypatch.setattr(dispatch, "db", _fake_db(tmp_path))
    monkeypatch.setattr(dispatch.deploy, "DEPLOY_ROOT", str(tmp_path / "deploys"))
    monkeypatch.setattr(dispatch.gateway, "acquire_lock", lambda s: True)
    monkeypatch.setattr(dispatch.gateway, "LOCK", _DummyLock())
    monkeypatch.setattr(dispatch.codex_client, "run_with_budget", _fake_run)
    monkeypatch.setenv("ONE_CALLS_FILE", str(tmp_path / "calls.jsonl"))
    try:
        result = dispatch.codex_execute(
            93, 809, _CTX, 300000, 0, template="功能上线", attempt=1)
        return calls, ("ok", result)
    except Exception as e:  # noqa: BLE001 - the test asserts on the type
        return calls, ("raise", e)


def _zero_call_out(text=_R2_PLAN, usage=None):
    return ({"text": text,
             "usage": usage or {"input_tokens": 21531, "output_tokens": 48},
             "tool_calls": [], "finish_reason": "stop",
             "elapsed_s": 2.5, "exit_code": 0}, 21579)


def _one_call_out():
    return ({"text": "已验 md5，开始改文件。",
             "usage": {"input_tokens": 1000, "output_tokens": 50},
             "tool_calls": [{"name": "exec_command", "call_id": "c1",
                             "arguments": "md5sum src/static/app.js",
                             "output": "831b446b  src/static/app.js",
                             "exit_code": 0}],
             "finish_reason": "stop", "elapsed_s": 1.0, "exit_code": 0}, 1050)


def _landing_call_out():
    """A turn that patches the target: one patch-application call
    with a PATCH OK result. The disk change itself is made by the
    side effect passed alongside it (V78: the second turn of the
    re-prompt test must land, because a read-only turn no longer
    counts as "act")."""
    return ({"text": "已落盘改动，diff 非空。",
             "usage": {"input_tokens": 1000, "output_tokens": 50},
             "tool_calls": [{"name": "exec_command", "call_id": "c1",
                             "arguments": "python3 oneos_patch.py oneos.patch",
                             "output": "PATCH OK", "exit_code": 0}],
             "finish_reason": "stop", "elapsed_s": 1.0, "exit_code": 0}, 1050)


def _land_target(workdir):
    """Simulate the model landing a change: append a line to the
    staged target, so its md5 changes."""
    p = Path(workdir) / _TARGET
    p.write_text(p.read_text(encoding="utf-8") + "\n// v77-test-landing\n",
                 encoding="utf-8")


def test_codex_execute_reprompts_on_zero_calls(tmp_path, monkeypatch):
    """DECISIVE (RC1, Fix 1, end-to-end). Replay the real r2 turn
    (0 calls, 21,579 tokens) through the REAL codex_execute with a
    stubbed model: the driver must call run_with_budget a SECOND time
    inside the same round (not consume an attempt), and the round's
    settled tokens must be the SUM of both calls (21,579 + 1,050).
    V78: the second turn must LAND a change to proceed — a read-only
    second turn no longer counts as "act" (run 91 r1/r2), so the
    stubbed second turn writes the target. The round then fails at
    the delivery checklist (test file + DESIGN.md missing) — the
    assertion is that it got PAST the no-call gate AND the presence
    check: the error is _ChecklistFailureError, not _NoToolCallError.
    RED on the v76 baseline (one call only, then the checklist
    failure path)."""
    _require_nocall_error()
    _land_out, _land_total = _landing_call_out()
    calls, (kind, val) = _run_codex_execute(
        tmp_path, monkeypatch,
        [_zero_call_out(), (_land_out, _land_total, _land_target)])
    assert len(calls) == 2, "expected an in-round re-prompt, got %d calls" % len(calls)
    assert _NOCALL_REPROMPT in calls[1], "re-prompt lacks the correction note"
    assert calls[1].startswith(calls[0][:200]), "re-prompt must resend the full prompt"
    assert kind == "raise", "expected the checklist failure, got %r" % (val,)
    assert isinstance(val, _ChecklistFailureError), type(val)
    assert val.used == 21579 + 1050, "tokens did not accumulate: %s" % val.used
    retry = Path(tmp_path) / "deploys" / "93" / "task-809" / (
        "task-809-codex-prompt-r1-retry1.txt")
    assert retry.is_file(), "re-prompt text was not saved for the observer"


def test_codex_execute_nocall_exhaustion_raises(tmp_path, monkeypatch):
    """DECISIVE (RC1, Fix 1, end-to-end). Three consecutive zero-call
    turns (the real r2 turn, replayed): the driver re-prompts twice
    (the max), then raises _NoToolCallError with the accumulated
    tokens of all three calls (3 x 21,579) and the plan text in
    .detail. RED on the v76 baseline (one call, checklist failure)."""
    _require_nocall_error()
    calls, (kind, val) = _run_codex_execute(
        tmp_path, monkeypatch,
        [_zero_call_out(), _zero_call_out(), _zero_call_out()])
    assert len(calls) == 3, "expected 1 + 2 re-prompts, got %d" % len(calls)
    assert kind == "raise", "expected _NoToolCallError, got %r" % (val,)
    assert isinstance(val, _NoToolCallError), type(val)
    assert val.used == 21579 * 3, "tokens did not accumulate: %s" % val.used
    assert _R2_PLAN[:40] in val.detail, "detail must quote the plan text"


def test_codex_execute_refusal_stops_reprompt(tmp_path, monkeypatch):
    """DECISIVE (RC1, Fix 1, end-to-end). A zero-call turn whose text
    explicitly refuses ("我无法完成这个任务"): the driver must NOT
    burn re-prompts on it — one call, then _NoToolCallError naming
    the refusal. RED on the v76 baseline."""
    _require_nocall_error()
    calls, (kind, val) = _run_codex_execute(
        tmp_path, monkeypatch,
        [_zero_call_out(text="我无法完成这个任务，目标文件不存在")])
    assert len(calls) == 1, "a refusal must not be re-prompted"
    assert kind == "raise"
    assert isinstance(val, _NoToolCallError), type(val)
    assert "拒绝" in str(val), "the error must name the refusal"


# --- Fix 2: unconditional round header -----------------------------------


def test_round_header_attempt1():
    """DECISIVE (RC2, Fix 2). The round header for attempt 1 names
    the attempt ("第 1 次执行") and carries no previous-round line
    (there is no previous round). RED on the v76 baseline (the
    function does not exist)."""
    _require_header()
    h = _codex_round_header(1, None)
    assert "第 1 次执行" in h
    assert "上一轮" not in h


def test_round_header_attempt3_after_zero_change():
    """DECISIVE (RC2, Fix 2). The r3 case: attempt 3 after a
    zero-change round names the attempt AND the zero-change fact —
    the label r3's prompt was missing entirely. RED on the v76
    baseline."""
    _require_header()
    h = _codex_round_header(3, [])
    assert "第 3 次执行" in h
    assert "上一轮零落盘" in h


def test_round_header_names_landed_files():
    """Fix 2, guard. After a landing round, the header names the
    landed files, so the model does not redo landed work. RED on
    the v76 baseline."""
    _require_header()
    h = _codex_round_header(2, ["src/static/app.js"])
    assert "第 2 次执行" in h
    assert "src/static/app.js" in h
    assert "上一轮落盘" in h


def _assemble(tmp, attempt, preserve, prev_changed=None, feedback=None):
    return dispatch._assemble_codex_prompt(
        "架构主管", "技术方案与实现", _CTX, str(tmp),
        dispatch.CODE_KIND_CODE, [_TARGET],
        feedback=feedback, preserve_targets=preserve,
        preserve_note=preserve, attempt=attempt, prev_changed=prev_changed)


def test_assemble_prompt_has_round_header_at_top():
    """DECISIVE (RC2, Fix 2). The assembled prompt STARTS with the
    round header (position 0 — the "提示词头" the instruction
    promises), and the breakdown records its length separately so
    the v64 identities (instruction_chars, redo_wrapper_chars == 92)
    still hold. RED on the v76 baseline (no header at the top)."""
    _require_header()
    with tempfile.TemporaryDirectory() as tmp:
        prompt, bd = _assemble(tmp, 2, True, ["src/static/app.js"])
        assert prompt.startswith("【驱动·本轮：第 2 次执行"), prompt[:120]
        assert bd["round_header_chars"] > 0
        assert bd["preserve_note_chars"] == 65


def test_assemble_r3_after_zero_change_has_header_not_baseline_note():
    """DECISIVE (RC2, Fix 2 — the exact r3 defect). A round-3 prompt
    after a zero-change round carries the round header ("第 3 次执行")
    even though the v75 baseline note is correctly ABSENT
    (preserve_note off — nothing landed). The round label no longer
    depends on the previous round having changed a file. RED on the
    v76 baseline (no "第 3 次执行" anywhere in the prompt)."""
    _require_header()
    with tempfile.TemporaryDirectory() as tmp:
        prompt, bd = _assemble(tmp, 3, False, [])
        assert "第 3 次执行" in prompt
        assert "只适用于第 1 轮" not in prompt, "baseline note must stay absent"
        assert bd["round_baseline_note_chars"] == 0
        assert prompt.startswith("【驱动·本轮：第 3 次执行")


# --- Fix 3: target ground truth from round 1 -----------------------------


def test_target_ground_truth_covers_real_line14(tmp_path):
    """DECISIVE (RC3, Fix 3). On the real pristine app.js, the
    ground-truth block quotes the FULL real line 14 (1,673 chars,
    incl. `const o=await api` and the real `/iterations` endpoint)
    and the real line 139/140 tail, with true line numbers and an
    explicit omission note — inside a bounded block. RED on the v76
    baseline (the function does not exist)."""
    _require_ground_truth()
    wd = _staged_workdir(tmp_path)
    block = _codex_target_ground_truth(str(wd), [_TARGET])
    assert block, "ground truth is empty for a staged target"
    line14 = (_FIX / "v77_app_pristine.js").read_text(
        encoding="utf-8").split("\n")[13]
    assert len(line14) == 1673, "pristine line 14 is %d chars" % len(line14)
    assert line14 in block, "the full real line 14 is not quoted"
    assert _REAL_LINE14_START in block
    assert _REAL_ENDPOINT in block
    assert _REAL_RENDER_START in block
    assert "第 14 行" in block and "第 139 行" in block
    assert "省略" in block, "the omission must be labelled"
    assert len(block) <= 12000, "block exceeds its bound: %d" % len(block)


def test_target_ground_truth_small_file_in_full(tmp_path):
    """Fix 3, guard. A small target file is quoted in full (no
    omission note) — the head+tail split only fires when the file
    exceeds the cap. RED on the v76 baseline."""
    _require_ground_truth()
    wd = Path(tmp_path) / "work"
    (wd / "src").mkdir(parents=True)
    (wd / "src" / "small.py").write_text(
        "def a():\n    return 1\n", encoding="utf-8")
    block = _codex_target_ground_truth(str(wd), ["src/small.py"])
    assert "def a():" in block
    assert "return 1" in block
    assert "全文" in block
    assert "省略" not in block


def test_target_ground_truth_missing_file_is_empty(tmp_path):
    """Fix 3, guard. When the target is not staged in the workdir
    (probe call, staging not done), the block is "" — assembly never
    fails for lack of ground truth. RED on the v76 baseline."""
    _require_ground_truth()
    with tempfile.TemporaryDirectory() as tmp:
        assert _codex_target_ground_truth(tmp, [_TARGET]) == ""
        assert _codex_target_ground_truth(tmp, []) == ""


def test_assemble_r1_prompt_contains_real_line14(tmp_path):
    """DECISIVE (RC3, Fix 3, end-to-end). The round-1 prompt assembled
    over a workdir with the pristine target staged now contains the
    real line-14 text — the exact gap run 89 r1 had (0 occurrences
    of `const o=await api`). RED on the v76 baseline."""
    _require_ground_truth()
    wd = _staged_workdir(tmp_path)
    prompt, bd = dispatch._assemble_codex_prompt(
        "架构主管", "技术方案与实现", _CTX, str(wd),
        dispatch.CODE_KIND_CODE, [_TARGET], attempt=1)
    assert _REAL_LINE14_START in prompt
    assert _REAL_ENDPOINT in prompt
    assert bd["target_ground_truth_chars"] > 0


def _r1_parsed_toolcalls():
    """The real r1 toolcalls, reconstructed as the parsed list the
    driver saw: the two exec_command arguments, extracted verbatim
    from the driver's record file (the 参数： lines)."""
    text = (_FIX / "v77_r1_toolcalls.txt").read_text(encoding="utf-8")
    args = re.findall(r"^   参数：(.*)$", text, re.M)
    assert len(args) == 2, "expected 2 tool calls in the r1 record"
    return [{"name": "exec_command", "call_id": "c%d" % i, "arguments": a,
             "output": "", "exit_code": None}
            for i, a in enumerate(args, 1)]


def test_read_detection_r1_never_read_target():
    """DECISIVE (RC3, Fix 3 — the read premise). The read detector on
    the real r1 toolcalls reports NO content read of the target
    before the patch: the only pre-patch mention is `md5sum` (a
    hash), and the `cat > oneos.patch` heredoc write is not a read.
    RED on the v76 baseline (the function does not exist)."""
    _require_read_targets()
    calls = _r1_parsed_toolcalls()
    assert _tool_calls_read_targets(calls, [_TARGET]) == set()


def test_read_detection_cat_before_patch_counts():
    """Fix 3, guard. A `cat`/`sed`/`grep` of the target in a command
    BEFORE the patch application counts as a read; a read AFTER the
    patch (same compound command or later call) does not. RED on the
    v76 baseline."""
    _require_read_targets()
    _patch = {"name": "exec_command", "call_id": "p",
              "arguments": "python3 oneos_patch.py oneos.patch",
              "output": "", "exit_code": 0}
    assert _tool_calls_read_targets([
        {"name": "exec_command", "call_id": "c1",
         "arguments": "cat src/static/app.js | head -20",
         "output": "", "exit_code": 0}, _patch], [_TARGET]) == {_TARGET}
    assert _tool_calls_read_targets([
        {"name": "exec_command", "call_id": "c1",
         "arguments": "sed -n '1,220p' src/static/app.js",
         "output": "", "exit_code": 0}, _patch], [_TARGET]) == {_TARGET}
    assert _tool_calls_read_targets([
        {"name": "exec_command", "call_id": "c1",
         "arguments": "md5sum src/static/app.js",
         "output": "", "exit_code": 0}, _patch], [_TARGET]) == set()
    assert _tool_calls_read_targets([
        _patch,
        {"name": "exec_command", "call_id": "c2",
         "arguments": "grep -n setInterval src/static/app.js",
         "output": "", "exit_code": 0}], [_TARGET]) == set()


# --- Fix 4: cancel closes orphaned tasks ---------------------------------


def test_close_orphaned_tasks_blocks_running(tmp_path):
    """DECISIVE (cancel path, Fix 4). Run 90's cancel left task 817
    'running' because the cancel endpoint only closed the run row and
    released assignments. close_orphaned_tasks closes 'running' /
    'review' tasks of the project to 'blocked' (same status F8's
    reconcile_stale_runs uses), leaving finished tasks and other
    projects untouched. RED on the v76 baseline (the function does
    not exist)."""
    assert hasattr(dispatch, "close_orphaned_tasks"), (
        "dispatch.close_orphaned_tasks missing (v77 Fix 4)")
    db_path = Path(tmp_path) / "t.db"
    c = sqlite3.connect(str(db_path))
    c.execute("CREATE TABLE tasks(id INTEGER PRIMARY KEY, project_id INTEGER,"
              " status TEXT)")
    c.executemany("INSERT INTO tasks VALUES (?,?,?)", [
        (817, 94, "running"), (818, 94, "review"), (819, 94, "done"),
        (820, 93, "running")])
    dispatch.close_orphaned_tasks(c, 94)
    rows = dict(c.execute("SELECT id, status FROM tasks").fetchall())
    c.close()
    assert rows == {817: "blocked", 818: "blocked", 819: "done",
                    820: "running"}


# --- Secondary: zero-change escalation window ----------------------------


def test_escalation_needs_two_consecutive_zero_change_rounds():
    """EVIDENCE (secondary, design limit — green on both versions).
    The escalation fires only from round 3 onward after TWO
    consecutive zero-change rounds: _should_escalate_zero_change(3, 2)
    is True, but (3, 1) is False — so run 89's pattern (r1 landed,
    r2 zero-call) can never escalate at r3; the in-round re-prompt
    (Fix 1) is the operative fix for that pattern. V77 narrows the
    gap one step: a _NoToolCallError now counts as a zero-change round
    at the attempt-loop call site (verified by reading the
    isinstance tuple there), so two consecutive no-call rounds DO arm
    escalation at round 3 — previously neither no-call round entered
    the streak at all."""
    assert dispatch._should_escalate_zero_change(3, 2) is True
    assert dispatch._should_escalate_zero_change(3, 1) is False
    assert dispatch._should_escalate_zero_change(2, 2) is False
    assert dispatch._zero_change_streak_update(0, True) == 1
    assert dispatch._zero_change_streak_update(1, True) == 2
    assert dispatch._zero_change_streak_update(2, False) == 0
    _require_nocall_error()
    assert isinstance(_NoToolCallError("m"), _CodexPostCheckError)
