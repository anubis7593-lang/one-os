"""V65 driver-fix tests (run 69 / run 71 / run 73 resubmission preconditions).
Pure-function tests + temp dirs only, no DB, no network, no model calls.
Covers the v65 fixes:
(1) (a) truncation-continuation prompt carries the ref/ full text
    (_build_continuation_prompt) - run 69 r2: the continuation had no
    source material, so the analyst rewrote §8-§13 from scratch and
    invented a §13 block. Without ref/ citations the prompt is
    byte-identical to v64.
(2) (b) pass-evidence program check (_check_pass_evidence,
    _latest_maf_reviewer_text, _review_loop hook) - run 69: the MAF
    reviewer twice judged '不可直接判通过', yet dept/quality/final
    passed anyway, and all three pass records had EMPTY evidence.
(3) (c) static-check feedback wording: names the file:line
    (_pytest_classify, _t2_tested_functions/_t2_missing_functions/
    _t2_impl_presence_check) and never phrases 'write it into the
    production module' as the required fix (run 69: that wording
    pushed Codex into a +9-line stub in the workdir dispatch.py copy).
(4) (d) _stage_code_targets tolerates new-file targets (audit v9:
    the instruction named only src/rule_audit_check.py and staging
    raised RuntimeError before any Codex call).
(5) (f) token_cap settled tokens are recorded (run 71: the r3
    workflow's meter total 83,807 was settled into the budget file
    but the driver recorded 0, so the gate counted 505,225 against a
    421,418 run row). Cap VALUE unchanged; the failure stays
    non-retryable.
(6) (g) fallback guard blocks conditional-pass reviewer opinions
    (_t1_is_review_opinion) - run 73 r1: the reviewer output
    '复核意见（对上一版文档的复核）' vacuum-passed check 1 and was
    submitted as the T1 deliverable.
(7) (h) check-1 (b)/(d) format detail states the TRIGGER rule -
    run 73 r3 wrote '测试用例' 4 times, triggering a requirement no
    feedback ever stated.
Probe-only items (no code change, verified by probe_v65.py, 28/28):
(e) budget gate at round boundaries only + attempts semantics +
    95,927 reconciliation; MAF 60,000 cap semantics; T2-only entry
    (workflow.plan has no start/skip parameter - parent decision).
Calibration texts are verbatim excerpts of real run 69/73 files.
"""
import hashlib
import json
import tempfile
from pathlib import Path

from src import deploy
from src.dispatch import (
    _build_continuation_prompt,
    _check_pass_evidence,
    _latest_maf_reviewer_text,
    _maf_ref_injection,
    _maf_reviewer_rejects,
    _pytest_classify,
    _stage_code_targets,
    _t1_content_presence,
    _t1_fallback_deliverable,
    _t1_is_rejection_opinion,
    _t1_is_review_opinion,
    _t1_missing_format_detail,
    _t2_impl_presence_check,
    _t2_missing_functions,
    _t2_tested_functions,
    _token_cap_settled_tokens,
)

# --- (a) continuation prompt ------------------------------------------------

REF_MARKER = "RUN69-MARKER-014c6fee"


def _mk_ref_workdir(tmp, marker=REF_MARKER):
    wd = Path(tmp)
    (wd / "ref").mkdir()
    text = "通过稿全文：规则审计通过稿的决定性句子 %s。" % marker
    (wd / "ref" / "pass-draft.txt").write_text(text, encoding="utf-8")
    md5 = hashlib.md5(text.encode()).hexdigest()
    ctx = ("任务：写审计文档。全文见 ref/pass-draft.txt（md5 %s）。"
           "按指令 §13 阻塞上报。" % md5)
    return str(wd), ctx


def test_continuation_prompt_carries_ref_full_text():
    with tempfile.TemporaryDirectory() as tmp:
        wd, ctx = _mk_ref_workdir(tmp)
        prompt = _build_continuation_prompt("需求与验收标准", "§0–§7 正文（截断稿）……",
                                            ctx, wd)
        assert REF_MARKER in prompt
        assert "【ref/ 文件全文】" in prompt


