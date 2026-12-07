"""V62 driver-fix tests (runs 54/56/57/58 resubmission preconditions).
Pure-function tests: temp dirs only, no DB, no network, no model calls.
Covers the five v62 fixes:
  (1) T2 prompt strips the T1-only section (_strip_t1_section);
  (2) D2 _new_files excludes driver-placed ref/ + pytest log (_t2_new_files);
  (3) D3 dotted imports + root package dirs (_t2_top_level_imports,
      _stage_pytest_overlay);
  (4) check-1 feedback carries the format diagnosis + reviewer
      diagnosis (_t1_missing_format_detail, _t1_reviewer_diag_excerpt);
  (5) Codex reservation covers the workdir context
      (_codex_workdir_context_tokens, reserve size wiring).
The end-to-end proofs that need a live Codex run or a full driver run
(real prompt < 8,000 on the four v4 instructions, real pytest pass on
a dotted package import, real reservation vs settlement calibration)
are probe-verified, see the v62 fix report.
"""
import tempfile
from pathlib import Path

from src.codex_client import (
    CODEX_MAX_WORKDIR_CONTEXT_TOKENS,
    CODEX_OUTPUT_ALLOWANCE,
    _budget_reserve_id,
    _codex_workdir_context_tokens,
)
from src.dispatch import (
    CODE_KIND_CODE,
    _build_codex_prompt,
    _stage_pytest_overlay,
    _t1_content_presence,
    _t1_missing_format_detail,
    _t1_reviewer_diag_excerpt,
    _t2_new_files,
    _t2_top_level_imports,
    _strip_t1_section,
)


# ---------------------------------------------------------------- fix 1
_T1_IMPERATIVE = "T1 文档的全部内容是以下四个代码块，逐字抄入文档，不得改写"
_CTX_TEMPLATE = """给1号加一个功能：统一取消机制（v4）。
背景：生产 dispatch.py md5 a2002eb2（v61，4,845 行）。{pad}
目标文件：src/dispatch.py、src/main.py
任务 1（T1，需求与验收标准）：{t1}
代码块一（签名）：
```python
def _precheck(project_id, run_id=None):
```
任务 2（T2，技术方案与实现）：按 T1 文档从零实现。第一步：状态机与预查。第二步：写测试与 DESIGN.md。
"""


def _mk_ctx():
    return _CTX_TEMPLATE.format(
        pad="事实均由柒在生产代码上亲手核实。" * 120,
        t1=_T1_IMPERATIVE + "、不得加字、不得加说明、不加标题、不加标签、不加任何代码块之外的文字——连标题行也不加。")


def test_strip_t1_section_removes_task1_keeps_task2():
    stripped = _strip_t1_section(_mk_ctx())
    assert _T1_IMPERATIVE not in stripped
    assert "逐字抄入文档" not in stripped
    assert "已剥离" in stripped
    assert "任务 2（T2，技术方案与实现）" in stripped
    assert "按 T1 文档从零实现" in stripped
    assert "目标文件：src/dispatch.py" in stripped
    assert "背景：生产 dispatch.py" in stripped


def test_strip_t1_section_leaves_unmarked_instruction_unchanged():
    # The rule-audit instruction has no 任务 1/任务 2 markers: the
    # strip must be a no-op there, never mangle an instruction it
    # does not recognise.
    text = "给1号加一个功能：自主审计现有规则制度。\n八、T1 文档：审计报告，14 节。\n九、T2 交付物：候选制度设计文件 + 程序校验脚本 + pytest 用例。"
    assert _strip_t1_section(text) == text
    assert _strip_t1_section("") == ""
    assert _strip_t1_section("任务 1（T1）：只有任务 1，没有任务 2") == "任务 1（T1）：只有任务 1，没有任务 2"


def test_codex_prompt_has_no_t1_format_constraint():
    ctx = _mk_ctx()
    assert _T1_IMPERATIVE in ctx  # the test input really has the trap
    prompt = _build_codex_prompt(
        "数据库主管", "技术方案与实现", _strip_t1_section(ctx),
        "/root/one-os/deploys/63/task-531", CODE_KIND_CODE,
        ["src/dispatch.py", "src/main.py"], model_id="openai/gpt-5.3-codex")
    assert _T1_IMPERATIVE not in prompt
    assert "任务 2（T2，技术方案与实现）" in prompt
    assert "src/dispatch.py" in prompt
    # V67: no 8,000-char cap any more — the length assertion is removed;
    # the prompt is bounded by the central budget, not a character limit.


