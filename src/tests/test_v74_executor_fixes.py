"""V74 executor fixes (run 86 root cause: anchor misuse + escalation
zero-write).

Pure-function tests + temp dirs + local helper runs only, no network,
no model calls, zero tokens. Root causes, all proven from the run-86
workdir (/root/one-os/deploys/90/task-782/) and the v73 driver source:

RC1 — the redo feedback attaches the WRONG real line for
anchor-form patches (driver bug). _patch_failure_feedback path (b)
scans oneos.patch for the first `-` line; an anchor hunk has no `-`
lines, so it falls through to the NEXT hunk's `-` line. Run 86 r1's
anchor failed on line 14, but r2's feedback quoted the real line
140. r2 then fabricated its line-14 anchor (dropping exactly
`try{const o=`, the segment it had never been shown) and a wholly
invented `+` side. Path (a) ("第 N 行不含锚文本") does not fire for
the "too long" error, which names no line number.

RC2 — the helper's anchor errors do not give a usable anchor
(driver gap). The "too long" error says what to do ("用目标行开头
约 40 字") but does not GIVE the 40 chars; the "not a substring"
error quotes the first 200 chars, not the ~40-char anchor. The
model must extract — the exact operation that failed.

RC3 — the 120-char cap is stated nowhere in the prompt (driver
gap). Protocol item ④ says "该行开头约 40 字，原样照抄" but never
states the 120-char hard limit; only the helper's error does.

RC4 — the zero-change escalation does not compel a write
(model-side). The escalation IS in run-86 r3's prompt (line 62,
verbatim) and r3 quoted it back, yet made 0 tool calls (62-token
plan text, 2.4s). No driver text compels a tool call; the actionable
lever is the suggested anchor — a copy-pasteable first action —
which rides in the feedback (item 2) and in the helper error
(item 1). No separate escalation change is made.

The fix (3 items):
1. oneos_patch.py: the helper returns a suggested verbatim anchor
   on anchor rejection — _suggested_anchor(line) = line[:40]. The
   "too long" error now names the line number + the suggested
   anchor; the "not a substring" error appends it. The suggested
   anchor is a verbatim prefix, so it passes the helper's own check
   (enabling within-round self-correction, which run-85 r3
   demonstrated: PATCH FAIL then PATCH OK in the same round).
2. dispatch.py _patch_failure_feedback: path (a) extended with
   patterns for the too-long error, the closest-line hint and the
   first-line-appears error (tried in order); path (b) parses the
   FIRST hunk properly — an anchor hunk yields its line number from
   the `@@ line N anchor` header; and a "建议锚点" line (the exact
   40-char anchor to copy) is appended when the attached real line
   is long (>200 字, the protocol's threshold).
3. dispatch.py _CODEX_SAFE_EDIT_PROTOCOL item ④ states the 120-char
   cap explicitly.

Fixtures are the real run-86 materials: the pristine app.js
(831b446b), the real r1 patch (recovered from the toolcalls record
— the workdir oneos.patch is r2's, r1's was overwritten; the record
carries CLI recorder artifacts, 12 quote-pair insertions in the
anchor + a [REDACTED_SECRET] placeholder where the real line 140
holds a token literal; both reversed and validated: the de-escaped
anchor is byte-identical to real line 14 and the real helper
reproduces the exact r1 FAIL "锚文本过长（1673 字…）"), the real r2
patch (the workdir file, md5 d8b28c0d) and the r1/r2 toolcalls
records.
"""
import hashlib
import re
import shutil
from pathlib import Path

import pytest

from src import dispatch

# New in v74 (getattr so the RED run on the v73 baseline fails cleanly
# inside the tests instead of erroring at collection time).
_patch_failure_feedback = getattr(dispatch, "_patch_failure_feedback", None)
_CODEX_SAFE_EDIT_PROTOCOL = getattr(dispatch, "_CODEX_SAFE_EDIT_PROTOCOL", "")

try:
    from src import oneos_patch
except ImportError:
    oneos_patch = None

_suggested_anchor = getattr(oneos_patch, "_suggested_anchor", None) if oneos_patch else None

_FIX = Path(__file__).resolve().parent
_PRISTINE_MD5 = "831b446b6eadb733cceb50c4e2916be0"
_TARGET = "src/static/app.js"
_SUGGESTED_ANCHOR_14 = "async function load(){const ticket=++seq"
_OLD_TOO_LONG_FAIL = ("PATCH FAIL：src/static/app.js：锚文本过长（1673 字，"
                      "上限 120 字；用目标行开头约 40 字）")


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _require_feedback():
    assert _patch_failure_feedback is not None, "dispatch._patch_failure_feedback missing"


