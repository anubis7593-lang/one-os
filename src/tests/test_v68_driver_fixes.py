"""V68 driver fixes (run 76 prerequisites + 1号's first autonomous task).

Pure-function tests + temp dirs only, no network, no model calls,
zero tokens. Items:
0. E2BIG transport fix (run 78): prompt via stdin, pre-reserve byte
   guard, execve-never-ran settles `none`, no verbatim retry;
1. dual-target code-delivery gate (1号's run-77 candidate, refined to
   preserve the V58 new-file exception) — tests live in
   test_dispatch_dual_target_gate.py;
2. pre-review disk清单 check (_delivery_checklist);
3. autonomous-self-improve prompt exemption;
4. calls.jsonl ledger write path;
5. transcript confirmation-sentence intercept;
6. T1 excerpt completeness verification.
"""
from pathlib import Path

import pytest

from src import dispatch


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _two_target_dirs(tmp_path, dispatch_changed=True, gateway_changed=True):
    """repo + workdir with the two unified-cancel targets."""
    repo_root = tmp_path / "repo"
    workdir = tmp_path / "work"
    targets = ["src/dispatch.py", "src/gateway.py"]
    _write(repo_root / "src/dispatch.py", "a = 1\n")
    _write(repo_root / "src/gateway.py", "b = 1\n")
    _write(workdir / "src/dispatch.py", "a = 2\n" if dispatch_changed else "a = 1\n")
    _write(workdir / "src/gateway.py", "b = 2\n" if gateway_changed else "b = 1\n")
    return repo_root, workdir, targets


def _complete_delivery(workdir):
    _write(workdir / "src/tests/test_x.py", "def test_x():\n    assert True\n")
    _write(workdir / "pytest-last-run.log", "1 passed\n")
    # V79 (run 92 item 6): DESIGN.md must carry each changed
    # target's diff line count (both targets here are 1-line
    # changes, +1/-1 each).
    _write(workdir / "DESIGN.md",
            "# design\nsrc/dispatch.py +1/-1 行\nsrc/gateway.py +1/-1 行\n")


# ---- item 2: pre-review disk清单 check ----









# ---- item 3: autonomous-self-improve prompt exemption ----

_AUTO_CTX = ("用户指令：自主改进任务 v2\n标签：autonomous-self-improve\n"
             "实例：/root/inst-v68\n修一个驱动缺陷。")
_PLAIN_CTX = "用户指令：修一个驱动缺陷，改 src/dispatch.py。"
_TAG_ONLY_CTX = "用户指令：自主改进任务 v2\n标签：autonomous-self-improve\n修一个驱动缺陷。"
_PATH_ONLY_CTX = "用户指令：修一个驱动缺陷。\n实例：/root/inst-v68\n"
















# ---- item 4: calls.jsonl ledger write path ----

def test_calls_path_default_uses_fused_dir(tmp_path, monkeypatch):
    from src import codex_client, gateway
    monkeypatch.delenv("ONE_CALLS_FILE", raising=False)
    monkeypatch.setattr(gateway, "_FUSED_DIR", str(tmp_path))
    assert codex_client._calls_path() == tmp_path / "calls.jsonl"


