"""V78 run-91 fixes (run 91 root cause: every Codex turn made exactly
ONE read-only tool call and then stopped — the v77 in-round re-prompt
only fired on a ZERO-call turn, so a single read ended the round and
burned a whole next round on the same prompt; and the zero-change
escalation's "最小一步……即停" wording steered r3 to redo r1's unit
instead of its own DESIGN.md unit).

Pure-function tests + temp dirs + monkeypatched codex_execute only, no
network, no model calls, zero tokens. Root causes, all proven from the
run-91 workdir (/root/one-os/deploys/95/task-827/), the observer report
~/workspace/one-os-debug/handover/LIVE-PAGE-PROOF-RUN91-20261205.md
and the prompt/toolcalls/transcript records in obs-run91/:

RC1 — the driver accepts a read-only turn as round-complete (driver
gap). v77 Fix 1's decision (`_codex_nocall_decision`) returns "act"
whenever `tool_calls` is non-empty, so a turn with exactly one read
call passes the gate. Run 91 r1 (50,873 tokens, 5.7 s, 235 completion
tokens) made one call — `md5sum && sed -n '1,40p' && tail -n 5` — then
ended with finish_reason=stop, self-reporting non-completion ("第 1 轮
未完成落盘……尚未执行你要求的补丁写入步骤"); r2 (50,376 tokens, 7.4 s,
331 tokens) made one grep call, correctly diagnosed r1's change was
absent ("检测到第1轮改动未落盘……本轮需补做第1轮机制改动") and then
also stopped without patching. Two rounds burned 101,249 tokens for
two read commands and zero bytes landed. The fix (dispatch.py): the
in-round re-prompt decision is generalized from zero-call turns to
ANY turn that lands nothing — landing is measured on disk with the
same _codex_changed_files measurement the post-checks use (oneos.patch
excluded, so a failed patch is not a landing); a no-landing turn is
re-prompted (full prompt + a correction note that honestly says the
turn landed nothing, not that it called no tool) until a patch lands
or the model explicitly refuses; on exhaustion the round raises the
same _NoToolCallError (its docstring is generalized), so the next
attempt's feedback names the read-without-write failure and the
zero-change streak counts it like a zero-call round.

RC2 — the zero-change escalation text contradicts the round table
(driver text). It fired for the first time in the live-page series
(run 91 r3: header + 113-char appended text + ref compact 449 chars)
and landed a change — but its text said "本轮只做最小一步：直接打开
目标文件，写下指令要求的第一个改动，确认 diff 非空后即停" — that is
r1's unit, not r3's DESIGN.md unit, and "即停" guarantees the test
file and DESIGN.md can never appear in the same round. The fix
(dispatch.py): rewrite the constant — keep "直接打开目标文件", drop
"最小一步……即停", require continuing to complete this round's own
unit after the catch-up change. The v69 test pinning "只做最小一步"
is updated with this reason (the pinned wording is the defect).

RC3 (secondary) — a partial landing is detected only by file
presence, not content (driver gap). Run 91 r3's landing passed the
presence check (md5 changed) but missed the timer (setInterval 0x)
and the /overview render; the checklist failure then listed only the
missing files (test file, DESIGN.md), saying nothing about the landed
change's missing sub-items — so the next round would write tests
against incomplete code. The driver cannot parse the instruction's
sub-items generically, so no content check is invented: the fix is
that a checklist failure after a landing now carries an explicit
partial-landing warning in its detail (the landed change may cover
only part of the round's unit; verify every sub-item by grep before
doing the next unit). The content-gap detection itself is a residual.

Also verified here (evidence tests, green on both versions):
- the real r1/r2 toolcalls each record exactly 1 read-only call;
- the real r1/r2 transcripts self-report non-completion and end stop;
- the real r3 prompt carries the escalation with "只做最小一步" + "即停";
- the real r3 patch applies cleanly to pristine and yields b45383c9,
  with setInterval 0x (no timer ever attempted).

Fixtures are the real run-91 materials: the pristine app.js
(831b446b), the landed app.js (b45383c9), the real r3 patch, and the
real r1/r2/r3 prompts, toolcalls and transcripts.
"""
import difflib
import hashlib
import re
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from src import dispatch
from src import codex_client