def _require_helper():
    assert oneos_patch is not None, "src/oneos_patch.py missing (v71 item 1 not present)"


def _real_line14():
    return (_FIX / "v74_app_pristine.js").read_text(encoding="utf-8").split("\n")[13]


def _real_line140():
    return (_FIX / "v74_app_pristine.js").read_text(encoding="utf-8").split("\n")[139]


def _r1_patch_text():
    return (_FIX / "v74_r1_patch.txt").read_text(encoding="utf-8")


def _r2_patch_text():
    return (_FIX / "v74_r2_patch.txt").read_text(encoding="utf-8")


def _r1_plus_line14():
    """r1's real `+` line for line 14 (real-line-based: 22 render(),
    25 ticket checks, first render() at offset 200)."""
    for ln in _r1_patch_text().split("\n"):
        if ln.startswith("+") and "async function load()" in ln:
            return ln[1:]
    raise AssertionError("r1 patch has no + line for line 14")


def _workdir(tmp, patch_fixture=None):
    """Temp workdir with the REAL pristine app.js at src/static/app.js
    (md5 831b446b) and, when given, the named patch fixture as
    oneos.patch (the file _patch_failure_feedback scans)."""
    wd = Path(tmp) / "workdir"
    (wd / "src" / "static").mkdir(parents=True)
    shutil.copy(_FIX / "v74_app_pristine.js", wd / "src" / "static" / "app.js")
    assert _md5(wd / "src" / "static" / "app.js") == _PRISTINE_MD5
    if patch_fixture:
        shutil.copy(_FIX / patch_fixture, wd / "oneos.patch")
    return wd


def _helper_fail(patch_text, wd):
    """The FAIL line the helper under test produces for patch_text
    (run in wd, which holds the pristine app.js). The FAIL format is
    exactly what changed in v74, so the tests generate it from the
    code under test instead of hardcoding one version's wording."""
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


def _anchor_from_error(fail):
    """The suggested anchor the helper error carries, or None."""
    m = re.search(r"建议锚点：'([^']+)'", fail or "")
    return m.group(1) if m else None


def _anchor_from_feedback(fb):
    """The suggested anchor the redo feedback carries, or None. The
    anchor may contain spaces (it is the line's first 40 chars), so
    capture to end of line, not just the first whitespace-delimited
    token."""
    m = re.search(r"建议锚点（原样照抄该行开头 40 字，不超过 120 字）：([^\n]+)", fb or "")
    return m.group(1) if m else None


# --- item 1: helper returns a suggested verbatim anchor -----------------


def test_too_long_error_names_line_and_suggests_anchor(tmp_path):
    """r1's real whole-line anchor (1,673 chars) is rejected, and the
    rejection names line 14 AND gives the verbatim suggested anchor
    (first 40 chars of the real line). The v73 error names no line
    and gives no anchor."""
    _require_helper()
    wd = _workdir(tmp_path)
    fail = _helper_fail(_r1_patch_text(), wd)
    assert "锚文本过长" in fail
    assert "第 14 行" in fail
    assert _SUGGESTED_ANCHOR_14 in fail
    assert "建议锚点" in fail
    assert _anchor_from_error(fail) == _SUGGESTED_ANCHOR_14


def test_not_substring_error_suggests_anchor(tmp_path):
    """r2's real fabricated anchor (dropped `try{const o=`) is
    rejected, and the rejection appends the verbatim suggested
    anchor. The v73 error quotes the first 200 chars but never gives
    the exact 40-char anchor."""
    _require_helper()
    wd = _workdir(tmp_path)
    fail = _helper_fail(_r2_patch_text(), wd)
    assert "不含锚文本" in fail
    assert "第 14 行" in fail
    assert _anchor_from_error(fail) == _SUGGESTED_ANCHOR_14


def test_suggested_anchor_applies_with_r1_plus_line(tmp_path):
    """The anchor extracted from the helper's own error, paired with
    r1's real `+` line, applies: PATCH OK, md5 changes, the new line
    14 has 22 render() calls. On v73 the error carries no anchor to
    extract, so this fails before any patch is built."""
    _require_helper()
    wd = _workdir(tmp_path)
    fail = _helper_fail(_r1_patch_text(), wd)
    anchor = _anchor_from_error(fail)
    assert anchor is not None, "helper error carries no suggested anchor: %s" % fail
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 14 anchor %s\n+%s\n*** End Patch\n" % (anchor, _r1_plus_line14()))
    results = oneos_patch.apply_patch_text(patch, str(wd))
    assert results and results[0][3] != _PRISTINE_MD5
    new14 = (wd / "src" / "static" / "app.js").read_text(encoding="utf-8").split("\n")[13]
    assert new14.count("render()") == 22
    assert new14.startswith(_SUGGESTED_ANCHOR_14)


