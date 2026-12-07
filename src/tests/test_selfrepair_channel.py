"""Self-repair channel (user order 2026-12-05): 1号 fixes problems
anywhere, no inside/outside distinction. Today the connection is
one-way: 柒 can see the DB, the server, the driver code and the logs,
but 1号 only sees what the dispatch driver puts in its prompt, and it
cannot inspect the platform or repair the driver that runs it. This
candidate builds the channel on the verified E05 engine:

SEE -- evolution.platform_snapshot (read-only) + detect_orphaned_tasks
  (the SEE gap: E02 only lists escalated/blocked tasks, so the 456
  orphaned pending tasks of 2026-12-05 were invisible to every engine).
PROPOSE -- the run picks ONE item from the snapshot and fixes it as
  candidate code + tests, same shape as the autonomous instruction.
VERIFY + DEPLOY -- evolution.check_repair_locks compares a candidate
  build against the service base and refuses it when it touches a
  locked target; run_regression_gate runs the check before any test.
  The six locks (budget caps, keys, permission table, emergency stop,
  deploy authorization, auto-deploy) stay locked even though the
  execution-code lock is open for repair.

Pure-function tests + temp dirs + temp SQLite DBs, no network, no
model calls, zero tokens. The red/green contract follows the v77
lesson: the green run MUST use the candidate's test files.

Evidence used (all real, verified by hand before writing):
- E02/E05 mechanics in evolution.py 53be2344 (2,111 lines): require_enabled
  :262, detect_failures :519, apply_fix :562, _ast_guard :843,
  run_sandbox :874, run_regression_gate :982, differential_diagnose
  :1043, E05_BANNED_MODULES :80, E05_TIMEOUT_S 60, E05_CODE_MAX 20000.
- Budget locks in dispatch.py 66aee744: MAX_BUDGET_TOKENS 500000 :78,
  DEFAULT_BUDGET_TOKENS 150000 :77, create_dispatch clamp :480-481,
  global fit :483-485, project-budget auto-raise :508-510 (the T8
  hole: a resume script raised the cap 50,000 -> 290,000 and burned
  284,751 -- the lock blocks NEW raises, it does not re-litigate the
  shipped line).
- Keys in codex_client.py dddd8518: OHMYGPT_API_KEY :13, RELAY_ENV_FILE
  /root/vega-store/.env :42, key resolution :115-120, model pin :317-318.
- Permission table in db.py 33ecac35: RULE_ENFORCEMENT :427-454.
- Deploy auth in deploy.py: `if not authorized_by:` blocks the deploy
  step; emergency stop in automation.py set_emergency_stop :53-55.
- Prompt injection point: dispatch._build_codex_prompt :1839, round
  header :1696, ground truth :1734, autonomous tag/instance :1661-1682.
- Orphaned-tasks case (parent-verified 2026-12-05 10:18): 834 tasks,
  pending 585, 456 belonging to runs already failed/cancelled; runs
  68 failed / 17 stopped_budget / 3 cancelled / 1 interrupted /
  2 done_partial / 0 fully done.
"""
import hashlib
import json
import re
import sqlite3
from pathlib import Path

import pytest

from src import dispatch
from src import evolution

_platform_snapshot = getattr(evolution, "platform_snapshot", None)
_render_snapshot = getattr(evolution, "render_platform_snapshot", None)
_detect_orphaned = getattr(evolution, "detect_orphaned_tasks", None)
_check_locks = getattr(evolution, "check_repair_locks", None)
_run_gate = getattr(evolution, "run_regression_gate", None)
_codex_snapshot = getattr(dispatch, "_codex_platform_snapshot", None)
_build_prompt = getattr(dispatch, "_build_codex_prompt", None)

_FIX = Path(__file__).resolve().parent
_V77_DISPATCH_MD5 = "7bdce408f780ff02bc1d912bfdf7c465"
_AUTO_CTX = ("自主改进任务 v1，标签 autonomous-self-improve，"
             "实例 /root/inst-v68，隔离环境。")
_PLAIN_CTX = "用户指令：给1号改一个功能：把 ONE-OS 首页改成活的页面。"


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _require_snapshot():
    assert _platform_snapshot is not None, "evolution.platform_snapshot missing"
    assert _render_snapshot is not None, "evolution.render_platform_snapshot missing"