# ---------------------------------------------------------------- fix 2
def test_new_files_excludes_ref_and_pytest_log():
    baseline = {"src/dispatch.py", "task-1-codex-prompt-r1.txt"}
    actual = ["src/dispatch.py", "task-1-codex-prompt-r1.txt",
              "ref/a.md", "ref/b.md", "ref/deep/c.txt",
              "pytest-last-run.log", "DESIGN.md",
              "src/tests/test_x.py", "task-1-codex-transcript-r1.txt",
              "task-1-t2-baseline.json"]
    assert _t2_new_files(actual, baseline) == ["DESIGN.md", "src/tests/test_x.py"]


def test_new_files_still_counts_real_deliverables():
    assert _t2_new_files(["rule_audit_check.py", "DESIGN.md"], set()) == [
        "rule_audit_check.py", "DESIGN.md"]
    assert _t2_new_files([], set()) == []
    # A ref/ file the model itself creates is still excluded from the
    # count (Codex is instructed never to write ref/); the file
    # itself stays on disk for the reviewer to see.
    assert _t2_new_files(["ref/model-note.md"], set()) == []


# ---------------------------------------------------------------- fix 3
def test_top_level_imports_finds_dotted_roots():
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp)
        (wd / "src" / "tests").mkdir(parents=True)
        (wd / "src" / "tests" / "test_x.py").write_text(
            "def test_a():\n"
            "    from mypkg.sub import THING\n"
            "    import pkg.sub\n"
            "    from a.b import c\n",
            encoding="utf-8")
        names = _t2_top_level_imports(str(wd))
        assert "mypkg" in names
        assert "pkg" in names
        assert "a" in names
        assert "sub" not in names
        assert "b" not in names
        assert "c" not in names


def _mk_fake_repo(tmp):
    repo = Path(tmp) / "repo"
    (repo / "src" / "tests").mkdir(parents=True)
    (repo / "src" / "dispatch.py").write_text("ORIGINAL\n", encoding="utf-8")
    return repo


def test_stage_overlay_copies_root_package_dir():
    with tempfile.TemporaryDirectory() as tmp:
        repo = _mk_fake_repo(tmp)
        wd = Path(tmp) / "wd"
        (wd / "mypkg").mkdir(parents=True)
        (wd / "mypkg" / "__init__.py").write_text("", encoding="utf-8")
        (wd / "mypkg" / "sub.py").write_text("THING = 1\n", encoding="utf-8")
        (wd / "other_pkg").mkdir()
        (wd / "other_pkg" / "__init__.py").write_text("", encoding="utf-8")
        (wd / "other_pkg" / "x.py").write_text("X = 1\n", encoding="utf-8")
        (wd / "src").mkdir()
        (wd / "src" / "dispatch.py").write_text("MODIFIED\n", encoding="utf-8")
        (wd / "test_pkg.py").write_text(
            "def test_sub():\n    from mypkg.sub import THING\n    assert THING == 1\n",
            encoding="utf-8")
        out = Path(tmp) / "overlay"
        out.mkdir()
        skipped = _stage_pytest_overlay(str(wd), out, str(repo), [wd / "test_pkg.py"])
        assert skipped == []
        assert (out / "mypkg" / "sub.py").is_file()
        assert (out / "mypkg" / "sub.py").read_text(encoding="utf-8") == "THING = 1\n"
        assert (out / "mypkg" / "__init__.py").is_file()
        # Unimported names never enter the overlay.
        assert not (out / "other_pkg").exists()
        # The staged target still wins over the repo copy (R-1).
        assert (out / "src" / "dispatch.py").read_text(encoding="utf-8") == "MODIFIED\n"
        # The test file itself lands at the overlay root.
        assert (out / "test_pkg.py").is_file()


