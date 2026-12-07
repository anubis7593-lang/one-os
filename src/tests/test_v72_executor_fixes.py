"""V72 executor fixes (run 84 root cause: context-line hallucination).

Pure-function tests + temp dirs + local bash only, no network, no
model calls, zero tokens. Items:
1. Anchor-form patch (oneos_patch.py + safe-edit protocol): the
   model cannot reproduce a 1,673-char minified line verbatim as a
   `-` line — run 84 r3 read the file with sed, then still wrote a
   `-` line whose common prefix with real line 14 was only 46 chars
   (it dropped `try{` and invented the rest); r1 managed 22. A
   short anchor (first ~40 chars of the real line) + line number
   locates the line instead. The decisive test rebuilds the REAL
   rejected r3 patch (5,479 B, fixture) into the anchor form and
   applies it to the REAL pristine app.js (md5 831b446b): PATCH OK,
   setInterval present, md5 changed. The old patch must still fail.
2. PATCH FAIL detail + real lines into the redo feedback
   (dispatch._patch_failure_feedback): run 84 r2 got only "you
   failed" (the tool-call summary took the md5sum line, not the
   PATCH FAIL line) and did nothing; r3 repeated the same error.
   The feedback now quotes the helper's error verbatim AND the real
   target line, so the next round does not reconstruct it from
   memory.
3. Tool-call summary prefers the PATCH FAIL line
   (dispatch._tool_calls_summary) and skips bare md5sum lines.
4. Stop truncating the tool-call record: the parser kept only the
   first 1,500 chars of a command (run 84 r3's ~6,000-char patch
   command lost its tail, the ONEOS_PATCH delimiter and the
   python3 invocation) and the toolcalls file only 500. Parser
   arguments are now 20,000 chars; the file writer 8,000/1,000.
5. The preserve note ("the workdir keeps the last round's change")
   is now conditional on the previous round actually having changed
   a file — the caller used to assert it on every redo round
   unconditionally, even after zero-change rounds.
"""
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from src import codex_client, dispatch
from src.dispatch import (
    _assemble_codex_prompt,
    _CODEX_SAFE_EDIT_PROTOCOL,
    _tool_calls_summary,
    CODE_KIND_CODE,
)

# New in v72 (getattr so the RED run on the v71 baseline fails cleanly
# inside the tests instead of erroring at collection time).
_patch_failure_feedback = getattr(dispatch, "_patch_failure_feedback", None)
_closest_real_line = getattr(dispatch, "_closest_real_line", None)

try:
    from src import oneos_patch
except ImportError:
    oneos_patch = None

_FIX = Path(__file__).resolve().parent
_PRISTINE_MD5 = "831b446b6eadb733cceb50c4e2916be0"
_REAL_LINE14_PREFIX = "async function load(){const ticket=++sequence;"


def _require_helper():
    assert oneos_patch is not None, "src/oneos_patch.py missing (v71 item 1 not present)"


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _workdir_with_pristine_app(tmp):
    """Temp workdir with the REAL pristine app.js at src/static/app.js
    (the run-84 target, md5 831b446b, 77,077 bytes, 140 lines)."""
    wd = Path(tmp) / "workdir"
    (wd / "src" / "static").mkdir(parents=True)
    shutil.copy(_FIX / "v72_app_pristine.js", wd / "src" / "static" / "app.js")
    assert _md5(wd / "src" / "static" / "app.js") == _PRISTINE_MD5
    return wd


def _real_patch_lines():
    """The REAL rejected run-84 r3 oneos.patch (5,479 B) as lines."""
    return (_FIX / "v72_r3_patch_rejected.txt").read_text(encoding="utf-8").split("\n")


def _real_line14():
    return (_FIX / "v72_app_pristine.js").read_text(encoding="utf-8").split("\n")[13]