def test_suggested_anchor_is_verbatim_40_char_prefix():
    """_suggested_anchor(line) is the line's first 40 chars — a
    verbatim prefix, hence always a substring of the line (so it
    passes the helper's own check) and under the 120-char cap."""
    assert _suggested_anchor is not None, "oneos_patch._suggested_anchor missing (v74 item 1)"
    line14 = _real_line14()
    assert _suggested_anchor(line14) == line14[:40]
    assert _suggested_anchor(line14) == _SUGGESTED_ANCHOR_14
    assert len(_suggested_anchor(line14)) == 40
    assert _suggested_anchor(line14) in line14
    assert _suggested_anchor("") == ""
    assert _suggested_anchor("short") == "short"


# --- item 2: feedback picker understands anchor hunks -------------------


def test_feedback_too_long_attaches_line_14_not_140(tmp_path):
    """DECISIVE (RC1). r1's real patch (anchor hunk line 14 + exact
    hunk line 140) + the real too-long FAIL: the feedback must attach
    line 14, the line the anchor failed on — not line 140, the next
    hunk's `-` line. v73 attaches 140 (path (b) scans for the first
    `-` line; the 'too long' error names no line)."""
    _require_feedback()
    wd = _workdir(tmp_path, "v74_r1_patch.txt")
    fail = _helper_fail(_r1_patch_text(), wd)
    fb = _patch_failure_feedback(str(wd), [_TARGET], _calls(fail))
    assert "第 14 行" in fb
    assert "第 140 行" not in fb
    assert "try{const o=await api('/overview')" in fb
    assert _real_line14() in fb


def test_feedback_not_substring_attaches_line_14_and_suggests_anchor(tmp_path):
    """r2's real patch (two anchor hunks, no `-` lines) + the real
    not-substring FAIL: the feedback attaches line 14 AND carries the
    suggested anchor line, so the next round can copy it verbatim.
    v73 attaches line 14 (path (a) works here) but carries no
    suggested anchor."""
    _require_feedback()
    wd = _workdir(tmp_path, "v74_r2_patch.txt")
    fail = _helper_fail(_r2_patch_text(), wd)
    fb = _patch_failure_feedback(str(wd), [_TARGET], _calls(fail))
    assert "第 14 行" in fb
    assert "建议锚点" in fb
    assert _anchor_from_feedback(fb) == _SUGGESTED_ANCHOR_14


def test_feedback_anchor_hunk_first_hunk_parsed(tmp_path):
    """Synthetic: the FAIL is the OLD-format too-long error (names no
    line, so path (a) cannot fire) and the patch's FIRST hunk is an
    anchor hunk for line 14 followed by an exact hunk for line 140.
    The feedback must attach line 14 from the anchor hunk's header,
    not line 140 from the next hunk's `-` line. v73 attaches 140."""
    _require_feedback()
    wd = _workdir(tmp_path, "v74_r1_patch.txt")
    fb = _patch_failure_feedback(str(wd), [_TARGET], _calls(_OLD_TOO_LONG_FAIL))
    assert "第 14 行" in fb
    assert "第 140 行" not in fb
    assert _anchor_from_feedback(fb) == _SUGGESTED_ANCHOR_14


def test_feedback_exact_hunk_closest_line_regression(tmp_path):
    """The context-not-found FAIL's closest-line hint ("最接近的是第
    14 行") is used by path (a) to attach line 14 — the v72 helper
    already emits that hint, but the v73 feedback picker ignores it
    (its only path (a) pattern is the anchor-not-substring one), so
    with r1's patch in the workdir it falls through to path (b) and
    attaches line 140. v74 path (a) knows the hint pattern."""
    _require_feedback()
    wd = _workdir(tmp_path, "v74_r1_patch.txt")
    minus = [ln for ln in _r1_patch_text().split("\n") if ln.startswith("-")][0][1:]
    fail = ("PATCH FAIL：src/static/app.js：上下文首行在文件中找不到："
            "\"%s\"（共 1 行旧行，第 1 行即不匹配）；最接近的是第 14 行"
            "（前 200 字）：%r" % (minus[:200], _real_line14()[:200]))
    fb = _patch_failure_feedback(str(wd), [_TARGET], _calls(fail))
    assert "第 14 行" in fb
    assert _real_line14() in fb