def test_log_codex_call_writes_row(tmp_path, monkeypatch):
    import json
    from src import codex_client
    target = tmp_path / "calls.jsonl"
    monkeypatch.setenv("ONE_CALLS_FILE", str(target))
    codex_client._log_codex_call(80, {"input_tokens": 100, "output_tokens": 20})
    rows = [json.loads(l) for l in target.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(rows) == 1
    assert rows[0]["project_id"] == 80
    assert rows[0]["prompt_tokens"] == 100
    assert rows[0]["completion_tokens"] == 20
    assert rows[0]["role"] == "codex"


def test_log_codex_call_failure_warns_not_raises(tmp_path, monkeypatch, capsys):
    # V68: a failed ledger write must be visible, not silently
    # swallowed (the Dec-4 divergence went unnoticed for a day).
    from src import codex_client
    monkeypatch.setenv("ONE_CALLS_FILE", str(tmp_path / "no-such-dir" / "calls.jsonl"))
    codex_client._log_codex_call(81, {"input_tokens": 1, "output_tokens": 1})
    assert "calls.jsonl" in capsys.readouterr().err


# ---- item 0: E2BIG transport fix (run 78) ----

_STUB_EXE = '''#!/usr/bin/env python3
"""Test double for /usr/bin/codex: records argv + stdin, prints one
turn.completed JSONL line. No network, no model call."""
import json, sys
from pathlib import Path
argv = sys.argv[1:]
wd = Path(argv[argv.index("-C") + 1]) if "-C" in argv else Path(".")
(wd / "stub-stdin.bin").write_bytes(sys.stdin.buffer.read())
(wd / "stub-argv.json").write_text(json.dumps(argv, ensure_ascii=False), encoding="utf-8")
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}}, ensure_ascii=False))
print(json.dumps({"type": "message", "item": {"type": "agent_message", "text": "stub ok"}}, ensure_ascii=False))
'''


def _r1_prompt():
    # The exact run-78 r1 prompt file (332,057 bytes), shipped as a
    # test fixture so the test proves the real bytes run through the
    # new stdin transport.
    p = Path(__file__).parent / "fixtures" / "run78-r1-prompt.txt"
    return p.read_text(encoding="utf-8")


def test_prompt_bytes_counts_bytes_not_chars():
    from src import codex_client
    assert codex_client._prompt_bytes("a" * 1000) == 1000
    # CJK: 1 char = 3 bytes — a char-counting probe under-reports ~3x.
    assert codex_client._prompt_bytes("中" * 1000) == 3000
    # The run-78 r1 prompt: 195,799 chars but 332,057 bytes.
    prompt = _r1_prompt()
    assert len(prompt) == 195799
    assert codex_client._prompt_bytes(prompt) == 332057


def test_stdin_transport_runs_332k_prompt(tmp_path, monkeypatch):
    import json
    from src import codex_client
    prompt = _r1_prompt()
    assert codex_client._prompt_bytes(prompt) == 332057
    assert codex_client._prompt_bytes(prompt) > codex_client.MAX_ARG_STRLEN
    workdir = tmp_path / "work"
    workdir.mkdir()
    stub = tmp_path / "codex-stub"
    stub.write_text(_STUB_EXE, encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setattr(codex_client, "config",
                        lambda: ("https://example.invalid", "fake-key", "openai/gpt-5.3-codex"))
    monkeypatch.setattr(codex_client, "binary_path", lambda: str(stub))
    monkeypatch.setattr(codex_client, "check_workdir", lambda w: str(w))
    out = codex_client.run(prompt, str(workdir))
    # run() returns one result dict (run_with_budget is the one that
    # returns (out, total)); usage comes from the stub's turn.completed.
    assert out["usage"] == {"input_tokens": 10, "output_tokens": 5}
    assert out["text"] == "stub ok"
    # The full prompt arrived via stdin, byte-identical.
    assert (workdir / "stub-stdin.bin").read_bytes() == prompt.encode("utf-8")
    argv = json.loads((workdir / "stub-argv.json").read_text(encoding="utf-8"))
    # The stdin marker is present; no argv element holds the prompt,
    # and no argv element exceeds the OS per-argument limit.
    assert argv[-1] == "-"
    assert prompt not in argv
    assert max(codex_client._prompt_bytes(a) for a in argv) < codex_client.MAX_ARG_STRLEN


class _FakeEnforce:
    """Minimal fused r4enforce double: records reserve/settle calls."""

    def __init__(self):
        self.reserve_calls = []
        self.settle_calls = []

    def ensure_budget_file(self):
        pass

    def budget_reserve(self, messages, allowed, key=None):
        self.reserve_calls.append((messages, allowed, key))
        return "res-test-1", 1000, allowed

    def budget_settle(self, reservation_id, state, actual=None, evidence=None):
        self.settle_calls.append((reservation_id, state, actual, evidence))

    def classify_call_error(self, http_status=None, error_text=""):
        return "uncertain"


class _FakeFused:
    def __init__(self):
        self.r4enforce = _FakeEnforce()


def _stub_gateway_for_budget(monkeypatch, fake):
    from src import gateway
    monkeypatch.setattr(gateway, "_precheck", lambda pid: None)
    monkeypatch.setattr(gateway, "_load_fused", lambda: fake)


def test_e2big_settles_none_not_uncertain(tmp_path, monkeypatch):
    from src import codex_client
    fake = _FakeFused()
    _stub_gateway_for_budget(monkeypatch, fake)
    monkeypatch.setenv("ONE_CALLS_FILE", str(tmp_path / "calls.jsonl"))

    def _boom(prompt, workdir, sandbox="workspace-write", timeout=None):
        raise codex_client.CodexTransportError(
            "[Errno 7] Argument list too long: '/usr/bin/codex'")

    monkeypatch.setattr(codex_client, "run", _boom)
    with pytest.raises(codex_client.CodexTransportError) as ei:
        codex_client.run_with_budget(82, "test prompt", str(tmp_path))
    assert ei.value.non_retryable is True
    # The reservation was created before the spawn failure — and then
    # fully refunded (state `none`), never `uncertain`.
    assert len(fake.r4enforce.reserve_calls) == 1
    assert len(fake.r4enforce.settle_calls) == 1
    res_id, state, actual, evidence = fake.r4enforce.settle_calls[0]
    assert res_id == "res-test-1"
    assert state == "none"
    assert actual is None
    assert "未启动" in evidence


def test_transport_error_is_non_retryable():
    from src import codex_client
    e = codex_client.CodexTransportError(
        "[Errno 7] Argument list too long: '/usr/bin/codex'")
    assert isinstance(e, codex_client.CodexError)
    assert e.non_retryable is True
    assert e.execve_never_ran is True
    assert e.used == 0
    # The dispatch attempt loop reads exactly this attribute (the
    # `getattr(e, "non_retryable", False)` branch blocks the task
    # instead of re-running the identical prompt verbatim).
    assert getattr(e, "non_retryable", False) is True


def test_byte_guard_refuses_before_reserve(tmp_path, monkeypatch):
    from src import codex_client
    fake = _FakeFused()
    _stub_gateway_for_budget(monkeypatch, fake)
    monkeypatch.setenv("ONE_CALLS_FILE", str(tmp_path / "calls.jsonl"))
    big = "x" * (codex_client.STDIN_TRANSPORT_LIMIT_BYTES + 1)
    with pytest.raises(codex_client.CodexTransportError, match="字节"):
        codex_client.run_with_budget(82, big, str(tmp_path))
    # No reservation was ever created: nothing to settle, nothing held.
    assert fake.r4enforce.reserve_calls == []
    assert fake.r4enforce.settle_calls == []


# ---- item 5: transcript confirmation intercept ----









# ---- item 6: T1 excerpt completeness verification ----

_T1_BODY = "需求一：取消必须立刻停止所有。需求二：不得再花 token。"






