"""Server-side n8n public API v1 client (n8n 2.8.4).
API surface verified 2026-12-01 from the live instance's own
/api/v1/openapi.yml (spec version 1.1.1):
  GET/POST /api/v1/workflows, GET/PUT/DELETE /api/v1/workflows/{id},
  POST /api/v1/workflows/{id}/activate|deactivate,
  GET/PUT /api/v1/workflows/{id}/tags,
  GET /api/v1/executions (+?status&workflowId&projectId),
  GET/DELETE /api/v1/executions/{id}, POST /api/v1/executions/{id}/retry,
  GET/POST /api/v1/tags, GET/POST /api/v1/projects.
There is NO run/execute endpoint in this version: a workflow runs only
through its Webhook trigger node (POST /webhook/<path>) or its own
schedule trigger. trigger_webhook() implements the webhook path and
raises N8nError('no_webhook_trigger') when the workflow has none.
The API key lives ONLY in the server backend (env var N8N_API_KEY or
/root/one-os/.env, mode 0600). It is never logged and never returned
to the browser.
"""
import json, os, time, uuid
from pathlib import Path
from urllib.parse import quote
import urllib.request
import urllib.error


class N8nError(Exception):
    pass


class N8nNotConfigured(N8nError):
    pass


def _env_file_values():
    p = Path(os.getenv("ONE_N8N_ENV_FILE", "/root/one-os/.env"))
    vals = {}
    try:
        for raw in p.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            vals[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return vals


def config():
    vals = _env_file_values()
    base = os.getenv("N8N_BASE_URL", "") or vals.get("N8N_BASE_URL", "") or "http://127.0.0.1:5678"
    key = os.getenv("N8N_API_KEY", "") or vals.get("N8N_API_KEY", "")
    return base.rstrip("/"), key


def _req(method, path, key, base, body=None, timeout=20):
    url = base + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if key:
        req.add_header("X-N8N-API-KEY", key)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise N8nError("n8n API %s %s -> HTTP %s %s" % (method, path, e.code, detail))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise N8nError("n8n 连接失败：%s" % e)


def _uid():
    return uuid.uuid4().hex


def starter_workflow(name, starter):
    """Build a minimal valid workflow definition for create (name/nodes/
    connections/settings are required by the API). Returns the payload."""
    if starter == "schedule":
        trigger = {"parameters": {"rule": {"interval": [{"field": "hours", "hoursInterval": 1}]}},
                   "id": _uid(), "name": "定时触发", "type": "n8n-nodes-base.scheduleTrigger",
                   "typeVersion": 1.2, "position": [0, 0]}
        tname = "定时触发"
    elif starter == "manual":
        trigger = {"parameters": {}, "id": _uid(), "name": "手动触发",
                   "type": "n8n-nodes-base.manualTrigger", "typeVersion": 1,
                   "position": [0, 0]}
        tname = "手动触发"
    else:
        path = "oneos-" + _uid()[:8]
        trigger = {"parameters": {"httpMethod": "POST", "path": path,
                                  "responseMode": "lastNode", "options": {}},
                   "id": _uid(), "name": "Webhook 触发", "type": "n8n-nodes-base.webhook",
                   "typeVersion": 2, "position": [0, 0], "webhookId": _uid()}
        tname = "Webhook 触发"
    sink = {"parameters": {"assignments": {"assignments": [
        {"id": _uid(), "name": "payload", "type": "string", "value": "={{ $json }}"}]},
        "options": {}},
        "id": _uid(), "name": "处理数据", "type": "n8n-nodes-base.set",
        "typeVersion": 3.4, "position": [240, 0]}
    return {
        "name": name,
        "nodes": [trigger, sink],
        "connections": {tname: {"main": [[{"node": "处理数据", "type": "main", "index": 0}]]}},
        "settings": {"saveExecutionProgress": True, "saveManualExecutions": False,
                     "saveDataErrorExecution": "all", "saveDataSuccessExecution": "all",
                     "executionOrder": "v1", "timezone": "Asia/Shanghai"},
    }


class Client:
    def __init__(self, base=None, key=None):
        b, k = config()
        self.base = (base or b).rstrip("/")
        self.key = key or k
        if not self.key:
            raise N8nNotConfigured("未配置 n8n API Key：请在 n8n 界面（设置 → n8n API）创建密钥后写入服务器后端 /root/one-os/.env（0600），不要写入前端代码")

    def call(self, method, path, body=None, timeout=20):
        return _req(method, path, self.key, self.base, body, timeout)

    def probe(self, timeout=5):
        return self.call("GET", "/api/v1/workflows?limit=1", timeout=timeout)

    def list_workflows(self, limit=100, cursor=None, active=None):
        q = "?limit=%d" % int(limit)
        if cursor:
            q += "&cursor=" + quote(str(cursor), safe="")
        if active is not None:
            q += "&active=" + ("true" if active else "false")
        return self.call("GET", "/api/v1/workflows" + q)

    def get_workflow(self, wid):
        return self.call("GET", "/api/v1/workflows/" + quote(str(wid), safe=""))

    def create_workflow(self, payload):
        return self.call("POST", "/api/v1/workflows", payload)

    def update_workflow(self, wid, payload):
        return self.call("PUT", "/api/v1/workflows/" + quote(str(wid), safe=""), payload)

    def delete_workflow(self, wid):
        return self.call("DELETE", "/api/v1/workflows/" + quote(str(wid), safe=""))

    def activate(self, wid):
        return self.call("POST", "/api/v1/workflows/" + quote(str(wid), safe="") + "/activate", {})

    def deactivate(self, wid):
        return self.call("POST", "/api/v1/workflows/" + quote(str(wid), safe="") + "/deactivate", {})

    def get_workflow_tags(self, wid):
        return self.call("GET", "/api/v1/workflows/" + quote(str(wid), safe="") + "/tags")

    def set_workflow_tags(self, wid, tag_ids):
        return self.call("PUT", "/api/v1/workflows/" + quote(str(wid), safe="") + "/tags", list(tag_ids))

    def list_tags(self):
        return self.call("GET", "/api/v1/tags?limit=100")

    def create_tag(self, name):
        return self.call("POST", "/api/v1/tags", {"name": name})

    def list_executions(self, workflow_id=None, status=None, limit=50, cursor=None):
        q = "?limit=%d" % int(limit)
        if workflow_id:
            q += "&workflowId=" + quote(str(workflow_id), safe="")
        if status:
            q += "&status=" + quote(str(status), safe="")
        if cursor:
            q += "&cursor=" + quote(str(cursor), safe="")
        return self.call("GET", "/api/v1/executions" + q)

    def get_execution(self, eid, include_data=False):
        q = "?includeData=true" if include_data else ""
        return self.call("GET", "/api/v1/executions/" + quote(str(eid), safe="") + q)

    def retry_execution(self, eid):
        return self.call("POST", "/api/v1/executions/" + quote(str(eid), safe="") + "/retry",
                         {"loadLatestVersion": True})

    def list_credentials(self, limit=100):
        """GET /api/v1/credentials — 只返回名称与类型，密钥内容不在响应里
        （n8n 公共 API 2.8.4 如此设计）。用于规则 5 的凭证审计。"""
        return self.call("GET", "/api/v1/credentials?limit=%d" % int(limit))

    @staticmethod
    def webhook_info(workflow):
        """Return {'path','method','node'} for the first Webhook trigger node,
        or None when the workflow has no webhook trigger (it can then only
        run on its own schedule trigger)."""
        for n in (workflow or {}).get("nodes") or []:
            if n.get("type") == "n8n-nodes-base.webhook":
                params = n.get("parameters") or {}
                if params.get("path"):
                    return {"path": params["path"],
                            "method": (params.get("httpMethod") or "POST").upper(),
                            "node": n.get("name")}
        return None

    def trigger_webhook(self, workflow, payload=None, timeout=15):
        """POST the workflow's production webhook. Returns (http_status, text).
        Raises N8nError('no_webhook_trigger') when there is no webhook node."""
        info = self.webhook_info(workflow)
        if not info:
            raise N8nError("no_webhook_trigger")
        if info["method"] not in ("POST", "GET"):
            raise N8nError("webhook 方法不受支持：" + info["method"])
        url = self.base + "/webhook/" + info["path"].lstrip("/")
        data = json.dumps(payload if payload is not None else {}).encode("utf-8")
        req = urllib.request.Request(url, data=data, method=info["method"])
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read().decode("utf-8", "replace")[:2000]
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")[:2000]
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise N8nError("webhook 调用失败：%s" % e)


def gated_automation_workflow(name, base_url, project_id, trigger="webhook"):
    """门禁优先的自动化工作流模板（规则 4 的 n8n 侧落实）。
    链路：触发 → 生成幂等键 → 调 ONE-OS 门禁 → 放行才执行 → 回写结果带证据；
    门禁拒绝/重复时直接停止，不执行、不回写（门禁日志已在 ONE-OS 留痕）。
    IF 判据是门禁响应的 action 字段（proceed/stop），不是 decision：
    端侧（手动触发/auto_trigger）先建 pending 行再调 webhook 时，工作流
    内部门禁拿同一把幂等键得 duplicate（在途）——action=proceed 才会继续，
    旧模板只认 decision == 'allow' 会让这类触发永远走“已停止”（?v=21 潜伏 bug）。
    模板里不含任何密钥：调 ONE-OS 不用密钥（同一台服务器的本地调用，
    与 ONE-OS 其余接口同一套认证）；需要 AI 的步骤不存在——工作流里
    没有任何模型节点，AI 只走 ONE-OS 模型网关（规则 5）。
    trigger: 'webhook'（可从 ONE-OS 按需触发，便于测试）或 'schedule'（每小时）。
    project_id 写死进门禁请求体：一个工作流只属于一个项目。"""
    base = (base_url or "").rstrip("/")
    if trigger == "schedule":
        trig = {"parameters": {"rule": {"interval": [{"field": "hours", "hoursInterval": 1}]}},
                "id": _uid(), "name": "定时触发", "type": "n8n-nodes-base.scheduleTrigger",
                "typeVersion": 1.2, "position": [0, 0]}
        tname = "定时触发"
    else:
        path = "oneos-auto-" + _uid()[:8]
        trig = {"parameters": {"httpMethod": "POST", "path": path,
                               "responseMode": "lastNode", "options": {}},
                "id": _uid(), "name": "Webhook 触发", "type": "n8n-nodes-base.webhook",
                "typeVersion": 2, "position": [0, 0], "webhookId": _uid()}
        tname = "Webhook 触发"
    key_js = ("const inp = $input.first().json;\n"
              "const body = inp.body || inp;\n"
              "const key = body.idempotency_key || $execution.id;\n"
              "return [{json: {idempotency_key: key, payload: body}}];")
    key_node = {"parameters": {"mode": "runOnceForAllItems", "jsCode": key_js},
                "id": _uid(), "name": "生成幂等键", "type": "n8n-nodes-base.code",
                "typeVersion": 2, "position": [240, 0]}
    gate_body = ("={\n  \"project_id\": %d,\n  \"workflow_id\": \"{{ $workflow.id }}\",\n"
                 "  \"idempotency_key\": \"{{ $json.idempotency_key }}\"\n}" % int(project_id))
    gate_node = {"parameters": {"method": "POST", "url": base + "/api/automation/gate",
                                "sendBody": True, "specifyBody": "json", "jsonBody": gate_body,
                                "options": {"response": {"response": {"responseFormat": "json"}}}},
                 "id": _uid(), "name": "门禁", "type": "n8n-nodes-base.httpRequest",
                 "typeVersion": 4.2, "position": [480, 0]}
    if_node = {"parameters": {
        "conditions": {
            "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose"},
            "conditions": [{"id": "cond-allow", "leftValue": "={{ $json.action }}",
                            "rightValue": "proceed",
                            "operator": {"type": "string", "operation": "equals"}}],
            "combinator": "and"},
        "options": {}},
        "id": _uid(), "name": "门禁放行？", "type": "n8n-nodes-base.if",
        "typeVersion": 2.2, "position": [720, 0]}
    work_node = {"parameters": {"assignments": {"assignments": [
        {"id": _uid(), "name": "evidence", "type": "string",
         "value": "={{ '模拟执行完成（无模型调用）：门禁放行，执行 ' + $('门禁').first().json.run_no + '，证据为本条记录' }}"},
        {"id": _uid(), "name": "run_no", "type": "string",
         "value": "={{ $('门禁').first().json.run_no }}"}]},
        "options": {}},
        "id": _uid(), "name": "模拟执行", "type": "n8n-nodes-base.set",
        "typeVersion": 3.4, "position": [960, -80]}
    complete_body = ("={\n  \"status\": \"success\",\n  \"evidence\": \"{{ $json.evidence }}\",\n"
                     "  \"execution_id\": \"{{ $execution.id }}\"\n}")
    complete_node = {"parameters": {"method": "POST",
                                    "url": "=" + base + "/api/automation/runs/{{ $('门禁').first().json.run_no }}/complete",
                                    "sendBody": True, "specifyBody": "json", "jsonBody": complete_body,
                                    "options": {"response": {"response": {"responseFormat": "json"}}}},
                     "id": _uid(), "name": "回写结果", "type": "n8n-nodes-base.httpRequest",
                     "typeVersion": 4.2, "position": [1200, -80]}
    stop_node = {"parameters": {"assignments": {"assignments": [
        {"id": _uid(), "name": "stopped", "type": "string",
         "value": "={{ '门禁未放行，已停止：' + $json.decision + '（' + ($json.reason || '') + '）' }}"}]},
        "options": {}},
        "id": _uid(), "name": "已停止", "type": "n8n-nodes-base.set",
        "typeVersion": 3.4, "position": [960, 120]}
    nodes = [trig, key_node, gate_node, if_node, work_node, complete_node, stop_node]
    connections = {
        tname: {"main": [[{"node": "生成幂等键", "type": "main", "index": 0}]]},
        "生成幂等键": {"main": [[{"node": "门禁", "type": "main", "index": 0}]]},
        "门禁": {"main": [[{"node": "门禁放行？", "type": "main", "index": 0}]]},
        "门禁放行？": {"main": [[{"node": "模拟执行", "type": "main", "index": 0}],
                              [{"node": "已停止", "type": "main", "index": 0}]]},
        "模拟执行": {"main": [[{"node": "回写结果", "type": "main", "index": 0}]]},
    }
    return {
        "name": name,
        "nodes": nodes,
        "connections": connections,
        "settings": {"saveExecutionProgress": True, "saveManualExecutions": False,
                     "saveDataErrorExecution": "all", "saveDataSuccessExecution": "all",
                     "executionOrder": "v1", "timezone": "Asia/Shanghai"},
    }


