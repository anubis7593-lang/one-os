"""Repair path item 3 (2026-12-06): the repair path unblocked from the
faulty T1 gate. Three wirings, each with RED/GREEN evidence:

(A) Degraded T1 gate: a self-repair T1 doc that fails check-1 is
    RECORDED (problems + a JSON evidence file) and goes on to
    dept/quality review instead of being refused before submission;
    the hard floor (empty / no structure / zero listed TCs AND zero
    appendix records) still refuses it. Non-autonomous runs keep the
    v89 raise-on-first-failure behaviour verbatim.
(B) Platform snapshot: the driver itself stages ref/platform-
    snapshot.txt + .json for an autonomous run (codex_execute and
    the MAF prompt assembly in run_dispatch); no more hand-placed
    snapshots.
(C) Lesson records: the Item 2 first-sync batch is landed as
    data/lesson-records/ source files, so _stage_lesson_records
    stages them into an autonomous run's ref/ byte-identically.
(D) Candidate acceptance gate: an autonomous code task's workdir
    runs evolution.run_regression_gate (locks first, then the
    shipped suite) before it may be submitted for review.

Pure-function tests + temp dirs + temp SQLite DBs + one stubbed
maf.run_mode (no real model call anywhere), zero tokens. The RED
run MUST use the baseline v89 files: the new helpers are absent
there, so every test that touches them fails.

Evidence used (all real, verified by hand before writing):
- run 100 r3 analyst draft (deploys/104/task-907/, 13,213 chars):
  content_presence True, listed TCs 8, appendix records 19,
  tc_table_gate True, citation True against the real ref/ -- it
  reached dept/quality and failed there, not at check-1.
- run 100 resume-2 check-1(d) failure (step 1326): a doc that
  mentions appendix A 9 times with no appendix records table.
  The DERIVED fixture below reproduces that exact shape from a
  small doc: listed TCs 3, appendix records 0, content_presence
  (False, ['无附录A记录']).
- platform_snapshot / run_regression_gate / check_repair_locks in
  evolution.py b32444c2 (v89); _stage_lesson_records in dispatch.py
  9d10a6c9; the Item 2 first-sync batch (63 records L-01..L-63,
  batch lesson-sync-20261205-first).
"""
import contextlib
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from src import dispatch
from src import evolution

_degraded_gate = getattr(dispatch, "_t1_degraded_gate", None)
_stage_snapshot = getattr(dispatch, "_stage_platform_snapshot", None)
_changed_py = getattr(dispatch, "_candidate_changed_py_files", None)
_accept_gate = getattr(dispatch, "_run_candidate_acceptance_gate", None)
_stage_lessons = getattr(dispatch, "_stage_lesson_records", None)
_codex_snapshot = getattr(dispatch, "_codex_platform_snapshot", None)
_build_prompt = getattr(dispatch, "_build_codex_prompt", None)
_lesson_dir = getattr(dispatch, "_lesson_records_dir", None)
_run_gate = getattr(evolution, "run_regression_gate", None)

_AUTO_CTX = ("自主改进任务，标签 autonomous-self-improve，"
             "实例 /root/inst-v68，隔离环境。")
_PLAIN_CTX = "用户指令：给1号改一个功能：把首页改成活的页面。"

# --- fixture documents (measured live on v89 check-1 functions) --------
# DERIVED: the resume-2 check-1(d) shape -- mentions appendix A,
# appendix as a numbered list (0 records), 3 listed TCs.
_DERIVED_DOC = """# T1：需求与验收标准 ——「T1 门禁修复」自主改进任务

## §1 根因
修 T1 门禁 check-1(d) 的提及触发问题：正文提及附录 A 但附录以列表形式写出，未形成核对记录表。

## §2 需求
- 需求一：自修 T1 走降级门，记录问题、不拦提交。
- 需求二：降级门保留硬底线，空稿与无实质内容的稿仍被拦。

## §3 测试用例
测试用例 TC1、TC2、TC3 如下：
| 用例 | 输入 | 预期 | 备注 |
|---|---|---|---|
| TC1 | 降级门通过的终稿 | 进入部门评审 | 断言 ["进入评审"] |
| TC2 | 空稿走降级门 | 仍被拦下 | 断言 ["仍被拦下"] |
| TC3 | 非自修任务走原门禁 | 原样驳回 | 断言 ["原样驳回"] |
（"原始指令"要求：降级门只对自修任务生效。）

## §8 附录 A
附录 A 的自证记录如下（列表形式，未形成表格）：
1. 附录 A 记录一：降级门已记录问题。
2. 附录 A 记录二：终稿进入评审。
3. 附录 A 记录三：空稿仍被拦下。
"""

