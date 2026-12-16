"""Isolated ONE OS trigger behavior; the n8n client is a deliberate stand-in."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
import pytest

from src import automation, db, main, n8n_client


@pytest.fixture
def pending(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "trigger.sqlite")
    monkeypatch.setenv("ONE_TOKEN", "synthetic-run-auth")
    monkeypatch.setattr(automation.dispatch, "read_budget", lambda: {"used": 0, "total": 100})
    monkeypatch.setattr(automation.dispatch, "project_budget", lambda *_: {
        "used": 0, "budget_total": 100, "remaining": 100,
    })
    db.init()
    with db.db() as c:
        c.execute("INSERT INTO projects(id,name,goal) VALUES (42,'isolated','fixture')")
        c.execute("INSERT INTO n8n_links(project_id,workflow_id) VALUES (42,'fixture-workflow')")
        gate = automation.gate_check(c, 42, "fixture-workflow", "single-attempt")
    return gate["run_no"]


def send(run):
    async def post():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://local.test") as c:
            return await c.post(f"/api/automation/runs/{run}/trigger",
                                headers={"X-One-Token":"synthetic-run-auth"},
                                json={"project_id":42, "workflow_id":"fixture-workflow"})
    return asyncio.run(post())


class FakeClient:
    def __init__(self, on_read=lambda: None, on_send=lambda: (200, "{}")):
        self.on_read = on_read
        self.on_send = on_send
        self.calls = []

    def get_workflow(self, workflow_id):
        self.on_read()
        return {"name": "isolated", "nodes": [{"type":"n8n-nodes-base.webhook",
            "parameters":{"httpMethod":"POST","path":"synthetic"}}]}

    def trigger_webhook(self, workflow, payload):
        self.calls.append(payload)
        return self.on_send()


def test_simultaneous_clicks_make_one_webhook_attempt(pending, monkeypatch):
    both = Barrier(2, timeout=5)
    client = FakeClient(on_read=both.wait)
    monkeypatch.setattr(main, "_n8n_client", lambda: client)
    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = sorted(r.status_code for r in pool.map(send, [pending, pending]))
    assert codes == [200, 409]
    assert client.calls == [{"run_no":pending, "idempotency_key":"single-attempt"}]
    with db.db() as c:
        assert automation.get_run(c, pending)["status"] == "running"


def test_stop_set_during_preflight_prevents_post(pending, monkeypatch):
    def stop():
        with db.db() as c:
            automation.set_emergency_stop(c, True)

    client = FakeClient(on_read=stop)
    monkeypatch.setattr(main, "_n8n_client", lambda: client)
    assert send(pending).status_code == 422
    assert not client.calls
    with db.db() as c:
        row = automation.get_run(c, pending)
        assert row["status"] == "pending"
        assert "紧急停止" in row["last_error"]


def test_completed_callback_is_not_overwritten_on_an_ambiguous_reply(pending, monkeypatch):
    def complete_then_lose_reply():
        with db.db() as c:
            automation.complete_run(c, pending, "success", "synthetic callback evidence", "fixture-execution")
        raise n8n_client.N8nError("synthetic disconnect")

    client = FakeClient(on_send=complete_then_lose_reply)
    monkeypatch.setattr(main, "_n8n_client", lambda: client)
    reply = send(pending)
    assert reply.status_code == 200 and reply.json()["status"] == "success"
    with db.db() as c:
        row = automation.get_run(c, pending)
        assert (row["status"], row["execution_id"]) == ("success", "fixture-execution")
    assert send(pending).status_code == 409
    assert len(client.calls) == 1


def test_no_reply_does_not_authorize_a_resend(pending, monkeypatch):
    def timeout():
        raise n8n_client.N8nError("synthetic timeout")

    client = FakeClient(on_send=timeout)
    monkeypatch.setattr(main, "_n8n_client", lambda: client)
    reply = send(pending)
    assert reply.status_code == 202 and reply.json()["status"] == "running"
    assert send(pending).status_code == 409
    with db.db() as c:
        row = automation.get_run(c, pending)
        assert "未核实" in row["last_error"]
        with pytest.raises(ValueError, match="只有失败"):
            automation.retry_run(c, pending)
    assert len(client.calls) == 1


def test_actual_client_sends_one_loopback_post_without_api_key(pending, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json
    from threading import Thread

    reads = []
    posts = []

    class WebhookStandIn(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def response(self, data):
            payload = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            reads.append((self.path, self.headers.get("X-N8N-API-KEY")))
            self.response({"name":"local stub","nodes":[{"type":"n8n-nodes-base.webhook",
                            "parameters":{"httpMethod":"POST","path":"stub-automation"}}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            posts.append((self.path, self.headers.get("X-N8N-API-KEY"), body))
            self.response({"verdict":"pass","reason":"local HTTP stand-in response"})

    with ThreadingHTTPServer(("127.0.0.1", 0), WebhookStandIn) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            monkeypatch.setattr(n8n_client, "config", lambda: (base, "local-fixture-key"))
            result = send(pending)
            assert result.status_code == 200 and result.json()["status"] == "success"
            assert send(pending).status_code == 409
            assert reads == [("/api/v1/workflows/fixture-workflow", "local-fixture-key")]
            assert posts == [("/webhook/stub-automation", None,
                              {"idempotency_key":"single-attempt", "run_no":pending})]
        finally:
            server.shutdown()
            worker.join(5)