def test_continuation_prompt_byte_identical_without_ref_citations():
    # No ref/ citations: v65 prompt == v64 prompt, byte for byte.
    ctx = "任务：写一份普通文档，无 ref/ 引用。"
    with tempfile.TemporaryDirectory() as tmp:
        got = _build_continuation_prompt("需求与验收标准", "截断稿……", ctx, tmp)
    _cont_ctx = ("\n\n本次任务的指令原文（续写时可据此比对，不得凭空断言未见过的内容）：\n%s"
                 % (ctx or ""))
    old = ("以下是你在写“%s”时被输出上限截断的未完成稿（在末尾处中断，未写完）：\n%s\n\n"
           "请从断点处继续写完这份文档：只输出缺失的剩余内容，不要重写已有部分；"
           "写完后自然结束。%s" % ("需求与验收标准", "截断稿……", _cont_ctx))
    assert got == old


def test_continuation_prompt_keeps_first_doc_and_ref():
    with tempfile.TemporaryDirectory() as tmp:
        wd, ctx = _mk_ref_workdir(tmp)
        prompt = _build_continuation_prompt("需求与验收标准", "截断稿……", ctx, wd,
                                            "analyst", "首位分析员稿全文 FIRST-DOC")
        assert "FIRST-DOC" in prompt
        assert REF_MARKER in prompt
        # ref block comes after the first doc (same order as the prompt)
        assert prompt.index("FIRST-DOC") < prompt.index(REF_MARKER)


def test_continuation_prompt_skips_first_doc_when_truncator_is_first():
    # maf_execute passes "" when the truncator IS the first agent.
    with tempfile.TemporaryDirectory() as tmp:
        wd, ctx = _mk_ref_workdir(tmp)
        prompt = _build_continuation_prompt("需求与验收标准", "截断稿……", ctx, wd,
                                            "", "")
        assert "被复核的文档全文" not in prompt
        assert REF_MARKER in prompt


# --- (b) pass-evidence program check -----------------------------------------

# Verbatim verdict line from run 69 r3 reviewer (handover report §2).
RUN69_R3_REVIEWER = "结论：不可直接判通过，需改后再提交\n不得进入下一评审环节\n① §0/§2/§3 的 51 改回 49\n② §12 第 4 步补回“id”\n③ T2 仍为空白"


def test_pass_evidence_empty_is_blocked():
    assert _check_pass_evidence("", RUN69_R3_REVIEWER)[0] is False
    assert _check_pass_evidence("   ", None)[0] is False
    assert _check_pass_evidence(None, None)[0] is False


def test_pass_evidence_short_is_blocked():
    ok, reason = _check_pass_evidence("通过", None)
    assert ok is False and "过短" in reason


def test_pass_evidence_generic_fails_when_reviewer_rejects():
    # run 69 shape: reviewer rejected, stage evidence is generic.
    assert _maf_reviewer_rejects(RUN69_R3_REVIEWER) is True
    ok, reason = _check_pass_evidence("文档结构完整，内容齐全", RUN69_R3_REVIEWER)
    assert ok is False and "复核员" in reason


def test_pass_evidence_engaging_passes_when_reviewer_rejects():
    ok, _ = _check_pass_evidence(
        "复核员三点已核对：49→51为数字更新、§12漏id已补、T2为独立任务",
        RUN69_R3_REVIEWER)
    assert ok is True
    ok, _ = _check_pass_evidence("已修正复核员指出的①②两点，TC 3 条、附录 3 条",
                                 RUN69_R3_REVIEWER)
    assert ok is True


def test_pass_evidence_no_reviewer_text_only_needs_substance():
    ok, _ = _check_pass_evidence("文档结构完整，§0至§13齐全，TC 3 条", None)
    assert ok is True
    ok, _ = _check_pass_evidence("文档结构完整，§0至§13齐全，TC 3 条",
                                 "结论：通过，无问题")
    assert ok is True


