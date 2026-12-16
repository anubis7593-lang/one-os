"""Run the real startup DB reconciliation and API in-process, without workers."""
import asyncio
import json
from types import SimpleNamespace

import anyio.to_thread
import httpx


def test_restart_then_stop_resume_and_cancel_offline(monkeypatch, tmp_path):
    from src import automation, db, dispatch, main

    monkeypatch.setattr(db, "DB", tmp_path / "one.db")
    monkeypatch.setattr(main, "DB", db.DB)
    monkeypatch.setenv("ONE_TOKEN", "synthetic-startup")
    monkeypatch.setenv("ONE_CALLS_FILE", str(tmp_path / "calls.jsonl"))
    budget = tmp_path / "one-budget.json"
    monkeypatch.setenv("ONE_BUDGET_FILE", str(budget))
    budget.write_text(json.dumps({"used": 1200, "budget": 10000}))
    db.init()
    with db.db() as c:
        c.execute("INSERT INTO projects(id,name,goal,kind) VALUES (1,'offline','restart','test')")
        c.execute("INSERT INTO dispatch_runs(id,project_id,instruction,template,status,budget_tokens,used_tokens) "
                  "VALUES (7,1,'offline','自主执行','running',2000,1200)")
        c.execute("INSERT INTO project_assignments(run_id,project_id,model_id,position) VALUES(7,1,'fake','qa')")
        c.executemany("INSERT INTO tasks(project_id,dept,title,status) VALUES(1,'tech','t',?)",
                      [('running',), ('review',), ('done',)])
        c.executemany("INSERT INTO n8n_runs(project_id,workflow_id,run_no,trigger,status,created) "
                      "VALUES(1,'fixture',?,?,'running',datetime('now',?))",
                      [('stale','automation','-3 hours'), ('recent','automation','-2 minutes'), ('other','test','-3 hours')])
        automation.set_emergency_stop(c, True)

    workers = []

    class CaptureOnly:
        def __init__(self, target, args=(), daemon=None):
            self.entry = (target.__name__, args)

        def start(self):
            workers.append(self.entry)

    monkeypatch.setattr(main, "threading", SimpleNamespace(Thread=CaptureOnly))

    async def inline(fn, *args, **kwargs):
        return fn(*args)

    monkeypatch.setattr(anyio.to_thread, "run_sync", inline)

    async def scenario():
        async with main.life(main.app):
            assert dispatch.reconcile_stale_runs() == automation.reconcile_stale_runs() == 0
            with db.db() as c:
                assert [r[0] for r in c.execute("SELECT status FROM tasks ORDER BY id")] == ['blocked', 'blocked', 'done']
                assert c.execute("SELECT status FROM project_assignments").fetchone()[0] == "released"
                assert dict(c.execute("SELECT run_no,status FROM n8n_runs")) == {
                    "stale": "interrupted", "recent": "running", "other": "running"}
            base = "/api/dispatch/runs/7"
            stop = "/api/automation/emergency-stop"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://testserver",
                                         headers={"X-One-Token": "synthetic-startup"}) as api:
                assert (await api.get(base)).json()["run"]["status"] == "interrupted"
                assert (await api.get(stop)).json()["emergency_stop"] is True
                assert (await api.post(base + "/resume", json={"budget_tokens": 2000})).status_code == 422
                assert (await api.post(stop, json={"on": False})).status_code == 200
                assert (await api.post(base + "/resume", json={"budget_tokens": 1200})).status_code == 422
                assert (await api.post(base + "/resume", json={"budget_tokens": 2000})).json() == {
                    "run_id": 7, "project_id": 1, "status": "running"}
                assert (await api.post(base + "/resume", json={"budget_tokens": 2000})).status_code == 422
                assert (await api.post(base + "/cancel", json={})).json() == {"status": "cancelled"}
                assert (await api.post(base + "/resume", json={"budget_tokens": 2000})).status_code == 422
                runs = (await api.get("/api/dispatch/runs")).json()["runs"]
                assert [(r["id"], r["status"], r["used_tokens"]) for r in runs] == [(7, "cancelled", 1200)]
        assert [args for name, args in workers if name == "run_dispatch"] == [(7,)]
        assert not (tmp_path / "calls.jsonl").exists()
        assert json.loads(budget.read_text())["used"] == 1200

    asyncio.run(scenario())
