"""V73 per-round-pristine-workdir fix (run 85 root cause).

Pure-function tests + temp dirs + local bash only, no network, no
model calls, zero tokens. Root cause, proven from the run-85 workdir
(/root/one-os/deploys/89/task-773/) and the v72 driver source:

v72 item 5 changed the attempt loop's preserve flag from
(attempt > 1) to (attempt > 1 and bool(_prev_changed)), intending
only to make the preserve NOTE truthful. But the same boolean also
gated _stage_code_targets(preserve=...) inside codex_execute, and
_prev_changed was assigned ONLY on the success return path — every
failure path in codex_execute raises before the `return ...,
changed_files` line (presence / test defect / checklist — the exact
run-85 r1/r3 path). The exception classes carried only used/detail,
never changed. So after ANY failed round _prev_changed stayed [],
the next round re-staged pristine, and the note never appeared
either. Run 85: r1 PATCH OK (872014cc) -> checklist raise -> r2
re-staged pristine (831b446b) -> r2 re-did round 1 -> r3 same; no
round ever wrote tests or DESIGN.md.

The fix (3 parts):
1. staging: preserve_targets=(attempt > 1) again (v71 behaviour) —
   _stage_code_targets decides by hash comparison, so it is safe
   regardless of what the previous round did.
2. note: a separate preserve_note flag, keyed on the previous
   round's actual change; the exception classes now carry .changed
   (measured before any post-check can raise) and the attempt loop
   reads it off the raised exception.
3. _codex_changed_files excludes the driver-written -codex-toolcalls
   records (v71 added the records without excluding them: every
   round's changed list contained two record files even when the
   model changed nothing — which would have made part 2's signal
   lie, and inflated "交付 N 个文件" by 2 on every round).
Fixtures are the real run-85 materials: the pristine app.js
(831b446b), the landed app.js (ef9be0a0), the r3 PATCH OK patch
(3,446 B) and the three rounds' toolcalls records.
"""
import hashlib
import shutil
import tempfile
from pathlib import Path

from src import dispatch
from src.dispatch import (
    _assemble_codex_prompt,
    _codex_changed_files,
    _CodexPostCheckError,
    _delivery_checklist,
    _file_hashes,
    _ImplementationMissingError,
    _stage_code_targets,
    _TestFileDefectError,
    CODE_KIND_CODE,
)

try:
    from src import oneos_patch
except ImportError:
    oneos_patch = None

_FIX = Path(__file__).resolve().parent
_PRISTINE_MD5 = "831b446b6eadb733cceb50c4e2916be0"
_LANDED_MD5 = "ef9be0a00b96e1c2e58d6847527fe219"
_TARGET = "src/static/app.js"


def _md5(p):
    return hashlib.md5(Path(p).read_bytes()).hexdigest()


def _require_helper():
    assert oneos_patch is not None, "src/oneos_patch.py missing (v71 item 1 not present)"


def _repo_and_workdir(tmp, app_js_md5=_PRISTINE_MD5):
    """Fake repo root (pristine src/static/app.js) + empty workdir."""
    repo = Path(tmp) / "repo"
    (repo / "src" / "static").mkdir(parents=True)
    src = "v73_app_pristine.js" if app_js_md5 == _PRISTINE_MD5 else "v73_app_landed.js"
    shutil.copyfile(_FIX / src, repo / "src" / "static" / "app.js")
    assert _md5(repo / "src" / "static" / "app.js") == app_js_md5
    wd = Path(tmp) / "workdir"
    wd.mkdir()
    return repo, wd


def _ctx():
    return ("用户指令：给1号加一个功能：测试组装。\n\n"
            "任务 1（T1，需求与验收标准）：T1 文档的全部内容是以下五个代码块。\n"
            "块一为代码围栏内的签名行。\n\n"
            "任务 2（T2，技术方案与实现）：实现该功能。目标文件 src/static/app.js。\n")


# ---- part 3: toolcalls records are not Codex deliverables --------------

def test_toolcalls_files_not_counted_as_changed():
    # Run 85 r2's shape: the model changed NOTHING, the driver wrote
    # its toolcalls records. The changed list must be empty — on v72
    # it returns both record files, so a zero-change round looked
    # "changed" (and "交付 N 个文件" was inflated by 2 every round).
    before = {_TARGET: _PRISTINE_MD5}
    after = dict(before)
    after["task-773-codex-toolcalls-r2.txt"] = "aaaa"
    after["task-773-codex-toolcalls.txt"] = "bbbb"
    assert _codex_changed_files(before, after) == []