def test_latest_maf_reviewer_text_reads_workdir_json():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "77" / "task-664").mkdir(parents=True)
        payload = {"outputs": [
            {"agent": "analyst", "text": "分析员稿"},
            {"agent": "reviewer", "text": "复核员意见：不可直接判通过"},
        ]}
        (root / "77" / "task-664" / "task-664-maf-sequential-r1.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        old = deploy.DEPLOY_ROOT
        try:
            deploy.DEPLOY_ROOT = str(root)
            assert _latest_maf_reviewer_text(77, 664) == "复核员意见：不可直接判通过"
            assert _latest_maf_reviewer_text(77, 999) == ""
        finally:
            deploy.DEPLOY_ROOT = old


# --- (c) static-check feedback wording ---------------------------------------

def test_pytest_classify_names_file_and_line():
    out = ("/tmp/wd/src/tests/test_rule_audit_check.py:33: AttributeError: "
           "module 'src.rule_audit_check' has no attribute 'run_rule_audit_check'\n")
    status, detail = _pytest_classify(out, 1, workdir="/tmp/wd-nonexistent",
                                      repo_root="/tmp/repo-nonexistent")
    assert status == "impl_missing"
    assert "test_rule_audit_check.py:33" in detail
    assert "实际写进" not in detail
    assert "不得仅为满足" in detail
    assert "新建模块或改动目标文件均可" in detail


def test_pytest_classify_assertion_failure_names_line():
    out = ("/tmp/wd/src/tests/test_x.py:12: AssertionError: expected 3, got 2\n")
    status, detail = _pytest_classify(out, 1)
    assert status == "impl_failure"
    assert "test_x.py:12" in detail


def test_pytest_classify_test_defect_names_line():
    out = ("/tmp/wd/src/tests/test_x.py:7: AttributeError: 'Foo' object has no attribute 'bar'\n")
    status, detail = _pytest_classify(out, 1, workdir="/tmp/wd",
                                      repo_root="/tmp/repo")
    assert status == "test_defect"
    assert "test_x.py:7" in detail


def _mk_repo(tmp, orig="ORIGINAL\n"):
    repo = Path(tmp) / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "dispatch.py").write_text(orig, encoding="utf-8")
    return repo


def test_t2_tested_functions_carry_call_site():
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp) / "wd"
        (wd / "src" / "tests").mkdir(parents=True)
        (wd / "src" / "tests" / "test_x.py").write_text(
            "from src import dispatch\n\n\ndef test_calls_missing():\n"
            "    assert dispatch.missing_fn_zzz() is None\n",
            encoding="utf-8")
        got = _t2_tested_functions(str(wd))
        assert ("missing_fn_zzz", "src/dispatch.py",
                "src/tests/test_x.py", 5) in got


def test_impl_presence_check_names_call_site_and_no_write_demand():
    with tempfile.TemporaryDirectory() as tmp:
        repo = _mk_repo(tmp)
        wd = Path(tmp) / "wd"
        (wd / "src" / "tests").mkdir(parents=True)
        (wd / "src").mkdir(exist_ok=True)
        (wd / "src" / "dispatch.py").write_text("ORIGINAL\n", encoding="utf-8")
        (wd / "src" / "tests" / "test_x.py").write_text(
            "from src import dispatch\n\n\ndef test_calls_missing():\n"
            "    assert dispatch.missing_fn_zzz() is None\n",
            encoding="utf-8")
        ok, detail = _t2_impl_presence_check(str(wd), ["src/dispatch.py"],
                                            str(repo), new_files=[])
        assert ok is False
        assert "实现未写入目标文件" in detail
        assert "src/tests/test_x.py:5" in detail
        assert "missing_fn_zzz" in detail
        assert "实际写进" not in detail
        assert "新建文件亦可" in detail


def test_t2_missing_functions_returns_call_site():
    with tempfile.TemporaryDirectory() as tmp:
        repo = _mk_repo(tmp)
        wd = Path(tmp) / "wd"
        (wd / "src" / "tests").mkdir(parents=True)
        (wd / "src" / "tests" / "test_x.py").write_text(
            "from src import dispatch\n\n\ndef test_calls_missing():\n"
            "    assert dispatch.missing_fn_zzz() is None\n",
            encoding="utf-8")
        got = _t2_missing_functions(str(wd), str(repo))
        assert ("missing_fn_zzz", "src/dispatch.py",
                "src/tests/test_x.py", 5) in got


# --- (d) _stage_code_targets tolerates new-file targets ----------------------

