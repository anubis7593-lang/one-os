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

def test_delivery_checklist_passes_when_complete(tmp_path):
    repo_root, workdir, targets = _two_target_dirs(tmp_path)
    _complete_delivery(workdir)
    assert dispatch._delivery_checklist(str(workdir), targets, targets, str(repo_root)) == []


def test_delivery_checklist_lists_all_missing_items(tmp_path):
    # Only gateway.py changed; no test file, no pytest log, no DESIGN.md.
    repo_root, workdir, targets = _two_target_dirs(tmp_path, dispatch_changed=False)
    changed = ["src/gateway.py"]
    missing = dispatch._delivery_checklist(str(workdir), targets, changed, str(repo_root))
    assert "目标文件 src/dispatch.py md5 未变" in missing
    assert "src/tests/ 无新测试文件" in missing
    assert "pytest 日志缺失" in missing
    assert "DESIGN.md 缺失" in missing
    assert len(missing) == 4


def test_delivery_checklist_skips_md5_for_new_file_task(tmp_path):
    # V58: zero changed + a genuine new implementation file -> the
    # task is a new-file task; the md5 item is skipped, the rest apply.
    repo_root, workdir, targets = _two_target_dirs(tmp_path, False, False)
    _complete_delivery(workdir)
    _write(workdir / "src/newmod.py", "x = 1\n")
    missing = dispatch._delivery_checklist(
        str(workdir), targets, [], str(repo_root), new_files=["src/newmod.py"])
    assert missing == []


def test_delivery_checklist_new_file_task_still_requires_test_log_design(tmp_path):
    repo_root, workdir, targets = _two_target_dirs(tmp_path, False, False)
    _write(workdir / "src/newmod.py", "x = 1\n")
    missing = dispatch._delivery_checklist(
        str(workdir), targets, [], str(repo_root), new_files=["src/newmod.py"])
    assert not any("md5 未变" in m for m in missing)
    assert "src/tests/ 无新测试文件" in missing
    assert "pytest 日志缺失" in missing
    assert "DESIGN.md 缺失" in missing


# ---- item 3: autonomous-self-improve prompt exemption ----

_AUTO_CTX = ("用户指令：自主改进任务 v2\n标签：autonomous-self-improve\n"
             "实例：/root/inst-v68\n修一个驱动缺陷。")
_PLAIN_CTX = "用户指令：修一个驱动缺陷，改 src/dispatch.py。"
_TAG_ONLY_CTX = "用户指令：自主改进任务 v2\n标签：autonomous-self-improve\n修一个驱动缺陷。"
_PATH_ONLY_CTX = "用户指令：修一个驱动缺陷。\n实例：/root/inst-v68\n"


def _code_prompt(ctx):
    return dispatch._build_codex_prompt(
        "架构主管", "技术方案与实现", ctx, "/tmp/wd",
        dispatch.CODE_KIND_CODE, ["src/dispatch.py"])


def test_autonomous_prompt_allows_instance_and_pytest(tmp_path):
    p = _code_prompt(_AUTO_CTX)
    assert "/root/inst-v68" in p
    assert "运行 pytest" in p
    assert "autonomous-self-improve" in p
    assert "不要改工作目录以外的文件" not in p
    assert "不用自己运行 pytest" not in p


def test_ordinary_prompt_keeps_restriction_verbatim(tmp_path):
    p = _code_prompt(_PLAIN_CTX)
    assert "你只需写好文件，不用自己运行 pytest" in p
    assert "不要改工作目录以外的文件" in p
    assert "autonomous-self-improve" not in p
    assert "/root/inst-v68" not in p


def test_tag_without_path_keeps_restriction(tmp_path):
    # Fail closed: the tag alone, with no instance path, exempts
    # nothing. (The tag string itself is in the prompt via the
    # instruction body; what must be absent is the exemption tail.)
    p = _code_prompt(_TAG_ONLY_CTX)
    assert "不要改工作目录以外的文件" in p
    assert "本次任务是自主改进任务" not in p
    assert "还允许修改隔离实例目录" not in p


def test_path_without_tag_keeps_restriction(tmp_path):
    # Fail closed: an instance path without the tag exempts nothing.
    p = _code_prompt(_PATH_ONLY_CTX)
    assert "不要改工作目录以外的文件" in p
    assert "本次任务是自主改进任务" not in p
    assert "还允许修改隔离实例目录" not in p


def test_autonomous_prompt_non_code_branch(tmp_path):
    p = dispatch._build_codex_prompt(
        "前端主管", "做一个页面", _AUTO_CTX, "/tmp/wd",
        dispatch.CODE_KIND_SITE, [])
    assert "/root/inst-v68" in p
    assert "运行 pytest" in p
    assert "不要改工作目录以外的文件" not in p
    p2 = dispatch._build_codex_prompt(
        "前端主管", "做一个页面", _PLAIN_CTX, "/tmp/wd",
        dispatch.CODE_KIND_SITE, [])
    assert "不要改工作目录以外的文件" in p2


