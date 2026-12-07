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

def test_r3_merge_reproduces_final_exactly():
    merged, orig, cont, _tc = _load_r3()
    fixed, info = dispatch._maf_merge_continuation(orig, cont)
    assert info["spliced"] is True
    assert info["overlap_chars"] == 30
    assert info["restart_distance"] == 0
    assert info.get("anchor_kind") == "breakpoint"
    assert fixed == merged
    ok, reasons = dispatch._maf_merged_text_complete(fixed, info)
    assert ok, reasons


# --- (a1) merge: r2 false anchor (RED on v88, GREEN on v89) ---

def test_r2_false_anchor_is_rejected_and_suffix_repaired():
    """The production r2 signature: v88 splices on the 17-char filename
    657 chars from the end and the self-check fails the span 3x. v89
    must refuse that anchor and repair the mid-word seam instead."""
    orig = _synthetic_r2_original()
    cont = _load_r2_continuation()
    fixed, info = dispatch._maf_merge_continuation(orig, cont)
    assert info["spliced"] is True
    assert info["overlap_chars"] == 7  # the "repro_t" seam, not the 17-char filename
    assert info["restart_distance"] == 0
    assert info.get("anchor_kind") == "suffix"
    assert "ref/repro_t1_regex.py——先跑复现脚本" in fixed  # seamless seam
    assert fixed[:len(orig) - 7] == orig[:len(orig) - 7]  # no tail text cut
    ok, reasons = dispatch._maf_merged_text_complete(fixed, info)
    assert ok, reasons


def test_r2_v88_behaviour_is_the_production_failure():
    """Pins the bug the fix removes: run the same pair through the OLD
    rule (longest match anywhere in the tail, no breakpoint test) and
    require the exact production numbers. This test documents the
    failure; it must FAIL on v89 code (the fix changes the outcome),
    so it is written against a local copy of the old rule, not the
    live function."""
    orig = _synthetic_r2_original()
    cont = _load_r2_continuation()
    # Old rule: longest prefix of the continuation occurring anywhere
    # in the last 4000 chars, >= 10 chars.
    tail = orig[-4000:]
    best = None
    for length in range(min(len(cont), len(tail)), 9, -1):
        at = tail.rfind(cont[:length])
        if at >= 0:
            best = (length, len(orig) - (len(orig) - len(tail) + at + length))
            break
    assert best == (17, 657), best  # production step-1339 numbers, verbatim
    span = cont[:17]
    merged_old = orig[:len(orig) - len(tail) + tail.rfind(cont[:17])] + cont
    assert merged_old.count(span) == 3
    ok, reasons = dispatch._maf_merged_text_complete(
        merged_old, {"spliced": True, "overlap_span": span})
    assert not ok and any("出现 3 次" in r for r in reasons), reasons


# --- (a1) merge: unit cases ---

def test_splice_unit_far_short_match_is_not_an_anchor():
    """A short match far from the breakpoint must not splice (it is a
    repeated phrase, not a re-emission); plain concat keeps the tail."""
    orig = "前文提及文件名 repro_t1_regex.py 的表格。\n\n" + "填充。" * 200 + "结尾处断在 ref/repro_t"
    cont = "repro_t1_regex.py——继续写完余下内容。"
    fixed, info = dispatch._maf_merge_continuation(orig, cont)
    # The only true seam is the 7-char suffix "repro_t": suffix repair.
    assert info.get("anchor_kind") == "suffix"
    assert info["overlap_chars"] == 7
    assert fixed.endswith("repro_t1_regex.py——继续写完余下内容。")


def test_splice_unit_clean_continuation_still_plain_concat():
    fixed, info = dispatch._maf_merge_continuation("第一段。", "第二段。")
    assert info["spliced"] is False
    assert info.get("anchor_kind") == "none"
    assert fixed == "第一段。第二段。"


