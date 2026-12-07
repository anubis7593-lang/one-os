"""v99 on-demand read: 4000-char truncation fix + [算哈希:path] +
placeholder path-part gap (run 100 twelfth resume, observer report
OBS-RUN100-RESUME12-20261206; zero Token, zero model calls).

The twelfth resume died failed (2026-12-06 22:22:17 CST, +492,287,
zero candidates). The terminal cause was three P0 driver/structure
defects, not a task-definition defect (observer section 6):

  1. Single-read truncation (HEAD): a 1-221 read of the 221-line
     baseline returned exactly 4000 chars (line 63); no round ever
     retrieved lines 64-221, so full-text verification was
     objectively impossible in-round. The caps are raised:
     per-result 4000 -> 32000, total 12000 -> 64000 (~16000
     tokens, well inside the 50000-token first-round prompt budget).
  2. [算哈希:path]: TC1-B's two content hashes deferred six rounds
     running (eleventh r1/r2/r3 + twelfth r1/r2/r3) because the T1
     analyst has no SHA-256 execution path. The driver now hashes
     the named file and returns the hex digest, so the A/B
     comparison can be done inside T1. Canonical content: the
     file's lines joined with "\n", NO trailing newline -- the
     join convention the resume-12 observer verified against the
     live baseline (2c2484c1...; with a trailing newline it would
     be c23f39d5...).
  3. Placeholder path-part gap: r2's "[读文件:...:1-50]" (the path
     component is "...") executed (21 chars) because
     _maf_is_placeholder_spec only recognised bare specs. A
     placeholder literal used as the path itself (or as one of its
     "/" components) is now a placeholder.

Run: pytest -q src/tests/test_v99_read_trunc_hash.py
"""

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_CANDIDATE_ROOT = _HERE.parent.parent
sys.path.insert(0, str(_CANDIDATE_ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="v99-test-"))
os.environ["ONE_DB"] = str(_TMP / "one.db")
os.environ["ONE_ENABLE_AI"] = "yes"
os.environ["ONE_FUSED_DIR"] = str(_HERE / "fake-fused")
os.environ["ONE_TOKEN"] = ""

from src import db as _db  # noqa: E402
from src import dispatch  # noqa: E402

_db.init()

# The twelfth resume's baseline file, in miniature: 221 lines under
# the workdir archive path, each line long enough that the full read
# with line numbers is ~18k chars (the real file is 27,321 bytes /
# 221 lines, ~29k chars with line numbers -- same order of scale).
_ARCHIVE_REL = "archive-before-run100/task-907-maf-sequential-analyst-filled-r3.txt"
_LINE = ("基线稿第 %03d 行：内容哈希豁免定义，围栏字符之外的全部内容均参与哈希，"
         "逐行核对一致性，缺失一行即不通过；围栏缺失的文档不得主张内容豁免，"
         "形态检查仍须逐项执行。")
_BASELINE_LINES = [_LINE % i for i in range(1, 222)]


def _make_roots(tmp_path, n_lines=221):
    """A fake repo root (with src/) and a fake task workdir holding
    the archive baseline file. Returns (repo_root, workdir)."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "dispatch.py").write_text(
        "def _maf_execute_read_requests():\n    pass\n", encoding="utf-8")
    wd = tmp_path / "task-907"
    arch = wd / _ARCHIVE_REL
    arch.parent.mkdir(parents=True)
    arch.write_text("\n".join(_BASELINE_LINES[:n_lines]) + "\n", encoding="utf-8")
    return repo, wd


def _expected_hash(lines):
    """The canonical content hash: lines joined with "\\n", NO
    trailing newline (the resume-12 observer's convention)."""
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


# ================= item 1: 4000-char truncation =================

def test_full_baseline_read_returns_all_221_lines(tmp_path):
    """The resume-12 bottleneck, verbatim: a 1-221 read must return
    line 221, not stop at line 63 (the 4000-char truncation)."""
    repo, wd = _make_roots(tmp_path)
    results, audit = dispatch._maf_execute_read_requests(
        [("读文件", "%s:1-221" % _ARCHIVE_REL)], repo, workdir=wd)
    assert len(results) == 1
    assert "1: 基线稿第 001 行" in results[0]
    assert "221: 基线稿第 221 行" in results[0]
    assert audit[0]["chars"] > 4000
    assert audit[0]["executed"] is True


def test_open_ended_read_returns_all_221_lines(tmp_path):
    """1-9999 (the observer's second truncated read) also returns
    the full file, not the first 4000 chars."""
    repo, wd = _make_roots(tmp_path)
    results, audit = dispatch._maf_execute_read_requests(
        [("读文件", "%s:1-9999" % _ARCHIVE_REL)], repo, workdir=wd)
    assert "221: 基线稿第 221 行" in results[0]
    assert audit[0]["chars"] > 4000


def test_total_cap_is_64000_not_12000(tmp_path):
    """Four full-baseline reads (~18k chars each) through the
    instruction path: the block is bounded by the new 64000 total,
    not the old 12000."""
    repo, wd = _make_roots(tmp_path)
    ctx = "核对基线：" + "、".join(
        "[读文件:%s:1-221]" % _ARCHIVE_REL for _ in range(4)) + "。"
    block = dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=1)
    audit = json.loads((wd / "task-907-ondemand-reads-r1.json").read_text(encoding="utf-8"))
    assert audit["total_chars"] == 64000
    assert "221: 基线稿第 221 行" in block