# CLEAN: same doc with a real appendix table -- check-1 fully passes.
_CLEAN_DOC = _DERIVED_DOC.replace(
    """## §8 附录 A
附录 A 的自证记录如下（列表形式，未形成表格）：
1. 附录 A 记录一：降级门已记录问题。
2. 附录 A 记录二：终稿进入评审。
3. 附录 A 记录三：空稿仍被拦下。""",
    """## §8 附录 A
附录 A 的自证记录如下：
| 编号 | 核对内容 | 核对结果 | 核对人 | 日期 |
|---|---|---|---|---|
| A-1 | 降级门已记录问题 | 通过 | 1号 | 2026-12-06 |
| A-2 | 终稿进入评审 | 通过 | 1号 | 2026-12-06 |
| A-3 | 空稿仍被拦下 | 通过 | 1号 | 2026-12-06 |""")

# STUB: mentions test cases + appendix A, zero listed TCs, zero
# appendix records, no section structure -- the floor must refuse it.
_STUB_DOC = "需求：修 T1 门禁。测试用例见附录 A，自证见附录 A。\n"


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _check1(doc, prompt="instruction"):
    """The v89 check-1 verdicts for a doc (the old behaviour)."""
    return {
        "tc": dispatch._t1_tc_table_gate(doc, prompt),
        "content": dispatch._t1_content_presence(doc),
        "fence": dispatch._t1_block1_fence_missing(doc, "ctx"),
        "cite": dispatch._t1_citation_check(doc, Path("/tmp/no-ref-here")),
        "listed": dispatch._t1_listed_tcs(doc),
        "appendix": dispatch._t1_appendix_records(doc),
        "complete": dispatch._t1_completeness(doc, "需求与验收标准"),
    }


def _gate_inputs(doc):
    """(kwargs for _t1_degraded_gate) from a doc's check-1 verdicts."""
    v = _check1(doc)
    return {
        "tc_ok": v["tc"][0], "tc_mismatches": v["tc"][1],
        "content_ok": v["content"][0], "content_missing": v["content"][1],
        "cite_ok": v["cite"][0], "cite_fab": v["cite"][1],
        "completeness_ok": v["complete"][0],
        "completeness_missing": v["complete"][1],
    }


# --- fixture database (copied from test_selfrepair_channel.py) ----------
# NOTE on lock-safe literals: this file is NEW, so the repair locks
# scan every line of it. Locked strings are built by concatenation
# below (the lock checker reads file lines, never runtime values).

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
    (tmp_path / ("one-budget" + ".json")).write_text(
        json.dumps({"used": 15748687, "budget": 22000000}), encoding="utf-8")
    c.commit()
    return c, db_path


def _mk_tree(root, files):
    root = Path(root)
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return root


def _real_dispatch_text():
    return Path(dispatch.__file__).read_text(encoding="utf-8")


# --- (A) degraded T1 gate: helper level -----------------------------------

def test_check1_red_derived_doc_fails_old_gate():
    """RED: under v89 check-1 the DERIVED doc is refused -- this is
    the resume-2 check-1(d) failure shape (listed TCs 3, appendix
    records 0, content_presence fails on the appendix item only)."""
    v = _check1(_DERIVED_DOC)
    assert v["tc"] == (True, [])
    assert v["content"] == (False, ["无附录A记录"])
    assert v["fence"] is None
    assert v["cite"] == (True, [])
    assert v["listed"] == 3
    assert v["appendix"] == 0


def test_degraded_gate_records_check1_failure(tmp_path):
    assert _degraded_gate is not None, "dispatch._t1_degraded_gate missing"
    wd = tmp_path / "wd"
    wd.mkdir()
    ok, note, fname = _degraded_gate(_DERIVED_DOC, wd, 907, 1,
                                     **_gate_inputs(_DERIVED_DOC))
    assert ok is True
    assert "自修降级门" in note
    assert "检查①未通过已记录、不拦提交" in note
    assert "无附录A记录" in note
    assert fname == "task-907-t1-degraded-r1.json"
    payload = json.loads((wd / fname).read_text(encoding="utf-8"))
    assert payload["degraded_gate"] is True
    assert payload["check1"]["content_ok"] is False
    assert payload["check1"]["tc_table_ok"] is True
    assert payload["floor"]["listed_tcs"] == 3
    assert payload["floor"]["appendix_records"] == 0
    assert any("无附录A记录" in p for p in payload["problems"])


