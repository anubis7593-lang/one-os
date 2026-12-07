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


def test_js_target_parses_with_src_prefix():
    assert dispatch._code_targets_from_text(_PROOF_TARGET_LINE) == [
        "src/static/app.js"]


def test_proof_instruction_excerpts_parse_to_single_js_target():
    # Declaration + citations + precondition together: exactly one
    # target, no phantom 'src/app.js' from the bare citations.
    text = "\n".join([_PROOF_TARGET_LINE, _PROOF_CITATION_LINE,
                      _PROOF_PRECONDITION_LINE])
    assert dispatch._code_targets_from_text(text) == ["src/static/app.js"]


def test_bare_js_citations_are_not_targets():
    # Every bare 'app.js' form in the proof instruction: line
    # citations, the "全文" census, the bare filename.
    text = ("app.js:14、app.js:139、app.js:8、app.js:140；全文 setInterval 0 处；"
            "只改 app.js，只读 load():14、render():139、文件末尾:140 三处附近。")
    assert dispatch._code_targets_from_text(text) == []


def test_naive_extension_would_create_phantom_target():
    # Why the prefix rule exists: the obvious regex (just adding js
    # to the .py alternative) extracts a phantom second target from
    # the real instruction excerpts — 'src/app.js' does not exist in
    # the repo, _stage_code_targets would leave it un-staged, and
    # _code_change_summary could never mark it changed, so the
    # two-target rule (len(targets) >= 2) would fail every submission.
    # This test pins the hazard; the fix must never produce it.
    naive = re.compile(r"(?:src/)?([\w\-/]+\.(?:py|js))\b")
    text = "\n".join([_PROOF_TARGET_LINE, _PROOF_CITATION_LINE,
                      _PROOF_PRECONDITION_LINE])
    out = []
    for m in naive.finditer(text):
        p = "src/" + m.group(1).lstrip("/")
        if p not in out:
            out.append(p)
    assert out == ["src/static/app.js", "src/app.js"]
    assert dispatch._code_targets_from_text(text) == ["src/static/app.js"]


def test_py_targets_unchanged():
    # No regression on the .py behaviour the parser has had since
    # F-RUN-1: bare names, src/ prefix, order, dedup.
    parse = dispatch._code_targets_from_text
    assert parse("改 src/maf.py 的 handoff 路径") == ["src/maf.py"]
    assert parse("改 maf.py 的 handoff 路径") == ["src/maf.py"]
    assert parse("改 src/dispatch.py 与 src/gateway.py") == [
        "src/dispatch.py", "src/gateway.py"]
    assert parse("src/maf.py 再改 src/maf.py") == ["src/maf.py"]
    assert parse("") == []
    assert parse(None) == []


def test_mixed_py_and_js_targets():
    # A task naming both kinds keeps order and dedups across kinds.
    assert dispatch._code_targets_from_text(
        "改 src/static/app.js 与 src/maf.py") == [
        "src/static/app.js", "src/maf.py"]


def test_css_and_html_are_not_targets():
    # Deliberate .js-only scope: the repo's other live static files
    # (style.css, index.html) are not parseable targets yet. A future
    # task needing them extends the same way; it is not smuggled in
    # here.
    assert dispatch._code_targets_from_text(
        "改 src/static/style.css 与 src/static/index.html") == []


def test_error_message_names_js_and_prefix_rule():
    # The raise itself lives in codex_execute (needs a DB read), so
    # the message wording is asserted on the module source: the new
    # wording must name .js and the src/ prefix rule, and the old
    # .py-only wording must be gone.
    src = Path(dispatch.__file__).read_text(encoding="utf-8")
    assert "src/*.py 或 src/*.js" in src
    assert ".js 目标须写全 src/ 路径，如 src/static/app.js" in src
    assert "须写明要改的 src/*.py（不产出替代模块）" not in src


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


def _stage(tmp, repo, workdir):
    tests = dispatch._workdir_test_files(str(workdir))
    assert [t.name for t in tests] == ["test_live_page.py"]
    staged = Path(tmp) / "staged"
    staged.mkdir()
    dispatch._stage_pytest_overlay(str(workdir), staged, repo, tests)
    return staged


def test_overlay_stages_modified_js_target():
    # The proof's T2 pytest reads the target's source text: the
    # staged copy must be the MODIFIED app.js, not the pristine repo
    # copy that copytree placed in tmp/src/ first.
    with tempfile.TemporaryDirectory() as tmp:
        repo, workdir = _repo_and_workdir(tmp, _MODIFIED_APP_JS)
        staged = _stage(tmp, repo, workdir)
        got = (staged / "src" / "static" / "app.js").read_text(encoding="utf-8")
        assert got == _MODIFIED_APP_JS
        assert "setInterval(load, 30000)" in got


def test_overlay_still_stages_py_targets():
    # No regression: the .py overlay path that has worked since R-1
    # still wins over the repo copy.
    with tempfile.TemporaryDirectory() as tmp:
        repo, workdir = _repo_and_workdir(tmp, _PRISTINE_APP_JS, _MODIFIED_MAF)
        staged = _stage(tmp, repo, workdir)
        assert (staged / "src" / "maf.py").read_text(encoding="utf-8") == _MODIFIED_MAF
        assert (staged / "src" / "static" / "app.js").read_text(
            encoding="utf-8") == _PRISTINE_APP_JS


def test_overlay_skips_pycache_and_pyc():
    # The R-1 loop widened from rglob("*.py") to rglob("*"): bytecode
    # must not ride along.
    with tempfile.TemporaryDirectory() as tmp:
        repo, workdir = _repo_and_workdir(tmp, _MODIFIED_APP_JS)
        cache = workdir / "src" / "__pycache__"
        cache.mkdir()
        (cache / "maf.cpython-311.pyc").write_bytes(b"\x00\x01")
        staged = _stage(tmp, repo, workdir)
        assert not (staged / "src" / "__pycache__").exists()
        assert (staged / "src" / "static" / "app.js").read_text(
            encoding="utf-8") == _MODIFIED_APP_JS


def test_overlay_stages_src_test_at_its_original_relative_path():
    # V79 (run 92 RC1): a test under workdir/src/tests/ is staged
    # at tmp/src/tests/ -- its original relative path -- so
    # parents[N] resolution means the same thing under the harness
    # as in place. The old behaviour (flat-copy to the tmp root)
    # broke run 92's TC1-TC5 test file (parents[1] resolved to
    # deploys/96/ instead of src/).
    with tempfile.TemporaryDirectory() as tmp:
        repo, workdir = _repo_and_workdir(tmp, _MODIFIED_APP_JS)
        staged = _stage(tmp, repo, workdir)
        assert (staged / "src" / "tests" / "test_live_page.py").exists()
        assert not (staged / "test_live_page.py").exists()
