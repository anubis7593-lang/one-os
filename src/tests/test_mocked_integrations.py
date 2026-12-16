"""Offline n8n contracts. No live endpoints, service settings or model calls."""
from contextlib import nullcontext
from io import BytesIO
import json
import sqlite3
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from fastapi import HTTPException
from src import automation, conflict, db, iteration_seed, main, n8n_client, recruit


class TestMockedIntegrations(unittest.TestCase):
    def setUp(self):
        # Use real migrations, but no host database, seed files or runtime secrets.
        self.c = c = sqlite3.connect(":memory:")
        self.addCleanup(c.close)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        self.stub(db, "db", return_value=nullcontext(c))
        with patch.object(conflict, "seed_all"), patch.object(recruit, "seed_recruit_data"), \
                patch.object(iteration_seed, "seed_iteration_records"):
            db.init()
        c.execute("INSERT INTO projects(id,name,goal) VALUES (42,'offline','test')")
        c.execute("INSERT INTO n8n_links(project_id,workflow_id) VALUES (42,'demo')")
        self.stub(automation.dispatch, "read_budget", return_value={"used": 0, "total": 99})
        self.stub(automation.dispatch, "project_budget",
                  return_value={"used": 0, "budget_total": 99, "remaining": 99})
        self.config = self.stub(n8n_client, "config", return_value=("https://offline.invalid", ""))
        self.http = self.stub(n8n_client.urllib.request, "urlopen",
                              side_effect=AssertionError("no network in this test"))

    def stub(self, target, name, **kwargs):
        handle = patch.object(target, name, **kwargs)
        self.addCleanup(handle.stop)
        return handle.start()

    def test_gate_idempotency_binding_does_not_change_owner(self):
        self.c.execute("INSERT INTO projects(id,name,goal) VALUES (43,'other','test')")
        self.c.execute("INSERT INTO n8n_links(project_id,workflow_id) VALUES (43,'other-demo')")
        first = automation.gate_check(self.c, 42, "demo", "same-key")
        with self.assertRaisesRegex(ValueError, "幂等键与项目或工作流不匹配"):
            automation.gate_check(self.c, 43, "other-demo", "same-key")
        repeat = automation.gate_check(self.c, 42, "demo", "same-key")
        self.assertEqual(repeat["run_no"], first["run_no"])
        self.http.assert_not_called()

    def test_trigger_run_requires_matching_project_before_client_creation(self):
        self.c.execute("INSERT INTO projects(id,name,goal) VALUES (43,'other','test')")
        gate = automation.gate_check(self.c, 42, "demo", "same-key")
        self.stub(main, "db", return_value=nullcontext(self.c))
        client = self.stub(main, "_n8n_client", side_effect=AssertionError("unexpected n8n client"))
        with self.assertRaises(HTTPException) as error:
            main.auto_trigger(gate["run_no"], main.AutoTrigger(project_id=43, workflow_id="demo"))
        self.assertEqual(error.exception.status_code, 404)
        self.assertEqual(automation.get_run(self.c, gate["run_no"])["status"], "pending")
        client.assert_not_called()

    def test_unconfigured_or_schedule_does_not_send(self):
        with self.assertRaises(n8n_client.N8nNotConfigured):
            n8n_client.Client()
        client = n8n_client.Client(key="mock-only")
        plan = n8n_client.gated_automation_workflow("example", "https://local.invalid", 42, "schedule")
        with self.assertRaisesRegex(n8n_client.N8nError, "no_webhook_trigger"):
            client.trigger_webhook(plan)
        self.http.assert_not_called()

    def test_template_matches_gate_and_terminal_state(self):
        plan = n8n_client.gated_automation_workflow("example", "https://local.invalid", 42)
        decision = next(node for node in plan["nodes"] if node["type"] == "n8n-nodes-base.if")
        rule = decision["parameters"]["conditions"]["conditions"][0]
        self.assertIn("$json.action", rule["leftValue"])
        gate = automation.gate_check(self.c, 42, "demo", "sample-1")
        run = gate["run_no"]
        self.assertEqual(gate["decision"], "allow")
        again = automation.gate_check(self.c, 42, "demo", "sample-1")
        self.assertEqual((again["decision"], again["action"], again["run_no"]),
                         ("duplicate", rule["rightValue"], run))
        with self.assertRaises(ValueError):
            automation.complete_run(self.c, run, "success", " ")
        self.assertEqual(automation.get_run(self.c, run)["status"], "pending")
        automation.complete_run(self.c, run, "success", "offline fixture only", "fixture-1")
        replay = automation.gate_check(self.c, 42, "demo", "sample-1")
        self.assertEqual((replay["decision"], replay["action"]), ("duplicate", "stop"))
        self.assertEqual(len(automation.list_runs(self.c, 42)), 1)
        self.assertEqual(self.c.execute("SELECT COUNT(*) FROM n8n_events").fetchone()[0], 1)
        self.http.assert_not_called()

    def test_high_risk_waits_and_cannot_complete_without_confirmation(self):
        gate = automation.gate_check(self.c, 42, "demo", "draft", risk="high")
        self.assertEqual((gate["decision"], gate["action"]), ("needs_confirm", "stop"))
        with self.assertRaises(ValueError):
            automation.complete_run(self.c, gate["run_no"], "success", "offline fixture only")
        self.assertEqual(automation.get_run(self.c, gate["run_no"])["status"], "awaiting_confirm")
        self.http.assert_not_called()

    def test_over_budget_and_emergency_stop_are_not_executable(self):
        denied = automation.gate_check(self.c, 42, "demo", "over", estimated_tokens=100)
        self.assertEqual((denied["decision"], denied["action"]), ("deny", "stop"))
        automation.set_emergency_stop(self.c, True)
        stopped = automation.gate_check(self.c, 42, "demo", "stopped")
        self.assertEqual((stopped["decision"], stopped["action"]), ("deny", "stop"))
        self.http.assert_not_called()

    def test_webhook_request_preserves_idempotency_and_reports_http_failure(self):
        plan = n8n_client.gated_automation_workflow("example", "https://local.invalid", 42)
        client = n8n_client.Client(key="mock-only")
        payload = {"run_no": "fixture-3", "idempotency_key": "draft-3"}
        self.http.side_effect = HTTPError("https://offline.invalid", 503, "offline", {}, BytesIO(b"retry later"))
        code, body = client.trigger_webhook(plan, payload)
        self.assertEqual((code, body), (503, "retry later"))
        self.http.assert_called_once()
        request = self.http.call_args[0][0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), payload)
        self.assertTrue(request.full_url.startswith("https://offline.invalid/webhook/"))
        self.assertNotIn("x-n8n-api-key", {k.lower() for k, _ in request.header_items()})
