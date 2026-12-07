"""Item 1 read tools (user order 2026-12-05): the controlled read tools
for 1号, built on the revised self-repair design.

This file covers what the Item 1 build ADDS on top of the two branches
it merges (self-repair channel + Item 5 E05 fix):
  1. Lesson-records staging: dispatch._stage_lesson_records copies the
     failure-history payload (53 lesson records) into a self-repair
     run's workdir ref/ as staged ref/ docs (design §九补记; item2-sync
     R-01/R-02), byte-identical, all-or-nothing, only for
     autonomous-self-improve runs (same fail-closed gate as the snapshot
     injection), never writing back to the source.
  2. Merge integrity: the rebased candidate really contains BOTH
     branches (self-repair SEE/locks + Item 5 fixed E05), not just one.

The 26 self-repair tests (test_selfrepair_channel.py) and the 20 Item 5
tests (test_item5_evolution_wiring.py) keep covering their own
branches; this file only pins the merge and the new staging code.

Zero tokens, zero model calls. Temp dirs only; the real-payload test
uses pinned fixtures (item1_lesson_records.md /
item1_lesson_manifest.json -- exact copies of the 2026-12-05 dry-run
payload, md5-pinned below), never production paths.
"""
import hashlib
import inspect
import json
import os
from pathlib import Path

import pytest

from src import dispatch
from src import evolution

_FIX = Path(__file__).resolve().parent
# Pinned copies of the Item 2 dry-run payload (2026-12-05).
_FIX_MD = _FIX / "item1_lesson_records.md"
_FIX_MF = _FIX / "item1_lesson_manifest.json"
_FIX_MD_MD5 = "a92098e85c0a76b9054be824419e16d5"
_FIX_MF_MD5 = "84f7b4b54da4244f8e0ec80a9bdd44e7"
_FIX_BATCH = "lesson-sync-20261205-first"

_AUTONOMOUS_CTX = ("自主改进任务 autonomous-self-improve，实例 /root/inst-v68，"
                   "修一个驱动缺陷")
_TAG_ONLY_CTX = "自主改进任务 autonomous-self-improve，无实例路径"
_PATH_ONLY_CTX = "普通任务，实例 /root/inst-v68，无标签"


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _payload(tmp_path, n=3, batch="lesson-sync-test"):
    """Synthetic lesson payload in tmp_path/source/: manifest + doc
    with n sequential L-01.. records. Returns the source dir."""
    src = tmp_path / "source"
    src.mkdir()
    recs = [{"id": "L-%02d" % i, "title": "教训 %d" % i,
             "symptom": "症状 %d" % i, "root_cause": "根因 %d" % i,
             "fix": "修复 %d" % i, "guard_status": "RECORD-ONLY"}
            for i in range(1, n + 1)]
    mf = {"batch_id": batch, "manifest_version": 1,
          "counts": {"total": n, "guarded": 0, "partial": 0,
                     "record_only": n},
          "records": recs}
    (src / "lesson-manifest.json").write_text(
        json.dumps(mf, ensure_ascii=False), encoding="utf-8")
    doc = "# 教训记录\n" + "\n".join(
        "## %s %s\n症状：症状 %d\n根因：根因 %d\n修复：修复 %d\n" % (
            r["id"], r["title"], i, i, i)
        for i, r in enumerate(recs, 1))
    (src / "lesson-records.md").write_text(doc, encoding="utf-8")
    return src


# --- staging: gate -------------------------------------------------------

def test_stage_lesson_records_non_autonomous_noop(tmp_path):
    src = _payload(tmp_path)
    wd = tmp_path / "wd"
    res = dispatch._stage_lesson_records(wd, "普通任务，无标签无实例",
                                         source_dir=src)
    assert res["staged"] == [] and res["error"] == "not-autonomous"
    assert not (wd / "ref").exists()