def test_changed_files_still_counts_target_change():
    # Regression guard: a real target change is still counted, and
    # the toolcalls files that accompany it are not.
    before = {_TARGET: _PRISTINE_MD5}
    after = {_TARGET: _LANDED_MD5,
             "task-773-codex-toolcalls-r1.txt": "aaaa",
             "task-773-codex-toolcalls.txt": "bbbb"}
    assert _codex_changed_files(before, after) == [_TARGET]


def test_transcript_still_excluded():
    # The transcript exclusion (V47) is untouched by the v73 change.
    before = {_TARGET: _PRISTINE_MD5}
    after = dict(before)
    after["task-773-codex-transcript-r2.txt"] = "cccc"
    assert _codex_changed_files(before, after) == []


# ---- part 2: the exception carries the round's changed list -------------

def test_post_check_errors_carry_changed():
    # Every post-check failure type carries .changed; the default is
    # [] so old call sites keep working.
    e1 = _CodexPostCheckError("交付清单缺项", used=93818,
                             changed=[_TARGET])
    assert e1.changed == [_TARGET]
    assert e1.used == 93818
    assert _CodexPostCheckError("x").changed == []
    e2 = _ImplementationMissingError("m", "d", 44175, [_TARGET])
    assert e2.changed == [_TARGET]
    assert e2.detail == "d"
    assert _ImplementationMissingError("m").changed == []
    e3 = _TestFileDefectError("m", "d", 100, [_TARGET])
    assert e3.changed == [_TARGET]
    assert _TestFileDefectError("m").changed == []


def test_transcript_confirmation_error_carries_changed():
    # It has no __init__ of its own — it inherits the base one, so
    # changed= must work there too.
    from src.dispatch import _TranscriptConfirmationError
    e = _TranscriptConfirmationError("m", 50, [_TARGET])
    assert e.changed == [_TARGET]
    assert e.used == 50


def test_prev_changed_read_off_exception():
    # The loop's except-clause read: a failed round's .changed is the
    # next round's _prev_changed; a pre-call failure (no .changed)
    # reads as [].
    assert list(getattr(
        _CodexPostCheckError("x", 1, [_TARGET]), "changed", None) or []) == [_TARGET]
    assert list(getattr(RuntimeError("boom"), "changed", None) or []) == []


# ---- part 2: the note follows its own flag, not the staging flag -------

def test_preserve_note_follows_note_flag_not_staging_flag(tmp_path):
    # Staging on, note off: the note must NOT appear (a redo after a
    # zero-change round). Staging on, note on: it appears. The
    # preserve_note=None default keeps the old behaviour (note
    # follows preserve_targets) so direct probe calls are unaffected.
    keep, bd_keep = _assemble_codex_prompt(
        "前端主管", "技术方案与实现", _ctx(), str(tmp_path), CODE_KIND_CODE,
        ["src/dispatch.py"], model_id="google/gemini-4-argon",
        preserve_targets=True, preserve_note=True)
    assert "保留了上次的改动" in keep
    assert bd_keep["preserve_note_chars"] == 65
    silent, bd_silent = _assemble_codex_prompt(
        "前端主管", "技术方案与实现", _ctx(), str(tmp_path), CODE_KIND_CODE,
        ["src/dispatch.py"], model_id="google/gemini-4-argon",
        preserve_targets=True, preserve_note=False)
    assert "保留了上次的改动" not in silent
    assert bd_silent["preserve_note_chars"] == 0
    legacy, _ = _assemble_codex_prompt(
        "前端主管", "技术方案与实现", _ctx(), str(tmp_path), CODE_KIND_CODE,
        ["src/dispatch.py"], model_id="google/gemini-4-argon",
        preserve_targets=True)
    assert "保留了上次的改动" in legacy
    noted, _ = _assemble_codex_prompt(
        "前端主管", "技术方案与实现", _ctx(), str(tmp_path), CODE_KIND_CODE,
        ["src/dispatch.py"], model_id="google/gemini-4-argon",
        preserve_targets=False, preserve_note=True)
    assert "保留了上次的改动" in noted


# ---- part 1: staging keeps a changed file on redo -----------------------

