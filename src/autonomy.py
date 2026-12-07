"""Autonomy loop (2026-12-07): ONE-OS maintains itself.

- A Python error inside the engine (a bug in ONE-OS, not a hard task or a
  relay outage) starts a self-repair engine job on ONE-OS's own code,
  deduplicated by error signature and rate-limited.
- Any "self" job that passed program verification and independent review
  is queued for release; the queue is released through release.py (staging
  tests, backup, health check, automatic rollback) only when no run is in
  progress, so a restart never cuts a job off.
- Runs interrupted by a restart are resumed from their checkpoints.

tick() is called every minute by the service (main.py). Everything here is
program logic; no model decides whether to release.
"""
import json
import os
import time
import traceback
from pathlib import Path

from .db import db

SELF_REPAIR_MARK = "[自修复]"
SELF_REPAIR_BUDGET = int(os.getenv("ONE_SELF_REPAIR_BUDGET", "2000000"))
SELF_REPAIR_PER_DAY = int(os.getenv("ONE_SELF_REPAIR_PER_DAY", "3"))
AUTO_RELEASE = os.getenv("ONE_AUTO_RELEASE", "1") == "1"
AUTO_RESUME_BUDGET_STEP = 1000000
RESUME_WAIT_MIN = int(os.getenv("ONE_RESUME_WAIT_MIN", "10"))
MAX_AUTO_RESUMES = int(os.getenv("ONE_MAX_AUTO_RESUMES", "6"))


def _root():
    return Path(os.getenv("ONE_OS_ROOT", "/root/one-os"))


def _data():
    from . import db as dbmod
    return Path(dbmod.DB).parent


def _queue_path():
    return _data() / "release-queue.json"


def _load_queue():
    try:
        return json.loads(_queue_path().read_text(encoding="utf-8"))
    except Exception:
        return []


def _save_queue(q):
    p = _queue_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(q, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


# ------------------------------------------------------------ self-repair

def error_signature(exc, tb_text):
    """Exception type + the innermost ONE-OS frame (file:function)."""
    frame = ""
    for ln in tb_text.splitlines():
        ln = ln.strip()
        if ln.startswith('File "') and "/src/" in ln:
            try:
                path = ln.split('"')[1]
                func = ln.rsplit(" in ", 1)[-1]
                frame = "%s:%s" % (Path(path).name, func)
            except Exception:
                pass
    return "%s@%s" % (type(exc).__name__, frame or "?")


def is_system_bug(exc):
    """A defect in ONE-OS's own code, worth a self-repair job. Not: the
    task was hard (EngineError), the relay/Codex failed (CodexError,
    GatewayError), or the run was stopped."""
    from . import engine, codex_client, gateway
    if isinstance(exc, (engine.EngineError, engine.Stop, codex_client.CodexError, gateway.GatewayError)):
        return False
    return True


def on_engine_failure(run_id, instruction, exc, tb_text):
    """Called by engine.run on an unexpected exception. Returns the new
    self-repair run id, or None."""
    if SELF_REPAIR_MARK in (instruction or "") or not is_system_bug(exc):
        return None
    sig = error_signature(exc, tb_text)
    with db() as c:
        recent = c.execute(
            "SELECT instruction FROM dispatch_runs WHERE template='自主执行' AND instruction LIKE ? "
            "AND created >= datetime('now','-1 day')", ("%" + SELF_REPAIR_MARK + "%",)).fetchall()
        if any(sig in (r["instruction"] or "") for r in recent):
            return None
        if len(recent) >= SELF_REPAIR_PER_DAY:
            return None
    instr = ("%s 执行引擎在 run #%d 中出现程序错误（签名 %s）。找出根因并做通用修复，补测试证明修复有效。\n"
             "错误：%s: %s\n调用栈末尾：\n%s" % (SELF_REPAIR_MARK, run_id, sig, type(exc).__name__,
                                          str(exc)[:500], tb_text[-3000:]))
    from . import dispatch
    import threading
    with db() as c:
        rid, _pid, _t = dispatch.create_dispatch(c, instr, template="自主执行",
                                                 budget_tokens=SELF_REPAIR_BUDGET)
    threading.Thread(target=dispatch.run_dispatch, args=(rid,), daemon=True).start()
    return rid


# ------------------------------------------------------------ release queue

def queue_release(run_id, patch_path, title=""):
    if not AUTO_RELEASE:
        return False
    q = _load_queue()
    if any(x.get("run_id") == run_id for x in q):
        return False
    q.append({"run_id": run_id, "patch": str(patch_path), "title": title,
              "queued": time.strftime("%Y-%m-%d %H:%M:%S"), "status": "queued"})
    _save_queue(q)
    return True


def _release_one(item):
    from . import release
    try:
        rec = release.release(item["patch"], wait=False)
        item["status"] = "launched"
        item["release"] = {k: rec.get(k) for k in ("unit", "backup", "tests", "workdir")}
    except release.ReleaseError as e:
        msg = str(e)
        if "进行中的派单" in msg or "新派单开始" in msg:
            return False            # busy: try again next tick
        item["status"] = "refused"
        item["reason"] = msg[:1500]
        # a candidate that no longer applies or breaks tests on the current
        # code is not retried; record why
    except Exception as e:
        item["status"] = "error"
        item["reason"] = "%s: %s" % (type(e).__name__, str(e)[:1000])
    return True


def process_release_queue():
    q = _load_queue()
    for item in q:
        if item.get("status") != "queued":
            continue
        if _release_one(item):
            _save_queue(q)
            # one release per tick: the service restarts if it launched
            return item
        return None
    return None


# ------------------------------------------------------------ auto-resume

def resume_interrupted():
    """Resume engine runs that a restart interrupted (once each)."""
    from . import dispatch
    import threading
    resumed = []
    with db() as c:
        rows = c.execute(
            "SELECT r.id, r.used_tokens, r.budget_tokens, "
            "(SELECT COUNT(*) FROM dispatch_steps s WHERE s.run_id=r.id AND s.step='自动续跑') n "
            "FROM dispatch_runs r WHERE r.template='自主执行' AND r.status='interrupted' "
            "AND (r.finished IS NULL OR r.finished <= datetime('now', ?))",
            ("-%d minutes" % RESUME_WAIT_MIN,)).fetchall()
    for r in rows:
        if r["n"] >= MAX_AUTO_RESUMES:
            continue       # gave up: needs a look (the run stays interrupted, visible)
        try:
            with db() as c:
                budget = max(int(r["budget_tokens"] or 0), int(r["used_tokens"] or 0) + AUTO_RESUME_BUDGET_STEP)
                dispatch.resume_dispatch(c, r["id"], budget_tokens=budget)
                dispatch.log_step(c, r["id"], "自动续跑", "第 %d 次自动续跑" % (r["n"] + 1))
            threading.Thread(target=dispatch.run_dispatch, args=(r["id"],), daemon=True).start()
            resumed.append(r["id"])
        except Exception:
            continue
    return resumed


def tick():
    out = {}
    try:
        out["resumed"] = resume_interrupted()
    except Exception as e:
        out["resume_error"] = str(e)
    try:
        out["released"] = process_release_queue()
    except Exception as e:
        out["release_error"] = str(e)
    return out