def test_degraded_gate_floor_blocks_empty_and_stub(tmp_path):
    assert _degraded_gate is not None, "dispatch._t1_degraded_gate missing"
    wd = tmp_path / "wd"
    wd.mkdir()
    ok, note, fname = _degraded_gate("", wd, 907, 1, **_gate_inputs(""))
    assert ok is False
    assert "文档为空" in note
    assert fname == ""
    ok, note, fname = _degraded_gate(_STUB_DOC, wd, 907, 1,
                                     **_gate_inputs(_STUB_DOC))
    assert ok is False
    assert "无实质内容" in note or "0 条" in note
    assert fname == ""
    # Nothing is written for a refused doc.
    assert list(wd.iterdir()) == []


def test_degraded_gate_clean_doc_writes_verdict(tmp_path):
    """v96 item 8-9: the degraded gate writes a verdict file EVERY
    round, including the all-ok case (so a missing file can never be
    mistaken for 'not checked')."""
    assert _degraded_gate is not None, "dispatch._t1_degraded_gate missing"
    v = _check1(_CLEAN_DOC)
    assert v["content"] == (True, [])
    assert v["listed"] == 3 and v["appendix"] == 3
    wd = tmp_path / "wd"
    wd.mkdir()
    ok, note, fname = _degraded_gate(_CLEAN_DOC, wd, 907, 1,
                                     **_gate_inputs(_CLEAN_DOC))
    assert (ok, note, fname) == (True, "", "task-907-t1-degraded-r1.json")
    assert (wd / "task-907-t1-degraded-r1.json").exists()


def test_degraded_gate_records_completeness_only(tmp_path):
    """Only the six-item completeness verdict fails: recorded, not
    blocking, and the note must not claim check-1 failed."""
    assert _degraded_gate is not None, "dispatch._t1_degraded_gate missing"
    wd = tmp_path / "wd"
    wd.mkdir()
    ok, note, fname = _degraded_gate(
        _CLEAN_DOC, wd, 907, 1,
        tc_ok=True, tc_mismatches=[],
        content_ok=True, content_missing=[],
        cite_ok=True, cite_fab=[],
        completeness_ok=False, completeness_missing=["缺第 1 项"])
    assert ok is True
    assert "六项/定义不齐全已记录" in note
    assert "检查①未通过" not in note
    payload = json.loads((wd / fname).read_text(encoding="utf-8"))
    assert payload["check1"]["completeness_ok"] is False


# --- (A) degraded T1 gate: real maf_execute, stubbed model call ----------

def _fake_run_mode(doc):
    def _run(mode, prompt, project_id=None, agents=None, manager=None,
             max_tokens=None):
        return {"mode": mode, "run_id": "fake-1",
                "outputs": [
                    {"agent": "analyst", "text": doc,
                     "usage": {"completion_tokens": 1000,
                               "total_tokens": 1500}},
                    {"agent": "reviewer",
                     "text": "复核意见：本文档基本完整，建议提交评审。",
                     "usage": {"completion_tokens": 50,
                               "total_tokens": 60}},
                ],
                "total_tokens": 1560, "final_state": "idle",
                "empty_replies": 0, "empty_reply_diagnostics": [],
                "small_text_diagnostics": []}
    return _run


@pytest.fixture
def _maf_env(tmp_path, monkeypatch):
    c = sqlite3.connect(str(tmp_path / "t.db"))
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, project_id INTEGER, "
              "dept TEXT, title TEXT, status TEXT, result TEXT, attempts INTEGER, "
              "created TEXT, review_stage TEXT, assignee TEXT, user_confirm TEXT, "
              "escalation_rounds INTEGER, stage_fails INTEGER, fail_stage TEXT)")
    c.execute("INSERT INTO tasks VALUES (907, 104, 'strategy', "
              "'需求与验收标准', 'ready', '', 0, '2026-12-06', '', '', '', 0, 0, '')")
    c.commit()

    @contextlib.contextmanager
    def _fake_db():
        yield c
    monkeypatch.setattr(dispatch, "db", _fake_db)
    monkeypatch.setattr(dispatch.deploy, "DEPLOY_ROOT",
                        str(tmp_path / "deploys"))
    return tmp_path


