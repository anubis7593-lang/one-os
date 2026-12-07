from pathlib import Path

import pytest

from src import dispatch


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_code_change_summary_blocks_when_only_one_of_two_targets_changed(tmp_path):
    repo_root = tmp_path / "repo"
    workdir = tmp_path / "work"
    targets = ["src/dispatch.py", "src/gateway.py"]

    _write(repo_root / "src/dispatch.py", "a = 1\n")
    _write(repo_root / "src/gateway.py", "b = 1\n")
    _write(workdir / "src/dispatch.py", "a = 2\n")
    _write(workdir / "src/gateway.py", "b = 1\n")

    with pytest.raises(RuntimeError, match="两目标文件 md5 均已变"):
        dispatch._code_change_summary(str(repo_root), str(workdir), targets)


def test_code_change_summary_passes_when_both_targets_changed(tmp_path):
    repo_root = tmp_path / "repo"
    workdir = tmp_path / "work"
    targets = ["src/dispatch.py", "src/gateway.py"]

    _write(repo_root / "src/dispatch.py", "a = 1\n")
    _write(repo_root / "src/gateway.py", "b = 1\n")
    _write(workdir / "src/dispatch.py", "a = 2\n")
    _write(workdir / "src/gateway.py", "b = 2\n")

    changed, summary = dispatch._code_change_summary(str(repo_root), str(workdir), targets)

    assert changed == targets
    assert "src/dispatch.py" in summary
    assert "src/gateway.py" in summary


def test_code_change_summary_v58_new_file_exception_survives(tmp_path):
    # V68 refinement: the dual-target gate must not break the V58
    # genuine-new-file exception. Two targets, zero changed, but a
    # genuine new implementation file exists -> the old path returns
    # ([], "新增实现文件：...") instead of raising.
    repo_root = tmp_path / "repo"
    workdir = tmp_path / "work"
    targets = ["src/dispatch.py", "src/gateway.py"]

    _write(repo_root / "src/dispatch.py", "a = 1\n")
    _write(repo_root / "src/gateway.py", "b = 1\n")
    _write(workdir / "src/dispatch.py", "a = 1\n")
    _write(workdir / "src/gateway.py", "b = 1\n")
    _write(workdir / "src/newmod.py", "x = 1\n")

    changed, summary = dispatch._code_change_summary(
        str(repo_root), str(workdir), targets, new_files=["src/newmod.py"])

    assert changed == []
    assert "新增实现文件" in summary
    assert "src/newmod.py" in summary


def test_code_change_summary_zero_change_keeps_old_message(tmp_path):
    # V68 refinement: zero changed + no new files still raises the OLD
    # message, not the dual-target one — the zero-change path is
    # untouched by the gate.
    repo_root = tmp_path / "repo"
    workdir = tmp_path / "work"
    targets = ["src/dispatch.py", "src/gateway.py"]

    _write(repo_root / "src/dispatch.py", "a = 1\n")
    _write(repo_root / "src/gateway.py", "b = 1\n")
    _write(workdir / "src/dispatch.py", "a = 1\n")
    _write(workdir / "src/gateway.py", "b = 1\n")

    with pytest.raises(RuntimeError, match="未改动任何指定文件"):
        dispatch._code_change_summary(str(repo_root), str(workdir), targets)