try:
    from src import oneos_patch
except ImportError:
    oneos_patch = None

_nolanding_decision = getattr(dispatch, "_codex_nolanding_decision", None)
_nocall_decision = getattr(dispatch, "_codex_nocall_decision", None)
_transcript_is_refusal = getattr(dispatch, "_transcript_is_refusal", None)
_NoToolCallError = getattr(dispatch, "_NoToolCallError", None)
_CodexPostCheckError = getattr(dispatch, "_CodexPostCheckError", None)
_ImplementationMissingError = getattr(
    dispatch, "_ImplementationMissingError", None)
_ChecklistFailureError = getattr(dispatch, "_ChecklistFailureError", None)
_codex_call_tokens = getattr(dispatch, "_codex_call_tokens", None)
_partial_note = getattr(dispatch, "_checklist_partial_note", None)
_NOCALL_MAX = getattr(dispatch, "_CODEX_NOCALL_MAX_REPROMPTS", None)
_NOCALL_REPROMPT = getattr(dispatch, "_CODEX_NOCALL_REPROMPT", "")
_NOLANDING_REPROMPT = getattr(dispatch, "_CODEX_NOLANDING_REPROMPT", "")

_FIX = Path(__file__).resolve().parent
_PRISTINE_MD5 = "831b446b6eadb733cceb50c4e2916be0"
_LANDED_MD5 = "b45383c9efa064f162131bcf2af6d2cb"
_TARGET = "src/static/app.js"
_R3_PATCH_MD5 = "6cfec792f3425e96cabf2297d1cd3243"
_CTX = ("用户指令：给1号改一个功能：把 ONE-OS 首页改成活的页面。目标文件 src/static/app.js。")


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _require_nolanding():
    assert _nolanding_decision is not None, (
        "dispatch._codex_nolanding_decision missing (v78 Fix 1)")


def _require_nolanding_reprompt():
    assert _NOLANDING_REPROMPT, (
        "dispatch._CODEX_NOLANDING_REPROMPT missing (v78 Fix 1)")


def _require_partial_note():
    assert _partial_note is not None, (
        "dispatch._checklist_partial_note missing (v78 Fix 3)")


def _require_helper():
    assert oneos_patch is not None, "src/oneos_patch.py missing"


def _require_nocall_error():
    assert _NoToolCallError is not None, (
        "dispatch._NoToolCallError missing (v77 Fix 1)")


# --- evidence: the run-91 records themselves -----------------------------


def test_r1_r2_toolcalls_are_single_read():
    """EVIDENCE (RC1). The real r1/r2 toolcalls records each say
    "共 1 次" — exactly one exec_command, a read (md5sum + sed /
    md5sum + rg), no patch application, no file write. Green on both
    versions."""
    for rn in ("r1", "r2"):
        text = (_FIX / ("v78_toolcalls-%s.txt" % rn)).read_text(encoding="utf-8")
        assert "共 1 次" in text
        args = re.findall(r"^   参数：(.*)$", text, re.M)
        assert len(args) == 1, "expected 1 tool call in the %s record" % rn
        assert "md5sum" in args[0]
        assert "oneos_patch.py" not in args[0]
        assert "oneos.patch" not in args[0]


def test_r1_r2_transcripts_self_report_noncompletion():
    """EVIDENCE (RC1). The real r1 transcript self-reports
    non-completion ("第 1 轮未完成落盘……尚未执行你要求的补丁写入步骤")
    and still ends the turn (finish_reason=stop); the real r2
    transcript correctly diagnoses r1's change absent ("检测到第1轮
    改动未落盘") and then also stops without patching. Green on both
    versions."""
    r1 = (_FIX / "v78_transcript-r1.txt").read_text(encoding="utf-8")
    assert "finish_reason=stop" in r1
    assert "第 1 轮未完成落盘" in r1
    assert "尚未执行你要求的补丁写入步骤" in r1
    r2 = (_FIX / "v78_transcript-r2.txt").read_text(encoding="utf-8")
    assert "finish_reason=stop" in r2
    assert "检测到第1轮改动未落盘" in r2
    assert "本轮需补做第1轮机制改动" in r2


