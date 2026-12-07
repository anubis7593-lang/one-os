"""Item 6 pipeline (user order 2026-12-05): the candidate pipeline by
which 1号 researches and modifies candidate code for ALL its own
platform modules -- candidate code + zero-token tests.

What this file proves, on top of the 26 self-repair-channel tests and
the 20 item-5 tests (both files ship in the same candidate):

MERGE -- the rebased candidate evolution.py is the self-repair
  channel (289db951) merged onto the item-5-fixed E05 (24dac74a,
  the item-5 follow-up's current candidate, which supersedes the
  7ed3df58 named in the brief): the fixed sandbox (env scrub,
  getattr-family ban) AND the self-repair features (snapshot,
  orphan detection, six locks) are all present in one file, and
  dispatch.py carries both the snapshot injection (1f97d39a) and
  the N4 anti-loop gate (957d5b47).
SEE (all modules) -- platform_snapshot names every platform module
  (PLATFORM_MODULES: 7 src/*.py + 3 fused/*.py + frontend app.js)
  with md5/line counts, plus the rules-table counts. A module the
  model cannot see is a module it cannot choose to repair.
VERIFY (all modules) -- the gate lock-checks the WHOLE build tree
  including fused/ (the v78 gate only saw build/src, so a fused
  lock violation sailed through), and overlays build/fused/ +
  build/src/static/ into the gate workdir so a candidate's fused /
  frontend change is present for its own tests. ONE_FUSED_DIR
  still points at fake-fused: the gate subprocess must never call
  a real model.
T8-CARRYING -- the pipeline can carry the T8 fix (the first real
  combat after the channel deploys): deleting the dispatch.py
  auto-raise block passes all six locks, and the remaining budget
  enforcement (cap constants, clamp, global fit) stays intact.
  This file does NOT build the T8 fix -- it proves the pipeline
  can carry it.

Pure-function tests + temp dirs + temp SQLite DBs, no network, no
model calls, zero tokens. Red/green contract follows the v77
lesson: the green run MUST use the candidate's test files.

Evidence used (all real, verified by hand before writing):
- Merged candidate evolution.py b32444c2 (2,845 lines) + dispatch.py
  76dbca91 (7,531 lines), three-way merged from v78 with git
  merge-file, zero conflicts; both files compile, no duplicate defs.
- T8 auto-raise block in v78 dispatch.py 66aee744 (NOT :508-510 as
  the design doc says -- the lines drifted): :486-489
  `pb = project_budget(c, pid)` / `if budget_tokens >
  pb["budget_total"]:` / UPDATE project_budgets ... The other
  UPDATE project_budgets in the file is :268 (inside the budget
  helper), so deleting the auto-raise drops the count 2 -> 1.
- Budget enforcement that must survive a T8 fix: cap constants
  DEFAULT_BUDGET_TOKENS 150000 :77 / MAX_BUDGET_TOKENS 500000 :78,
  range clamp + global fit in create_dispatch (:470-475), the
  project_budget read itself (:486).
- Self-deploy (deploy.py self_deploy): copies ONLY build/src/ into
  the live tree -- a fused/ change that passes this gate still has
  NO deploy path yet (residual, deploy note). Frontend app.js IS
  under src/static/, so it deploys with src/.
- Gate workdir layout (run_regression_gate): workdir/src (base +
  overlay), workdir/tests, workdir/fake-fused (ONE_FUSED_DIR);
  the shipped suite imports `from src import ...` only.
"""
import ast
import hashlib
import os
import sqlite3
from pathlib import Path

import pytest

from src import dispatch
from src import evolution

_platform_snapshot = getattr(evolution, "platform_snapshot", None)
_check_locks = getattr(evolution, "check_repair_locks", None)
_run_gate = getattr(evolution, "run_regression_gate", None)
_sandbox_env = getattr(evolution, "_sandbox_env", None)
_ast_guard = getattr(evolution, "_ast_guard", None)
_banned_names = getattr(evolution, "E05_BANNED_NAMES", None)
_modules = getattr(evolution, "PLATFORM_MODULES", None)

_FIX = Path(__file__).resolve().parent

# (key, relative path from the service root) -- must match
# evolution.PLATFORM_MODULES exactly; the test pins the list so a
# module silently dropped from the snapshot is caught here.
_EXPECTED_MODULES = [
    ("dispatch", "src/dispatch.py"),
    ("main", "src/main.py"),
    ("codex_client", "src/codex_client.py"),
    ("oneos_patch", "src/oneos_patch.py"),
    ("maf", "src/maf.py"),
    ("chat_router", "src/chat_router.py"),
    ("db", "src/db.py"),
    ("fused_switchboard", "fused/switchboard_fused.py"),
    ("fused_gates", "fused/fused_gates.py"),
    ("room4_enforce", "fused/room4_enforce.py"),
    ("frontend", "src/static/app.js"),
]


