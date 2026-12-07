"""V76 run-88 fixes (run 88 root cause: helper rejects Add-File patches).

Pure-function tests + temp dirs + local helper runs only, no network,
no model calls, zero tokens. Root causes, all proven from the run-88
workdir (/root/one-os/deploys/92/task-800/), the observer report
~/workspace/one-os-debug/handover/LIVE-PAGE-PROOF-RUN88-20261205.md
and the prompt/toolcalls records in obs-run88/:

RC1 — the helper rejects the bare Add-File form its own docstring
documents (driver gap, new in run 88 — the first Add-File attempt in
the series; grep across obs-run83..87: no earlier patch ever used an
Add-File form). r3's test-file patch (`*** Add File:
src/tests/test_live_page_v69_mechanism.py` followed directly by `+`
lines, no `@@` hunk header, then a `cat > DESIGN.md` heredoc chained
after `&&`) was rejected at parse level: `PATCH FAIL：第 3 行：补丁行
在文件头 / hunk 外：'+from pathlib import Path'`, helper exit 1
(the observer's "exit 2" is the compound command's exit as recorded
by the CLI recorder, not the helper's own — measured directly on the
v75 helper). The `&&` chain stopped, so DESIGN.md was never written
either. The parser, after `*** Add File:`, sets cur=("add", path, [])
with cur_hunk=None, and a `+` line hits `if cur is None or
cur_hunk is None: raise PatchError(...)`. The fix (oneos_patch.py):
open an implicit hunk when the current op is "add" and no hunk is
open; update/delete ops still require a `@@` header, and the error
now names the accepted forms. The all-or-nothing contract is
untouched (apply_patch_text validates all ops before writing any).

RC2 — the protocol never documents any new-file form (driver gap).
Protocol item ① documents ONLY Update File (`*** Begin Patch /
*** Update File: ... / @@ / ... / *** End Patch`); the model had no
protocol guidance and invented the bare form from its own
apply_patch knowledge. The fix (dispatch.py, protocol item ①):
one sentence — `新建文件用 *** Add File: <路径> 后直接写 + 行，
内容即新文件全文，不用 @@ 头`. The helper accepts the form, so the
protocol states the form the helper accepts (not the `@@` form the
model would have to be told to use).

RC3 — the test round's prompt contains ZERO real line-14 text
(driver gap). r3's prompt carries only the 66-char checklist
feedback (prompt line 59: "上次执行失败：交付清单缺项（磁盘实测，
不提交）：src/tests/ 无新测试文件；pytest 日志缺失；DESIGN.md 缺失")
— 0 occurrences of `const o=await api`, `/iterations`, or the real
catch tail. The model read the file with `sed -n '1,220p'`
(truncated, as in runs 85/86/87) and invented the assertions: its
unlanded test file anchors test_tc1 on `/iter/runs` (0 occurrences
in the file; the real endpoint is `/iterations`, 3 occurrences, so
`rindex` raises ValueError) and test_tc4 expects a tail substring
that is absent (the real tail is
`...render()}catch(e){if(ticket===sequence)toast(e.message)}}`).
Even if the Add-File form had been accepted, the test file would
have failed 2 of 5 (TC2/TC3/TC5 pass — measured by running the
landed file against the landed app.js: 3 pass, 2 fail). The fix
(dispatch.py): a new `_ChecklistFailureError(_CodexPostCheckError)`
carrying `.detail` (mirroring `_ImplementationMissingError`), a pure
function `_checklist_test_source_feedback` that diffs the workdir
targets against the repo originals and quotes the workdir's ADDED
lines with line numbers (per-line cap 4,000, total cap 8,000), and
loop wiring that feeds `.detail` to the next attempt untruncated
(the generic exec_fail_reason path caps at 500 chars, which would
cut off exactly the line tail the test round needs). Only added
lines are quoted, never the original's removed lines, so a secret
in the original cannot leak through this path; the feedback returns
"" unless a missing item mentions "测试".

Also verified here (evidence tests, green on both versions):
- the r3 prompt's feedback is the 66-char checklist text only;
- the helper's docstring documents the bare form while its parser
  (v75) rejects it — the docstring/parser contradiction IS RC1;
- the helper's own exit code on PATCH FAIL is 1 (not the observer's
  recorded "exit 2", which is the compound command's exit);
- the timer spelling: the instruction writes `setInterval(load,
  30000)` (spaced); the landed file matches it exactly once and
  the compact form zero times — criteria must use the spaced literal.

Fixtures are the real run-88 materials: the pristine app.js
(831b446b), the landed app.js (5c2defec), the real r3 Add-File patch
(f8b86b85), the real r3 prompt (4ff35c6e) and the r3 toolcalls
record (76ef1350).
"""
import hashlib
import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src import dispatch

