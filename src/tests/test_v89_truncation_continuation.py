"""V89 truncation-continuation fix (run 100 resume-4 root cause, real files only).

Resume-4 (run 100, project 104, task 907, 2026-12-06 07:25-08:04 CST)
failed with a NEW (11th) mechanism: the analyst hit the 32,768 output
cap three times in a row, and the truncation-continuation path failed
three different ways (observer report OBS-RUN100-RESUME4-20261206):

  r1: continuation curl 28 (no merge at all);
  r2: the merge spliced on a FALSE anchor -- a 17-char match ("repro_t1_regex.py",
      a filename repeated in the appendix table) ending 657 chars before the
      breakpoint -- cut 657 chars of good tail text, and the post-merge
      self-check then failed the span as occurring 3 times;
  r3: the merge worked (30-char overlap, restart_distance 0) and dept passed,
      but quality rejected the doc: "程序报六项定义不齐；TC3-2b改写版未落入
      正文，历史TC未补齐，续写未复核。" Three of the four points check out
      against the real products; the first is a program false positive.

The fix (dispatch.py, three items, each with its own tests):

  (a) Merge reliability + review closure.
      1. Anchors must overlap the BREAKPOINT: a match qualifies only when
         it ends within 64 chars of the original's end, or is at least 100
         chars long (a long verbatim match is not a coincidence). A short
         match far from the breakpoint is a repeated phrase, never an
         anchor. When no such anchor exists, a SUFFIX repair handles the
         mid-word cut (original ends "...ref/repro_t", continuation starts
         "repro_t1_regex.py..."): the longest continuation prefix that IS
         a suffix of the original is the seam. Otherwise plain concat.
      2. The post-merge uniqueness check (d) applies only to breakpoint/
         long anchors (>= 10 chars). A suffix anchor is a short mid-word
         seam whose span occurs as a substring of longer words elsewhere
         (e.g. "repro_t" inside "repro_t1_regex.py"); a global count is
         meaningless there, and the suffix splice cannot duplicate content
         by construction.
      3. After a successful merge of the DELIVERABLE, the reviewer re-reviews
         the merged final doc (one gateway.ask, reviewer model, 8192 cap (v95 item 6),
         verdict first). The stale reviewer text is preserved to its own
         file; the reviewer output entry is replaced by the fresh review,
         so check-1 diagnostics, the reviewer gate and the evidence all see
         the review OF THE FINAL DOC. A failed re-review fails the round
         (execution failure): an unreviewed merged doc is never submitted.
         Whether a rejecting re-review BLOCKS submission still follows the
         existing _MAF_REVIEWER_GATE_ENABLED switch (OFF by default): the
         re-review itself is mandatory, blocking follows the gate.
  (b) "六项定义不齐" must land on disk -- and must stop misfiring.
      The program DID report it on the r3 final doc, but the report was a
      false positive: the doc's only "六项" is §6 naming this very check
      ("六项完整性检查"), and the old code then scanned the whole doc and
      mistook the §6 gate-enumeration list (items 1-4) for a six-item
      acceptance list. Fix: a "六项" that names the check itself does not
      trigger the count. And the verdict now lands on disk as
      task-<tid>-t1-completeness-r<attempt>.json (full inventory: which
      items, which definitions, measured from where), cited in the
      evidence note, so quality never again has to quote a one-line
      paraphrase with no itemised output to check.
  (c) TC verbatim landing -- determination + two narrow gate fixes.
      Determination (see the candidate report): the driver cannot write
      the model's content; the instruction must name the target lines
      (v88 already does); the GATE must verify the form. Two holes:
      (i) a TC segment that defers its own verbatim content to T2
      ("待 T2 实测补全" / "尚未验证" / ...) counted as a listed case
      (r3 §7 historical segment supplied one of the three counted items
      while the real TC body in §1-§5 is prose with no assertion lists);
      (ii) the segment splitter cut TC3-2b's own assertion mid-string
      because the assertion quotes "TC3-2a", stranding its "原始指令引用"
      line so TC3-2b never counted although its verbatim assertion is
      present. Both are fixed; the count on the real doc stays 3 but its
      COMPOSITION becomes honest (TC3-2a §0.2 + TC3-2b §0.2 + TC3-2a §0.3;
      the deferred §7 segment excluded). The "改写版未落入正文" verdict
      itself stays quality's judgment -- the program cannot judge rewrite
      semantics -- and is recorded as an open item, not silently fixed.

Fixtures are the real resume-4 products (md5-verified against production
/root/one-os/deploys/104/task-907/; see _FIXTURE_MD5). The r3 truncated
original is recovered exactly as the driver had it: original = merged
text [:truncated_chars] from the run JSON, continuation body = the
continuation file minus its two-line "续写记录" header (v80 pattern).
There is NO r2 original fixture and there must not be one: resume-4 r2
failed in the merge, which raises BEFORE the JSON/txt files are written,
so the -r2 files on disk are resume-3's r2 (run maf-sequential-224d4c17,
completion 18033, not truncated). The r2 test therefore uses the REAL
r2 continuation file against a SYNTHETIC original built to the exact
production signature (overlap 17, restart_distance 657, span 3x -- the
step-1339 message verbatim), clearly labelled synthetic; the synthetic
part is only the surrounding filler, the continuation and the truncation
point ("...ref/repro_t", observer-quoted) are real.
"""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from src import dispatch