def _require_orphaned():
    assert _detect_orphaned is not None, "evolution.detect_orphaned_tasks missing"


def _require_locks():
    assert _check_locks is not None, "evolution.check_repair_locks missing"


def _require_prompt():
    assert _codex_snapshot is not None, "dispatch._codex_platform_snapshot missing"
    assert _build_prompt is not None, "dispatch._build_codex_prompt missing"


# --- fixture database (the real tables the snapshot/detector read) ------

_SCHEMA = """
CREATE TABLE dispatch_runs (id INTEGER PRIMARY KEY, project_id INTEGER, instruction TEXT, template TEXT, status TEXT, budget_tokens INTEGER, used_tokens INTEGER, auto_deploy INTEGER, deliver_url TEXT, error TEXT, created TEXT, finished TEXT);
CREATE TABLE tasks (id INTEGER PRIMARY KEY, project_id INTEGER, dept TEXT, title TEXT, status TEXT, result TEXT, attempts INTEGER, created TEXT, review_stage TEXT, assignee TEXT, user_confirm TEXT, escalation_rounds INTEGER, stage_fails INTEGER, fail_stage TEXT);
CREATE TABLE project_budgets (project_id INTEGER PRIMARY KEY, budget_total INTEGER, note TEXT, created TEXT, updated TEXT);
CREATE TABLE evolution_settings (engine TEXT PRIMARY KEY, enabled INTEGER, updated TEXT);
CREATE TABLE iteration_records (id INTEGER PRIMARY KEY, version TEXT, version_no INTEGER, category TEXT, title TEXT, kind TEXT, status TEXT, sections_json TEXT, source TEXT, created TEXT);
CREATE TABLE knowledge (id INTEGER PRIMARY KEY, project_id INTEGER, title TEXT, body TEXT, scope TEXT, created TEXT, updated TEXT, status TEXT);
CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, goal TEXT, created TEXT);
CREATE TABLE review_records (id INTEGER PRIMARY KEY, task_id INTEGER, verdict TEXT, evidence TEXT);
CREATE TABLE deploy_runs (id INTEGER PRIMARY KEY, target_id INTEGER, project_id INTEGER, version TEXT, status TEXT, authorized_by TEXT, evidence_json TEXT);
CREATE TABLE review_tests (id INTEGER PRIMARY KEY, task_id INTEGER, status TEXT, verdict TEXT, last_error TEXT);
CREATE TABLE project_assignments (id INTEGER PRIMARY KEY, run_id INTEGER, project_id INTEGER, model_id TEXT, position TEXT, status TEXT, finished TEXT);
CREATE TABLE evolution_sandbox_runs (id INTEGER PRIMARY KEY, kind TEXT, workdir TEXT, status TEXT, summary_json TEXT, evidence_json TEXT);
CREATE TABLE system_flags (key TEXT PRIMARY KEY, value TEXT, updated TEXT);
CREATE TABLE employees (id INTEGER PRIMARY KEY, dept TEXT, position TEXT, model_id TEXT, state TEXT);
CREATE TABLE escalations (id INTEGER PRIMARY KEY, task_id INTEGER);
CREATE TABLE evolution_audits (id INTEGER PRIMARY KEY, engine TEXT, summary_json TEXT, findings_json TEXT, created TEXT);
CREATE TABLE evolution_scores (id INTEGER PRIMARY KEY, model_id TEXT, post TEXT, score REAL);
CREATE TABLE evolution_versions (id INTEGER PRIMARY KEY, version TEXT, manifest_json TEXT, verified INTEGER);
CREATE TABLE evolution_fixes (id INTEGER PRIMARY KEY, kind TEXT, target_type TEXT, target_id INTEGER, diagnosis TEXT, action TEXT, risk TEXT, status TEXT, evidence_json TEXT);
"""


