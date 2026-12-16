"""Offline deployment policy tests; no services, sockets, or model calls."""
from contextlib import contextmanager
import sqlite3

import pytest

from src import db, deploy


@pytest.fixture
def gate(monkeypatch):
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.executescript("""
        CREATE TABLE projects(id INTEGER PRIMARY KEY, kind TEXT);
        CREATE TABLE dispatch_runs(id INTEGER PRIMARY KEY, project_id INTEGER, auto_deploy INTEGER);
        CREATE TABLE deploy_policies(project_id INTEGER, auto_deploy INTEGER, expires_at TEXT, scope TEXT, revoked INTEGER);
        CREATE TABLE deploy_runs(id INTEGER PRIMARY KEY, status TEXT, authorized_by TEXT,
          step_index INTEGER, steps_json TEXT, evidence_json TEXT);
        INSERT INTO projects VALUES(1, 'formal'), (2, 'formal'), (3, 'test');
        INSERT INTO dispatch_runs VALUES(10,1,0), (11,1,1), (30,3,1);
        INSERT INTO deploy_policies VALUES(1,1,'','run:11',0), (3,1,'','run:30',0);
        INSERT INTO deploy_runs VALUES(101,'running','dispatch:11',0,'[]','{}');
    """)

    @contextmanager
    def memory_db():
        yield con

    monkeypatch.setattr(db, "db", memory_db)
    try:
        yield con
    finally:
        con.close()


def test_unchecked_does_not_inherit_project_policy(gate):
    gate.execute("UPDATE deploy_policies SET scope='project' WHERE project_id=1")
    assert deploy.dispatch_authorization(gate, 10) == ""
    assert deploy.dispatch_authorization(gate, 11) == "dispatch:11"


def test_test_project_does_not_auto_deploy(gate):
    assert deploy.dispatch_authorization(gate, 30) == ""


@pytest.mark.parametrize("change", ["revoked=1", "expires_at='2000-01-01T00:00:00+00:00'", "scope='run:10'"])
def test_expired_revoked_and_wrong_scope_do_not_auto_deploy(gate, change):
    gate.execute("UPDATE deploy_policies SET " + change + " WHERE project_id=1")
    assert deploy.dispatch_authorization(gate, 11) == ""


def test_revision_requires_original_project_permission(gate):
    assert deploy.dispatch_authorization(gate, 11, 2) == ""
    gate.execute("INSERT INTO deploy_policies VALUES(2,1,'','project',0)")
    assert deploy.dispatch_authorization(gate, 11, 2) == "dispatch:11"


@pytest.mark.parametrize("auth", ["", "dispatch:11"])
def test_publish_step_pauses_without_current_approval(gate, monkeypatch, auth):
    assert deploy.dispatch_authorization(gate, 11) == "dispatch:11"
    gate.execute("UPDATE deploy_policies SET revoked=1 WHERE project_id=1")
    def must_not_publish(*args):
        pytest.fail("production deploy step must not run without current authorization")

    monkeypatch.setattr(deploy, "deploy_step", must_not_publish)
    deploy._execute(101, {"kind":"static", "project_id":1}, None, {}, [], {},
                    deploy.STEPS.index("deploy"), auth)
    row = gate.execute("SELECT status,authorized_by,step_index FROM deploy_runs WHERE id=101").fetchone()
    assert tuple(row) == ("awaiting_authorization", "", deploy.STEPS.index("deploy"))


def test_manual_authorize_starts_once_from_step_zero(monkeypatch,tmp_path):
    import asyncio
    import anyio.to_thread
    import httpx
    from src import main

    monkeypatch.setattr(db,"DB",tmp_path/"authorization-test.sqlite")
    monkeypatch.setenv("ONE_TOKEN","synthetic-gate-test")
    db.init()
    with db.db() as c:
        pid=c.execute("INSERT INTO projects(name,goal) VALUES('测试','测试')").lastrowid
        target=c.execute("INSERT INTO deploy_targets(project_id,kind,name,slug,port,target_path) VALUES(?, 'static','站点','demo',49022,?)",
                         (pid,str(tmp_path/"target"))).lastrowid
        run,_=deploy.insert_run(c,target,hold=True)
        assert c.execute("SELECT step_index FROM deploy_runs WHERE id=?",(run,)).fetchone()[0]==0

    starts=[]
    class FakeThread:
        def __init__(self,target,args,daemon):
            self.target=target
            self.args=args
        def start(self):
            starts.append(self.args)

    monkeypatch.setattr(main.threading,"Thread",FakeThread)
    async def inline(fn,*args,**kwargs):
        return fn(*args)
    monkeypatch.setattr(anyio.to_thread,"run_sync",inline)

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://testserver") as client:
            url=f"/api/projects/{pid}/deploys/runs/{run}/authorize"
            assert (await client.post(url,json={})).status_code==401
            client.headers["X-One-Token"]="synthetic-gate-test"
            assert (await client.post(url,json={})).status_code==200
            assert (await client.post(url,json={})).status_code==409
    asyncio.run(check())
    assert starts==[(run,0,"user")]
