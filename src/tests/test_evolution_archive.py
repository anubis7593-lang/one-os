"""Offline E01 through the ASGI route: only a designated, shared archive.

Upgrade: a legacy archive at #2 must be opted into with
ONE_ARCHIVE_PROJECT_ID=2 after confirming the project. No history is moved.
"""
import asyncio

import httpx
import pytest

from src import db, evolution, main


@pytest.fixture
def archive_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "evolution-archive.sqlite")
    monkeypatch.delenv("ONE_ARCHIVE_PROJECT_ID", raising=False)
    monkeypatch.setenv("ONE_TOKEN", "local-archive-test")
    db.init()
    with db.db() as c:
        c.executemany("INSERT INTO projects(id,name,goal) VALUES(?,?,'offline')",
                      [(2, "unrelated"), (71, "archive")])
        c.executemany(
            "INSERT INTO knowledge(project_id,title,body,scope,status) VALUES(?,?,'not returned',?,?)",
            [(2, "other shared", "shared", "active"),
             (2, "other private", "private", "active"),
             (71, "hidden", "private", "active"),
             (71, "retired", "shared", "retired"),
             (71, "已解决 A", "shared", "active"),
             (71, "未解决 B", "shared", None)])


def audit():
    async def post():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            r = await client.post("/api/evolution/e01/run", json={},
                                  headers={"X-One-Token": "local-archive-test"})
            assert r.status_code == 200, r.text
            return r.json()
    return asyncio.run(post())


def test_archive_is_opt_in_and_excludes_unrelated_project_two(archive_db):
    result = audit()
    assert result["seed"]["titles"] == []
    assert result["summary"]["seed_archive_entries"] == 0
    assert result["seed"]["archive_status"] == "not_configured"
    assert result["seed"]["archive_project_id"] is None


def test_archive_only_returns_live_shared_titles_and_records_source(archive_db, monkeypatch):
    monkeypatch.setenv("ONE_ARCHIVE_PROJECT_ID", "71")
    result = audit()
    seed = result["seed"]
    assert seed["titles"] == ["已解决 A", "未解决 B"]
    assert (seed["archive_entries"], seed["resolved"], seed["unresolved"]) == (2, 1, 1)
    assert seed["archive_status"] == "ready"
    assert seed["archive_project_id"] == 71
    with db.db() as c:
        latest = evolution.latest_audit(c, "E01")["audit"]
        assert latest["summary"]["seed_archive_project_id"] == 71
        assert latest["summary"]["seed_archive_status"] == "ready"
        assert latest["summary"]["seed_archive_entries"] == 2
        assert c.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0] == 6


def test_legacy_project_two_is_read_only_when_explicitly_chosen(archive_db, monkeypatch):
    monkeypatch.setenv("ONE_ARCHIVE_PROJECT_ID", "2")
    assert audit()["seed"]["titles"] == ["other shared"]


def test_bad_or_missing_archive_cannot_fall_back_to_unrelated_data(archive_db, monkeypatch):
    for value, status in (("999", "not_found"), ("oops", "invalid"),
                          ("0", "invalid"), ("-1", "invalid"), ("9" * 5000, "invalid")):
        monkeypatch.setenv("ONE_ARCHIVE_PROJECT_ID", value)
        seed = audit()["seed"]
        assert seed["titles"] == []
        assert seed["archive_status"] == status


def test_fresh_database_does_not_assume_an_archive_or_create_a_project(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB", tmp_path / "fresh.sqlite")
    monkeypatch.setenv("ONE_TOKEN", "local-archive-test")
    monkeypatch.setenv("ONE_ARCHIVE_PROJECT_ID", "2")
    db.init()
    seed = audit()["seed"]
    assert seed["archive_status"] == "not_found"
    assert seed["titles"] == []
    with db.db() as c:
        assert c.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0



def test_iterations_matches_e01_archive_scope(archive_db, monkeypatch):
    with db.db() as c:
        next_id = c.execute("SELECT MAX(version_no) FROM iteration_records").fetchone()[0] or 0
        unique_id = max(20000, next_id + 10)
        c.executemany(
            "INSERT INTO knowledge(id,project_id,title,body,scope,status) VALUES(?,?,?,'test',?,?)",
            [(unique_id, 2, "other note", "shared", "active"),
             (unique_id + 1, 71, "archive note", "shared", "active"),
             (unique_id + 2, 71, "private note", "private", "active")])

    async def read():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.get("/api/iterations", headers={"X-One-Token":"local-archive-test"})
            assert response.status_code == 200, response.text
            return response.json()

    before = asyncio.run(read())
    assert before["status"]["archive_status"] == "not_configured"
    assert before["status"]["counts"]["knowledge_shared"] == 0
    assert before["unclassified"] == []
    monkeypatch.setenv("ONE_ARCHIVE_PROJECT_ID", "71")
    after = asyncio.run(read())
    assert after["status"]["archive_project_id"] == 71
    assert after["status"]["counts"]["knowledge_shared"] == 3
    assert after["unclassified"] == [{"knowledge_id":unique_id+1, "title":"archive note"}]


def test_archive_reports_conflicting_and_missing_status_once(archive_db, monkeypatch):
    monkeypatch.setenv("ONE_ARCHIVE_PROJECT_ID", "71")
    titles = ["仍未解决：上次的已解决结论失效", "重新评估", None]
    with db.db() as c:
        c.executemany(
            "INSERT INTO knowledge(project_id,title,body,scope) VALUES(71,?,'offline','shared')",
            [(title,) for title in titles])
        before = [tuple(row) for row in c.execute("SELECT * FROM knowledge ORDER BY id")]

    first = audit()
    seed = first["seed"]
    assert (seed["archive_entries"], seed["resolved"], seed["unresolved"]) == (5, 1, 1)
    assert seed["needs_review"] == 3
    assert seed["archive_entries"] == seed["resolved"] + seed["unresolved"] + seed["needs_review"]
    assert seed["titles"] == ["已解决 A", "未解决 B", *titles]
    assert first["summary"]["seed_needs_review"] == 3
    assert audit()["seed"] == seed
    with db.db() as c:
        assert evolution.latest_audit(c, "E01")["audit"]["summary"]["seed_needs_review"] == 3
        assert [tuple(row) for row in c.execute("SELECT * FROM knowledge ORDER BY id")] == before