def test_feedback_suggested_anchor_present_for_long_line(tmp_path):
    """The suggested anchor line is present whenever the attached real
    line is long (>200 字): the model gets the exact 40 chars to
    copy, not just the whole 1,673-char line to extract from."""
    _require_feedback()
    wd = _workdir(tmp_path, "v74_r1_patch.txt")
    fb = _patch_failure_feedback(str(wd), [_TARGET], _calls(_OLD_TOO_LONG_FAIL))
    assert "建议锚点（原样照抄该行开头 40 字，不超过 120 字）：" in fb
    assert _SUGGESTED_ANCHOR_14 in fb


def test_feedback_suggested_anchor_absent_for_short_line(tmp_path):
    """No suggested anchor line when the attached real line is short
    (<=200 字): a short line is already copyable as-is, and the
    feedback must not clutter it with an anchor it does not need."""
    _require_feedback()
    wd = Path(tmp_path) / "workdir"
    (wd / "src").mkdir(parents=True)
    (wd / "src" / "a.js").write_text("\n".join(["short line %d" % i for i in range(13)]
                                               + ["target short line here"]) + "\n",
                                     encoding="utf-8")
    fail = "PATCH FAIL：src/a.js：第 14 行不含锚文本 'wrong'；该行开头为：'target'"
    fb = _patch_failure_feedback(str(wd), ["src/a.js"], _calls(fail))
    assert "第 14 行" in fb
    assert "target short line here" in fb
    assert "建议锚点" not in fb


# --- item 3: protocol states the 120-char cap ----------------------------


def test_protocol_states_120_char_cap():
    """Protocol item ④ states the 120-char hard limit explicitly.
    v73 says only '约 40 字' and never mentions 120 — the model first
    learns the cap from the helper's error, after failing."""
    assert "120" in _CODEX_SAFE_EDIT_PROTOCOL
    assert "锚文本不得超过 120 字" in _CODEX_SAFE_EDIT_PROTOCOL
    assert "约 40 字" in _CODEX_SAFE_EDIT_PROTOCOL


# --- decisive replay: the suggested anchor lands r1's real patch --------


def test_r1_replay_suggested_anchor_lands_full_patch(tmp_path):
    """DECISIVE. r1's real patch, repaired only by replacing the
    whole-line anchor with the suggested anchor from the helper's
    error: PATCH OK, md5 changes, the new line 14 has 22 render()
    calls, setInterval(load,30000) is present exactly once, the file
    stays 140 lines. The line-140 hunk uses the REAL line 140 as its
    `-` line and the real line + setInterval as its `+` line: r1's
    recorded line-140 lines carry the CLI's [REDACTED_SECRET]
    placeholder where the real line holds a token literal (verified:
    r1 appended setInterval at the end, after `load();`), so the
    recorded hunk cannot apply as-is — a separate redaction issue,
    not the anchor issue. On v73 the error carries no suggested
    anchor, so the repair cannot even be built."""
    _require_helper()
    wd = _workdir(tmp_path)
    fail = _helper_fail(_r1_patch_text(), wd)
    anchor = _anchor_from_error(fail)
    assert anchor is not None, "helper error carries no suggested anchor: %s" % fail
    real140 = _real_line140()
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 14 anchor %s\n+%s\n"
             "@@\n-%s\n+%s\n*** End Patch\n"
             % (anchor, _r1_plus_line14(), real140, real140 + "setInterval(load,30000);"))
    results = oneos_patch.apply_patch_text(patch, str(wd))
    assert results and results[0][3] != _PRISTINE_MD5
    text = (wd / "src" / "static" / "app.js").read_text(encoding="utf-8")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    assert len(lines) == 140
    assert lines[13].count("render()") == 22
    assert text.count("setInterval(load,30000)") == 1


def test_r2_feedback_anchor_builds_applying_patch(tmp_path):
    """DECISIVE (feedback loop). The suggested anchor extracted from
    the r2 redo feedback — not from the helper error, from the
    feedback text the next round actually receives — builds a patch
    (with r1's real `+` line) that applies. On v73 the feedback
    carries no suggested anchor, so nothing can be extracted."""
    _require_feedback()
    _require_helper()
    wd = _workdir(tmp_path, "v74_r2_patch.txt")
    fail = _helper_fail(_r2_patch_text(), wd)
    fb = _patch_failure_feedback(str(wd), [_TARGET], _calls(fail))
    anchor = _anchor_from_feedback(fb)
    assert anchor is not None, "feedback carries no suggested anchor:\n%s" % fb
    assert anchor == _SUGGESTED_ANCHOR_14
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 14 anchor %s\n+%s\n*** End Patch\n" % (anchor, _r1_plus_line14()))
    results = oneos_patch.apply_patch_text(patch, str(wd))
    assert results and results[0][3] != _PRISTINE_MD5
    new14 = (wd / "src" / "static" / "app.js").read_text(encoding="utf-8").split("\n")[13]
    assert new14.count("render()") == 22
