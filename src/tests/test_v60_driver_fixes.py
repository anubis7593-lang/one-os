"""V60 driver-fix regression tests (runs 49/50/51/53 resubmission preconditions).
Pure-function tests: temp dirs only, no DB, no network, no model calls.
Covers D2 (task-cumulative _new_files for the T2 presence check) and
D3 (top-level imports of root modules, via _t2_top_level_imports).
D1 (evidence count line), D4 (continuation prompt) and D5 (Codex prompt
landing) are probe-verified (see the v60 fix report); their logic lives
inline in maf_execute / codex_execute and is not unit-testable without
a full driver run.
"""
import tempfile
from pathlib import Path

from src.dispatch import (
    _code_change_summary,
    _t2_impl_presence_check,
    _t2_top_level_imports,
)

MODULE_SRC = "def load_rules(db=None):\n    return []\n\n\ndef check_alignment(rules):\n    return []\n"


def _mk_repo(tmp):
    repo = Path(tmp) / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "dispatch.py").write_text("ORIGINAL\n", encoding="utf-8")
    return repo


def _mk_workdir(tmp):
    wd = Path(tmp) / "wd"
    (wd / "src" / "tests").mkdir(parents=True)
    (wd / "src" / "dispatch.py").write_text("ORIGINAL\n", encoding="utf-8")
    (wd / "rule_audit_check.py").write_text(MODULE_SRC, encoding="utf-8")
    (wd / "src" / "tests" / "test_rule_audit_check.py").write_text(
        "from src.rule_audit_check import check_alignment, load_rules\n"
        "\n\ndef test_load_rules_empty():\n    assert load_rules() == []\n",
        encoding="utf-8")
    return wd


def test_top_level_imports_finds_single_segment_names():
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp)
        (wd / "src" / "tests").mkdir(parents=True)
        (wd / "src" / "tests" / "test_x.py").write_text(
            "from rule_audit_check import check_alignment\n"
            "import json\n"
            "from src import maf\n"
            "from a.b import c\n",
            encoding="utf-8")
        names = _t2_top_level_imports(str(wd))
        assert "rule_audit_check" in names
        assert "json" in names
        assert "src" in names
        # V62: a dotted import contributes its ROOT segment now (the
        # old filter dropped it, which hid workdir-root packages from
        # the overlay — run 57/61 blind spot). Only the root is kept.
        assert "a" in names
        assert "b" not in names


def test_top_level_imports_ignores_relative_imports():
    with tempfile.TemporaryDirectory() as tmp:
        wd = Path(tmp)
        (wd / "src" / "tests").mkdir(parents=True)
        (wd / "src" / "tests" / "test_x.py").write_text(
            "from . import helper\nfrom .. import other\n",
            encoding="utf-8")
        assert _t2_top_level_imports(str(wd)) == set()


def test_presence_check_passes_with_cumulative_new_files():
    # run 51 attempt-2 shape: the new module was created in attempt 1,
    # only the test file changed in attempt 2. With the task-cumulative
    # baseline the module still counts as a new file.
    with tempfile.TemporaryDirectory() as tmp:
        repo = _mk_repo(tmp)
        wd = _mk_workdir(tmp)
        ok, _detail = _t2_impl_presence_check(
            str(wd), ["src/dispatch.py"], str(repo),
            new_files=["rule_audit_check.py", "src/tests/test_rule_audit_check.py", "DESIGN.md"])
        assert ok is True


def test_presence_check_still_blocks_genuinely_empty_round():
    # A round with no target change and no new files at all must still
    # be blocked (the D2 fix must not turn the check into a pass-through).
    with tempfile.TemporaryDirectory() as tmp:
        repo = _mk_repo(tmp)
        wd = Path(tmp) / "wd"
        (wd / "src").mkdir(parents=True)
        (wd / "src" / "dispatch.py").write_text("ORIGINAL\n", encoding="utf-8")
        ok, detail = _t2_impl_presence_check(
            str(wd), ["src/dispatch.py"], str(repo), new_files=[])
        assert ok is False
        assert "实现未写入目标文件" in detail


def test_code_change_summary_names_cumulative_new_files():
    with tempfile.TemporaryDirectory() as tmp:
        repo = _mk_repo(tmp)
        wd = _mk_workdir(tmp)
        changed, summary = _code_change_summary(
            str(repo), str(wd), ["src/dispatch.py"],
            new_files=["rule_audit_check.py", "src/tests/test_rule_audit_check.py"])
        assert changed == []
        assert "rule_audit_check.py" in summary