def test_stage_new_file_target_does_not_raise():
    with tempfile.TemporaryDirectory() as tmp:
        repo = _mk_repo(tmp)
        wd = Path(tmp) / "wd"
        wd.mkdir()
        staged = _stage_code_targets(str(repo), str(wd), ["src/rule_audit_check.py"])
        assert staged == ["src/rule_audit_check.py"]
        assert not (wd / "src" / "rule_audit_check.py").exists()


def test_stage_mixed_targets_copies_existing_only():
    with tempfile.TemporaryDirectory() as tmp:
        repo = _mk_repo(tmp)
        wd = Path(tmp) / "wd"
        wd.mkdir()
        staged = _stage_code_targets(str(repo), str(wd),
                                     ["src/dispatch.py", "src/rule_audit_check.py"])
        assert staged == ["src/dispatch.py", "src/rule_audit_check.py"]
        assert (wd / "src" / "dispatch.py").read_text(encoding="utf-8") == "ORIGINAL\n"
        assert not (wd / "src" / "rule_audit_check.py").exists()


def test_stage_existing_target_unchanged():
    with tempfile.TemporaryDirectory() as tmp:
        repo = _mk_repo(tmp)
        wd = Path(tmp) / "wd"
        wd.mkdir()
        staged = _stage_code_targets(str(repo), str(wd), ["src/dispatch.py"])
        assert staged == ["src/dispatch.py"]
        assert (wd / "src" / "dispatch.py").read_text(encoding="utf-8") == "ORIGINAL\n"


# --- (f) token_cap settled tokens --------------------------------------------

RUN71_CAP_MSG = ("MAF 编排在上限处停止（token_cap），未自动重试："
                 "工作流 Token 已达上限（累计 83807 / 上限 60000），停止")


def test_token_cap_settled_tokens_recovers_meter_total():
    assert _token_cap_settled_tokens(Exception(RUN71_CAP_MSG)) == 83807


def test_token_cap_settled_tokens_ignores_other_errors():
    assert _token_cap_settled_tokens(Exception("普通失败，无上限")) == 0
    assert _token_cap_settled_tokens(Exception("token_cap 但无累计数")) == 0
    assert _token_cap_settled_tokens(None) == 0
    assert _token_cap_settled_tokens(Exception("累计 12345 / 上限 60000")) == 0


def test_budget_gate_floor_removed_v67():
    # (e) probe-only: the gate itself is NOT changed by v65.
    # V67: the 40,000-token Codex floor (CODEX_MIN_REMAINING) is removed
    # — the fused reserve is the sole authority on whether a call may
    # start. The behavioural proof (a run still stops, but only at the
    # user's 500,000 cap) is in test_v67_unified_budget.py.
    import src.dispatch as _dispatch
    assert not hasattr(_dispatch, "CODEX_MIN_REMAINING")


# --- (g) fallback guard blocks reviewer opinions ------------------------------

# Verbatim head of run 73 r1 reviewer output (deploys/77/task-664/).
RUN73_R1_REVIEWER_HEAD = """# 复核意见（对上一版《需求与验收标准》文档的复核）

## 一、完整性核查

对照派单指令七条正文 + 产出要求，上一版文档已覆盖：
- T2-only 定性与 T1 终稿引用（第一条）
- 部门评审标准（a）裁决、桩函数处理（第二条）

结构上无缺项。但存在若干**表述不严谨、可能误导执行方**的问题，列于下。

## 二、编造核查

逐段检查后，**未发现凭空编造文件内容或断言未发生之事实的情况**。

### 问题 1：四份源码的生产基线 md5 未给出，占位表述不够明确
4.2 节中 `db.py` 写的是“（从生产基线验证）”。指令原文只给出了调度模块的基线 md5。
"""

RUN73_R1_ANALYST_FAILING = """# 需求与验收标准

§0 背景：测试用例覆盖以下场景。
§1 范围
§2 目标
"""


def test_review_opinion_detected_run73_r1():
    assert _t1_is_rejection_opinion(RUN73_R1_REVIEWER_HEAD) is False
    assert _t1_is_review_opinion(RUN73_R1_REVIEWER_HEAD) is True