_checklist_test_source_feedback = getattr(
    dispatch, "_checklist_test_source_feedback", None)
_ChecklistFailureError = getattr(dispatch, "_ChecklistFailureError", None)
_CodexPostCheckError = getattr(dispatch, "_CodexPostCheckError", None)
_ImplementationMissingError = getattr(
    dispatch, "_ImplementationMissingError", None)
_CODEX_SAFE_EDIT_PROTOCOL = getattr(dispatch, "_CODEX_SAFE_EDIT_PROTOCOL", "")

try:
    from src import oneos_patch
except ImportError:
    oneos_patch = None

_FIX = Path(__file__).resolve().parent
_PRISTINE_MD5 = "831b446b6eadb733cceb50c4e2916be0"
_LANDED_MD5 = "5c2defec567472a039e8b8d186739b89"
_TARGET = "src/static/app.js"
_R3_PATCH_MD5 = "f8b86b8544fa9f3214e46695f6875111"
_LANDED_TEST_MD5 = "593ff378730b6be84f11d9932d9ae969"
_CHECKLIST_FEEDBACK = ("上次执行失败：交付清单缺项（磁盘实测，不提交）："
                       "src/tests/ 无新测试文件；pytest 日志缺失；DESIGN.md 缺失")
_REAL_ENDPOINT = "iterData=await api('/iterations')"
_WRONG_ENDPOINT = "iterData=await api('/iter/runs')"
_REAL_TAIL = "render()}catch(e){if(ticket===sequence)toast(e.message)}}"
_WRONG_TAIL = "if(ticket!==sequence)return;render()}catch(e){toast(e.message)}}"


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _require_helper():
    assert oneos_patch is not None, "src/oneos_patch.py missing"


def _require_feedback():
    assert _checklist_test_source_feedback is not None, (
        "dispatch._checklist_test_source_feedback missing (v75)")


def _require_checklist_error():
    assert _ChecklistFailureError is not None, (
        "dispatch._ChecklistFailureError missing (v75)")


def _r3_patch_text():
    return (_FIX / "v76_r3_addfile_patch.txt").read_text(encoding="utf-8")


def _r3_prompt_lines():
    return (_FIX / "v76_r3_prompt.txt").read_text(encoding="utf-8").split("\n")


def _landed_lines():
    return (_FIX / "v76_app_landed_r88.js").read_text(encoding="utf-8").split("\n")


def _r3_test_content():
    """The test-file content inside the real r3 patch (its + lines)."""
    lines = []
    for ln in _r3_patch_text().split("\n"):
        if ln.startswith("+"):
            lines.append(ln[1:])
    return "\n".join(lines)


def _workdir(tmp, app_fixture="v76_app_pristine.js"):
    """Temp workdir with a REAL app.js at src/static/app.js."""
    wd = Path(tmp) / "workdir"
    (wd / "src" / "static").mkdir(parents=True, exist_ok=True)
    shutil.copy(_FIX / app_fixture, wd / "src" / "static" / "app.js")
    return wd


def _repo_and_workdir(tmp):
    """repo/ holds the pristine app.js, work/ the landed one — the
    exact setup _checklist_test_source_feedback diffs."""
    repo = Path(tmp) / "repo"
    (repo / "src" / "static").mkdir(parents=True, exist_ok=True)
    shutil.copy(_FIX / "v76_app_pristine.js", repo / "src" / "static" / "app.js")
    work = Path(tmp) / "work"
    (work / "src" / "static").mkdir(parents=True, exist_ok=True)
    shutil.copy(_FIX / "v76_app_landed_r88.js", work / "src" / "static" / "app.js")
    return repo, work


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