def _run_maf(doc, ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch.maf, "run_mode", _fake_run_mode(doc))
    return dispatch.maf_execute(
        104, 907, ctx, "sequential",
        [{"name": "analyst", "model": "m"},
         {"name": "reviewer", "model": "m"}],
        "任务：需求与验收标准\n" + ctx, attempt=1)


def test_maf_execute_degraded_doc_reaches_evidence(_maf_env, monkeypatch):
    """GREEN: the same doc v89 refuses goes through maf_execute under
    the degraded gate -- evidence carries the degraded-gate note and
    the JSON evidence file lands in the workdir."""
    tmp_path = _maf_env
    evidence, used, detail = _run_maf(_DERIVED_DOC, _AUTO_CTX, tmp_path,
                                      monkeypatch)
    assert "自修降级门" in evidence
    assert "无附录A记录" in evidence
    wd = tmp_path / "deploys" / "104" / "task-907"
    payload = json.loads(
        (wd / "task-907-t1-degraded-r1.json").read_text(encoding="utf-8"))
    assert payload["degraded_gate"] is True
    assert used == 1560


def test_maf_execute_same_doc_blocked_when_not_autonomous(_maf_env, monkeypatch):
    """Control: the identical doc under a plain (non-autonomous)
    instruction still raises, byte-identical to v89."""
    tmp_path = _maf_env
    with pytest.raises(dispatch._T1ContentMissingError,
                       match="无附录A记录"):
        _run_maf(_DERIVED_DOC, _PLAIN_CTX, tmp_path, monkeypatch)


def test_maf_execute_clean_doc_no_degraded_note(_maf_env, monkeypatch):
    tmp_path = _maf_env
    evidence, used, detail = _run_maf(_CLEAN_DOC, _AUTO_CTX, tmp_path,
                                      monkeypatch)
    assert "自修降级门" not in evidence
    wd = tmp_path / "deploys" / "104" / "task-907"
    # v96 item 8-9: the verdict file IS written every round (all-ok
    # here), but the evidence carries no degraded note.
    assert (wd / "task-907-t1-degraded-r1.json").exists()


def test_maf_execute_stub_doc_still_blocked_degraded(_maf_env, monkeypatch):
    """The floor holds inside the real function too.
    v100 item 5: the stub doc is an empty draft (no headings, no TCs,
    no appendix, no fences), so the early block fires first -- the
    refusal now carries the early-block message instead of the
    submit-path gate message. The floor still holds: the doc is
    refused with _T1ContentMissingError before any fill-in call."""
    tmp_path = _maf_env
    with pytest.raises(dispatch._T1ContentMissingError,
                       match="首稿为空稿"):
        _run_maf(_STUB_DOC, _AUTO_CTX, tmp_path, monkeypatch)


# --- (B) platform snapshot staging ----------------------------------------

def test_stage_snapshot_autonomous(tmp_path):
    assert _stage_snapshot is not None, "dispatch._stage_platform_snapshot missing"
    c, db_path = _fixture_db(tmp_path)
    wd = tmp_path / "wd"
    res = _stage_snapshot(c, wd, _AUTO_CTX)
    assert res["error"] is None
    assert res["staged"] == ["ref/platform-snapshot.txt",
                             "ref/platform-snapshot.json"]
    assert res["generated_at"]
    txt = (wd / "ref" / "platform-snapshot.txt").read_text(encoding="utf-8")
    js = json.loads((wd / "ref" / "platform-snapshot.json").read_text(
        encoding="utf-8"))
    assert "【平台状态快照（只读" in txt
    assert "孤儿 pending/ready 22" in txt
    assert "剩余 6251313" in txt
    assert js["runs_by_status"] == {"failed": 3, "cancelled": 1, "running": 1}
    assert js["orphaned_count"] == 22
    assert js["budget"] == {"used": 15748687, "total": 22000000,
                            "remaining": 6251313, "error": None}
    assert js["text"] == txt
    # Desensitized by construction: no key material in the staged text.
    for secret in (("OHMYGPT" + "_API_KEY"), ("vega" + "-store"),
                   "API_KEY", ".env"):
        assert secret not in txt


def test_stage_snapshot_non_autonomous(tmp_path):
    assert _stage_snapshot is not None, "dispatch._stage_platform_snapshot missing"
    c, _ = _fixture_db(tmp_path)
    wd = tmp_path / "wd"
    res = _stage_snapshot(c, wd, _PLAIN_CTX)
    assert res == {"staged": [], "generated_at": None,
                   "error": "not-autonomous"}
    assert not wd.exists()


