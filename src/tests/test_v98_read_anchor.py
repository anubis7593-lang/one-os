"""v98 on-demand read anchor fix (run 100 eleventh resume, observer
report OBS-RUN100-RESUME11-20261206; zero Token, zero model calls).

The eleventh resume died failed (2026-12-06 21:11:45 CST, +388,261,
zero candidates). The terminal cause was a DRIVER defect, not an
analyst error: the on-demand read executor anchored every relative
path at the production repo root (/root/one-os), never at the task
workdir (/root/one-os/deploys/104/task-907/). Round-3 analyst did the
one correct thing -- a real read of
[读文件:archive-before-run100/task-907-maf-sequential-analyst-filled-r3.txt:1-50]
-- and the driver still returned "文件不存在", although the file is
really on disk (23,539 bytes, md5 ac3ec699). Dept #683 then failed
the round on "基线文件实测不存在". The tenth resume's r2 "基线路径
过期" and this resume's r3 "基线路径实测不存在" are the same anchor
defect in two rounds' clothing.

Fixes in this candidate:

  1. P0 -- workdir-anchored reads (HEAD, no re-dispatch without it):
     _maf_read_file takes an optional workdir; a relative path is
     resolved workdir-first (any file under the task workdir,
     including its ref/ and archive-before-run100/ subdirectories),
     then repo-root. The three existing guards are kept and
     strengthened, never weakened: no "..", no absolute path, and the
     resolved path must stay inside the workdir or inside the repo
     root (containment by is_relative_to on the resolved path, so a
     symlink escaping both roots is rejected, not just a ".." string).
     Readable scope is ONLY the task workdir + the repo root -- no
     arbitrary filesystem reads.
  2. Instruction-embedded read markers are no longer re-executed
     every round: _maf_on_demand_reads keeps a per-task ledger
     (task-<tid>-ondemand-reads-ledger.json) in the workdir. A
     [读文件:...] request identical to one already executed for this
     task reuses the cached result when the resolved file is
     unchanged (same resolved path + size + mtime_ns, or still
     missing in both roots); the audit marks it reused:true. A
     changed file, a newly appeared file, or any non-file kind
     (搜/查函数/查日志/查任务/查Git) executes fresh. Within one
     round the same marker twice also executes once.
  3. P2 -- the literal ellipsis placeholder: r1's 5 markers all had
     spec "…" (U+2026), which was NOT in _MAF_READ_PLACEHOLDER_SPECS,
     so the executor ran them as real requests (read file "…" ->
     not found; grep "…" -> 20 hits in source comments) and the
     fill-in maker call burned 27,522 tokens on them. A bare
     placeholder literal ("…", "...", "..", ".", "……" and the like)
     is now recognised as a placeholder by both the executor and the
     fill-in real-count, so an all-ellipsis draft skips the fill-in
     maker call entirely. Real-request semantics are unchanged: a
     concrete path / function / pattern / task id still executes.

Run: pytest -q src/tests/test_v98_read_anchor.py
"""

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_CANDIDATE_ROOT = _HERE.parent.parent
sys.path.insert(0, str(_CANDIDATE_ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="v98-test-"))
os.environ["ONE_DB"] = str(_TMP / "one.db")
os.environ["ONE_ENABLE_AI"] = "yes"
os.environ["ONE_FUSED_DIR"] = str(_HERE / "fake-fused")
os.environ["ONE_TOKEN"] = ""

from src import db as _db  # noqa: E402
from src import dispatch  # noqa: E402

_db.init()

# The eleventh resume's baseline file, in miniature: the exact
# relative path the r3 analyst requested, under the workdir.
_ARCHIVE_REL = "archive-before-run100/task-907-maf-sequential-analyst-filled-r3.txt"
_ARCHIVE_LINES = ["基线稿第 %d 行：内容哈希豁免定义。" % i for i in range(1, 61)]