def test_stage_overlay_still_copies_flat_root_module():
    with tempfile.TemporaryDirectory() as tmp:
        repo = _mk_fake_repo(tmp)
        wd = Path(tmp) / "wd"
        (wd / "src" / "tests").mkdir(parents=True)
        (wd / "rule_audit_check.py").write_text("def load_rules():\n    return []\n", encoding="utf-8")
        (wd / "src" / "tests" / "test_rule_audit_check.py").write_text(
            "from rule_audit_check import load_rules\n\n\n"
            "def test_load_rules_empty():\n    assert load_rules() == []\n",
            encoding="utf-8")
        out = Path(tmp) / "overlay"
        out.mkdir()
        _stage_pytest_overlay(str(wd), out, str(repo), [wd / "src" / "tests" / "test_rule_audit_check.py"])
        assert (out / "rule_audit_check.py").is_file()
        # V79 (run 92 RC1): a test under workdir/src/ keeps its
        # original relative path (tmp/src/tests/), so parents[N]
        # resolution means the same thing under the harness as in
        # place -- it no longer flat-copies to the overlay root.
        assert (out / "src" / "tests" / "test_rule_audit_check.py").is_file()
        assert not (out / "test_rule_audit_check.py").exists()


# ---------------------------------------------------------------- fix 4
_APPENDIX_LIST_DOC = """# 审计报告
### §0 规则总清单
1. **#1 Enforced**：核心强制规则。
### §11 新旧方案的验证结果
- **TC1**：断言 ["a", "b"]。引用："指令原文片段一"。
- **TC2**：断言 ["c", "d"]。引用："指令原文片段二"。
- **TC3**：断言 ["e", "f"]。引用："指令原文片段三"。
### 附录 A 自证记录
1. **核对记录**：14 节内容已全部按要求填写。核对人：1号（分析员），日期：本次 run。
2. **核对记录**：TC1-TC3 已定义。核对人：1号（分析员），日期：本次 run。
3. **核对记录**：引用路径均在允许清单内。核对人：1号（分析员），日期：本次 run。
"""

# V91: the section heading promises a TC list (that is what
# triggers (b) now); the prose "断言：" lines still count 0.
_TC_PROSE_DOC = """# 审计报告
### §0 总清单
- 规则 #1：核心规则。
### §11 TC 断言列表
- TC1 断言：第一条断言内容。
- TC2 断言：第二条断言内容。
- TC3 断言：第三条断言内容。
### 附录 A 自证记录
| 断言 | 核对方法 | 核对结果 | 核对人 | 日期 |
|---|---|---|---|---|
| a | grep | 通过 | 1号 | 本次 |
| b | grep | 通过 | 1号 | 本次 |
| c | grep | 通过 | 1号 | 本次 |
"""

_APPENDIX_TWO_ROWS_DOC = """# 审计报告
### §0 总清单
- 规则 #1：核心规则。
### 附录 A 自证记录
| 断言 | 核对方法 | 核对结果 | 核对人 | 日期 |
|---|---|---|---|---|
| a | grep | 通过 | 1号 | 本次 |
| b | grep | 通过 | 1号 | 本次 |
"""


def test_missing_format_detail_appendix_list_form():
    # run 56 r1 shape: the appendix is a numbered list, which counts
    # 0 records — the old feedback never said the appendix must be a
    # table, so three rounds repeated the same form.
    ok, missing = _t1_content_presence(_APPENDIX_LIST_DOC)
    assert ok is False
    assert missing == ["无附录A记录"]
    detail = _t1_missing_format_detail(_APPENDIX_LIST_DOC, missing)
    assert "带分隔行" in detail
    assert "编号/要点列表，计 0 条" in detail
    assert "核对结果/核对人/日期" in detail


def test_missing_format_detail_tc_prose_form():
    ok, missing = _t1_content_presence(_TC_PROSE_DOC)
    assert ok is False
    assert missing == ["无 TC assertions 列表"]
    detail = _t1_missing_format_detail(_TC_PROSE_DOC, missing)
    assert "散文式“断言：”行，计 0 条" in detail
    assert "[\"断言1\"" in detail


