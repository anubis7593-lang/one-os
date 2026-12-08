"""V70 driver fixes (live-page proof blocker).

Pure-function tests + temp dirs only, no network, no model calls,
zero tokens. Items:
1. target parser accepts .js (the proof task's only target is
   src/static/app.js, which v69 parsed to [] so codex_execute would
   raise before T2 ever started);
2. the .js extension is scoped, not naive: a bare 'app.js' line
   citation (the proof instruction has 15 of them, e.g. 'app.js:14')
   must NOT become a target — the naive extension would normalize
   it to the nonexistent 'src/app.js', a phantom second target the
   two-target rule could never see changed, so the run could never
   submit. Only src/-prefixed .js names parse;
3. the pytest overlay stages a modified .js target: it used to copy
   only *.py out of workdir/src/, so tmp/src/static/app.js stayed
   the pristine repo copy and the T2 pytest would have tested the
   unmodified file.
"""
import re
import shutil
import tempfile
from pathlib import Path

from src import dispatch

# ---- item 1: .js target parsing ----

# Verbatim excerpts from the live-page proof instruction v1
# (~/workspace/live-page-proof-instruction-v1.txt, md5 e26d5d25...):
# the normative target declaration, a bare line citation, and the
# pristine-precondition line. The full instruction has 5 src/-prefixed
# 'src/static/app.js' tokens and 15 bare 'app.js' tokens, zero '.py'.
_PROOF_TARGET_LINE = "目标文件：src/static/app.js（唯一目标）"
_PROOF_CITATION_LINE = (
    "调用顺序（app.js:14，单行 1,673 字符）：load() 先 await /overview，"
    "过一次票据检查后写 overview；渲染门控（app.js:139）：render() 首行"
    " if(!overview)return;，overview 未到之前页面只有静态壳。"
)
_PROOF_PRECONDITION_LINE = (
    "前提（先读，错前提即错全部）：工作目录 src/static/app.js 是 pristine"
    " v69（831b446b6eadb733cceb50c4e2916be0，77,077 字节，140 行）。"
)


















# ---- item 2: pytest overlay stages a modified .js target ----

_PRISTINE_APP_JS = "async function load(){ await api('/overview'); render(); }\n"
_MODIFIED_APP_JS = (
    "async function load(){ await api('/overview'); render(); }\n"
    "setInterval(load, 30000)\n")
_PRISTINE_MAF = "def run():\n    return 1\n"
_MODIFIED_MAF = "def run():\n    return 2\n"


def _repo_and_workdir(tmp, app_js, maf=None):
    """Fake repo root (pristine src/) + fake workdir (modified target
    + one test file), in the shapes _stage_pytest_overlay expects."""
    repo = Path(tmp) / "repo"
    (repo / "src" / "static").mkdir(parents=True)
    (repo / "src" / "tests").mkdir(parents=True)
    (repo / "src" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "static" / "app.js").write_text(
        _PRISTINE_APP_JS, encoding="utf-8")
    if maf is not None:
        (repo / "src" / "maf.py").write_text(_PRISTINE_MAF, encoding="utf-8")
    workdir = Path(tmp) / "workdir"
    (workdir / "src" / "static").mkdir(parents=True)
    (workdir / "src" / "tests").mkdir(parents=True)
    (workdir / "src" / "static" / "app.js").write_text(app_js, encoding="utf-8")
    if maf is not None:
        (workdir / "src" / "maf.py").write_text(maf, encoding="utf-8")
    test = workdir / "src" / "tests" / "test_live_page.py"
    test.write_text("def test_x():\n    assert True\n", encoding="utf-8")
    return repo, workdir