def _make_roots(tmp_path, archive_lines=None):
    """A fake repo root (with src/) and a fake task workdir holding
    the archive baseline file. Returns (repo_root, workdir)."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "dispatch.py").write_text(
        "def _maf_execute_read_requests():\n    pass\n", encoding="utf-8")
    wd = tmp_path / "task-907"
    arch = wd / _ARCHIVE_REL
    arch.parent.mkdir(parents=True)
    arch.write_text("\n".join(archive_lines if archive_lines is not None
                              else _ARCHIVE_LINES) + "\n", encoding="utf-8")
    return repo, wd


def _archive_md5(wd):
    return hashlib.md5((wd / _ARCHIVE_REL).read_bytes()).hexdigest()


# ================= P0: workdir-anchored reads =================

def test_read_file_resolves_workdir_archive_path(tmp_path):
    """The r3 request, verbatim: the archive path under the workdir
    returns real content (lines 1-50), not '文件不存在'."""
    repo, wd = _make_roots(tmp_path)
    res = dispatch._maf_read_file(
        repo, "%s:1-50" % _ARCHIVE_REL, workdir=wd)
    assert "文件不存在" not in res
    assert "【读文件】%s 第 1-50 行（共 60 行）" % _ARCHIVE_REL in res
    assert "1: 基线稿第 1 行" in res
    assert "50: 基线稿第 50 行" in res
    assert "51: 基线稿第 51 行" not in res
    assert hashlib.md5((wd / _ARCHIVE_REL).read_bytes()).hexdigest() == _archive_md5(wd)


def test_read_file_prefers_workdir_over_repo(tmp_path):
    """The same relative path in both roots: the workdir copy wins
    (the task's own file is the one the analyst means)."""
    repo, wd = _make_roots(tmp_path)
    (repo / _ARCHIVE_REL).parent.mkdir(parents=True, exist_ok=True)
    (repo / _ARCHIVE_REL).write_text("仓库根的旧副本。\n", encoding="utf-8")
    res = dispatch._maf_read_file(
        repo, "%s:1-5" % _ARCHIVE_REL, workdir=wd)
    assert "基线稿第 1 行" in res
    assert "仓库根的旧副本" not in res


def test_read_file_repo_root_still_works(tmp_path):
    """Repo-root reads are unchanged: src/ files still resolve, with
    or without a workdir."""
    repo, wd = _make_roots(tmp_path)
    res = dispatch._maf_read_file(repo, "src/dispatch.py:1-2", workdir=wd)
    assert "def _maf_execute_read_requests" in res
    res2 = dispatch._maf_read_file(repo, "src/dispatch.py:1-2")
    assert "def _maf_execute_read_requests" in res2


def test_read_file_missing_in_both_roots_still_reports_missing(tmp_path):
    """A path in neither root still reports '文件不存在' (the honest
    miss is kept, not turned into a silent empty)."""
    repo, wd = _make_roots(tmp_path)
    res = dispatch._maf_read_file(repo, "archive-before-run100/nope.txt:1-5", workdir=wd)
    assert "【读文件缺失】" in res and "文件不存在" in res


def test_read_file_dotdot_and_absolute_still_rejected(tmp_path):
    """The three guards are kept: '..' and absolute paths are
    rejected even with a workdir (no widening of the readable
    scope)."""
    repo, wd = _make_roots(tmp_path)
    assert "读文件无效" in dispatch._maf_read_file(
        repo, "../outside.txt:1-5", workdir=wd)
    assert "读文件无效" in dispatch._maf_read_file(
        repo, "/etc/passwd:1-5", workdir=wd)
    assert "读文件无效" in dispatch._maf_read_file(
        repo, "archive-before-run100/../../outside.txt:1-5", workdir=wd)


def test_read_file_symlink_escaping_both_roots_rejected(tmp_path):
    """A symlink inside the workdir pointing outside both roots
    must not smuggle an arbitrary file in (containment is checked
    on the RESOLVED path, not the literal one)."""
    repo, wd = _make_roots(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("SECRET-NOT-FOR-READ\n", encoding="utf-8")
    (wd / "link.txt").symlink_to(outside)
    res = dispatch._maf_read_file(repo, "link.txt:1-5", workdir=wd)
    assert "SECRET-NOT-FOR-READ" not in res
    assert "读文件无效" in res


def test_execute_read_requests_workdir_file_audit_names_workdir(tmp_path):
    """The shared executor passes the workdir through, and the audit
    records which root actually served the read."""
    repo, wd = _make_roots(tmp_path)
    results, audit = dispatch._maf_execute_read_requests(
        [("读文件", "%s:1-3" % _ARCHIVE_REL),
         ("搜", "_maf_execute_read_requests")],
        repo, workdir=wd)
    assert len(results) == 2
    assert "基线稿第 1 行" in results[0]
    assert "def _maf_execute_read_requests" in results[1]
    assert audit[0]["executed"] is True
    assert audit[0].get("resolved_root") == "workdir"
    assert audit[1].get("resolved_root") in (None, "repo")


# ================= item 2: cross-round dedup =================

def test_on_demand_reads_reuses_unchanged_file_across_rounds(tmp_path):
    """The observer's key-point-3 complaint: the instruction's
    historical marker executed fresh every round with the same
    58-char miss. Round 2 with the same instruction and an
    unchanged file reuses round 1's result (reused:true) instead
    of executing again -- same text the analyst sees, no fresh
    execution, no audit pollution."""
    repo, wd = _make_roots(tmp_path)
    ctx = "核对基线：[读文件:%s:1-50]。" % _ARCHIVE_REL
    block1 = dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=1)
    assert "基线稿第 1 行" in block1
    audit1 = json.loads((wd / "task-907-ondemand-reads-r1.json").read_text(encoding="utf-8"))
    assert audit1["requests"][0].get("reused") is not True
    block2 = dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=2)
    assert block2 == block1
    audit2 = json.loads((wd / "task-907-ondemand-reads-r2.json").read_text(encoding="utf-8"))
    assert audit2["requests"][0].get("reused") is True
    assert audit2["requests"][0]["executed"] is True
    assert (wd / "task-907-ondemand-reads-ledger.json").exists()


