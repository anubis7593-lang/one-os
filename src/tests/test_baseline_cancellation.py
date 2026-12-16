"""Offline regression checks for the real workspace, dispatch flags and test runner."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from src import db, engine


class BaselineCancellation(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        source = self.root / "source"
        (source / "src/tests").mkdir(parents=True)
        (source / "src/tests/test_old.py").write_text("def test_old(): pass\n")
        for p in (
            patch.dict(os.environ, {"HOME": tmp.name, "PATH": os.environ["PATH"],
                                    "ONE_OS_ROOT": str(source)}, clear=True),
            patch.object(engine, "_deploy_root", return_value=self.root / "deploy"),
            patch.object(db, "DB", self.root / "one.db"),
        ):
            p.start()
            self.addCleanup(p.stop)
        db.init()
        with db.db() as c:
            c.execute("INSERT INTO projects(id,name,goal) VALUES(1,'fixture','fixture')")
            c.execute("INSERT INTO tasks(id,project_id,dept,title) VALUES(1,1,'test','test')")
            c.execute("INSERT INTO dispatch_runs(id,project_id,instruction) VALUES(1,1,'test')")
        self.job = engine.Job(1)
        self.cache = self.root / "deploy/.engine-cache"

    def command(self, script):
        return patch.object(engine, "_pytest_cmd", return_value=[
            sys.executable, "-I", "-B", "-c", script, str(db.DB), str(self.root)])

    def check_stop(self, sql):
        # The live child, not a mocked cancellation callback, changes a real
        # dispatch flag in the temporary SQLite DB, then waits to be stopped.
        with self.command(f"""
import os, sqlite3, sys, time
from pathlib import Path
Path(sys.argv[2], "pid").write_text(str(os.getpid()))
with sqlite3.connect(sys.argv[1]) as c:
    c.execute({sql!r})
time.sleep(6)
"""), self.assertRaises(engine.Stop) as caught:
            start = time.monotonic()
            engine.prepare_workspace(self.job, {"target": "self"})
        self.assertEqual(caught.exception.status, "cancelled")
        self.assertLess(time.monotonic() - start, 4)
        pid = int((self.root / "pid").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)  # The parent must have reaped its child.
        self.assertFalse(self.job.state.get("ws_ready"))
        self.assertFalse(self.job.state_path.exists())
        self.assertFalse(list(self.cache.glob("baseline-*.json")))

    def test_user_cancel_while_running(self):
        self.check_stop("UPDATE dispatch_runs SET status='cancelled' WHERE id=1")

    def test_emergency_stop_while_running(self):
        self.check_stop("INSERT OR REPLACE INTO system_flags(key,value) VALUES('emergency_stop','1')")

    def test_cancel_at_exit_not_cached(self):
        def just_finished(*args, **kwargs):
            with db.db() as c:
                c.execute("UPDATE dispatch_runs SET status='cancelled' WHERE id=1")
            return 0, [], "1 passed", ""
        with patch.object(engine, "run_tests", just_finished), self.assertRaises(engine.Stop):
            engine.prepare_workspace(self.job, {"target": "self"})
        self.assertFalse(self.cache.exists())
        self.assertFalse(self.job.state.get("ws_ready"))

    def test_completed_failure_is_cached_and_reused(self):
        with self.command("print('FAILED test_old.py::test_old - example'); print('1 failed'); exit(1)"):
            engine.prepare_workspace(self.job, {"target": "self"})
        cached, = self.cache.glob("baseline-*.json")
        self.assertEqual(json.loads(cached.read_text()),
                         {"failed": ["test_old.py::test_old"], "summary": "1 failed"})
        self.job.state = {}
        with patch.object(engine, "run_tests", side_effect=AssertionError("unexpected rerun")):
            engine.prepare_workspace(self.job, {"target": "self"})
        self.assertTrue(self.job.state["ws_ready"])
        self.assertEqual(self.job.state["baseline_failed"], ["test_old.py::test_old"])

    def test_nonjob_call_and_timeout_keep_the_old_contract(self):
        with self.command("print('1 passed')"):
            self.assertEqual(engine.run_tests(self.root, []), (0, [], "1 passed", "1 passed\n"))
        with self.command("import time; time.sleep(6)"), patch.object(engine, "TEST_TIMEOUT_S", 0):
            self.assertEqual(engine.run_tests(self.root, [], cancel_check=self.job.cancel_requested),
                             (1, ["<timeout>"], "测试超时（0 秒）", ""))
