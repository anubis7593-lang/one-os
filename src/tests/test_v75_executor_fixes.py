"""V75 run-87 fixes (run 87 root cause: retry narrows + r3 prompt conflict).

Pure-function tests + temp dirs + local helper runs only, no network,
no model calls, zero tokens. Root causes, all proven from the run-87
workdir (/root/one-os/deploys/91/task-791/), the observer report
~/workspace/one-os-debug/handover/LIVE-PAGE-PROOF-RUN87-20261205.md
and the prompt/toolcalls records in obs-run87/:

RC1 — the same-round retry narrows to the failing hunk and drops the
good one (driver gap, new in run 87). r2 call 2 held the
mechanism-correct line-14 patch (all 22 pristine api literals, 21
render(), 23 ticket checks) but died on the invented line-140
anchor. The same-round retry (call 3) re-applied ONLY the line-140
hunk with the verbatim suggested anchor — PATCH OK, line 140 only.
The retry fixed the anchor and lost the mechanism in the same move.
Why: the driver never tells the model a retry must re-submit the
WHOLE patch. The helper's error names the failing line and hands
over a suggested anchor, but says nothing about the other hunks;
protocol item ② says "修正补丁重跑" without saying what "the
patch" is; the next-round feedback quotes the failure but never
says which hunk failed. The model reads "fix line 140" and submits
line 140 alone. The driver cannot see a mid-round retry — the only
driver voice the model hears inside its own round is the helper
error — so the fix rides there (plus the protocol, which is in
every prompt, plus the next-round feedback).

RC2 — the r3 prompt contains BOTH the preserve note and the r1
baseline gate, and the model obeyed the gate (driver gap). r3's
assembled prompt line 35 carries the instruction body's round-1
gate ("动手前先验 md5：与 831b446b… 不符即停下上报") and line 56
carries the driver-added preserve note ("保留了上次的改动…只修
测试，不动实现"). The gate is written for round 1 but is presented
verbatim to every round; in any round after a landing it reads as a
stop order. r3 read the file (first-call md5 b489761e — the landing
survived, v73/v74 staging proven live), then stopped and asked for
口径A/B instead of writing tests. The fix is driver-side: when the
preserve note fires (a previous round really changed a file), the
driver appends a round-scoped baseline note that states THIS
round's expected md5 (read from the workdir at assembly time) and
scopes the instruction's round-1 gate to round 1 only. The
instruction text itself is untouched (its md5 e26d5d25 stays valid
for the run-88 re-dispatch).

RC3 — the line-140 `+` side is invented because the model cannot
see the real line (driver gap, the redaction case). All four patch
attempts touched line 140; the helper's error quotes only the first
200 chars of the real line, and the token literal is redacted in tool
output — so the model never saw beyond the 200-char prefix (the
landed `+` line matches the real line for exactly 200 chars, then
invents an OpenAI popup with undeclared baseUrl/modelName and
deletes the token-save path sessionStorage.setItem). The fix is
twofold: (c1) the helper quotes the FULL real line in its errors
(capped at 2,000 chars, the V74 feedback-picker cap), so the model
sees the structure it must preserve; (c2) a new `@@ line <N> append`
patch form — the `+` lines are inserted as new lines after line N,
so the model never has to reproduce a line it cannot see in full
(the instruction's line-140 change IS an append: '文件末尾 load()
调用旁加一行 setInterval(load, 30000)'). (c1) alone is insufficient:
even with the full line visible, the model still cannot reproduce
the redacted token literal — (c2) is the fix for the redaction case.

Also verified here (evidence tests, green on both versions):
- the landed line-140 change is a REGRESSION (breaks the 访问设置
  modal: baseUrl/modelName undefined, token-save path deleted, save
  button unwired) and contains none of the mechanism — the workdir
  file must NOT be deployed, it is evidence only;
- v73/v74 staging is PROVEN live: r3 first-call md5 is b489761e,
  not pristine; the preserve note fired in the r3 prompt only;
- the suggested anchor works when copied verbatim (r2 call 3 used
  the 40-char line-140 anchor → the run's only PATCH OK) but the
  model never used the verbatim 40-char line-14 anchor (twice the
  45-char `++sequence` completion instead). The completion is a
  valid prefix and passed the anchor check both times, so the habit
  is harmless — no driver change for "copy verbatim".

Fixtures are the real run-87 materials: the pristine app.js
(831b446b, same bytes as the v74 fixture), the landed app.js
(b489761e, the workdir file), the recovered r2 call-2 patch (from
the toolcalls record — de-escaped by recover_r2_call2_patch.py,
validated: 2 hunks, 21 render(), all 22 api literals, helper fails
it only on line 140), the real r2 call-3 patch (the workdir
oneos.patch, md5 8045a7ac), the r1/r2/r3 prompt files and the
r2/r3 toolcalls records verbatim.
"""
import hashlib
import re
import shutil
from pathlib import Path