def _run_test_functions(test_path, cwd):
    """Run a pytest-style test file's test_* functions directly
    (plain asserts, no pytest import needed) and return
    {name: (passed, error-or-None)}. The test file reads
    src/static/app.js relative to CWD, so run it with cwd set."""
    import os
    _old = os.getcwd()
    os.chdir(cwd)
    try:
        spec = importlib.util.spec_from_file_location("landed_test", str(test_path))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        out = {}
        for name in sorted(n for n in dir(mod) if n.startswith("test_")):
            try:
                getattr(mod, name)()
                out[name] = (True, None)
            except Exception as e:  # noqa: BLE001 — the failure IS the data
                out[name] = (False, "%s: %s" % (type(e).__name__, e))
        return out
    finally:
        os.chdir(_old)


# --- evidence: the defect exists in the run-88 materials ---


def test_r3_patch_is_bare_addfile_no_hunk_header():
    """DECISIVE (RC1, evidence). The real r3 patch is `*** Add File:`
    followed DIRECTLY by `+` lines — no `@@` header anywhere in the
    patch. The model invented the bare form; the helper (v75) rejects
    exactly this form at line 3. Green on both versions: this test
    proves the defect exists, not that it is fixed."""
    assert _md5(_FIX / "v76_r3_addfile_patch.txt") == _R3_PATCH_MD5
    lines = _r3_patch_text().split("\n")
    assert lines[1] == "*** Add File: src/tests/test_live_page_v69_mechanism.py"
    assert lines[2].startswith("+from pathlib import Path")
    assert not any(ln.startswith("@@") for ln in lines), "patch has a @@ header"


def test_r3_prompt_has_no_real_line14_text():
    """DECISIVE (RC3, evidence). The real r3 prompt contains ZERO
    real line-14 text: 0x `const o=await api`, 0x `/iterations`, 0x
    the real catch tail. Its only failure feedback is the 66-char
    checklist text on line 59 (0-indexed 58). Green on both
    versions."""
    prompt = (_FIX / "v76_r3_prompt.txt").read_text(encoding="utf-8")
    assert "const o=await api" not in prompt
    assert "/iterations" not in prompt
    assert "if(ticket===sequence)toast" not in prompt
    lines = _r3_prompt_lines()
    assert lines[58] == _CHECKLIST_FEEDBACK, "r3 prompt line 59 is not the checklist text"
    assert len(_CHECKLIST_FEEDBACK) == 66


def test_r3_test_file_assertions_are_wrong_against_real_line():
    """DECISIVE (RC3, evidence). The unlanded test file's TC1 anchors
    on `/iter/runs` (0 occurrences in the landed file; the real
    endpoint is `/iterations`, 3 occurrences — `rindex` would raise
    ValueError) and TC4 expects a tail substring absent from the
    landed file (the real tail is present instead). Green on both
    versions: the assertions are wrong against the real file
    regardless of the helper."""
    landed = (_FIX / "v76_app_landed_r88.js").read_text(encoding="utf-8")
    assert landed.count("/iter/runs") == 0
    assert landed.count("/iterations") == 3
    assert _WRONG_ENDPOINT in _r3_test_content()
    assert _REAL_ENDPOINT not in _r3_test_content()
    assert _WRONG_TAIL in _r3_test_content()
    assert _REAL_TAIL in landed
    assert _WRONG_TAIL not in landed


def test_helper_docstring_documents_bare_addfile():
    """Evidence (RC1). The helper's own docstring documents the bare
    form — "content is the + lines" — while its v75 parser rejects
    it. The docstring/parser contradiction IS the root cause. Green
    on both versions (the docstring wording is unchanged by the fix)."""
    _require_helper()
    assert "content is the + lines" in oneos_patch.__doc__