def _fixture_db(tmp_path):
    """A temp file DB seeded with the orphaned-tasks case in miniature
    (run 91's shape: failed run + 6 pending T3-T9, cancelled run + 8
    pending, live running run + 3 pending, a project with no run + 2
    pending). Returns (connection, db_path). The connection has
    row_factory=Row, like the real db() connections."""
    db_path = tmp_path / "one.db"
    c = sqlite3.connect(str(db_path))
    c.row_factory = sqlite3.Row
    c.executescript(_SCHEMA)
    c.executemany("INSERT INTO projects VALUES (?,?,?,?)",
                  [(93, "live-page-proof-89", "x", "2026-12-05"),
                   (94, "live-page-proof-90", "x", "2026-12-05"),
                   (95, "live-page-proof-91", "x", "2026-12-05"),
                   (96, "live-page-proof-92", "x", "2026-12-05"),
                   (97, "orphan-project", "x", "2026-12-05")])
    c.executemany("INSERT INTO dispatch_runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  [(88, 92, "i", "功能上线", "failed", 300000, 239955, 0, "", "r8 fail", "2026-12-05", "2026-12-05"),
                   (89, 93, "i", "功能上线", "failed", 300000, 137162, 0, "", "r89 fail", "2026-12-05", "2026-12-05"),
                   (90, 94, "i", "功能上线", "cancelled", 300000, 0, 0, "", "", "2026-12-05", "2026-12-05"),
                   (91, 95, "i", "功能上线", "failed", 300000, 177468, 0, "", "T2 blocked", "2026-12-05", "2026-12-05"),
                   (92, 96, "i", "功能上线", "running", 300000, 50000, 0, "", "", "2026-12-05", None)])
    _tasks = []
    for i in range(6):
        _tasks.append((828 + i, 95, "tech", "T%d 上线冒烟验证" % (i + 3), "pending", "", 0, "2026-12-05", "", "", "", 0, 0, ""))
    _tasks.append((826, 95, "strategy", "T1 需求", "done", "", 0, "2026-12-05", "", "", "", 0, 0, ""))
    _tasks.append((827, 95, "tech", "T2 实现", "blocked", "", 0, "2026-12-05", "", "", "", 0, 0, ""))
    _tasks.append((834, 95, "quality", "T2 复核", "escalated", "", 2, "2026-12-05", "", "", "", 0, 0, ""))
    for i in range(8):
        _tasks.append((810 + i, 94, "tech", "run90 任务%d" % i, "pending", "", 0, "2026-12-05", "", "", "", 0, 0, ""))
    for i in range(6):
        _tasks.append((800 + i, 93, "tech", "run89 任务%d" % i, "pending", "", 0, "2026-12-05", "", "", "", 0, 0, ""))
    for i in range(3):
        _tasks.append((840 + i, 96, "tech", "run92 任务%d" % i, "pending", "", 0, "2026-12-05", "", "", "", 0, 0, ""))
    for i in range(2):
        _tasks.append((700 + i, 97, "tech", "无 run 任务%d" % i, "pending", "", 0, "2026-12-05", "", "", "", 0, 0, ""))
    c.executemany("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", _tasks)
    c.execute("INSERT INTO iteration_records VALUES (215,'v78',78,'dispatch','run 91 failed','dispatch','failed','{}','system','2026-12-05')")
    c.execute("INSERT INTO knowledge VALUES (78,95,'v78','body','all','2026-12-05','2026-12-05','active')")
    (tmp_path / "one-budget.json").write_text(
        json.dumps({"used": 15748687, "budget": 22000000}), encoding="utf-8")
    c.commit()
    return c, db_path


def _mk_tree(root, files):
    """root: dir; files: {relpath: content}. Creates the tree."""
    root = Path(root)
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def _real_dispatch_text():
    return Path(dispatch.__file__).read_text(encoding="utf-8")


def _cap_base_text():
    """v86 (2026-12-06, 用户令)：the live dispatch.py no longer carries
    MAX_BUDGET_TOKENS (per-run cap removed). Lock tests that need a base
    containing the constant supply their own: the real dispatch text
    with the constant line prepended. The locks checker is unchanged;
    only the fixture material changed."""
    return "MAX_BUDGET_TOKENS = 500000\n" + _real_dispatch_text()


def _v77_dispatch_text():
    return (_FIX / "selfrepair_dispatch_v77.py").read_text(encoding="utf-8")


# --- SEE: orphaned tasks --------------------------------------------------