import pytest

from src import dispatch

_assemble_codex_prompt = getattr(dispatch, "_assemble_codex_prompt", None)
_patch_failure_feedback = getattr(dispatch, "_patch_failure_feedback", None)
_CODEX_SAFE_EDIT_PROTOCOL = getattr(dispatch, "_CODEX_SAFE_EDIT_PROTOCOL", "")
_codex_round_baseline_note = getattr(dispatch, "_codex_round_baseline_note", None)
CODE_KIND_CODE = getattr(dispatch, "CODE_KIND_CODE", "code")

try:
    from src import oneos_patch
except ImportError:
    oneos_patch = None

_FIX = Path(__file__).resolve().parent
_PRISTINE_MD5 = "831b446b6eadb733cceb50c4e2916be0"
_LANDED_MD5 = "b489761e86ac536ab0337267bea13425"
_TARGET = "src/static/app.js"
_SUGGESTED_ANCHOR_14 = "async function load(){const ticket=++seq"
_ANCHOR_14_45 = "async function load(){const ticket=++sequence"
_SUGGESTED_ANCHOR_140 = "$('new').onclick=newProject;$('upload')."
_GATE = "与 831b446b… 不符即停下上报"
_PRESERVE = "保留了上次的改动"


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _require_helper():
    assert oneos_patch is not None, "src/oneos_patch.py missing"


def _require_feedback():
    assert _patch_failure_feedback is not None, "dispatch._patch_failure_feedback missing"


def _require_assembler():
    assert _assemble_codex_prompt is not None, "dispatch._assemble_codex_prompt missing"


def _pristine_lines():
    return (_FIX / "v75_app_pristine.js").read_text(encoding="utf-8").split("\n")


def _landed_lines():
    return (_FIX / "v75_app_landed_r87.js").read_text(encoding="utf-8").split("\n")


def _call2_patch_text():
    return (_FIX / "v75_r2_call2_patch.txt").read_text(encoding="utf-8")


def _call3_patch_text():
    return (_FIX / "v75_r2_call3_patch.txt").read_text(encoding="utf-8")


def _api_literals(line):
    return {m[1] for m in re.findall(r"api\((['\"`])(.*?)\1", line)}


def _workdir(tmp, app_fixture="v75_app_pristine.js", patch_fixture=None):
    """Temp workdir with a REAL app.js at src/static/app.js and,
    when given, the named patch fixture as oneos.patch (the file
    _patch_failure_feedback scans)."""
    wd = Path(tmp) / "workdir"
    (wd / "src" / "static").mkdir(parents=True, exist_ok=True)
    shutil.copy(_FIX / app_fixture, wd / "src" / "static" / "app.js")
    if patch_fixture:
        shutil.copy(_FIX / patch_fixture, wd / "oneos.patch")
    return wd


def _helper_fail(patch_text, wd):
    """The FAIL line the helper under test produces for patch_text
    (run in wd). The FAIL format is exactly what changed in v75, so
    the tests generate it from the code under test instead of
    hardcoding one version's wording."""
    _require_helper()
    try:
        oneos_patch.apply_patch_text(patch_text, str(wd))
    except oneos_patch.PatchError as e:
        return "PATCH FAIL：%s" % e
    raise AssertionError("helper unexpectedly accepted the patch")


def _calls(fail):
    return [{"name": "exec_command", "call_id": "c1",
             "arguments": "python3 oneos_patch.py oneos.patch",
             "output": fail, "exit_code": 1}]


def _ctx_with_gate():
    """Minimal instruction ctx carrying the round-1 baseline gate
    verbatim, as the live instruction e26d5d25 does."""
    return ("用户指令：把 ONE-OS 首页改成活的页面。\n"
            "第 1 轮——机制改动：前提：工作目录 src/static/app.js 是 "
            "pristine v69（831b446b6eadb733cceb50c4e2916be0，77,077 字节，"
            "140 行）。动手前先验 md5：与 831b446b… 不符即停下上报，"
            "不得凭记忆打补丁。\n第 2 轮——测试：只做测试文件。")