def e02_sync_workflow(base_url, project_id, interval_hours=6, name=None):
    """Route 09: E02 故障同步的 n8n 定时模板（只返回模板，不创建工作流）。
    链路：定时触发（默认每 6 小时）→ 生成幂等键 → 调 ONE-OS 门禁 → 放行才执行
    → POST /api/evolution/e02/sync-failures → 校验响应 → 回写结果带证据；
    门禁 action 非 proceed 时直接停止，不回写（门禁日志已在 ONE-OS 留痕）。
    按他的自动化决定：调度走 n8n，不建原生调度器；门禁先行（规则 4）；
    模板里不含任何密钥；没有模型节点，AI 只走 ONE-OS 模型网关（规则 5）。
    project_id 写死进门禁请求体：一个工作流只属于一个项目。
    使用时经 POST /api/evolution/e02/schedule 登记进 n8n_templates
    （verified=0），返回可导入的工作流 JSON；由管理员为三个请求节点绑定
    X-One-Token Header Auth 凭据和项目后单独验证，不创建或激活真实工作流。"""
    base = (base_url or "").rstrip("/")
    trig = {"parameters": {"rule": {"interval": [{"field": "hours", "hoursInterval": int(interval_hours)}]}},
            "id": _uid(), "name": "定时触发", "type": "n8n-nodes-base.scheduleTrigger",
            "typeVersion": 1.2, "position": [0, 0]}
    key_js = ("const inp = $input.first().json;\n"
              "const body = inp.body || inp;\n"
              "const key = body.idempotency_key || $execution.id;\n"
              "return [{json: {idempotency_key: key, payload: body}}];")
    key_node = {"parameters": {"mode": "runOnceForAllItems", "jsCode": key_js},
                "id": _uid(), "name": "生成幂等键", "type": "n8n-nodes-base.code",
                "typeVersion": 2, "position": [240, 0]}
    gate_body = ("={\n  \"project_id\": %d,\n  \"workflow_id\": \"{{ $workflow.id }}\",\n"
                 "  \"idempotency_key\": \"{{ $json.idempotency_key }}\"\n}" % int(project_id))
    gate_node = {"parameters": {"method": "POST", "url": base + "/api/automation/gate",
                                "sendBody": True, "specifyBody": "json", "jsonBody": gate_body,
                                "options": {"response": {"response": {"responseFormat": "json"}}}},
                 "id": _uid(), "name": "门禁", "type": "n8n-nodes-base.httpRequest",
                 "typeVersion": 4.2, "position": [480, 0]}
    if_node = {"parameters": {
        "conditions": {
            "options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose"},
            "conditions": [{"id": "cond-allow", "leftValue": "={{ $json.action }}",
                            "rightValue": "proceed",
                            "operator": {"type": "string", "operation": "equals"}}],
            "combinator": "and"},
        "options": {}},
        "id": _uid(), "name": "门禁放行？", "type": "n8n-nodes-base.if",
        "typeVersion": 2.2, "position": [720, 0]}
    sync_body = ("={{ {project_id: %d, run_no: $('门禁').first().json.run_no, workflow_id: String($workflow.id)} }}"
                 % int(project_id))
    sync_node = {"parameters": {"method": "POST",
                                "url": base + "/api/evolution/e02/sync-failures",
                                "sendBody": True, "specifyBody": "json", "jsonBody": sync_body,
                                "options": {"response": {"response": {"responseFormat": "json"}}}},
                 "id": _uid(), "name": "同步故障", "type": "n8n-nodes-base.httpRequest",
                 "onError": "continueRegularOutput", "alwaysOutputData": True,
                 "typeVersion": 4.2, "position": [960, -80]}
    # A 2xx alone is not evidence. Handle empty/invalid bodies and request
    # failures in one place, without forwarding raw response or error text.
    validate_js = """const items = $input.all();
const r = items.length === 1 && items[0].json;
const count = n => Number.isSafeInteger(n) && n >= 0;
const valid = r && typeof r === 'object' && !('error' in r)
  && count(r.recorded) && count(r.already_known)
  && Array.isArray(r.stopped) && r.stopped.length <= r.recorded + r.already_known
  && r.stopped.every(s => s && count(s.ref_id) && s.ref_id > 0 &&
    ((s.kind === 'dispatch_run' && s.reason === 'stopped_budget') ||
     (s.kind === 'deploy_run' && s.reason === 'rollback_strike_limit')));
const evidence = valid
  ? 'E02 同步完成：新增 ' + r.recorded + ' 条，已知 ' + r.already_known
    + ' 条，已有停止状态 ' + r.stopped.length + ' 条'
  : 'E02 同步请求失败或返回结果不完整，未能确认同步。';
return [{json: {status: valid ? 'success' : 'failed', evidence, execution_id: String($execution.id)}}];"""
    validate_node = {"parameters": {"mode": "runOnceForAllItems", "jsCode": validate_js},
                     "id": _uid(), "name": "校验同步结果", "type": "n8n-nodes-base.code",
                     "typeVersion": 2, "position": [1200, -80]}
    complete_body = "={{ $json }}"
    complete_node = {"parameters": {"method": "POST",
                                    "url": "=" + base + "/api/automation/runs/{{ $('门禁').first().json.run_no }}/complete",
                                    "sendBody": True, "specifyBody": "json", "jsonBody": complete_body,
                                    "options": {"response": {"response": {"responseFormat": "json"}}}},
                     "id": _uid(), "name": "回写结果", "type": "n8n-nodes-base.httpRequest",
                     "typeVersion": 4.2, "position": [1440, -80]}
    for request in (gate_node, sync_node, complete_node):
        request["parameters"].update(authentication="genericCredentialType",
                                     genericAuthType="httpHeaderAuth")
        request["notes"] = "请在 n8n 中绑定 ONE OS 的 X-One-Token Header Auth 凭据，不要把密钥写入模板。"
    stop_node = {"parameters": {"assignments": {"assignments": [
        {"id": _uid(), "name": "stopped", "type": "string",
         "value": "={{ '门禁未放行，已停止：' + $json.decision + '（' + ($json.reason || '') + '）' }}"}]},
        "options": {}},
        "id": _uid(), "name": "已停止", "type": "n8n-nodes-base.set",
        "typeVersion": 3.4, "position": [960, 120]}
    nodes = [trig, key_node, gate_node, if_node, sync_node, validate_node, complete_node, stop_node]
    connections = {
        "定时触发": {"main": [[{"node": "生成幂等键", "type": "main", "index": 0}]]},
        "生成幂等键": {"main": [[{"node": "门禁", "type": "main", "index": 0}]]},
        "门禁": {"main": [[{"node": "门禁放行？", "type": "main", "index": 0}]]},
        "门禁放行？": {"main": [[{"node": "同步故障", "type": "main", "index": 0}],
                              [{"node": "已停止", "type": "main", "index": 0}]]},
        "同步故障": {"main": [[{"node": "校验同步结果", "type": "main", "index": 0}]]},
        "校验同步结果": {"main": [[{"node": "回写结果", "type": "main", "index": 0}]]},
    }
    return {
        "name": name or "E02 故障同步（每 %d 小时）" % int(interval_hours),
        "nodes": nodes,
        "connections": connections,
        "settings": {"saveExecutionProgress": True, "saveManualExecutions": False,
                     "saveDataErrorExecution": "all", "saveDataSuccessExecution": "all",
                     "executionOrder": "v1", "timezone": "Asia/Shanghai"},
    }


def tag_for_project(client, project_id):
    """Best-effort: ensure a tag named oneos-p<id> exists; return its id or
    None. Tag failures must never break workflow creation/linking."""
    name = "oneos-p%d" % int(project_id)
    try:
        tags = client.list_tags()
        items = tags.get("data") if isinstance(tags, dict) else None
        for t in items or []:
            if t.get("name") == name:
                return t.get("id")
        created = client.create_tag(name)
        return created.get("id")
    except Exception:
        return None
