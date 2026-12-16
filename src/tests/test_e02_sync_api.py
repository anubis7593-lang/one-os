"""Local ASGI contract for E02. No n8n server, models or worker threads."""
import asyncio

import anyio.to_thread
import httpx


def test_e02_draft_gate_sync_and_completion(monkeypatch,tmp_path):
    from src import automation, db, evolution, main
    monkeypatch.setattr(db,"DB",tmp_path/"e02.sqlite")
    monkeypatch.setenv("ONE_TOKEN","synthetic-e02-token")
    db.init()
    with db.db() as c:
        p=c.execute("INSERT INTO projects(name,goal) VALUES('E02 A','offline')").lastrowid
        other=c.execute("INSERT INTO projects(name,goal) VALUES('E02 B','offline')").lastrowid
        c.execute("INSERT INTO n8n_links(project_id,workflow_id,name) VALUES(?, 'test-wf', 'E02 offline')",(p,))
        c.execute("INSERT INTO tasks(project_id,dept,title,status) VALUES(?,'tech','source','blocked')",(p,))
        c.execute("INSERT INTO tasks(project_id,dept,title,status) VALUES(?,'tech','other','blocked')",(other,))
        run=automation.gate_check(c,p,"test-wf","e02-test-case",estimated_tokens=0,risk="low")
        assert run["action"]=="proceed"

    async def inline(fn,*args,**kwargs):
        return fn(*args)
    monkeypatch.setattr(anyio.to_thread,"run_sync",inline)

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://testserver") as client:
            body={"project_id":p,"workflow_id":"test-wf","run_no":run["run_no"]}
            endpoint="/api/evolution/e02/sync-failures"
            assert (await client.post(endpoint,json=body)).status_code==401
            client.headers["X-One-Token"]="synthetic-e02-token"
            draft={"project_id":p,"base_url":"http://example.test/one-os","interval_hours":3}
            assert (await client.post("/api/evolution/e02/schedule",json={**draft,"base_url":"http://user:pass@example.test"})).status_code==422
            first=await client.post("/api/evolution/e02/schedule",json=draft)
            assert first.status_code==201,first.text
            candidate=first.json()
            assert not candidate["verified"] and not candidate["activated"]
            assert (await client.post(f"/api/n8n/templates/{candidate['id']}/verify",json={})).status_code==422
            assert (await client.post(f"/api/n8n/templates/{candidate['id']}/use",json={"project_id":p})).status_code==422
            assert (await client.post("/api/evolution/e02/schedule",json=draft)).json()["id"]==candidate["id"]
            assert any(node["parameters"].get("url","").endswith(endpoint) for node in candidate["workflow"]["nodes"])
            assert (await client.post(endpoint,json=body)).status_code==422  # E02 switch off
            with db.db() as c:evolution.set_enabled(c,"E02",True)
            assert (await client.post(endpoint,json={**body,"project_id":other})).status_code==403
            first_sync=await client.post(endpoint,json=body)
            assert first_sync.status_code==200,first_sync.text
            assert first_sync.json()=={"recorded":1,"already_known":0,"stopped":[]}
            assert (await client.post(endpoint,json=body)).json()["already_known"]==1
            with db.db() as c:automation.set_emergency_stop(c,True)
            assert (await client.post(endpoint,json=body)).status_code==409
            with db.db() as c:automation.set_emergency_stop(c,False)
            complete=await client.post(f"/api/automation/runs/{run['run_no']}/complete",
                                       json={"status":"success","evidence":"已读取 1 条离线证据"})
            assert complete.status_code==200,complete.text
            assert (await client.post(endpoint,json=body)).status_code==409
    asyncio.run(check())


