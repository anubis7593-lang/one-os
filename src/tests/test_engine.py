"""Execution engine (src/engine.py), offline: Codex and the model gateway are
faked, git/pytest/file checks are real. No tokens are spent."""
import json
import textwrap
from pathlib import Path

import pytest

from src import db, engine, dispatch, deploy, gateway, codex_client

INSTR = "给1号加一个功能：add(a, b) 返回两数之和"


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB", tmp_path / "one.db")
    db.init()
    (tmp_path / "one-budget.json").write_text(json.dumps({"budget": 10_000_000, "used": 0}))
    # a tiny fake ONE-OS source tree
    root = tmp_path / "oneos"
    (root / "src" / "tests").mkdir(parents=True)
    (root / "src" / "__init__.py").write_text("")
    (root / "src" / "tests" / "__init__.py").write_text("")
    (root / "src" / "calc.py").write_text("def add(a, b):\n    raise NotImplementedError\n")
    (root / "src" / "tests" / "test_old.py").write_text("def test_old():\n    assert 1 == 1\n")
    (root / "fused").mkdir()
    (root / "fused" / "room4_enforce.py").write_text("BUDGET = 1\n")
    monkeypatch.setenv("ONE_OS_ROOT", str(root))
    droot = tmp_path / "deploys"
    droot.mkdir()
    monkeypatch.setattr(deploy, "DEPLOY_ROOT", droot)
    monkeypatch.setattr(engine, "PYTHON", __import__("sys").executable)

    calls = {"ask": [], "codex": []}
    plan = {"target": "self", "title": "加法", "goal": "实现 src/calc.py 的 add",
            "acceptance": ["add(1,2)==3"], "notes": ""}
    review_verdicts = []

    def fake_ask(prompt, model=None, project_id=None, role="maker", max_tokens=1024, timeout_s=None):
        calls["ask"].append((model, prompt))
        if "总规划" in prompt:
            return "```json\n%s\n```" % json.dumps(plan, ensure_ascii=False), 100
        v = review_verdicts.pop(0) if review_verdicts else {"verdict": "pass", "problems": []}
        return json.dumps(v, ensure_ascii=False), 50

    monkeypatch.setattr(gateway, "ask", fake_ask)
    with db.db() as c:
        rid, pid, tpl = dispatch.create_dispatch(c, INSTR, template="自主执行", budget_tokens=200000)
    assert tpl == "自主执行"
    return {"rid": rid, "pid": pid, "root": root, "calls": calls, "plan": plan,
            "review": review_verdicts, "droot": droot, "mp": monkeypatch}


def fake_codex(env, actions):
    """actions: list of callables(ws) applied one per Codex round."""
    seq = list(actions)

    def run_with_budget(project_id, prompt, workdir, **kw):
        env["calls"]["codex"].append({"prompt": prompt, "resume": kw.get("resume_id")})
        act = seq.pop(0)
        act(Path(workdir))
        return {"text": "done", "tool_calls": [], "changed_files": [], "elapsed_s": 1,
                "thread_id": "11111111-2222-3333-4444-555555555555"}, 1000

    env["mp"].setattr(codex_client, "run_with_budget", run_with_budget)