def _assemble(wd, attempt, preserve_note, targets=None):
    """Assemble a round-N prompt over wd; on the v74 baseline the
    function takes no `attempt` argument, so that call raises
    TypeError — the RED signal for the assembly tests."""
    _require_assembler()
    try:
        return _assemble_codex_prompt(
            "架构主管", "技术方案与实现", _ctx_with_gate(), str(wd),
            CODE_KIND_CODE, targets or [_TARGET],
            model_id="google/gemini-3-flash-preview",
            preserve_targets=(attempt > 1), preserve_note=preserve_note,
            attempt=attempt)
    except TypeError as e:
        pytest.fail("assembler takes no attempt argument (v74): %s" % e)


# --- evidence: the r3 prompt conflict exists in the assembled prompt ---


def test_r3_prompt_carries_both_gate_and_preserve_note():
    """DECISIVE (RC2, evidence). The real r3 prompt file carries the
    round-1 gate at line 35 AND the preserve note at line 56 — the
    conflict is in the assembled prompt itself, not in the model's
    reading of it. r1/r2 prompts carry the gate but no preserve note
    (correct: nothing had landed before them). Green on both versions:
    this test proves the defect exists, not that it is fixed."""
    r3 = (_FIX / "v75_r3_prompt.txt").read_text(encoding="utf-8").split("\n")
    assert _GATE in r3[34], "r3 prompt line 35 lacks the round-1 gate"
    assert _PRESERVE in r3[55], "r3 prompt line 56 lacks the preserve note"
    for name in ("v75_r1_prompt.txt", "v75_r2_prompt.txt"):
        lines = (_FIX / name).read_text(encoding="utf-8").split("\n")
        assert any(_GATE in ln for ln in lines), "%s lacks the gate" % name
        assert not any(_PRESERVE in ln for ln in lines), "%s has a preserve note" % name


def test_r3_first_call_md5_is_landed_not_pristine():
    """Evidence (v73/v74 staging PROVEN live). r3's first tool call
    read md5 b489761e — the landing survived into the next round.
    Green on both versions."""
    rec = (_FIX / "v75_toolcalls_r3.txt").read_text(encoding="utf-8")
    assert _LANDED_MD5 in rec
    assert _PRISTINE_MD5 not in rec


def test_landed_line140_is_regression_not_mechanism():
    """Evidence: the landed workdir file must NOT be deployed. Only
    line 140 differs; line 14 is byte-identical to pristine (no
    progressive rendering, no final ticket check); the line-140
    change deletes the token-save path, adds an unwired save button
    and undefined baseUrl/modelName (ReferenceError on click).
    Green on both versions."""
    pl, ll = _pristine_lines(), _landed_lines()
    if pl and pl[-1] == "":
        pl.pop()
    if ll and ll[-1] == "":
        ll.pop()
    assert len(pl) == len(ll) == 140
    assert [i + 1 for i, (a, b) in enumerate(zip(pl, ll)) if a != b] == [140]
    assert pl[13] == ll[13]
    assert pl[13].count("render()") == ll[13].count("render()") == 1
    landed = (_FIX / "v75_app_landed_r87.js").read_text(encoding="utf-8")
    pristine = (_FIX / "v75_app_pristine.js").read_text(encoding="utf-8")
    assert landed.count("setInterval(load,30000)") == 1
    assert landed.count("baseUrl") == 1 and pristine.count("baseUrl") == 0
    assert landed.count("modelName") == 1 and pristine.count("modelName") == 0
    for decl in ("let baseUrl", "const baseUrl", "var baseUrl", "baseUrl=",
                 "let modelName", "const modelName", "var modelName", "modelName="):
        assert decl not in landed, decl
    assert landed.count("saveToken") == 1
    assert "getElementById('tok')" not in landed
    assert 'getElementById("tok")' not in landed
    assert pristine.count("sessionStorage.setItem") == 1
    assert landed.count("sessionStorage.setItem") == 0
    assert pristine.count("one-token") == 2 and landed.count("one-token") == 1


