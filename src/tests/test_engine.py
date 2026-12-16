"""Execution engine (src/engine.py), offline: Codex and the model gateway are
faked, git/pytest/file checks are real. No tokens are spent."""
import json
import textwrap
from pathlib import Path

import pytest

from src import db, engine, dispatch, deploy, gateway, codex_client

INSTR = "给1号加一个功能：add(a, b) 返回两数之和"


def test_deployable_static_workspace_uses_path_is_file(tmp_path):
    """A static workspace is recognized without the old Path.isfile error."""
    (tmp_path / "index.html").write_text("<h1>ONE-OS</h1>")

    kind, why = engine._deployable(tmp_path)

    assert "AttributeError: 'PosixPath' object has no attribute 'isfile'. Did you mean: 'is_file'?" \
        not in why
    assert (kind, why) == ("static", "")


def test_deployable_workspace_without_entry_point_returns_reason(tmp_path):
    """A workspace without index.html or a Python entry point is safe to inspect."""
    (tmp_path / "report.md").write_text("# report")

    kind, why = engine._deployable(tmp_path)

    assert kind is None
    assert "没有可部署的入口" in why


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
        r = c.execute("SELECT status, error, used_tokens, deliver_url FROM dispatch_runs WHERE id=?", (rid,)).fetchone()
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


