"""V79 run-92 fixes (run 92 root cause: the code itself was correct --
every round landed its own unit -- but the run died on the driver's own
pytest harness, and then overshot its cap on the re-sends).

Pure-function tests + temp dirs + a synthetic repo + stubbed
codex_execute, no network, no model calls, zero tokens. Root causes,
all proven from the real run-92 materials (production DB read live,
fused/calls.jsonl project 96, the audit trail, the server workdir
/root/one-os/deploys/96/task-836/, the observer report
~/workspace/one-os-debug/handover/LIVE-PAGE-PROOF-RUN92-20261205.md
and the snapshots in obs-run92/):

RC1 (MAIN) -- the pytest harness relocated the test file. The driver
copies workdir test files FLAT to the overlay root (tmp/), so
src/tests/test_live_page_app_js.py ran as tmp/test_*.py and its
`Path(__file__).resolve().parents[1] / 'static' / 'app.js'` resolved
to deploys/96/static/app.js (which does not exist) instead of
src/static/app.js. All 5 TC tests failed FileNotFoundError before any
assertion ran ("5 failed, 400 passed"); the submit gate then blocked
the delivery. Run in place the same module passes 5/5. The fix
(dispatch._stage_pytest_overlay): a test under workdir/src/ keeps
its original relative path inside the overlay (tmp/src/tests/...),
so parents[N] resolution means the same thing under the harness as
in place; workdir-root tests stay flat (V58/V60/V62 behaviour
unchanged); the V58 gate-name skip is kept.

RC2 (MAIN) -- the run cap does not constrain re-sends. The cap is
checked once per round at the attempt-loop head; inside
codex_execute the in-round re-prompt loop calls run_with_budget with
no budget check at all, and the fused reserve gates only the
global/project budget, never the run's own budget_tokens. Run 92 r3
started at 259,522 (under the 300,000 cap); its re-send settled
77,279 and pushed the run to 360,998 -- 60,998 over. The fix: a pure
pre-call budget decision (_codex_next_call_allowed) consulted before
the first call (single-pass expected cost) and before each re-send
(max of the last call's actual settle and the multi-call expected
cost); a refusal raises _RunBudgetExceededError, which the attempt
loop maps to stopped_budget with a distinct error; and a post-settle
overrun detector finishes the run as stopped_budget with a distinct
"超上限" error instead of a silent overshoot inside `failed`.

RC3 (secondary) -- the reserve is sized for ONE pass, but a Codex
call's prompt_tokens grow by one full prompt per tool round-trip.
Measured on the 5 real run-92 Codex calls (fused/calls.jsonl):
prompt_tokens = 24,138 + 25,579 x n_tool_calls (OLS, residuals
<=674; per-trip increment 0.96-1.06 prompt tokens per prompt char,
mean ~1.03). r1 turn 1 made 3 calls and settled 102,973 against a
66,638 reserve (refund -36,335): the reserve's prompt term covered
~0.6 of ONE pass (fused estimator) and had no round-trip term at
all. The fix (codex_client): the reserve's `allowed` gains an extra
round-trips term (2 expected extra trips x 1.05 tokens/char x prompt
length); the same constants drive the pre-call expected-settle
estimate. Verified against the real numbers: the old-formula hold
for r1 turn 1 reconstructs to 66,588 (audit: 66,638 -- the 50-token
gap is two small files the reconstruction omits); the new-formula
hold is 117,630, covering the 102,973 settle.

RC4 (secondary) -- the timer literal has four spellings fighting.
The instruction says spaced `setInterval(load, 30000)`; the model
wrote compact `setInterval(load,30000)`; the driver's r2 feedback
quoted the compact landed line as "真实源码", so the test asserted
compact; proof criterion (a2) demands spaced. RULING: the canonical
form is the SPACED literal -- it is the only form stated in the
instruction (the contract the model receives) and in (a2); the
driver enforces it where the compact form was previously blessed,
i.e. in the test-round feedback (_checklist_test_source_feedback):
when a quoted added line carries the compact timer, the feedback
states the canonical spaced literal and permits normalising that
one space in the test round (not a mechanism rewrite). A spacing
mismatch then surfaces as a named impl_failure (one-space fix),
never as a silent criterion fail.

RC5 (item 6) -- DESIGN.md's diff-row-count requirement is
unenforced. The instruction's r3 section requires the submission
evidence to list the target file's diff line count; run 92's
DESIGN.md lists only "本轮新增文件：DESIGN.md（非空）" and the
driver's checklist only checks DESIGN.md exists. The fix
(dispatch._delivery_checklist): when a target really changed and
DESIGN.md exists, it must carry that target's diff count
("+N/-M 行" as _code_change_summary prints it, or the Chinese
"新增 N 行，删除 M 行" form); the missing item names the exact
measured token so the redo round can satisfy it deterministically.

Item 5 (no code change): a plan-only turn falsely claiming a
landing (run 92 r3 turn 1: zero tool calls, transcript claims
DESIGN.md done) is caught by the disk check -- the correct arbiter.
Locked here by an evidence test; no new mechanism.

Fixtures are the real run-92 materials: the pristine app.js
(831b446b), the landed app.js (9e2329ed), the real TC1-TC5 test
file (cfde22bb), the real DESIGN.md (5a9eb562), the real pytest log
(624dc12f), the real r1/r2/r3 prompts, toolcalls and transcripts,
the real oneos.patch (a1ea73a0), the ref/ files and t1-doc.md.
"""

import hashlib
import re
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from src import dispatch
from src import codex_client

try:
    from src import oneos_patch
except ImportError:
    oneos_patch = None

_stage_overlay = getattr(dispatch, "_stage_pytest_overlay", None)
_run_pytest_full = getattr(dispatch, "_run_pytest_full", None)
_delivery_checklist = getattr(dispatch, "_delivery_checklist", None)
_test_source_feedback = getattr(
    dispatch, "_checklist_test_source_feedback", None)
