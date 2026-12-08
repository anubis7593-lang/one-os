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






    # V67: no 8,000-char cap any more — the length assertion is removed;
    # the prompt is bounded by the central budget, not a character limit.


# ---------------------------------------------------------------- fix 2




# ---------------------------------------------------------------- fix 3


def _mk_fake_repo(tmp):
    repo = Path(tmp) / "repo"
    (repo / "src" / "tests").mkdir(parents=True)
    (repo / "src" / "dispatch.py").write_text("ORIGINAL\n", encoding="utf-8")
    return repo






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