def _authorize_dispatch_for_test(run_id):
    with db.db() as c:
        row=c.execute("SELECT project_id FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
        c.execute("UPDATE dispatch_runs SET auto_deploy=1 WHERE id=?", (run_id,))
        dispatch.grant_run_policy(c, row["project_id"], run_id)
        return row["project_id"]


def test_new_site_is_deployed_and_url_returned(env):
    _authorize_dispatch_for_test(env["rid"])
    env["plan"]["target"] = "new"
    seen = {}
    def fake_exec(drid, resume, auth):
        seen["auth"] = auth
        with db.db() as c:
            c.execute("UPDATE deploy_runs SET status='success', evidence_json=? WHERE id=?",
                      (json.dumps({"prod_url": "http://127.0.0.1:18123/"}), drid))
    env["mp"].setattr(deploy, "execute_run", fake_exec)
    env["mp"].setattr(deploy, "free_port", lambda exclude=(): 18123)
    env["mp"].setattr(deploy, "public_url_from_local", lambda u: u.replace("http://127.0.0.1:18123/", "https://example.test/p/"))
    def site(ws):
        (ws / "index.html").write_text("<h1>hi</h1>")
    fake_codex(env, [site])
    engine.run(env["rid"])
    with db.db() as c:
        r = c.execute("SELECT status, deliver_url FROM dispatch_runs WHERE id=?", (env["rid"],)).fetchone()
        t = c.execute("SELECT kind FROM deploy_targets").fetchone()
    assert r["status"] == "done" and r["deliver_url"] == "https://example.test/p/"
    assert t["kind"] == "static" and seen["auth"] == "dispatch:%d" % env["rid"]


def test_new_project_without_entry_is_delivered_as_files(env):
    env["plan"]["target"] = "new"
    def doc(ws):
        (ws / "report.md").write_text("# 报告")
    fake_codex(env, [doc])
    engine.run(env["rid"])
    with db.db() as c:
        r = c.execute("SELECT status, deliver_url, error FROM dispatch_runs WHERE id=?", (env["rid"],)).fetchone()
    assert r["status"] == "done" and r["deliver_url"] == "" and "没有可部署的入口" in r["error"]


@pytest.fixture
def chat(env):
    from src import main

    run_dispatch = dispatch.run_dispatch
    env["mp"].setattr(dispatch, "run_dispatch", lambda rid: None)
    env["mp"].setattr(gateway, "enabled", lambda: False)
    env["plan"]["target"] = "new"

    def send(body, project_id=env["pid"]):
        reply = main.chat_send(project_id, main.ChatSend(body=body))
        assert reply["dispatched"], reply
        return reply["run_id"]

    send.run = run_dispatch
    return send


@pytest.mark.parametrize('approved', [True, False])
def test_chat_revises_the_previous_site_at_its_original_url(env, chat, approved):
    """先完成任务：做一个公司介绍网站并上线；随后用户说：把刚才网站的标题改成壹号科技 AI"""
    from html.parser import HTMLParser
    from urllib.parse import urlsplit

    from src import chat_router, chat_work, evolution, main

    class TitleParser(HTMLParser):
        title = ""
        in_title = False

        def handle_starttag(self, tag, attrs):
            self.in_title = tag == "title"

        def handle_endtag(self, tag):
            if tag == "title":
                self.in_title = False

        def handle_data(self, data):
            if self.in_title:
                self.title += data

    class FileRunner:
        def start(self, name, workdir, command, port, log_path):
            self.stop(name)
            services[name] = (port, Path(workdir))

        def stop(self, name):
            services.pop(name, None)

        remove = stop

        def owns(self, name, workdir, port):
            return services.get(name) == (port, Path(workdir))

    # Exercise the real deploy pipeline with an in-process HTTP boundary.
    services = {}

    def get(url, timeout=10):
        path = urlsplit(url)
        port = int(path.path.split("/")[2]) if path.hostname == "site.test" else path.port
        site = next(workdir for bound_port, workdir in services.values() if bound_port == port)
        return 200, (site / "index.html").read_text(encoding="utf-8")

    def title_at(url):
        parser = TitleParser()
        parser.feed(get(url)[1])
        return parser.title

    mp = env["mp"]
    ports = iter(range(18100, 18110))
    mp.setattr(deploy, "free_port", lambda exclude=(): next(ports))
    mp.setattr(deploy, "port_listening", lambda port: any(p == port for p, _ in services.values()))
    mp.setattr(deploy, "get_runner", FileRunner)
    mp.setattr(deploy, "http_get", get)
    mp.setattr(evolution, "auto_post_deploy", lambda *args: None)
    mp.setenv("ONE_PUBLIC_BASE", "https://site.test")
    create = "做一个公司介绍网站并上线"
    change = "把刚才网站的标题改成壹号科技 AI"
    html = '<html><head><title>公司介绍</title><link href="site.css"></head><body>我们的团队</body></html>'
    css = "body { color: navy; }"
    first = chat(create)
    original_project = _authorize_dispatch_for_test(first)

    def build(ws):
        (ws / "index.html").write_text(html, encoding="utf-8")
        (ws / "site.css").write_text(css, encoding="utf-8")

    def edit_title(ws):
        assert ws != engine.Job(first).ws
        assert (ws / "index.html").read_text(encoding="utf-8") == html
        assert (ws / "site.css").read_text(encoding="utf-8") == css
        (ws / "index.html").write_text(html.replace("公司介绍", "壹号科技 AI"), encoding="utf-8")

    fake_codex(env, [build, edit_title])
    chat.run(first)
    first_run, _ = run_status(first)
    original_url = first_run["deliver_url"]
    assert original_url == "https://site.test/deploy/18100/"
    assert title_at(original_url) == "公司介绍"
    previous = engine.Job(first)

    env["plan"].update(revision_of=first, goal="修改现有网页的标题")
    second = chat(change)
    if approved:
        _authorize_dispatch_for_test(second)
    with db.db() as c:
        c.execute("UPDATE deploy_policies SET scope='project' WHERE project_id=?", (original_project,))
    chat.run(second)
    second_run, _ = run_status(second)
    assert second_run["status"] == "done"
    assert second_run["deliver_url"] == (original_url if approved else "")
    if not approved:
        assert "等待手动授权" in second_run["error"]
    assert title_at(original_url) == ("壹号科技 AI" if approved else "公司介绍")
    assert (previous.ws / "index.html").read_text(encoding="utf-8") == html
    revised = engine.Job(second)
    assert (revised.ws / "site.css").read_text(encoding="utf-8") == css
    assert engine._changed_files(revised.ws, revised.state["baseline_commit"]) == [("M", "index.html")]
    with db.db() as c:
        targets = c.execute("SELECT id, target_path FROM deploy_targets").fetchall()
        deployments = c.execute("SELECT target_id, status, steps_json FROM deploy_runs ORDER BY id").fetchall()
    assert len(targets) == 1
    expected_status = "success" if approved else "awaiting_authorization"
    assert [(d["target_id"], d["status"]) for d in deployments] == [
        (targets[0]["id"], "success"), (targets[0]["id"], expected_status),
    ]
    with db.db() as c:   # the update of a live site uses the same standing authorization as a first deploy
        auth = [r["authorized_by"] for r in c.execute("SELECT authorized_by FROM deploy_runs ORDER BY id")]
    assert auth == ["dispatch:%d" % first, "dispatch:%d" % second if approved else ""]
    steps = deploy.STEPS if approved else []
    assert [step["step"] for step in json.loads(deployments[-1]["steps_json"])] == steps
    original_html = (Path(targets[0]["target_path"]) / "prod" / "index.html").read_text(encoding="utf-8")
    assert original_html == (html.replace("公司介绍", "壹号科技 AI") if approved else html)
    prompt = next(prompt for _, prompt in env["calls"]["ask"] if change in prompt)
    for value in (str(first), create, "成品已完成并上线", original_url):
        assert value in prompt


def test_chat_without_finished_tasks_keeps_original_plan_and_empty_workspace(env, chat):
    """对话中没有任何已结束任务，用户说：帮我写一个待办事项小程序"""
    request = "帮我写一个待办事项小程序"
    chat("先做一个还在执行的网站")
    run_id = chat(request)
    expected = dict(env["plan"], examples=[], size="medium")

    def build(ws):
        assert {p.name for p in ws.iterdir()} == {".git", ".gitignore", ".ignore"}
        (ws / "todo.txt").write_text("todo", encoding="utf-8")

    fake_codex(env, [build])
    chat.run(run_id)
    assert env["calls"]["ask"][0][1] == engine.PLAN_PROMPT.format(instruction=request)
    assert engine.Job(run_id).state["plan"] == expected
    assert run_status(run_id)[0]["status"] == "done"


def test_chat_planning_limits_history_and_keeps_unrelated_workspaces_empty(env, chat):
    history = [chat(body) for body in ("做最早的项目", "做第二个项目", "做可修改的项目", "做仍在执行的项目")]
    with db.db() as c:
        other_chat = c.execute("INSERT INTO projects(name, goal) VALUES ('其他对话', '')").lastrowid
    unrelated = chat("做其他对话的任务", other_chat)
    previous = engine.Job(history[2])
    engine.prepare_workspace(previous, env["plan"])
    (previous.ws / "previous.txt").write_text("old", encoding="utf-8")
    with db.db() as c:
        for run_id in (*history[:3], unrelated):
            c.execute("UPDATE dispatch_runs SET status='done', finished=CURRENT_TIMESTAMP WHERE id=?", (run_id,))
        c.execute("UPDATE tasks SET result=NULL WHERE id=?", (previous.tid,))
        c.execute("UPDATE dispatch_runs SET deliver_url=NULL, error=NULL WHERE id=?", (previous.run_id,))
        c.execute("UPDATE dispatch_runs SET instruction='' WHERE id=?", (previous.run_id,))
        c.execute("UPDATE chat_jobs SET user_body='' WHERE run_id=?", (previous.run_id,))
        c.execute("INSERT INTO chat_jobs(project_id, user_body, status) VALUES (?, '', 'delivered')", (env["pid"],))
    run_id = chat("做一个全新的项目")
    env["plan"]["revision_of"] = None

    def build(ws):
        assert {p.name for p in ws.iterdir()} == {".git", ".gitignore", ".ignore"}
        (ws / "new.txt").write_text("new", encoding="utf-8")

    fake_codex(env, [build])
    chat.run(run_id)
    prompt = env["calls"]["ask"][0][1]
    start = prompt.index("[", prompt.index("同一对话最近已结束的任务"))
    items, _ = json.JSONDecoder().raw_decode(prompt[start:])
    assert [item["run_id"] for item in items] == [None, previous.run_id, history[1]]
    assert items[0] == {"run_id": None, "goal": "", "result": "", "url": ""}
    assert items[1] == {"run_id": previous.run_id, "goal": "", "result": "", "url": ""}
    assert items[2]["goal"] == "做第二个项目"
    assert run_status(run_id)[0]["status"] == "done"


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


def test_follow_up_still_sees_an_older_live_site_after_other_tasks(env, chat):
    site, *others = [chat(b) for b in ("做一个公司网站", "做第二个项目", "做第三个项目", "做第四个项目", "做第五个项目")]
    with db.db() as c:
        c.execute("UPDATE dispatch_runs SET status='done', deliver_url='https://x.test/deploy/1/', "
                  "finished=datetime('now','-50 minutes') WHERE id=?", (site,))
        for i, rid in enumerate(others):
            c.execute("UPDATE dispatch_runs SET status='done', finished=datetime('now', ?) WHERE id=?", ("-%d minutes" % (40 - i * 5), rid))
    from src import chat_work
    follow = chat("把刚才那个网站的标题改一下")
    ids = [t["run_id"] for t in chat_work.recent_tasks(follow)]
    assert site in ids                       # older than the last 3 tasks, but it is a live site
    assert ids[:3] == [others[3], others[2], others[1]]   # recency order preserved for the rest


def test_prompts_keep_deploy_outcomes_out_of_acceptance_and_review():
    assert "不要写“线上地址已更新”" in engine.PLAN_PROMPT
    assert "不要因为“网站还没上线”" in engine.REVIEW_PROMPT


def test_unchecked_new_site_waits_before_worker_and_reuses_hold(env, chat):
    from src import chat_router, main
    run=chat("做一个离线测试的公司页")
    env['plan']['target']='new'
    env['mp'].setattr(deploy,'free_port',lambda exclude=():18155)
    env['mp'].setattr(deploy,'execute_run',lambda *args:pytest.fail("no staging or publish before approval"))
    fake_codex(env,[lambda ws:(ws/'index.html').write_text("<title>synthetic</title>")])
    chat.run(run)
    with db.db() as c:
        job=c.execute('SELECT * FROM chat_jobs WHERE run_id=?',(run,)).fetchone()
        assert job['revision_deploy_run_id']
        dr=c.execute('SELECT * FROM deploy_runs WHERE id=?',(job['revision_deploy_run_id'],)).fetchone()
        assert (dr['step_index'],dr['status'],dr['authorized_by'])==(0,'awaiting_authorization','')
        assert chat_router.check_deliveries(c)==1
        assert chat_router.check_deliveries(c)==0
        body=c.execute("SELECT body FROM messages WHERE project_id=? ORDER BY id DESC LIMIT 1",(job['project_id'],)).fetchone()[0]
        assert '手动授权' in body
    assert main.dispatch_run(run)['run']['site_status']=='awaiting_authorization'
    assert engine.deploy_new(engine.Job(run),env['plan'])[0]==''
    with db.db() as c:
        assert c.execute('SELECT COUNT(*) FROM deploy_runs').fetchone()[0]==1
        c.execute("UPDATE deploy_runs SET status='success',evidence_json=? WHERE id=?",
                  (json.dumps({'prod_url':'http://127.0.0.1:18155/'}),dr['id']))
    # The dispatch view itself can find the deployment before the chat loop runs.
    assert main.dispatch_run(run)['run']['deliver_url']
    assert main.dispatch_run(run)['run']['error']==''
    with db.db() as c:
        assert chat_router.check_deliveries(c)==1
        assert chat_router.check_deliveries(c)==0
        assert c.execute('SELECT status FROM chat_jobs WHERE run_id=?',(run,)).fetchone()[0]=='delivered'


def test_test_project_delivers_site_as_file_without_deploy_target(env):
    env['plan']['target']='new'
    with db.db() as c:
        c.execute("UPDATE projects SET kind='test' WHERE id=?",(env['pid'],))
    _authorize_dispatch_for_test(env['rid'])
    fake_codex(env,[lambda ws:(ws/'index.html').write_text("<title>synthetic</title>")])
    env['mp'].setattr(deploy,'execute_run',lambda *args:pytest.fail("test project must not deploy"))
    engine.run(env['rid'])
    with db.db() as c:
        assert c.execute('SELECT COUNT(*) FROM deploy_targets').fetchone()[0]==0
        assert c.execute('SELECT COUNT(*) FROM deploy_runs').fetchone()[0]==0
        assert c.execute("SELECT name FROM assets WHERE project_id=?",(env['pid'],)).fetchone()[0].endswith('.zip')