def test_splice_unit_long_unique_far_match_still_splices():
    """A >= 100-char verbatim match far from the end is not a
    coincidence: it still splices (the v80 far-restart shape, but with
    a long unique chunk)."""
    chunk = "这是一段很长的逐字重发内容，" * 6  # 84 chars
    chunk = chunk + "再补十字让它过百字长度线。再加七个字凑够。"  # 13 + 9 = 22 chars
    assert len(chunk) >= 100, len(chunk)
    orig = "开头。\n\n" + chunk + "\n\n" + "尾巴填充。" * 100
    cont = chunk + "续写的新内容。"
    fixed, info = dispatch._maf_merge_continuation(orig, cont)
    assert info["spliced"] is True
    assert info.get("anchor_kind") == "long"
    assert info["overlap_chars"] == len(chunk)
    assert fixed.count(chunk) == 1
    assert fixed.endswith("续写的新内容。")


# --- (b) completeness: the "六项" false positive + the report file ---

def test_real_final_doc_completeness_false_positive_fixed():
    merged, _orig, _cont, _tc = _load_r3()
    ok, missing = dispatch._t1_completeness(merged, "需求与验收标准")
    assert ok, missing
    assert missing == []


def test_completeness_report_names_check_name_only():
    merged, _orig, _cont, _tc = _load_r3()
    rep = dispatch._t1_completeness_report(merged, "需求与验收标准")
    assert rep["ok"] is True
    assert rep["missing"] == []
    assert rep["six_items"]["triggered"] is False
    assert rep["six_items"]["measured_from"] == "check-name-only"
    assert rep["definitions"]["required"] is False
    json.dumps(rep)  # must be JSON-serialisable (it lands on disk)


def test_completeness_genuine_six_item_list_still_checked():
    """A real six-item acceptance list is still measured: complete ->
    pass; item 5 missing -> fail naming it. The V89 filter only skips
    the check's own name, never a genuine list."""
    good = ("## 验收标准\n\n以下六项验收标准：\n\n"
            "1. 第一项判定条件：A；预期结果：B。\n"
            "2. 第二项判定条件：A；预期结果：B。\n"
            "3. 第三项判定条件：A；预期结果：B。\n"
            "4. 第四项判定条件：A；预期结果：B。\n"
            "5. 第五项判定条件：A；预期结果：B。\n"
            "6. 第六项判定条件：A；预期结果：B。\n")
    ok, missing = dispatch._t1_completeness(good, "需求与验收标准")
    assert ok, missing
    bad = good.replace("5. 第五项判定条件：A；预期结果：B。\n", "")
    ok, missing = dispatch._t1_completeness(bad, "需求与验收标准")
    assert not ok
    assert missing == ["缺第 5 项"], missing


def test_completeness_check_name_mention_alone_skips_count():
    doc = ("## 6. 门禁求值顺序\n\n1. `_t1_completeness`——六项完整性检查，**只作提示、不拦**。\n"
           "2. `_t1_tc_table_gate`——TC 表门。\n")
    ok, missing = dispatch._t1_completeness(doc, "需求与验收标准")
    assert ok, missing


# --- (c) listed TCs: deferred placeholders + self-reference splitting ---

def test_real_final_doc_tc_composition_is_honest():
    """Total stays 3, but the composition changes: TC3-2b §0.2 now counts
    (its assertion no longer split mid-string), the deferred §7
    historical segment no longer counts."""
    merged, _orig, _cont, _tc = _load_r3()
    assert dispatch._t1_listed_tcs(merged) == 3
    counted = []
    for seg in dispatch._t1_tc_segments(merged):
        has_list = bool(__import__("re").search(r"\[\s*[\"']", seg))
        has_ref = bool(__import__("re").search(
            r"原始指令|原始任务书|\"[^\"]{4,}\"", seg))
        defer = any(mk in seg for mk in dispatch._T1_TC_DEFER_MARKERS)
        if has_list and has_ref and not defer:
            counted.append(seg[:24])
    assert len(counted) == 3, counted
    assert any("TC3-2b" in c for c in counted), counted
    assert not any("TC5 系列的总数核对留" in c for c in counted), counted