def test_stage_preserve_keeps_changed_target():
    # The mechanism the loop relies on: preserve=True keeps a target
    # that differs from the repo original (a previous round's change).
    with tempfile.TemporaryDirectory() as tmp:
        repo, wd = _repo_and_workdir(tmp)
        _stage_code_targets(str(repo), str(wd), [_TARGET], preserve=False)
        assert _md5(wd / _TARGET) == _PRISTINE_MD5
        (wd / _TARGET).write_bytes(
            (_FIX / "v73_app_landed.js").read_bytes())
        assert _md5(wd / _TARGET) == _LANDED_MD5
        _stage_code_targets(str(repo), str(wd), [_TARGET], preserve=True)
        assert _md5(wd / _TARGET) == _LANDED_MD5


def test_stage_no_preserve_overwrites_changed_target():
    # The wipe, isolated: preserve=False overwrites a changed target
    # with the pristine copy — exactly what run 85 r2 did to r1's
    # landed mechanism (872014cc -> 831b446b).
    with tempfile.TemporaryDirectory() as tmp:
        repo, wd = _repo_and_workdir(tmp)
        _stage_code_targets(str(repo), str(wd), [_TARGET], preserve=False)
        (wd / _TARGET).write_bytes(
            (_FIX / "v73_app_landed.js").read_bytes())
        assert _md5(wd / _TARGET) == _LANDED_MD5
        _stage_code_targets(str(repo), str(wd), [_TARGET], preserve=False)
        assert _md5(wd / _TARGET) == _PRISTINE_MD5


def test_stage_preserve_recopy_identical_is_noop():
    # A redo after a zero-change round: the target is identical to
    # the repo, so preserve=True re-copies it (same bytes) — the
    # v72 worry ("nothing to preserve") is a no-op, not a wipe.
    with tempfile.TemporaryDirectory() as tmp:
        repo, wd = _repo_and_workdir(tmp)
        _stage_code_targets(str(repo), str(wd), [_TARGET], preserve=False)
        _stage_code_targets(str(repo), str(wd), [_TARGET], preserve=True)
        assert _md5(wd / _TARGET) == _PRISTINE_MD5


# ---- decisive: the run-85 replay ----------------------------------------

def test_run85_replay_round1_change_survives_round2_staging():
    # The exact run-85 r1 sequence, replayed with the real functions
    # and the real fixtures (no model call): stage pristine, apply
    # the real r3 PATCH OK patch (3,446 B) through the real helper,
    # measure the round delta (with the driver's own toolcalls
    # records already on disk, as in the real codex_execute), run the
    # real delivery checklist (it must fail exactly as run 85 r1
    # did), raise the real checklist exception carrying the delta,
    # read it back the way the loop's except clause does, and stage
    # round 2 with the loop's NEW flag. The landed mechanism must
    # still be on disk afterwards.
    _require_helper()
    with tempfile.TemporaryDirectory() as tmp:
        repo, wd = _repo_and_workdir(tmp)
        # Round 1: attempt 1 stages pristine.
        _stage_code_targets(str(repo), str(wd), [_TARGET], preserve=False)
        before = _file_hashes(str(wd))
        assert _md5(wd / _TARGET) == _PRISTINE_MD5
        # The model lands the mechanism (real run-85 r3 patch).
        patch = (_FIX / "v73_r3_patch_ok.txt").read_text(encoding="utf-8")
        out = oneos_patch.apply_patch_text(patch, wd)
        assert len(out) == 1
        relpath, added, removed, md5 = out[0]
        assert relpath == _TARGET
        assert (added, removed) == (2, 2)
        assert md5 == _LANDED_MD5
        assert _md5(wd / _TARGET) == _LANDED_MD5
        # The driver's own records are already on disk at measurement
        # time, as in the real codex_execute (real run-85 records).
        shutil.copyfile(_FIX / "v73_toolcalls_r1.txt",
                        wd / "task-773-codex-toolcalls-r1.txt")
        shutil.copyfile(_FIX / "v73_toolcalls_r1.txt",
                        wd / "task-773-codex-toolcalls.txt")
        delta = _codex_changed_files(before, _file_hashes(str(wd)))
        assert delta == [_TARGET]
        # The real checklist fails exactly as run 85 r1 did (no tests,
        # no pytest log, no DESIGN.md) — the target md5 item passes.
        missing = _delivery_checklist(str(wd), [_TARGET], delta, str(repo))
        assert missing == ["src/tests/ 无新测试文件",
                           "pytest 日志缺失", "DESIGN.md 缺失"]
        # The raise carries the delta; the loop reads it back.
        try:
            raise _CodexPostCheckError(
                "交付清单缺项（磁盘实测，不提交）：%s" % "；".join(missing),
                93818, delta)
        except _CodexPostCheckError as e:
            prev_changed = list(getattr(e, "changed", None) or [])
        assert prev_changed == [_TARGET]
        # Round 2 with the loop's NEW staging flag (attempt > 1):
        # the landed mechanism must still be on disk.
        _stage_code_targets(str(repo), str(wd), [_TARGET], preserve=True)
        assert _md5(wd / _TARGET) == _LANDED_MD5
        # Round 2's prompt carries the preserve note (prev round did
        # change a file), so the model is told to continue, not redo.
        prompt, _ = _assemble_codex_prompt(
            "前端主管", "技术方案与实现", _ctx(), str(wd), CODE_KIND_CODE,
            [_TARGET], model_id="google/gemini-4-argon",
            preserve_targets=True, preserve_note=bool(prev_changed))
        assert "保留了上次的改动" in prompt