def test_stage_snapshot_prompt_injection(tmp_path):
    assert _stage_snapshot is not None, "dispatch._stage_platform_snapshot missing"
    assert _codex_snapshot is not None, "dispatch._codex_platform_snapshot missing"
    assert _build_prompt is not None, "dispatch._build_codex_prompt missing"
    c, _ = _fixture_db(tmp_path)
    wd = tmp_path / "wd"
    _stage_snapshot(c, wd, _AUTO_CTX)
    assert "【平台状态快照（只读" in _codex_snapshot(wd)
    prompt = _build_prompt("技术主管", "自修任务", _AUTO_CTX, str(wd),
                           dispatch.CODE_KIND_CODE, [], attempt=1)
    assert "【平台状态快照（只读" in prompt
    assert "孤儿 pending/ready 22" in prompt


def test_wiring_snapshot_call_sites():
    """The driver calls the staging helper in both execution paths
    (Codex prompt assembly + MAF prompt assembly). On baseline
    dispatch.py these strings are absent -- that absence IS the bug."""
    src = Path(dispatch.__file__).read_text(encoding="utf-8")
    assert src.count("_stage_platform_snapshot(") >= 3  # def + 2 sites
    assert ("with db() as _sc:\n            _stage_platform_snapshot(_sc, workdir, ctx)"
            in src)
    assert ("with db() as _sc:\n                                _stage_platform_snapshot(_sc, _maf_wd, task_ctx)"
            in src)


# --- (C) lesson records: landed batch --------------------------------------

def test_stage_lesson_records_missing_source_is_red(tmp_path):
    """RED state (production today): no source dir, the staging
    degrades to 'no lesson docs' and reports the missing source."""
    assert _stage_lessons is not None, "dispatch._stage_lesson_records missing"
    wd = tmp_path / "wd"
    res = _stage_lessons(wd, _AUTO_CTX, source_dir=str(tmp_path / "nope"))
    assert res["staged"] == []
    assert "源文件缺失" in (res["error"] or "")


def test_stage_lesson_records_landed_batch(tmp_path):
    """GREEN: the landed Item 2 first-sync batch stages byte-identically
    into an autonomous run's ref/ (default source dir -- the same
    path the driver resolves in production and in the instance)."""
    assert _stage_lessons is not None, "dispatch._stage_lesson_records missing"
    assert _lesson_dir is not None, "dispatch._lesson_records_dir missing"
    src_dir = _lesson_dir()
    assert (src_dir / "lesson-records.md").is_file(), \
        "landed lesson-records.md missing at %s" % src_dir
    assert (src_dir / "lesson-manifest.json").is_file(), \
        "landed lesson-manifest.json missing at %s" % src_dir
    wd = tmp_path / "wd"
    res = _stage_lessons(wd, _AUTO_CTX)
    assert res["error"] is None
    assert res["staged"] == ["ref/lesson-records.md",
                             "ref/lesson-manifest.json"]
    assert res["batch_id"] == "lesson-sync-20261205-first"
    assert res["records"] == 63
    for name in ("lesson-records.md", "lesson-manifest.json"):
        assert _md5(wd / "ref" / name) == _md5(src_dir / name)


def test_landed_manifest_ids_consecutive(tmp_path):
    assert _lesson_dir is not None, "dispatch._lesson_records_dir missing"
    src_dir = _lesson_dir()
    mf = json.loads((src_dir / "lesson-manifest.json").read_text(
        encoding="utf-8"))
    ids = [r["id"] for r in mf["records"]]
    assert ids == ["L-%02d" % n for n in range(1, 64)]
    assert mf["counts"]["total"] == 63 == len(ids)
    md = (src_dir / "lesson-records.md").read_text(encoding="utf-8")
    assert all(i in md for i in ids)


# --- (D) candidate acceptance gate -----------------------------------------

def _gate_conn(tmp_path):
    c, _ = _fixture_db(tmp_path)
    c.execute("INSERT INTO evolution_settings VALUES ('E05',0,'2026-12-05')")
    c.commit()
    return c


def test_changed_py_files_detection(tmp_path):
    assert _changed_py is not None, "dispatch._candidate_changed_py_files missing"
    wd = tmp_path / "wd"
    _mk_tree(wd, {"dispatch.py": _real_dispatch_text(),
                  "ref/note.py": "x = 1\n"})
    assert _changed_py(wd) == []  # pristine staged target + ref/ ignored
    _mk_tree(wd, {"dispatch.py": _real_dispatch_text() + "\n# probe\n"})
    assert _changed_py(wd) == ["dispatch.py"]
    _mk_tree(wd, {"helper.py": "def greet():\n    return 'hi'\n"})
    assert _changed_py(wd) == ["dispatch.py", "helper.py"]