def test_suggested_anchor_used_verbatim_for_140_never_for_14():
    """Evidence (v74 live proof, split). The r2 prompt line 60
    carries the verbatim 40-char line-14 suggested anchor; the run's
    only PATCH OK (r2 call 3) used the verbatim 40-char line-140
    suggested anchor as its anchor header; but NO line-14 anchor
    header in either round used the verbatim 40-char form — both used
    the 45-char `++sequence` completion. The completion is a valid
    prefix and passed the anchor check both times, so the habit is
    harmless and needs no driver change. Green on both versions."""
    r2prompt = (_FIX / "v75_r2_prompt.txt").read_text(encoding="utf-8").split("\n")
    assert r2prompt[59] == ("建议锚点（原样照抄该行开头 40 字，不超过 120 字）："
                            + _SUGGESTED_ANCHOR_14)
    call3 = _call3_patch_text().split("\n")
    assert call3[2] == "@@ line 140 anchor " + _SUGGESTED_ANCHOR_140
    assert len(_SUGGESTED_ANCHOR_140) == 40
    for name in ("v75_toolcalls_r1.txt", "v75_toolcalls_r2.txt"):
        rec = (_FIX / name).read_text(encoding="utf-8")
        # Line-anchored: r1 call 2's 156-char whole-line anchor starts
        # with the same 45 chars, so a substring count would double
        # count it. The exact 40-char form appears as an anchor header
        # in neither round; the exact 45-char form appears once each.
        assert not re.search(r"^@@ line 14 anchor "
                             + re.escape(_SUGGESTED_ANCHOR_14) + r"$",
                             rec, re.M), name
        assert len(re.findall(r"^@@ line 14 anchor "
                              + re.escape(_ANCHOR_14_45) + r"$",
                              rec, re.M)) == 1, name


def test_recovered_call2_patch_is_real(tmp_path):
    """Fixture validation: the recovered r2 call-2 patch is the real
    patch — 2 hunks, the 45-char line-14 anchor, the invented
    line-140 anchor, and a real-line-based line-14 `+` side (21
    render(), 23 ticket checks, all 22 pristine api literals). The
    v74 helper fails it ONLY on the line-140 anchor. Green on both
    versions (the fixture, not the fix, is under test)."""
    patch = _call2_patch_text()
    hunks = [ln for ln in patch.split("\n") if ln.startswith("@@")]
    assert hunks == ["@@ line 14 anchor " + _ANCHOR_14_45,
                     "@@ line 140 anchor document.getElementById('newProject').onclick=()=>modalProject();"]
    plus14 = [ln[1:] for ln in patch.split("\n")
              if ln.startswith("+") and "async function load()" in ln]
    assert len(plus14) == 1
    plus14 = plus14[0]
    assert plus14.count("render()") == 21
    assert plus14.count("if(ticket!==sequence)return") == 23
    assert plus14.count("if(ticket!==sequence)return;render()") == 21
    assert plus14.count("api(") == 23
    pristine14 = _pristine_lines()[13]
    assert len(_api_literals(pristine14)) == 22
    assert not [lit for lit in _api_literals(pristine14) if lit not in plus14]
    wd = _workdir(tmp_path)
    fail = _helper_fail(patch, wd)
    assert "第 140 行不含锚文本" in fail
    assert "第 14 行不含锚文本" not in fail
    assert _SUGGESTED_ANCHOR_140 in fail


# --- item 1: helper error names the failing hunk + the retry rule -------


def test_helper_fail_names_failing_hunk_and_retry_rule(tmp_path):
    """DECISIVE (RC1). The recovered call-2 patch (good line-14 hunk
    + invented line-140 anchor) is rejected, and the rejection names
    the failing hunk (2nd of 2) AND states the retry rule: re-submit
    the WHOLE patch, fixing only the failing hunk. v74 names the
    line and gives the suggested anchor but never says which hunk
    failed or that the other hunks must be kept."""
    _require_helper()
    wd = _workdir(tmp_path)
    fail = _helper_fail(_call2_patch_text(), wd)
    assert "第 140 行不含锚文本" in fail
    assert "第 2 个 hunk" in fail
    assert "共 2 个" in fail
    assert "重新提交完整补丁" in fail
    assert "只修正失败的 hunk" in fail
    assert "其余 hunk 原样照抄" in fail
    assert "不得只提交失败的 hunk" in fail


def test_helper_fail_too_long_names_hunk_1_and_retry_rule(tmp_path):
    """The r1-style failure (whole-line anchor, too long, 2 hunks):
    the rejection names the FIRST hunk as the failing one. v74's
    error names the line but not the hunk."""
    _require_helper()
    wd = _workdir(tmp_path)
    r1 = (_FIX / "v74_r1_patch.txt").read_text(encoding="utf-8")
    fail = _helper_fail(r1, wd)
    assert "锚文本过长" in fail
    assert "第 1 个 hunk" in fail
    assert "共 2 个" in fail
    assert "重新提交完整补丁" in fail


