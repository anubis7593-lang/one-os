"""Real ASGI, worker thread, engine, Git workspace and ZIP; no external inference."""
import asyncio
import io
import threading
import zipfile
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from src import autonomy, db, deploy, dispatch, engine, gateway, main
from src.tests.test_engine import env, fake_codex, impl, add_test  # noqa: F401


@pytest.mark.parametrize("case", ["ok", "bad-plan", "reject", "cancel-review", "estop-review",
                                   "cancel-zip", "estop-zip", "cancel-handoff", "estop-handoff",
                                   "cancel-self", "estop-self", "cancel-waiting", "estop-waiting"])
def test_dispatch_asgi_to_evidence(env, tmp_path, monkeypatch, case):
    monkeypatch.setenv("ONE_TOKEN", "synthetic-dispatch")
    monkeypatch.setenv("ONE_CALLS_FILE", str(tmp_path / "calls.jsonl"))
    monkeypatch.setenv("ONE_BUDGET_FILE", str(tmp_path / "one-budget.json"))
    monkeypatch.setattr(autonomy, "SELF_REPAIR_PER_DAY", 0)
    monkeypatch.setattr(main, "DB", db.DB)
    monkeypatch.setattr(autonomy, "AUTO_RELEASE", False)
    deny_deploy = Mock(side_effect=AssertionError("unexpected deploy"))
    monkeypatch.setattr(deploy, "execute_run", deny_deploy)
    budget = (tmp_path / "one-budget.json").read_bytes()
    entered, resume = threading.Event(), threading.Event()
    deny_release = Mock(side_effect=AssertionError("unexpected release"))
    monkeypatch.setattr(autonomy, "queue_release", deny_release)
    self_job = case.endswith("-self")
    if self_job:
        fake_codex(env, [lambda ws: (impl(ws), add_test(ws))])
        original_write = engine.Job.write

        def delayed_report(job, name, text):
            result = original_write(job, name, text)
            if name == "report.md":
                entered.set()
                assert resume.wait(8), "test did not release patch"
            return result

        monkeypatch.setattr(engine.Job, "write", delayed_report)
    else:
        env["plan"].update(target="new", title="合成站点", goal="写入 index.html",
                           acceptance=["页面应展示 synthetic"])
        fake_codex(env, [lambda ws: (ws / "index.html").write_text("<title>synthetic</title>")])
    if case == "reject":
        monkeypatch.setattr(engine, "MAX_ROUNDS", 1)
        env["review"].append({"verdict": "fail", "problems": ["审核不通过"]})
    ask = gateway.ask

    def response(prompt, **kw):
        if case == "bad-plan":
            return "我不知道", 10
        if kw["role"] == "reviewer" and case.endswith("-review"):
            entered.set()
            assert resume.wait(8), "test did not release reviewer"
        return ask(prompt, **kw)

    monkeypatch.setattr(gateway, "ask", response)
    if case.endswith("-zip"):
        write = zipfile.ZipFile.write

        def delayed_write(archive, *args, **kwargs):
            result = write(archive, *args, **kwargs)
            entered.set()
            assert resume.wait(8), "test did not release packager"
            return result

        monkeypatch.setattr(zipfile.ZipFile, "write", delayed_write)
    handoff = case.endswith("-handoff")
    waiting = case.endswith("-waiting")
    if handoff or waiting:
        monkeypatch.setattr(deploy, "free_port", lambda exclude=(): 18155)
        original_db = engine.db

        @contextmanager
        def pause_after_commit():
            with original_db() as c:
                yield c
                wrote = c.total_changes and c.execute(
                    "SELECT 1 FROM deploy_runs WHERE status IN ('running','awaiting_authorization')").fetchone()
            if wrote and not entered.is_set():
                entered.set()
                assert resume.wait(8), "test did not release handoff"

        monkeypatch.setattr(engine, "db", pause_after_commit)
    workers = []

    def worker(**kw):
        w = threading.Thread(**kw)
        workers.append(w)
        return w

    monkeypatch.setattr(main, "threading", SimpleNamespace(Thread=worker))

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="https://offline.test") as client:
            body = {"instruction": "给1号加一个功能：add(a, b) 返回两数之和" if self_job else "按验收要求生成合成静态页面",
                    "kind": "formal" if handoff or waiting or self_job else "test",
                    "budget_tokens": 200000, "auto_deploy": handoff}
            assert (await client.post("/api/dispatch", json=body)).status_code == 401
            assert not workers
            client.headers["X-One-Token"] = "synthetic-dispatch"
            res = await client.post("/api/dispatch", json=body)
            assert res.status_code == 201, res.text
            run = res.json()
            assert run["status"] == "running"
            pid, rid = run["project_id"], run["run_id"]
            path = f"/api/dispatch/runs/{rid}"
            assert len(workers) == 1
            try:
                if case.endswith(("-review", "-zip", "-handoff", "-self", "-waiting")):
                    assert await asyncio.to_thread(entered.wait, 5)
                    if case.startswith("cancel-"):
                        assert (await client.post(path + "/cancel", json={})).json()["status"] == "cancelled"
                    else:
                        assert (await client.post("/api/automation/emergency-stop",
                                                  json={"on": True})).json()["emergency_stop"]
                    if waiting:
                        with db.db() as c:
                            waiting_id = c.execute("SELECT id FROM deploy_runs WHERE project_id=?",(pid,)).fetchone()[0]
                        authorize = f"/api/projects/{pid}/deploys/runs/{waiting_id}/authorize"
                        # Test the API guard independently before the worker has
                        # resumed and marked the previously committed row cancelled.
                        assert (await client.post(authorize, json={})).status_code == 409
                        assert len(workers) == 1
            finally:
                resume.set()
                await asyncio.to_thread(workers[0].join, 8)
                assert not workers[0].is_alive()
            audit = (await client.get(path)).json()
            record, steps = audit["run"], audit["steps"]
            jobs = (await client.get(f"/api/dispatch/runs?project_id={pid}")).json()["runs"]
            assert jobs == [record]
            project = (await client.get(f"/api/projects/{pid}")).json()
            panel = (await client.get(f"/api/dashboard/detail?project_id={pid}")).json()
            task, = project["tasks"]
            assert panel["project_id"] == pid and panel["tasks"] == [{"status": task["status"]}]
            assert all(step["run_id"] == rid for step in steps)
            names = [step["step"] for step in steps]
            assert sum(step["tokens"] for step in steps) == record["used_tokens"]
            assert not record["deliver_url"]
            deny_deploy.assert_not_called()
            deny_release.assert_not_called()
            with db.db() as c:
                deployments = c.execute("SELECT id,status,authorized_by,step_index FROM deploy_runs").fetchall()
                if handoff or waiting:
                    deployment, = deployments
                    assert tuple(deployment)[1:] == ("cancelled", "", 0)
                else:
                    assert not deployments
            if waiting:
                deploy_id = deployment['id']
                assert (await client.post(f"/api/projects/{pid}/deploys/runs/{deploy_id}/authorize",
                                          json={})).status_code == 409
                assert len(workers) == 1
            assert not (tmp_path / "calls.jsonl").exists()
            assert (tmp_path / "one-budget.json").read_bytes() == budget
            print(case, record["status"], task["status"], names, "assets", len(project["assets"]))
            if case == "ok":
                assert record["status"] == task["status"] == "done"
                assert names[0] == "规划" and names[-1] == "交付"
                assert any(name.startswith("程序验收") for name in names)
                assert any(name.startswith("独立复核") for name in names)
                asset, = project["assets"]
                result = await client.get(f"/api/projects/{pid}/assets/{asset['id']}")
                assert result.status_code == 200
                with zipfile.ZipFile(io.BytesIO(result.content)) as z:
                    assert z.read("index.html") == b"<title>synthetic</title>"
            else:
                assert record["status"] == ("failed" if case in ("bad-plan", "reject") else "cancelled")
                assert task["status"] == "blocked"
                assert "交付" not in names
                # A ZIP committed before a stop is retained, but must never be launched here.
                assert len(project["assets"]) == int(handoff or waiting)
                if case == "bad-plan":
                    assert not env["calls"]["codex"]
                    assert steps[0]["status"] == "error"
                if case == "reject":
                    assert any(row["step"].startswith("独立复核") and row["status"] == "error"
                               for row in steps)

    asyncio.run(scenario())



def test_poll_cancelled_does_not_sleep_or_return_old_url(env, monkeypatch):
    monkeypatch.setattr(dispatch.time, "sleep", Mock(side_effect=AssertionError("cancelled isn't pending")))
    with db.db() as c:
        pid=c.execute("INSERT INTO projects(name,goal) VALUES('poll test','offline')").lastrowid
        aid=c.execute("INSERT INTO assets(project_id,name,content,size) VALUES(?,?,?,?)",
                      (pid,"test.zip",b"",0)).lastrowid
        tid, *_ = deploy.create_target(c, pid, "static", "poll target", aid)
        rid,_=deploy.insert_run(c,tid,hold=True)
        c.execute("UPDATE deploy_runs SET status='cancelled',evidence_json=? WHERE id=?",
                  ('{"prod_url":"http://localhost:52999"}',rid))
    assert dispatch.poll_deploy(rid,timeout_s=1) == ("cancelled","","部署已取消")