def test_run85_replay_v72_flag_wipes_the_change():
    # The control: the loop's OLD flag value for attempt 2,
    # (2 > 1 and bool([])) == False, re-stages pristine and wipes
    # the landed mechanism — the run-85 failure, reproduced on disk.
    # This test passes on both versions (it pins the mechanism, not
    # the fix); the fix is that the loop no longer computes False.
    with tempfile.TemporaryDirectory() as tmp:
        repo, wd = _repo_and_workdir(tmp)
        _stage_code_targets(str(repo), str(wd), [_TARGET], preserve=False)
        (wd / _TARGET).write_bytes(
            (_FIX / "v73_app_landed.js").read_bytes())
        assert _md5(wd / _TARGET) == _LANDED_MD5
        old_flag = (2 > 1 and bool([]))
        assert old_flag is False
        _stage_code_targets(str(repo), str(wd), [_TARGET], preserve=old_flag)
        assert _md5(wd / _TARGET) == _PRISTINE_MD5


# ---- loop wiring (v70 precedent: source assertion) -----------------------

def test_loop_passes_split_preserve_flags():
    # The wiring unit tests cannot reach (the loop lives inside
    # _run_dispatch_inner): the loop must pass staging=(attempt > 1)
    # and note=bool(_prev_changed) separately, and must read the
    # failed round's .changed off the exception. The old single flag
    # must be gone.
    src = Path(dispatch.__file__).read_text(encoding="utf-8")
    assert "preserve_targets=(attempt > 1)," in src
    assert "preserve_note=bool(_prev_changed)," in src
    assert "_prev_changed = list(getattr(e, \"changed\", None) or [])" in src
    assert "preserve_targets=(attempt > 1 and bool(_prev_changed))" not in src
    # The raise sites carry the round's changed list (6 sites, 7 since
    # V77: the _NoToolCallError raise in codex_execute carries it too).
    assert src.count(", _round_changed)") == 7
    assert ("_round_changed = _codex_changed_files(before, "
            "_file_hashes(workdir))" in src)


# ---- fixture characterization: the TC1 nuance ---------------------------

def test_landed_file_first_render_position():
    # The real run-85 r3 landed file, measured: the first render()
    # sits after the /stats/costs fetch and BEFORE the project-detail
    # fetch — earlier than the instruction's TC1 test spec assumes
    # ("first render after the detail fetch"), but the file renders
    # again after detail=d, so T1's TC1 table ("dashboard appears,
    # overview + detail visible") is satisfied and the dashboard
    # appears earlier, not later. A literal "first render after
    # detail" test would fail this behaviorally-correct file; the
    # test-writing round must judge against the T1 TC1 table, not
    # the instruction's prose. This test pins the behaviour so the
    # next round does not "fix" it away.
    line14 = (_FIX / "v73_app_landed.js").read_text(
        encoding="utf-8").split("\n")[13]
    assert line14.find("overview=o;") == 109
    assert line14.find("render()") == 200
    assert line14.find("/projects/'+p") == 399
    assert line14.find("detail=d") == 447
    assert line14.find("render()", line14.find("detail=d")) > 447
    assert line14.count("render()") == 23
    assert line14.count("if(ticket!==sequence)return") == 25