def test_helper_single_hunk_fail_names_hunk_1(tmp_path):
    """A single-hunk patch that fails still names its (only) hunk,
    so the retry rule reads the same way in the degenerate case."""
    _require_helper()
    wd = _workdir(tmp_path)
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 14 anchor wrong anchor text here\n"
             "+replacement\n*** End Patch\n")
    fail = _helper_fail(patch, wd)
    assert "第 1 个 hunk" in fail
    assert "共 1 个" in fail
    assert "重新提交完整补丁" in fail


# --- item 2: protocol states the retry-full-patch rule -------------------


def test_protocol_states_retry_full_patch_rule():
    """Protocol item ② states the retry rule in every prompt: a
    rejected patch is re-run as the WHOLE patch, fixing only the
    failing hunk. v74 says only '修正补丁重跑' — which the model
    read as 're-submit the failing hunk alone'."""
    assert "重新提交完整补丁" in _CODEX_SAFE_EDIT_PROTOCOL
    assert "只修正失败的 hunk" in _CODEX_SAFE_EDIT_PROTOCOL
    assert "不得只提交失败的 hunk" in _CODEX_SAFE_EDIT_PROTOCOL


# --- item 3: next-round feedback names the failing hunk ------------------


def test_feedback_names_failing_hunk(tmp_path):
    """The redo feedback for the call-2 failure names the failing
    hunk (2nd of 2) and tells the next round to re-submit the whole
    patch. v74's feedback quotes the FAIL (which names the line) but
    never says which hunk failed, so the next round can narrow the
    same way the same-round retry did."""
    _require_feedback()
    wd = _workdir(tmp_path, patch_fixture="v75_r2_call2_patch.txt")
    fail = _helper_fail(_call2_patch_text(), wd)
    fb = _patch_failure_feedback(str(wd), [_TARGET], _calls(fail))
    assert "第 140 行" in fb
    assert "第 2 个 hunk" in fb
    assert "共 2 个" in fb
    assert "重新提交完整补丁" in fb
    assert "其余 hunk 原样照抄" in fb


def test_feedback_no_hunk_note_for_single_hunk(tmp_path):
    """A single-hunk failure gets no hunk-count note of its own: there
    are no other hunks to keep, and the feedback must not invent a
    distinction that does not exist. (The quoted FAIL line itself
    still carries the helper's "第 1 个 hunk，共 1 个" — that is the
    helper's wording, not a feedback note.)"""
    _require_feedback()
    wd = _workdir(tmp_path)
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 14 anchor wrong anchor text here\n"
             "+replacement\n*** End Patch\n")
    fail = _helper_fail(patch, wd)
    fb = _patch_failure_feedback(str(wd), [_TARGET], _calls(fail))
    assert "第 14 行" in fb
    assert "失败的是第" not in fb
    assert "其余 hunk 未报错" not in fb


# --- decisive replay: the corrected FULL patch lands both hunks ----------


def test_corrected_full_patch_lands_both_hunks(tmp_path):
    """DECISIVE (RC1 premise). The patch the r2 retry SHOULD have
    submitted — call 2's line-14 hunk kept whole, only the failing
    line-140 hunk corrected (suggested anchor from the helper's
    error + call 3's line-140 `+` line, the one that actually
    landed) — applies to pristine: PATCH OK, line 14 carries the
    mechanism (21 render(), 23 ticket checks, all 22 api literals),
    line 140 is the landed line, setInterval exactly once, still
    140 lines. This proves the fix points at a patch that lands;
    the fix itself (error text + protocol + feedback) is what makes
    the model submit it. Green on both versions — it is the premise,
    not the fix."""
    _require_helper()
    wd = _workdir(tmp_path)
    fail = _helper_fail(_call2_patch_text(), wd)
    # The helper formats the suggested anchor with %r: double quotes
    # when the anchor itself holds single quotes (line 140's does),
    # single quotes otherwise (line 14's does not).
    m = (re.search(r"建议锚点：\"([^\"]+)\"", fail)
         or re.search(r"建议锚点：'([^']+)'", fail))
    assert m, "helper error carries no suggested anchor: %s" % fail
    anchor140 = m.group(1)
    assert anchor140 == _SUGGESTED_ANCHOR_140
    call2 = _call2_patch_text().split("\n")
    plus14 = [ln for ln in call2 if ln.startswith("+")
              and "async function load()" in ln][0]
    call3 = _call3_patch_text().split("\n")
    plus140 = [ln for ln in call3 if ln.startswith("+")][0]
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 14 anchor %s\n%s\n"
             "@@ line 140 anchor %s\n%s\n*** End Patch\n"
             % (_ANCHOR_14_45, plus14, anchor140, plus140))
    results = oneos_patch.apply_patch_text(patch, str(wd))
    assert results and results[0][3] != _PRISTINE_MD5
    assert results[0][3] != _LANDED_MD5
    text = (wd / "src" / "static" / "app.js").read_text(encoding="utf-8")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    assert len(lines) == 140
    assert lines[13].count("render()") == 21
    assert lines[13].count("if(ticket!==sequence)return") == 23
    assert not [lit for lit in _api_literals(_pristine_lines()[13])
                if lit not in lines[13]]
    assert lines[139] == _landed_lines()[139]
    assert text.count("setInterval(load,30000)") == 1


