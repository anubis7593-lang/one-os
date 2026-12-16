"""Offline, in-memory E02 sync regression tests with the real detector."""
from contextlib import nullcontext
import sqlite3
import unittest
from unittest.mock import patch

from src import conflict, db, evolution, iteration_seed, recruit
from src.e02_sync import sync_failures


class TestE02Sync(unittest.TestCase):
    def setUp(self):
        self.c = c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        with patch.object(db, "db", return_value=nullcontext(c)), \
                patch.object(conflict, "seed_all"), patch.object(recruit, "seed_recruit_data"), \
                patch.object(iteration_seed, "seed_iteration_records"):
            db.init()
        c.executemany("INSERT INTO projects(id,name,goal) VALUES (?, 'offline', 'test')",
                      [(7,), (8,)])
        c.commit()

    def run_failure(self, project_id, status="failed"):
        return self.c.execute("""
            INSERT INTO dispatch_runs(project_id, instruction, status, error)
            VALUES (?, 'offline', ?, 'timeout: private fixture text')
        """, (project_id, status)).lastrowid

    def test_project_filter_precedes_detector_limit(self):
        own = self.run_failure(7)
        for _ in range(51):
            self.run_failure(8)
        self.assertEqual(sync_failures(self.c, 7),
                         {"recorded": 1, "already_known": 0, "stopped": []})
        row = self.c.execute("SELECT * FROM e02_failure_observations").fetchone()
        self.assertEqual((row["project_id"], row["ref_id"]), (7, own))
        self.assertNotIn("private fixture text", str(dict(row)))
        self.assertEqual(sync_failures(self.c, 7),
                         {"recorded": 0, "already_known": 1, "stopped": []})
        self.assertEqual(sync_failures(self.c, 8)["recorded"], 50)

    def test_typed_identity_stale_assignment_and_budget_stop_are_read_only(self):
        c = self.c
        run = self.run_failure(7, "stopped_budget")
        c.execute("INSERT INTO tasks(id, project_id, dept, title, status) "
                  "VALUES (?,7,'tech','offline','blocked')", (run,))
        c.execute("INSERT INTO project_assignments(run_id,project_id,model_id) VALUES (?,7,'demo')", (run,))
        c.execute("INSERT INTO review_tests(project_id,task_id,version,status) VALUES (7,?,'demo','error')",
                  (run,))
        self.run_failure(8, "stopped_budget")
        result = sync_failures(c, 7)
        self.assertEqual(result["recorded"], 4)
        self.assertEqual(result["stopped"],
                         [{"kind": "dispatch_run", "ref_id": run, "reason": "stopped_budget"}])
        self.assertEqual(sync_failures(c, 7)["already_known"], 4)
        self.assertEqual(c.execute("SELECT status FROM project_assignments").fetchone()[0], "active")
        self.assertEqual(c.execute("SELECT count(*) FROM evolution_fixes").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT count(*) FROM iteration_records").fetchone()[0], 0)

    def test_existing_rollback_stop_is_reported_without_increasing_strikes(self):
        c = self.c
        c.execute("INSERT INTO deploy_targets(id,project_id,kind,name,slug,port,target_path) "
                  "VALUES (9,7,'static','demo','demo',1,'offline')")
        c.execute("INSERT INTO deploy_runs(id,project_id,target_id,status) VALUES (4,7,9,'failed')")
        key = ("部署/上线", "部署运行 #4 部署后判定：rollback")
        for _ in range(2):
            evolution.record_failure(c, *key, "fixture", version="v0", version_no=0)
        for _ in range(4):
            self.assertEqual(sync_failures(c, 7)["stopped"], [])
        self.assertEqual(evolution.failure_strikes(c, None, *key), 2)
        evolution.record_failure(c, *key, "fixture", version="v0", version_no=0)
        self.assertEqual(sync_failures(c, 7), {
            "recorded": 0, "already_known": 1,
            "stopped": [{"kind": "deploy_run", "ref_id": 4, "reason": "rollback_strike_limit"}],
        })
        self.assertEqual(evolution.failure_strikes(c, None, *key), 3)
        self.assertEqual(sync_failures(c, 8)["stopped"], [])

    def test_invalid_project_rejected_and_caller_can_roll_back(self):
        for project in (None, False, "7", -1, 0, 999):
            with self.subTest(project=project), self.assertRaises(ValueError):
                sync_failures(self.c, project)
        self.run_failure(7)
        self.c.commit()
        self.assertEqual(sync_failures(self.c, 7)["recorded"], 1)
        self.c.rollback()
        self.assertEqual(sync_failures(self.c, 7)["recorded"], 1)
        self.assertEqual(sync_failures(self.c, 8),
                         {"recorded": 0, "already_known": 0, "stopped": []})