_nolanding_decision = getattr(dispatch, "_codex_nolanding_decision", None)
_CodexPostCheckError = getattr(dispatch, "_CodexPostCheckError", None)
_RunBudgetExceededError = getattr(dispatch, "_RunBudgetExceededError", None)
_next_call_allowed = getattr(dispatch, "_codex_next_call_allowed", None)
_design_diff_ok = getattr(dispatch, "_design_diff_count_ok", None)
_expected_settle = getattr(
    codex_client, "_codex_expected_settle_tokens", None)
_expected_hold = getattr(codex_client, "_codex_expected_hold_tokens", None)
_round_trip_allowance = getattr(
    codex_client, "_codex_round_trip_allowance", None)

_FIX = Path(__file__).resolve().parent / "fixtures"
_PRISTINE_MD5 = "831b446b6eadb733cceb50c4e2916be0"
_LANDED_MD5 = "9e2329eda8b545e1b033a6f3953a3e79"
_TEST_MD5 = "cfde22bb4cfae813ccbe8413cee17b77"
_DESIGN_MD5 = "5a9eb562dda2e3dafaf12e35549fac62"
_PYTEST_LOG_MD5 = "624dc12fe7a695c34de6364cf72b6b00"
_PATCH_MD5 = "a1ea73a0934cf63e76e67116f91180f9"
_TARGET = "src/static/app.js"
_TEST_NAME = "test_live_page_app_js.py"
# Fused/calls.jsonl, project 96, the 5 Codex calls (ts order):
# (prompt_tokens, completion_tokens, tool_calls in that turn)
_R92_CALLS = [
    ("r1t1", 100202, 2771, 3),
    ("r1t2", 49459, 1216, 1),
    ("r2", 75970, 1550, 2),
    ("r3t1", 23930, 267, 0),
    ("r3t2", 75765, 1514, 2),
]
_R92_RESERVES = {"r1t1": 66638, "r1t2": 77115, "r2": 92132,
                 "r3t1": 102597, "r3t2": 112041}
# The driver's record files are named by the turn they were saved
# FOR, not the turn they record: a no-landing turn's record is saved
# by _save_codex_nocall_retry under the retry name (r1-retry1 /
# r3-retry1), and the round's LAST turn under the plain round name
# (r1 / r3). Prompts are the opposite: the first turn's prompt is
# the plain file, the re-send's prompt the retry file. Verified from
# the server mtimes: 02:29:04 retry1 records = r1 turn 1 (3 calls,
# no landing); 02:29:17 r1 records = r1 retry turn (1 call, PATCH
# landed 02:29:12); 02:30:03 retry1 records = r3 turn 1 (0 calls,
# false DESIGN.md claim); 02:30:23 r3 records = r3 retry turn
# (2 calls, DESIGN.md landed 02:30:19).
_RECORD_FILE = {"r1t1": "r1-retry1", "r1t2": "r1", "r2": "r2",
                "r3t1": "r3-retry1", "r3t2": "r3"}
_PROMPT_FILE = {"r1t1": "r1", "r1t2": "r1-retry1", "r2": "r2",
                "r3t1": "r3", "r3t2": "r3-retry1"}
_R92_CAP = 300000
_R92_SPENT_BEFORE_R3 = 259522


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _require_stage():
    assert _stage_overlay is not None, (
        "dispatch._stage_pytest_overlay missing")


def _require_pytest_full():
    assert _run_pytest_full is not None, (
        "dispatch._run_pytest_full missing")


def _require_checklist():
    assert _delivery_checklist is not None, (
        "dispatch._delivery_checklist missing")


def _require_feedback():
    assert _test_source_feedback is not None, (
        "dispatch._checklist_test_source_feedback missing")


def _prompt_text(name):
    """The assembled prompt text of one real run-92 prompt file
    (the driver header + 【驱动注记】 wrapper stripped; the retry
    files carry the re-prompt note instead of the header)."""
    p = _FIX / ("v79_prompt-%s.txt" % name)
    t = p.read_text(encoding="utf-8")
    if name.endswith("retry1"):
        prompt, _, _ = t.rpartition("\n\n【驱动重发")
        assert prompt, "retry prompt %s has no re-prompt note" % name
        return prompt
    assert t.startswith("Codex 提示词"), "prompt %s has no driver header" % name
    body = t.split("\n\n", 1)[1]
    prompt, _, _ = body.rpartition("\n\n【驱动注记")
    return prompt


def _prompt_chars(name):
    return len(_prompt_text(name))


def _toolcall_count(name):
    """Tool calls in one real run-92 toolcalls record (the header
    states the count: 'Codex 工具调用（…，共 N 次）')."""
    t = (_FIX / ("v79_toolcalls-%s.txt" % name)).read_text(encoding="utf-8")
    m = re.search(r"共 (\d+) 次", t)
    assert m, "toolcalls %s has no count header" % name
    return int(m.group(1))


# ----------------------------------------------------------------------
# Evidence: the fixtures really are run 92's materials, and the
# measured facts the fix rests on reproduce from them alone.
# ----------------------------------------------------------------------

def test_fixtures_are_the_real_run92_materials():
    assert _md5(_FIX / "v79_app_pristine.js") == _PRISTINE_MD5
    assert _md5(_FIX / "v79_app_landed_r92.js") == _LANDED_MD5
    assert _md5(_FIX / "v79_r92_test_file.py") == _TEST_MD5
    assert _md5(_FIX / "v79_r92_design.md") == _DESIGN_MD5
    assert _md5(_FIX / "v79_r92_pytest_last_run.log") == _PYTEST_LOG_MD5
    assert _md5(_FIX / "v79_r92_oneos_patch.txt") == _PATCH_MD5
    assert _md5(_FIX / "v79_ref_investigation.md") == (
        "0149aa327825fffd2aad0e7afef774a0")
    assert _md5(_FIX / "v79_ref_index_shell.md") == (
        "be376cc871ec8411e92b93c7810ca70b")
    assert _md5(_FIX / "v79_r92_t1_doc.md") == (
        "55376e7723423ba4fdf00b789e38c4ed")