def test_deferred_tc_segment_does_not_count():
    base = ("TC9：[\"断言一\", \"断言二\"]，原始指令引用：\"写 T1 需求文档。\"\n")
    assert dispatch._t1_listed_tcs(base) == 1
    deferred = ("TC9：[\"断言一\", \"断言二\"]，原始指令引用：\"写 T1 需求文档。\"\n"
                "本条逐字内容尚未验证，留待 T2 用文件工具核对。\n")
    assert dispatch._t1_listed_tcs(deferred) == 0
    deferred2 = ("TC9：[\"断言一\", \"断言二\"]，原始指令引用：\"写 T1 需求文档。\"\n"
                 "待 T2 实测补全。\n")
    assert dispatch._t1_listed_tcs(deferred2) == 0


def test_self_reference_inside_assertion_does_not_split():
    """TC3-2b's assertion quotes TC3-2a; the label inside the quoted
    list must not start a new segment (else TC3-2b loses its ref line
    and never counts)."""
    doc = ("**TC3-2b（仅 B 案）**\n"
           "- `[\"修复后，用精简版文档输入输出限制函数，断言完整输出；同时与 TC3-2a 下半段相同，"
           "用不合格文档验证三振能力\"]`\n"
           "- 原始指令引用：\"上限是驱动常量\"\n")
    segs = dispatch._t1_tc_segments(doc)
    assert len(segs) == 1, segs
    assert dispatch._t1_listed_tcs(doc) == 1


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


def _run_maf_execute(tmp_path, monkeypatch, run_mode_result, ask_side_effect,
                     title="技术方案与实现"):
    """Run the real dispatch.maf_execute with mocked model calls.
    Returns (result_or_error, ask_mock, workdir)."""
    workdir_root = tmp_path / "deploys"
    ask_mock = mock.Mock(side_effect=ask_side_effect)
    monkeypatch.setattr(dispatch, "db", lambda: _FakeDB(title))
    monkeypatch.setattr(dispatch, "maf",
                        SimpleNamespace(run_mode=lambda *a, **k: run_mode_result))
    monkeypatch.setattr(dispatch, "gateway",
                        SimpleNamespace(ask=ask_mock))
    monkeypatch.setattr(dispatch, "deploy",
                        SimpleNamespace(DEPLOY_ROOT=str(workdir_root)))
    try:
        result = dispatch.maf_execute(
            101, 880, "任务说明。", "sequential", _AGENTS,
            "写技术方案。", manager=None, attempt=1)
        return result, ask_mock, workdir_root / "101" / "task-880"
    except Exception as e:  # noqa: BLE001 - the harness returns it
        return e, ask_mock, workdir_root / "101" / "task-880"


def test_rereview_runs_on_merged_deliverable(tmp_path, monkeypatch):
    """Analyst truncated -> continuation merges -> the reviewer MUST
    re-review the merged final doc (not the truncated version): the
    evidence says so, the fresh text lands in its own file, the stale
    text is preserved, and the JSON reviewer entry is the fresh one."""
    cap = dispatch._maf_max_tokens("sequential")
    res = _fake_run_mode("截断稿正文。", cap, "复核意见：通过（截断版）。")
    result, ask_mock, workdir = _run_maf_execute(
        tmp_path, monkeypatch, res,
        [("续写正文。", 100), ("结论：通过。终稿完整，续写部分已核对。", 200)])
    assert not isinstance(result, Exception), result
    evidence, used, _detail = result
    assert ask_mock.call_count == 2
    # The second call is the re-review: reviewer role, 8192 cap (v95 item 6), and
    # its prompt carries the MERGED text, not the truncated version.
    rereview_call = ask_mock.call_args_list[1]
    assert rereview_call.kwargs["role"] == "reviewer"
    assert rereview_call.kwargs["max_tokens"] == 8192  # v95 item 6
    assert "截断稿正文。续写正文。" in rereview_call.args[0]
    assert "续写终稿已重新复核，结论：通过" in evidence
    assert "续写部分未经本轮复核" not in evidence
    assert used == 50000 + 100 + 200
    rereview_file = workdir / "task-880-maf-sequential-reviewer-rereview-r1.txt"
    assert rereview_file.read_text(encoding="utf-8").startswith("结论：通过。")
    stale_file = workdir / "task-880-maf-sequential-reviewer-truncated-r1.txt"
    assert stale_file.read_text(encoding="utf-8") == "复核意见：通过（截断版）。"
    landed_reviewer = (workdir / "task-880-maf-sequential-reviewer-r1.txt").read_text(
        encoding="utf-8")
    assert landed_reviewer.startswith("结论：通过。")
    import json as _json
    run_json = _json.loads(
        (workdir / "task-880-maf-sequential-r1.json").read_text(encoding="utf-8"))
    reviewer_entry = [o for o in run_json["outputs"] if o["agent"] == "reviewer"][0]
    assert reviewer_entry.get("rereview") is True
    assert reviewer_entry["text"].startswith("结论：通过。")
    analyst_entry = [o for o in run_json["outputs"] if o["agent"] == "analyst"][0]
    assert analyst_entry.get("continued") is True
    assert analyst_entry["text"] == "截断稿正文。续写正文。"


