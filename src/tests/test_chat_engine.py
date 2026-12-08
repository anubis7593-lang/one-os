"""Chat -> execution engine wiring and in-chat stop (no model calls)."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from src import db, dispatch, engine


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "one.db")
    (tmp_path / "one-budget.json").write_text(json.dumps({"budget": 50_000_000, "used": 0}))
    monkeypatch.delenv("ONE_TOKEN", raising=False)
    started = []
    # the engine itself is tested in test_engine.py; here only the routing
    monkeypatch.setattr(engine, "run", lambda rid: started.append(rid))
    from src.main import app
    with TestClient(app) as c:
        c.started = started
        yield c


def _chat(client, p, body):
    r = client.post("/api/projects/%d/chat" % p, json={"body": body})
    assert r.status_code == 200, r.text
    return r.json()


def _project(client):
    r = client.post("/api/projects", json={"name": "对话", "goal": "聊天"})
    return r.json()["id"]


def test_work_message_goes_to_engine(client):
    p = _project(client)
    out = _chat(client, p, "帮我做一个公司介绍网站")
    assert out["kind"] == "work" and out["dispatched"] and out["template"] == "自主执行"
    for _ in range(50):
        if client.started:
            break
        time.sleep(0.05)
    assert client.started == [out["run_id"]]
    with db.db() as c:
        run = c.execute("SELECT template, budget_tokens FROM dispatch_runs WHERE id=?", (out["run_id"],)).fetchone()
        msg = c.execute("SELECT body FROM messages WHERE project_id=? AND role='assistant' ORDER BY id DESC", (p,)).fetchone()
    assert run["template"] == "自主执行" and run["budget_tokens"] == 2_000_000
    assert "执行引擎" in msg["body"]


def test_stop_cancels_only_this_run_not_global_estop(client):
    p = _project(client)
    out = _chat(client, p, "帮我做一个公司介绍网站")
    with db.db() as c:   # simulate the run still being in progress
        c.execute("UPDATE dispatch_runs SET status='running' WHERE id=?", (out["run_id"],))
    stop = _chat(client, p, "停")
    assert stop["kind"] == "stop" and stop["run_id"] == out["run_id"]
    with db.db() as c:
        st = c.execute("SELECT status FROM dispatch_runs WHERE id=?", (out["run_id"],)).fetchone()["status"]
        estop = db.get_flag(c, "emergency_stop")
    assert st == "cancelled"
    assert estop != "1"
    # the engine's cancel check sees it
    assert dispatch._cancelled(out["run_id"])


def test_low_global_budget_shrinks_the_job_ceiling_instead_of_refusing(client, tmp_path):
    (tmp_path / "one-budget.json").write_text(json.dumps({"budget": 10_000_000, "used": 9_000_000}))   # 1.0M left
    p = _project(client)
    out = _chat(client, p, "帮我做一个公司介绍网站")
    assert out["dispatched"] is True
    with db.db() as c:
        b = c.execute("SELECT budget_tokens FROM dispatch_runs WHERE id=?", (out["run_id"],)).fetchone()[0]
    assert b == 800_000
    (tmp_path / "one-budget.json").write_text(json.dumps({"budget": 10_000_000, "used": 9_500_000}))   # 0.5M left
    out = _chat(client, p, "再做一个")
    assert out["dispatched"] is False and "超出" in out["reason"]