# --- item 4: round-scoped baseline note (RC2) ----------------------------


def test_round_baseline_note_md5_is_disk_truth(tmp_path):
    """_codex_round_baseline_note states the target's md5 as read
    from the workdir at assembly time: the landed md5 for a workdir
    holding r2's landing, the pristine md5 for an untouched workdir.
    v74 has no such function."""
    assert _codex_round_baseline_note is not None, \
        "dispatch._codex_round_baseline_note missing (v75 item 4)"
    wd = _workdir(tmp_path, app_fixture="v75_app_landed_r87.js")
    note = _codex_round_baseline_note(str(wd), [_TARGET], 3)
    assert _LANDED_MD5 in note
    assert "第 3 次执行" in note
    assert "只适用于第 1 轮" in note
    assert "不得以“不是 pristine”为由停下或请示" in note
    wd2 = _workdir(tmp_path, app_fixture="v75_app_pristine.js")
    note2 = _codex_round_baseline_note(str(wd2), [_TARGET], 2)
    assert _PRISTINE_MD5 in note2
    assert "只适用于第 1 轮" in note2


def test_round_baseline_note_without_md5_still_scopes_gate(tmp_path):
    """When the target file is not on disk (probe call, staging not
    done), the note still scopes the round-1 gate — it just states
    no md5. The scoping sentence is the fix; the md5 is the proof."""
    assert _codex_round_baseline_note is not None
    note = _codex_round_baseline_note(str(tmp_path), [_TARGET], 3)
    assert _PRISTINE_MD5 not in note and _LANDED_MD5 not in note
    assert "只适用于第 1 轮" in note
    assert "不得以“不是 pristine”为由停下或请示" in note


def test_assemble_r3_prompt_scopes_baseline_gate(tmp_path):
    """DECISIVE (RC2). A round-3 prompt assembled over a workdir
    holding r2's landing carries BOTH the preserve note AND the
    round-scoped baseline note naming the landed md5 — so the
    instruction's round-1 gate can no longer read as a stop order.
    v74 assembles the preserve note but no baseline note (and its
    assembler takes no `attempt` argument)."""
    wd = _workdir(tmp_path, app_fixture="v75_app_landed_r87.js")
    prompt, bd = _assemble(wd, 3, True)
    assert _PRESERVE in prompt
    assert _GATE in prompt, "the instruction body itself is untouched"
    assert "只适用于第 1 轮" in prompt
    assert _LANDED_MD5 in prompt
    assert "不得以“不是 pristine”为由停下或请示" in prompt
    assert bd["round_baseline_note_chars"] > 0
    assert bd["preserve_note_chars"] == 65


def test_assemble_r2_prompt_after_zero_change_has_no_baseline_note(tmp_path):
    """A round-2 prompt after a zero-change round (nothing landed,
    preserve note off) carries NO baseline note: the file is still
    pristine and the round-1 gate still applies. The note fires
    only when a previous round really changed a file."""
    wd = _workdir(tmp_path, app_fixture="v75_app_pristine.js")
    prompt, bd = _assemble(wd, 2, False)
    assert "只适用于第 1 轮" not in prompt
    assert _PRISTINE_MD5 in prompt  # the instruction body still names it
    assert bd["round_baseline_note_chars"] == 0
    assert bd["preserve_note_chars"] == 0


def test_assemble_round1_with_preserve_note_gets_no_baseline_note(tmp_path):
    """Guard: attempt 1 has no previous round, so even a (contradictory)
    preserve_note=True must not produce a baseline note claiming a
    landed state. The note is round-scoped, not preserve-note-scoped."""
    wd = _workdir(tmp_path, app_fixture="v75_app_landed_r87.js")
    prompt, bd = _assemble(wd, 1, True)
    assert "只适用于第 1 轮" not in prompt
    assert bd["round_baseline_note_chars"] == 0


