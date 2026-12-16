"""Offline E02 workflow contract. No external requests, models or credentials."""
import json
import shutil
import subprocess
import unittest

from src.n8n_client import e02_sync_workflow


class E02WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = e02_sync_workflow("https://example.test/one/", 17, 3)
        self.nodes = {n["name"]: n for n in self.workflow["nodes"]}

    def test_unbound_draft_requires_header_auth_on_all_three_requests(self):
        self.assertFalse(self.workflow.get("active"))
        requests = [n for n in self.nodes.values() if n["type"].endswith(".httpRequest")]
        self.assertEqual(len(requests), 3)
        for node in requests:
            params = node["parameters"]
            self.assertEqual(params.get("authentication"), "genericCredentialType")
            self.assertEqual(params.get("genericAuthType"), "httpHeaderAuth")
            self.assertNotIn("credentials", node)
            self.assertNotIn("headerParameters", params)

    def test_only_proceed_runs_sync_and_only_validated_result_is_posted(self):
        edges = self.workflow["connections"]
        self.assertEqual(self.workflow["name"], "E02 故障同步（每 3 小时）")
        self.assertEqual(self.nodes["门禁放行？"]["parameters"]["conditions"]
                         ["conditions"][0]["rightValue"], "proceed")
        self.assertEqual([[e["node"] for e in path] for path in edges["门禁放行？"]["main"]],
                         [["同步故障"], ["已停止"]])
        self.assertNotIn("已停止", edges)
        self.assertEqual(self.nodes["同步故障"]["onError"], "continueRegularOutput")
        self.assertTrue(self.nodes["同步故障"]["alwaysOutputData"])
        for origin, target in (("同步故障", "校验同步结果"), ("校验同步结果", "回写结果")):
            self.assertEqual(edges[origin]["main"], [[{"node": target, "type": "main", "index": 0}]])
        self.assertEqual(self.nodes["回写结果"]["parameters"]["jsonBody"], "={{ $json }}")

    @unittest.skipUnless(shutil.which("node"), "node is required to evaluate the template code")
    def test_generated_js_validates_success_and_sanitizes_failure(self):
        # Run the actual code node from the generated draft with synthetic n8n inputs.
        js = self.nodes["校验同步结果"]["parameters"]["jsCode"]
        good = {"recorded": 1, "already_known": 2, "stopped": [
            {"kind": "dispatch_run", "ref_id": 12, "reason": "stopped_budget"}]}
        inputs = [[good], [{"recorded": 0, "already_known": 0, "stopped": []}],
                  [], [{}], [good, good], [{"stopped": []}], [None], ["PRIVATE DETAILS"],
                  [{**good, "error": "PRIVATE DETAILS"}],
                  [{**good, "recorded": -1}], [{**good, "already_known": "2"}],
                  [{**good, "stopped": "PRIVATE DETAILS"}],
                  [{**good, "stopped": [None]}]]
        script = """
const results = JSON.parse(require('fs').readFileSync(0, 'utf8')).map(items => {
  const $input = {all: () => items.map(json => ({json}))};
  const $execution = {id: 108};
  return (() => {
""" + js + """
  })();
});
process.stdout.write(JSON.stringify(results));
"""
        output = subprocess.run(["node", "-e", script], input=json.dumps(inputs),
                                text=True, capture_output=True, check=True, timeout=10)
        results = json.loads(output.stdout)
        self.assertEqual(len(results), len(inputs))
        self.assertNotIn("PRIVATE DETAILS", output.stdout)
        for i, result in enumerate(results):
            self.assertEqual(len(result), 1)
            body = result[0]["json"]
            self.assertEqual(body["execution_id"], "108")
            self.assertEqual(body["status"], "success" if i < 2 else "failed", i)
            self.assertTrue(body["evidence"])
        self.assertIn("新增 1 条，已知 2 条，已有停止状态 1 条", results[0][0]["json"]["evidence"])