_FIX = Path(__file__).resolve().parent / "fixtures" / "run100-resume4"

_FIXTURE_MD5 = {
    "run100-resume4-r3.json": "5b6daab270b5ab44987a7c144b666887",
    "run100-resume4-r3-analyst.txt": "d1f69e7d8a7d5aea116bf6844cad9bd7",
    "run100-resume4-r3-analyst-continuation.txt": "eca31f4b5a261b2a4ab41259f4b9a5b3",
    "run100-resume4-r2-analyst-continuation.txt": "a8af0a28051d717cd2f7257ff8316259",
    "run100-resume4-r3-reviewer.txt": "2a79b3db1a0e7239eba4a91863159880",
}

def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _load_r3():
    """(merged, original, continuation_body, trunc_chars) for resume-4 r3."""
    merged = (_FIX / "run100-resume4-r3-analyst.txt").read_text(encoding="utf-8")
    run = json.loads((_FIX / "run100-resume4-r3.json").read_text(encoding="utf-8"))
    analyst = [o for o in run.get("outputs") or [] if o.get("agent") == "analyst"][0]
    tc = analyst["truncated_chars"]
    raw_cont = (_FIX / "run100-resume4-r3-analyst-continuation.txt").read_text(
        encoding="utf-8")
    body = raw_cont.split("\n\n", 1)[1]
    return merged, merged[:tc], body, tc


def _load_r2_continuation():
    """The REAL resume-4 r2 continuation body (header stripped)."""
    raw = (_FIX / "run100-resume4-r2-analyst-continuation.txt").read_text(
        encoding="utf-8")
    return raw.split("\n\n", 1)[1]


def _synthetic_r2_original():
    """SYNTHETIC original reproducing the exact production r2 signature
    (step 1339: overlap 17, restart_distance 657, span 3x).

    Construction: the filename "repro_t1_regex.py" occurs exactly ONCE
    in the original, ending 657 chars before the end; the original ends
    at the real, observer-quoted truncation point "...ref/repro_t".
    The real r2 continuation mentions the filename 3 times, so the v88
    merge counts the span 3x in the merged text -- exactly the
    production failure. The filler between the span and the tail is
    synthetic; the continuation, the span and the truncation point are
    real.
    """
    span = "repro_t1_regex.py"
    tail_quote = ("——本轮仅见开头摘录与第 143–148 行，T2 须在实例内用文件工具打开全文核对补全。\n"
                  "2. ref/RUN95-AUDIT.txt、ref/repro_t")
    after_span = "，md5 待核对。\n"
    filler_len = 657 - len(after_span) - len(tail_quote)
    filler = ("本节继续列出附录 A 其余行的核对方法：每行先核对文件是否存在，再核对 md5 是否一致，"
              "最后写明核对人与日期；未读过的文件不得写存在，已读过的文件不得写未见。")
    while len(filler) < filler_len:
        filler += "核对方法同上。"
    filler = filler[:filler_len]
    orig = ("附录 A 引用存在性核对表（续）。\n\n| 19 | ref/" + span + after_span
            + filler + tail_quote)
    assert orig.count(span) == 1
    assert orig.endswith("ref/repro_t")
    assert len(orig) - (orig.find(span) + len(span)) == 657
    return orig


