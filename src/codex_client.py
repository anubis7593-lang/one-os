"""Server-side Codex CLI client (codex 0.172.0, relay route).

The Codex CLI does NOT honour OPENAI_API_KEY / OPENAI_BASE_URL env vars
in this version (proven 2026-12-01: a run with only those set went to
https://api.openai.com with no bearer token). The relay is reached through
a custom model provider in the CLI's user config (~/.codex/config.toml):

    model = "openai/gpt-5.3-codex"
    model_provider = "relay"
    [model_providers.relay]
    name = "Relay"
    base_url = "https://apic1.ohmycdn.com/v1"
    env_key = "OHMYGPT_API_KEY"
    wire_api = "responses"

The key itself is never stored in any config file: it is read at runtime
from /root/vega-store/.env (OHMYGPT_API_KEY) and passed to the child
process environment only. It is never printed, logged, or returned to
the browser. Model: openai/gpt-5.3-codex (listed on the relay; the
shut-down gpt-5-codex must never be hard-coded).

Sandbox: read-only or workspace-write only. danger-full-access is
refused. The working directory must be a confined project workdir under
the deploy root (deploy.check_target_path); /root/one-os, Room 3/4 and
every other protected path are refused. Every run has a timeout and an
output cap; every run is logged by the caller.
"""
import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

RELAY_BASE_URL = "https://apic1.ohmycdn.com/v1"
# 2026-12-07: gpt-5.3-codex is not in Codex CLI 0.172's model catalog, so
# every call ran on "fallback metadata" (the CLI says this degrades
# performance; reasoning_output_tokens was 0 on every call). gpt-6.2-sol is
# in the catalog (500k context) and on the relay. ALLOWED_MODELS keeps the
# model choice to a fixed list (no arbitrary model from a prompt).
DEFAULT_MODEL = "openai/gpt-6.2-sol"
ALLOWED_MODELS = ("openai/gpt-6.2-sol", "openai/gpt-6.1-sol", "openai/gpt-5.5", "openai/gpt-5.3-codex",
                  "openai/gpt-5.6-luna", "openai/gpt-6-luna")
ALLOWED_EFFORTS = ("low", "medium", "high", "xhigh")
CODEX_CONFIG = Path(os.getenv("ONE_CODEX_CONFIG", "/root/.codex/config.toml"))
RELAY_ENV_FILE = Path(os.getenv("ONE_RELAY_ENV_FILE", "/root/vega-store/.env"))
ONEOS_ENV_FILE = Path(os.getenv("ONE_CODEX_ENV_FILE", "/root/one-os/.env"))
DEFAULT_TIMEOUT = 300
MIN_TIMEOUT = 30
MAX_TIMEOUT = 3600
MAX_OUTPUT_CHARS = 200000
ALLOWED_SANDBOXES = ("read-only", "workspace-write")

# V68 item 0 (E2BIG): Linux refuses execve when ANY single argv element
# exceeds MAX_ARG_STRLEN (131,072 bytes = PAGE_SIZE * 32). v67 removed
# the 8,000-char prompt cap but kept passing the prompt as one argv
# element, so a full-ref T2 prompt (run 78 r1: 332,057 bytes / 195,799
# chars) failed instantly with [Errno 7] Argument list too long — the
# Codex process never started, 0 tokens, and the pre-exec reservation
# settled `uncertain` (451,300 held across two attempts). The prompt now
# travels via stdin (`codex exec ... -`; `codex exec --help`: "If not
# provided as an argument (or if `-` is used), instructions are read
# from stdin"), so no argv element carries it. stdin itself has no
# kernel byte limit; STDIN_TRANSPORT_LIMIT_BYTES is only a sanity bound
# against pathological prompts, checked BEFORE any reservation.
MAX_ARG_STRLEN = 131072
STDIN_TRANSPORT_LIMIT_BYTES = 4 * 1024 * 1024


class CodexError(Exception):
    pass


class CodexNotConfigured(CodexError):
    pass


class CodexCancelled(CodexError):
    """The run was cancelled (cancel_check returned True) and the Codex
    process group was killed. Tokens used up to that point are unknown."""


class CodexTransportError(CodexError):
    """The Codex child process never started (execve refused the spawn:
    E2BIG / argument list too long, or another spawn OSError). Confirmed
    zero cost — no relay call happened — so run_with_budget settles the
    reservation as `none` (full refund), never `uncertain`. Non-retryable:
    the dispatch attempt loop blocks the task instead of re-running the
    identical prompt verbatim (run 78 wasted a second attempt 3 seconds
    after the first E2BIG). .used is 0 so no leak is recorded by the
    caller."""

    non_retryable = True
    execve_never_ran = True

    def __init__(self, message, used=0):
        super().__init__(message)
        self.used = used