def test_helper_exit_code_on_patch_fail_is_1(tmp_path):
    """Evidence (RC1, open measurement closed). The helper's OWN exit
    code on PATCH FAIL is 1 (main() returns 1 for PatchError) — the
    observer's recorded "exit 2" is the compound command's exit as
    captured by the CLI recorder, not the helper's. Run the helper
    under test as a CLI on a failing patch (wrong anchor) and assert
    exit 1. Green on both versions."""
    _require_helper()
    wd = _workdir(tmp_path)
    bad_patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
                 "@@ line 14 anchor does-not-exist-in-file\n"
                 "-const o=await api('/overview');\n"
                 "+const o=await api('/overview');\n*** End Patch\n")
    (wd / "oneos.patch").write_text(bad_patch, encoding="utf-8")
    helper = _FIX.parent / "oneos_patch.py"
    r = subprocess.run([sys.executable, str(helper), "oneos.patch"],
                       cwd=str(wd), capture_output=True, text=True)
    assert r.returncode == 1, "helper exit %d, stderr: %s" % (r.returncode, r.stderr)
    assert "PATCH FAIL" in r.stdout


# --- Fix 1: the helper accepts the bare Add-File form ---


def test_bare_addfile_patch_applies(tmp_path):
    """DECISIVE (RC1, Fix 1). The REAL r3 Add-File patch applies with
    the fixed helper: the test file lands byte-identical to the
    patch's + lines (md5 593ff378). RED on the v75 baseline
    (PatchError "补丁行在文件头 / hunk 外" at line 3)."""
    _require_helper()
    wd = _workdir(tmp_path, app_fixture="v76_app_landed_r88.js")
    result = oneos_patch.apply_patch_text(_r3_patch_text(), str(wd))
    # apply_patch_text returns [(path, added, removed, md5)] — the
    # "PATCH OK" line is main()'s wording, not this function's.
    assert result[0][0] == "src/tests/test_live_page_v69_mechanism.py"
    assert result[0][1] == 69 and result[0][2] == 0
    assert result[0][3] == _LANDED_TEST_MD5
    landed = wd / "src" / "tests" / "test_live_page_v69_mechanism.py"
    assert landed.is_file(), "test file did not land"
    assert _md5(landed) == _LANDED_TEST_MD5
    # the helper writes the + lines joined with "\n" plus a trailing
    # newline (measured on the replayed landing, md5 593ff378).
    assert landed.read_text(encoding="utf-8") == _r3_test_content() + "\n"


def test_bare_addfile_with_leading_blank_line(tmp_path):
    """Fix 1, edge case. A bare Add-File patch whose content starts
    with a blank line (the file's first line is empty): the implicit
    hunk must open on the first `+` line even when that line carries
    no content. RED on the v75 baseline."""
    _require_helper()
    wd = _workdir(tmp_path)
    patch = ("*** Begin Patch\n*** Add File: src/tests/test_blank_first.py\n"
             "+\n+from pathlib import Path\n+\n+def test_x():\n+    assert True\n"
             "*** End Patch\n")
    result = oneos_patch.apply_patch_text(patch, str(wd))
    assert result[0][0] == "src/tests/test_blank_first.py"
    assert result[0][1] == 5 and result[0][2] == 0
    got = (wd / "src" / "tests" / "test_blank_first.py").read_text(encoding="utf-8")
    assert got.split("\n")[0] == "", "first line is not blank"
    assert "from pathlib import Path" in got


def test_addfile_with_explicit_hunk_header_still_works(tmp_path):
    """Fix 1, regression guard. The explicit Add-File form (`***
    Add File:` + a bare `@@` line + `+` lines, as exercised by the
    v71 test) still applies — the implicit-hunk change must not break
    it. Green on both versions."""
    _require_helper()
    wd = _workdir(tmp_path)
    patch = ("*** Begin Patch\n*** Add File: src/tests/test_explicit.py\n"
             "@@\n+from pathlib import Path\n+\n+def test_y():\n"
             "+    assert True\n*** End Patch\n")
    result = oneos_patch.apply_patch_text(patch, str(wd))
    assert result[0][0] == "src/tests/test_explicit.py"
    assert (wd / "src" / "tests" / "test_explicit.py").is_file()