def test_instruction_block_header_states_new_caps(tmp_path):
    """The injected block header documents the raised caps, so the
    analyst (and the observer) sees the real limits."""
    repo, wd = _make_roots(tmp_path)
    ctx = "核对基线：[读文件:%s:1-3]。" % _ARCHIVE_REL
    block = dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=1)
    assert "每项 ≤32000 字符" in block
    assert "总计 ≤64000 字符" in block


# ================= item 2: [算哈希:path] =================

def test_hash_regex_matches(tmp_path):
    """The marker regex recognises the new kind (v98 base: no
    match, so an analyst's [算哈希:...] marker was invisible)."""
    found = dispatch._MAF_READ_RE.findall(
        "[算哈希:%s] 与 [读文件:%s:1-3]。" % (_ARCHIVE_REL, _ARCHIVE_REL))
    assert found == [("算哈希", _ARCHIVE_REL),
                     ("读文件", "%s:1-3" % _ARCHIVE_REL)]


def test_hash_file_returns_sha256_matching_independent(tmp_path):
    """The driver hash equals an independently computed SHA-256 of
    the canonical content, and the audit names the serving root."""
    repo, wd = _make_roots(tmp_path)
    results, audit = dispatch._maf_execute_read_requests(
        [("算哈希", _ARCHIVE_REL)], repo, workdir=wd)
    assert len(results) == 1
    assert _expected_hash(_BASELINE_LINES) in results[0]
    assert "221 行" in results[0]
    assert audit[0]["executed"] is True
    assert audit[0].get("resolved_root") == "workdir"


def test_hash_convention_is_join_no_trailing_newline(tmp_path):
    """The join convention is pinned: a 3-line file on disk ends
    with a newline, but the hashed content has none -- the driver
    hash must equal sha256("a\\nb\\nc"), NOT sha256("a\\nb\\nc\\n").
    (The resume-12 observer verified the same distinction on the
    live baseline: 2c2484c1... vs c23f39d5....)"""
    repo, wd = _make_roots(tmp_path)
    tiny = wd / "tiny.txt"
    tiny.write_text("a\nb\nc\n", encoding="utf-8")
    results, _audit = dispatch._maf_execute_read_requests(
        [("算哈希", "tiny.txt")], repo, workdir=wd)
    assert hashlib.sha256("a\nb\nc".encode("utf-8")).hexdigest() in results[0]
    assert hashlib.sha256("a\nb\nc\n".encode("utf-8")).hexdigest() not in results[0]


def test_hash_missing_and_invalid(tmp_path):
    """Missing / guarded / non-text paths get honest hash errors,
    not a fabricated digest. (The absolute-path case uses
    /abs/path.txt, not /etc/passwd: the executor's pre-existing
    desensitiser strips any line containing "passwd", so that
    message would come back empty -- v98 limitation 3, out of
    scope for this fix.)"""
    repo, wd = _make_roots(tmp_path)
    (wd / "blob.bin").write_bytes(b"\x00\x01\x02\x03")
    results, _audit = dispatch._maf_execute_read_requests(
        [("算哈希", "archive-before-run100/nope.txt"),
         ("算哈希", "../outside.txt"),
         ("算哈希", "/abs/path.txt"),
         ("算哈希", "blob.bin")],
        repo, workdir=wd)
    assert "【算哈希缺失】" in results[0] and "文件不存在" in results[0]
    assert "【算哈希无效】" in results[1]
    assert "【算哈希无效】" in results[2]
    assert "【算哈希无效】" in results[3]


def test_hash_placeholder_spec_skipped(tmp_path):
    """The format-example literal [算哈希:path] is a placeholder
    (same v96 rule as the other kinds), never executed."""
    repo, wd = _make_roots(tmp_path)
    results, audit = dispatch._maf_execute_read_requests(
        [("算哈希", "path")], repo, workdir=wd)
    assert results == []
    assert len(audit) == 1
    assert audit[0]["executed"] is False
    assert audit[0]["reason"] == "placeholder"