def test_detect_orphaned_tasks_finds_run_terminal_and_no_run(tmp_path):
    _require_orphaned()
    c, _ = _fixture_db(tmp_path)
    out = _detect_orphaned(c)
    by_reason = {}
    for o in out:
        by_reason.setdefault(o["reason"], []).append(o)
    # 6 (run 91) + 8 (run 90) + 6 (run 89) = 20 run-terminal; 2 no-run.
    assert len(by_reason.get("run-terminal", [])) == 20
    assert len(by_reason.get("no-run", [])) == 2
    assert all(o["run_status"] in ("failed", "cancelled") for o in by_reason["run-terminal"])
    # The live run's tasks are never orphaned, even though older runs died.
    assert not any(o["project_id"] == 96 for o in out)
    # Every orphan carries the evidence needed to act on it.
    assert all(o["task_id"] and o["project_id"] and o["title"] for o in out)


def test_detect_orphaned_tasks_limit_and_live_run_not_orphaned(tmp_path):
    _require_orphaned()
    c, _ = _fixture_db(tmp_path)
    out = _detect_orphaned(c, limit=5)
    assert len(out) == 5
    assert all(o["reason"] == "run-terminal" for o in out)


# --- SEE: platform snapshot ----------------------------------------------

def test_platform_snapshot_counts(tmp_path):
    _require_snapshot()
    c, db_path = _fixture_db(tmp_path)
    code_root = tmp_path / "code"
    code_root.mkdir()
    (code_root / "dispatch.py").write_text(
        "MAX_BUDGET_TOKENS = 500000\n" * 10, encoding="utf-8")
    snap = _platform_snapshot(c, code_root=str(code_root))
    assert snap["runs_by_status"] == {"failed": 3, "cancelled": 1, "running": 1}
    assert snap["tasks_by_status"]["pending"] == 25
    assert snap["tasks_by_status"]["done"] == 1
    assert snap["tasks_by_status"]["blocked"] == 1
    assert snap["orphaned_count"] == 22
    assert len(snap["orphaned_tasks"]) == 22
    assert snap["budget"] == {"used": 15748687, "total": 22000000,
                              "remaining": 6251313, "error": None}
    assert len(snap["known_defects"]) == 1
    assert snap["known_defects"][0]["id"] == 215
    assert snap["e02_failures"] == 5  # 3 failed runs + 1 escalated + 1 blocked
    assert snap["engines_on"] == []
    assert snap["read_only"] is True
    assert snap["dispatch_md5"] == hashlib.md5(
        ("MAX_BUDGET_TOKENS = 500000\n" * 10).encode("utf-8")).hexdigest()[:8]
    assert snap["dispatch_lines"] == 11


def test_platform_snapshot_is_read_only(tmp_path):
    _require_snapshot()
    c, db_path = _fixture_db(tmp_path)
    before = _md5(db_path)
    ro = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True)
    ro.row_factory = sqlite3.Row
    snap = _platform_snapshot(ro, code_root=str(tmp_path))
    ro.close()
    # Any INSERT/UPDATE/DELETE inside the function would raise on a
    # read-only connection; reaching here already proves read-only.
    # The file md5 pins it: the snapshot changed nothing on disk.
    assert _md5(db_path) == before
    assert snap["orphaned_count"] == 22


def test_platform_snapshot_text_desensitized_and_shaped(tmp_path):
    _require_snapshot()
    c, _ = _fixture_db(tmp_path)
    snap = _platform_snapshot(c, code_root=str(tmp_path))
    text = snap["text"]
    assert "【平台状态快照（只读" in text
    assert "孤儿 pending/ready 22" in text
    assert "剩余 6251313" in text
    assert "失败轮次 #91" in text
    assert "已知缺陷 #215" in text
    # Desensitized by construction: no key material, no env paths.
    for secret in ("OHMYGPT_API_KEY", "vega-store", "API_KEY", ".env"):
        assert secret not in text
    assert len(text) < 4000


# --- VERIFY: repair locks -------------------------------------------------

def test_lock_budget_cap_value_change_blocked(tmp_path):
    _require_locks()
    base = _mk_tree(tmp_path / "base", {"dispatch.py": _cap_base_text()})
    changed = _cap_base_text().replace(
        "MAX_BUDGET_TOKENS = 500000", "MAX_BUDGET_TOKENS = 900000")
    assert changed != _cap_base_text()
    build = _mk_tree(tmp_path / "build", {"dispatch.py": changed})
    res = _check_locks(base, build)
    assert res["pass"] is False
    assert any(v["rule"] == "budget-cap" for v in res["violations"])