def test_fallback_no_longer_takes_reviewer_opinion():
    ok, missing = _t1_content_presence(RUN73_R1_ANALYST_FAILING)
    assert ok is False  # analyst draft fails check 1 -> fallback path entered
    text, note = _t1_fallback_deliverable(
        [{"agent": "analyst", "text": RUN73_R1_ANALYST_FAILING},
         {"agent": "reviewer", "text": RUN73_R1_REVIEWER_HEAD}],
        "需求与验收标准", RUN73_R1_ANALYST_FAILING)
    assert text == RUN73_R1_ANALYST_FAILING
    assert note == ""


def test_fallback_still_takes_substantive_reviewer_doc():
    # run 20 shape: the reviewer wrote a full formal document (with
    # substance) — it must still be taken as the deliverable.
    doc = """# 需求与验收标准

§0 背景：本需求定义功能上线。
§1 根因结论：根因 = 预算门禁只在轮次边界检查。
§2 验收标准：

| TC | 断言 | 原始指令引用 |
| --- | --- | --- |
| TC1 | ["断言1"] | 原始指令引用：需求须完整 |
| TC2 | ["断言2"] | 原始指令引用：验收须可测 |
| TC3 | ["断言3"] | 原始指令引用：回滚须明确 |
§3 实施步骤

# 附录A 自证记录

| 核对结果 | 核对人 | 日期 |
| --- | --- | --- |
| 通过 | 复核员 | 2026-12-04 |
| 通过 | 复核员 | 2026-12-04 |
| 通过 | 复核员 | 2026-12-04 |

```python
def _precheck():
    pass
```
"""
    reviewer_doc = "# 复核意见\n\n" + doc
    assert _t1_is_review_opinion(reviewer_doc) is False
    text, note = _t1_fallback_deliverable(
        [{"agent": "analyst", "text": RUN73_R1_ANALYST_FAILING},
         {"agent": "reviewer", "text": reviewer_doc}],
        "需求与验收标准", RUN73_R1_ANALYST_FAILING)
    assert text == reviewer_doc.strip()  # fallback strips the candidate
    assert "复核员输出为交付物" in note


def test_rejection_opinion_still_blocked():
    opinion = "# 复核意见\n\n结论：驳回，不得提交。\n"
    assert _t1_is_rejection_opinion(opinion) is True
    text, _ = _t1_fallback_deliverable(
        [{"agent": "analyst", "text": RUN73_R1_ANALYST_FAILING},
         {"agent": "reviewer", "text": opinion}],
        "需求与验收标准", RUN73_R1_ANALYST_FAILING)
    assert text == RUN73_R1_ANALYST_FAILING


# --- (h) check-1 format detail states the trigger ----------------------------

def test_format_detail_states_tc_trigger():
    # run 73 r3 shape: '测试用例' written 4 times, no TC list.
    # V91: the trigger is now the promise heading, not the mentions --
    # the doc promises a TC list but lists none, so (b) still fires
    # and the detail states the new promise rule with counts.
    doc = ("# 需求与验收标准\n\n§0 背景\n\n"
           "### 验收标准（TC 列表）\n\n"
           "AC 表：测试用例一、测试用例二；"
           "另见测试用例三与测试用例四。\n\n§1 结论\n")
    ok, missing = _t1_content_presence(doc)
    assert ok is False and missing == ["无 TC assertions 列表"]
    detail = _t1_missing_format_detail(doc, missing)
    assert "触发规则" in detail
    assert "承诺 1 处" in detail
    assert "提及 5 处" in detail
    assert "单纯提及" in detail


def test_format_detail_states_appendix_trigger():
    doc = "# 需求与验收标准\n\n§0 背景\n\n# 附录A 自证记录\n\n1. 第一条\n2. 第二条\n"
    ok, missing = _t1_content_presence(doc)
    assert ok is False and missing == ["无附录A记录"]
    detail = _t1_missing_format_detail(doc, missing)
    assert "触发规则" in detail
    assert "附录A" in detail
    assert "编号/要点列表不计分" in detail


def test_format_detail_unchanged_when_no_trigger():
    detail = _t1_missing_format_detail("§0 背景\n", ["无实质内容"])
    assert "文档须有章节结构" in detail