def test_r92_pytest_log_is_five_file_not_found_failures():
    log = (_FIX / "v79_r92_pytest_last_run.log").read_text(encoding="utf-8")
    assert "5 failed, 400 passed in 17.64s" in log
    # Each of the 5 failures prints the error twice: the
    # "E   FileNotFoundError:" line and the pathlib traceback line.
    assert log.count(
        "FileNotFoundError: [Errno 2] No such file or directory: "
        "'/root/one-os/deploys/96/static/app.js'") == 10
    assert "test_live_page_app_js" in log
    # Nothing else failed: every failure is that one missing path.
    assert log.count("FileNotFoundError") == 10


def test_r92_test_resolves_static_via_parents_1():
    src = (_FIX / "v79_r92_test_file.py").read_text(encoding="utf-8")
    assert "parents[1] / 'static' / 'app.js'" in src
    # The test file sits at src/tests/; parents[1] is src/ in place.
    here = _FIX / "v79_r92_test_file.py"
    assert here.resolve().parent.name == "fixtures"
    in_place = Path("/root/one-os/deploys/96/task-836/src/tests"
                    ) / _TEST_NAME
    assert in_place.resolve().parents[1].name == "src"


def test_r92_prompts_and_toolcalls_have_the_measured_shapes():
    for turn, prompt_tok, _compl, n_calls in _R92_CALLS:
        assert _toolcall_count(_RECORD_FILE[turn]) == n_calls, turn
        assert _prompt_text(_PROMPT_FILE[turn]), turn
    # The three rounds' prompts are near-identical in size (the
    # driver re-sends the same instruction); the r1 retry is the same
    # prompt with the no-landing note appended.
    sizes = {_PROMPT_FILE[turn]: _prompt_chars(_PROMPT_FILE[turn])
             for turn, _, _, _ in _R92_CALLS}
    assert max(sizes.values()) - min(sizes.values()) < 3000, sizes
    # The stripped re-send prompt equals the original prompt (the
    # re-prompt note sits outside the stripped region).
    assert _prompt_chars("r1-retry1") == _prompt_chars("r1")
    assert _prompt_chars("r3-retry1") == _prompt_chars("r3")


def test_prompt_tokens_grow_one_full_prompt_per_tool_round_trip():
    """OLS on the 5 real calls: prompt_tokens = a + b x n_calls,
    b ~= one prompt (mean per-trip increment 1.03 tokens/char)."""
    xs = [c[3] for c in _R92_CALLS]
    ys = [c[1] for c in _R92_CALLS]
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum(
        (x - mx) ** 2 for x in xs)
    a = my - b * mx
    for (name, y, _c, x) in _R92_CALLS:
        assert abs((a + b * x) - y) <= 700, (name, a + b * x, y)
    # The slope is one prompt long: compare against the real prompt
    # char lengths (the 3-call turn's prompt is ~24.3k chars).
    assert 24000 < b < 28000, b
    assert 22000 < a < 26000, a


def test_r1_first_call_reserve_was_too_small_to_cover_its_settle():
    # Audit trail: r1 turn 1 reserved 66,638, settled 102,973 --
    # a NEGATIVE refund of -36,335. The reserve did not cover the
    # call it was made for.
    assert _R92_RESERVES["r1t1"] < 102973
    assert _R92_RESERVES["r1t1"] == 66638


def test_four_timer_spellings_and_the_canonical_ruling():
    """Instruction + (a2) say spaced; the model wrote compact; the
    driver feedback quoted compact; the test asserts compact. The
    ruling (RC4): spaced is canonical -- it is the only form in the
    instruction, the contract the model receives."""
    spaced = "setInterval(load, 30000)"
    compact = "setInterval(load,30000)"
    assert spaced in _prompt_text("r1")
    assert compact not in _prompt_text("r1")
    assert (_FIX / "v79_app_landed_r92.js").read_text(
        encoding="utf-8").count(compact) == 1
    assert (_FIX / "v79_app_landed_r92.js").read_text(
        encoding="utf-8").count(spaced) == 0
    test_src = (_FIX / "v79_r92_test_file.py").read_text(encoding="utf-8")
    assert test_src.count(compact) == 2  # lines 24 and 57
    assert test_src.count(spaced) == 0
    assert _prompt_text("r2").count(compact) == 2  # quoted as 真实源码
    assert _prompt_text("r3").count(compact) == 1


def test_escalation_constant_is_128_chars_not_157():
    """The v78 report said 157; the probe measured 128 (content
    identical). Any assertion on the escalation text uses 128."""
    text = getattr(dispatch, "_CODEX_ZERO_CHANGE_ESCALATION", None)
    assert text is not None, "no _CODEX_ZERO_CHANGE_ESCALATION in dispatch"
    assert len(text) == 128, len(text)


def test_r3_first_turn_claimed_a_landing_with_zero_tool_calls():
    """The transcript of r3 turn 1 claims DESIGN.md is done; its
    toolcalls record has 0 calls, and the file was not on disk
    before the re-send (the re-send landed it). The disk check --
    not the transcript -- is the arbiter (item 5: no code change)."""
    assert _toolcall_count("r3-retry1") == 0
    tr = (_FIX / "v79_transcript-r3-retry1.txt").read_text(encoding="utf-8")
    assert "DESIGN.md" in tr
    assert "已落盘" in tr  # claimed landed; DESIGN.md was written
    # 16 seconds later by the re-send (server mtime 02:30:19).
    assert _toolcall_count("r3") == 2
    r3_calls = (_FIX / "v79_toolcalls-r3.txt").read_text(encoding="utf-8")
    assert "cat > DESIGN.md" in r3_calls  # the re-send landed it
    # The only oneos.patch is the r1 app.js patch, not DESIGN.md.
    patch = (_FIX / "v79_r92_oneos_patch.txt").read_text(encoding="utf-8")
    assert "src/static/app.js" in patch
    assert "DESIGN.md" not in patch
    # The transcript claims the file is done; a model claim is not
    # evidence -- only the disk is. (The lock below pins that the
    # no-landing decision is "reprompt" on exactly this evidence.)


