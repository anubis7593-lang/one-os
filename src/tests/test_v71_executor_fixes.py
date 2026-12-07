"""V71 executor fixes (run 83 root cause).

Pure-function tests + temp dirs + local bash only, no network, no
model calls, zero tokens. Items:
1. safe patch path: a driver-staged helper (src/oneos_patch.py) that
   reads a patch from a FILE (never a shell argument) and applies it
   atomically; the driver stages it into the workdir and tells the
   model to write the patch via a quoted heredoc (no bash expansion)
   and apply it with the helper. Run 83 r1 died because the model
   passed the patch as a double-quoted shell argument to apply_patch
   (bash expanded the backticks/$ and the context no longer matched);
   r3 died on a hand-escaped perl one-liner (regex syntax error).
   The decisive test applies the REAL r1 intended patch (extracted
   from the rollout session file) to a copy of the REAL pristine
   app.js (md5 831b446b) — the exact patch that failed through bash
   must apply cleanly through the helper.
2. tool-call recording: codex_client._parse_jsonl captures the
   --json stdout stream's command_execution / file_change items
   (the old parser kept only agent_message text, so a round's tool
   calls and exit codes were invisible — the r1 transcript's
   'apply_patch 失败' hid that the model had invoked apply_patch as
   a shell command). Fixtures are the real run-83 rounds, converted
   from the session rollout format (Responses-API function_call /
   function_call_output items under payload) to the --json stdout
   format (command_execution items under item), with call ids,
   commands, outputs, exit codes and usage copied verbatim.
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

try:
    from src import oneos_patch
except ImportError:
    oneos_patch = None

_FIX = Path(__file__).resolve().parent
_PRISTINE_MD5 = "831b446b6eadb733cceb50c4e2916be0"


def _require_helper():
    assert oneos_patch is not None, "src/oneos_patch.py missing (v71 item 1 not present)"


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _workdir_with_pristine_app(tmp):
    """Temp workdir with the REAL pristine app.js at src/static/app.js
    (the run-83 target, md5 831b446b, 77,077 bytes, 140 lines)."""
    wd = Path(tmp) / "workdir"
    (wd / "src" / "static").mkdir(parents=True)
    shutil.copyfile(_FIX / "v71_app_pristine.js", wd / "src" / "static" / "app.js")
    assert _md5(wd / "src" / "static" / "app.js") == _PRISTINE_MD5
    return wd


def _r1_patch_text():
    return (_FIX / "v71_r1_patch.txt").read_text(encoding="utf-8")


# ---- item 1: the helper applies the real r1 patch ----

def test_helper_applies_real_r1_patch():
    # Decisive test: the exact patch the model built in run 83 r1
    # (5,054 bytes, 2 hunks, backticks + ${} in the context lines),
    # which died through bash (19 expansion errors, exit 1), must
    # apply cleanly through the helper. The file is the real pristine
    # app.js, not a toy fixture.
    _require_helper()
    with tempfile.TemporaryDirectory() as tmp:
        wd = _workdir_with_pristine_app(tmp)
        out = oneos_patch.apply_patch_text(_r1_patch_text(), wd)
        assert len(out) == 1
        relpath, added, removed, md5 = out[0]
        assert relpath == "src/static/app.js"
        assert (added, removed) == (2, 2)
        assert md5 != _PRISTINE_MD5
        got = (wd / "src" / "static" / "app.js").read_text(encoding="utf-8")
        assert _md5(wd / "src" / "static" / "app.js") == md5
        assert "setInterval(load,30000)" in got
        assert "if(ticket!==sequence)return;render();" in got
        assert len(got.splitlines()) == 140


def test_helper_cli_applies_real_r1_patch():
    # Same as above through the CLI entry point the model actually
    # runs (python3 oneos_patch.py oneos.patch), exit 0 + PATCH OK.
    _require_helper()
    with tempfile.TemporaryDirectory() as tmp:
        wd = _workdir_with_pristine_app(tmp)
        shutil.copyfile(Path(oneos_patch.__file__), wd / "oneos_patch.py")
        (wd / "oneos.patch").write_text(_r1_patch_text(), encoding="utf-8")
        r = subprocess.run([sys.executable, "oneos_patch.py", "oneos.patch"],
                           cwd=str(wd), capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
        assert r.stdout.startswith("PATCH OK")
        assert "setInterval(load,30000)" in (wd / "src" / "static" / "app.js").read_text(encoding="utf-8")


def test_quoted_heredoc_transport_lossless():
    # The model's write path: cat > oneos.patch <<'ONEOS_PATCH' ...
    # ONEOS_PATCH. The quoted delimiter means bash performs NO
    # expansion inside the heredoc — backticks and ${} survive
    # byte-identically (contrast: the double-quoted argument in run
    # 83 r1 destroyed them). The heredoc-written patch then applies
    # through the helper on a FRESH copy of the pristine file.
    _require_helper()
    with tempfile.TemporaryDirectory() as tmp:
        wd = _workdir_with_pristine_app(tmp)
        shutil.copyfile(Path(oneos_patch.__file__), wd / "oneos_patch.py")
        patch = _r1_patch_text()
        cmd = "cat > oneos.patch <<'ONEOS_PATCH'\n" + patch + "\nONEOS_PATCH\n"
        r = subprocess.run(["bash", "-c", cmd], cwd=str(wd),
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        written = (wd / "oneos.patch").read_bytes()
        assert written == (patch + "\n").encode("utf-8")
        assert written.count(b"`") == patch.encode("utf-8").count(b"`") == 12
        assert written.count(b"${") == patch.encode("utf-8").count(b"${") == 6
        r2 = subprocess.run([sys.executable, "oneos_patch.py", "oneos.patch"],
                            cwd=str(wd), capture_output=True, text=True)
        assert r2.returncode == 0, r2.stdout + r2.stderr
        assert "setInterval(load,30000)" in (wd / "src" / "static" / "app.js").read_text(encoding="utf-8")


def test_helper_rejects_nonmatching_context():
    # A patch whose old line does not match the file fails with a
    # precise error naming the first mismatching line, and the file
    # is left untouched.
    _require_helper()
    with tempfile.TemporaryDirectory() as tmp:
        wd = _workdir_with_pristine_app(tmp)
        bad = ("*** Begin Patch\n*** Update File: src/static/app.js\n@@\n"
               "-async function load(){THIS LINE DOES NOT EXIST}\n"
               "+async function load(){}\n*** End Patch\n")
        with pytest.raises(oneos_patch.PatchError) as ei:
            oneos_patch.apply_patch_text(bad, wd)
        assert "THIS LINE DOES NOT EXIST" in str(ei.value)
        assert _md5(wd / "src" / "static" / "app.js") == _PRISTINE_MD5


def test_helper_validates_all_hunks_before_writing():
    # Good hunk + bad hunk: NOTHING is written (atomicity). The
    # model must not be left with a half-applied patch.
    _require_helper()
    with tempfile.TemporaryDirectory() as tmp:
        wd = _workdir_with_pristine_app(tmp)
        # First hunk is the real r1 hunk 1 (matches); second hunk is
        # a bogus old line (does not match).
        real = _r1_patch_text()
        first_hunk = real.split("@@\n", 1)[1].split("*** End Patch")[0]
        mixed = ("*** Begin Patch\n*** Update File: src/static/app.js\n@@\n"
                 + first_hunk +
                 "@@\n-no such line in this file\n+replacement\n*** End Patch\n")
        with pytest.raises(oneos_patch.PatchError):
            oneos_patch.apply_patch_text(mixed, wd)
        assert _md5(wd / "src" / "static" / "app.js") == _PRISTINE_MD5


def test_helper_refuses_escaping_paths():
    # A patch that escapes the workdir (../ or absolute) is refused
    # before anything is written.
    _require_helper()
    with tempfile.TemporaryDirectory() as tmp:
        wd = _workdir_with_pristine_app(tmp)
        for target in ("../evil.py", "/tmp/evil.py"):
            evil = ("*** Begin Patch\n*** Update File: %s\n@@\n"
                    "+x = 1\n*** End Patch\n" % target)
            with pytest.raises(oneos_patch.PatchError):
                oneos_patch.apply_patch_text(evil, wd)
        assert not (Path(tmp) / "evil.py").exists()
        assert _md5(wd / "src" / "static" / "app.js") == _PRISTINE_MD5


def test_helper_add_file():
    _require_helper()
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp) / "workdir"
        wd.mkdir()
        patch = ("*** Begin Patch\n*** Add File: src/newmod.py\n@@\n"
                 "+def hello():\n+    return 1\n*** End Patch\n")
        out = oneos_patch.apply_patch_text(patch, wd)
        assert out[0][0] == "src/newmod.py"
        assert (wd / "src" / "newmod.py").read_text(encoding="utf-8") == (
            "def hello():\n    return 1\n")


def test_helper_reapply_fails_cleanly():
    # Applying the same patch twice: the second application fails
    # (the old lines are gone) instead of corrupting the file, and
    # the file keeps the first application's result.
    _require_helper()
    with tempfile.TemporaryDirectory() as tmp:
        wd = _workdir_with_pristine_app(tmp)
        oneos_patch.apply_patch_text(_r1_patch_text(), wd)
        after_first = _md5(wd / "src" / "static" / "app.js")
        assert after_first != _PRISTINE_MD5
        with pytest.raises(oneos_patch.PatchError) as ei:
            oneos_patch.apply_patch_text(_r1_patch_text(), wd)
        assert "找不到" in str(ei.value)
        assert _md5(wd / "src" / "static" / "app.js") == after_first


# ---- item 1: driver wiring (protocol, staging, exclusions) ----

def test_safe_edit_protocol_in_code_prompt():
    # The protocol is part of the base code-kind prompt (never
    # degraded): it names the helper + patch file and both
    # prohibitions (double-quoted apply_patch argument, perl/sed
    # one-liners) that killed run 83 r1/r3.
    prompt = dispatch._build_codex_prompt(
        "E005", "测试任务", "目标文件：src/static/app.js",
        "/tmp/wd", dispatch.CODE_KIND_CODE, ["src/static/app.js"])
    assert "oneos_patch.py" in prompt
    assert "oneos.patch" in prompt
    assert "ONEOS_PATCH" in prompt
    assert "双引号" in prompt
    assert "perl/sed" in prompt
    assert "不要改 oneos_patch.py" in prompt


def test_stage_patch_helper_copies():
    _require_helper()
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        (repo / "src").mkdir(parents=True)
        shutil.copyfile(Path(oneos_patch.__file__), repo / "src" / "oneos_patch.py")
        wd = Path(tmp) / "workdir"
        wd.mkdir()
        dst = dispatch._stage_patch_helper(repo, wd)
        assert dst == wd / "oneos_patch.py"
        assert dst.read_bytes() == (repo / "src" / "oneos_patch.py").read_bytes()


def test_stage_patch_helper_missing_raises():
    # Without the helper in the repo the run must fail loudly and
    # early, not silently fall back to the broken shell path.
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        (repo / "src").mkdir(parents=True)
        wd = Path(tmp) / "workdir"
        wd.mkdir()
        with pytest.raises(RuntimeError):
            dispatch._stage_patch_helper(repo, wd)


def test_changed_files_excludes_helper_and_patch():
    before = {"src/static/app.js": "aaa", "oneos_patch.py": "hhh",
              "oneos.patch": "ppp"}
    after = {"src/static/app.js": "bbb", "oneos_patch.py": "hhh2",
             "oneos.patch": "ppp2"}
    assert dispatch._codex_changed_files(before, after) == ["src/static/app.js"]


def test_t2_new_files_excludes_helper_and_patch():
    actual = ["src/static/app.js", "oneos_patch.py", "oneos.patch", "DESIGN.md"]
    baseline = {"src/static/app.js"}
    assert dispatch._t2_new_files(actual, baseline) == ["DESIGN.md"]


# ---- item 2: tool-call recording from the --json stdout stream ----

def _parse_fixture(name):
    raw = (_FIX / name).read_text(encoding="utf-8")
    return codex_client._parse_jsonl(raw)


def test_parse_jsonl_captures_r1_tool_calls():
    # Real run-83 r1 (stdout format): 2 exec_command calls — the
    # read-only md5sum/rg (exit 0) and the apply_patch shell command
    # (exit 1, bash expansion errors + "Failed to find expected
    # lines"). Usage sums match the observer's four-way close
    # (67,253 / 1,694).
    texts, usage, errors, _fr, tool_calls = _parse_fixture("v71_stdout_r1.jsonl")
    assert len(tool_calls) == 2
    assert [c["name"] for c in tool_calls] == ["exec_command", "exec_command"]
    assert [c["exit_code"] for c in tool_calls] == [0, 1]
    assert "apply_patch" in tool_calls[1]["arguments"]
    assert "Failed to find expected lines" in tool_calls[1]["output"]
    assert "/n8n/workflows?project_id=" in tool_calls[1]["output"]
    assert usage["input_tokens"] == 67253
    assert usage["output_tokens"] == 1694
    assert texts, "agent_message text must still be captured"


def test_parse_jsonl_captures_r3_tool_calls():
    # Real run-83 r3: 2 calls — read (exit 0) and the perl batch
    # replace (exit 255, regex syntax error). Usage 64,342 / 1,408.
    texts, usage, errors, _fr, tool_calls = _parse_fixture("v71_stdout_r3.jsonl")
    assert len(tool_calls) == 2
    assert [c["exit_code"] for c in tool_calls] == [0, 255]
    assert "perl" in tool_calls[1]["arguments"]
    assert "Unknown regexp modifier" in tool_calls[1]["output"]
    assert usage["input_tokens"] == 64342
    assert usage["output_tokens"] == 1408


def test_parse_jsonl_plan_only_r2():
    # Real run-83 r2: ZERO tool calls (pure plan, 57 completion
    # tokens, 2.4 s) — the plan-only signal. Usage 20,302 / 57.
    texts, usage, errors, _fr, tool_calls = _parse_fixture("v71_stdout_r2.jsonl")
    assert tool_calls == []
    assert usage["input_tokens"] == 20302
    assert usage["output_tokens"] == 57
    assert texts, "the plan reply text itself must still be captured"


def test_parse_jsonl_ignores_item_started():
    # A command_execution in item.started has no output yet; only
    # item.completed records a call (no duplicate per call).
    raw = "\n".join([
        '{"type":"item.started","item":{"id":"c1","type":"command_execution","command":"md5sum x","status":"in_progress"}}',
        '{"type":"item.completed","item":{"id":"c1","type":"command_execution","command":"md5sum x","aggregated_output":"abc  x","exit_code":0,"status":"completed"}}',
        '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}',
    ])
    _t, _u, _e, _f, tool_calls = codex_client._parse_jsonl(raw)
    assert len(tool_calls) == 1
    assert tool_calls[0]["exit_code"] == 0


def test_parse_jsonl_exit_code_falls_back_to_output_text():
    # When the exit_code field is absent, the 'Process exited with
    # code N' line in the output text is the fallback (the rollout
    # file's function_call_output text carries it this way).
    raw = "\n".join([
        '{"type":"item.completed","item":{"id":"c1","type":"command_execution","command":"perl -e 1","aggregated_output":"Chunk ID: x\\nProcess exited with code 255\\nOutput:\\nUnknown regexp modifier","status":"completed"}}',
        '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}',
    ])
    _t, _u, _e, _f, tool_calls = codex_client._parse_jsonl(raw)
    assert tool_calls[0]["exit_code"] == 255


def test_tool_calls_summary_plan_only():
    s = dispatch._tool_calls_summary([])
    assert "0 次" in s
    assert "只回文字" in s


def test_tool_calls_summary_failed_calls():
    _t, _u, _e, _f, tool_calls = _parse_fixture("v71_stdout_r1.jsonl")
    s = dispatch._tool_calls_summary(tool_calls)
    assert "2 次" in s
    assert "exit 1" in s
    assert "Failed to find expected lines" in s or "/n8n/workflows" in s


def test_run_result_carries_tool_calls(monkeypatch, tmp_path):
    # run() unpacks the 5-tuple and returns tool_calls in its result
    # dict (the subprocess is mocked; no CLI, no tokens).
    stream = (
        '{"type":"thread.started","thread_id":"t1"}\n'
        '{"type":"item.completed","item":{"id":"c1","type":"command_execution",'
        '"command":"md5sum src/static/app.js","aggregated_output":"abc  src/static/app.js",'
        '"exit_code":0,"status":"completed"}}\n'
        '{"type":"item.completed","item":{"id":"m1","type":"agent_message","text":"done","status":"completed"}}\n'
        '{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":5}}\n')

    class _R:
        returncode = 0
        stdout = stream
        stderr = ""

    monkeypatch.setattr(codex_client, "config",
                        lambda: ("https://example.invalid", "k", codex_client.DEFAULT_MODEL))
    monkeypatch.setattr(codex_client, "binary_path", lambda: "/usr/bin/codex")
    monkeypatch.setattr(codex_client, "check_workdir", lambda w: str(w))
    # The CLI child is started through _run_killable (cancellable Popen).
    monkeypatch.setattr(codex_client, "_run_killable", lambda *a, **k: _R())
    out = codex_client.run("do it", str(tmp_path))
    assert out["thread_id"] == "t1"
    assert out["tool_calls"] == [{"name": "exec_command", "call_id": "c1",
                                  "arguments": "md5sum src/static/app.js",
                                  "output": "abc  src/static/app.js",
                                  "exit_code": 0}]
    assert out["text"] == "done"
    assert out["usage"] == {"input_tokens": 10, "output_tokens": 5}
