"""V63 driver-fix tests (runs 60/63/64 resubmission preconditions).
Pure-function tests + one real subprocess pytest run: temp dirs only,
no DB, no network, no model calls.
Covers the two v63 fixes:
  (1) MAF prompt ref/ injection (_maf_ref_md5s, _maf_ref_expected_md5,
      _maf_ref_scan, _maf_ref_read, _maf_ref_injection) — run 60 cause:
      ref/ was placed in the workdir but never read into the analyst
      prompt, so the analyst wrote "run 51 passing draft not seen"
      three rounds in a row.
  (2) pytest interpreter selection (_pytest_python, _run_pytest_full) —
      run 63/64 cause: the dispatch driver ran under system python3
      (/usr/bin/python3, no pytest) while pytest 9.2.0 lives only in
      the repo .venv; both T2 pytest outputs were a single line
      `/usr/bin/python3: No module named pytest`.
The live proofs that need the real run-51 files and the real run-60
instruction (prompt contains both documents verbatim, md5 mismatch
declares instead of injecting) are probe-verified, see the v63 fix
report (probe_v63.py).
"""
import os
import sys
import tempfile
from pathlib import Path

from src.dispatch import (
    _maf_ref_expected_md5,
    _maf_ref_injection,
    _maf_ref_md5s,
    _maf_ref_read,
    _maf_ref_scan,
    _pytest_python,
    _run_pytest_full,
)

ANALYST_BODY = (
    "# T1 审计报告：现有规则制度审计与分层最小约束管理机制（v4）\n"
    "## §0 规则总清单（一句话定性）\n"
    "- #1（enforced）：核心安全/部署/隔离，程序强制，合理，继续用。\n"
    "正文第二段：本稿为 run 51 第 2 轮通过稿，供后轮逐字采用。\n"
)
REVIEWER_BODY = (
    "复核员文档：r2 复核结论\n"
    "§12 五步实施顺序：先交付核对脚本，再处理无争议项。\n"
)