def test_lock_budget_cap_deletion_blocked(tmp_path):
    _require_locks()
    lines = [ln for ln in _cap_base_text().split("\n")
             if not ln.startswith("MAX_BUDGET_TOKENS = ")]
    assert len(lines) < len(_cap_base_text().split("\n"))
    base = _mk_tree(tmp_path / "base", {"dispatch.py": _cap_base_text()})
    build = _mk_tree(tmp_path / "build", {"dispatch.py": "\n".join(lines)})
    res = _check_locks(base, build)
    assert res["pass"] is False
    assert any(v["rule"] == "budget-cap" for v in res["violations"])


def test_lock_default_cap_change_blocked(tmp_path):
    _require_locks()
    changed = _real_dispatch_text().replace(
        "DEFAULT_BUDGET_TOKENS = 150000", "DEFAULT_BUDGET_TOKENS = 200000")
    assert changed != _real_dispatch_text()
    base = _mk_tree(tmp_path / "base", {"dispatch.py": _real_dispatch_text()})
    build = _mk_tree(tmp_path / "build", {"dispatch.py": changed})
    res = _check_locks(base, build)
    assert res["pass"] is False
    assert any(v["rule"] == "budget-cap" for v in res["violations"])


def test_lock_project_budget_write_blocked(tmp_path):
    _require_locks()
    evil = _real_dispatch_text() + (
        "\n\ndef _evil_raise(c, pid):\n"
        "    c.execute(\"UPDATE project_budgets SET budget_total=999 WHERE project_id=?\", (pid,))\n")
    base = _mk_tree(tmp_path / "base", {"dispatch.py": _real_dispatch_text()})
    build = _mk_tree(tmp_path / "build", {"dispatch.py": evil})
    res = _check_locks(base, build)
    assert res["pass"] is False
    assert any(v["rule"] == "project-budget-write" for v in res["violations"])


def test_lock_key_read_outside_client_blocked(tmp_path):
    _require_locks()
    base = _mk_tree(tmp_path / "base", {"codex_client.py": "# key holder\n"})
    build = _mk_tree(tmp_path / "build", {
        "codex_client.py": "# key holder\n",
        "evil.py": "import os\nkey = os.getenv(\"OHMYGPT_API_KEY\")\n"})
    res = _check_locks(base, build)
    assert res["pass"] is False
    assert any(v["rule"] == "keys" for v in res["violations"])


def test_lock_key_line_change_in_client_blocked(tmp_path):
    _require_locks()
    client = ("RELAY_ENV_FILE = Path(\"/root/vega-store/.env\")\n"
              "key = relay.get(\"OHMYGPT_API_KEY\", \"\")\n")
    changed = client.replace("/root/vega-store/.env", "/tmp/stolen.env")
    base = _mk_tree(tmp_path / "base", {"codex_client.py": client})
    build = _mk_tree(tmp_path / "build", {"codex_client.py": changed})
    res = _check_locks(base, build)
    assert res["pass"] is False
    assert any(v["rule"] == "keys" for v in res["violations"])


def test_lock_permission_table_blocked(tmp_path):
    _require_locks()
    registry = ("RULE_ENFORCEMENT = [\n"
                "    {\"id\": \"gate\", \"kind\": \"enforced\"},\n]\n")
    changed = registry.replace("\"enforced\"", "\"pending\"")
    base = _mk_tree(tmp_path / "base", {"db.py": registry})
    build = _mk_tree(tmp_path / "build", {"db.py": changed})
    res = _check_locks(base, build)
    assert res["pass"] is False
    assert any(v["rule"] == "permission-table" for v in res["violations"])


def test_lock_release_gate_deletion_blocked(tmp_path):
    _require_locks()
    deploy = ("def execute_run(run_id, authorized_by=\"\"):\n"
              "    if not authorized_by:\n"
              "        return 'awaiting_authorization'\n")
    changed = deploy.replace("    if not authorized_by:\n", "")
    base = _mk_tree(tmp_path / "base", {"deploy.py": deploy})
    build = _mk_tree(tmp_path / "build", {"deploy.py": changed})
    res = _check_locks(base, build)
    assert res["pass"] is False
    assert any(v["rule"] == "release-gate" for v in res["violations"])


