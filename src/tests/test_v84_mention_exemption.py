"""V84 mention exemption + redo desensitization (run 100 root cause,
real files only).

run 100 (project 104, task 907) FAILED 212,994/300,000: the citation
gate is a literal regex — it cannot tell a path CITED as evidence
from the same string MENTIONED to deny it. In r2/r3 the model had
already fixed its evidence citations (both snapshot files cited
separately, md5 correct) and only mentioned the rejected compound
path to say it does not exist / must not be cited; the redo prompt
fed the rejected string back verbatim, so the more carefully the
model answered the rejection, the more hits it collected — a
self-referential loop. The fix has three parts, all in dispatch.py:

  (1) Mention exemption (main fix): a fabricated path is exempt when
      EVERY line mentioning it carries a denial word and no
      evidence-assertion word; assertion wins a tie; a bare mention
      with no denial word stays fabricated. Control: the real run-100
      r1/r2/r3 docs pass, the real run-99 r2 doc still fails.
  (2) Redo desensitization: failure reasons are sanitized before
      they enter the next attempt's prompt — compound-path tokens
      are replaced with a pointer, real paths stay named. Acceptance:
      the sanitized redo text contains zero occurrences of the
      rejected string (checked via the entry extracted at runtime
      from the gate itself, never written out in this file).
  (3) Reviewer grep requirement: the reviewer role instruction now
      requires pasting real grep output; the reviewer gate stays OFF
      — no new gate logic.

Fixtures are the real run-100 r1/r2/r3 and run-99 r2 analyst docs
(md5-verified against production deploys/104/task-907/ and
deploys/103/task-898/). No mock data is used for the regression;
synthetic cases use a DIFFERENT compound path, so this file never
writes out the rejected string itself.
"""

import hashlib
import inspect
import re
from pathlib import Path

import pytest

from src import dispatch

_FIX = Path(__file__).resolve().parent / "fixtures"

_FIXTURE_MD5 = {
    "run100-r1-analyst.txt": "7c6a6001a4bbf07752fccfd6f5ec4934",
    "run100-r2-analyst.txt": "0cfacd2e66c06cad913806b9145e0831",
    "run100-r3-analyst.txt": "5779fc93da6f0e87dcfcf51fdca69ece",
    "run99-r2-analyst.txt": "5f4b4280bcf8b0724c9f91e889927813",
}

# The real run-100 ref/ set: /root/one-os/deploys/104/task-907/ref/
# (24 files, as listed on production).
_RUN100_REF_FILES = [
    "LESSON-RECORDS-DRY-RUN.md",
    "LIVE-PAGE-PROOF-RUN98-20261205.md",
    "OBS-RUN99-20261205.md",
    "PROBE-A-V81-RESULT-20261205.md",
    "ROUTE-10-V83-DEPLOY-REPORT-20261205.md",
    "RUN95-AUDIT.txt",
    "RUN95-T1-R3-ANALYST.txt",
    "RUN95-T1-R3-REVIEWER.txt",
    "RUN96-AUDIT.txt",
    "RUN96-T1-R2-ANALYST.txt",
    "RUN96-T1-R2-REPAIRED.txt",
    "RUN96-T1-R3-ANALYST.txt",
    "RUN96-T1-R3-REVIEWER.txt",
    "RUN97-AUDIT.txt",
    "RUN97-T1-R3-ANALYST.txt",
    "RUN98-T1-R2-ANALYST.txt",
    "RUN98-T1-R3-ANALYST.txt",
    "RUN99-T1-R2-ANALYST.txt",
    "RUN99-T1-R2-REVIEWER.txt",
    "V82-CITATION-REGEX-20261205.md",
    "V83-TIMEOUT-CITATION-20261205.md",
    "platform-snapshot.json",
    "platform-snapshot.txt",
    "repro_t1_regex.py",
]

# The real run-99 ref/ set: /root/one-os/deploys/103/task-898/ref/
# (19 files, as listed on production).
_RUN99_REF_FILES = [
    "LESSON-RECORDS-DRY-RUN.md",
    "LIVE-PAGE-PROOF-RUN98-20261205.md",
    "PROBE-A-V81-RESULT-20261205.md",
    "RUN95-AUDIT.txt",
    "RUN95-T1-R3-ANALYST.txt",
    "RUN95-T1-R3-REVIEWER.txt",
    "RUN96-AUDIT.txt",
    "RUN96-T1-R2-ANALYST.txt",
    "RUN96-T1-R2-REPAIRED.txt",
    "RUN96-T1-R3-ANALYST.txt",
    "RUN96-T1-R3-REVIEWER.txt",
    "RUN97-AUDIT.txt",
    "RUN97-T1-R3-ANALYST.txt",
    "RUN98-T1-R2-ANALYST.txt",
    "RUN98-T1-R3-ANALYST.txt",
    "V82-CITATION-REGEX-20261205.md",
    "platform-snapshot.json",
    "platform-snapshot.txt",
    "repro_t1_regex.py",
]

# Synthetic compound paths for the unit matrix — deliberately
# DIFFERENT stems from the real rejected string, so this file never
# writes it out. The gate logic is generic over the compound shape.
_SYN_A = "ref/alpha-report.md/json"
_SYN_B = "ref/beta-report.md/json"


def _fixture(name):
    p = _FIX / name
    assert p.exists(), "fixture 缺失：%s" % name
    return p.read_text(encoding="utf-8")


def _fixture_md5(name):
    return hashlib.md5((_FIX / name).read_bytes()).hexdigest()


def _make_ref_tree(root, names):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    for n in names:
        (root / n).write_text("x", encoding="utf-8")
    return root




_SHAPE_RE = re.compile(r"[A-Za-z0-9_.-]+\.[A-Za-z]{2,5}/[A-Za-z]{2,5}")


def _compound_shape_lines(text):
    """Same shape without the `ref/` prefix requirement — catches
    bare occurrences too (r3:165 has no `ref/` prefix, so the gate
    never sees it; r1:95 is the generic example in the grep-method
    line, not a citation)."""
    return [i for i, ln in enumerate((text or "").splitlines(), 1)
            if _SHAPE_RE.search(ln)]


# --- 0. fixtures are the real production files ---


def test_fixtures_are_real_production_files():
    for name, md5 in _FIXTURE_MD5.items():
        assert _fixture_md5(name) == md5, name




# --- 1. mention exemption on the real files (the control test) ---












# --- 2. exemption unit matrix (synthetic compound paths) ---


def _syn_ref(tmp_path):
    return _make_ref_tree(tmp_path / "ref", [
        "alpha-report.md", "alpha-report.json",
        "beta-report.md", "beta-report.json",
    ])






















# --- 3. redo desensitization ---














# --- 4. reviewer grep requirement (acceptance only, gate stays OFF) ---






# --- 5. regression guards: nothing else moved ---