# --- fixture integrity ---

def test_fixture_md5s_match_production():
    for name, md5 in _FIXTURE_MD5.items():
        assert _md5(_FIX / name) == md5, name


def test_fixture_r3_split_is_real():
    merged, orig, cont, tc = _load_r3()
    assert tc == 12752
    assert len(cont) == 1610
    assert len(merged) == tc + len(cont) - 30  # 30-char overlap spliced out
    assert merged[tc:] == cont[30:]
    assert orig.endswith("1号（")
    assert cont.startswith("存在，md5 一致，v86 取消单轮上限结论采信")


def test_fixture_r2_continuation_is_real():
    raw = (_FIX / "run100-resume4-r2-analyst-continuation.txt").read_text(
        encoding="utf-8")
    assert raw.startswith("续写记录（第 2 轮）：analyst 的输出在 completion 32768 处截断"
                          "（原稿 13963 字），续写 876 字、29160 Token。")
    body = _load_r2_continuation()
    assert len(body) == 876
    assert body.startswith("repro_t1_regex.py——先跑复现脚本")
    assert body.count("repro_t1_regex.py") == 3


def test_fixture_has_no_r2_original_by_design():
    """Resume-4 r2 failed in the merge, which raises BEFORE the JSON/txt
    files are written -- so no r2 original exists on disk to fixture.
    The -r2 files in the product dir are resume-3's r2 (run
    maf-sequential-224d4c17, completion 18033, NOT truncated); using
    them as the r2 pair would be a fabricated fixture."""
    assert not (_FIX / "run100-resume4-r2.json").exists()
    assert not (_FIX / "run100-resume4-r2-analyst.txt").exists()


def test_fixture_r3_reviewer_judged_the_truncated_version():
    """The stale review itself says so: it reviews "此前分析员产出的 T1
    文档片段" (the truncated version), not the merged final doc."""
    rev = (_FIX / "run100-resume4-r3-reviewer.txt").read_text(encoding="utf-8")
    assert "文档片段" in rev
    assert "§8 附录 A 只列了 8 行即中断" in rev  # the final doc's §8 has 14 rows


# --- (a1) merge: r3 regression (must be identical on v88 and v89) ---



# --- (a1) merge: r2 false anchor (RED on v88, GREEN on v89) ---





# --- (a1) merge: unit cases ---







# --- (b) completeness: the "六项" false positive + the report file ---









# --- (c) listed TCs: deferred placeholders + self-reference splitting ---







# --- (a2) re-review closure: maf_execute wiring (v81 harness shape) ---

_AGENTS = [
    {"name": "analyst", "model": "anthropic/claude-sonnet-5"},
    {"name": "reviewer", "model": "deepseek/deepseek-v4-pro"},
]


class _FakeCursor:
    def __init__(self, title):
        self._title = title

    def execute(self, *a, **k):
        return self

    def fetchone(self):
        return {"title": self._title}


class _FakeDB:
    def __init__(self, title):
        self._title = title

    def __enter__(self):
        return _FakeCursor(self._title)

    def __exit__(self, *a):
        return False


def _fake_run_mode(analyst_text, analyst_completion, reviewer_text):
    return {
        "mode": "sequential",
        "run_id": "maf-sequential-test",
        "outputs": [
            {"agent": "analyst", "text": analyst_text,
             "usage": {"completion_tokens": analyst_completion}},
            {"agent": "reviewer", "text": reviewer_text,
             "usage": {"completion_tokens": 100}},
        ],
        "total_tokens": 50000,
        "final_state": "done",
        "handoff_path": "n/a",
        "empty_reply_diagnostics": [],
        "small_text_diagnostics": [],
        "empty_replies": 0,
    }










