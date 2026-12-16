"""Offline chat revision interleavings: no model, socket or deployment workers."""
import asyncio
import io
import threading
import zipfile
from contextlib import contextmanager
from unittest.mock import Mock

import httpx
import pytest

from src import autonomy, chat_router, chat_work, db, deploy, engine, main
from src.tests.test_engine import (  # noqa: F401
    _authorize_dispatch_for_test, chat, env, fake_codex,
)


@pytest.mark.parametrize("boundary", ["before-lock", "test-before-lock", "auto-handoff", "manual-handoff"])
@pytest.mark.parametrize("stop", ["chat", "emergency"])
def test_revision_stop_at_delivery(env, chat, tmp_path, monkeypatch, boundary, stop):
    monkeypatch.setenv("ONE_TOKEN", "synthetic-revision")
    monkeypatch.setenv("ONE_BUDGET_FILE", str(tmp_path / "one-budget.json"))
    monkeypatch.setenv("ONE_CALLS_FILE", str(tmp_path / "calls.jsonl"))
    monkeypatch.setattr(main, "DB", db.DB)
    monkeypatch.setattr(autonomy, "SELF_REPAIR_PER_DAY", 0)
    monkeypatch.setattr(deploy, "free_port", lambda exclude=(): 18123)
    deny_worker = Mock(side_effect=AssertionError("unexpected deployment worker"))
    monkeypatch.setattr(deploy, "execute_run", deny_worker)
    budget = (tmp_path / "one-budget.json").read_bytes()

    # First build a real source ZIP; seed only its past deployment result.
    source = chat("做一个公司介绍网站并上线")
    original, updated = "<title>original</title>", "<title>updated</title>"

    def revise(ws):
        assert (ws / "index.html").read_text() == original
        (ws / "index.html").write_text(updated)

    fake_codex(env, [lambda ws: (ws / "index.html").write_text(original), revise])
    chat.run(source)
    original_project = _authorize_dispatch_for_test(source)
    with db.db() as c:
        prior, = c.execute("SELECT id FROM deploy_runs WHERE status='awaiting_authorization'").fetchall()
        c.execute("UPDATE deploy_runs SET status='success', evidence_json=? WHERE id=?",
                  ('{"prod_url":"http://127.0.0.1:18123/"}', prior["id"]))
        c.execute("UPDATE deploy_policies SET scope='project' WHERE project_id=?", (original_project,))
        assert chat_router.check_deliveries(c) == 1
        previous_zip = c.execute("SELECT content FROM assets").fetchone()[0]

    env["plan"].update(revision_of=source, goal="修改现有网页的标题")
    rid = chat("把刚才网站的标题改成壹号科技 AI")
    if boundary == "test-before-lock":
        with db.db() as c:
            c.execute("UPDATE projects SET kind='test' WHERE id=?", (engine.Job(rid).pid,))
    elif boundary != "manual-handoff":
        _authorize_dispatch_for_test(rid)

    entered, resume, packaging = threading.Event(), threading.Event(), threading.Event()
    write = zipfile.ZipFile.write
    database = chat_work.db

    def mark_zip(*args, **kwargs):
        result = write(*args, **kwargs)
        packaging.set()
        return result

    def pause():
        if not entered.is_set():
            entered.set()
            assert resume.wait(8), "revision worker not released"

    @contextmanager
    def at_boundary():
        # Only the revision code uses this wrapper. Let other SQLite clients
        # commit a stop before the write lock or after metadata is durable.
        if packaging.is_set() and boundary.endswith("before-lock"):
            pause()
        with database() as c:
            yield c
            wrote = c.total_changes
        if packaging.is_set() and wrote and boundary.endswith("handoff"):
            pause()

    monkeypatch.setattr(zipfile.ZipFile, "write", mark_zip)
    monkeypatch.setattr(chat_work, "db", at_boundary)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     headers={"X-One-Token": "synthetic-revision"},
                                     base_url="https://offline.test") as client:
            worker = threading.Thread(target=chat.run, args=(rid,), daemon=True)
            worker.start()
            try:
                assert await asyncio.to_thread(entered.wait, 5)
                if stop == "chat":
                    response = await client.post(f"/api/projects/{env['pid']}/chat", json={"body": "停"})
                    assert response.json()["kind"] == "stop" and response.json()["run_id"] == rid
                else:
                    response = await client.post("/api/automation/emergency-stop", json={"on": True})
                    assert response.json()["emergency_stop"] is True
            finally:
                resume.set()
                await asyncio.to_thread(worker.join, 8)
                assert not worker.is_alive()
            result = (await client.get(f"/api/dispatch/runs/{rid}")).json()
            run = result["run"]
            assert run["status"] == "cancelled" and not run["deliver_url"]
            assert result["steps"][-1]["step"] == "停止"
            assert not any(s["step"] == "交付" for s in result["steps"])
            assert (engine.Job(source).ws / "index.html").read_text() == original
            with db.db() as c:
                task = c.execute("SELECT status FROM tasks WHERE project_id=?", (run["project_id"],)).fetchone()
                assert task[0] == "blocked"
                assets = c.execute("SELECT project_id,content FROM assets ORDER BY id").fetchall()
                deployments = c.execute("SELECT status,authorized_by,step_index FROM deploy_runs ORDER BY id").fetchall()
                assert assets[0]["content"] == previous_zip and deployments[0]["status"] == "success"
                print(stop, boundary, run["status"], task[0], "assets", len(assets),
                      "deployments", [r["status"] for r in deployments], "worker calls", deny_worker.call_count)
                deny_worker.assert_not_called()
                if boundary.endswith("before-lock"):
                    assert len(assets) == len(deployments) == 1
                    assert not run["site_deploy_run_id"]
                else:
                    assert len(assets) == len(deployments) == 2
                    assert tuple(deployments[-1]) == ("cancelled", "", 0)
                    assert assets[-1]["project_id"] == original_project
                    with zipfile.ZipFile(io.BytesIO(assets[-1]["content"])) as z:
                        assert z.read("index.html").decode() == updated
                assert chat_router.check_deliveries(c) == 1
                message = c.execute("SELECT body FROM messages WHERE project_id=? ORDER BY id DESC LIMIT 1",
                                    (env["pid"],)).fetchone()[0]
                assert "cancelled" in message and "手动授权" not in message
            if run["site_deploy_run_id"]:
                path = f"/api/projects/{original_project}/deploys/runs/{run['site_deploy_run_id']}/authorize"
                assert (await client.post(path, json={})).status_code == 409
            deny_worker.assert_not_called()
            assert not (tmp_path / "calls.jsonl").exists()
            assert (tmp_path / "one-budget.json").read_bytes() == budget

    asyncio.run(scenario())