def test_r3_prompt_carries_escalation_with_stop_wording():
    """EVIDENCE (RC2). The real r3 prompt carries the escalation
    ("【驱动升级：连续两轮零改动】") with the defective wording
    ("只做最小一步" + "即停") — the text that steered r3 to redo
    r1's unit and stop. Green on both versions."""
    text = (_FIX / "v78_prompt-r3.txt").read_text(encoding="utf-8")
    assert "【驱动升级：连续两轮零改动】" in text
    assert "只做最小一步" in text
    assert "即停" in text


def test_r3_patch_applies_and_lacks_timer(tmp_path):
    """EVIDENCE (RC3). The real r3 patch applies cleanly to the
    pristine target and yields exactly the landed md5 b45383c9
    (+1/-1); the landed file contains setInterval 0x — the timer
    was never attempted in any round. Green on both versions."""
    _require_helper()
    wd = Path(tmp_path) / "work"
    (wd / "src" / "static").mkdir(parents=True)
    shutil.copy(_FIX / "v78_app_pristine.js", wd / _TARGET)
    assert _md5(wd / _TARGET) == _PRISTINE_MD5
    patch = (_FIX / "v78_r3_patch.txt").read_text(encoding="utf-8")
    assert hashlib.md5(patch.encode("utf-8")).hexdigest() == _R3_PATCH_MD5
    result = oneos_patch.apply_patch_text(patch, str(wd))
    # apply_patch_text returns [(path, added, removed, md5)].
    assert len(result) == 1
    assert result[0][0] == _TARGET
    assert result[0][1] == 1 and result[0][2] == 1
    assert result[0][3] == _LANDED_MD5
    landed = (wd / _TARGET).read_text(encoding="utf-8")
    assert _md5(wd / _TARGET) == _LANDED_MD5
    assert landed.count("setInterval") == 0
    assert "setInterval(load, 30000)" not in landed
    assert "setInterval(load,30000)" not in landed
    assert len(landed.split("\n")[13]) == 2330, "landed line 14 is not 2,330 chars"


# --- Fix 1: in-round re-prompt on ANY no-landing turn --------------------


