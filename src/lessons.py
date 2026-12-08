"""Lessons from engine jobs (2026-12-07).

Every failed verification/review round is recorded under a normalized
failure SIGNATURE (what kind of problem, not the exact text). Two uses:

1. Feed-forward: new jobs get the most frequent past failure kinds in
   their Codex prompt ("past jobs failed on X; avoid it"), so the system
   stops repeating mistakes other jobs already made.
2. "The same problem must not fail twice": inside one job, when a
   signature that already failed comes back, the engine changes method
   (higher reasoning effort + an explicit instruction to take a different
   approach) instead of retrying the same way.

This replaces the old N4 three-strikes gate, which counted every failed
run under one generic title ("派单轮次 failed"), and so could neither tell
problems apart nor stop a specific one from repeating.
"""
import re

from .db import db

SCHEMA = """CREATE TABLE IF NOT EXISTS engine_lessons(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  signature TEXT NOT NULL,
  stage TEXT NOT NULL,
  example TEXT NOT NULL,
  run_id INTEGER,
  created TEXT DEFAULT CURRENT_TIMESTAMP)"""

# Program-check problems start with a fixed phrase (see engine.verify);
# map each to a stable signature and a piece of advice for future jobs.
PROGRAM_KINDS = [
    ("没有任何文件改动", "no-change", "必须真正修改文件，不能只给计划或说明。"),
    ("没有修改 src/", "no-src-change", "直接修改当前目录的源码，不要另建副本或把改动放到别的目录。"),
    ("改动了受保护文件", "locked-file", "不要碰预算、密钥、急停、权限、发布门相关文件。"),
    ("触及安全锁", "lock-rule", "不要改预算上限常量、密钥读取、急停与发布门相关代码。"),
    ("语法错误", "syntax", "改完 Python 文件后先确认能导入（python -c 'import ...'）。"),
    ("改了代码", "no-tests", "改了代码就要在 src/tests/ 下补测试。"),
    ("全量测试出现新的失败", "regression", "改动会影响其他功能：改完后运行受影响模块的测试，不只跑新增测试。"),
    ("测试未通过", "tests-fail", "交付前确认测试全部通过。"),
    ("测试运行异常", "tests-crash", "确认测试能被收集运行（导入路径、文件名 test_*.py）。"),
    ("程序项目没有 pytest 测试", "no-tests-project", "程序项目要写 pytest 测试。"),
    ("引用的本地文件不存在", "missing-asset", "网页引用的每个本地文件都要真实存在。"),
    ("这些具体例子没有写成测试用例", "missing-examples", "需求里的每个具体例子都要原样写成测试用例。"),
]


JOBS_SCHEMA = """CREATE TABLE IF NOT EXISTS engine_jobs(
  run_id INTEGER PRIMARY KEY, target TEXT, size TEXT, status TEXT,
  rounds INTEGER, tokens INTEGER, models TEXT,
  finished TEXT DEFAULT CURRENT_TIMESTAMP)"""


def _ensure(c):
    c.execute(SCHEMA)
    c.execute(JOBS_SCHEMA)


BUGS_SCHEMA = """CREATE TABLE IF NOT EXISTS engine_bugs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, signature TEXT,
  at TEXT DEFAULT CURRENT_TIMESTAMP)"""


def record_bug(run_id, signature):
    """An unexpected exception inside ONE-OS's own code during a run."""
    with db() as c:
        c.execute(BUGS_SCHEMA)
        c.execute("INSERT INTO engine_bugs(run_id,signature) VALUES (?,?)", (run_id, signature))


def bugs_since(ts):
    """(distinct failing runs, signatures) recorded at or after ts ('YYYY-MM-DD HH:MM:SS' UTC)."""
    with db() as c:
        c.execute(BUGS_SCHEMA)
        rows = c.execute("SELECT run_id, signature FROM engine_bugs WHERE at >= ?", (ts,)).fetchall()
    return len({r["run_id"] for r in rows}), sorted({r["signature"] for r in rows})


def record_job(run_id, target, size, status, rounds, tokens, models):
    with db() as c:
        _ensure(c)
        c.execute("INSERT OR REPLACE INTO engine_jobs(run_id,target,size,status,rounds,tokens,models) "
                  "VALUES (?,?,?,?,?,?,?)", (run_id, target, size, status, rounds, tokens, ",".join(models)))


def estimate(target, size):
    """(median tokens, n) of finished jobs of the same target and size;
    (None, 0) without history."""
    with db() as c:
        _ensure(c)
        vals = sorted(r[0] for r in c.execute(
            "SELECT tokens FROM engine_jobs WHERE status='done' AND target=? AND size=?", (target, size)))
    if not vals:
        return None, 0
    return vals[len(vals) // 2], len(vals)


def signature(stage, problem):
    p = (problem or "").strip()
    if stage == "verify":
        for prefix, sig, _ in PROGRAM_KINDS:
            if p.startswith(prefix):
                return sig
        return "verify-other"
    # review problems are free text: keep a coarse, number/path-free key
    t = re.sub(r"[\w./-]+\.(py|js|html|css|json|md)(:\d+)?", "<file>", p)
    t = re.sub(r"\d+", "#", t)
    t = re.sub(r"\s+", "", t)
    return "review:" + t[:24]


def record(run_id, stage, problems):
    """Store one failed round. Returns the list of signatures."""
    sigs = []
    with db() as c:
        _ensure(c)
        for p in problems or []:
            s = signature(stage, p)
            sigs.append(s)
            c.execute("INSERT INTO engine_lessons(signature,stage,example,run_id) VALUES (?,?,?,?)",
                      (s, stage, str(p)[:1000], run_id))
    return sigs


def advice_block(limit=5, exclude_run=None):
    """Most frequent past program-check failure kinds, as prompt text.
    Empty string when there is no history."""
    with db() as c:
        _ensure(c)
        rows = c.execute(
            "SELECT signature, COUNT(DISTINCT run_id) n FROM engine_lessons "
            "WHERE stage='verify' AND (? IS NULL OR run_id != ?) "
            "GROUP BY signature ORDER BY n DESC LIMIT ?", (exclude_run, exclude_run, limit)).fetchall()
    advice = {sig: text for _, sig, text in PROGRAM_KINDS}
    lines = ["- %s（以往 %d 个任务在这一点上没通过）" % (advice[r["signature"]], r["n"])
             for r in rows if r["signature"] in advice]
    if not lines:
        return ""
    return "以往任务的经验（这些是之前没通过验收的常见原因，请避免）：\n" + "\n".join(lines)


def repeated(previous_sigs, current_sigs):
    """Signatures that failed in an earlier round of the same job and are
    failing again now."""
    return sorted(set(previous_sigs or []) & set(current_sigs or []))