def test_hash_executes_fresh_each_round(tmp_path):
    """A hash is never ledger-cached: two rounds with the same
    [算哈希] marker both execute fresh (a hash is one disk read,
    and freshness is the point -- unlike [读文件] reuse)."""
    repo, wd = _make_roots(tmp_path)
    ctx = "核对哈希：[算哈希:%s]。" % _ARCHIVE_REL
    dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=1)
    dispatch._maf_on_demand_reads(ctx, str(wd), 907, attempt=2)
    audit2 = json.loads((wd / "task-907-ondemand-reads-r2.json").read_text(encoding="utf-8"))
    assert audit2["requests"][0]["executed"] is True
    assert audit2["requests"][0].get("reused") is not True


def test_hash_in_fillin_prompt(monkeypatch, tmp_path):
    """End to end through the analyst fill-in path: an analyst
    draft carrying [算哈希:...] gets the digest in the maker
    prompt, and the fill-in is adopted (v98 base: the regex never
    matched the marker, so the prompt had no hash)."""
    repo, wd = _make_roots(tmp_path)
    expected = _expected_hash(_BASELINE_LINES)
    draft = ("## 草稿\n\n基线哈希：[算哈希:%s]。\n"
             "基线内容：[读文件:%s:1-3]。\n结论：待填。\n"
             % (_ARCHIVE_REL, _ARCHIVE_REL))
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
    prompts = []

    def _fake_ask(prompt, model=None, project_id=None, role=None, **kw):
        prompts.append((role, prompt))
        if role == "maker":
            filled = draft + "\n已填：哈希 %s。\n" % expected + ("补字" * 200)
            return filled, 10
        return "复核：通过。", 5

    monkeypatch.setattr(dispatch.gateway, "ask", _fake_ask)
    info, note, used = dispatch._maf_fillin_analyst_markers(
        res, agents, 104, 907, "sequential", str(wd), 1)
    assert info is not None
    assert info["requests_executed"] == 2
    maker_prompts = [p for r, p in prompts if r == "maker"]
    assert len(maker_prompts) == 1
    assert expected in maker_prompts[0]
    assert "【算哈希】" in maker_prompts[0]
    assert res["outputs"][0].get("filled") is True


# ================= item 3: placeholder path-part gap =================

def test_dotdotdot_path_component_is_placeholder(tmp_path):
    """The exact resume-12 r2 case: "[读文件:...:1-50]" -- the path
    component is "..." -- is a placeholder, never executed (v98
    base: executed, 21 chars)."""
    repo, wd = _make_roots(tmp_path)
    results, audit = dispatch._maf_execute_read_requests(
        [("读文件", "...:1-50")], repo, workdir=wd)
    assert results == []
    assert len(audit) == 1
    assert audit[0]["executed"] is False
    assert audit[0]["reason"] == "placeholder"


def test_placeholder_path_component_variants(tmp_path):
    """Other forms of the same gap: "..." as a middle component,
    a bare "…" path, "xxx" as a path, and the same gap for
    [算哈希]."""
    repo, wd = _make_roots(tmp_path)
    results, audit = dispatch._maf_execute_read_requests(
        [("读文件", "archive-before-run100/.../x.txt:1-5"),
         ("读文件", "…:1-5"),
         ("读文件", "xxx:1-5"),
         ("算哈希", "...")],
        repo, workdir=wd)
    assert results == []
    assert len(audit) == 4
    assert all(a["executed"] is False and a["reason"] == "placeholder"
               for a in audit)


def test_real_paths_not_swallowed_by_component_check(tmp_path):
    """The component check must not swallow real paths: a "./"
    prefix is a valid relative path, a plain repo path executes,
    and ".." still goes to the read guard (which returns the
    "读文件无效" message the v98 tests pin), not to the
    placeholder branch."""
    repo, wd = _make_roots(tmp_path)
    assert dispatch._maf_is_placeholder_spec("读文件", "./src/dispatch.py:1-2") is False
    assert dispatch._maf_is_placeholder_spec("读文件", "../outside.txt:1-5") is False
    results, audit = dispatch._maf_execute_read_requests(
        [("读文件", "./src/dispatch.py:1-2"),
         ("读文件", "../outside.txt:1-5")],
        repo, workdir=wd)
    assert "def _maf_execute_read_requests" in results[0]
    assert "读文件无效" in results[1]
    assert audit[0]["executed"] is True
    assert audit[1]["executed"] is True
