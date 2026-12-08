"""Autonomy: self-repair trigger, release queue, auto-resume (offline)."""
import json
import threading
from pathlib import Path

import pytest

from src import db, engine, autonomy, dispatch, release
from src.tests.test_engine import env, fake_codex, impl, add_test, run_status  # noqa: F401


def _no_threads(monkeypatch):
    started = []
    class T:
        def __init__(self, target=None, args=(), daemon=None):
            self.target, self.args = target, args
        def start(self):
            started.append(self.args)
    monkeypatch.setattr(threading, "Thread", T)
    return started


def test_engine_bug_starts_one_self_repair_job(env, monkeypatch):
    started = _no_threads(monkeypatch)
    def boom(ws):
        raise KeyError("baseline_commit")     # a defect in ONE-OS code, not a hard task
    fake_codex(env, [boom])
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "failed"
    assert any(s["step"] == "自修复" for s in steps)
    with db.db() as c:
        reps = c.execute("SELECT id, instruction FROM dispatch_runs WHERE instruction LIKE '%[自修复]%'").fetchall()
    assert len(reps) == 1 and "KeyError" in reps[0]["instruction"]
    assert started and started[0] == (reps[0]["id"],)


def test_same_bug_not_repaired_twice_and_hard_tasks_never(env, monkeypatch):
    _no_threads(monkeypatch)
    try:
        raise KeyError("x")
    except KeyError as e:
        import traceback
        tb = traceback.format_exc()
        a = autonomy.on_engine_failure(1, "task", e, tb)
        b = autonomy.on_engine_failure(2, "task", e, tb)
    assert a and b is None
    assert autonomy.on_engine_failure(3, "task", engine.EngineError("已做 4 轮仍未通过"), "") is None
    assert autonomy.on_engine_failure(4, "[自修复] x", ValueError("y"), "") is None


def test_self_delivery_is_queued_and_released_when_idle(env, monkeypatch):
    monkeypatch.setattr(autonomy, "AUTO_RELEASE", True)
    fake_codex(env, [lambda ws: (impl(ws), add_test(ws))])
    engine.run(env["rid"])
    q = autonomy._load_queue()
    assert len(q) == 1 and q[0]["status"] == "queued" and q[0]["patch"].endswith("candidate.patch")
    calls = []
    def fake_release(patch, wait=True):
        calls.append(patch)
        if len(calls) == 1:
            raise release.ReleaseError("有进行中的派单 [7]，现在重启会中断它们；等它们结束再发布")
        return {"unit": "u", "backup": "b", "tests": "t", "workdir": "w"}
    monkeypatch.setattr(release, "release", fake_release)
    assert autonomy.process_release_queue() is None          # busy -> stays queued
    assert autonomy._load_queue()[0]["status"] == "queued"
    item = autonomy.process_release_queue()
    assert item and autonomy._load_queue()[0]["status"] == "launched"


def test_refused_candidate_is_not_retried(env, monkeypatch):
    autonomy.queue_release(5, "/x/candidate.patch")
    monkeypatch.setattr(release, "release", lambda *a, **k: (_ for _ in ()).throw(
        release.ReleaseError("补丁无法应用到当前线上代码")))
    autonomy.process_release_queue()
    q = autonomy._load_queue()
    assert q[0]["status"] == "refused" and "无法应用" in q[0]["reason"]
    assert autonomy.process_release_queue() is None


def test_interrupted_engine_run_is_resumed(env, monkeypatch):
    started = _no_threads(monkeypatch)
    with db.db() as c:
        c.execute("UPDATE dispatch_runs SET status='interrupted', used_tokens=150000, "
                  "finished=datetime('now','-1 minutes') WHERE id=?", (env["rid"],))
    assert autonomy.resume_interrupted() == []          # too recent: wait (backoff)
    with db.db() as c:
        c.execute("UPDATE dispatch_runs SET finished=datetime('now','-11 minutes') WHERE id=?", (env["rid"],))
    assert autonomy.resume_interrupted() == [env["rid"]]
    with db.db() as c:
        st = c.execute("SELECT status, budget_tokens FROM dispatch_runs WHERE id=?", (env["rid"],)).fetchone()
    assert st["status"] == "running" and st["budget_tokens"] >= 1150000
    assert started == [(env["rid"],)]