def _env_file_values(path):
    vals = {}
    try:
        for raw in Path(path).read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            vals[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return vals

def config():
    """Return (base_url, key, model) for the relay provider.

    Sources, in order: process env OHMYGPT_*; /root/one-os/.env
    ONE_CODEX_* overrides; /root/vega-store/.env OHMYGPT_*. The key is
    returned to the caller for the child process environment only and
    must never be logged or sent to the browser.
    """
    oneos = _env_file_values(ONEOS_ENV_FILE)
    relay = _env_file_values(RELAY_ENV_FILE)
    base = (os.getenv("OHMYGPT_BASE_URL", "") or oneos.get("ONE_CODEX_BASE_URL", "")
            or relay.get("OHMYGPT_BASE_URL", "") or RELAY_BASE_URL)
    key = (os.getenv("OHMYGPT_API_KEY", "") or oneos.get("ONE_CODEX_API_KEY", "")
           or relay.get("OHMYGPT_API_KEY", ""))
    model = (os.getenv("ONE_CODEX_MODEL", "") or oneos.get("ONE_CODEX_MODEL", "")
             or DEFAULT_MODEL)
    return base.rstrip("/"), key, model


def binary_path():
    return shutil.which("codex")


def probe():
    """No-model-call health check. Returns a dict; raises
    CodexNotConfigured when the relay key or the binary is missing."""
    base, key, model = config()
    if not key:
        raise CodexNotConfigured("未配置中转密钥：Codex 走中转执行环境，密钥在服务器后端 /root/vega-store/.env（OHMYGPT_API_KEY），不要写入前端代码")
    exe = binary_path()
    if not exe:
        raise CodexNotConfigured("服务器未安装 Codex CLI（npm install -g @openai/codex）")
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True,
                           timeout=15, stdin=subprocess.DEVNULL)
    except Exception as e:
        raise CodexError("Codex CLI 无法执行：%s" % e)
    if r.returncode != 0:
        raise CodexError("Codex CLI 版本检查失败")
    return {"binary": exe, "version": ((r.stdout or "").strip().splitlines() or [""])[0],
            "base_url": base, "model": model,
            "provider_configured": CODEX_CONFIG.exists()}


def check_workdir(workdir):
    """Confine runs to project workdirs under the deploy root. Reuses the
    deploy center's protected-path logic; refuses anything outside it."""
    from . import deploy
    p = str(Path(workdir).expanduser())
    if not p or p in (".", "/"):
        raise CodexError("工作目录不合法")
    try:
        return deploy.check_target_path(p, "python")
    except deploy.DeployError as e:
        raise CodexError(str(e))


def _parse_jsonl(raw):
    """Parse the CLI's --json stream. Returns (texts, usage, errors,
    finish_reason, tool_calls). V71 item 2: the old version kept only
    agent_message text and dropped every tool-call item — the
    transcript could not distinguish 'attempted but failed' (run 83
    r1/r3: tool calls present, nonzero exit) from 'plan-only' (run 83
    r2: zero calls), and the r1 transcript's 'apply_patch 失败' hid
    that the model had invoked apply_patch as a SHELL command whose
    argument bash had mangled. tool_calls is a list of {name,
    call_id, arguments, output, exit_code} in call order. V72 item 4:
    arguments are truncated to 20000 chars (was 1500 — the 1500 cap
    cut run 84 r3's ~6,000-char patch command mid-way, so the patch
    tail, the ONEOS_PATCH delimiter and the python3 oneos_patch.py
    invocation were invisible in the record); output stays at 1500
    (the PATCH FAIL line is ~300 chars and fits). NOTE on the item types:
    the --json STDOUT stream uses the CLI's own item types —
    command_execution (fields command / aggregated_output /
    exit_code) and file_change (fields changes[].path/kind) — NOT the
    Responses-API function_call / function_call_output types, which
    appear only in the session rollout file on disk
    (~/.codex/sessions/.../rollout-*.jsonl). The rollout file is the
    ground truth for what the model did (run 83's evidence came from
    it); the stdout stream is what this parser can capture live, and
    it carries the same calls in the CLI's item shape. Only
    item.completed events are recorded (one record per call, with
    its final output and exit code); exit_code prefers the field and
    falls back to the 'Process exited with code N' line in the
    output text."""
    texts, usage, errors = [], None, []
    finish_reason = None
    tool_calls = []
    for ln in raw.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            e = json.loads(ln)
        except Exception:
            continue
        t = e.get("type", "")
        if t == "error":
            errors.append(str(e.get("message", ""))[:500])
        # V47: the CLI sometimes reports why the turn ended (finish
        # reason) on the event itself; keep the first one seen.
        # run() falls back to "stop" for a normally completed turn
        # (the CLI does not surface a model-level reason).
        if finish_reason is None and isinstance(e.get("finish_reason"), str) and e["finish_reason"]:
            finish_reason = e["finish_reason"]
        item = e.get("item") or {}
        _it = item.get("type")
        if _it == "agent_message" and item.get("text"):
            texts.append(item["text"])
        elif t == "item.completed" and _it == "command_execution":
            _out = str(item.get("aggregated_output") or "")
            _ec = item.get("exit_code")
            if not isinstance(_ec, int):
                _m = re.search(r"Process exited with code (\d+)", _out)
                _ec = int(_m.group(1)) if _m else None
            tool_calls.append({"name": "exec_command",
                               "call_id": item.get("id") or "",
                               "arguments": (item.get("command") or "")[:20000],
                               "output": _out[:1500],
                               "exit_code": _ec})
        elif t == "item.completed" and _it == "file_change":
            _changes = item.get("changes") or []
            _desc = "; ".join("%s %s" % (c.get("kind") or "", c.get("path") or "")
                              for c in _changes if isinstance(c, dict))[:500]
            tool_calls.append({"name": "apply_patch",
                               "call_id": item.get("id") or "",
                               "arguments": _desc,
                               "output": str(item.get("status") or "")[:500],
                               "exit_code": None})
        elif t == "item.completed" and _it == "mcp_tool_call":
            tool_calls.append({"name": "%s/%s" % (item.get("server") or "", item.get("tool") or ""),
                               "call_id": item.get("id") or "",
                               "arguments": str(item.get("arguments") or "")[:20000],
                               "output": str(item.get("result") or item.get("error") or "")[:1500],
                               "exit_code": None})
        if t == "turn.completed" and isinstance(e.get("usage"), dict):
            usage = e["usage"]
    return texts, usage, errors, finish_reason, tool_calls