# ----------------------------------------------------------------------
# Helpers: a synthetic repo + workdir (mirrors the v78 style).
# ----------------------------------------------------------------------

def _repo_and_workdir(tmp_path):
    """Synthetic repo: src/ holds the pristine app.js and an empty
    src/tests/; workdir holds the landed app.js + the real TC1-TC5
    test file + the real DESIGN.md, exactly as run 92's task-836
    workdir held them."""
    repo = tmp_path / "repo"
    (repo / "src" / "static").mkdir(parents=True)
    (repo / "src" / "tests").mkdir(parents=True)
    (repo / "src" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "static" / "app.js").write_text(
        (_FIX / "v79_app_pristine.js").read_text(encoding="utf-8"),
        encoding="utf-8")
    work = tmp_path / "work"
    (work / "src" / "static").mkdir(parents=True)
    (work / "src" / "tests").mkdir(parents=True)
    (work / "src" / "static" / "app.js").write_text(
        (_FIX / "v79_app_landed_r92.js").read_text(encoding="utf-8"),
        encoding="utf-8")
    (work / "src" / "tests" / _TEST_NAME).write_text(
        (_FIX / "v79_r92_test_file.py").read_text(encoding="utf-8"),
        encoding="utf-8")
    (work / "DESIGN.md").write_text(
        (_FIX / "v79_r92_design.md").read_text(encoding="utf-8"),
        encoding="utf-8")
    return repo, work


def _r1t1_workdir(tmp):
    """Rebuild run 92 r1 turn 1's workdir exactly as it stood at the
    reserve (before the first API call, 02:28:34-02:29:04 UTC): the
    pristine app.js, the patch helper at the workdir ROOT (copied by
    the driver at round start), the ref/ files, t1-doc.md, and BOTH
    prompt files the driver saves before the call (the round file
    task-836-codex-prompt-r1.txt and the current copy
    task-836-codex-prompt.txt -- the workdir-context counter counts
    every file under the workdir, prompt files included). oneos.patch
    is NOT here: the model writes it with its first tool call, after
    the reserve. Verified: this reconstruction's context tokens are
    ~43.8k and the old-formula hold reconstructs to ~66.6k against
    the audit's 66,638 (the ~50-token gap is two small files the
    minimal reconstruction omits)."""
    w = Path(tmp) / "wd"
    (w / "src" / "static").mkdir(parents=True)
    (w / "src" / "tests").mkdir(parents=True)
    (w / "ref").mkdir(parents=True)
    (w / "src" / "__init__.py").write_text("", encoding="utf-8")
    (w / "src" / "static" / "app.js").write_text(
        (_FIX / "v79_app_pristine.js").read_text(encoding="utf-8"),
        encoding="utf-8")
    (w / "oneos_patch.py").write_text(
        (Path(__file__).resolve().parent.parent / "oneos_patch.py"
         ).read_text(encoding="utf-8"),
        encoding="utf-8")
    (w / "ref" / "LIVE-PAGE-INVESTIGATION-20261205.md").write_bytes(
        (_FIX / "v79_ref_investigation.md").read_bytes())
    (w / "ref" / "LIVE-PAGE-INDEX-SHELL-20261205.md").write_bytes(
        (_FIX / "v79_ref_index_shell.md").read_bytes())
    (w / "t1-doc.md").write_bytes(
        (_FIX / "v79_r92_t1_doc.md").read_bytes())
    _prompt_file = (_FIX / "v79_prompt-r1.txt").read_bytes()
    (w / "task-836-codex-prompt-r1.txt").write_bytes(_prompt_file)
    (w / "task-836-codex-prompt.txt").write_bytes(_prompt_file)
    return w


# ----------------------------------------------------------------------
# RC1: the harness must stage a test at its original relative path.
# NOTE on the call shape: _stage_pytest_overlay(workdir, tmp,
# repo_root, tests) -- `tests` is the explicit list of test files
# from _workdir_test_files(workdir); `tmp` is the overlay dir the
# caller creates (in production, _run_pytest_overlay_detail creates
# it under deploys/<project>/, which is exactly why the relocated
# test resolved parents[1] to deploys/96/).
# ----------------------------------------------------------------------

def _stage(work, repo, tmp_path, test_paths):
    """Stage `test_paths` (Paths under work) into a fresh overlay dir
    and return the overlay dir."""
    staged = tmp_path / "overlay"
    staged.mkdir()
    _stage_overlay(str(work), staged, str(repo), test_paths)
    return staged


def test_overlay_keeps_src_test_at_its_original_relative_path(tmp_path):
    """A test under workdir/src/ is staged at tmp/src/tests/... --
    not flat at tmp/ -- so parents[1] means the same thing under
    the harness as in place."""
    _require_stage()
    _repo, work = _repo_and_workdir(tmp_path)
    staged = _stage(work, _repo, tmp_path,
                    [work / "src" / "tests" / _TEST_NAME])
    assert (staged / "src" / "tests" / _TEST_NAME).exists()
    assert not (staged / _TEST_NAME).exists()
    assert (staged / "src" / "static" / "app.js").read_text(
        encoding="utf-8").count("setInterval(load,30000)") == 1
    # The staged test resolves its target exactly as it does in
    # place: staged/src/static/app.js.
    resolved = (staged / "src" / "tests" / _TEST_NAME).resolve().parents[1]
    assert resolved == (staged / "src").resolve()
    assert (resolved / "static" / "app.js").exists()


