"""Non-chat staging: FastAPI, SQLite and offline pipeline; no sockets or services."""
import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import httpx
import pytest

from src import db, deploy, engine, evolution, lessons, main


@pytest.mark.parametrize("policy,outcome", [("expired", "success"), ("revoked", "failed")])
def test_non_chat_site_requires_approval_and_refreshes_both_views(
    monkeypatch, tmp_path, policy, outcome
):
    database = tmp_path / "staging.db"
    monkeypatch.setattr(db, "DB", database)
    monkeypatch.setattr(main, "DB", database)
    monkeypatch.setenv("ONE_TOKEN", "synthetic-staging")
    monkeypatch.setenv("ONE_PUBLIC_BASE", "https://staging.example.test")
    monkeypatch.setattr(deploy, "DEPLOY_ROOT", tmp_path / "deploys")
    monkeypatch.setattr(deploy, "free_port", lambda exclude: 18156 if 18155 in exclude else 18155)
    monkeypatch.setattr(deploy, "get_runner", Mock())
    monkeypatch.setattr(deploy, "_stop_staging", Mock())
    monkeypatch.setattr(deploy, "_evo_record", Mock())
    monkeypatch.setattr(evolution, "auto_post_deploy", Mock())
    monkeypatch.setattr(lessons, "record_job", Mock())
    stage = Mock(return_value="offline staging")
    publish = Mock(return_value="offline publish")
    final_probe = "ok" if outcome == "success" else deploy.DeployError("offline probe failed")
    verify = Mock(side_effect=["ok", final_probe])
    monkeypatch.setattr(deploy, "staging_step", stage)
    monkeypatch.setattr(deploy, "deploy_step", publish)
    monkeypatch.setattr(deploy, "verify_step", verify)
    worker = Mock(wraps=deploy.execute_run)
    monkeypatch.setattr(deploy, "execute_run", worker)
    thread = Mock()
    # Do not replace the global thread class used by FastAPI's own thread pool.
    monkeypatch.setattr(main, "threading", SimpleNamespace(Thread=thread))
    db.init()
    with db.db() as c:
        pid, other = [
            c.execute("INSERT INTO projects(name,goal) VALUES(?, 'offline')", (name,)).lastrowid
            for name in ("alpha", "beta")
        ]
        rid = c.execute(
            "INSERT INTO dispatch_runs(project_id,instruction,auto_deploy) VALUES(?, 'alpha', 1)",
            (pid,),
        ).lastrowid
        c.execute("INSERT INTO dispatch_runs(project_id,instruction) VALUES(?, 'beta')", (other,))
    ws = tmp_path / "site"
    ws.mkdir()
    source = b"<html><title>offline alpha</title></html>"
    (ws / "index.html").write_bytes(source)
    job = SimpleNamespace(run_id=rid, pid=pid, ws=ws, state={}, spent=0)
    project = f"/api/projects/{pid}/deploys"
    listing = f"/api/dispatch/runs?project_id={pid}"
    detail = f"/api/dispatch/runs/{rid}"

    async def check(client):
        assert (await client.get(listing)).status_code == 401
        assert (await client.get(detail)).status_code == 401
        client.headers["X-One-Token"] = "synthetic-staging"
        body = {"auto_deploy": True, "scope": f"run:{rid}"}
        if policy == "expired":
            body["expires_at"] = "2000-01-01T00:00:00+00:00"
        assert (await client.post(project + "/policy", json=body)).status_code == 200
        if policy == "revoked":
            with db.db() as c:
                assert deploy.dispatch_authorization(c, rid) == f"dispatch:{rid}"
            assert (await client.post(project + "/policy/revoke", json={})).status_code == 200

        url, reason = engine.deploy_new(job, {"title": "alpha"})
        assert not url and "等待手动授权" in reason
        worker.assert_not_called()
        thread.assert_not_called()
        with db.db() as c:
            assert not c.execute("SELECT 1 FROM chat_jobs").fetchone()
            [(run, raw)] = c.execute(
                "SELECT r.id, a.content FROM deploy_runs r "
                "JOIN deploy_targets t ON t.id=r.target_id "
                "JOIN assets a ON a.id=coalesce(r.source_asset_id,t.source_asset_id) "
                "WHERE a.project_id=?", (pid,)
            ).fetchall()
            with ZipFile(io.BytesIO(raw)) as archive:
                assert archive.read("index.html") == source
        engine._finish(job, "done", reason)

        async def views(status):
            response = await client.get(listing)
            single = await client.get(detail)
            assert response.status_code == single.status_code == 200
            [row] = response.json()["runs"]
            assert row == single.json()["run"]
            assert (row["id"], row["site_project_id"], row["site_deploy_run_id"]) == (rid, pid, run)
            assert row["site_status"] == status
            assert "site_evidence" not in row and "backup_path" not in single.text
            if status != "success":
                assert not row["deliver_url"]
            return row

        assert (await views("awaiting_authorization"))["error"] == reason
        path = f"/runs/{run}/authorize"
        wrong = f"/api/projects/{other}/deploys" + path
        assert (await client.post(wrong, json={})).status_code == 404
        thread.assert_not_called()
        assert (await client.post(project + path, json={})).status_code == 200
        assert (await client.post(project + path, json={})).status_code == 409
        thread.assert_called_once_with(target=worker, args=(run, 0, "user"), daemon=True)
        thread.return_value.start.assert_called_once_with()
        assert "处理中" in (await views("running"))["error"]

        # Execute the captured target synchronously. Real steps save their own
        # results; only the service starts, probes and post-deploy hooks are mocked.
        stage.assert_not_called()
        publish.assert_not_called()
        launch = thread.call_args.kwargs
        launch["target"](*launch["args"])
        worker.assert_called_once_with(run, 0, "user")
        stage.assert_called_once()
        publish.assert_called_once()
        assert [call.args[-1] for call in verify.call_args_list] == [
            "http://127.0.0.1:18156", "http://127.0.0.1:18155"
        ]
        with db.db() as c:
            row = c.execute("SELECT * FROM deploy_runs WHERE id=?", (run,)).fetchone()
            steps = json.loads(row["steps_json"])
            assert row["authorized_by"] == "user"
            assert json.loads(row["evidence_json"])["prod_url"] == "http://127.0.0.1:18155/"
            expected = deploy.STEPS if outcome == "success" else deploy.STEPS[:-1]
            assert [s["step"] for s in steps] == list(expected)
            assert steps[-1]["status"] == ("pass" if outcome == "success" else "fail")
        result = await views(outcome)
        if outcome == "success":
            assert result["deliver_url"] == "https://staging.example.test/deploy/18155/"
            assert not result["error"]
        else:
            assert "未上线" in result["error"]

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://testserver"
        ) as client:
            await check(client)

    asyncio.run(scenario())