# --- item 5: append form (RC3 c2) ---------------------------------------

_APPENDED_MD5 = "68e23f46098dd82ee22b899e22ee7045"


def _append_patch(anchor=None):
    """An append patch for line 140 (the timer), bare or anchored."""
    head = "@@ line 140 append" + ((" anchor " + anchor) if anchor else "")
    return ("*** Begin Patch\n*** Update File: src/static/app.js\n"
            + head + "\n+setInterval(load,30000);\n*** End Patch\n")


def test_append_form_bare_lands_timer_without_reproducing_line(tmp_path):
    """DECISIVE (RC3 c2). The bare append form lands the timer
    without the model ever reproducing line 140: PATCH OK, the file
    gains a new line 141 `setInterval(load,30000);`, line 140 is
    byte-identical to pristine (the token-save path survives), added
    1 / removed 0. v74 has no append form — the model had to
    reproduce the whole line, which it could not see in full."""
    _require_helper()
    wd = _workdir(tmp_path)
    results = oneos_patch.apply_patch_text(_append_patch(), str(wd))
    assert results and results[0][1] == 1 and results[0][2] == 0
    assert results[0][3] == _APPENDED_MD5
    text = (wd / "src" / "static" / "app.js").read_text(encoding="utf-8")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    assert len(lines) == 141
    assert lines[139] == _pristine_lines()[139]
    assert lines[140] == "setInterval(load,30000);"
    assert text.count("setInterval(load,30000)") == 1
    assert text.count("sessionStorage.setItem") == 1


def test_append_form_anchored_lands_same_file(tmp_path):
    """The anchored append form (anchor as a line-number check)
    lands the identical file as the bare form — the anchor only
    verifies the line, it does not change what is written."""
    _require_helper()
    wd = _workdir(tmp_path)
    results = oneos_patch.apply_patch_text(
        _append_patch(_SUGGESTED_ANCHOR_140), str(wd))
    assert results and results[0][3] == _APPENDED_MD5
    text = (wd / "src" / "static" / "app.js").read_text(encoding="utf-8")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    assert len(lines) == 141
    assert lines[139] == _pristine_lines()[139]
    assert lines[140] == "setInterval(load,30000);"


def test_append_form_wrong_anchor_fails_and_preserves_file(tmp_path):
    """An anchored append with a wrong anchor fails (anchor not
    found, with the suggested anchor) and the file is untouched."""
    _require_helper()
    wd = _workdir(tmp_path)
    fail = _helper_fail(_append_patch("WRONGANCHOR"), wd)
    assert "不含锚文本" in fail
    assert "建议锚点" in fail
    assert _SUGGESTED_ANCHOR_140 in fail
    assert (wd / "src" / "static" / "app.js").read_text(encoding="utf-8") == \
        (_FIX / "v75_app_pristine.js").read_text(encoding="utf-8")


def test_append_form_out_of_range_fails(tmp_path):
    """An append past the end of the file fails with the range
    error and writes nothing."""
    _require_helper()
    wd = _workdir(tmp_path)
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 999 append\n+setInterval(load,30000);\n*** End Patch\n")
    fail = _helper_fail(patch, wd)
    assert "超出文件范围" in fail
    assert (wd / "src" / "static" / "app.js").read_text(encoding="utf-8") == \
        (_FIX / "v75_app_pristine.js").read_text(encoding="utf-8")


def test_append_form_no_plus_lines_fails(tmp_path):
    """An append hunk with no + lines fails (nothing to insert)."""
    _require_helper()
    wd = _workdir(tmp_path)
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 140 append\n*** End Patch\n")
    fail = _helper_fail(patch, wd)
    assert "没有 + 行" in fail


def test_append_form_trailing_syntax_not_accepted(tmp_path):
    """The trailing form `@@ line 140 anchor <text> append` is NOT
    an append: it parses as a replace whose anchor ends in
    ' append', which is not a substring of the real line — so it
    fails safely (anchor not found) and writes nothing. Only the
    positional form (`@@ line <N> append [anchor <text>]`) is an
    append. This pins the syntax so a model that guesses the
    trailing form gets a clear failure, not a silent replace."""
    _require_helper()
    wd = _workdir(tmp_path)
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 140 anchor " + _SUGGESTED_ANCHOR_140 + " append\n"
             "+setInterval(load,30000);\n*** End Patch\n")
    fail = _helper_fail(patch, wd)
    assert "不含锚文本" in fail
    assert (wd / "src" / "static" / "app.js").read_text(encoding="utf-8") == \
        (_FIX / "v75_app_pristine.js").read_text(encoding="utf-8")