def test_on_demand_reads_reexecutes_after_file_changes(tmp_path):
    """Reuse is freshness-checked: when the file's content changes
    between rounds, round 2 executes fresh and shows the new
    content (no stale cache)."""
    repo, wd = _make_roots(tmp_path)
    ctx = "核对基线：[读文件:%s:1-3]。" % _ARCHIVE_REL
    block1 = dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=1)
    assert "基线稿第 1 行" in block1
    (wd / _ARCHIVE_REL).write_text(
        "\n".join("改写后第 %d 行。" % i for i in range(1, 61)) + "\n",
        encoding="utf-8")
    block2 = dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=2)
    assert "改写后第 1 行" in block2
    audit2 = json.loads((wd / "task-907-ondemand-reads-r2.json").read_text(encoding="utf-8"))
    assert audit2["requests"][0].get("reused") is not True


def test_on_demand_reads_missing_stays_reused_until_file_appears(tmp_path):
    """A miss is cached only while the file stays missing: round 2
    reuses the '文件不存在' notice, but once the file appears round
    3 executes fresh and returns its content."""
    repo, wd = _make_roots(tmp_path)
    (wd / _ARCHIVE_REL).unlink()
    ctx = "核对基线：[读文件:%s:1-5]。" % _ARCHIVE_REL
    block1 = dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=1)
    assert "文件不存在" in block1
    block2 = dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=2)
    assert "文件不存在" in block2
    audit2 = json.loads((wd / "task-907-ondemand-reads-r2.json").read_text(encoding="utf-8"))
    assert audit2["requests"][0].get("reused") is True
    (wd / _ARCHIVE_REL).write_text("后来出现的内容。\n", encoding="utf-8")
    block3 = dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=3)
    assert "后来出现的内容" in block3
    audit3 = json.loads((wd / "task-907-ondemand-reads-r3.json").read_text(encoding="utf-8"))
    assert audit3["requests"][0].get("reused") is not True


def test_on_demand_reads_dedups_within_round(tmp_path):
    """The same marker twice in ONE instruction executes once; the
    second occurrence reuses the first's result in the same round."""
    repo, wd = _make_roots(tmp_path)
    ctx = ("核对基线：[读文件:%s:1-3]，再次核对：[读文件:%s:1-3]。"
           % (_ARCHIVE_REL, _ARCHIVE_REL))
    block = dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=1)
    assert "基线稿第 1 行" in block
    audit = json.loads((wd / "task-907-ondemand-reads-r1.json").read_text(encoding="utf-8"))
    assert len(audit["requests"]) == 2
    assert audit["requests"][0].get("reused") is not True
    assert audit["requests"][1].get("reused") is True