def _thread_id(raw):
    for ln in raw.splitlines():
        try:
            e = json.loads(ln)
        except Exception:
            continue
        if e.get("type") == "thread.started" and e.get("thread_id"):
            return str(e["thread_id"])
    return None

def _snapshot(workdir):
    """File names (relative, capped) inside the workdir, for the
    before/after diff reported to the caller."""
    root = Path(workdir)
    out = []
    skip = {".git", "__pycache__", "node_modules", ".pytest_cache"}
    try:
        for p in sorted(root.rglob("*")):
            if skip.intersection(p.relative_to(root).parts):
                continue
            if p.is_file():
                out.append(str(p.relative_to(root)))
            if len(out) >= 500:
                break
    except Exception:
        pass
    return out


def _prompt_bytes(prompt):
    """UTF-8 byte length of a prompt. Bytes, not chars: the run-78 r1
    prompt is 195,799 chars but 332,057 bytes, and execve counts bytes.
    Any probe/guard that measures chars alone under-reports by ~1.7x on
    a CJK-heavy prompt. Pure, no model call."""
    return len((prompt or "").encode("utf-8"))


def _check_prompt_transport(prompt):
    """Pre-reserve byte guard (V68 item 0). Refuses a prompt over the
    stdin transport sanity bound BEFORE any reservation is created, so
    no reservation is ever left unsettled by an over-large prompt.
    Raises CodexTransportError (non-retryable: retrying the identical
    prompt would fail identically). Prompts under the bound pass —
    including the run-78 r1 prompt (332,057 bytes), which runs through
    the stdin transport."""
    n = _prompt_bytes(prompt)
    if n > STDIN_TRANSPORT_LIMIT_BYTES:
        raise CodexTransportError(
            "提示词过大（%d 字节，%d 字符），超过 stdin 传输上限 %d 字节，"
            "执行前拒绝（未预留预算）；请缩减 ref/ 注入或 T1 摘录后重派"
            % (n, len(prompt or ""), STDIN_TRANSPORT_LIMIT_BYTES))
    return n


