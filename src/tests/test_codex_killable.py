"""codex_client._run_killable: real child processes, no Codex, no tokens."""
import subprocess, time, sys
import pytest
from src import codex_client as cc


def test_returns_output_and_code():
    r = cc._run_killable([sys.executable, "-c", "import sys;print(sys.stdin.read().upper())"],
                         "hello", 30, None, "/tmp")
    assert r.returncode == 0 and r.stdout.strip() == "HELLO"


def test_cancel_kills_whole_process_group(tmp_path):
    marker = tmp_path / "child_alive"
    # parent shell spawns a grandchild that would write the marker after 3 s
    script = "(sleep 3; touch %s) & sleep 30" % marker
    flag = {"n": 0}
    def cancel():
        flag["n"] += 1
        return flag["n"] >= 2
    t0 = time.time()
    with pytest.raises(cc.CodexCancelled):
        cc._run_killable(["/bin/bash", "-c", script], "", 60, None, str(tmp_path),
                         cancel_check=cancel, poll_s=0.2)
    assert time.time() - t0 < 5
    time.sleep(3.5)
    assert not marker.exists(), "grandchild survived the cancel"


def test_timeout_kills(tmp_path):
    t0 = time.time()
    with pytest.raises(subprocess.TimeoutExpired):
        cc._run_killable(["/bin/bash", "-c", "sleep 30"], "", 1, None, str(tmp_path), poll_s=0.2)
    assert time.time() - t0 < 4


def test_resume_command_shape(monkeypatch, tmp_path):
    seen = {}
    class _R: returncode = 0; stdout = '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":1}}'; stderr = ""
    def fake(cmd, *a, **k):
        seen["cmd"] = cmd; return _R()
    monkeypatch.setattr(cc, "config", lambda: ("https://x.invalid", "k", cc.DEFAULT_MODEL))
    monkeypatch.setattr(cc, "binary_path", lambda: "/usr/bin/codex")
    monkeypatch.setattr(cc, "check_workdir", lambda w: str(w))
    monkeypatch.setattr(cc, "_run_killable", fake)
    out = cc.run("fix it", str(tmp_path), resume_id="01a251d8-e5b2-79b3-9fb6-dd0424842b00",
                 reasoning_effort="medium")
    cmd = seen["cmd"]
    assert cmd[1:3] == ["exec", "resume"] and "01a251d8-e5b2-79b3-9fb6-dd0424842b00" in cmd
    assert 'model_reasoning_effort="medium"' in cmd and cmd[-1] == "-"
    assert out["thread_id"] == "01a251d8-e5b2-79b3-9fb6-dd0424842b00"


def test_model_and_ids_are_whitelisted(monkeypatch, tmp_path):
    monkeypatch.setattr(cc, "config", lambda: ("https://x.invalid", "k", cc.DEFAULT_MODEL))
    monkeypatch.setattr(cc, "binary_path", lambda: "/usr/bin/codex")
    monkeypatch.setattr(cc, "check_workdir", lambda w: str(w))
    with pytest.raises(cc.CodexError):
        cc.run("x", str(tmp_path), model="evil/model")
    with pytest.raises(cc.CodexError):
        cc.run("x", str(tmp_path), resume_id="abc; rm -rf /")
    with pytest.raises(cc.CodexError):
        cc.run("x", str(tmp_path), reasoning_effort="ultra")
