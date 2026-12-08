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







# ---- part 2: the exception carries the round's changed list -------------







# ---- part 2: the note follows its own flag, not the staging flag -------



# ---- part 1: staging keeps a changed file on redo -----------------------







# ---- decisive: the run-85 replay ----------------------------------------





# ---- loop wiring (v70 precedent: source assertion) -----------------------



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