def test_on_demand_reads_non_file_kinds_always_execute_fresh(tmp_path):
    """Only [读文件] is cached: a [搜] request executes fresh every
    round (source / DB state can change between rounds, so no
    stale reuse for it)."""
    repo, wd = _make_roots(tmp_path)
    ctx = "核对：[搜:_maf_execute_read_requests]。"
    dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=1)
    dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=2)
    audit2 = json.loads((wd / "task-907-ondemand-reads-r2.json").read_text(encoding="utf-8"))
    assert audit2["requests"][0].get("reused") is not True
    assert audit2["requests"][0]["executed"] is True


# ================= P2: literal-ellipsis placeholders =================

def test_ellipsis_spec_is_placeholder_in_executor(tmp_path):
    """r1's 5 markers all had spec '…' and were executed as real
    requests (read '…' -> not found; grep '…' -> 20 comment hits).
    A bare '…' is a placeholder literal: skipped, never executed,
    named in the audit as executed:false."""
    repo, wd = _make_roots(tmp_path)
    results, audit = dispatch._maf_execute_read_requests(
        [("读文件", "…"), ("搜", "…"), ("查函数", "…"),
         ("搜", "..."), ("读文件", "……")],
        repo, workdir=wd)
    assert results == []
    assert len(audit) == 5
    assert all(a["executed"] is False and a["reason"] == "placeholder"
               for a in audit)


def test_ellipsis_placeholder_alert_named_in_block(tmp_path):
    """The instruction-path alert names the skipped '…' items, so
    the analyst sees they were NOT executed and must not cite them."""
    repo, wd = _make_roots(tmp_path)
    ctx = "核对：[读文件:…] 与 [搜:…]。"
    block = dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=1)
    assert "格式范例的字面量" in block
    assert "…" in block
    assert "未执行" in block
    audit = json.loads((wd / "task-907-ondemand-reads.json").read_text(encoding="utf-8"))
    assert audit["placeholders_skipped"] == 2


def test_fillin_skips_when_only_ellipsis_markers(monkeypatch, tmp_path):
    """An all-'…' draft must NOT trigger the fill-in maker call at
    all (r1 burned 27,522 tokens on exactly this): no gateway.ask,
    no adoption, original draft kept."""
    repo, wd = _make_roots(tmp_path)
    draft = ("## 草稿\n\n核对：[读文件:…]、[搜:…]、[查函数:…]。\n"
             "结论：待填。\n")
    res = {"outputs": [
        {"agent": "analyst", "text": draft,
         "usage": {"total_tokens": 100, "completion_tokens": 100}},
        {"agent": "reviewer", "text": "复核：通过。",
         "usage": {"total_tokens": 50, "completion_tokens": 50}},
    ]}
    agents = [
        {"name": "analyst", "model": "m-analyst", "instructions": "你是分析员。"},
        {"name": "reviewer", "model": "m-reviewer", "instructions": "你是复核员。"},
    ]

    def _no_ask(*a, **k):
        raise AssertionError("gateway.ask must not be called for all-placeholder drafts")

    monkeypatch.setattr(dispatch.gateway, "ask", _no_ask)
    info, note, used = dispatch._maf_fillin_analyst_markers(
        res, agents, 104, 907, "sequential", str(wd), 1)
    assert info is None
    assert used == 0
    assert res["outputs"][0]["text"] == draft
    audit = json.loads((wd / "task-907-ondemand-reads-analyst-r1.json").read_text(encoding="utf-8"))
    assert audit["placeholders_skipped"] == 3
    assert all(a["executed"] is False for a in audit["requests"])


def test_real_requests_still_execute_beside_ellipsis(tmp_path):
    """The ellipsis rule does not swallow real requests: a concrete
    path next to a '…' still executes, and the placeholder is still
    skipped (and does not consume one of the 8 slots)."""
    repo, wd = _make_roots(tmp_path)
    results, audit = dispatch._maf_execute_read_requests(
        [("读文件", "…"), ("读文件", "%s:1-2" % _ARCHIVE_REL)],
        repo, workdir=wd)
    assert len(results) == 1
    assert "基线稿第 1 行" in results[0]
    assert audit[0]["executed"] is False
    assert audit[1]["executed"] is True