def run(prompt, workdir, sandbox="workspace-write", timeout=None, model=None,
        resume_id=None, reasoning_effort=None, cancel_check=None, usage_before=None,
        config_overrides=None, token_limit=None):
    """Run one `codex exec` turn in a confined workdir.

    Returns {'exit_code', 'text', 'usage', 'changed_files', 'elapsed_s',
    'truncated', 'finish_reason'}. Raises CodexNotConfigured (no key /
    no binary), CodexError (bad workdir, bad sandbox, timeout, nonzero
    exit, output over cap).
    The relay key is passed to the child environment only.
    """
    if not isinstance(prompt, str) or not prompt.strip():
        raise CodexError("执行指令不能为空")
    # V68 item 0: the prompt travels via stdin, never as an argv element.
    # V67 removed the 8,000-char cap but kept the prompt as one argv
    # element; Linux refuses execve when any single argument exceeds
    # MAX_ARG_STRLEN (131,072 bytes), so run 78's full-ref T2 prompt
    # (332,057 bytes) died instantly with [Errno 7] Argument list too
    # long — the Codex process never started. The v67 comment claiming
    # the prompt is "bounded by the central budget" was wrong: the OS
    # limit binds first. `codex exec --help`: "If not provided as an
    # argument (or if `-` is used), instructions are read from stdin."
    _check_prompt_transport(prompt)
    if sandbox not in ALLOWED_SANDBOXES:
        raise CodexError("沙箱模式只允许 read-only 或 workspace-write，禁止 danger-full-access")
    base, key, default_model = config()
    if not key:
        raise CodexNotConfigured("未配置中转密钥：Codex 走中转执行环境，密钥在服务器后端 /root/vega-store/.env（OHMYGPT_API_KEY），不要写入前端代码")
    exe = binary_path()
    if not exe:
        raise CodexNotConfigured("服务器未安装 Codex CLI（npm install -g @openai/codex）")
    workdir = check_workdir(workdir)
    Path(workdir).mkdir(parents=True, exist_ok=True)
    use_model = model or default_model
    if use_model not in ALLOWED_MODELS:
        raise CodexError("Codex 模型只允许 %s，不接受 %s" % ("、".join(ALLOWED_MODELS), use_model))
    if reasoning_effort is not None and reasoning_effort not in ALLOWED_EFFORTS:
        raise CodexError("推理强度不合法：%s" % reasoning_effort)
    if resume_id is not None and not re.fullmatch(r"[0-9a-fA-F-]{8,64}", str(resume_id)):
        raise CodexError("会话 id 不合法")
    t = DEFAULT_TIMEOUT if timeout is None else int(timeout)
    t = max(MIN_TIMEOUT, min(MAX_TIMEOUT, t))
    before = _snapshot(workdir)
    before_md5 = {p: _file_md5(Path(workdir) / p) for p in before}
    env = dict(os.environ)
    env["OHMYGPT_API_KEY"] = key
    env.pop("OPENAI_API_KEY", None)
    extra = []
    for k, v in (config_overrides or {}).items():
        # whitelisted numeric knobs only (validated against codex 0.172 with
        # --strict-config): cap tool output kept in context, compact early.
        if k not in ("tool_output_token_limit", "model_auto_compact_token_limit") or not isinstance(v, int):
            raise CodexError("不允许的 Codex 配置项：%s" % k)
        extra += ["-c", "%s=%d" % (k, v)]
    if reasoning_effort:
        extra += ["-c", 'model_reasoning_effort="%s"' % reasoning_effort]
    if resume_id:
        # `codex exec resume` has no --sandbox/-C flags: sandbox comes from
        # config, the workdir from the process cwd.
        cmd = [exe, "exec", "resume", "--json", "--skip-git-repo-check",
               "-m", use_model, "-c", 'sandbox_mode="%s"' % sandbox] + extra + [str(resume_id), "-"]
    else:
        cmd = [exe, "exec", "--json", "--sandbox", sandbox,
               "--skip-git-repo-check", "-m", use_model] + extra + ["-C", workdir, "-"]
    started = time.time()
    try:
        r = _run_killable(cmd, prompt, t, env, workdir, cancel_check, token_limit=token_limit)
    except CodexTokenLimit as tl:
        # Not an error: the round was stopped at its limit. Return what the
        # session did so far (partial work is in the workspace) and the
        # usage read from the session file, so the budget is settled on facts.
        texts, _u, _e, _f, calls = _parse_jsonl((tl.output or "")[:MAX_OUTPUT_CHARS * 2])
        after = _snapshot(workdir)
        changed = sorted(set(after) - set(before)) + sorted(
            p for p in set(before) & set(after) if _file_md5(Path(workdir) / p) != before_md5.get(p))
        return {"exit_code": -9, "text": "\n\n".join(texts), "usage": tl.usage or {}, "changed_files": changed,
                "elapsed_s": round(time.time() - started, 1), "truncated": False, "tool_calls": calls,
                "thread_id": _thread_id(tl.output or "") , "session_usage": tl.usage, "token_limit_hit": True,
                "finish_reason": "token_limit"}
    except subprocess.TimeoutExpired:
        raise CodexError("Codex 执行超时（%d 秒），已终止" % t)
    except OSError as e:
        # The child never started (execve refused the spawn): confirmed
        # zero cost, non-retryable — see CodexTransportError.
        raise CodexTransportError("Codex 执行失败（进程未启动，execve 拒绝：%s；未产生任何费用）" % e) from e
    elapsed = time.time() - started
    raw = r.stdout or ""
    # Parse the WHOLE stream: usage arrives in the last event
    # (turn.completed). Truncating first dropped it on long agent runs, so
    # real spend was recorded as unknown (2026-12-07, 40-tool-call run).
    truncated = len(raw) > MAX_OUTPUT_CHARS
    texts, usage, errors, _fr, _tool_calls = _parse_jsonl(raw)
    session_usage = dict(usage) if isinstance(usage, dict) else None
    if usage and resume_id and isinstance(usage_before, dict):
        # A resumed session reports usage accumulated over the WHOLE
        # session (2026-12-07: round 2 of a 2-round job reported 2.7M =
        # rounds 1+2). Charge only this turn: current minus previous.
        usage = {k: (v - usage_before.get(k, 0)) if isinstance(v, int) and isinstance(usage_before.get(k, 0), int) else v
                 for k, v in usage.items()}
        if any(isinstance(v, int) and v < 0 for v in usage.values()):
            usage = session_usage  # counter reset: never under-charge
    after = _snapshot(workdir)
    changed = sorted(set(after) - set(before)) + sorted(
        p for p in set(before) & set(after)
        if _file_md5(Path(workdir) / p) != before_md5.get(p))
    if r.returncode != 0:
        detail = "; ".join(errors[-2:]) if errors else (r.stderr or "")[-300:]
        raise CodexError("Codex 执行失败（exit %d）：%s" % (r.returncode, detail))
    return {"exit_code": r.returncode, "text": "\n\n".join(texts),
            "usage": usage or {}, "changed_files": changed,
            "elapsed_s": round(elapsed, 1), "truncated": truncated,
            # V71 item 2: the tool calls the model made this turn
            # (command_execution / file_change items from the --json
            # stream). codex_execute saves them next to the
            # transcript and feeds the one-line summary into the redo
            # feedback. An empty list is the plan-only signal.
            "tool_calls": _tool_calls,
            "thread_id": _thread_id(raw) or (str(resume_id) if resume_id else None),
            "session_usage": session_usage,
            # V47: the real turn end reason when the CLI reports one,
            # else "stop" (normal completion). run_with_budget logs it;
            # codex_execute saves it in the transcript. Never hard-code
            # a reason the run did not report (the old ledger wrote
            # "stop" for every call, including timeouts and errors).
            "finish_reason": _fr or "stop"}