def test_overlay_run92_tests_pass_5_of_5_under_harness(tmp_path):
    """DECISIVE REPLAY (RC1): run 92's own TC1-TC5 test file, staged
    by the real overlay function against a synthetic repo (the real
    repo's src/tests/ would re-collect this test file itself -- the
    v78 lesson -- so the replay uses the pristine app.js repo), then
    run by the real _run_pytest_full. In place this module passes
    5/5; under the v78 harness it failed 5/5 FileNotFoundError."""
    _require_stage()
    _require_pytest_full()
    _repo, work = _repo_and_workdir(tmp_path)
    staged = _stage(work, _repo, tmp_path,
                    [work / "src" / "tests" / _TEST_NAME])
    note, out, rc = _run_pytest_full(staged)
    assert rc == 0, "pytest rc=%d\nnote=%s\n%s" % (rc, note, out[-3000:])
    assert "5 passed" in out, out[-3000:]


def test_overlay_src_tests_test_can_still_import_tmp_root_module(tmp_path):
    """A test under src/tests/ that imports a workdir-root module
    still works: the module is staged flat at tmp/ (top-level
    import), the test at tmp/src/tests/ -- exactly one copy of the
    test, and the import resolves via cwd-on-sys.path."""
    _require_stage()
    _require_pytest_full()
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "__init__.py").write_text("", encoding="utf-8")
    work = tmp_path / "work"
    (work / "src" / "tests").mkdir(parents=True)
    (work / "rule_audit_check.py").write_text(
        "def load_rules(path):\n    return {'a': 1}\n", encoding="utf-8")
    (work / "src" / "tests" / "test_rule_audit_check.py").write_text(
        "from rule_audit_check import load_rules\n\n"
        "def test_loads():\n"
        "    assert load_rules('x') == {'a': 1}\n", encoding="utf-8")
    staged = _stage(work, repo, tmp_path,
                    [work / "src" / "tests" / "test_rule_audit_check.py"])
    assert (staged / "src" / "tests" / "test_rule_audit_check.py").exists()
    assert (staged / "rule_audit_check.py").exists()
    assert not (staged / "test_rule_audit_check.py").exists()
    note, out, rc = _run_pytest_full(staged)
    assert rc == 0, "pytest rc=%d\nnote=%s\n%s" % (rc, note, out[-2000:])
    assert "1 passed" in out, out[-2000:]