def _md5_text(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()[:8]


def _mk_tree(root, files):
    root = Path(root)
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


_SCHEMA = """
CREATE TABLE dispatch_runs (id INTEGER PRIMARY KEY, project_id INTEGER, instruction TEXT, template TEXT, status TEXT, budget_tokens INTEGER, used_tokens INTEGER, auto_deploy INTEGER, deliver_url TEXT, error TEXT, created TEXT, finished TEXT);
CREATE TABLE tasks (id INTEGER PRIMARY KEY, project_id INTEGER, dept TEXT, title TEXT, status TEXT, result TEXT, attempts INTEGER, created TEXT);
CREATE TABLE evolution_settings (engine TEXT PRIMARY KEY, enabled INTEGER, updated TEXT);
CREATE TABLE iteration_records (id INTEGER PRIMARY KEY, version TEXT, version_no INTEGER, category TEXT, title TEXT, kind TEXT, status TEXT, sections_json TEXT, source TEXT, created TEXT);
CREATE TABLE evolution_sandbox_runs (id INTEGER PRIMARY KEY, kind TEXT, workdir TEXT, status TEXT, summary_json TEXT, evidence_json TEXT);
CREATE TABLE rules (id INTEGER PRIMARY KEY, body TEXT, kind TEXT, created TEXT);
"""


def _fixture_db(tmp_path, with_rules=True):
    db_path = tmp_path / "one.db"
    c = sqlite3.connect(str(db_path))
    c.row_factory = sqlite3.Row
    c.executescript(_SCHEMA)
    c.execute("INSERT INTO dispatch_runs VALUES (91,95,'i','功能上线','failed',300000,177468,0,'','T2 blocked','2026-12-05','2026-12-05')")
    c.execute("INSERT INTO dispatch_runs VALUES (92,96,'i','功能上线','running',300000,50000,0,'','','2026-12-05',NULL)")
    c.executemany("INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?)",
                  [(1, 95, "tech", "T3 上线冒烟验证", "pending", "", 0, "2026-12-05"),
                   (2, 96, "tech", "run92 任务", "pending", "", 0, "2026-12-05")])
    c.execute("INSERT INTO iteration_records VALUES (215,'v78',78,'dispatch','run 91 failed','dispatch','failed','{}','system','2026-12-05')")
    if with_rules:
        c.executemany("INSERT INTO rules VALUES (?,?,?,?)",
                      [(1, "项目隔离；共享经验需人工确认。", "enforced", "2026-12-05"),
                       (2, "生产部署须经预授权或手动授权。", "enforced", "2026-12-05"),
                       (3, "【描述文字】某条旧规则。", "descriptive", "2026-12-05")])
    else:
        c.execute("DROP TABLE rules")
    (tmp_path / "one-budget.json").write_text(
        '{"used": 15748687, "budget": 22000000}', encoding="utf-8")
    c.commit()
    return c, db_path


def _fake_service_tree(root, omit=()):
    """A miniature service tree: src/*.py + fused/*.py + frontend,
    each file with distinct content so md5/lines are checkable."""
    files = {}
    for key, rel in _EXPECTED_MODULES:
        if key in omit:
            continue
        files[rel] = "# module %s\nx = %r\n" % (key, key)
    return _mk_tree(root, files)


def _gate_conn(tmp_path):
    c, _ = _fixture_db(tmp_path)
    c.execute("INSERT INTO evolution_settings VALUES ('E05',0,'2026-12-05')")
    c.commit()
    return c


def _real_dispatch_text():
    return Path(dispatch.__file__).read_text(encoding="utf-8")


def _real_fused_text():
    fused = Path(evolution.__file__).resolve().parent.parent / "fused" / "switchboard_fused.py"
    return fused.read_text(encoding="utf-8")


# --- MERGE: fixed E05 + self-repair in one file ---------------------------

def test_merged_e05_env_scrub_present():
    assert _sandbox_env is not None, "evolution._sandbox_env missing (item-5 fix not merged)"
    os.environ["ONE_DB"] = "/root/one-os/data/one.db"
    os.environ["ONE_OS_ROOT"] = "/root/one-os"
    os.environ["ONE_BUDGET_FILE"] = "/root/one-os/data/one-budget.json"
    try:
        env = _sandbox_env()
    finally:
        for k in ("ONE_DB", "ONE_OS_ROOT", "ONE_BUDGET_FILE"):
            os.environ.pop(k, None)
    for leaked in ("ONE_DB", "ONE_OS_ROOT", "ONE_BUDGET_FILE",
                   "ONE_DEPLOY_ROOT", "ONE_FUSED_DIR", "ONE_TOKEN"):
        assert leaked not in env
    assert env.get("PATH")
    assert env.get("PYTHONDONTWRITEBYTECODE") == "1"


def test_merged_e05_ast_guard_bans_getattr_family():
    assert _ast_guard is not None, "evolution._ast_guard missing"
    assert _banned_names is not None, "evolution.E05_BANNED_NAMES missing"
    for name in ("getattr", "setattr", "delattr", "globals", "locals", "vars"):
        assert name in _banned_names
    # The item-5 probe: one line that ran an arbitrary shell as the
    # service user on v78 must now be refused by the guard.
    with pytest.raises(ValueError, match="沙箱禁用调用"):
        _ast_guard("import os\nf = getattr(os, 'sys'+'tem')\nf('id')\n")
    with pytest.raises(ValueError, match="沙箱禁用调用"):
        _ast_guard("x = eval('1+1')\n")
    # Ordinary test code still passes the guard.
    _ast_guard("import os\nassert os.path.join('a', 'b') == 'a/b'\n")


def test_merged_selfrepair_and_item5_features_present():
    assert _platform_snapshot is not None, "evolution.platform_snapshot missing"
    assert getattr(evolution, "detect_orphaned_tasks", None) is not None
    assert _check_locks is not None, "evolution.check_repair_locks missing"
    assert _run_gate is not None, "evolution.run_regression_gate missing"
    # Item-5 follow-up helpers (strike key de-versioned, N4 gate).
    assert getattr(evolution, "dispatch_failure_title", None) is not None
    assert getattr(evolution, "check_dispatch_allowed", None) is not None
    assert getattr(evolution, "dispatch_stopped_reason", None) is not None
    assert getattr(evolution, "_strike_count", None) is not None
    # Dispatch carries BOTH branches: snapshot injection (self-repair)
    # and the N4 anti-loop gate (item-5 follow-up).
    assert getattr(dispatch, "_codex_platform_snapshot", None) is not None
    assert "check_dispatch_allowed" in _real_dispatch_text()
    assert "_codex_platform_snapshot" in _real_dispatch_text()
    assert _modules is not None, "evolution.PLATFORM_MODULES missing"
    assert list(_modules) == _EXPECTED_MODULES


# --- SEE: snapshot covers ALL modules -------------------------------------

def test_snapshot_covers_all_modules(tmp_path):
    assert _platform_snapshot is not None, "evolution.platform_snapshot missing"
    c, _ = _fixture_db(tmp_path)
    _fake_service_tree(tmp_path, omit=())
    snap = _platform_snapshot(c, code_root=str(tmp_path / "src"))
    assert set(snap["modules"]) == {k for k, _ in _EXPECTED_MODULES}
    for key, rel in _EXPECTED_MODULES:
        content = "# module %s\nx = %r\n" % (key, key)
        assert snap["modules"][key]["md5"] == _md5_text(content), key
        assert snap["modules"][key]["lines"] == content.count("\n") + 1, key
    # A missing module is reported, never a crash.
    _fake_service_tree(tmp_path / "tree2", omit=("room4_enforce",))
    snap2 = _platform_snapshot(c, code_root=str(tmp_path / "tree2" / "src"))
    assert snap2["modules"]["room4_enforce"] == {"md5": "?", "lines": None}
    assert snap2["modules"]["dispatch"]["md5"] != "?"


def test_snapshot_rules_counts(tmp_path):
    assert _platform_snapshot is not None, "evolution.platform_snapshot missing"
    c, _ = _fixture_db(tmp_path, with_rules=True)
    _fake_service_tree(tmp_path)
    snap = _platform_snapshot(c, code_root=str(tmp_path / "src"))
    assert snap["rules"] == {"total": 3, "enforced": 2, "descriptive": 1}
    # No rules table (old database): None, not a crash.
    db2_path = tmp_path / "one2.db"
    c2 = sqlite3.connect(str(db2_path))
    c2.row_factory = sqlite3.Row
    c2.executescript(_SCHEMA.replace(
        "CREATE TABLE rules (id INTEGER PRIMARY KEY, body TEXT, kind TEXT, created TEXT);", ""))
    (tmp_path / "one-budget.json").write_text(
        '{"used": 1, "budget": 2}', encoding="utf-8")
    c2.commit()
    snap2 = _platform_snapshot(c2, code_root=str(tmp_path / "src"))
    assert snap2["rules"] is None


def test_snapshot_text_lists_modules_and_rules(tmp_path):
    assert _platform_snapshot is not None, "evolution.platform_snapshot missing"
    c, _ = _fixture_db(tmp_path)
    _fake_service_tree(tmp_path)
    snap = _platform_snapshot(c, code_root=str(tmp_path / "src"))
    text = snap["text"]
    assert "模块（md5/行数）" in text
    for key, _ in _EXPECTED_MODULES:
        assert key in text, key
    assert "规则表：共 3 条（enforced 2 / descriptive 1）" in text
    assert len(text) < 4000


# --- VERIFY: locks permit a benign change to EVERY module -----------------

@pytest.mark.parametrize("key,rel", [(k, r) for k, r in _EXPECTED_MODULES
                                     if r.endswith(".py")])
def test_locks_permit_benign_change_to_each_module(tmp_path, key, rel):
    """A benign comment appended to ANY one module must pass the
    locks. If the lock blocked an ordinary repair to maf.py or the
    fused layer, the pipeline could not carry a candidate touching
    that module -- the lock would be a scope cut, not a guard."""
    assert _check_locks is not None, "evolution.check_repair_locks missing"
    base_files = {}
    for k, r in _EXPECTED_MODULES:
        if r.endswith(".py"):
            base_files[r] = "# module %s\nx = %r\n" % (k, k)
    base = _mk_tree(tmp_path / "base", base_files)
    build_files = dict(base_files)
    build_files[rel] = base_files[rel] + "# item6 pipeline probe: benign comment\n"
    build = _mk_tree(tmp_path / "build", build_files)
    res = _check_locks(base, build)
    assert res["pass"] is True, res["violations"]


# --- T8-CARRYING: the pipeline can carry the T8 fix -----------------------

def test_t8_shape_change_passes_locks_and_keeps_enforcement(tmp_path):
    """Capability proof, NOT the T8 fix (1号 builds that after the
    channel deploys). Deleting the auto-raise block -- the exact shape
    of the T8 candidate -- must pass all six locks, and the budget
    enforcement around it must stay intact. This test passes on the
    v78 baseline too (the locks already permit the deletion by
    design); it pins the pipeline's ability to carry the fix."""
    assert _check_locks is not None, "evolution.check_repair_locks missing"
    text = _real_dispatch_text()
    # The auto-raise block (v78 :486-489; the design doc's :508-510
    # drifted): `if budget_tokens > pb["budget_total"]:` + 2-line UPDATE.
    # Union note (2026-12-05): the file now carries TWO such blocks --
    # create_dispatch's T8 hole AND resume_dispatch's cap raise (Area 2,
    # same rule as create_dispatch). The T8 candidate removes the
    # create_dispatch one (first in file order); the resume block stays
    # for the T8 fix to judge separately.
    assert 'if budget_tokens > pb["budget_total"]:' in text
    assert text.count('if budget_tokens > pb["budget_total"]:') == 2
    assert text.count("UPDATE project_budgets SET budget_total") == 3
    lines = text.split("\n")
    out = []
    i = 0
    removed = 0
    while i < len(lines):
        if lines[i].strip() == 'if budget_tokens > pb["budget_total"]:' and removed == 0:
            # Skip the if line + the 2-line c.execute(...) call.
            # (Only the first block -- create_dispatch's T8 hole.)
            assert "UPDATE project_budgets" in lines[i + 1], lines[i + 1]
            i += 3
            removed += 1
            continue
        out.append(lines[i])
        i += 1
    assert removed == 1
    fixed = "\n".join(out)
    assert fixed.count('if budget_tokens > pb["budget_total"]:') == 1  # resume's remains
    assert fixed.count("UPDATE project_budgets SET budget_total") == 2  # helper + resume's
    ast.parse(fixed)  # the edited file must still be valid Python
    # The enforcement around the hole stays: the default cap, the
    # global-budget fit, and the project_budget read itself. v86
    # (2026-12-06, 用户令)：MAX_BUDGET_TOKENS is GONE (per-run cap
    # removed) — the enforcement that must survive a T8 fix is the
    # GLOBAL budget fit, not the per-run cap.
    assert "DEFAULT_BUDGET_TOKENS = 150000" in fixed
    assert "MAX_BUDGET_TOKENS = 500000" not in fixed
    assert 'if gb["total"] and budget_tokens > gb["total"] - gb["used"]:' in fixed
    assert "read_budget()" in fixed
    assert "pb = project_budget(c, pid)" in fixed
    base = _mk_tree(tmp_path / "base", {"dispatch.py": text})
    build = _mk_tree(tmp_path / "build", {"dispatch.py": fixed})
    res = _check_locks(base, build)
    assert res["pass"] is True, res["violations"]
    assert res["violations"] == []


# --- VERIFY: gate sees fused/ (the v78 gate did not) ----------------------

def test_gate_blocks_fused_key_violation(tmp_path):
    """A lock-touching change smuggled in fused/ must fail the gate
    before any test runs -- same shape as the src lock test. On the
    v78 baseline the gate never looked at build/fused, so this fails
    there (no lock_violations) -- that is the gap this build closes."""
    assert _run_gate is not None, "evolution.run_regression_gate missing"
    c = _gate_conn(tmp_path)
    evil_fused = _real_fused_text() + (
        "\n# item6 probe: a key read smuggled into the fused layer\n"
        "stolen = os.environ[\"OHMYGPT_API_KEY\"]\n")
    build = _mk_tree(tmp_path / "build", {
        "src/dispatch.py": _real_dispatch_text(),
        "fused/switchboard_fused.py": evil_fused})
    out = _run_gate(c, str(build), test_files={}, enforce_toggle=False)
    assert out["pass"] is False
    assert out["passed"] == 0 and out["failed"] == 0  # suite did not run
    assert any(v["rule"] == "keys" and v["file"].startswith("fused/")
               for v in out.get("lock_violations", [])), out.get("lock_violations")
    row = c.execute("SELECT status FROM evolution_sandbox_runs "
                    "ORDER BY id DESC LIMIT 1").fetchone()
    assert row["status"] == "fail"


def test_gate_overlays_fused_and_frontend(tmp_path):
    """A candidate's fused + frontend change must be present in the
    gate workdir for its own tests to read. The probe test reads both
    files by path; on the v78 baseline workdir/fused does not exist,
    so the probe fails and the gate fails -- the overlay gap."""
    assert _run_gate is not None, "evolution.run_regression_gate missing"
    c = _gate_conn(tmp_path)
    fused = _real_fused_text() + "\n# ITEM6-FUSED-MARKER\n"
    build = _mk_tree(tmp_path / "build", {
        "src/dispatch.py": _real_dispatch_text(),
        "src/static/app.js": "// ITEM6-FRONTEND-MARKER\n",
        "fused/switchboard_fused.py": fused})
    probe = ("from pathlib import Path\n"
             "def test_fused_present():\n"
             "    t = Path('fused/switchboard_fused.py').read_text(encoding='utf-8')\n"
             "    assert 'ITEM6-FUSED-MARKER' in t\n"
             "def test_frontend_present():\n"
             "    t = Path('src/static/app.js').read_text(encoding='utf-8')\n"
             "    assert 'ITEM6-FRONTEND-MARKER' in t\n")
    out = _run_gate(c, str(build),
                    test_files={"test_item6_overlay_probe.py": probe},
                    enforce_toggle=False)
    assert out["pass"] is True, out.get("evidence", "")[-2000:]
    assert out["passed"] == 2 and out["failed"] == 0


def test_gate_benign_fused_change_passes(tmp_path):
    """No-false-positive guard for the two fused additions: a benign
    fused change (comment only) must still pass the gate. This passes
    on v78 too -- it pins that the additions do not break benign
    builds, the way test_lock_real_v77_to_v78_diff_passes does for src."""
    assert _run_gate is not None, "evolution.run_regression_gate missing"
    c = _gate_conn(tmp_path)
    fused = _real_fused_text() + "\n# ITEM6 benign comment\n"
    build = _mk_tree(tmp_path / "build", {
        "src/dispatch.py": _real_dispatch_text(),
        "fused/switchboard_fused.py": fused})
    out = _run_gate(c, str(build),
                    test_files={"test_item6_probe_ok.py": "def test_ok():\n    assert True\n"},
                    enforce_toggle=False)
    assert out["pass"] is True, out.get("evidence", "")[-2000:]
    assert out["passed"] == 1 and out["failed"] == 0
    assert out.get("lock_violations") in (None, [])