def _anchor_patch_text():
    """Rebuild the REAL rejected r3 patch into the anchor form: hunk 1
    becomes '@@ line 14 anchor <first 46 chars of real line 14>' +
    the r3 `+` line (the correct intent: render() after each fetch,
    final ticket check, setInterval(load,30000)); hunk 2 stays the
    exact form (its `-` line matches verbatim, 346/346)."""
    lines = _real_patch_lines()
    out = []
    i = 0
    while lines[i] != "@@":
        out.append(lines[i])
        i += 1
    out.append("@@ line 14 anchor " + _REAL_LINE14_PREFIX)
    i += 1
    while lines[i] != "@@":
        if lines[i].startswith("+"):
            out.append(lines[i])
        i += 1
    out.extend(lines[i:])
    return "\n".join(out)


def _real_r3_tool_calls():
    """The REAL run-84 r3 tool calls, parsed from the reconstructed
    --json stdout fixture (full patch-write command + real PATCH
    FAIL output + exit 1)."""
    raw = (_FIX / "v72_stdout_r3.jsonl").read_text(encoding="utf-8")
    _, _, _, _, tool_calls = codex_client._parse_jsonl(raw)
    return tool_calls


# --- item 1: anchor-form patch -------------------------------------------


def test_anchor_patch_applies_to_real_app(tmp_path):
    """Decisive: the real rejected r3 patch, rebuilt in anchor form,
    applies to the real pristine app.js (the exact intent that died
    on context hallucination)."""
    _require_helper()
    wd = _workdir_with_pristine_app(tmp_path)
    results = oneos_patch.apply_patch_text(_anchor_patch_text(), str(wd))
    assert len(results) == 1
    relpath, added, removed, md5 = results[0]
    assert relpath == "src/static/app.js"
    assert (added, removed) == (2, 2)
    assert md5 != _PRISTINE_MD5
    text = (wd / "src" / "static" / "app.js").read_text(encoding="utf-8")
    assert "setInterval(load,30000)" in text
    # The new line 14 is the model's `+` line: 23 render() calls (the
    # real line has 1). NOTE (honest limit): the anchor form proves
    # the patch APPLIES; it does not prove the `+` line is correct —
    # r3's `+` line fetches a different endpoint set than real line
    # 14 and bare-assigns variables declared nowhere in the file
    # (e.g. budgetData, switchboardData — ReferenceError under
    # 'use strict'). Getting the `+` side right is item 2's job (the
    # redo feedback now quotes the real line in full) and is proven
    # only by the live run.
    assert text.split("\n")[13].count("render()") == 23
    assert len(text.splitlines()) == 140


def test_old_rejected_patch_still_fails(tmp_path):
    """Regression: the REAL rejected r3 patch (exact form, fabricated
    `-` line) must still be refused, file untouched."""
    _require_helper()
    wd = _workdir_with_pristine_app(tmp_path)
    patch = (_FIX / "v72_r3_patch_rejected.txt").read_text(encoding="utf-8")
    with pytest.raises(oneos_patch.PatchError):
        oneos_patch.apply_patch_text(patch, str(wd))
    assert _md5(wd / "src" / "static" / "app.js") == _PRISTINE_MD5


def test_anchor_wrong_line_number_fails(tmp_path):
    """The anchor text belongs to line 14; claiming line 139 must fail."""
    _require_helper()
    wd = _workdir_with_pristine_app(tmp_path)
    lines = _real_patch_lines()
    plus = [ln for ln in lines if ln.startswith("+")][0]
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 139 anchor " + _REAL_LINE14_PREFIX + "\n" + plus + "\n*** End Patch\n")
    with pytest.raises(oneos_patch.PatchError) as ei:
        oneos_patch.apply_patch_text(patch, str(wd))
    assert "不含锚文本" in str(ei.value)
    assert _md5(wd / "src" / "static" / "app.js") == _PRISTINE_MD5