def test_assemble_applies_exemption(tmp_path):
    # The real assembly path (_assemble_codex_prompt) must carry the
    # exemption too — the tag survives the T1-section strip.
    prompt, _bd = dispatch._assemble_codex_prompt(
        "架构主管", "技术方案与实现", _AUTO_CTX, str(tmp_path),
        dispatch.CODE_KIND_CODE, ["src/dispatch.py"],
        prompt_token_budget=None)
    assert "/root/inst-v68" in prompt
    assert "运行 pytest" in prompt
    assert "不要改工作目录以外的文件" not in prompt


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

def test_transcript_confirmation_detects_real_sentences():
    from src import dispatch
    # run 76 r3 (the exact sentence that ended the round asking).
    assert dispatch._transcript_has_confirmation(
        "已完成测试。如果你希望，我下一步将直接继续执行。") == "如果你希望"
    # run 77 T2 r1 (zero-change round ending in a request).
    assert dispatch._transcript_has_confirmation(
        "如果你确认，我现在就开始改文件并提交完整交付物。") == "如果你确认"


def test_transcript_confirmation_all_phrases():
    from src import dispatch
    for phrase in dispatch._TRANSCRIPT_CONFIRMATION_PHRASES:
        assert dispatch._transcript_has_confirmation("xxx%syyy" % phrase) == phrase


def test_transcript_confirmation_negative():
    from src import dispatch
    assert dispatch._transcript_has_confirmation(
        "已完成全部改动，测试 4 passed，交付文件见工作目录。") == ""
    assert dispatch._transcript_has_confirmation("") == ""
    assert dispatch._transcript_has_confirmation(None) == ""


def test_transcript_confirmation_error_carries_used():
    from src import dispatch
    e = dispatch._TranscriptConfirmationError("以请示句收尾", 12345)
    assert isinstance(e, dispatch._CodexPostCheckError)
    assert e.used == 12345
    # A confirmation failure is retryable (unlike E2BIG): the next
    # attempt gets the reason as feedback and runs again, so the error
    # must NOT carry the dispatch loop's non-retryable flag.
    assert getattr(e, "non_retryable", False) is False


# ---- item 6: T1 excerpt completeness verification ----

_T1_BODY = "需求一：取消必须立刻停止所有。需求二：不得再花 token。"


def test_t1_coverage_full_pointer_missing():
    from src import dispatch
    assert dispatch._t1_prompt_coverage("xxx" + _T1_BODY + "yyy", _T1_BODY, "t1-doc.md") == "full"
    assert dispatch._t1_prompt_coverage("全文见工作目录 t1-doc.md", _T1_BODY, "t1-doc.md") == "pointer"
    assert dispatch._t1_prompt_coverage("只有指令，没有 T1", _T1_BODY, "t1-doc.md") == "missing"
    assert dispatch._t1_prompt_coverage("只有指令，没有 T1", _T1_BODY, None) == "missing"
    # Empty body is vacuously full (nothing to carry).
    assert dispatch._t1_prompt_coverage("prompt", "", "t1-doc.md") == "full"
    assert dispatch._t1_prompt_coverage("prompt", None, None) == "full"


def test_assemble_t1_coverage_across_budgets(tmp_path):
    # With t1_doc_file given, every budget tier lands full or pointer —
    # never missing, never a silent drop.
    from src import dispatch
    for budget in (None, 500000, 100000, 30000, 0):
        _prompt, bd = dispatch._assemble_codex_prompt(
            "架构主管", "技术方案与实现", "任务：统一取消。", str(tmp_path),
            dispatch.CODE_KIND_CODE, ["src/dispatch.py"],
            strategy_text=_T1_BODY, strategy_label="最新稿件",
            prompt_token_budget=budget, t1_doc_file="t1-doc.md")
        assert bd["t1_coverage"] in ("full", "pointer"), budget
    # No budget limit at all: the full body is in the prompt.
    _prompt, bd = dispatch._assemble_codex_prompt(
        "架构主管", "技术方案与实现", "任务：统一取消。", str(tmp_path),
        dispatch.CODE_KIND_CODE, ["src/dispatch.py"],
        strategy_text=_T1_BODY, strategy_label="最新稿件",
        prompt_token_budget=None, t1_doc_file="t1-doc.md")
    assert bd["t1_coverage"] == "full"


def test_assemble_t1_coverage_missing_raises(tmp_path):
    # Degenerate case: tiny budget + no t1_doc_file -> the T1 body
    # would silently drop; the assembler refuses loudly instead.
    from src import dispatch
    with pytest.raises(RuntimeError, match="T1 摘录缺失"):
        dispatch._assemble_codex_prompt(
            "架构主管", "技术方案与实现", "任务：统一取消。", str(tmp_path),
            dispatch.CODE_KIND_CODE, ["src/dispatch.py"],
            strategy_text=_T1_BODY, strategy_label="最新稿件",
            prompt_token_budget=0, t1_doc_file=None)
