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










# --- (b) pass-evidence program check -----------------------------------------

# Verbatim verdict line from run 69 r3 reviewer (handover report §2).
RUN69_R3_REVIEWER = "结论：不可直接判通过，需改后再提交\n不得进入下一评审环节\n① §0/§2/§3 的 51 改回 49\n② §12 第 4 步补回“id”\n③ T2 仍为空白"














# --- (c) static-check feedback wording ---------------------------------------







def _mk_repo(tmp, orig="ORIGINAL\n"):
    repo = Path(tmp) / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "dispatch.py").write_text(orig, encoding="utf-8")
    return repo








# --- (d) _stage_code_targets tolerates new-file targets ----------------------







# --- (f) token_cap settled tokens --------------------------------------------

RUN71_CAP_MSG = ("MAF 编排在上限处停止（token_cap），未自动重试："
                 "工作流 Token 已达上限（累计 83807 / 上限 60000），停止")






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










# --- (h) check-1 format detail states the trigger ----------------------------