def test_anchor_not_in_line_fails(tmp_path):
    """Line 14 with an anchor taken from line 139 must fail."""
    _require_helper()
    wd = _workdir_with_pristine_app(tmp_path)
    app_lines = (_FIX / "v72_app_pristine.js").read_text(encoding="utf-8").split("\n")
    wrong_anchor = app_lines[138][:46]
    assert wrong_anchor != _REAL_LINE14_PREFIX
    lines = _real_patch_lines()
    plus = [ln for ln in lines if ln.startswith("+")][0]
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 14 anchor " + wrong_anchor + "\n" + plus + "\n*** End Patch\n")
    with pytest.raises(oneos_patch.PatchError) as ei:
        oneos_patch.apply_patch_text(patch, str(wd))
    assert "不含锚文本" in str(ei.value)
    assert _md5(wd / "src" / "static" / "app.js") == _PRISTINE_MD5


def test_anchor_out_of_range_fails(tmp_path):
    _require_helper()
    wd = _workdir_with_pristine_app(tmp_path)
    lines = _real_patch_lines()
    plus = [ln for ln in lines if ln.startswith("+")][0]
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 999 anchor " + _REAL_LINE14_PREFIX + "\n" + plus + "\n*** End Patch\n")
    with pytest.raises(oneos_patch.PatchError) as ei:
        oneos_patch.apply_patch_text(patch, str(wd))
    assert "超出文件范围" in str(ei.value)


def test_anchor_too_long_fails(tmp_path):
    _require_helper()
    wd = _workdir_with_pristine_app(tmp_path)
    lines = _real_patch_lines()
    plus = [ln for ln in lines if ln.startswith("+")][0]
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 14 anchor " + "x" * 121 + "\n" + plus + "\n*** End Patch\n")
    with pytest.raises(oneos_patch.PatchError) as ei:
        oneos_patch.apply_patch_text(patch, str(wd))
    assert "锚文本过长" in str(ei.value)


def test_anchor_hunk_with_minus_line_fails(tmp_path):
    """An anchor hunk takes no `-` lines (positioning is the anchor)."""
    _require_helper()
    wd = _workdir_with_pristine_app(tmp_path)
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 14 anchor " + _REAL_LINE14_PREFIX + "\n"
             "-something\n+new line\n*** End Patch\n")
    with pytest.raises(oneos_patch.PatchError) as ei:
        oneos_patch.apply_patch_text(patch, str(wd))
    assert "不能有 - / 空格行" in str(ei.value)


def test_anchor_then_bad_exact_hunk_writes_nothing(tmp_path):
    """Atomicity across forms: a good anchor hunk + a bad exact hunk
    must write nothing (all hunks validated before any write)."""
    _require_helper()
    wd = _workdir_with_pristine_app(tmp_path)
    lines = _real_patch_lines()
    plus = [ln for ln in lines if ln.startswith("+")][0]
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@ line 14 anchor " + _REAL_LINE14_PREFIX + "\n" + plus + "\n"
             "@@\n-fabricated line that matches nothing\n+new line\n*** End Patch\n")
    with pytest.raises(oneos_patch.PatchError):
        oneos_patch.apply_patch_text(patch, str(wd))
    assert _md5(wd / "src" / "static" / "app.js") == _PRISTINE_MD5


def test_exact_hunk2_alone_still_applies(tmp_path):
    """Backward compat: the r3 patch's hunk 2 (short line, verbatim
    `-` line) still applies in the exact form."""
    _require_helper()
    wd = _workdir_with_pristine_app(tmp_path)
    lines = _real_patch_lines()
    i = lines.index("@@", lines.index("@@") + 1)
    hunk2 = lines[i:]
    # hunk2's last element is "" (the patch file ends with a newline);
    # join alone ends the text with "*** End Patch\n" — do NOT append
    # another "\n" or the parser sees a blank line after End Patch.
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             + "\n".join(hunk2))
    results = oneos_patch.apply_patch_text(patch, str(wd))
    assert results[0][1] == 1 and results[0][2] == 1
    assert _md5(wd / "src" / "static" / "app.js") != _PRISTINE_MD5