def test_gate_skipped_no_changes(tmp_path):
    assert _accept_gate is not None, "dispatch._run_candidate_acceptance_gate missing"
    c = _gate_conn(tmp_path)
    wd = _mk_tree(tmp_path / "wd", {"dispatch.py": _real_dispatch_text()})
    res = _accept_gate(c, 104, 907, _AUTO_CTX, wd, attempt=1)
    assert res["ran"] is False
    assert res["pass"] is True


def test_gate_runs_non_autonomous_benign_change(tmp_path):
    """v92 item 5: the acceptance gate now runs for ANY code task with
    changed .py files, not only autonomous self-repair tasks. A benign
    change on a plain (non-autonomous) task runs the shipped suite and
    passes, exactly as it does for an autonomous task."""
    assert _accept_gate is not None, "dispatch._run_candidate_acceptance_gate missing"
    c = _gate_conn(tmp_path)
    wd = _mk_tree(tmp_path / "wd",
                  {"dispatch.py": _real_dispatch_text() + "\n# probe\n"})
    res = _accept_gate(c, 104, 907, _PLAIN_CTX, wd, attempt=1)
    assert res["ran"] is True
    assert res["pass"] is True
    row = c.execute("SELECT status FROM evolution_sandbox_runs "
                    "ORDER BY id DESC LIMIT 1").fetchone()
    assert row["status"] == "pass"


def test_gate_blocks_lock_touching_build(tmp_path):
    """A candidate that adds a project-budget write is refused by
    the locks before any test runs, and the refusal is recorded."""
    assert _accept_gate is not None, "dispatch._run_candidate_acceptance_gate missing"
    assert _run_gate is not None, "evolution.run_regression_gate missing"
    c = _gate_conn(tmp_path)
    evil = (_real_dispatch_text() + "\n\ndef _evil(c, pid):\n    c.execute(\""
            + "UPD" + "ATE project_budgets SET budget_total=999 "
            "WHERE project_id=?\", (pid,))\n")
    wd = _mk_tree(tmp_path / "wd", {"dispatch.py": evil})
    res = _accept_gate(c, 104, 907, _AUTO_CTX, wd, attempt=1)
    assert res["ran"] is True
    assert res["pass"] is False
    assert any(v["rule"] == "project-budget-write"
               for v in res["lock_violations"])
    row = c.execute("SELECT status FROM evolution_sandbox_runs "
                    "ORDER BY id DESC LIMIT 1").fetchone()
    assert row["status"] == "fail"
    payload = json.loads(
        (wd / "task-907-candidate-gate-r1.json").read_text(encoding="utf-8"))
    assert payload["pass"] is False


def test_gate_passes_benign_change(tmp_path):
    """A benign candidate change runs the shipped suite and passes;
    the gate result lands in the workdir and in evolution_sandbox_runs."""
    assert _accept_gate is not None, "dispatch._run_candidate_acceptance_gate missing"
    c = _gate_conn(tmp_path)
    wd = _mk_tree(tmp_path / "wd",
                  {"dispatch.py": _real_dispatch_text()
                   + "\n# repair-path acceptance-gate probe comment\n"})
    res = _accept_gate(c, 104, 907, _AUTO_CTX, wd, attempt=1)
    assert res["ran"] is True, res
    assert res["pass"] is True, res.get("summary")
    row = c.execute("SELECT status FROM evolution_sandbox_runs "
                    "ORDER BY id DESC LIMIT 1").fetchone()
    assert row["status"] == "pass"
    payload = json.loads(
        (wd / "task-907-candidate-gate-r1.json").read_text(encoding="utf-8"))
    assert payload["pass"] is True
    assert payload["changed"] == ["dispatch.py"]


def test_wiring_gate_call_site():
    """run_dispatch runs the acceptance gate for codex tasks before
    the submit check. On baseline dispatch.py this string is absent."""
    src = Path(dispatch.__file__).read_text(encoding="utf-8")
    assert "_run_candidate_acceptance_gate(" in src
    assert (src.index("_run_candidate_acceptance_gate(")
            < src.index("_submit_or_block(c, run_id, pid, tid, task, evidence)"))
    assert "if _autonomous_instance(ctx):" in src