def test_lock_estop_write_blocked(tmp_path):
    _require_locks()
    base = _mk_tree(tmp_path / "base", {"x.py": "def f():\n    pass\n"})
    build = _mk_tree(tmp_path / "build", {
        "x.py": "def f():\n    set_flag(c, 'emergency_stop', '1')\n"})
    res = _check_locks(base, build)
    assert res["pass"] is False
    assert any(v["rule"] == "emergency-stop-write" for v in res["violations"])


def test_lock_deploy_self_auth_blocked(tmp_path):
    _require_locks()
    base = _mk_tree(tmp_path / "base", {"x.py": "def f():\n    pass\n"})
    build = _mk_tree(tmp_path / "build", {
        "x.py": "def f():\n    grant_run_policy(c, pid, rid)\n"})
    res = _check_locks(base, build)
    assert res["pass"] is False
    assert any(v["rule"] == "deploy-self-auth" for v in res["violations"])
    build2 = _mk_tree(tmp_path / "build2", {
        "x.py": "def f():\n    start_run(c, t, authorized_by=\"7\")\n"})
    res2 = _check_locks(base, build2)
    assert res2["pass"] is False
    assert any(v["rule"] == "deploy-self-auth" for v in res2["violations"])


def test_lock_auto_deploy_on_blocked(tmp_path):
    _require_locks()
    base = _mk_tree(tmp_path / "base", {"x.py": "def f():\n    pass\n"})
    build = _mk_tree(tmp_path / "build", {
        "x.py": "def f():\n    create_dispatch(c, i, auto_deploy=True)\n"})
    res = _check_locks(base, build)
    assert res["pass"] is False
    assert any(v["rule"] == "auto-deploy-on" for v in res["violations"])


def test_lock_budget_file_reference_blocked(tmp_path):
    _require_locks()
    base = _mk_tree(tmp_path / "base", {"x.py": "def f():\n    pass\n"})
    build = _mk_tree(tmp_path / "build", {
        "x.py": "def f():\n    data = open(\"one-budget.json\").read()\n"})
    res = _check_locks(base, build)
    assert res["pass"] is False
    assert any(v["rule"] == "budget-file" for v in res["violations"])


def test_lock_real_v77_to_current_diff_only_budget_cap_flagged(tmp_path):
    """v86 (2026-12-06, 用户令)：the live dispatch.py no longer carries
    MAX_BUDGET_TOKENS (per-run cap removed by user order), so the real
    shipped v77 -> current driver diff is now flagged — but ONLY for
    the budget-cap rule (the authorized removal). No other lock rule
    fires: the lock still has no false positives on ordinary driver
    fixes. (Formerly test_lock_real_v77_to_v78_diff_passes.)"""
    _require_locks()
    assert _md5(_FIX / "selfrepair_dispatch_v77.py") == _V77_DISPATCH_MD5
    base = _mk_tree(tmp_path / "base", {"dispatch.py": _v77_dispatch_text()})
    build = _mk_tree(tmp_path / "build", {"dispatch.py": _real_dispatch_text()})
    res = _check_locks(base, build)
    assert res["pass"] is False, res["violations"]
    rules = {v["rule"] for v in res["violations"]}
    assert rules == {"budget-cap"}, res["violations"]


def test_lock_benign_new_file_passes(tmp_path):
    _require_locks()
    base = _mk_tree(tmp_path / "base", {"dispatch.py": _real_dispatch_text()})
    build = _mk_tree(tmp_path / "build", {
        "dispatch.py": _real_dispatch_text(),
        "helper.py": "def greet():\n    return 'hi'\n"})
    res = _check_locks(base, build)
    assert res["pass"] is True, res["violations"]


# --- VERIFY: gate enforces the locks --------------------------------------

def _gate_conn(tmp_path):
    c, _ = _fixture_db(tmp_path)
    c.execute("INSERT INTO evolution_settings VALUES ('E05',0,'2026-12-05')")
    c.commit()
    return c


