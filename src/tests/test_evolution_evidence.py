"""Exercise the local E03–E08 routes with deliberately synthetic evidence.

The test database, model directory, cost file, sandbox, review and deployment
records all belong to this fixture. No real model, account or deployment is used.
"""
import asyncio
import json

import httpx
import pytest

from src import conflict, db, evolution, main


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "evidence.sqlite")
    monkeypatch.setenv("ONE_TOKEN", "local-evolution-test")
    monkeypatch.setenv("ONE_SANDBOX_ROOT", str(tmp_path / "sandbox"))
    monkeypatch.setenv("ONE_CALLS_FILE", str(tmp_path / "calls.jsonl"))
    monkeypatch.setattr(conflict, "catalog", lambda: [{"model_id": "test/reviewer"}])
    db.init()
    with db.db() as c:
        c.execute("INSERT INTO projects(id,name,goal) VALUES (41,'fixture','offline')")
        c.execute("INSERT INTO tasks(id,project_id,dept,title,status) VALUES (43,41,'tech','report','done')")
        c.execute("INSERT INTO employees(dept,position,model,state,model_id,qualifications_json) "
                  "VALUES ('tech','tester','mock','primary','test/reviewer','[\"审核\"]')")
        c.execute("INSERT INTO review_records(task_id,stage,verdict,evidence) "
                  "VALUES (43,'dept','submit','report.py tested fixture output with 10 samples')")
        c.executemany("INSERT INTO deploy_targets(id,project_id,kind,name,slug,port,target_path) "
                      "VALUES (?,41,'static','test',?,1234,'offline')", [(11, "a"), (12, "b")])
        c.execute("INSERT INTO deploy_runs(id,project_id,target_id,status,version) "
                  "VALUES (51,41,11,'success','v1')")
    return tmp_path


def post(name, body=None, expected=200):
    async def run():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.post("/api/evolution/" + name, json=body or {},
                                         headers={"X-One-Token": "local-evolution-test"})
            assert response.status_code == expected, response.text
            return response.json()
    return asyncio.run(run())


def test_process_scores_and_cost_are_derived_from_fixture_not_invented(evidence):
    assert post("e03/run")["by_dept"]["tech"]["done"] == 1
    scoring = post("e04/run")
    assert not scoring["scored"]
    assert scoring["pending"][0]["score"] is None
    assert post("e06/run")["summary"]["total_tokens"] == 0
    (evidence / "calls.jsonl").write_text(json.dumps({
        "model": "test/reviewer", "project_id": 41, "http_status": 200,
        "prompt_tokens": 12, "completion_tokens": 3,
    }) + "\n", encoding="utf-8")
    assert post("e04/run")["scored"][0]["score"] == 100.0
    assert post("e06/run")["summary"]["total_tokens"] == 15


def test_sandbox_requires_explicit_enable_and_uses_temporary_directory(evidence):
    body = {"kind": "script", "code": "print(2+3)"}
    post("e05/sandbox", body, expected=422)
    assert not (evidence / "sandbox").exists()
    post("engines/E05/toggle", {"enabled": True})
    result = post("e05/sandbox", body)
    assert result["status"] == "pass"
    assert result["evidence"]["stdout"].strip() == "5"
    assert result["workdir"].startswith(str(evidence / "sandbox") + "/")


@pytest.mark.parametrize("scenario,expected", [
    ("rejected", "fail"), ("superseded", "fail"), ("pending_owner", "fail"),
    ("intermediate", "fail"), ("approved", "pass"), ("overturned", "pass"),
])
def test_acceptance_needs_current_completed_review(evidence, scenario, expected):
    with db.db() as c:
        stage = "dept" if scenario == "intermediate" else "final"
        verdict = {"rejected": "fail", "overturned": "director_overturn"}.get(scenario, "pass")
        if scenario == "overturned":
            c.execute("INSERT INTO review_records(task_id,stage,verdict,reviewer) "
                      "VALUES (43,'final','fail','tester')")
        c.execute("INSERT INTO review_records(task_id,stage,verdict,reviewer) "
                  "VALUES (43,?,?,'tester')", (stage, verdict))
        if scenario == "superseded":
            c.execute("INSERT INTO review_records(task_id,stage,verdict,evidence) "
                      "VALUES (43,'dept','submit','report.py changed the data, reran 20 samples')")
        elif scenario == "pending_owner":
            c.execute("UPDATE tasks SET status='review',review_stage='final_user',user_confirm='pending' WHERE id=43")
    result = post("e07/accept", {"project_id": 41, "task_id": 43})
    assert result["verdict"] == expected, result
    assert bool(result["reasons"]) == (expected == "fail")
    with db.db() as c:
        latest = evolution.latest_audit(c, "E07")["audit"]["summary"]
        assert latest["verdict"] == expected


def test_version_must_match_selected_target_before_and_after_first_record(evidence):
    payload = {"project_id": 41, "target_id": 11, "deploy_run_id": 51, "version": "v1"}
    post("e08/record", payload, expected=422)
    post("engines/E08/toggle", {"enabled": True})
    post("e08/record", {**payload, "target_id": 12}, expected=422)
    created = post("e08/record", payload)
    assert created["target_id"] == 11 and created["verified"] == 0
    assert post("e08/record", payload)["id"] == created["id"]
    post("e08/record", {**payload, "target_id": 12}, expected=422)
    with db.db() as c:
        assert c.execute("SELECT COUNT(*) FROM evolution_versions").fetchone()[0] == 1


def test_legacy_wrong_target_is_not_silently_reused(evidence):
    with db.db() as c:
        c.execute("INSERT INTO evolution_versions(project_id, version, target_id, deploy_run_id) "
                  "VALUES (41,'v1',12,51)")
    post("engines/E08/toggle", {"enabled": True})
    post("e08/record", {"project_id": 41, "target_id": 11, "deploy_run_id": 51,
                        "version": "v1"}, expected=422)
    with db.db() as c:
        assert list(map(tuple, c.execute("SELECT target_id FROM evolution_versions"))) == [(12,)]