def test_e02_template_needs_its_own_successful_sync_receipt(monkeypatch, tmp_path):
    """Exercise import, gate, sync, completion and verification without a live n8n."""
    import json
    from src import db, evolution, main, n8n_client

    monkeypatch.setattr(db, "DB", tmp_path / "template.sqlite")
    monkeypatch.setenv("ONE_TOKEN", "offline-proof")
    db.init()
    with db.db() as c:
        p, other = [c.execute("INSERT INTO projects(name,goal) VALUES(?, 'test')", (name,)).lastrowid
                    for name in ("A", "B")]
        c.execute("INSERT INTO n8n_links(project_id,workflow_id,name) VALUES(?, 'wf', 'renamed')", (p,))
        evolution.set_enabled(c, "E02", True)

    class ReadOnlyN8n:
        execution = {"id": "31", "workflowId": "wf", "status": "success"}

        def get_workflow(self, wid):
            if wid == "wf":
                return n8n_client.e02_sync_workflow("https://example.test/one", p, name="renamed")
            return n8n_client.starter_workflow("E02 故障同步", "manual")

        def list_executions(self, *, workflow_id, limit, status=None):
            assert limit == 1
            if workflow_id != "wf":
                assert status == "success"
                return {"data": [{"id": "x"}]}
            assert status is None  # Do not filter a newer failure out of the query.
            if isinstance(self.execution, Exception):
                raise self.execution
            return {"data": [self.execution]}

    remote = ReadOnlyN8n()
    monkeypatch.setattr(main, "_n8n_client", lambda: remote)

    async def inline(fn, *args, **kwargs):
        return fn(*args)
    monkeypatch.setattr(anyio.to_thread, "run_sync", inline)

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://testserver") as client:
            async def post(path, **body):
                return await client.post("/api/" + path, json=body)

            async def template(pid, wid, name):
                created = await post("n8n/templates", project_id=pid, source_workflow_id=wid, name=name)
                assert created.status_code == 201
                return "n8n/templates/%s/verify" % created.json()["id"]

            async def run(eid, *, do_sync=True, status="success"):
                gate = await post("automation/gate", project_id=p, workflow_id="wf", idempotency_key=eid)
                assert gate.json()["action"] == "proceed"
                number = gate.json()["run_no"]
                if do_sync:
                    sync = await post("evolution/e02/sync-failures",
                                      project_id=p, workflow_id="wf", run_no=number)
                    assert sync.json() == {"recorded": 0, "already_known": 0, "stopped": []}
                complete = await post("automation/runs/%s/complete" % number, status=status,
                                      execution_id=eid, evidence="E02 同步完成：新增 0 条，已知 0 条，已有停止状态 0 条")
                assert complete.status_code == 200

            assert (await post("n8n/templates/1/verify")).status_code == 401
            client.headers["X-One-Token"] = "offline-proof"
            verify = await template(p, "wf", "renamed")
            assert (await post(await template(p, "generic", "E02 故障同步"))).status_code == 200
            await run("31", do_sync=False)  # Successful n8n + plausible free text alone is not proof.
            missing = await post(verify)
            assert missing.status_code == 422 and "E02" in missing.json()["detail"], missing.text

            await run("32", status="failed")
            remote.execution["id"] = "32"
            assert (await post(verify)).status_code == 422
            await run("33")
            valid = {"id": "33", "workflowId": "wf", "status": "success"}
            remote.execution = valid
            assert (await post(verify)).json()["verified"] == 1
            assert (await post(await template(other, "wf", "B"))).status_code == 422

            remote.execution = n8n_client.N8nError("private transport detail")
            unavailable = await post(verify)
            assert unavailable.status_code == 502 and "private transport detail" not in unavailable.text
            for summary in ({}, None, {**valid, "id": "31"}, {**valid, "status": "error"},
                            {**valid, "workflowId": "unrelated"}, {**valid, "finished": False},
                            {**valid, "error": "failed"}, {**valid, "id": None}):
                remote.execution = summary
                assert (await post(verify)).status_code == 422
            remote.execution = valid
            with db.db() as c:
                row = c.execute("SELECT id,detail FROM n8n_events WHERE kind='e02_sync' ORDER BY id DESC").fetchone()
                data = json.loads(row["detail"])
            for changed in ({"recorded": -1}, {"already_known": True}, {"stopped": 1}, {"recorded": None},
                            {"run_no": "stale"}, {"attempts": 2}):
                with db.db() as c:
                    c.execute("UPDATE n8n_events SET detail=? WHERE id=?",
                              (json.dumps({**data, **changed}), row["id"]))
                assert (await post(verify)).status_code == 422
            with db.db() as c:
                assert not c.execute("SELECT 1 FROM n8n_templates WHERE source_workflow_id='wf' AND verified=1").fetchone()
                assert c.execute("SELECT verified FROM n8n_templates WHERE source_workflow_id='generic'").fetchone()[0] == 1
                assert c.execute("SELECT COUNT(*) FROM n8n_runs").fetchone()[0] == 3
    asyncio.run(check())