def test_missing_format_detail_counts_partial_table():
    ok, missing = _t1_content_presence(_APPENDIX_TWO_ROWS_DOC)
    assert ok is False
    assert missing == ["无附录A记录"]
    detail = _t1_missing_format_detail(_APPENDIX_TWO_ROWS_DOC, missing)
    assert "当前仅 2 条" in detail


def test_reviewer_diag_excerpt():
    body = _APPENDIX_LIST_DOC
    reviewer = (
        "## 复核意见\n"
        "### 一、任务范围判断错误\n"
        "附录A 两条记录被写成泛化套话，未按指令要求体现具体修正点，不满足第八条的明确要求。\n"
        "§11 TC 格式要求「断言列表 + 原始指令引用」，上一轮三条 TC 只给了代码路径，没有引用指令原文，格式不完整。\n"
        "引用路径核查均在允许清单内，未出现编造路径，这一点符合要求。\n")
    # V91: a reviewer output with no verdict contributes nothing --
    # this reviewer text carries diagnostic keywords but no verdict.
    outputs = [{"agent": "analyst", "text": body},
               {"agent": "reviewer", "text": reviewer}]
    assert _t1_reviewer_diag_excerpt(outputs, body) == ""
    # With a verdict line, the same diagnostic lines are quoted.
    reviewer_with_verdict = "结论：不通过。\n" + reviewer
    outputs = [{"agent": "analyst", "text": body},
               {"agent": "reviewer", "text": reviewer_with_verdict}]
    ex = _t1_reviewer_diag_excerpt(outputs, body)
    assert "附录A 两条记录被写成泛化套话" in ex
    assert "断言列表 + 原始指令引用" in ex
    assert len(ex) <= 600 + len("；同轮复核员诊断摘录：")
    # A reviewer output identical to the body (verbatim copy, run 58)
    # carries no diagnosis.
    assert _t1_reviewer_diag_excerpt(
        [{"agent": "analyst", "text": body}, {"agent": "reviewer", "text": body}],
        body) == ""
    assert _t1_reviewer_diag_excerpt([], body) == ""


# ---------------------------------------------------------------- fix 5
def test_workdir_context_tokens_counts_files():
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp)
        (wd / "a.py").write_text("a" * 100, encoding="utf-8")  # 26
        (wd / "sub").mkdir()
        (wd / "sub" / "b.txt").write_text("中" * 100, encoding="utf-8")  # 61
        assert _codex_workdir_context_tokens(str(wd)) == 87


def test_workdir_context_tokens_caps_at_100k():
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp)
        (wd / "big.py").write_text("x" * 500000, encoding="utf-8")
        assert _codex_workdir_context_tokens(str(wd)) == CODEX_MAX_WORKDIR_CONTEXT_TOKENS
        assert CODEX_MAX_WORKDIR_CONTEXT_TOKENS == 100000


def test_workdir_context_tokens_missing_dir_zero():
    assert _codex_workdir_context_tokens("/nonexistent/workdir-xyz") == 0


class _FakeReserve:
    """Minimal fused stub: records the max_tokens the driver passes
    to budget_reserve, returns a fixed reservation."""

    def __init__(self):
        self.calls = []

    def budget_reserve(self, messages, allowed, key=None):
        self.calls.append((messages, allowed, key))
        return "res-test", 99999, allowed


class _FakeFused:
    def __init__(self, reserve):
        self.r4enforce = type("E", (), {"budget_reserve": reserve})()


def test_reserve_size_includes_workdir_allowance():
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp)
        (wd / "dispatch.py").write_text("x" * 4000, encoding="utf-8")
        ctx = _codex_workdir_context_tokens(str(wd))
        assert 0 < ctx < CODEX_MAX_WORKDIR_CONTEXT_TOKENS
        fake = _FakeReserve()
        fused = _FakeFused(fake.budget_reserve)
        _res_id, reserved, allowed = _budget_reserve_id(
            fused, [{"role": "user", "content": "prompt"}],
            CODEX_OUTPUT_ALLOWANCE + ctx)
        assert len(fake.calls) == 1
        _msgs, max_tokens, _key = fake.calls[0]
        assert max_tokens == CODEX_OUTPUT_ALLOWANCE + ctx
        assert allowed == CODEX_OUTPUT_ALLOWANCE + ctx
        assert reserved == 99999
