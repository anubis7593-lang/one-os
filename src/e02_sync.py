"""Project-local E02 observations. No retries, dispatch, rule or strike changes."""

import json

from . import evolution


def _json_object(raw):
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def is_sync_template(definition_json):
    """Match the stored HTTP target, not a user-editable name."""
    definition = _json_object(definition_json)
    nodes = definition.get("nodes")
    if not isinstance(nodes, list):
        return False
    for node in nodes:
        if not isinstance(node, dict) or node.get("type") != "n8n-nodes-base.httpRequest":
            continue
        params = node.get("parameters")
        if not isinstance(params, dict) or str(params.get("method")).upper() != "POST":
            continue
        url = params.get("url")
        if not isinstance(url, str):
            continue
        path = url.partition("?")[0].partition("#")[0].rstrip("/")
        if path.endswith("/api/evolution/e02/sync-failures"):
            return True
    return False


def record_receipt(c, run, result):
    """Same transaction as sync_failures. Never trust counts from /complete."""
    receipt = {"run_id": run["id"], "run_no": run["run_no"], "attempts": run["attempts"],
               "recorded": result["recorded"], "already_known": result["already_known"],
               "stopped": len(result["stopped"])}
    c.execute("INSERT INTO n8n_events(project_id,kind,workflow_id,detail) VALUES(?,'e02_sync',?,?)",
              (run["project_id"], run["workflow_id"], json.dumps(receipt)))


def verify_receipt(c, template, data):
    """Read only the latest execution, gated run and server-produced counts."""
    pid, wid = template["project_id"], template["source_workflow_id"]
    executions = data.get("data") if isinstance(data, dict) else None
    ex = executions[0] if isinstance(executions, list) and len(executions) == 1 else None
    if (not isinstance(ex, dict) or ex.get("status") != "success" or ex.get("error")
            or ex.get("finished", True) is not True or data.get("error")):
        raise ValueError("E02 待验证：来源工作流最近一次执行未确认成功。")
    eid = ex.get("id")
    if (type(eid) not in (str, int) or not eid or str(eid).strip() != str(eid)
            or type(ex.get("workflowId")) not in (str, int) or str(ex["workflowId"]) != wid):
        raise ValueError("E02 待验证：缺少执行号或来源工作流不匹配。")

    # The scheduled draft uses $execution.id as the gate idempotency key.
    # An unrelated/custom key cannot establish this binding; do not guess.
    run = c.execute("""
        SELECT r.* FROM n8n_runs r JOIN n8n_links l
        ON l.project_id=r.project_id AND l.workflow_id=r.workflow_id
        WHERE r.project_id=? AND r.workflow_id=? AND r.trigger='automation'
        ORDER BY r.id DESC LIMIT 1
    """, (pid, wid)).fetchone()
    if (not run or run["status"] != "success" or not run["finished"] or not run["run_no"]
            or run["execution_id"] != str(eid) or run["idempotency_key"] != str(eid)
            or _json_object(run["gate_json"]).get("decision") != "allow"):
        raise ValueError("E02 待验证：本项目缺少与该工作流、执行号一致的门禁及成功回写。")
    row = c.execute("SELECT detail FROM n8n_events WHERE project_id=? AND workflow_id=? "
                    "AND kind='e02_sync' ORDER BY id DESC LIMIT 1", (pid, wid)).fetchone()
    proof = _json_object(row["detail"]) if row else {}
    if (proof.get("run_id") != run["id"]
            or proof.get("run_no") != run["run_no"] or proof.get("attempts") != run["attempts"]
            or any(type(proof.get(k)) is not int or proof[k] < 0
                   for k in ("run_id", "attempts", "recorded", "already_known", "stopped"))
            or proof["stopped"] > proof["recorded"] + proof["already_known"]):
        raise ValueError("E02 待验证：本次执行缺少有效的同步回执，须有新增、已知及停止条数。")


# Scope the detector's *input*, not just its output. Several queries use
# ORDER BY id DESC LIMIT 50; otherwise a busy project can hide another's rows.
_SOURCES = ("dispatch_runs", "tasks", "deploy_runs", "review_tests", "project_assignments")
_SCOPED = "WITH " + ", ".join(
    f"{table} AS (SELECT * FROM main.{table} WHERE project_id=?)"
    for table in _SOURCES
) + " "


class _ProjectReads:
    """SQLite view of the source tables for evolution.detect_failures only."""

    def __init__(self, connection, project_id):
        self.connection = connection
        self.bind = (project_id,) * len(_SOURCES)

    def execute(self, sql, args=()):
        if not sql.lstrip().upper().startswith("SELECT "):
            raise ValueError("E02 检测只允许读取记录")
        return self.connection.execute(_SCOPED + sql, self.bind + tuple(args))


def sync_failures(c, project_id):
    """Record a source row once, using the caller's transaction.

    Missing or resolved findings are not automatically retried. Store only
    detector classifications and source IDs, never raw task titles/errors.
    The existing detector's recent-50 limits apply per project/source.
    """
    if type(project_id) is not int or project_id <= 0:
        raise ValueError("项目编号必须为正整数")
    if not c.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
        raise ValueError("项目不存在")

    findings = evolution.detect_failures(_ProjectReads(c, project_id))
    c.execute("""
        CREATE TABLE IF NOT EXISTS e02_failure_observations (
            project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            ref_id INTEGER NOT NULL,
            diagnosis TEXT NOT NULL,
            first_seen TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (project_id, kind, ref_id)
        )
    """)
    recorded = known = 0
    stopped = []
    for finding in findings:
        if finding["project_id"] != project_id:
            continue
        kind, ref = finding["kind"], finding["ref_id"]
        added = c.execute("""
            INSERT INTO e02_failure_observations(project_id, kind, ref_id, diagnosis)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(project_id, kind, ref_id) DO NOTHING
        """, (project_id, kind, ref, finding["diagnosis"])).rowcount
        recorded += added
        known += 1 - added

        # Mirror the actual deployment guard in evolution.execute_auto_rollback;
        # the former broad dispatch three-strike rule was intentionally retired.
        if kind == "dispatch_run" and finding.get("status") == "stopped_budget":
            stopped.append({"kind": kind, "ref_id": ref, "reason": "stopped_budget"})
        elif kind == "deploy_run" and evolution.should_stop(
                c, None, "部署/上线", "部署运行 #%d 部署后判定：rollback" % ref):
            stopped.append({"kind": kind, "ref_id": ref, "reason": "rollback_strike_limit"})
    return {"recorded": recorded, "already_known": known, "stopped": stopped}