def test_stage_lesson_records_tag_without_instance_noop(tmp_path):
    src = _payload(tmp_path)
    wd = tmp_path / "wd"
    res = dispatch._stage_lesson_records(wd, _TAG_ONLY_CTX, source_dir=src)
    assert res["staged"] == [] and res["error"] == "not-autonomous"
    assert not (wd / "ref").exists()


def test_stage_lesson_records_instance_without_tag_noop(tmp_path):
    src = _payload(tmp_path)
    wd = tmp_path / "wd"
    res = dispatch._stage_lesson_records(wd, _PATH_ONLY_CTX, source_dir=src)
    assert res["staged"] == [] and res["error"] == "not-autonomous"
    assert not (wd / "ref").exists()


# --- staging: happy path + byte identity ---------------------------------

def test_stage_lesson_records_stages_byte_identical(tmp_path):
    src = _payload(tmp_path, n=3)
    wd = tmp_path / "wd"
    res = dispatch._stage_lesson_records(wd, _AUTONOMOUS_CTX, source_dir=src)
    assert res["error"] is None
    assert res["staged"] == ["ref/lesson-records.md",
                             "ref/lesson-manifest.json"]
    assert res["batch_id"] == "lesson-sync-test" and res["records"] == 3
    for name in ("lesson-records.md", "lesson-manifest.json"):
        assert _md5(wd / "ref" / name) == _md5(src / name)


def test_stage_lesson_records_real_payload(tmp_path):
    """The actual Item 2 dry-run payload (53 records) passes the
    validator and stages byte-identical."""
    assert _md5(_FIX_MD) == _FIX_MD_MD5
    assert _md5(_FIX_MF) == _FIX_MF_MD5
    src = tmp_path / "source"
    src.mkdir()
    (src / "lesson-records.md").write_bytes(_FIX_MD.read_bytes())
    (src / "lesson-manifest.json").write_bytes(_FIX_MF.read_bytes())
    wd = tmp_path / "wd"
    res = dispatch._stage_lesson_records(wd, _AUTONOMOUS_CTX, source_dir=src)
    assert res["error"] is None
    assert res["batch_id"] == _FIX_BATCH and res["records"] == 53
    assert _md5(wd / "ref" / "lesson-records.md") == _FIX_MD_MD5
    assert _md5(wd / "ref" / "lesson-manifest.json") == _FIX_MF_MD5


def test_stage_lesson_records_never_writes_source(tmp_path):
    src = _payload(tmp_path, n=3)
    before = {n: _md5(src / n) for n in
              ("lesson-records.md", "lesson-manifest.json")}
    wd = tmp_path / "wd"
    dispatch._stage_lesson_records(wd, _AUTONOMOUS_CTX, source_dir=src)
    after = {n: _md5(src / n) for n in
             ("lesson-records.md", "lesson-manifest.json")}
    assert before == after


def test_stage_lesson_records_restores_modified_copy(tmp_path):
    src = _payload(tmp_path, n=3)
    wd = tmp_path / "wd"
    dispatch._stage_lesson_records(wd, _AUTONOMOUS_CTX, source_dir=src)
    (wd / "ref" / "lesson-records.md").write_text("模型改过的副本",
                                                 encoding="utf-8")
    res = dispatch._stage_lesson_records(wd, _AUTONOMOUS_CTX, source_dir=src)
    assert res["error"] is None
    assert _md5(wd / "ref" / "lesson-records.md") == _md5(src / "lesson-records.md")


# --- staging: fail-closed validation --------------------------------------

def test_stage_lesson_records_missing_source_degrades(tmp_path):
    wd = tmp_path / "wd"
    res = dispatch._stage_lesson_records(
        wd, _AUTONOMOUS_CTX, source_dir=tmp_path / "no-such-dir")
    assert res["staged"] == [] and res["records"] == 0
    assert res["missing"] and "缺失" in (res["error"] or "")
    assert not (wd / "ref").exists()