SESSIONS_DIR = Path(os.getenv("ONE_CODEX_SESSIONS", os.path.expanduser("~/.codex/sessions")))


def _rollout_usage(thread_id, cache):
    """Running token usage of a live Codex session, read from the session
    file Codex writes (token_count events, updated after every model
    request). Returns the usage dict or None. cache holds the file path."""
    try:
        path = cache.get("path")
        if not path:
            hits = list(SESSIONS_DIR.glob("**/rollout-*-%s.jsonl" % thread_id))
            if not hits:
                return None
            path = cache["path"] = hits[0]
        size = path.stat().st_size
        with open(path, "rb") as f:
            f.seek(max(0, size - 400000))
            tail = f.read().decode("utf-8", errors="replace")
        last = None
        for ln in tail.splitlines():
            if '"token_count"' not in ln:
                continue
            try:
                j = json.loads(ln)
            except Exception:
                continue
            info = (j.get("payload") or {}).get("info") or {}
            if isinstance(info.get("total_token_usage"), dict):
                last = info["total_token_usage"]
        return last
    except Exception:
        return None


class CodexTokenLimit(CodexError):
    """The round used more tokens than its limit; the process group was
    killed. .usage holds the usage read from the session file."""
    def __init__(self, msg, usage=None, output=""):
        super().__init__(msg)
        self.usage, self.output = usage, output


def _run_killable(cmd, prompt, timeout, env, cwd, cancel_check=None, poll_s=1.0, token_limit=None):
    """subprocess.run equivalent that can be cancelled. The child runs in
    its own process group; on timeout or when cancel_check() returns True
    the whole group (codex plus any shell it spawned) is killed. Before
    this, cancelling a run only changed a DB row and the Codex process ran
    to completion (and kept spending)."""
    import signal
    import tempfile
    with tempfile.TemporaryFile() as fout, tempfile.TemporaryFile() as ferr:
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=fout, stderr=ferr,
                             env=env, cwd=cwd, start_new_session=True)
        try:
            p.stdin.write(prompt.encode("utf-8"))
            p.stdin.close()
        except BrokenPipeError:
            pass
        deadline = time.time() + timeout
        reason = None
        tick = 0
        thread_id, cache, limit_usage = None, {}, None
        while p.poll() is None:
            tick += 1
            if token_limit and tick % 3 == 0:
                try:
                    if thread_id is None:
                        # pread: the child shares this file's offset, never seek it
                        head = os.pread(fout.fileno(), 4000, 0).decode("utf-8", errors="replace")
                        m = re.search(r'"thread_id"\s*:\s*"([0-9a-fA-F-]{8,64})"', head)
                        thread_id = m.group(1) if m else None
                    if thread_id:
                        u = _rollout_usage(thread_id, cache)
                        if u and int(u.get("total_tokens") or 0) > token_limit:
                            reason, limit_usage = "token_limit", u
                except Exception:
                    pass
            if reason:
                pass
            elif time.time() > deadline:
                reason = "timeout"
            elif cancel_check is not None:
                try:
                    if cancel_check():
                        reason = "cancel"
                except Exception:
                    pass
            if reason:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait()
                break
            time.sleep(poll_s)
        fout.seek(0); ferr.seek(0)
        out = fout.read().decode("utf-8", errors="replace")
        err = ferr.read().decode("utf-8", errors="replace")
    if reason == "timeout":
        raise subprocess.TimeoutExpired(cmd, timeout, output=out, stderr=err)
    if reason == "cancel":
        raise CodexCancelled("Codex 执行已取消（进程组已终止）")
    if reason == "token_limit":
        raise CodexTokenLimit("本轮用量超过上限 %d token，Codex 进程已终止" % token_limit, usage=limit_usage, output=out)
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def _file_md5(p):
    try:
        return hashlib.md5(Path(p).read_bytes()).hexdigest()
    except Exception:
        return ""


# ---- budget-wired run (moved from main.py so the dispatch engine can
# reuse the same helper without importing the HTTP layer). The
# reservation is estimated from the prompt (the CLI adds its own system
# prompt on top, so the estimate is low); settle corrects the counter
# to the real total. Raises CodexNotConfigured / CodexError, or
# CodexError when the budget cannot cover the reservation (hard stop,
# the run never starts). Returns (run() result, total_tokens).
def _calls_path():
    p = os.getenv("ONE_CALLS_FILE")
    if p:
        return Path(p)
    from . import gateway as _gw
    return Path(_gw._FUSED_DIR) / "calls.jsonl"