def test_addfile_rejects_dash_lines(tmp_path):
    """Fix 1, guard. A bare Add-File patch containing a `-` line is
    still rejected — a new file has nothing to remove — and the error
    names the rule. RED on the v75 baseline (the old "hunk 外"
    message, which names no rule)."""
    _require_helper()
    wd = _workdir(tmp_path)
    patch = ("*** Begin Patch\n*** Add File: src/tests/test_dash.py\n"
             "+from pathlib import Path\n-old line\n+def test_z():\n"
             "+    assert True\n*** End Patch\n")
    err = _helper_fail(patch, wd)
    assert "新建文件不能有 - 行" in err
    assert not (wd / "src" / "tests" / "test_dash.py").exists()


def test_addfile_existing_file_rejected(tmp_path):
    """Fix 1, guard. A bare Add-File patch for a file that already
    exists is rejected (use Update File to change it). RED on the
    v75 baseline (the old "hunk 外" message)."""
    _require_helper()
    wd = _workdir(tmp_path)
    target = wd / "src" / "tests" / "test_exists.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("already here\n", encoding="utf-8")
    patch = ("*** Begin Patch\n*** Add File: src/tests/test_exists.py\n"
             "+new content\n*** End Patch\n")
    err = _helper_fail(patch, wd)
    assert "要新建的文件已存在" in err
    assert target.read_text(encoding="utf-8") == "already here\n"


def test_update_without_hunk_header_still_rejected(tmp_path):
    """Fix 1, guard against over-broadening. A bare `+` line under
    `*** Update File:` (no `@@` header) is STILL an error — only
    Add-File opens an implicit hunk — and the error now names the
    accepted forms. RED on the v75 baseline (the old message names
    no form)."""
    _require_helper()
    wd = _workdir(tmp_path)
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "+new line with no anchor\n*** End Patch\n")
    err = _helper_fail(patch, wd)
    assert "hunk 外" in err
    assert "Add File" in err, "error does not name the accepted forms: %s" % err
    assert _md5(wd / "src" / "static" / "app.js") == _PRISTINE_MD5


def test_addfile_all_or_nothing(tmp_path):
    """Fix 1, contract guard. A patch with a GOOD bare Add-File op
    plus a BAD update hunk (wrong anchor) must apply NOTHING — the
    all-or-nothing contract survives the implicit-hunk change.
    Green on both versions (the baseline fails at parse too)."""
    _require_helper()
    wd = _workdir(tmp_path)
    patch = ("*** Begin Patch\n*** Add File: src/tests/test_atomic.py\n"
             "+from pathlib import Path\n*** Update File: src/static/app.js\n"
             "@@ line 14 anchor does-not-exist-in-file\n"
             "+const o=await api('/overview');\n*** End Patch\n")
    err = _helper_fail(patch, wd)
    assert "PATCH FAIL" in err
    # the failure reason differs by version (v75: the Add-File op
    # itself is rejected at line 3; v76: the update hunk's anchor is
    # not found) — the contract under test is the outcome, not the
    # message: nothing is written either way.
    assert not (wd / "src" / "tests" / "test_atomic.py").exists()
    assert _md5(wd / "src" / "static" / "app.js") == _PRISTINE_MD5


# --- Fix 2: the protocol documents the Add-File form ---


def test_protocol_documents_add_file_form():
    """DECISIVE (RC2, Fix 2). The protocol now states the Add-File
    form the helper accepts. RED on the v75 baseline (the protocol
    mentions only Update File)."""
    assert "*** Add File:" in _CODEX_SAFE_EDIT_PROTOCOL
    assert "不用 @@ 头" in _CODEX_SAFE_EDIT_PROTOCOL


# --- Fix 3: the checklist failure carries the real changed lines ---