def test_overlay_workdir_root_test_stays_flat(tmp_path):
    """V58/V60/V62 behaviour unchanged: a test at the workdir root
    still stages flat at tmp/."""
    _require_stage()
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "__init__.py").write_text("", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    (work / "test_pkg.py").write_text(
        "def test_pkg():\n    assert True\n", encoding="utf-8")
    staged = _stage(work, repo, tmp_path, [work / "test_pkg.py"])
    assert (staged / "test_pkg.py").exists()
    assert not (staged / "src" / "test_pkg.py").exists()


def test_overlay_gate_name_skip_still_wins_over_relative_path(tmp_path):
    """The V58 gate-name skip is kept: a test whose basename matches
    a repo gate test is skipped (not overwritten into the gate's
    slot), even though it lives under workdir/src/."""
    _require_stage()
    repo = tmp_path / "repo"
    (repo / "src" / "tests").mkdir(parents=True)
    (repo / "src" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "tests" / "test_v70_driver_fixes.py").write_text(
        "# repo gate\n", encoding="utf-8")
    work = tmp_path / "work"
    (work / "src" / "tests").mkdir(parents=True)
    (work / "src" / "tests" / "test_v70_driver_fixes.py").write_text(
        "# workdir copy -- must not overwrite the gate\n",
        encoding="utf-8")
    staged = _stage(work, repo, tmp_path,
                    [work / "src" / "tests" / "test_v70_driver_fixes.py"])
    assert (staged / "src" / "tests" / "test_v70_driver_fixes.py"
            ).read_text(encoding="utf-8") == "# repo gate\n"


def test_overlay_test_exists_in_exactly_one_place(tmp_path):
    """No duplicate staging: a src/tests/ test must not appear both
    at tmp/src/tests/ and at tmp/ (a duplicate would make pytest
    fail with 'import file mismatch')."""
    _require_stage()
    _repo, work = _repo_and_workdir(tmp_path)
    staged = _stage(work, _repo, tmp_path,
                    [work / "src" / "tests" / _TEST_NAME])
    found = list(staged.rglob(_TEST_NAME))
    assert len(found) == 1, found
    assert found[0] == staged / "src" / "tests" / _TEST_NAME


# ----------------------------------------------------------------------
# RC3: the reserve must cover a multi-call round.
# ----------------------------------------------------------------------

def test_reserve_old_formula_reproduces_the_r1t1_shortfall(tmp_path):
    """The v78 reserve (fused prompt estimate + 8,192 output +
    workdir context, no round-trip term) reconstructs to 66,588 for
    r1 turn 1 -- the audit's 66,638 within 50 tokens (two small
    files the minimal reconstruction omits) -- and it is far below
    the 102,973 the turn actually settled. This is the evidence the
    old formula under-reserves multi-call rounds."""
    import src.gateway as gateway

    prompt = _prompt_text("r1")
    with tempfile.TemporaryDirectory() as tmp:
        w = _r1t1_workdir(tmp)
        ctx = codex_client._codex_workdir_context_tokens(str(w))
        assert 43000 < ctx < 45000, ctx  # r1 workdir: ~43.8k
        fused_est = int(0.6 * len(prompt)) + 1
        hold = fused_est + codex_client.CODEX_OUTPUT_ALLOWANCE + ctx
        assert abs(hold - _R92_RESERVES["r1t1"]) <= 100, hold
        assert hold < 102973, "old hold %d would have covered" % hold


def test_reserve_new_formula_covers_r1t1_settle(tmp_path):
    """With the round-trip term (3 expected extra trips x 1.05
    tokens/char x prompt length) the hold for r1 turn 1 is 143,274
    -- it covers the 102,973 settle, where the old 66,588 did not.
    v96: 2 -> 3 trips (run 100 resume-8's 6-call turn settled
    274,636 against the 2-trip estimate 246,042 -- 11% low)."""
    assert _round_trip_allowance is not None, (
        "codex_client._codex_round_trip_allowance missing")
    assert _expected_hold is not None, (
        "codex_client._codex_expected_hold_tokens missing")
    prompt = _prompt_text("r1")
    assert _round_trip_allowance(prompt) == 3 * int(1.05 * len(prompt))
    with tempfile.TemporaryDirectory() as tmp:
        w = _r1t1_workdir(tmp)
        hold = _expected_hold(prompt, str(w))
        assert 142500 < hold < 144000, hold
        assert hold >= 102973


def test_run_with_budget_reserve_carries_round_trip_term(
        monkeypatch, tmp_path):
    """run_with_budget's reserve `allowed` is output allowance +
    workdir context + the round-trip term (fake fused: the reserve
    call is recorded, no real budget is touched)."""
    import src.gateway as gateway

    class _FakeEnforce:
        def __init__(self):
            self.reserve_calls = []

        def budget_reserve(self, messages, allowed, key=None):
            self.reserve_calls.append((messages, allowed, key))
            return "res-test-1", 1000, allowed

        def budget_settle(self, reservation_id, state, actual=None,
                          evidence=None):
            return {"ok": True}

    class _FakeFused:
        def __init__(self):
            self.r4enforce = _FakeEnforce()

    fake = _FakeFused()
    monkeypatch.setattr(gateway, "_precheck", lambda pid: None)
    monkeypatch.setattr(gateway, "_load_fused", lambda: fake)
    monkeypatch.setenv("ONE_CALLS_FILE", str(tmp_path / "calls.jsonl"))
    monkeypatch.setattr(
        codex_client, "run",
        lambda prompt, workdir, sandbox="workspace-write", timeout=None: (
            {"usage": {"input_tokens": 10, "output_tokens": 5},
             "finish_reason": "stop"}))
    assert _round_trip_allowance is not None
    prompt = _prompt_text("r1")
    with tempfile.TemporaryDirectory() as tmp:
        w = _r1t1_workdir(tmp)
        ctx = codex_client._codex_workdir_context_tokens(str(w))
        codex_client.run_with_budget(96, prompt, str(w))
    assert len(fake.r4enforce.reserve_calls) == 1
    _msgs, allowed, _key = fake.r4enforce.reserve_calls[0]
    expected = (codex_client.CODEX_OUTPUT_ALLOWANCE + ctx
                + _round_trip_allowance(prompt))
    assert allowed == expected, "allowed %d != %d" % (allowed, expected)


def test_expected_settle_matches_measured_calls():
    """The pre-call settle estimator: single-pass (0 extra trips)
    lands near the real 0-call turn (23,930); the full estimate
    (3 extra trips) is 110,798 -- it covers the real 2-call turns
    (75,765 / 75,970) and the 3-call turn (100,202); a 6-call turn
    (run 100 resume-8: 274,636) still exceeds it -- an expectation,
    not a maximum; the overrun detector is the backstop. v96: 2 -> 3
    trips (the 2-trip estimate was 11% low on the resume-8 spike)."""
    assert _expected_settle is not None, (
        "codex_client._codex_expected_settle_tokens missing")
    single = _expected_settle(_prompt_text("r3"), extra_trips=0)
    assert 23000 < single < 35000, single
    full = _expected_settle(_prompt_text("r3-retry1"))
    assert 105000 < full < 115000, full
    assert _expected_settle(_prompt_text("r1")) > single


# ----------------------------------------------------------------------
# RC2: the run cap must constrain re-sends; an overrun is an
# independent terminal state.
# ----------------------------------------------------------------------

def test_next_call_decision_run92_r3():
    """On run 92's real r3 numbers: the first call is allowed
    (single-pass expected ~33,843 < 40,478 remaining), the re-send
    is REFUSED (max of last settle 24,197 and the multi-call
    expected ~85,461 > 16,281 remaining). The re-send is exactly
    what pushed run 92 to 360,998."""
    assert _next_call_allowed is not None, (
        "dispatch._codex_next_call_allowed missing")
    remaining_before = _R92_CAP - _R92_SPENT_BEFORE_R3  # 40,478
    allowed, expected = _next_call_allowed(
        remaining_before, _prompt_text("r3"), None)
    assert allowed is True, expected
    assert 30000 < expected < 40000, expected
    remaining_after_first = remaining_before - 24197  # r3t1 settled
    allowed2, expected2 = _next_call_allowed(
        remaining_after_first, _prompt_text("r3-retry1"), 24197)
    assert allowed2 is False, (expected2, remaining_after_first)
    assert expected2 >= 24197


def test_next_call_decision_run92_r1_resend_allowed():
    """The r1 re-send (which landed the PATCH) must NOT be refused
    by the same rule: remaining 168,673, expected = max(last settle
    102,973, multi-call estimate ~110,277) = 110,277 < 168,673.
    v96: 3 trips, so the multi-call estimate now exceeds the last
    settle and governs the decision (it still allows the re-send)."""
    assert _next_call_allowed is not None
    remaining = _R92_CAP - 131327  # after r1 turn 1 settled 102,973
    # (131,327 = r1t1 settle 102,973 + the 28,354 already spent on T1)
    allowed, expected = _next_call_allowed(
        remaining, _prompt_text("r1-retry1"), 102973)
    assert allowed is True, expected
    assert expected == 110277, expected


def test_next_call_decision_round_start_uses_single_pass_only():
    """A round must not be refused on the PREVIOUS round's settle:
    r2 started with 117,998 remaining -- less than r1's 153,648
    settle -- but r2 actually cost 77,520 and fit. The
    round-start gate uses the single-pass estimate only."""
    assert _next_call_allowed is not None
    remaining = 117998
    allowed, expected = _next_call_allowed(
        remaining, _prompt_text("r2"), None)
    assert allowed is True, expected


def test_run_budget_exceeded_error_shape():
    """The refusal error carries the spent amount and the change
    snapshot, like _NoToolCallError, so the attempt loop can log
    it and finish as stopped_budget."""
    assert _RunBudgetExceededError is not None, (
        "dispatch._RunBudgetExceededError missing")
    assert _CodexPostCheckError is not None
    assert issubclass(_RunBudgetExceededError, _CodexPostCheckError)
    err = _RunBudgetExceededError(
        "预算不足", used=259522, changed=["a"])
    assert err.used == 259522
    assert err.changed == ["a"]
    assert "预算" in str(err)


def test_budget_stop_reason_distinguishes_overrun():
    """The overrun detector names the state: spent > cap is
    '超上限' (run 92's 360,998 / 300,000); spent == cap is plain
    exhaustion. An overrun must not be reported as a normal
    budget stop."""
    reason = getattr(dispatch, "_run_budget_stop_reason", None)
    assert reason is not None, "dispatch._run_budget_stop_reason missing"
    over = reason(360998, 300000)
    assert "超上限" in over and "360998" in over
    exact = reason(300000, 300000)
    assert "已用完" in exact
    assert "超上限" not in exact
    under = reason(259522, 300000)
    assert under is None


# ----------------------------------------------------------------------
# RC4: the spaced timer literal is canonical; the driver enforces it
# where it previously blessed the compact form (the test-round
# feedback that quotes the landed line as "真实源码").
# ----------------------------------------------------------------------

def test_checklist_feedback_states_canonical_timer(tmp_path):
    """The r2 feedback quotes the landed compact line as the
    assertion source; the fix appends the canonical spaced literal
    and permits normalising that one space in the test round -- so
    the test asserts spaced, and a spacing mismatch surfaces as a
    named impl_failure, never a silent criterion fail."""
    _require_feedback()
    _repo, work = _repo_and_workdir(tmp_path)
    fb = _test_source_feedback(
        work, [_TARGET], _repo, ["src/tests/ 无新测试文件"])
    assert fb, "expected feedback for a test-round failure"
    assert "setInterval(load,30000)" in fb  # the quoted landed line
    assert "setInterval(load, 30000)" in fb  # the canonical form
    assert "仅此一处空白改动" in fb
    assert len(fb) <= 8000


def test_checklist_feedback_no_timer_note_when_already_spaced(tmp_path):
    """When the landed line already uses the spaced literal, no
    normalisation note is added (the note fires on the compact
    form only)."""
    _require_feedback()
    repo = tmp_path / "repo"
    (repo / "src" / "static").mkdir(parents=True)
    (repo / "src" / "static" / "app.js").write_text(
        "load();\n", encoding="utf-8")
    work = tmp_path / "work"
    (work / "src" / "static").mkdir(parents=True)
    (work / "src" / "static" / "app.js").write_text(
        "load();\nsetInterval(load, 30000);\n", encoding="utf-8")
    fb = _test_source_feedback(
        work, [_TARGET], repo, ["src/tests/ 无新测试文件"])
    assert "setInterval(load, 30000)" in fb
    assert "仅此一处空白改动" not in fb
    assert "setInterval(load,30000)" not in fb


def test_checklist_feedback_timer_note_respects_total_cap(tmp_path):
    """The note is reserved from the 8,000-char cap up front: even
    with a maximal quoted section the feedback never exceeds the
    cap the v76 contract promises."""
    _require_feedback()
    _repo, work = _repo_and_workdir(tmp_path)
    fb = _test_source_feedback(
        work, [_TARGET], _repo, ["src/tests/ 无新测试文件"])
    assert len(fb) <= 8000


# ----------------------------------------------------------------------
# RC5 (item 6): DESIGN.md must carry the target's diff line count.
# ----------------------------------------------------------------------

def _checklist_work(tmp_path):
    """A workdir where every checklist item passes except possibly
    the DESIGN.md diff count: landed target, real test file, a
    pytest log, and the real run-92 DESIGN.md."""
    repo, work = _repo_and_workdir(tmp_path)
    (work / "pytest-last-run.log").write_text(
        "5 passed", encoding="utf-8")
    return repo, work


def test_checklist_rejects_run92_design_without_diff_count(tmp_path):
    """Run 92's real DESIGN.md lists only '本轮新增文件：DESIGN.md
    （非空）' -- no diff line count for the +2/-1 app.js change.
    The checklist must name the exact measured token so the redo
    round can satisfy it deterministically."""
    _require_checklist()
    repo, work = _checklist_work(tmp_path)
    missing = _delivery_checklist(work, [_TARGET], [_TARGET], repo)
    assert missing, "expected the diff-count item"
    joined = " ".join(missing)
    assert "DESIGN.md" in joined
    assert "+2/-1" in joined, joined


def test_checklist_accepts_design_diff_count(tmp_path):
    """Both accepted forms pass: '+N/-M 行' as _code_change_summary
    prints it, and the Chinese '新增 N 行，删除 M 行' form."""
    _require_checklist()
    repo, work = _checklist_work(tmp_path)
    (work / "DESIGN.md").write_text(
        "src/static/app.js +2/-1 行\n", encoding="utf-8")
    assert _delivery_checklist(work, [_TARGET], [_TARGET], repo) == []
    (work / "DESIGN.md").write_text(
        "src/static/app.js 新增 2 行，删除 1 行\n", encoding="utf-8")
    assert _delivery_checklist(work, [_TARGET], [_TARGET], repo) == []


def test_design_diff_count_forms():
    """The helper accepts both forms and the exact pair only --
    a wrong count is not a pass, and the run-92 DESIGN.md text
    (no count at all) is not a pass."""
    assert _design_diff_ok is not None, (
        "dispatch._design_diff_count_ok missing")
    assert _design_diff_ok("diff：+2/-1", 2, 1)
    assert _design_diff_ok("src/static/app.js +2/-1 行", 2, 1)
    assert _design_diff_ok("src/static/app.js 新增 2 行，删除 1 行", 2, 1)
    assert _design_diff_ok("x +1/-0 行", 1, 0)
    assert not _design_diff_ok("src/static/app.js +1/-1 行", 2, 1)
    assert not _design_diff_ok("本轮新增文件：DESIGN.md（非空）", 2, 1)


def test_checklist_skips_design_diff_count_when_no_design_or_new_file(
        tmp_path):
    """No double-report: when DESIGN.md is missing the checklist
    reports only 'DESIGN.md 缺失' (the diff-count item is not
    added on top); and for a new-file task (changed == []) the
    diff-count requirement does not apply at all."""
    _require_checklist()
    repo, work = _checklist_work(tmp_path)
    (work / "DESIGN.md").unlink()
    missing = _delivery_checklist(work, [_TARGET], [_TARGET], repo)
    assert missing == ["DESIGN.md 缺失"], missing
    # New-file task: a new implementation file, no changed targets.
    (work / "DESIGN.md").write_text("# design\n", encoding="utf-8")
    (work / "src" / "newmod.py").write_text("x = 1\n", encoding="utf-8")
    missing2 = _delivery_checklist(work, [_TARGET], [], repo,
                                   new_files=["src/newmod.py"])
    assert not any("diff" in str(m) for m in missing2), missing2


# ----------------------------------------------------------------------
# Item 5 (no code change): the disk check stays the arbiter for a
# plan-only turn falsely claiming a landing.
# ----------------------------------------------------------------------

def test_nolanding_decision_still_reprompts_zero_call_false_claim():
    """Run 92 r3 turn 1: zero tool calls, transcript claims DESIGN.md
    '已落盘'. The decision must be 'reprompt' -- the disk check
    (not the transcript) decides whether anything landed, and the
    re-send is what landed DESIGN.md. Locked, no new mechanism."""
    assert _nolanding_decision is not None, (
        "dispatch._codex_nolanding_decision missing")
    body = (_FIX / "v79_transcript-r3-retry1.txt").read_text(
        encoding="utf-8").split("\n\n", 1)[1]
    assert "已落盘" in body
    assert _nolanding_decision([], body, 0, []) == "reprompt"
    assert _nolanding_decision([], body, 2, []) == "fail"
    assert _nolanding_decision(
        [], "我无法完成这个任务", 0, []) == "refuse"
    assert _nolanding_decision([], body, 0, [_TARGET]) == "act"


# ----------------------------------------------------------------------
# RC2 end to end: the re-send past the run cap is refused before
# any second model call, on run 92's real r3 numbers.
# ----------------------------------------------------------------------

_CTX = ("用户指令：给1号改一个功能：把 ONE-OS 首页改成活的页面。"
        "目标文件 src/static/app.js。")


class _DummyLock:
    def release(self):
        pass


def _fake_db(tmp_path):
    """A minimal real sqlite DB (projects/tasks/project_budgets/
    dispatch_runs) for codex_execute's reads -- the v78 shape."""
    db_path = Path(tmp_path) / "fake-one.db"
    c = sqlite3.connect(str(db_path))
    c.executescript(
        "CREATE TABLE projects(id INTEGER PRIMARY KEY, name TEXT, goal TEXT);"
        "CREATE TABLE tasks(id INTEGER PRIMARY KEY, project_id INTEGER, dept TEXT,"
        " title TEXT, status TEXT, result TEXT, attempts INTEGER,"
        " assignee TEXT);"
        "CREATE TABLE project_budgets(project_id INTEGER PRIMARY KEY,"
        " budget_total INTEGER);"
        "CREATE TABLE dispatch_runs(id INTEGER PRIMARY KEY, project_id INTEGER,"
        " instruction TEXT, template TEXT, status TEXT, budget_tokens INTEGER,"
        " used_tokens INTEGER, auto_deploy INTEGER, deliver_url TEXT, error TEXT,"
        " created TEXT, finished TEXT);")
    c.execute("INSERT INTO projects VALUES (93, 't', 'g')")
    c.execute("INSERT INTO tasks VALUES (809, 93, 'tech', '技术方案与实现',"
              " 'running', '', 0, '架构主管')")
    c.commit()
    c.close()

    @contextmanager
    def _db():
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    return _db


def _r3t1_out():
    """The real run-92 r3 turn 1: zero tool calls, transcript falsely
    claims DESIGN.md landed, settles 24,197, lands nothing."""
    body = (_FIX / "v79_transcript-r3-retry1.txt").read_text(
        encoding="utf-8").split("\n\n", 1)[1]
    return ({"text": body,
             "usage": {"input_tokens": 23930, "output_tokens": 267},
             "tool_calls": [], "finish_reason": "stop",
             "elapsed_s": 5.1, "exit_code": 0}, 24197)


def test_codex_execute_refuses_resend_past_run_cap(tmp_path, monkeypatch):
    """DECISIVE (RC2) on run 92's real r3 numbers: budget 300,000,
    spent 259,522; the first call is the real zero-call turn
    (settles 24,197, lands nothing); the re-send must be REFUSED
    before any second model call -- exactly one run_with_budget
    call, and _RunBudgetExceededError with used == 24,197. On the
    v78 driver the second call ran and settled 77,279, pushing the
    run to 360,998 -- 60,998 over its cap."""
    assert _RunBudgetExceededError is not None, (
        "dispatch._RunBudgetExceededError missing")
    calls = []

    def _fake_run(pid, prompt, workdir, sandbox="workspace-write",
                  timeout=None):
        calls.append(prompt)
        return _r3t1_out()

    monkeypatch.setattr(dispatch, "db", _fake_db(tmp_path))
    monkeypatch.setattr(dispatch.deploy, "DEPLOY_ROOT",
                        str(tmp_path / "deploys"))
    monkeypatch.setattr(dispatch.gateway, "acquire_lock", lambda s: True)
    monkeypatch.setattr(dispatch.gateway, "LOCK", _DummyLock())
    monkeypatch.setattr(dispatch.codex_client, "run_with_budget", _fake_run)
    monkeypatch.setenv("ONE_CALLS_FILE", str(tmp_path / "calls.jsonl"))
    with pytest.raises(_RunBudgetExceededError) as exc:
        dispatch.codex_execute(93, 809, _CTX, 300000, 259522,
                               template="功能上线", attempt=3)
    assert len(calls) == 1, "the re-send must not run: %d calls" % len(calls)
    assert exc.value.used == 24197