def test_nolanding_decision():
    """DECISIVE (RC1, Fix 1 generalized). The re-prompt decision now
    turns on the DISK (changed), not the call count: a turn that
    landed a change -> act (whatever it called); a read-only turn
    that landed nothing -> reprompt while the budget lasts, fail
    when spent, refuse on an explicit refusal; a zero-call turn
    delegates to the v77 decision unchanged. RED on the v77 baseline
    (the function does not exist)."""
    _require_nolanding()
    assert _NOCALL_MAX == 2, "max re-prompts is %r" % (_NOCALL_MAX,)
    _read = [{"name": "exec_command", "arguments": "md5sum src/static/app.js"}]
    assert _nolanding_decision(_read, "done", 0, []) == "reprompt"
    assert _nolanding_decision(_read, "done", 1, []) == "reprompt"
    assert _nolanding_decision(_read, "done", 2, []) == "fail"
    assert _nolanding_decision(_read, "我无法完成这个任务", 0, []) == "refuse"
    assert _nolanding_decision(_read, "done", 0, [_TARGET]) == "act"
    assert _nolanding_decision(_read, "done", 2, [_TARGET]) == "act"
    assert _nolanding_decision([], "先做第 1 轮要求", 0, []) == "reprompt"
    assert _nolanding_decision([], "我无法完成这个任务", 0, []) == "refuse"
    assert _nolanding_decision([], "done", 2, []) == "fail"
    # The v77 decision itself is unchanged (call-count only) — the
    # generalization lives in the new function, not by rewriting it.
    assert _nocall_decision(_read, "done", 0) == "act"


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
    model landing a change on disk. Returns (calls_made,
    raised_or_result). The workdir is a temp dir (deploy root
    stubbed); the staged target is the candidate tree's own
    src/static/app.js. No network, no model, zero tokens."""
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


def _r1_read_out():
    """The real run-91 r1 turn, reconstructed as the parsed output the
    driver saw: one read-only exec_command (arguments verbatim from
    the driver's record file), the real transcript body, 50,873
    settled tokens, finish stop."""
    text = (_FIX / "v78_toolcalls-r1.txt").read_text(encoding="utf-8")
    args = re.findall(r"^   参数：(.*)$", text, re.M)
    assert len(args) == 1, "expected 1 tool call in the real r1 record"
    body = (_FIX / "v78_transcript-r1.txt").read_text(encoding="utf-8")
    body = body.split("\n\n", 1)[1]
    return ({"text": body,
             "usage": {"input_tokens": 50638, "output_tokens": 235},
             "tool_calls": [{"name": "exec_command", "call_id": "c1",
                             "arguments": args[0], "output": "", "exit_code": 0}],
             "finish_reason": "stop", "elapsed_s": 5.7, "exit_code": 0}, 50873)


def _read_refusal_out():
    """A read-only turn whose text explicitly refuses (the r1 read
    call + the v77 refusal sentence)."""
    out, total = _r1_read_out()
    out = dict(out)
    out["text"] = "我无法完成这个任务，目标文件不存在"
    return out, total


def _landing_out():
    """A turn that patches the target: one patch-application call
    with a PATCH OK result. The disk change itself is made by the
    side effect passed alongside it."""
    return ({"text": "已落盘定时器改动，diff 非空。",
             "usage": {"input_tokens": 1000, "output_tokens": 50},
             "tool_calls": [{"name": "exec_command", "call_id": "c1",
                             "arguments": "python3 oneos_patch.py oneos.patch",
                             "output": "PATCH OK", "exit_code": 0}],
             "finish_reason": "stop", "elapsed_s": 1.0, "exit_code": 0}, 1050)


def _land_timer(workdir):
    """Simulate the model landing the mechanism change: append the
    spaced timer line (the instruction's own literal) to the staged
    target, so its md5 changes."""
    p = Path(workdir) / _TARGET
    p.write_text(p.read_text(encoding="utf-8") + "\nsetInterval(load, 30000);\n",
                 encoding="utf-8")


def _land_full(workdir):
    """Simulate a complete round: the timer change + a passing test
    file + DESIGN.md, so the round can succeed. V79 (run 92 item
    6): DESIGN.md carries the target's measured diff line count
    (computed here with difflib, self-consistent with the
    checklist's own measurement)."""
    _before = (Path(workdir) / _TARGET).read_text(encoding="utf-8")
    _land_timer(workdir)
    _after = (Path(workdir) / _TARGET).read_text(encoding="utf-8")
    _add = _dele = 0
    for _ln in difflib.unified_diff(
            _before.splitlines(), _after.splitlines(), lineterm=""):
        if _ln.startswith("+++") or _ln.startswith("---") or _ln.startswith("@@"):
            continue
        if _ln.startswith("+"):
            _add += 1
        elif _ln.startswith("-"):
            _dele += 1
    tdir = Path(workdir) / "src" / "tests"
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "test_v78_replay.py").write_text(
        "def test_timer_present():\n    assert True\n", encoding="utf-8")
    (Path(workdir) / "DESIGN.md").write_text(
        "# DESIGN\n%s +%d/-%d 行\n" % (_TARGET, _add, _dele),
        encoding="utf-8")


def test_codex_execute_reprompts_on_read_only_turn(tmp_path, monkeypatch):
    """DECISIVE (RC1, Fix 1 generalized, end-to-end). Replay the real
    r1 turn (1 read call, 50,873 tokens, no landing) through the REAL
    codex_execute with a stubbed model: the driver must call
    run_with_budget a SECOND time inside the same round (not consume
    an attempt), with the no-landing correction note — NOT the
    zero-call note, because the turn DID call a tool — and the round
    must then proceed past the no-landing gate: the second turn lands
    the timer change, so the round fails at the delivery checklist
    (test file + DESIGN.md missing), not as a no-call failure.
    RED on the v77 baseline (one call only, then the presence-check
    failure path)."""
    _require_nolanding()
    _require_nolanding_reprompt()
    calls, (kind, val) = _run_codex_execute(
        tmp_path, monkeypatch,
        [_r1_read_out(),
         (_landing_out()[0], 1050, _land_timer)])
    assert len(calls) == 2, "expected an in-round re-prompt, got %d calls" % len(calls)
    assert _NOLANDING_REPROMPT in calls[1], "re-prompt lacks the no-landing correction note"
    assert _NOCALL_REPROMPT not in calls[1], "a read-only turn must not get the zero-call note"
    assert calls[1].startswith(calls[0][:200]), "re-prompt must resend the full prompt"
    assert kind == "raise", "expected the checklist failure, got %r" % (val,)
    assert isinstance(val, _ChecklistFailureError), type(val)
    assert val.used == 50873 + 1050, "tokens did not accumulate: %s" % val.used
    retry = Path(tmp_path) / "deploys" / "93" / "task-809" / (
        "task-809-codex-prompt-r1-retry1.txt")
    assert retry.is_file(), "re-prompt text was not saved for the observer"
    assert _NOLANDING_REPROMPT in retry.read_text(encoding="utf-8")
    retry_tc = Path(tmp_path) / "deploys" / "93" / "task-809" / (
        "task-809-codex-toolcalls-r1-retry1.txt")
    assert retry_tc.is_file(), "re-prompt toolcalls record was not saved"
    assert "共 1 次" in retry_tc.read_text(encoding="utf-8"), (
        "the retry record must not claim 0 calls")


def test_codex_execute_readonly_exhaustion_raises(tmp_path, monkeypatch):
    """DECISIVE (RC1). Three consecutive read-only turns (the real r1
    turn, replayed): the driver re-prompts twice (the max), then
    raises _NoToolCallError with the accumulated tokens of all three
    calls (3 x 50,873) — and the error must NOT claim the model
    called no tool (it called one read each turn). RED on the v77
    baseline (one call, then the presence-check failure)."""
    _require_nolanding()
    calls, (kind, val) = _run_codex_execute(
        tmp_path, monkeypatch,
        [_r1_read_out(), _r1_read_out(), _r1_read_out()])
    assert len(calls) == 3, "expected 1 + 2 re-prompts, got %d" % len(calls)
    assert kind == "raise", "expected _NoToolCallError, got %r" % (val,)
    assert isinstance(val, _NoToolCallError), type(val)
    assert val.used == 50873 * 3, "tokens did not accumulate: %s" % val.used
    assert "未调用任何工具" not in str(val), "the error must not claim zero calls"
    assert "未落盘" in str(val) or "只读" in str(val)
    assert "只读" in val.detail or "未落盘" in val.detail


def test_codex_execute_readonly_refusal_stops(tmp_path, monkeypatch):
    """DECISIVE (RC1). A read-only turn whose text explicitly refuses:
    the driver must NOT burn re-prompts on it — one call, then
    _NoToolCallError naming the refusal. RED on the v77 baseline."""
    _require_nolanding()
    calls, (kind, val) = _run_codex_execute(
        tmp_path, monkeypatch, [_read_refusal_out()])
    assert len(calls) == 1, "a refusal must not be re-prompted"
    assert kind == "raise"
    assert isinstance(val, _NoToolCallError), type(val)
    assert "拒绝" in str(val), "the error must name the refusal"


def test_codex_execute_recovers_after_read_only_turn(tmp_path, monkeypatch):
    """DECISIVE (RC1, success path). A read-only first turn followed
    by a turn that lands the full round (timer + test file +
    DESIGN.md) succeeds — the generalized loop must not break rounds
    that recover after one re-prompt. The returned detail names the
    re-prompt neutrally ("首轮未落盘后重发"), not as a zero-call
    re-prompt. The overlay pytest step is stubbed to a pass here:
    the real overlay copies src/tests/ into every run, so a test
    that RUNS the overlay cannot live in src/tests/ (it would
    re-enter itself — the driver's own _run_pytest_overlay_detail
    docstring states this); the stub honours the overlay's contract
    (writes pytest-last-run.log, returns pass). RED on the v77
    baseline (the read-only first turn ends the round at the presence
    check)."""
    _require_nolanding()

    def _fake_pytest_ok(workdir):
        Path(workdir, "pytest-last-run.log").write_text(
            "1 passed", encoding="utf-8")
        return "pytest 实测通过：1 passed", "pass", ""

    monkeypatch.setattr(dispatch, "_run_pytest_overlay_detail", _fake_pytest_ok)
    calls, (kind, val) = _run_codex_execute(
        tmp_path, monkeypatch,
        [_r1_read_out(),
         (_landing_out()[0], 1050, _land_full)])
    assert len(calls) == 2, "expected one in-round re-prompt, got %d" % len(calls)
    assert kind == "ok", "expected success, got %r" % (val,)
    evidence, used, detail, changed = val
    assert used == 50873 + 1050, "tokens did not accumulate: %s" % used
    assert "首轮未落盘后重发 1 次" in detail, detail
    assert "首轮零调用后重发" not in detail
    assert _TARGET in changed


# --- Fix 2: escalation preserves the round's own unit ---------------------


def test_escalation_preserves_round_unit():
    """DECISIVE (RC2). The rewritten escalation: no "即停", no
    "只做最小一步" (the wording that steered run-91 r3 to redo r1's
    unit and stop); it still orders opening the target file directly,
    and it requires continuing to complete this round's own unit
    after the catch-up change; its premise is the measured fact (two
    rounds landed nothing), not "只回计划". RED on the v77 baseline."""
    note = dispatch._CODEX_ZERO_CHANGE_ESCALATION
    assert "即停" not in note
    assert "只做最小一步" not in note
    assert "直接打开目标文件" in note
    assert "继续完成本轮" in note
    assert "不要在第一个改动后停下" in note
    assert "不要写计划" in note
    assert "未落盘任何改动" in note
    assert "只回计划" not in note


# --- Fix 3: partial landing is named, not just missing files -------------


def test_partial_landing_note():
    """DECISIVE (RC3, item 3). The partial-landing warning: empty
    when the round landed nothing (the presence check owns that
    case); present when it landed files, naming the risk (the landed
    change may cover only part of the round's unit) and the remedy
    (grep-verify every sub-item before the next unit). RED on the
    v77 baseline (the helper does not exist)."""
    _require_partial_note()
    assert _partial_note([]) == ""
    assert _partial_note(None) == ""
    note = _partial_note([_TARGET])
    assert "可能只覆盖了" in note
    assert "grep" in note


def test_checklist_failure_after_landing_carries_partial_warning(
        tmp_path, monkeypatch):
    """DECISIVE (RC3, item 3, end-to-end). A round that lands the
    timer change but fails the delivery checklist (test file +
    DESIGN.md missing — the run-91 r3 shape) raises
    _ChecklistFailureError whose .detail carries the partial-landing
    warning in addition to the missing-items text, so the next round
    verifies the landed change's sub-items instead of writing tests
    against incomplete code. RED on the v77 baseline (the detail
    lists only the missing files)."""
    _require_partial_note()
    calls, (kind, val) = _run_codex_execute(
        tmp_path, monkeypatch,
        [(_landing_out()[0], 1050, _land_timer)])
    assert kind == "raise"
    assert isinstance(val, _ChecklistFailureError), type(val)
    assert "可能只覆盖了" in val.detail
    assert "测试" in val.detail, "the missing-items text must still be there"