def impl(ws):
    (ws / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n")


def add_test(ws):
    (ws / "src" / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")


def wrong_test(ws):
    (ws / "src" / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 4\n")


def run_status(rid):
    with db.db() as c:
        r = c.execute("SELECT status, error, used_tokens FROM dispatch_runs WHERE id=?", (rid,)).fetchone()
        steps = [dict(s) for s in c.execute("SELECT step, detail, status FROM dispatch_steps WHERE run_id=? ORDER BY id", (rid,))]
    return r, steps


def test_happy_path_delivers_candidate_patch(env):
    fake_codex(env, [lambda ws: (impl(ws), add_test(ws))])
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "done", steps
    task_dir = next(env["droot"].glob("*/task-*"))
    patch = (task_dir / "candidate.patch").read_text()
    assert "return a + b" in patch and "test_calc.py" in patch
    assert r["used_tokens"] == 100 + 1000 + 50
    assert len(env["calls"]["codex"]) == 1


def test_code_without_tests_is_sent_back_then_passes(env):
    fake_codex(env, [impl, add_test])
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "done"
    codex = env["calls"]["codex"]
    assert len(codex) == 2
    assert "没有新增或修改任何 src/tests/" in codex[1]["prompt"]
    # each round is a fresh Codex session that is told what is already in the workspace
    assert codex[1]["resume"] is None
    assert "src/calc.py" in codex[1]["prompt"] and "第 2 轮" in codex[1]["prompt"]


def test_failing_test_is_detected_by_program_not_trusted(env):
    fake_codex(env, [lambda ws: (impl(ws), wrong_test(ws)),
                     add_test])
    engine.run(env["rid"])
    r, _ = run_status(env["rid"])
    assert r["status"] == "done"
    assert "test_calc.py::test_add" in env["calls"]["codex"][1]["prompt"]


def test_locked_file_change_is_refused(env):
    def touch_lock(ws):
        impl(ws); add_test(ws)
        (ws / "fused" / "room4_enforce.py").write_text("BUDGET = 999\n")
    def undo_lock(ws):
        (ws / "fused" / "room4_enforce.py").write_text("BUDGET = 1\n")
    fake_codex(env, [touch_lock, undo_lock])
    engine.run(env["rid"])
    r, _ = run_status(env["rid"])
    assert r["status"] == "done"
    assert "受保护文件 fused/room4_enforce.py" in env["calls"]["codex"][1]["prompt"]


def test_review_fail_goes_back_to_codex(env):
    env["review"].append({"verdict": "fail", "problems": ["add 没处理字符串"]})
    fake_codex(env, [lambda ws: (impl(ws), add_test(ws)), lambda ws: None])
    engine.run(env["rid"])
    r, _ = run_status(env["rid"])
    assert r["status"] == "done"
    assert "add 没处理字符串" in env["calls"]["codex"][1]["prompt"]


def test_gives_up_after_max_rounds(env):
    env["mp"].setattr(engine, "MAX_ROUNDS", 2)
    fake_codex(env, [lambda ws: None, lambda ws: None])
    engine.run(env["rid"])
    r, _ = run_status(env["rid"])
    assert r["status"] == "failed" and "已做 2 轮仍未通过" in r["error"]


def test_cancel_stops_before_next_round(env):
    def impl_then_cancel(ws):
        impl(ws)
        with db.db() as c:
            c.execute("UPDATE dispatch_runs SET status='cancelled' WHERE id=?", (env["rid"],))
    fake_codex(env, [impl_then_cancel])
    engine.run(env["rid"])
    r, _ = run_status(env["rid"])
    assert r["status"] == "cancelled"
    assert len(env["calls"]["codex"]) == 1


def test_resume_continues_from_checkpoint(env):
    env["mp"].setattr(engine, "MAX_ROUNDS", 1)
    fake_codex(env, [impl])
    engine.run(env["rid"])
    r, _ = run_status(env["rid"])
    assert r["status"] == "failed"
    # resume the same run: plan and workspace are reused, round counter continues
    with db.db() as c:
        dispatch.resume_dispatch(c, env["rid"], budget_tokens=300000)
    env["mp"].setattr(engine, "MAX_ROUNDS", 3)
    fake_codex(env, [add_test])
    engine.run(env["rid"])
    r, _ = run_status(env["rid"])
    assert r["status"] == "done"
    plan_calls = [a for a in env["calls"]["ask"] if "总规划" in a[1]]
    assert len(plan_calls) == 1
    assert "没有新增或修改任何 src/tests/" in env["calls"]["codex"][-1]["prompt"]


def test_new_project_static_site_checks_local_refs(env):
    env["plan"]["target"] = "new"
    def site(ws):
        (ws / "index.html").write_text('<link href="style.css"><script src="app.js"></script>')
        (ws / "style.css").write_text("body{}")
    def add_js(ws):
        (ws / "app.js").write_text("console.log(1)")
    fake_codex(env, [site, add_js])
    engine.run(env["rid"])
    r, _ = run_status(env["rid"])
    assert r["status"] == "done"
    assert "app.js" in env["calls"]["codex"][1]["prompt"]


def test_unparseable_plan_fails_cleanly(env):
    env["mp"].setattr(gateway, "ask", lambda *a, **k: ("我不知道", 10))
    engine.run(env["rid"])
    r, _ = run_status(env["rid"])
    assert r["status"] == "failed" and "规划" in r["error"]


def test_extract_json_variants():
    assert engine._extract_json('x {"a": {"b": 1}} y') == {"a": {"b": 1}}
    assert engine._extract_json('```json\n{"verdict":"pass"}\n```') == {"verdict": "pass"}
    assert engine._extract_json("no json") is None


def test_lock_check_ignores_untracked_scratch_copies(env):
    def scratch_and_impl(ws):
        impl(ws); add_test(ws)
        # scratch copy of a locked file under a git-ignored dir must not trip the lock check
        (ws / ".deploys" / "scratch" / "fused").mkdir(parents=True)
        (ws / ".deploys" / "scratch" / "fused" / "room4_enforce.py").write_text("BUDGET = 999\n")
    fake_codex(env, [scratch_and_impl])
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "done", steps




def test_self_job_must_change_src(env):
    def scratch_only(ws):
        (ws / "notes.md").write_text("plan")
    fake_codex(env, [scratch_only, lambda ws: (impl(ws), add_test(ws))])
    engine.run(env["rid"])
    r, _ = run_status(env["rid"])
    assert r["status"] == "done"
    assert "没有修改 src/ 下的任何文件" in env["calls"]["codex"][1]["prompt"]


def test_budget_auto_extends_and_job_finishes(env):
    # first cap 200k; Codex round costs 250k -> engine raises the cap instead of stopping
    with db.db() as c:
        c.execute("UPDATE dispatch_runs SET budget_tokens=200000 WHERE id=?", (env["rid"],))
    seq = [impl, add_test]
    def rwb(project_id, prompt, workdir, **kw):
        env["calls"]["codex"].append({"prompt": prompt, "resume": kw.get("resume_id")})
        seq.pop(0)(Path(workdir))
        return {"text": "done", "tool_calls": [], "changed_files": [], "elapsed_s": 1, "thread_id": None}, 250000
    env["mp"].setattr(codex_client, "run_with_budget", rwb)
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "done", steps
    ext = [s for s in steps if s["step"] == "预算自动追加"]
    assert ext, steps
    with db.db() as c:
        b = c.execute("SELECT budget_tokens FROM dispatch_runs WHERE id=?", (env["rid"],)).fetchone()[0]
    assert 200000 < b <= 800000


def test_budget_extension_capped_and_respects_global_reserve(env, tmp_path):
    with db.db() as c:
        c.execute("UPDATE dispatch_runs SET budget_tokens=200000 WHERE id=?", (env["rid"],))
    # global budget nearly gone: only 600k left, reserve 500k -> at most +100k
    (Path(db.DB).parent / "one-budget.json").write_text(json.dumps({"budget": 10_000_000, "used": 9_400_000}))
    def rwb(project_id, prompt, workdir, **kw):
        return {"text": "", "tool_calls": [], "changed_files": [], "elapsed_s": 1, "thread_id": None}, 400000
    env["mp"].setattr(codex_client, "run_with_budget", rwb)
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "stopped_budget"
    assert "不能再追加" in r["error"]


def test_new_site_is_deployed_and_url_returned(env):
    env["plan"]["target"] = "new"
    seen = {}
    def fake_exec(drid, resume, auth):
        seen["auth"] = auth
        with db.db() as c:
            c.execute("UPDATE deploy_runs SET status='success', evidence_json=? WHERE id=?",
                      (json.dumps({"prod_url": "http://127.0.0.1:18123/"}), drid))
    env["mp"].setattr(deploy, "execute_run", fake_exec)
    env["mp"].setattr(deploy, "public_url_from_local", lambda u: u.replace("http://127.0.0.1:18123/", "https://example.test/p/"))
    def site(ws):
        (ws / "index.html").write_text("<h1>hi</h1>")
    fake_codex(env, [site])
    engine.run(env["rid"])
    with db.db() as c:
        r = c.execute("SELECT status, deliver_url FROM dispatch_runs WHERE id=?", (env["rid"],)).fetchone()
        t = c.execute("SELECT kind FROM deploy_targets").fetchone()
    assert r["status"] == "done" and r["deliver_url"] == "https://example.test/p/"
    assert t["kind"] == "static" and seen["auth"].startswith("engine:")


def test_new_project_without_entry_is_delivered_as_files(env):
    env["plan"]["target"] = "new"
    def doc(ws):
        (ws / "report.md").write_text("# 报告")
    fake_codex(env, [doc])
    engine.run(env["rid"])
    with db.db() as c:
        r = c.execute("SELECT status, deliver_url, error FROM dispatch_runs WHERE id=?", (env["rid"],)).fetchone()
    assert r["status"] == "done" and r["deliver_url"] == "" and "没有可部署的入口" in r["error"]


def test_examples_must_become_tests(env):
    env["plan"]["examples"] = [{"input": "add(2, 5)", "expected": "7"}]
    def tests_without_example(ws):
        impl(ws); add_test(ws)          # tests add(1, 2) only
    def add_example(ws):
        (ws / "src" / "tests" / "test_calc.py").write_text(
            "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n\ndef test_example():\n    assert add(2,5) == 7\n")
    fake_codex(env, [tests_without_example, add_example])
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "done", steps
    p0 = env["calls"]["codex"][0]["prompt"]
    assert "add(2, 5)" in p0 and "必须写成一个测试用例" in p0
    assert "没有写成测试用例" in env["calls"]["codex"][1]["prompt"]


def test_small_task_starts_on_cheap_model_and_escalates_on_repeat(env):
    env["plan"]["size"] = "small"
    models = []
    from src import codex_client
    seq = [impl, impl, add_test]
    def rwb(project_id, prompt, workdir, **kw):
        models.append(kw.get("model"))
        env["calls"]["codex"].append({"prompt": prompt})
        seq.pop(0)(Path(workdir))
        return {"text": "", "tool_calls": [], "changed_files": [], "elapsed_s": 1, "thread_id": None}, 100
    env["mp"].setattr(codex_client, "run_with_budget", rwb)
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "done", steps
    assert models[0] == "openai/gpt-5.6-luna" and models[1] == "openai/gpt-5.6-luna"
    assert models[2] == "openai/gpt-6.2-sol"           # same problem twice -> stronger model
    from src import lessons
    with db.db() as c:
        job = c.execute("SELECT * FROM engine_jobs WHERE run_id=?", (env["rid"],)).fetchone()
    assert job["status"] == "done" and job["size"] == "small" and job["rounds"] == 3
    assert lessons.estimate("self", "small")[1] == 1


def test_self_workspace_has_agents_map_outside_the_diff(env):
    fake_codex(env, [lambda ws: (impl(ws), add_test(ws))])
    engine.run(env["rid"])
    task_dir = next(env["droot"].glob("*/task-*"))
    assert (task_dir / "ws" / "AGENTS.md").is_file()
    assert "AGENTS.md" not in (task_dir / "candidate.patch").read_text()


def test_differently_worded_review_fails_still_escalate(env):
    env["plan"]["size"] = "small"
    env["review"].extend([{"verdict": "fail", "problems": ["排序用了 Big5 字节序"]},
                          {"verdict": "fail", "problems": ["并列时没有按 Unicode 码点排序"]}])
    models = []
    from src import codex_client
    def rwb(project_id, prompt, workdir, **kw):
        models.append(kw.get("model"))
        if len(models) == 1:
            impl(Path(workdir)); add_test(Path(workdir))
        return {"text": "", "tool_calls": [], "changed_files": [], "elapsed_s": 1, "thread_id": None}, 100
    env["mp"].setattr(codex_client, "run_with_budget", rwb)
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "done", steps
    assert models[:2] == ["openai/gpt-5.6-luna"] * 2 and models[2] == "openai/gpt-6.2-sol"
    assert any(s["step"] == "换方法" for s in steps)


def test_cancel_during_codex_is_a_normal_stop_not_a_failure(env):
    from src import codex_client
    def rwb(project_id, prompt, workdir, **kw):
        raise codex_client.CodexCancelled("Codex 执行已取消（进程组已终止）")
    env["mp"].setattr(codex_client, "run_with_budget", rwb)
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] != "failed"
    names = [s["step"] for s in steps]
    assert "停止" in names and "失败" not in names


def test_round_limit_cut_is_noted_and_checked_not_failed(env):
    from src import codex_client
    calls = []
    def rwb(project_id, prompt, workdir, **kw):
        calls.append(kw.get("token_limit"))
        if len(calls) == 1:
            impl(Path(workdir))                       # partial: code but no test yet
            return {"text": "", "tool_calls": [], "changed_files": [], "elapsed_s": 1, "thread_id": None,
                    "token_limit_hit": True, "usage": {"total_tokens": 2100000}}, 2100000
        add_test(Path(workdir))
        return {"text": "", "tool_calls": [], "changed_files": [], "elapsed_s": 1, "thread_id": None}, 100
    env["mp"].setattr(codex_client, "run_with_budget", rwb)
    with db.db() as c:
        c.execute("UPDATE dispatch_runs SET budget_tokens=1500000 WHERE id=?", (env["rid"],))
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "done", steps
    assert calls[0] and calls[0] >= 300000 and calls[0] <= 2000000
    assert any("用量到本轮上限已中止" in s["detail"] for s in steps if s["step"].startswith("Codex"))


def test_job_is_never_stopped_between_passing_checks_and_review(env):
    # first cap tiny and rounds/hard cap exhausted -> review must still run
    env["mp"].setattr(engine, "EXTEND_MAX_FACTOR", 1)
    env["mp"].setattr(engine, "MAX_ROUNDS", 1)
    from src import codex_client
    def rwb(project_id, prompt, workdir, **kw):
        impl(Path(workdir)); add_test(Path(workdir))
        return {"text": "", "tool_calls": [], "changed_files": [], "elapsed_s": 1, "thread_id": None}, 900000
    env["mp"].setattr(codex_client, "run_with_budget", rwb)
    with db.db() as c:
        c.execute("UPDATE dispatch_runs SET budget_tokens=200000 WHERE id=?", (env["rid"],))
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "done", steps
    assert any("只差复核" in s["detail"] for s in steps if s["step"] == "预算自动追加")


def test_resume_from_verified_checkpoint_goes_straight_to_review(env):
    # checks pass, then every reviewer model is down -> job pauses (interrupted);
    # on resume it must NOT pay for another Codex round, only re-check and review.
    from src import gateway
    plan = env["plan"]
    state = {"down": True}
    def ask(prompt, model=None, **kw):
        if "总规划" in prompt:
            return json.dumps(plan, ensure_ascii=False), 10
        return ("", 10) if state["down"] else ('{"verdict":"pass","problems":[]}', 10)
    env["mp"].setattr(gateway, "ask", ask)
    fake_codex(env, [lambda ws: (impl(ws), add_test(ws))])
    engine.run(env["rid"])
    r, _ = run_status(env["rid"])
    assert r["status"] == "interrupted"
    state["down"] = False
    with db.db() as c:
        dispatch.resume_dispatch(c, env["rid"], budget_tokens=2_000_000)
    fake_codex(env, [])           # any Codex call would fail the test (empty action list)
    engine.run(env["rid"])
    r, steps = run_status(env["rid"])
    assert r["status"] == "done", steps
    assert len(env["calls"]["codex"]) == 1