def test_rereview_reject_verdict_is_recorded_not_hidden(tmp_path, monkeypatch):
    """A rejecting re-review is recorded in the evidence (conclusion:
    不通过）; whether it BLOCKS submission still follows the reviewer
    gate switch (OFF by default), so the round itself still succeeds
    here -- the verdict must not be silently dropped."""
    cap = dispatch._maf_max_tokens("sequential")
    res = _fake_run_mode("截断稿正文。", cap, "复核意见：通过（截断版）。")
    result, ask_mock, workdir = _run_maf_execute(
        tmp_path, monkeypatch, res,
        [("续写正文。", 100), ("结论：不通过，需返工：续写部分缺少附录。", 200)])
    assert not isinstance(result, Exception), result
    evidence, _used, _detail = result
    assert "续写终稿已重新复核，结论：不通过" in evidence
    assert ask_mock.call_count == 2


def test_rereview_failure_fails_the_round(tmp_path, monkeypatch):
    """Continuation succeeds but the re-review call fails twice: the
    round fails (execution failure) instead of submitting an
    unreviewed merged doc."""
    cap = dispatch._maf_max_tokens("sequential")
    res = _fake_run_mode("截断稿正文。", cap, "复核意见：通过（截断版）。")
    result, ask_mock, workdir = _run_maf_execute(
        tmp_path, monkeypatch, res,
        [("续写正文。", 100),
         RuntimeError("relay 502"), RuntimeError("relay 502")])
    assert isinstance(result, RuntimeError), result
    assert "重新复核失败" in str(result)
    assert ask_mock.call_count == 3  # 1 continuation + 2 re-review tries


def test_rereview_skipped_when_a_later_agent_is_continued(tmp_path, monkeypatch):
    """When the REVIEWER's own output is the truncated one, the
    deliverable (analyst) was not continued, so its review still
    stands: no re-review call, evidence says the continuation belongs
    to the reviewer."""
    cap = dispatch._maf_max_tokens("sequential")
    res = {
        "mode": "sequential",
        "run_id": "maf-sequential-test",
        "outputs": [
            {"agent": "analyst", "text": "完整稿正文。",
             "usage": {"completion_tokens": 100}},
            {"agent": "reviewer", "text": "复核意见被截断",
             "usage": {"completion_tokens": cap}},
        ],
        "total_tokens": 50000,
        "final_state": "done",
        "handoff_path": "n/a",
        "empty_reply_diagnostics": [],
        "small_text_diagnostics": [],
        "empty_replies": 0,
    }
    result, ask_mock, workdir = _run_maf_execute(
        tmp_path, monkeypatch, res, [("复核意见续写。", 100)])
    assert not isinstance(result, Exception), result
    evidence, _used, _detail = result
    assert ask_mock.call_count == 1
    assert "续写补全的是 reviewer 自己的输出" in evidence
    assert "重新复核" not in evidence