def _log_codex_call(project_id, usage, error=None, finish_reason=None):
    """One ledger row for a Codex call. finish_reason is the real turn
    end reason when the caller knows it (run() result / timeout /
    error); it defaults to "stop" only for a normally completed turn.
    V47: the old code wrote "stop" unconditionally — timeouts and
    errors were indistinguishable from clean completions in the
    ledger, which is why run 2's Codex call could not be diagnosed."""
    try:
        pt = usage.get("input_tokens")
        ct = usage.get("output_tokens")
        pt = pt if type(pt) is int else 0
        ct = ct if type(ct) is int else 0
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
                 "model": "openai/gpt-5.3-codex", "role": "codex",
                 "prompt_tokens": pt, "completion_tokens": ct, "verdict": None,
                 "image_count": 0, "image_sha256": None, "http_status": 200,
                 "finish_reason": finish_reason or "stop", "project_id": project_id}
        if error:
            entry["error"] = str(error)[:500]
        with open(_calls_path(), "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        # V68: never swallow a ledger write failure silently. The
        # Dec-4 path divergence (the dispatch env wrote to
        # fused-calls.jsonl while observers read fused/calls.jsonl)
        # went unnoticed for a day because this except passed
        # silently. A failed write must be visible in the dispatch
        # log; the call itself still does not fail on a ledger error.
        try:
            print("calls.jsonl write failed: %s" % e, file=sys.stderr)
        except Exception:
            pass


def _budget_hooks():
    """(reserve, settle) from the fused budget enforcement, mirroring
    maf.py. Returns (None, None) when the fused module has no budget
    hooks (local test stub): the caller then runs without a reservation
    and the ledger still records the spend. Never raises."""
    try:
        from . import gateway as _gw
        fused = _gw._load_fused()
    except Exception:
        return None, None
    enforce = getattr(fused, "r4enforce", None)
    reserve = getattr(enforce, "budget_reserve", None) if enforce else None
    settle = getattr(enforce, "budget_settle", None) if enforce else None
    if not callable(reserve) or not callable(settle):
        return None, None
    return reserve, settle


def _reserve_error(fused, e):
    """Map a reserve failure to the CodexError the caller raises. A config
    error and a reconcile block get their own messages (never dressed up
    as "budget exhausted")."""
    cls = getattr(getattr(fused, "r4enforce", None), "BudgetConfigError",
                  None)
    if cls is not None and isinstance(e, cls):
        return CodexError("预算配置错误：%s" % e)
    cls = getattr(getattr(fused, "r4enforce", None),
                  "BudgetReconcileRequired", None)
    if cls is not None and isinstance(e, cls):
        return CodexError("须先对账：%s" % e)
    return CodexError("ONE-OS 预算不足或已用完：%s" % e)


def _reserve_new_style(reserve):
    """True when the fused reserve accepts the V39 `key` kwarg."""
    try:
        import inspect
        return "key" in inspect.signature(reserve).parameters
    except (TypeError, ValueError):
        return False


# V62: Codex reservation must cover the CLI-attached workdir context,
# not just the prompt string (run 54/58: reserved ~12.8k per call,
# settled 56,897/122,308/108,899 and 16,158/51,997/70,356 — the
# settlements are input-dominated: the CLI reads the staged target
# files and the accumulated prompt/transcript files, none of which
# the fused prompt estimate counts; the refund went negative by up to
# -109,472). The reservation size is prompt_est (fused, prompt only)
# + this allowance: output allowance 8,192 + expected workdir-context
# input, capped so one hold never exceeds ~113k (a 500k run cap keeps
# headroom; settle refunds the exact difference, so the final ledger
# is exact either way). The returned `allowed` is NOT passed to the
# CLI as a model cap in this path (run() takes no max_tokens), so the
# max_tokens argument here is purely the reservation size — the fused
# budget gate itself (reserve/settle mechanics, caps, raise
# conditions) is untouched. The estimator mirrors the fused heuristic
# (CJK 0.6 / other 0.25 per char); note the fused copy has a typo at
# room4_enforce.py:320 (`0xFF00 <= 0xFFEF`, missing `o`) that counts
# every char as CJK — reported separately, NOT fixed here (fused
# layer, shared by all callers).
CODEX_OUTPUT_ALLOWANCE = 8192
CODEX_MAX_WORKDIR_CONTEXT_TOKENS = 100000

# V79 (run 92 RC3): a Codex call's prompt_tokens grow by one full
# prompt per tool round-trip -- measured on run 92's 5 real calls
# (fused/calls.jsonl project 96): prompt_tokens = 24,138 + 25,579 x
# n_tool_calls (OLS, residuals <=674; per-trip increment 0.96-1.06
# prompt tokens per prompt char, mean ~1.03). The v78 reserve sized
# `allowed` for ONE pass (prompt estimate + 8,192 output + workdir
# context, no round-trip term), so r1 turn 1 reserved 66,638 and
# settled 102,973 (refund -36,335). The reserve now carries an extra
# round-trips term, and the same constants drive the pre-call
# expected-settle estimate (dispatch._codex_next_call_allowed).
# 1.05 tokens/char is the measured per-trip rate rounded up; 3 is
# the expected extra trips (run 92's turns made 0-3 calls; v96:
# run 100 resume-8's 6-tool-call turn settled 274,636 against the
# 246,042 estimate at 2 trips -- 11% low -- and 3 trips estimates
# 325,325, covering it. A turn with more than 3 tool calls can still
# exceed the estimate; the max(last settle) term in
# dispatch._codex_next_call_allowed catches the NEXT call, and the
# v96 T2 gate keeps such a turn from starting on a rejected T1.)
_CODEX_PROMPT_TOKENS_PER_CHAR = 1.05
_CODEX_EXPECTED_EXTRA_ROUND_TRIPS = 3


def _codex_fused_prompt_tokens(prompt):
    """Fused-style prompt-token estimate for one prompt string:
    0.6 tokens per char (the fused estimator's rate, including its
    typo that counts every char as CJK -- mirrored deliberately so
    this reconstructs the fused reserve exactly)."""
    return int(0.6 * len(prompt or "")) + 1


def _codex_round_trip_allowance(prompt):
    """Expected extra input tokens from tool round-trips in one call:
    3 expected extra trips x 1.05 tokens/char x prompt length (v96:
    raised from 2 -- run 100 resume-8's 6-tool-call turn settled
    274,636, above the 2-trip estimate 246,041)."""
    return (_CODEX_EXPECTED_EXTRA_ROUND_TRIPS
            * int(len(prompt or "") * _CODEX_PROMPT_TOKENS_PER_CHAR))


def _codex_expected_settle_tokens(prompt,
                                  extra_trips=_CODEX_EXPECTED_EXTRA_ROUND_TRIPS):
    """Expected settled tokens for one call: the prompt re-sent once
    per round-trip (1 + extra_trips passes at 1.05 tokens/char) +
    the 8,192 output allowance. An expectation, not a maximum: run
    92's 3-call turn settled 102,973 against an 84,757 full
    estimate -- the run-cap overrun detector is the backstop. v96:
    run 100 resume-8's 6-call turn settled 274,636; the 3-trip
    estimate for its 75,508-char prompt is 325,325, covering it."""
    return (int(len(prompt or "") * _CODEX_PROMPT_TOKENS_PER_CHAR
                * (1 + extra_trips))
            + CODEX_OUTPUT_ALLOWANCE)


def _codex_expected_hold_tokens(prompt, workdir):
    """Expected total hold (reserve) for one call on the old
    formula's basis plus the round-trip term: fused prompt estimate
    + output allowance + workdir context + round-trip allowance.
    Run 92 r1 turn 1: 117,630, covering its 102,973 settle where
    the old 66,588 did not."""
    return (_codex_fused_prompt_tokens(prompt)
            + CODEX_OUTPUT_ALLOWANCE
            + _codex_workdir_context_tokens(workdir)
            + _codex_round_trip_allowance(prompt))


def _codex_text_tokens(text):
    """Token estimate for one text, mirroring the fused heuristic
    (CJK ~0.6, other ~0.25 per char). Pure, no model call."""
    cjk = 0
    other = 0
    for ch in text or "":
        o = ord(ch)
        if (0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF
                or 0x3000 <= o <= 0x303F or 0xFF00 <= o <= 0xFFEF):
            cjk += 1
        else:
            other += 1
    return int(cjk * 0.6 + other * 0.25) + 1


def _codex_workdir_context_tokens(workdir):
    """Expected workdir-context input tokens for one Codex call: the
    token estimate of every file under the workdir (staged targets,
    ref/ files, accumulated prompt/transcript files — the files the
    CLI ingests on top of the prompt), capped at
    CODEX_MAX_WORKDIR_CONTEXT_TOKENS. Files over 1MB are skipped
    (pathological; the CLI would not read one fully in a turn).
    Missing/unreadable workdir -> 0 (reservation falls back to the
    old prompt-only basis). Never raises. Pure, no model call."""
    try:
        root = Path(workdir)
        if not root.is_dir():
            return 0
        total = 0
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            try:
                if p.stat().st_size > 1024 * 1024:
                    continue
                total += _codex_text_tokens(p.read_text(encoding="utf-8", errors="ignore"))
            except Exception:
                continue
            if total >= CODEX_MAX_WORKDIR_CONTEXT_TOKENS:
                return CODEX_MAX_WORKDIR_CONTEXT_TOKENS
        return min(total, CODEX_MAX_WORKDIR_CONTEXT_TOKENS)
    except Exception:
        return 0


def _budget_reserve_id(fused, messages, allowed):
    """V39 reserve returning (res_id, reserved, allowed). res_id is None
    on a pre-V39 fused (legacy 2-tuple reserve)."""
    reserve = getattr(getattr(fused, "r4enforce", None), "budget_reserve",
                      None)
    if not callable(reserve):
        return None, 0, allowed
    try:
        if _reserve_new_style(reserve):
            return reserve(messages, allowed, key=None)
        reserved, allowed = reserve(messages, allowed)
        return None, reserved, allowed
    except Exception as e:
        raise _reserve_error(fused, e) from None


def _budget_settle_id(fused, res_id, reserved, state, actual=None,
                      evidence=None):
    """V39 settle. Never raises. Legacy fused (res_id None): the old
    settle(reserved, actual) call runs for `known` / `none` only;
    `unknown` / `uncertain` keep the reservation (no settle call)."""
    settle = getattr(getattr(fused, "r4enforce", None), "budget_settle",
                     None)
    if not callable(settle) or not reserved:
        return
    try:
        if res_id is None:
            if state == "known":
                settle(reserved, actual)
            elif state == "none":
                settle(reserved, 0)
        else:
            settle(res_id, state, actual, evidence)
    except Exception:
        pass


def _classify_error(fused, error_text=""):
    """'none' only when the error proves the relay rejected the call
    before generating (4xx); anything else is 'uncertain'. Falls back
    to 'uncertain' — never guess 'none'."""
    fn = getattr(getattr(fused, "r4enforce", None), "classify_call_error",
                 None)
    if callable(fn):
        try:
            return fn(None, error_text)
        except Exception:
            pass
    return "uncertain"


def run_with_budget(project_id, prompt, workdir, sandbox="workspace-write", timeout=None, **run_kwargs):
    # 统一门禁：与 gateway.ask / maf.run 共用同一道预查（gateway._precheck）：
    # 紧急停止 + 全局预算 + 项目预算，不再各入口自己写一份（审计 P9）。
    # 项目/run 下限仍由 dispatch.codex_execute 另管（40,000 token 下限）。
    # 懒 import，避免 import 环。
    from . import gateway as _gw
    try:
        _gw._precheck(project_id)
    except _gw.GatewayError as e:
        raise CodexError(str(e)) from None
    # V58 note (kept, corrected V68): this used to fail fast here on a
    # >8,000-char prompt because run() raised the same CodexError only
    # AFTER the 8,192-token reservation, leaving unsettled reservations
    # behind (run 46: 3 x ~13,469 pending). V67 removed the 8,000-char
    # raise entirely, but the claim that "no reservation is ever left
    # unsettled by an over-long prompt" was false: v67 still passed the
    # prompt as one argv element, and run 78's 332,057-byte prompt died
    # with E2BIG AFTER the 225,602-token reservation, settling
    # `uncertain` (451,300 held across two attempts). Two backstops now:
    # (1) _check_prompt_transport below refuses an over-ceiling prompt
    # BEFORE any reservation (zero tokens, no reservation); (2) a spawn
    # failure after reserving settles `none` (see the except branch).
    _check_prompt_transport(prompt)
    reserve, settle = _budget_hooks()
    fused = None
    res_id = None
    reserved = 0
    if reserve is not None:
        try:
            from . import gateway as _gw
            fused = _gw._load_fused()
            try:
                fused.r4enforce.ensure_budget_file()
            except Exception as e:
                cls = getattr(fused.r4enforce, "BudgetConfigError", None)
                if cls is not None and isinstance(e, cls):
                    raise CodexError("预算配置错误：%s" % e) from None
            # V62: reserve prompt + output allowance + expected
            # workdir-context input (see _codex_workdir_context_tokens:
            # the fused prompt estimate counts only the prompt string,
            # while settlement counts prompt + CLI-attached workdir
            # context + output — run 54/58 settled 4-9x the old
            # ~12.8k reservation). V79: plus the round-trip term --
            # settlement also re-sends the prompt once per tool
            # round-trip (run 92 RC3), which the one-pass reserve
            # never covered. The fused gate itself is untouched.
            res_id, reserved, allowed = _budget_reserve_id(
                fused, [{"role": "user", "content": prompt}],
                CODEX_OUTPUT_ALLOWANCE
                + _codex_workdir_context_tokens(workdir)
                + _codex_round_trip_allowance(prompt))
        except CodexError:
            raise
        except Exception as e:
            raise CodexError("ONE-OS 预算不足或已用完：%s" % e) from None
    try:
        out = run(prompt, workdir, sandbox=sandbox, timeout=timeout, **run_kwargs)
    except Exception as e:
        if isinstance(e, CodexTransportError):
            # V68 item 0: execve never ran, so the relay was never
            # reached — confirmed no cost (V39 `none`: full refund).
            # Never `uncertain`: run 78's two E2BIG reservations settled
            # `uncertain` and were counted by the stop decision although
            # the Codex process never started. The error is
            # non-retryable, so the dispatch attempt loop blocks the
            # task instead of re-running the identical prompt verbatim.
            if fused is not None:
                _budget_settle_id(
                    fused, res_id, reserved, "none", None,
                    "Codex 进程未启动（execve 拒绝），无费用：%s" % str(e)[:300])
            _log_codex_call(project_id, {}, error=e, finish_reason="error")
            raise
        # V39: a failed Codex run is "uncertain" (keep + pending) unless
        # the error proves no relay call happened (4xx). Never refund
        # a failure blindly (the old settle(reserved, 0)).
        if fused is not None:
            _budget_settle_id(
                fused, res_id, reserved,
                _classify_error(fused, str(e)), evidence=str(e)[:500])
        # V47: log the real end reason — a timeout is not a clean
        # "stop", and neither is any other failure.
        _fr = "timeout" if "超时" in str(e) else "error"
        _log_codex_call(project_id, {}, error=e, finish_reason=_fr)
        raise
    usage = out.get("usage") or {}
    pt = usage.get("input_tokens")
    ct = usage.get("output_tokens")
    total = (pt + ct) if type(pt) is int and type(ct) is int else None
    if fused is not None and reserved:
        # V39: usage known -> "known"; the CLI reporting no usage is
        # "unknown" (keep the reservation + pending), not a silent leak.
        if total is not None:
            _budget_settle_id(fused, res_id, reserved, "known", total)
        else:
            _budget_settle_id(fused, res_id, reserved, "unknown", None,
                              "Codex CLI 未返回用量")
    _log_codex_call(project_id, usage, finish_reason=out.get("finish_reason"))
    return out, total