def _write_ref(tmp, name, text):
    ref = Path(tmp) / "ref"
    p = ref / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _md5_of(text):
    import hashlib

    return hashlib.md5(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- fix 1: md5 提取
def test_maf_ref_md5s_only_near_ref():
    analyst_md5 = _md5_of(ANALYST_BODY)
    stray_md5 = "d" * 32  # 有效 md5 形态，但离任何 ref/ 提及都 >300 字符
    ctx = (
        "§0–§11 逐字采用 ref/ 里 run 51 第 2 轮通过稿原文"
        "（分析员稿 md5 %s，5,717 字符），不得推倒重写。\n"
        "%s\n"
        "生产基线：dispatch md5 %s（本行无相关提及，须被忽略）。"
        % (analyst_md5, "垫" * 400, stray_md5)
    )
    got = _maf_ref_md5s(ctx)
    assert got == [analyst_md5], got


def test_maf_ref_md5s_empty_without_ref():
    assert _maf_ref_md5s("dispatch md5 " + "a" * 32) == []
    assert _maf_ref_md5s("") == []
    assert _maf_ref_md5s(None) == []


def test_maf_ref_expected_md5_near_path():
    ctx = "采用前先读 ref/task-466-maf-sequential-analyst-r2.txt（md5 %s）并核对。" % (
        "b" * 32
    )
    assert _maf_ref_expected_md5(ctx, "task-466-maf-sequential-analyst-r2.txt") == "b" * 32
    assert _maf_ref_expected_md5(ctx, "other-file.txt") is None


# ---------------------------------------------------------------- fix 1: 扫描与读取
def test_maf_ref_scan_missing_dir():
    by_path, by_md5 = _maf_ref_scan("/tmp/does-not-exist-v63-ref")
    assert by_path == {} and by_md5 == {}


def test_maf_ref_scan_and_read_roundtrip(tmp_path):
    _write_ref(tmp_path, "a.txt", ANALYST_BODY)
    by_path, by_md5 = _maf_ref_scan(str(Path(tmp_path) / "ref"))
    assert by_path == {"a.txt": str(Path(tmp_path) / "ref" / "a.txt")}
    assert by_md5[_md5_of(ANALYST_BODY)] == "a.txt"
    ok, text, md5, n = _maf_ref_read(str(Path(tmp_path) / "ref" / "a.txt"))
    assert ok and text == ANALYST_BODY and md5 == _md5_of(ANALYST_BODY)
    assert n == len(ANALYST_BODY)


def test_maf_ref_read_missing_file():
    ok, reason, md5, n = _maf_ref_read("/tmp/does-not-exist-v63-file.txt")
    assert not ok and md5 is None and n == 0 and reason


# ---------------------------------------------------------------- fix 1: 注入（md5 引用形式，run 60 实况）
def _md5_ctx():
    return (
        "§0–§11 逐字采用 ref/ 里 run 51 第 2 轮通过稿原文"
        "（分析员稿 md5 %s，5,717 字符），不得推倒重写；"
        "§12 取复核员文档的 5 步，md5 %s，全文见 ref/；不得自拟。"
        % (_md5_of(ANALYST_BODY), _md5_of(REVIEWER_BODY))
    )


def test_maf_ref_injection_md5_form_injects_both_verbatim(tmp_path):
    _write_ref(tmp_path, "task-466-maf-sequential-analyst-r2.txt", ANALYST_BODY)
    _write_ref(tmp_path, "task-466-maf-sequential-reviewer-r2.txt", REVIEWER_BODY)
    inj = _maf_ref_injection(_md5_ctx(), str(tmp_path))
    assert "【ref/ 参考文件" in inj
    # 全文逐字在内：长片段命中
    assert "- #1（enforced）：核心安全/部署/隔离，程序强制，合理，继续用。" in inj
    assert "§12 五步实施顺序：先交付核对脚本，再处理无争议项。" in inj
    assert _md5_of(ANALYST_BODY) in inj and _md5_of(REVIEWER_BODY) in inj


def test_maf_ref_injection_md5_mismatch_declares_no_content(tmp_path):
    _write_ref(tmp_path, "task-466-maf-sequential-analyst-r2.txt", "被掉包的版本")
    _write_ref(tmp_path, "task-466-maf-sequential-reviewer-r2.txt", REVIEWER_BODY)
    inj = _maf_ref_injection(_md5_ctx(), str(tmp_path))
    assert "md5 不符" in inj
    assert "被掉包的版本" not in inj  # 错文不得注入
    # 另一份相符的文件仍正常注入
    assert "§12 五步实施顺序" in inj


def test_maf_ref_injection_missing_declares(tmp_path):
    _write_ref(tmp_path, "task-466-maf-sequential-reviewer-r2.txt", REVIEWER_BODY)
    inj = _maf_ref_injection(_md5_ctx(), str(tmp_path))
    assert "缺失" in inj
    assert _md5_of(ANALYST_BODY) in inj  # 声明写明是哪个 md5 缺失
    assert "§12 五步实施顺序" in inj


def test_maf_ref_injection_no_ref_reference_returns_empty(tmp_path):
    _write_ref(tmp_path, "unrelated.txt", "与指令无关的文件")
    assert _maf_ref_injection("普通任务，无任何 ref 引用。", str(tmp_path)) == ""
    # 无 ref/ 目录时同样返回 ""，提示词与 v62 逐字相同
    assert _maf_ref_injection("普通任务，无任何 ref 引用。", str(tmp_path / "nope")) == ""


def test_maf_ref_injection_path_form(tmp_path):
    _write_ref(tmp_path, "sub" + os.sep + "doc.txt", ANALYST_BODY)
    ctx = "采用前先读 ref/sub/doc.txt（md5 %s）并核对。" % _md5_of(ANALYST_BODY)
    inj = _maf_ref_injection(ctx, str(tmp_path))
    assert "- #1（enforced）：核心安全/部署/隔离，程序强制，合理，继续用。" in inj


def test_maf_ref_injection_path_md5_mismatch_no_double_declaration(tmp_path):
    """路径引用带的期望 md5 不符时，只在路径 section 声明一次“不符”，
    不得在 md5 循环里再补一份“缺失”矛盾声明（v63 候选后期补丁）。"""
    _write_ref(tmp_path, "doc.txt", "被掉包的版本")
    ctx = "采用前先读 ref/doc.txt（md5 %s）并核对。" % ("c" * 32)
    inj = _maf_ref_injection(ctx, str(tmp_path))
    assert inj.count("【ref/ md5 不符】") == 1
    assert "【ref/ 缺失】" not in inj
    assert "被掉包的版本" not in inj


def test_maf_ref_injection_truncates_long_file_with_marker(tmp_path):
    # V67: the per-file 30,000-char cap is removed — a long file is now
    # injected IN FULL (the old test asserted the tail was dropped).
    # Total size is governed by the caller's budget tiers
    # (_maf_ref_block / _codex_ref_block), not by a per-file truncation.
    long_text = "x" * 30001 + "\n尾部独有标记-TAIL-MARKER-98765"
    _write_ref(tmp_path, "long.txt", long_text)
    ctx = "全文见 ref/long.txt，md5 %s。" % _md5_of(long_text)
    inj = _maf_ref_injection(ctx, str(tmp_path))
    assert "截断" not in inj
    assert "尾部独有标记-TAIL-MARKER-98765" in inj
    assert "x" * 100 in inj  # 前 30000 字符在内
    assert long_text in inj  # 全文在内（含尾部）


def test_maf_ref_injection_unreferenced_files_not_injected(tmp_path):
    _write_ref(tmp_path, "task-466-maf-sequential-analyst-r2.txt", ANALYST_BODY)
    _write_ref(tmp_path, "other-unreferenced.txt", "无关文件独有内容-OTHER-12345")
    inj = _maf_ref_injection(_md5_ctx(), str(tmp_path))
    assert "无关文件独有内容-OTHER-12345" not in inj


# ---------------------------------------------------------------- fix 2: pytest 解释器
def _venv_python_shim(tmp_path):
    """在 tmp_path 下造一个可用的仓库 venv python：不得用 symlink 指向
    真实 venv python——经该路径调用时 Python 按 argv[0] 解析 prefix，
    会找不到 pytest。改用 sh 包装脚本 exec 真实 venv python。"""
    venv_bin = Path(tmp_path) / ".venv" / "bin"
    venv_bin.mkdir(parents=True, exist_ok=True)
    p = venv_bin / "python"
    p.write_text("#!/bin/sh\nexec %s \"$@\"\n" % sys.executable, encoding="utf-8")
    p.chmod(0o755)
    return str(p)


def test_pytest_python_prefers_repo_venv(tmp_path, monkeypatch):
    """驱动以系统 python3 启动时，仍选中有 pytest 的仓库 venv。"""
    shim = _venv_python_shim(tmp_path)
    monkeypatch.setenv("ONE_OS_ROOT", str(tmp_path))
    monkeypatch.setattr(sys, "executable", "/usr/bin/python3")
    assert _pytest_python() == shim


def test_pytest_python_falls_back_to_sys_executable(tmp_path, monkeypatch):
    """仓库无 venv 时回落当前解释器（实例服务本身以 venv 启动时它就是
    venv python；永不抛错）。__file__ 也钉到假根上：实例目录现带
    .venv 软链（与生产同构），否则模块根候选会先胜出。"""
    import src.dispatch as dispatch

    monkeypatch.setenv("ONE_OS_ROOT", str(tmp_path))
    monkeypatch.setattr(dispatch, "__file__", str(tmp_path / "src" / "dispatch.py"))
    got = _pytest_python()
    assert got == sys.executable


def test_run_pytest_full_runs_real_pytest_under_system_python(tmp_path, monkeypatch):
    """run 63 实况复现：驱动解释器是系统 python3（无 pytest），仓库 venv
    在 ONE_OS_ROOT 下——pytest 必须真实跑起来并通过，不是
    'No module named pytest'。"""
    workdir = Path(tmp_path) / "work"
    workdir.mkdir()
    (workdir / "test_sample.py").write_text(
        "def test_v63_sample_passes():\n    assert 1 + 1 == 2\n", encoding="utf-8"
    )
    _venv_python_shim(tmp_path)
    monkeypatch.setenv("ONE_OS_ROOT", str(tmp_path))
    monkeypatch.setattr(sys, "executable", "/usr/bin/python3")
    note, out, rc = _run_pytest_full(str(workdir))
    assert rc == 0, out
    assert note.startswith("pytest 实测通过"), note
    assert "No module named pytest" not in out


def test_run_pytest_full_reports_real_failure(tmp_path, monkeypatch):
    """失败的测试必须如实报未通过，而不是报环境缺失。"""
    workdir = Path(tmp_path) / "work"
    workdir.mkdir()
    (workdir / "test_sample.py").write_text(
        "def test_v63_sample_fails():\n    assert 1 == 2\n", encoding="utf-8"
    )
    monkeypatch.setenv("ONE_OS_ROOT", str(tmp_path))
    note, out, rc = _run_pytest_full(str(workdir))
    assert rc != 0
    assert note.startswith("pytest 实测未通过"), note
    assert "No module named pytest" not in out