# --- item 6: full real line in helper errors (RC3 c1) -------------------


def test_helper_error_quotes_full_line_140(tmp_path):
    """DECISIVE (RC3 c1). An invented line-140 anchor is rejected,
    and the error quotes the FULL real line 140 (346 chars) — not
    just the first 200. The tail beyond position 200 is the proof:
    it contains sessionStorage.setItem (the token-save path the
    run-87 model deleted because it had never seen it) and the
    trailing load();. v74's error stops at 200 chars, which is
    exactly how far the landed + line matched the real line."""
    _require_helper()
    wd = _workdir(tmp_path)
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 140 anchor document.getElementById('newProject').onclick=()=>modalProject();\n"
             "+x\n*** End Patch\n")
    fail = _helper_fail(patch, wd)
    assert "不含锚文本" in fail
    assert "sessionStorage.setItem" in fail
    assert "load();" in fail
    assert "建议锚点" in fail
    assert _SUGGESTED_ANCHOR_140 in fail
    assert (wd / "src" / "static" / "app.js").read_text(encoding="utf-8") == \
        (_FIX / "v75_app_pristine.js").read_text(encoding="utf-8")


def test_helper_closest_line_hint_quotes_full_line(tmp_path):
    """The exact-form context-not-found hint quotes the full
    closest real line too. A - line sharing line 140's prefix but
    diverging must point at line 140 with its full text (including
    the token-save path beyond 200 chars), not a 200-char prefix."""
    _require_helper()
    wd = _workdir(tmp_path)
    real140 = _pristine_lines()[139]
    wrong = real140[:120] + "WRONG-DIVERGENCE"
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@\n-%s\n+%s\n*** End Patch\n" % (wrong, wrong))
    fail = _helper_fail(patch, wd)
    assert "最接近的是第 140 行" in fail
    assert "sessionStorage.setItem" in fail


# --- item 7: protocol documents the append form -------------------------


def test_protocol_documents_append_form():
    """Protocol item ④ documents the append form (bare and
    anchored) so the model can use it without guessing the syntax.
    v74's protocol has no append form."""
    assert "@@ line <行号> append" in _CODEX_SAFE_EDIT_PROTOCOL
    assert "append anchor" in _CODEX_SAFE_EDIT_PROTOCOL
    assert "不用复述该行" in _CODEX_SAFE_EDIT_PROTOCOL


# --- decisive replay: mechanism + timer without reproducing line 140 ----


def test_mechanism_plus_append_lands_without_line140_reproduction(tmp_path):
    """DECISIVE (RC3, combined). The patch the run-87 model SHOULD
    have submitted — call 2's real-line-based line-14 hunk kept
    whole, plus the timer as an APPEND hunk (never reproducing line
    140) — applies to pristine: PATCH OK, line 14 carries the
    mechanism (21 render(), 23 ticket checks, all 22 api literals),
    line 140 is byte-identical to pristine (token-save path intact),
    line 141 is the timer, setInterval exactly once, 141 lines.
    This is the (c) fix's decisive replay: the timer lands and the
    secret-bearing line is never rewritten."""
    _require_helper()
    wd = _workdir(tmp_path)
    call2 = _call2_patch_text().split("\n")
    plus14 = [ln for ln in call2 if ln.startswith("+")
              and "async function load()" in ln][0]
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 14 anchor %s\n%s\n"
             "@@ line 140 append\n+setInterval(load,30000);\n*** End Patch\n"
             % (_ANCHOR_14_45, plus14))
    results = oneos_patch.apply_patch_text(patch, str(wd))
    assert results and results[0][1] == 2 and results[0][2] == 1
    text = (wd / "src" / "static" / "app.js").read_text(encoding="utf-8")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    assert len(lines) == 141
    assert lines[13].count("render()") == 21
    assert lines[13].count("if(ticket!==sequence)return") == 23
    assert not [lit for lit in _api_literals(_pristine_lines()[13])
                if lit not in lines[13]]
    assert lines[139] == _pristine_lines()[139]
    assert lines[140] == "setInterval(load,30000);"
    assert text.count("setInterval(load,30000)") == 1
    assert text.count("sessionStorage.setItem") == 1