def test_checklist_feedback_attaches_real_changed_lines(tmp_path):
    """DECISIVE (RC3, Fix 3). On the real run-88 materials (pristine
    repo vs landed workdir), the feedback quotes the FULL real line
    14 (2,552 chars, incl. the real `/iterations` endpoint and the
    real catch tail) and the real line 140, with line numbers — and
    does NOT contain the invented `/iter/runs` or the wrong TC4 tail.
    RED on the v75 baseline (the function does not exist)."""
    _require_feedback()
    repo, work = _repo_and_workdir(tmp_path)
    missing = ["src/tests/ 无新测试文件", "pytest 日志缺失", "DESIGN.md 缺失"]
    fb = _checklist_test_source_feedback(
        str(work), [_TARGET], str(repo), missing)
    assert fb, "feedback is empty for a test-item failure"
    assert "第 14 行" in fb and "第 140 行" in fb
    assert _REAL_ENDPOINT in fb
    assert _WRONG_ENDPOINT not in fb
    assert _REAL_TAIL in fb
    assert _WRONG_TAIL not in fb
    assert "setInterval(load, 30000)" in fb
    line14 = _landed_lines()[13]
    assert len(line14) == 2552, "landed line 14 is %d chars" % len(line14)
    assert line14 in fb, "real line 14 is not quoted in full"
    assert len(fb) <= 8000, "feedback exceeds the 8,000-char total cap"


def test_checklist_feedback_empty_without_test_item(tmp_path):
    """Fix 3, guard. When no missing item mentions a test file, the
    feedback is "" — the source attachment fires only for the test
    round. RED on the v75 baseline (the function does not exist)."""
    _require_feedback()
    repo, work = _repo_and_workdir(tmp_path)
    fb = _checklist_test_source_feedback(
        str(work), [_TARGET], str(repo), ["DESIGN.md 缺失"])
    assert fb == ""


def test_checklist_exception_carries_detail_untruncated():
    """DECISIVE (RC3, Fix 3). The new exception carries `.detail`
    untruncated (a 3,000-char detail survives — the generic
    exec_fail_reason path would cap it at 500), is a
    _CodexPostCheckError (settled tokens + .changed, R-2/V73), and is
    NOT an _ImplementationMissingError (so the loop's elif order
    routes it to the checklist branch). RED on the v75 baseline
    (the class does not exist)."""
    _require_checklist_error()
    assert _CodexPostCheckError is not None
    assert _ImplementationMissingError is not None
    e = _ChecklistFailureError("msg", "x" * 3000, 0, None)
    assert len(e.detail) == 3000
    assert isinstance(e, _CodexPostCheckError)
    assert not isinstance(e, _ImplementationMissingError)


def test_corrected_test_file_passes_with_fix3_attachment(tmp_path):
    """DECISIVE (RC3, Fix 3, end-to-end). Take the real r3 test file,
    correct its two wrong assertions USING ONLY strings extracted
    from the Fix-3 feedback (the real endpoint, the real tail), and
    run it against the landed app.js: all 5 tests pass. This proves
    the attachment contains exactly the information the test round
    needs. RED on the v75 baseline (the feedback function is
    missing). The uncorrected file scores 3 pass / 2 fail (measured
    by hand: TC1 ValueError, TC4 AssertionError)."""
    _require_feedback()
    repo, work = _repo_and_workdir(tmp_path)
    missing = ["src/tests/ 无新测试文件", "pytest 日志缺失", "DESIGN.md 缺失"]
    fb = _checklist_test_source_feedback(
        str(work), [_TARGET], str(repo), missing)
    m = re.search(r"iterData=await api\('([^']+)'\)", fb)
    assert m, "feedback has no real iterData endpoint"
    real_endpoint = "iterData=await api('%s')" % m.group(1)
    assert real_endpoint == _REAL_ENDPOINT
    assert _REAL_TAIL in fb, "feedback has no real catch tail"
    content = _r3_test_content()
    assert _WRONG_ENDPOINT in content and _WRONG_TAIL in content
    corrected = content.replace(_WRONG_ENDPOINT, real_endpoint)
    corrected = corrected.replace(_WRONG_TAIL, _REAL_TAIL)
    test_path = work / "src" / "tests" / "test_live_page_v69_mechanism.py"
    test_path.parent.mkdir(parents=True, exist_ok=True)
    test_path.write_text(corrected, encoding="utf-8")
    results = _run_test_functions(test_path, str(work))
    assert len(results) == 5, "expected 5 test functions, got %s" % sorted(results)
    failed = {n: e for n, (ok, e) in results.items() if not ok}
    assert not failed, "corrected test file still fails: %s" % failed