def test_auto_resume_gives_up_after_limit(env, monkeypatch):
    _no_threads(monkeypatch)
    with db.db() as c:
        for _ in range(autonomy.MAX_AUTO_RESUMES):
            dispatch.log_step(c, env["rid"], "自动续跑", "x")
        c.execute("UPDATE dispatch_runs SET status='interrupted', finished=datetime('now','-1 hours') WHERE id=?", (env["rid"],))
    assert autonomy.resume_interrupted() == []


def test_reviewer_fallback_and_pause_when_all_models_fail(env):
    from src import gateway
    calls = []
    plan = env["plan"]
    def ask(prompt, model=None, **kw):
        calls.append(model)
        if "总规划" in prompt:
            return json.dumps(plan, ensure_ascii=False), 10
        if model == engine.REVIEWER_MODELS[0]:
            raise gateway.GatewayError("模型未返回有效文本")
        return '{"verdict":"pass","problems":[]}', 10
    env["mp"].setattr(gateway, "ask", ask)
    fake_codex(env, [lambda ws: (impl(ws), add_test(ws))])
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "done"
    assert engine.REVIEWER_MODELS[1] in calls


def test_all_models_down_pauses_job_for_auto_resume(env):
    from src import gateway
    plan = env["plan"]
    def ask(prompt, model=None, **kw):
        if "总规划" in prompt:
            return json.dumps(plan, ensure_ascii=False), 10
        return "", 10
    env["mp"].setattr(gateway, "ask", ask)
    fake_codex(env, [lambda ws: (impl(ws), add_test(ws))])
    engine.run(env["rid"])
    r, _ = run_status(env["rid"])
    assert r["status"] == "interrupted" and "稍后自动续跑" in r["error"]


# ---- release watchdog: a broken release is rolled back by the system itself ----
import http.server, subprocess, tarfile, time as _time, sys as _sys
from src import lessons


def _live_with_release(tmp_path, monkeypatch, bugs, done=0):
    root = tmp_path / "live"
    (root / "src").mkdir(parents=True); (root / "data").mkdir()
    (root / "src" / "engine.py").write_text("OLD = 1\n")
    tar_path = tmp_path / "backup.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        tf.add(root / "src" / "engine.py", arcname="src/engine.py")
    (root / "src" / "engine.py").write_text("BROKEN = 1\n")          # what the bad release installed
    (root / "src" / "newfile.py").write_text("X = 1\n")              # a file the release added
    at = _time.strftime("%Y%m%d-%H%M%S", _time.gmtime(_time.time() - 600))
    rec = {"at": at, "patch": "p", "backup": str(tar_path), "unit": "u", "tests": "t", "workdir": str(tmp_path / "rel"),
           "files": [["M", "src/engine.py"], ["A", "src/newfile.py"]]}
    (root / "data" / "releases.jsonl").write_text(json.dumps(rec) + "\n")
    monkeypatch.setenv("ONE_OS_ROOT", str(root))
    monkeypatch.setenv("ONE_OS_RESTART_CMD", "true")
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers()
        def log_message(self, *a): pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    import threading as th; th.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("ONE_OS_HEALTH_URL", "http://127.0.0.1:%d/" % srv.server_port)
    for i in range(bugs):
        lessons.record_bug(100 + i, "NameError@engine.py:verify")
    if done:
        with db.db() as c:
            c.execute("INSERT INTO projects(name,goal) VALUES ('p','g')")
            c.execute("INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,finished) "
                      "VALUES (1,'x','自主执行','done',1000,CURRENT_TIMESTAMP)")
    return root, rec


def _run_rollback_inline(monkeypatch):
    # run the helper directly instead of via systemd-run
    orig = engine._sh
    def fake_sh(cmd, cwd, timeout=120, env=None):
        if cmd and cmd[0] == "systemd-run":
            subprocess.run(["/bin/bash", cmd[-1]], timeout=60)
            return 0, ""
        return orig(cmd, cwd, timeout, env)
    monkeypatch.setattr(engine, "_sh", fake_sh)


