"""Recruitment is organization-scoped, not data for business project #2."""
import asyncio
import os
import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from src import db, main, recruit


CANDIDATE = "local/candidate"
ASSESSOR = "local/examiner"
PRODUCER = "local/producer"
MODELS = [CANDIDATE, ASSESSOR, PRODUCER]


class RecruitmentScopeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(db, "DB", Path(tmp) / "scope.db"))
        self.enterContext(patch.dict(os.environ, {
            "ONE_TOKEN": "recruit-isolation-fixture",
            "ONE_CALLS_FILE": str(Path(tmp) / "calls.jsonl"),
        }))
        self.enterContext(patch.object(db, "read_global_budget", return_value={"total": 1000}))
        self.enterContext(patch.object(recruit.conflict, "catalog", return_value=[]))
        self.enterContext(patch.object(recruit.conflict, "seed_all"))
        self.enterContext(patch.object(recruit, "seed_recruit_data"))
        self.enterContext(patch.object(recruit, "role_map", return_value={}))
        self.enterContext(patch.object(recruit, "load_catalog", return_value={"models": MODELS}))
        db.init()
        with db.db() as c:
            self.assertEqual(c.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 0)
            self.need = recruit.file_need(c, "tech", recruit.DEPTS["tech"][0],
                                          "replacement", "isolated fixture", "")
            c.execute("INSERT INTO recruit_screenings(need_id,model_id,basis) VALUES(?,?,?)",
                      (self.need, CANDIDATE, "local fixture"))
            self.exam = recruit.create_exam(c, self.need, CANDIDATE, "task", "criteria")
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app, raise_app_exceptions=False),
            base_url="http://testserver", headers={"X-One-Token": os.environ["ONE_TOKEN"]},
        ))

    async def result(self, kind, ref, examiner=ASSESSOR, expected=200):
        response = await self.client.post(f"/api/recruit/{kind}/{ref}/result", json={
            "result": "pass", "evidence": f"sensitive-{kind}",
            "assessor_model_id": examiner, "producer_model_id": PRODUCER, "tokens_used": 0,
        })
        self.assertEqual(response.status_code, expected, response.text)

    async def test_full_hiring_flow_without_any_project(self):
        for examiner in (CANDIDATE, PRODUCER):
            await self.result("exams", self.exam, examiner, 422)
        await self.result("exams", self.exam)
        await self.result("exams", self.exam, expected=422)
        base = f"/api/recruit/needs/{self.need}"
        appointment = {"model_id": CANDIDATE, "new_state": "primary"}
        response = await self.client.post(base + "/assign", json=appointment)
        self.assertEqual(response.status_code, 422)
        response = await self.client.post(base + "/trials", json={"candidate_model_id": CANDIDATE})
        self.assertEqual(response.status_code, 201, response.text)
        trial = response.json()["id"]
        await self.result("trials", trial, CANDIDATE, 422)
        await self.result("trials", trial)
        await self.result("trials", trial, expected=422)
        response = await self.client.post(base + "/assign", json=appointment)
        self.assertEqual(response.status_code, 200, response.text)
        response = await self.client.post("/api/recruit/assessments", json={
            "model_id": CANDIDATE, "dept": "tech", "position": recruit.DEPTS["tech"][0],
            "kind": "manager", "assessor_model_id": ASSESSOR,
            "guidance": "a", "problem_solving": "b", "error_finding": "c",
            "error_correction": "d", "verdict": "good", "detail": "sensitive-assessment",
        })
        self.assertEqual(response.status_code, 201, response.text)
        snapshot = (await self.client.get("/api/recruit/overview")).json()
        self.assertEqual(snapshot["needs"][0]["status"], "assigned")
        self.assertEqual(snapshot["assignments"][0]["new_state"], "primary")
        self.assertEqual(snapshot["assessments"][0]["detail"], "sensitive-assessment")
        for kind in ("exams", "trials"):
            self.assertEqual(snapshot["needs"][0][kind][0]["evidence"], f"sensitive-{kind}")
        with db.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM knowledge").fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM events WHERE project_id IS NULL").fetchone()[0], 4)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM events WHERE body LIKE '%sensitive-%'").fetchone()[0], 0)
            self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])

    async def test_existing_project_two_is_not_the_recruitment_archive(self):
        with db.db() as c:
            c.executemany("INSERT INTO projects(id,name,goal) VALUES (?,?,?)",
                          [(2, "unrelated", ""), (3, "another project", "")])
        await self.result("exams", self.exam)
        for project in (2, 3):
            response = await self.client.get(f"/api/projects/{project}")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["knowledge"], [])
            self.assertEqual(response.json()["events"], [])
            self.assertNotIn("sensitive-exams", response.text)

    async def _simultaneous_results(self, kind, ref):
        # Both handlers have read a pending row before either can write.
        rendezvous = threading.Barrier(2, timeout=3)
        check = recruit.check_assessor

        def synchronized_check(*args, **kwargs):
            rendezvous.wait()
            return check(*args, **kwargs)

        async def send(verdict):
            response = await self.client.post(f"/api/recruit/{kind}/{ref}/result", json={
                "result": verdict, "evidence": "source-" + verdict,
                "assessor_model_id": ASSESSOR, "producer_model_id": PRODUCER,
            })
            return verdict, response.status_code

        with patch.object(recruit, "check_assessor", synchronized_check):
            replies = await asyncio.gather(send("pass"), send("fail"))
        self.assertEqual(sorted(code for _, code in replies), [200, 422])
        winner = next(verdict for verdict, code in replies if code == 200)
        current = (await self.client.get("/api/recruit/overview")).json()["needs"][0][kind][0]
        self.assertEqual(current["result"], winner)
        self.assertEqual(current["evidence"], "source-" + winner)
        with db.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM recruit_checks WHERE kind=? AND ref_id=?",
                                       (kind[:-1], ref)).fetchone()[0], 1)

    async def test_concurrent_exam_result_does_not_overwrite_evidence(self):
        await self._simultaneous_results("exams", self.exam)

    async def test_concurrent_trial_result_does_not_overwrite_evidence(self):
        await self.result("exams", self.exam)
        with db.db() as c:
            ref = recruit.create_trial(c, self.need, CANDIDATE)
        await self._simultaneous_results("trials", ref)

    async def test_interim_appointments_do_not_require_an_archive_project(self):
        with db.db() as c:
            for dept, position in recruit.INTERIM_DIRECTORS:
                c.execute("INSERT INTO employees(dept,position,model,model_id,state) "
                          "VALUES (?,?,'local/old','local/old','primary')", (dept, position))
            with patch.object(recruit, "_reseed_post_pool"):
                changes = recruit.apply_interim_directors(c, {})
            self.assertTrue(all(ch["changed"] for ch in changes))
            self.assertEqual(c.execute("SELECT COUNT(*) FROM events WHERE project_id IS NULL").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 0)