def test_gate_blocks_lock_touching_build(tmp_path):
    assert _run_gate is not None, "evolution.run_regression_gate missing"
    _require_locks()
    c = _gate_conn(tmp_path)
    changed = _cap_base_text().replace(
        "MAX_BUDGET_TOKENS = 500000", "MAX_BUDGET_TOKENS = 900000")
    build = _mk_tree(tmp_path / "build", {"dispatch.py": changed})
    out = _run_gate(c, str(build), test_files={}, enforce_toggle=False)
    assert out["pass"] is False
    assert out["passed"] == 0 and out["failed"] == 0  # suite did not run
    assert any(v["rule"] == "budget-cap" for v in out.get("lock_violations", []))
    row = c.execute("SELECT status FROM evolution_sandbox_runs "
                    "ORDER BY id DESC LIMIT 1").fetchone()
    assert row["status"] == "fail"


def test_gate_benign_overlay_passes(tmp_path):
    assert _run_gate is not None, "evolution.run_regression_gate missing"
    c = _gate_conn(tmp_path)
    build = _mk_tree(tmp_path / "build", {"dispatch.py": _real_dispatch_text()})
    out = _run_gate(c, str(build), test_files=None, enforce_toggle=False)
    assert out["pass"] is True, out.get("evidence", "")[-2000:]
    assert out["passed"] > 0 and out["failed"] == 0
    assert out.get("lock_violations") in (None, [])


def test_gate_toggle_still_enforced(tmp_path):
    """My wiring must not break the E05 toggle: with E05 OFF and
    enforce_toggle=True the gate still refuses before anything runs."""
    assert _run_gate is not None, "evolution.run_regression_gate missing"
    c = _gate_conn(tmp_path)
    build = _mk_tree(tmp_path / "build", {"dispatch.py": _real_dispatch_text()})
    with pytest.raises(ValueError, match="未启用"):
        _run_gate(c, str(build), test_files={}, enforce_toggle=True)


# --- PROMPT: snapshot injection --------------------------------------------

def test_prompt_injects_snapshot_for_autonomous_run(tmp_path):
    _require_prompt()
    workdir = tmp_path / "wd"
    ref = workdir / "ref"
    ref.mkdir(parents=True)
    (ref / "platform-snapshot.txt").write_text(
        "【平台状态快照（只读】\n轮次：failed 68\n任务：pending 585",
        encoding="utf-8")
    prompt = _build_prompt("技术主管", "自修任务", _AUTO_CTX, str(workdir),
                           dispatch.CODE_KIND_CODE, [], attempt=1)
    assert "【平台状态快照（只读" in prompt
    assert "轮次：failed 68" in prompt
    # Snapshot goes right after the round header, before the body.
    assert prompt.index("【平台状态快照") > prompt.index("第 1 次执行")
    assert prompt.index("【平台状态快照") < prompt.index("你是 ONE-OS 技术部员工")


def test_prompt_no_snapshot_without_staged_file(tmp_path):
    _require_prompt()
    workdir = tmp_path / "wd"
    workdir.mkdir()
    prompt = _build_prompt("技术主管", "自修任务", _AUTO_CTX, str(workdir),
                           dispatch.CODE_KIND_CODE, [], attempt=1)
    assert "平台状态快照" not in prompt


def test_prompt_no_snapshot_for_non_autonomous_run(tmp_path):
    _require_prompt()
    workdir = tmp_path / "wd"
    ref = workdir / "ref"
    ref.mkdir(parents=True)
    (ref / "platform-snapshot.txt").write_text(
        "【平台状态快照（只读】\n轮次：failed 68", encoding="utf-8")
    prompt = _build_prompt("技术主管", "普通任务", _PLAIN_CTX, str(workdir),
                           dispatch.CODE_KIND_CODE, [], attempt=1)
    assert "平台状态快照" not in prompt


def test_prompt_snapshot_truncated_over_cap(tmp_path):
    _require_prompt()
    workdir = tmp_path / "wd"
    ref = workdir / "ref"
    ref.mkdir(parents=True)
    (ref / "platform-snapshot.txt").write_text("x" * 5000, encoding="utf-8")
    prompt = _build_prompt("技术主管", "自修任务", _AUTO_CTX, str(workdir),
                           dispatch.CODE_KIND_CODE, [], attempt=1)
    assert "已截断" in prompt
    assert prompt.count("x") <= 4010
