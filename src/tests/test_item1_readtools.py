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







# --- staging: happy path + byte identity ---------------------------------









# --- staging: fail-closed validation --------------------------------------









# --- wiring + merge integrity ---------------------------------------------





def test_merged_sandbox_env_scrubs_production_paths(monkeypatch):
    """Behavioural pin for the Item 5 side of the merge: the sandbox
    env carries no production ONE_* paths even when the parent env
    does (the v78 N1 leak)."""
    monkeypatch.setenv("ONE_DB", "/root/one-os/data/one.db")
    monkeypatch.setenv("ONE_OS_ROOT", "/root/one-os")
    env = evolution._sandbox_env()
    assert "ONE_DB" not in env and "ONE_OS_ROOT" not in env
    assert env.get("PATH")