def test_stage_lesson_records_bad_manifest_stages_nothing(tmp_path):
    src = _payload(tmp_path, n=3)
    (src / "lesson-manifest.json").write_text("{not json", encoding="utf-8")
    wd = tmp_path / "wd"
    res = dispatch._stage_lesson_records(wd, _AUTONOMOUS_CTX, source_dir=src)
    assert res["staged"] == [] and res["error"] is not None
    assert not (wd / "ref" / "lesson-manifest.json").exists()
    assert not (wd / "ref" / "lesson-records.md").exists()


def test_stage_lesson_records_doc_missing_record_stages_nothing(tmp_path):
    src = _payload(tmp_path, n=3)
    doc = (src / "lesson-records.md").read_text(encoding="utf-8")
    (src / "lesson-records.md").write_text(
        doc.replace("L-03", "L-99"), encoding="utf-8")
    wd = tmp_path / "wd"
    res = dispatch._stage_lesson_records(wd, _AUTONOMOUS_CTX, source_dir=src)
    assert res["staged"] == [] and "L-03" in (res["error"] or "")


def test_stage_lesson_records_nonsequential_ids_stages_nothing(tmp_path):
    src = _payload(tmp_path, n=3)
    mf = json.loads((src / "lesson-manifest.json").read_text(encoding="utf-8"))
    mf["records"][2]["id"] = "L-05"
    (src / "lesson-manifest.json").write_text(
        json.dumps(mf, ensure_ascii=False), encoding="utf-8")
    wd = tmp_path / "wd"
    res = dispatch._stage_lesson_records(wd, _AUTONOMOUS_CTX, source_dir=src)
    assert res["staged"] == [] and res["error"] is not None


# --- wiring + merge integrity ---------------------------------------------

def test_lesson_staging_wired_into_codex_execute():
    src = inspect.getsource(dispatch.codex_execute)
    assert "_stage_lesson_records(workdir, ctx)" in src


def test_merged_candidate_has_both_branches():
    """Rebase pin: the candidate must contain the self-repair SEE/locks
    AND the Item 5 fixed E05 -- a merge that dropped either side fails
    here. On the v78 baseline every hasattr below is False."""
    assert callable(getattr(evolution, "platform_snapshot", None))
    assert callable(getattr(evolution, "detect_orphaned_tasks", None))
    assert callable(getattr(evolution, "check_repair_locks", None))
    assert callable(getattr(evolution, "_sandbox_env", None))
    assert callable(getattr(evolution, "check_dispatch_allowed", None))
    assert "getattr" in getattr(evolution, "E05_BANNED_NAMES", set())
    assert callable(getattr(dispatch, "_codex_platform_snapshot", None))
    assert callable(getattr(dispatch, "_stage_lesson_records", None))
    assert callable(getattr(dispatch, "_lesson_records_dir", None))
    # Item 5 F9 fail-closed branch present in the merged evolution.
    assert "needs_human_review" in inspect.getsource(evolution.post_deploy_check)


def test_merged_sandbox_env_scrubs_production_paths(monkeypatch):
    """Behavioural pin for the Item 5 side of the merge: the sandbox
    env carries no production ONE_* paths even when the parent env
    does (the v78 N1 leak)."""
    monkeypatch.setenv("ONE_DB", "/root/one-os/data/one.db")
    monkeypatch.setenv("ONE_OS_ROOT", "/root/one-os")
    env = evolution._sandbox_env()
    assert "ONE_DB" not in env and "ONE_OS_ROOT" not in env
    assert env.get("PATH")


def test_lesson_records_dir_default_is_repo_relative(monkeypatch):
    monkeypatch.delenv("ONE_LESSON_RECORDS_DIR", raising=False)
    d = dispatch._lesson_records_dir()
    assert d.name == "lesson-records"
    assert d.parent.name == "data"
    # Never resolves to the production root from an instance copy:
    # it is derived from this file's own location.
    assert str(d).startswith(str(Path(dispatch.__file__).resolve().parent.parent))