def test_closest_line_hint_names_real_line_14(tmp_path):
    """The 'first line not found' error now names the closest real
    line (run 84 r3's `-` line: 46-char common prefix with line 14)."""
    _require_helper()
    wd = _workdir_with_pristine_app(tmp_path)
    lines = _real_patch_lines()
    minus = [ln for ln in lines if ln.startswith("-")][0][1:]
    patch = ("*** Begin Patch\n*** Update File: src/static/app.js\n"
             "@@\n-" + minus + "\n+new\n*** End Patch\n")
    with pytest.raises(oneos_patch.PatchError) as ei:
        oneos_patch.apply_patch_text(patch, str(wd))
    assert "最接近的是第 14 行" in str(ei.value)
    assert "try{const o=await api('/overview')" in str(ei.value)


def test_anchor_patch_via_cli(tmp_path):
    """The anchor patch applies through the helper CLI (the path the
    model actually runs in the workdir)."""
    _require_helper()
    wd = _workdir_with_pristine_app(tmp_path)
    patch_file = Path(tmp_path) / "anchor.patch"
    patch_file.write_text(_anchor_patch_text(), encoding="utf-8")
    helper = Path(oneos_patch.__file__)
    r = subprocess.run([sys.executable, str(helper), str(patch_file), str(wd)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PATCH OK" in r.stdout
    assert "setInterval(load,30000)" in (wd / "src" / "static" / "app.js").read_text(encoding="utf-8")


def _require_feedback():
    assert _patch_failure_feedback is not None, "dispatch._patch_failure_feedback missing (v72 item 2 not present)"


# --- item 2: PATCH FAIL feedback ------------------------------------------


def test_patch_failure_feedback_quotes_real_line_14(tmp_path):
    """The redo feedback carries the PATCH FAIL line AND the full real
    line 14 (1,673 chars) — the next round no longer has to
    reconstruct the context line from memory."""
    _require_feedback()
    wd = _workdir_with_pristine_app(tmp_path)
    shutil.copy(_FIX / "v72_r3_patch_rejected.txt", wd / "oneos.patch")
    fb = _patch_failure_feedback(str(wd), ["src/static/app.js"], _real_r3_tool_calls())
    assert "PATCH FAIL" in fb
    assert "第 14 行" in fb
    assert "try{const o=await api('/overview')" in fb
    assert "costsData=await api('/stats/costs')" in fb
    # The full real line (1,673 chars) is quoted, not the 200-char hint.
    assert _real_line14() in fb


def test_patch_failure_feedback_empty_without_patch_fail(tmp_path):
    _require_feedback()
    wd = _workdir_with_pristine_app(tmp_path)
    calls = [{"name": "exec_command", "call_id": "c1",
              "arguments": "md5sum src/static/app.js",
              "output": "831b446b6eadb733cceb50c4e2916be0  src/static/app.js",
              "exit_code": 0}]
    assert _patch_failure_feedback(str(wd), ["src/static/app.js"], calls) == ""
    assert _patch_failure_feedback(str(wd), ["src/static/app.js"], []) == ""


def test_patch_failure_feedback_without_patch_file(tmp_path):
    """No oneos.patch left in the workdir: the wrong line quoted in
    the FAIL message itself still locates real line 14."""
    _require_feedback()
    wd = _workdir_with_pristine_app(tmp_path)
    lines = _real_patch_lines()
    minus = [ln for ln in lines if ln.startswith("-")][0][1:]
    fail = ("PATCH FAIL：src/static/app.js：上下文首行在文件中找不到："
            "\"%s\"（共 1 行旧行，第 1 行即不匹配）" % minus[:200])
    calls = [{"name": "exec_command", "call_id": "c1", "arguments": "python3 oneos_patch.py oneos.patch",
              "output": fail, "exit_code": 1}]
    fb = _patch_failure_feedback(str(wd), ["src/static/app.js"], calls)
    assert "第 14 行" in fb
    assert _real_line14() in fb


def test_patch_failure_feedback_anchor_line_number(tmp_path):
    """A FAIL naming an anchor line number directly ('第 14 行不含锚
    文本') quotes that real line."""
    _require_feedback()
    wd = _workdir_with_pristine_app(tmp_path)
    fail = ("PATCH FAIL：src/static/app.js：第 14 行不含锚文本 "
            "'wrong anchor'；该行开头为：'async function load(){const ticket=++sequence;'")
    calls = [{"name": "exec_command", "call_id": "c1", "arguments": "python3 oneos_patch.py oneos.patch",
              "output": fail, "exit_code": 1}]
    fb = _patch_failure_feedback(str(wd), ["src/static/app.js"], calls)
    assert "第 14 行" in fb
    assert _real_line14() in fb


def test_patch_failure_feedback_long_line_capped(tmp_path):
    """A real line over 2,000 chars is capped at 500 + a length note."""
    _require_feedback()
    wd = Path(tmp_path) / "workdir"
    (wd / "src").mkdir(parents=True)
    long_line = "x" * 3000
    (wd / "src" / "a.js").write_text("\n".join(["short"] * 13 + [long_line]) + "\n", encoding="utf-8")
    fail = "PATCH FAIL：src/a.js：第 14 行不含锚文本 'y'；该行开头为：'xxxx'"
    calls = [{"name": "exec_command", "call_id": "c1", "arguments": "python3 oneos_patch.py oneos.patch",
              "output": fail, "exit_code": 1}]
    fb = _patch_failure_feedback(str(wd), ["src/a.js"], calls)
    assert "第 14 行" in fb
    assert "（该行共 3000 字，余下部分略）" in fb
    assert "x" * 500 in fb
    assert "x" * 3000 not in fb


# --- item 3: summary prefers the actionable line --------------------------


def test_summary_prefers_patch_fail_over_md5sum():
    """A compound command's output starts with the md5sum hash; the
    summary must surface the PATCH FAIL line, not the hash."""
    out = ("831b446b6eadb733cceb50c4e2916be0  src/static/app.js\n"
           "PATCH FAIL：src/static/app.js：上下文首行在文件中找不到：\"async function load(){\"")
    calls = [{"name": "exec_command", "call_id": "c1", "arguments": "md5sum src/static/app.js && python3 oneos_patch.py oneos.patch",
              "output": out, "exit_code": 1}]
    s = _tool_calls_summary(calls)
    assert "PATCH FAIL" in s
    assert "831b446b" not in s


def test_summary_skips_md5sum_without_patch_fail():
    """No PATCH FAIL: the summary takes the first informative line,
    not the bare md5sum line."""
    out = ("831b446b6eadb733cceb50c4e2916be0  src/static/app.js\n"
           "bash: line 1: syntax error near unexpected token")
    calls = [{"name": "exec_command", "call_id": "c1", "arguments": "md5sum src/static/app.js && badcmd",
              "output": out, "exit_code": 2}]
    s = _tool_calls_summary(calls)
    assert "syntax error" in s
    assert "831b446b" not in s


def test_summary_plan_only_unchanged():
    assert _tool_calls_summary([]) == "；本轮工具调用 0 次（只回文字，未调工具）"


# --- item 4: no more truncation --------------------------------------------


def test_parser_keeps_full_patch_command():
    """The reconstructed run-84 r3 stdout: the full 5,541-char patch
    command survives parsing (v71's 1,500 cap cut it mid-patch)."""
    calls = _real_r3_tool_calls()
    assert len(calls) == 1
    c = calls[0]
    assert c["name"] == "exec_command"
    assert c["exit_code"] == 1
    assert len(c["arguments"]) > 5000
    assert "cat > oneos.patch <<'ONEOS_PATCH'" in c["arguments"]
    assert "ONEOS_PATCH\npython3 oneos_patch.py oneos.patch" in c["arguments"]
    assert "setInterval(load,30000)" in c["arguments"]
    assert "PATCH FAIL" in c["output"]
    _, usage, _, _, _ = codex_client._parse_jsonl(
        (_FIX / "v72_stdout_r3.jsonl").read_text(encoding="utf-8"))
    assert usage == {"input_tokens": 92870, "output_tokens": 1790}


def test_toolcalls_file_keeps_full_patch_command():
    """The toolcalls file writer's caps (8,000 args / 1,000 output)
    keep the whole patch command and the PATCH FAIL line — the
    v71 record (500/500) cut the command at 500 chars. The writer
    is inline in codex_execute, so the test pins the caps in the
    driver source AND replays the writer's exact slicing on the
    parsed calls to show the record is complete."""
    src = Path(dispatch.__file__).read_text(encoding="utf-8")
    assert '_c["arguments"][:8000]' in src
    assert '_c["output"][:1000]' in src
    calls = _real_r3_tool_calls()
    lines = ["Codex 工具调用（本轮，共 %d 次）" % len(calls)]
    for _i, _c in enumerate(calls, 1):
        if _c.get("name"):
            lines.append("%d. %s（%s）" % (_i, _c["name"], _c.get("call_id") or ""))
            if _c.get("arguments"):
                lines.append("   参数：%s" % _c["arguments"][:8000])
        if _c.get("output"):
            lines.append("   结果：%s" % _c["output"][:1000])
        if _c.get("exit_code") is not None:
            lines.append("   exit %s" % _c["exit_code"])
    text = "\n".join(lines)
    assert "python3 oneos_patch.py oneos.patch" in text
    assert "setInterval(load,30000)" in text
    assert "PATCH FAIL" in text
    # And the v71 caps demonstrably lost exactly this:
    assert "python3 oneos_patch.py oneos.patch" not in calls[0]["arguments"][:500]


# --- item 5: preserve note conditional -------------------------------------


def _ctx():
    return ("用户指令：给1号加一个功能：测试组装。\n\n"
            "任务 1（T1，需求与验收标准）：T1 文档的全部内容是以下五个代码块。\n"
            "块一为代码围栏内的签名行。\n\n"
            "任务 2（T2，技术方案与实现）：实现该功能。目标文件 src/dispatch.py。\n")


def test_preserve_note_appears_only_when_flag_set(tmp_path):
    """The preserve note asserts a previous change exists; it must
    appear only when the driver passes preserve_targets=True (v72:
    the loop sets it only when the previous round changed a file)."""
    prompt_keep, bd_keep = _assemble_codex_prompt(
        "前端主管", "技术方案与实现", _ctx(), str(tmp_path), CODE_KIND_CODE,
        ["src/dispatch.py"], model_id="google/gemini-4-argon", preserve_targets=True)
    prompt_fresh, bd_fresh = _assemble_codex_prompt(
        "前端主管", "技术方案与实现", _ctx(), str(tmp_path), CODE_KIND_CODE,
        ["src/dispatch.py"], model_id="google/gemini-4-argon", preserve_targets=False)
    assert "保留了上次的改动" in prompt_keep
    assert bd_keep["preserve_note_chars"] == 65
    assert "保留了上次的改动" not in prompt_fresh
    assert bd_fresh["preserve_note_chars"] == 0


# --- item 1c: protocol text -------------------------------------------------


def test_protocol_contains_anchor_rule():
    assert "@@ line <行号> anchor" in _CODEX_SAFE_EDIT_PROTOCOL
    assert "不要逐字复述整行作 - 行" in _CODEX_SAFE_EDIT_PROTOCOL
    assert "原样照抄" in _CODEX_SAFE_EDIT_PROTOCOL