def test_watchdog_rolls_back_after_two_bug_runs_and_no_success(env, tmp_path, monkeypatch):
    root, rec = _live_with_release(tmp_path, monkeypatch, bugs=2)
    _run_rollback_inline(monkeypatch)
    out = autonomy.check_release_health()
    assert out and out["status"] == "auto_rollback" and out["result"]["status"] == "rolled_back"
    assert (root / "src" / "engine.py").read_text() == "OLD = 1\n"
    assert not (root / "src" / "newfile.py").exists()
    assert autonomy.check_release_health() is None            # once only


def test_watchdog_leaves_a_release_alone_when_runs_still_succeed_or_bugs_are_few(env, tmp_path, monkeypatch):
    root, rec = _live_with_release(tmp_path, monkeypatch, bugs=1)
    assert autonomy.check_release_health() is None
    lessons.record_bug(555, "KeyError@x")                       # now 2 failing runs ...
    with db.db() as c:                                          # ... but a run succeeded after the release
        c.execute("INSERT INTO projects(name,goal) VALUES ('p','g')")
        c.execute("INSERT INTO dispatch_runs(project_id,instruction,template,status,budget_tokens,finished) "
                  "VALUES (1,'x','自主执行','done',1000,CURRENT_TIMESTAMP)")
    assert autonomy.check_release_health() is None
    assert (root / "src" / "engine.py").read_text() == "BROKEN = 1\n"


def test_engine_bug_is_recorded_for_the_watchdog(env, monkeypatch):
    _no_threads(monkeypatch)
    fake_codex(env, [lambda ws: (_ for _ in ()).throw(KeyError("baseline_commit"))])
    engine.run(env["rid"])
    n, sigs = lessons.bugs_since("2000-01-01 00:00:00")
    assert n == 1 and sigs[0].startswith("KeyError@")


def test_exception_escaping_the_wrapper_fails_the_run_instead_of_leaving_it_running(env, monkeypatch):
    _no_threads(monkeypatch)
    from src import chat_work
    def boom(run_id):
        raise KeyError("prior.revision_deploy_run_id")      # e.g. a DB column the instance lacks
    monkeypatch.setattr(chat_work, "run", boom)
    dispatch.run_dispatch(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "failed" and "KeyError" in r["error"]
    assert any(s["step"] == "失败" for s in steps)
    with db.db() as c:
        assert c.execute("SELECT COUNT(*) FROM dispatch_runs WHERE instruction LIKE '%[自修复]%'").fetchone()[0] == 1


def test_failed_repair_can_be_retried_after_cooloff_but_not_forever(env, monkeypatch):
    _no_threads(monkeypatch)
    try:
        raise KeyError("x")
    except KeyError as e:
        import traceback
        tb = traceback.format_exc()
        first = autonomy.on_engine_failure(1, "task", e, tb)
        assert first
        assert autonomy.on_engine_failure(2, "task", e, tb) is None            # running -> suppressed
        with db.db() as c:
            c.execute("UPDATE dispatch_runs SET status='stopped_budget', created=datetime('now','-5 minutes') WHERE id=?", (first,))
        assert autonomy.on_engine_failure(3, "task", e, tb) is None            # failed but too recent -> cool-off
        with db.db() as c:
            c.execute("UPDATE dispatch_runs SET created=datetime('now','-60 minutes') WHERE id=?", (first,))
        second = autonomy.on_engine_failure(4, "task", e, tb)
        assert second and second != first                                       # retry allowed
        with db.db() as c:
            c.execute("UPDATE dispatch_runs SET status='failed', created=datetime('now','-60 minutes') WHERE id=?", (second,))
        assert autonomy.on_engine_failure(5, "task", e, tb) is None            # MAX_REPAIR_TRIES reached


def test_successful_repair_suppresses_further_repairs(env, monkeypatch):
    _no_threads(monkeypatch)
    try:
        raise KeyError("y")
    except KeyError as e:
        import traceback
        tb = traceback.format_exc()
        first = autonomy.on_engine_failure(1, "task", e, tb)
        with db.db() as c:
            c.execute("UPDATE dispatch_runs SET status='done', created=datetime('now','-90 minutes') WHERE id=?", (first,))
        assert autonomy.on_engine_failure(2, "task", e, tb) is None
