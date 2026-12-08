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


def test_usage_survives_long_output(monkeypatch, tmp_path):
    big = '{"type":"item.completed","item":{"id":"m","type":"agent_message","text":"%s"}}\n' % ("x" * 1000)
    stream = big * 300 + '{"type":"turn.completed","usage":{"input_tokens":7,"output_tokens":3}}\n'
    assert len(stream) > cc.MAX_OUTPUT_CHARS
    class _R: returncode = 0; stdout = stream; stderr = ""
    monkeypatch.setattr(cc, "config", lambda: ("https://x.invalid", "k", cc.DEFAULT_MODEL))
    monkeypatch.setattr(cc, "binary_path", lambda: "/usr/bin/codex")
    monkeypatch.setattr(cc, "check_workdir", lambda w: str(w))
    monkeypatch.setattr(cc, "_run_killable", lambda *a, **k: _R())
    out = cc.run("x", str(tmp_path))
    assert out["usage"] == {"input_tokens": 7, "output_tokens": 3}
    assert out["truncated"] is True


def test_snapshot_ignores_git_and_caches(tmp_path):
    (tmp_path / ".git" / "objects").mkdir(parents=True)
    (tmp_path / ".git" / "objects" / "a").write_text("x")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "m.pyc").write_text("x")
    (tmp_path / "real.py").write_text("x")
    assert cc._snapshot(tmp_path) == ["real.py"]


def test_resumed_session_charges_only_this_turn(monkeypatch, tmp_path):
    stream = '{"type":"turn.completed","usage":{"input_tokens":2700,"cached_input_tokens":2600,"output_tokens":130}}\n'
    class _R: returncode = 0; stdout = stream; stderr = ""
    monkeypatch.setattr(cc, "config", lambda: ("https://x.invalid", "k", cc.DEFAULT_MODEL))
    monkeypatch.setattr(cc, "binary_path", lambda: "/usr/bin/codex")
    monkeypatch.setattr(cc, "check_workdir", lambda w: str(w))
    monkeypatch.setattr(cc, "_run_killable", lambda *a, **k: _R())
    out = cc.run("x", str(tmp_path), resume_id="01a251f5-e438-7342-b46d-b55e9ea7fbf4",
                 usage_before={"input_tokens": 2000, "cached_input_tokens": 1950, "output_tokens": 100})
    assert out["usage"] == {"input_tokens": 700, "cached_input_tokens": 650, "output_tokens": 30}
    assert out["session_usage"]["input_tokens"] == 2700


def test_config_overrides_whitelisted(monkeypatch, tmp_path):
    seen = {}
    class _R: returncode = 0; stdout = ""; stderr = ""
    monkeypatch.setattr(cc, "config", lambda: ("https://x.invalid", "k", cc.DEFAULT_MODEL))
    monkeypatch.setattr(cc, "binary_path", lambda: "/usr/bin/codex")
    monkeypatch.setattr(cc, "check_workdir", lambda w: str(w))
    monkeypatch.setattr(cc, "_run_killable", lambda cmd, *a, **k: (seen.update(cmd=cmd), _R())[1])
    cc.run("x", str(tmp_path), config_overrides={"tool_output_token_limit": 3000})
    assert "tool_output_token_limit=3000" in seen["cmd"]
    with pytest.raises(cc.CodexError):
        cc.run("x", str(tmp_path), config_overrides={"sandbox_mode": 1})
    with pytest.raises(cc.CodexError):
        cc.run("x", str(tmp_path), config_overrides={"tool_output_token_limit": "1; rm"})


# ---- in-flight token limit -------------------------------------------------
def _fake_session(sessions, thread_id, totals):
    d = sessions / "2026" / "12" / "08"; d.mkdir(parents=True, exist_ok=True)
    f = d / ("rollout-2026-12-08T00-00-00-%s.jsonl" % thread_id)
    with open(f, "w") as fh:
        for t in totals:
            fh.write(json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
                "total_token_usage": {"input_tokens": t, "cached_input_tokens": 0, "output_tokens": 10, "total_tokens": t + 10}}}}) + "\n")
    return f


import json  # noqa: E402


def test_rollout_usage_reads_latest_total(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "SESSIONS_DIR", tmp_path)
    _fake_session(tmp_path, "0123abcd-0000-0000-0000-000000000001", [100, 5000, 90000])
    assert cc._rollout_usage("0123abcd-0000-0000-0000-000000000001", {})["total_tokens"] == 90010
    assert cc._rollout_usage("ffffffff-0000-0000-0000-000000000009", {}) is None


def test_round_is_killed_at_token_limit_and_partial_usage_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "SESSIONS_DIR", tmp_path / "sess")
    tid = "0123abcd-0000-0000-0000-000000000002"
    _fake_session(tmp_path / "sess", tid, [100, 800000, 2500000])      # already over the limit
    marker = tmp_path / "alive"
    script = ('echo \'{"type":"thread.started","thread_id":"%s"}\'; '
              '(sleep 4; touch %s) & sleep 30' % (tid, marker))
    t0 = time.time()
    with pytest.raises(cc.CodexTokenLimit) as ei:
        cc._run_killable(["/bin/bash", "-c", script], "", 60, None, str(tmp_path), poll_s=0.2, token_limit=1000000)
    assert time.time() - t0 < 6
    assert ei.value.usage["total_tokens"] == 2500010
    time.sleep(4.5)
    assert not marker.exists(), "child survived the kill"


def test_under_the_limit_nothing_is_killed(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "SESSIONS_DIR", tmp_path / "sess")
    tid = "0123abcd-0000-0000-0000-000000000003"
    _fake_session(tmp_path / "sess", tid, [100, 2000])
    r = cc._run_killable(["/bin/bash", "-c", 'echo \'{"type":"thread.started","thread_id":"%s"}\'; sleep 2; echo done' % tid],
                         "", 60, None, str(tmp_path), poll_s=0.2, token_limit=1000000)
    assert r.returncode == 0 and "done" in r.stdout


def test_run_returns_partial_result_when_limit_hit(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise cc.CodexTokenLimit("limit", usage={"input_tokens": 3000000, "output_tokens": 5000, "total_tokens": 3005000},
                                 output='{"type":"thread.started","thread_id":"0123abcd-0000-0000-0000-000000000004"}\n'
                                        '{"type":"item.completed","item":{"id":"a","type":"agent_message","text":"working"}}\n')
    monkeypatch.setattr(cc, "config", lambda: ("https://x.invalid", "k", cc.DEFAULT_MODEL))
    monkeypatch.setattr(cc, "binary_path", lambda: "/usr/bin/codex")
    monkeypatch.setattr(cc, "check_workdir", lambda w: str(w))
    monkeypatch.setattr(cc, "_run_killable", boom)
    (tmp_path / "f.txt").write_text("x")
    out = cc.run("x", str(tmp_path), token_limit=1000)
    assert out["token_limit_hit"] and out["usage"]["total_tokens"] == 3005000 and out["text"] == "working"
