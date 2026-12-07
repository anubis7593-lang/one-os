"""ONE-OS E01-E08 evolution engines.

Read-first, program-verified. No paid model calls anywhere in this
module: every engine works from the local database, the cost ledger
(calls.jsonl) and the source tree itself.

Safety rules (by design, not by prompt):
- Engines never bypass identity recusal (conflict.check_eligibility),
  budget caps (project_budgets / the global budget file) or the
  approval flow (review.py). E07 REUSES review/conflict/deploy; it
  does not build a second acceptance system.
- Read-only analysis (E01/E03/E04/E06 runs, E02 failure listing,
  E07 acceptance, E08 version listing) is always available.
- Anything that mutates production-adjacent state (E02 fix,
  E05 sandbox execution, E08 version recording) requires the
  engine's switch to be ON (evolution_settings.enabled) and is
  recorded in an engine-owned table with evidence.
- E02 only ever applies fixes from an explicit whitelist
  (currently: release a stale project occupancy row). Everything
  else is suggest-only.
- E05 runs code in an isolated workdir with a shallow AST guard
  (no network/process modules) and a 60s timeout. There is no
  Docker on this server, so the guard is documented as shallow:
  the sandbox is directory + DB isolation, not OS isolation.
- Text produced by a model is always labelled
  "模型文本草稿（未验证）" by the caller; this module produces
  no model text at all.

Self-repair channel (user order 2026-12-05; 1号 fixes problems
anywhere, no inside/outside distinction):
- SEE: platform_snapshot (read-only: SELECTs + file reads only, no
  writes anywhere in the function) renders the live platform state
  (runs, tasks, budget, driver version, known defects) for staging
  into a self-repair run's ref/; detect_orphaned_tasks lists the
  pending/ready tasks E02 never showed (their run already ended).
- PROPOSE: the run picks ONE item from the snapshot and fixes it as
  candidate code + tests, same shape as the autonomous instruction.
- VERIFY: check_repair_locks compares a candidate build against the
  service base and refuses it when it touches a locked target
  (budget caps, keys, permission table, emergency stop, deploy
  authorization, auto-deploy); run_regression_gate runs the check
  before any test, so the lock is enforced by code, not by review
  convention. Changing a lock itself is a user-authorized change
  (neither 柒 nor 1号 may change a lock on its own authority),
  never a candidate change.
- The six locks stay locked even though the execution-code lock is
  open for repair: budget, keys, core permissions, top control
  (deploy authorization), emergency stop, independent release gate.
- Item 6 pipeline (2026-12-05): the snapshot names every platform
  module (PLATFORM_MODULES: src/*.py, fused/*, frontend app.js, rules
  table), and the gate lock-checks the whole build tree including
  fused/ -- a repair candidate may touch any module, the six locks
  still apply to all of them.

Route 08 (autonomous-evolution foundation, wired into the real
dispatch / review / deploy chain, not nominal):
- E08 versions now carry a file-md5 manifest + a verified flag and are
  auto-recorded on every successful deploy run (deploy.py hooks both
  success paths); last_good_version() is the rollback target and only
  ever returns a verified version.
- E05 sandbox also runs the permanent regression gate (real changed
  files + the shipped gate suite, in an isolated workdir) and the
  differential diagnosis (same reproduction on old vs new file sets).
- Fault records: real failures are auto-recorded into iteration_records
  with a 3-strike counter (record_failure / should_stop). Since the
  item-5 follow-up the strike key is (category, title) -- version no
  longer resets it -- and the dispatch gate (create_dispatch via
  check_dispatch_allowed) consults should_stop before starting a new
  dispatch; the same helper is the resume gate (Area 2 resume_dispatch
  must call it before flipping a run back to running).
- Rule versions: enforced rules are snapshotted on insert and can be
  rolled back by appending the old text (the API is append-only).
- post_deploy_check() only DECIDES the post-deploy branch (rollback /
  fix_forward / investigate_data / ok); executing a rollback is route 09.
"""
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

from . import conflict
from . import gateway
from . import review
from .db import DB, rows

ENGINES = {
    "E01": {"name": "规则审计", "desc": "程序扫描规则/岗位/流程定义，检出死锁、冲突、空规则、重复规则；只读，绝不改规则。"},
    "E02": {"name": "自主纠错", "desc": "检测失败任务/轮次/部署并诊断原因；低风险可逆修复可应用（留记录、可回滚），高风险只建议。"},
    "E03": {"name": "流程优化", "desc": "统计任务耗时、驳回率、升级率，按部门/模板汇总，只给建议不改模板。"},
    "E04": {"name": "模型能力评估", "desc": "从工作记录给模型/岗位算能力分，写入能力记录表供招聘筛选；无记录的一律标待考试验证。"},
    "E05": {"name": "自主代码研发", "desc": "沙箱实验区（隔离工作目录），可写代码、跑测试、出报告，绝不碰生产代码和生产库。路线 08：沙箱也跑永久回归门禁（真实改动文件 + 随代码发货的门禁套件）与新旧版本差分诊断。"},
    "E06": {"name": "成本优化", "desc": "按项目/模型/岗位统计 token 花费与预算告警线，只建议不自动换模型。"},
    "E07": {"name": "独立验收", "desc": "交付物验收（程序检查 + 冲突回避 + 证据核对），复用 review/conflict/deploy；通不过就如实写通不过。路线 08：post_deploy_check 只判定部署后分支（回滚/向前修/查数据），不执行回滚。"},
    "E08": {"name": "版本升级", "desc": "版本号管理、变更记录、回滚点，与部署中心打通；每次升级留完整记录。路线 08：版本带文件 md5 清单 + 已验证标记，部署成功自动记版；回滚目标只认已验证版。"},
}

# E02: the ONLY fix kinds the engine may apply by itself. Anything
# else is suggest-only, no matter how confident the diagnosis looks.
E02_FIX_WHITELIST = {"release_stale_assignment"}

# E05: modules a sandbox snippet may not import. Shallow AST guard
# only (see module docstring); the workdir/timeout are the real fence.
# NOTE (item 5, 2026-12-05): `os` is deliberately NOT banned (test
# code legitimately uses os.path / os.environ), so the sandbox env
# must not carry production paths -- see _sandbox_env(). There is NO
# OS-level isolation (no Docker on this host): the sandbox runs as
# the service user, so it is suitable ONLY for operator-trusted code
# submitted through the authenticated API -- never as an
# arbitrary-code execution service. The banned-name list below closes
# the trivial one-line dynamic-access bypass (getattr(os, 'sys'+'tem')
# ran a shell command as the service user in the item-5 probe); it
# does NOT make AST filtering a security boundary (dunder traversal
# etc. remain possible) -- the residual stands.
E05_BANNED_MODULES = {
    "subprocess", "socket", "urllib", "requests", "http", "ftplib",
    "smtplib", "paramiko", "ctypes", "multiprocessing",
}
E05_BANNED_ATTRS = {"system", "popen", "exec", "eval", "__import__", "compile"}
# Builtins whose only use in a snippet is dynamic access /
# introspection. Banning them by name closes getattr-based guard
# bypasses; ordinary test code (asserts, pytest) does not need them.
# NOTE: the shipped regression-gate suite is NOT run through
# _ast_guard (it runs pytest directly in _run_gate_pytest), so its
# own getattr use is unaffected.
E05_BANNED_NAMES = {"eval", "exec", "__import__", "compile",
                    "getattr", "setattr", "delattr",
                    "globals", "locals", "vars"}
E05_TIMEOUT_S = 60
E05_CODE_MAX = 20000
E05_OUTPUT_MAX = 4000

# Route 08: the regression gate runs the shipped gate suite against real
# changed files in an isolated workdir. It is small and deterministic,
# so it gets its own (longer) timeout; E05 arbitrary snippets stay at 60s.
GATE_TIMEOUT_S = 180
GATE_MAX_FILES = 200

# Route 08: anti-loop strike limit. The same failure (same category +
# title) failing 3 times means stop and change approach. Item 5
# follow-up (2026-12-05): version was DROPPED from the key -- it used
# to be (version, category, title) and every deploy reset the count
# (v78 probe: runs 79/80/81/82/91 hook titles all strikes 0, each
# recorded under its then-version). version/version_no are still
# stamped on INSERT (first-seen release, informational only).
FAILURE_STRIKE_LIMIT = 3

# Route 08: the 9 fixed iteration_records section keys (same set as
# iteration_seed). record_failure() fills them; never invent new keys.
ITERATION_SECTION_KEYS = ("问题", "解决", "解决方案", "测试方法", "测试遇到的问题",
                          "解决方法", "最后结果", "上线后问题", "上线后最后结果")

# Route 08: the permanent regression gate registry. Each entry names a
# shipped gate test file (under src/tests/) and the modules it covers;
# the deploy gate only runs the suites whose covered modules intersect
# the deployed files. The full development suites stay in the workspace
# as evidence; the gate file header documents the mapping.
REGRESSION_SUITE = (
    {"file": "test_regression_gate.py",
     "covers": ("review", "deploy", "maf", "dispatch")},
)

# E08: version strings look like v19, 2.0, v2.0.1 -- and, since route 08,
# deploy-run versions (20261201-002414, the deploy_runs.version format).
VERSION_RE = re.compile(r"^(v?\d+(\.\d+)*|\d{8}-\d{6})$")

# E01: generic two-character Chinese words that prove nothing about
# enforcement (they appear in almost every rule). A rule whose only
# code hits are from this list does not count as enforced.
E01_STOPWORDS = {
    "项目", "任务", "规则", "系统", "数据", "用户", "工作", "管理", "需要",
    "必须", "应当", "可以", "进行", "通过", "以及", "或者", "如果", "不要",
    "所有", "每个", "一个", "这个", "那个", "他们", "我们", "自己", "之间",
    "时间", "内容", "结果", "问题", "情况", "方式", "过程", "目标", "要求",
    "标准", "记录", "完成", "执行", "使用", "提供", "支持", "包括", "根据",
    "其他", "相关", "重要", "主要", "首先", "然后", "同时", "但是", "并且",
}


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _src_dir():
    return Path(__file__).resolve().parent


def _current_release():
    """(version, version_no) of the running code, read from
    src/static/index.html (app.js?v=N) -- the same source main.py's
    _iteration_version() uses. Raises ValueError when unreadable;
    callers that must never break (deploy/dispatch hooks) catch it."""
    try:
        m = re.search(r"app\.js\?v=(\d+)",
                      (_src_dir() / "static" / "index.html").read_text(encoding="utf-8"))
        if m:
            return "v%s" % m.group(1), int(m.group(1))
    except Exception:
        pass
    raise ValueError("读不到当前发布版本（src/static/index.html 无 app.js?v=N）")


def _read_src_file(name):
    try:
        return (_src_dir() / name).read_text(encoding="utf-8")
    except Exception:
        return ""


def _grep_src(pattern, exclude=(), include_js=False):
    """[(file, lineno, line)] for a case-insensitive substring/regex
    search over the src/*.py files (plus static/*.js when asked).
    `exclude` skips files by name -- used by the A3 check so the
    audit engine's own description of the banned term is not counted
    as an enforcement point. Evidence for E01 checks."""
    rx = re.compile(pattern, re.IGNORECASE)
    hits = []
    files = sorted(_src_dir().glob("*.py"))
    if include_js:
        files += sorted((_src_dir() / "static").glob("*.js"))
    for p in files:
        if p.name in exclude:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except Exception:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if rx.search(line):
                hits.append((p.name, i, line.strip()[:160]))
    return hits


def _calls_path():
    """Same resolution as main.calls_path: ONE_CALLS_FILE wins, else
    the fused dir's calls.jsonl. Read-only."""
    p = os.getenv("ONE_CALLS_FILE")
    if p:
        return Path(p)
    return Path(gateway._FUSED_DIR) / "calls.jsonl"


def _read_ledger():
    """Cost-ledger rows (calls.jsonl), bad lines skipped. Never raises."""
    out = []
    try:
        for ln in _calls_path().read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                e = json.loads(ln)
            except Exception:
                continue
            if isinstance(e, dict):
                out.append(e)
    except Exception:
        pass
    return out


def _ledger_totals(entries):
    total = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}
    by_model, by_project, by_day = {}, {}, {}
    unknown_project = 0
    for e in entries:
        pt = e.get("prompt_tokens") if type(e.get("prompt_tokens")) is int else 0
        ct = e.get("completion_tokens") if type(e.get("completion_tokens")) is int else 0
        total["calls"] += 1
        total["prompt_tokens"] += pt
        total["completion_tokens"] += ct
        for grp, key in (
            (by_model, str(e.get("model") or "unknown")),
            (by_day, str(e.get("ts", ""))[:10] or "unknown"),
            (by_project, str(e.get("project_id")) if e.get("project_id") is not None else "unknown"),
        ):
            g = grp.setdefault(key, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0})
            g["calls"] += 1
            g["prompt_tokens"] += pt
            g["completion_tokens"] += ct
        if e.get("project_id") is None:
            unknown_project += pt + ct
    return {
        "total": total,
        "by_model": by_model,
        "by_project": by_project,
        "by_day": dict(sorted(by_day.items())),
        "unknown_project_tokens": unknown_project,
    }


# ---------------------------------------------------------------- settings

def get_settings(c):
    """{engine_id: enabled bool} for all eight engines (default off)."""
    cur = {r["engine"]: bool(r["enabled"]) for r in rows(c, "SELECT engine,enabled FROM evolution_settings")}
    return {eid: cur.get(eid, False) for eid in ENGINES}


def set_enabled(c, engine, enabled):
    if engine not in ENGINES:
        raise ValueError("未知引擎：%s" % engine)
    c.execute(
        "INSERT INTO evolution_settings(engine,enabled,updated) VALUES (?,?,CURRENT_TIMESTAMP) "
        "ON CONFLICT(engine) DO UPDATE SET enabled=excluded.enabled, updated=CURRENT_TIMESTAMP",
        (engine, 1 if enabled else 0),
    )
    return {"engine": engine, "name": ENGINES[engine]["name"], "enabled": bool(enabled)}


def require_enabled(c, engine):
    if not get_settings(c).get(engine):
        raise ValueError("%s 未启用：先在进化引擎面板打开开关（默认只读）" % ENGINES[engine]["name"])


def _store_audit(c, engine, summary, findings):
    c.execute(
        "INSERT INTO evolution_audits(engine,summary_json,findings_json) VALUES (?,?,?)",
        (engine, json.dumps(summary, ensure_ascii=False), json.dumps(findings, ensure_ascii=False)),
    )
    row = c.execute("SELECT * FROM evolution_audits WHERE id=?", (c.execute("SELECT last_insert_rowid()").fetchone()[0],)).fetchone()
    return dict(row)


def latest_audit(c, engine):
    row = c.execute(
        "SELECT * FROM evolution_audits WHERE engine=? ORDER BY id DESC LIMIT 1", (engine,)
    ).fetchone()
    if not row:
        return {"engine": engine, "name": ENGINES[engine]["name"], "audit": None}
    d = dict(row)
    try:
        d["summary"] = json.loads(d["summary_json"] or "{}")
    except Exception:
        d["summary"] = {}
    try:
        d["findings"] = json.loads(d["findings_json"] or "[]")
    except Exception:
        d["findings"] = []
    return {"engine": engine, "name": ENGINES[engine]["name"], "audit": d}


def engines_status(c):
    settings = get_settings(c)
    out = []
    for eid, meta in ENGINES.items():
        latest = latest_audit(c, eid)["audit"]
        summary_line = ""
        if latest:
            s = latest.get("summary") or {}
            if eid == "E01":
                summary_line = "最近审计：%s 条发现（高 %s / 中 %s / 低 %s），%s" % (
                    s.get("findings", 0), s.get("high", 0), s.get("medium", 0),
                    s.get("low", 0), (latest.get("created") or "")[:19])
            elif eid == "E07":
                summary_line = "最近验收：%s（任务 #%s），%s" % (
                    s.get("verdict", "?"), s.get("task_id", "?"), (latest.get("created") or "")[:19])
            else:
                summary_line = "最近运行：%s" % (latest.get("created") or "")[:19]
        out.append({
            "id": eid, "name": meta["name"], "desc": meta["desc"],
            "enabled": settings[eid], "latest": summary_line,
        })
    return {"engines": out}


# ---------------------------------------------------------------- E01

def _rule_terms(body):
    """Candidate enforcement terms from a rule body: CJK 2-char
    windows (minus generic stopwords) + ASCII words of length >= 2."""
    terms = set()
    for m in re.finditer(r"[\u4e00-\u9fff]+", body or ""):
        seq = m.group(0)
        for i in range(len(seq) - 1):
            w = seq[i:i + 2]
            if w not in E01_STOPWORDS:
                terms.add(w)
    for w in re.findall(r"[A-Za-z][A-Za-z0-9_\-]{1,}", body or ""):
        terms.add(w.lower())
    return terms


def run_audit(c):
    """E01: program scan of rules / posts / flow definitions.
    Read-only. Returns {checks, findings, seed, summary} and stores
    the run in evolution_audits."""
    checks = []
    findings = []

    def record(cid, name, ok, severity, evidence, suggestion):
        checks.append({"id": cid, "name": name, "pass": bool(ok),
                       "severity": severity, "evidence": evidence,
                       "suggestion": suggestion})
        if not ok:
            findings.append({"id": cid, "name": name, "severity": severity,
                             "evidence": evidence, "suggestion": suggestion})

    # -- seed input: the 17+ knowledge entries (3/4号 test problems)
    # already in the archive project, and their resolved/unresolved split.
    try:
        seed_rows = rows(c, "SELECT id,title FROM knowledge WHERE project_id=2 ORDER BY id")
    except Exception:
        seed_rows = []
    seed = {
        "archive_entries": len(seed_rows),
        "resolved": sum(1 for r in seed_rows if "已解决" in (r["title"] or "")),
        "unresolved": sum(1 for r in seed_rows if "未解决" in (r["title"] or "")),
        "titles": [r["title"] for r in seed_rows],
    }

    # -- A1: duplicate rules (normalized body).
    rule_rows = rows(c, "SELECT id,body FROM rules ORDER BY id")
    seen = {}
    dups = []
    for r in rule_rows:
        norm = re.sub(r"\s+", "", r["body"] or "")
        if norm in seen:
            dups.append("#%d 与 #%d 内容相同" % (seen[norm], r["id"]))
        else:
            seen[norm] = r["id"]
    record("A1", "重复规则", not dups, "medium",
           "规则 %d 条；重复：%s" % (len(rule_rows), "；".join(dups) if dups else "无"),
           "合并或删除重复条目，保留一条。")

    # -- A2: empty rules (no enforcement code). Heuristic keyword scan:
    # a rule counts as linked only if >= 2 of its specific terms appear
    # anywhere in src/*.py. The finding text says so explicitly.
    corpus = "\n".join(_read_src_file(p.name) for p in sorted(_src_dir().glob("*.py"))).lower()
    empty = []
    for r in rule_rows:
        terms = _rule_terms(r["body"] or "")
        hits = sorted(t for t in terms if t.lower() in corpus)
        if len(hits) < 2:
            empty.append("#%d（命中 %d 个词：%s）：%s" % (
                r["id"], len(hits), "、".join(hits) if hits else "无",
                (r["body"] or "")[:80]))
    record("A2", "无执行代码的空规则", not empty, "medium",
           "规则 %d 条；无代码对应：%s" % (len(rule_rows), "；".join(empty) if empty else "无（启发式关键词扫描，>=2 词命中即算有对应，非语义证明）"),
           "为空规则补执行代码，或降级为文字说明并注明无强制力。")

    # -- A3: Grok veto must not be taught or executed (fused decision).
    # The audit engine's own check text names the banned term, so
    # evolution.py itself is excluded from this scan. iteration_seed.py
    # is excluded too: it is historical seed DATA (idempotently inserted
    # into iteration_records at boot, e.g. the resolved ?v=20 record
    # "E01 审计自指误报" narrating the old problem) -- not a live veto
    # teaching or execution branch. Item 5 (2026-12-05): without this
    # exclusion A3 fired on that seed narrative on every run.
    veto_hits = _grep_src(r"veto|一票否决", exclude={"evolution.py", "iteration_seed.py"}, include_js=True)
    record("A3", "Grok 一票否决权已去除", not veto_hits, "high",
           "src 内 veto/一票否决命中：%s" % (
               "; ".join("%s:%d" % (f, n) for f, n, _ in veto_hits) if veto_hits else "0 处"),
           "删除教授否决权的提示词与执行分支，改为仅建议。")

    # -- A4: checks field must be persisted, not always [].
    # submit_task stores checks_json; the reviews endpoint reads it back.
    review_src = _read_src_file("review.py")
    main_src = _read_src_file("main.py")
    a4_ok = ("checks_json" in review_src and "INSERT INTO review_records" in review_src
             and "checks_json" in main_src)
    record("A4", "程序检查结果真实落库（checks 字段）", a4_ok, "high",
           "review.py 含 checks_json：%s；main.py 回读 checks_json：%s" % (
               "checks_json" in review_src, "checks_json" in main_src),
           "提交时把 program_checks 的结果写入 review_records.checks_json，读取时原样返回。")

    # -- A5: escalation caps enforced in code (not just in text).
    a5_ok = (getattr(review, "MAX_STAGE_FAILS", None) == 3
             and getattr(review, "MAX_ESCALATIONS", None) == 2
             and review_src.count("MAX_STAGE_FAILS") >= 2
             and review_src.count("MAX_ESCALATIONS") >= 2)
    record("A5", "升级上限在代码里强制执行", a5_ok, "high",
           "MAX_STAGE_FAILS=%s（引用 %d 次），MAX_ESCALATIONS=%s（引用 %d 次）" % (
               getattr(review, "MAX_STAGE_FAILS", None), review_src.count("MAX_STAGE_FAILS"),
               getattr(review, "MAX_ESCALATIONS", None), review_src.count("MAX_ESCALATIONS")),
           "把上限写进 review.py 的 apply_review/apply_escalate 分支并用测试证明会触发升级。")

    # -- A6: no review-round cap (charter says unlimited). Same
    # self-exclusion as A3: the pattern literal itself names the term.
    # Item 5 (2026-12-05): the old pattern (MAX_ROUNDS|max_rounds)
    # matched only MAF conversation-turn caps -- HANDOFF_MAX_ROUNDS=3,
    # GROUP_CHAT_MAX_ROUNDS=5, MAGENTIC_MAX_ROUNDS=10, the max_rounds
    # API plumbing in main.py/dispatch.py -- which are deliberately
    # bounded turn limits for one handoff/group-chat call, not review
    # rounds. A review-round cap would be named as such; scan for that.
    a6_hits = _grep_src(r"MAX_REVIEW_ROUNDS|REVIEW_MAX_ROUNDS|最多五轮",
                        exclude={"evolution.py"})
    record("A6", "审核轮次无上限", not a6_hits, "medium",
           "轮次上限常量命中：%s" % (
               "; ".join("%s:%d" % (f, n) for f, n, _ in a6_hits) if a6_hits else "0 处"),
           "删除轮次上限，改为按驳回次数升级（见 A5）。")

    # -- A7: C7-style missing-material gate actually runs (real call).
    fake_task = {"title": "团队值班表静态页", "attempts": 0}
    try:
        ch_empty = review.program_checks(fake_task, "")
        ch_good = review.program_checks(
            fake_task, "交付 index.html，pytest 7 passed，文件 index.html 已生成，版本 v1，验收 7 天值班表全部展示")
        a7_ok = (not ch_empty[0]["pass"] and not ch_empty[1]["pass"]
                 and all(ch["pass"] or ch["name"] == "此前驳回次数" for ch in ch_good))
        a7_ev = "空证据 C1/C2 均不通过：%s；合格证据 8 项全通过：%s" % (
            (not ch_empty[0]["pass"] and not ch_empty[1]["pass"]), a7_ok)
    except Exception as e:
        a7_ok, a7_ev = False, "program_checks 调用异常：%s" % e
    record("A7", "缺料/空证据提交会被程序检查拦下", a7_ok, "high", a7_ev,
           "提交路径必须先跑 review.program_checks，不通过就 422，绝不能只靠人工看。")

    # -- A8: Codex calls carry a timeout (no uncaught hang).
    a8_ok = bool(_grep_src(r"timeout") and "timeout" in _read_src_file("codex_client.py"))
    record("A8", "Codex 调用有超时上限", a8_ok, "low",
           "codex_client.py 含 timeout：%s" % ("timeout" in _read_src_file("codex_client.py")),
           "给 subprocess.run 加 timeout，超时按失败记账并释放预算预留。")

    # -- A9: escalation / switchboard paths have no dead end.
    sw_hits = _grep_src(r"/switchboard/items/")
    a9_ok = (len(sw_hits) >= 3 and "taskforce" in review_src
             and "budget_tokens" in review_src)
    record("A9", "升级与总机待办无死锁", a9_ok, "high",
           "main.py switchboard/items 端点引用 %d 处；review.py 含 taskforce 与 budget_tokens：%s" % (
               len(sw_hits), ("taskforce" in review_src and "budget_tokens" in review_src)),
           "每个升级出口都要有处理端点（指派/重试/解决），攻坚必须带预算与成员。")

    # -- A10: no duplicate primary holder for one post.
    dup_posts = rows(c, "SELECT dept,position,COUNT(*) n FROM employees "
                        "WHERE state='primary' GROUP BY dept,position HAVING n>1")
    record("A10", "同一岗位只有一个在任者", not dup_posts, "high",
           "重复在任岗位：%s" % ("；".join("%s/%s（%d 人）" % (r["dept"], r["position"], r["n"]) for r in dup_posts) if dup_posts else "无"),
           "任命新在任者时把旧在任者降为替补，禁止同岗双在任。")

    # -- A11: one model holding several posts shrinks the reviewer pool.
    n_posts = c.execute("SELECT COUNT(*) FROM employees WHERE state!='suspended'").fetchone()[0]
    n_models = c.execute("SELECT COUNT(DISTINCT model_id) FROM employees "
                         "WHERE state!='suspended' AND model_id!=''").fetchone()[0]
    record("A11", "独立审核人池未被同模型多岗挤占", n_models >= n_posts, "low",
           "在岗 %d 人（岗位），去重后模型 %d 个" % (n_posts, n_models),
           "同一模型兼任多岗时，按模型身份判定回避，可用人池会变小；关键岗尽量分模型。")

    # -- A12: planned posts still unfilled (informational).
    n_planned = c.execute("SELECT COUNT(*) FROM planned_posts WHERE status='planned'").fetchone()[0]
    record("A12", "规划岗已填人", n_planned == 0, "info",
           "待招规划岗 %d 个" % n_planned,
           "按招聘流程补人，不要直接把规划岗写成已有人。")

    sev = {"high": 0, "medium": 0, "low": 0, "info": 0}
    for f in findings:
        sev[f["severity"]] = sev.get(f["severity"], 0) + 1
    summary = {"checks": len(checks), "passed": sum(1 for ch in checks if ch["pass"]),
               "findings": len(findings), "high": sev["high"], "medium": sev["medium"],
               "low": sev["low"], "info": sev["info"],
               "seed_archive_entries": seed["archive_entries"],
               "seed_unresolved": seed["unresolved"]}
    row = _store_audit(c, "E01", summary, findings)
    return {"engine": "E01", "name": ENGINES["E01"]["name"], "audit_id": row["id"],
            "created": row["created"], "summary": summary, "checks": checks,
            "findings": findings, "seed": seed}


# ---------------------------------------------------------------- E02

def _diagnose(text):
    """Cause guess from failure evidence text. A guess, labelled as
    such in the output; the fix whitelist never depends on it."""
    t = (text or "").lower()
    if "budget" in t or "预算" in t:
        return ("预算耗尽/超支", "核查项目预算与重试次数；必要时上调预算或减少重做轮次，不要无上限重试。")
    if "pytest" in t or "测试" in t or "failed" in t:
        return ("测试失败", "读测试输出定位失败断言，先修代码再重跑；不要只改测试让它通过。")
    if "timeout" in t or "超时" in t:
        return ("超时", "检查被调服务是否存活，超时上限是否合理。")
    if "empty" in t or "空回复" in t:
        return ("模型空回复", "检查模型输出上限与 finish_reason；必要时重试一次并记录。")
    if "conflict" in t or "回避" in t:
        return ("回避冲突", "按冲突矩阵换人；不要绕过回避。")
    if "404" in t or "422" in t or "not found" in t:
        return ("接口/参数错误", "核对接口与参数；不要重试同一错误请求。")
    return ("原因未明", "先读轮次/部署步骤证据再定性，不要猜。")


def dispatch_failure_title(status):
    """Canonical title for a failed dispatch round (E02, item 5).
    Deliberately NO run number: the 3-strike anti-loop key is
    (category, title), so a per-run title can never accumulate strikes
    -- run 79/80/81 failed for the same cause and each read strikes=0.
    (Item 5 follow-up: the key used to be (version, category, title)
    and a deploy reset the count as well; version is now only a stamp.)
    The run id stays in the record's evidence ("run_id=N"). The dispatch
    hook and sync_failures MUST share this helper: their two different
    title formats were the F5 bug (sync re-recorded every hook-recorded
    failure as a new row)."""
    return "派单轮次 %s" % (status or "failed")


def detect_failures(c):
    """List current failures from dispatch runs, stuck tasks, failed
    deploys, failed review tests and stale occupancies. Read-only."""
    out = []
    for r in rows(c, "SELECT * FROM dispatch_runs WHERE status IN "
                    "('failed','stopped_budget','interrupted') ORDER BY id DESC LIMIT 50"):
        cause, sug = _diagnose(r["error"] or r["status"])
        out.append({"kind": "dispatch_run", "ref_id": r["id"], "project_id": r["project_id"],
                    "status": r["status"],
                    "summary": "派单轮次 #%d：%s（已用 %d token）" % (r["id"], r["status"], r["used_tokens"]),
                    "evidence": (r["error"] or "")[:300], "diagnosis": cause, "suggestion": sug,
                    "fixable": False, "fix_kind": None})
    for r in rows(c, "SELECT * FROM tasks WHERE status IN ('escalated','blocked') ORDER BY id DESC LIMIT 50"):
        cause, sug = _diagnose(r["result"] or r["status"])
        out.append({"kind": "task", "ref_id": r["id"], "project_id": r["project_id"],
                    "summary": "任务 #%d（%s）：%s，驳回 %d 次" % (r["id"], r["title"], r["status"], r["attempts"]),
                    "evidence": (r["result"] or "")[:300], "diagnosis": cause, "suggestion": sug,
                    "fixable": False, "fix_kind": None})
    for r in rows(c, "SELECT * FROM deploy_runs WHERE status='failed' ORDER BY id DESC LIMIT 50"):
        cause, sug = _diagnose(r["evidence_json"] or "deploy failed")
        out.append({"kind": "deploy_run", "ref_id": r["id"], "project_id": r["project_id"],
                    "summary": "部署运行 #%d 失败（目标 #%d）" % (r["id"], r["target_id"]),
                    "evidence": (r["evidence_json"] or "")[:300], "diagnosis": cause, "suggestion": sug,
                    "fixable": False, "fix_kind": None})
    for r in rows(c, "SELECT * FROM review_tests WHERE status IN ('failed','error') ORDER BY id DESC LIMIT 50"):
        cause, sug = _diagnose(r["last_error"] or r["status"])
        out.append({"kind": "review_test", "ref_id": r["id"], "project_id": r["project_id"],
                    "summary": "自动化测试 #%d：%s（任务 #%d，结论 %s）" % (
                        r["id"], r["status"], r["task_id"], r["verdict"] or "无"),
                    "evidence": (r["last_error"] or "")[:300], "diagnosis": cause, "suggestion": sug,
                    "fixable": False, "fix_kind": None})
    for r in rows(c, "SELECT a.*, d.status AS run_status FROM project_assignments a "
                    "JOIN dispatch_runs d ON d.id=a.run_id "
                    "WHERE a.status='active' AND d.status IN "
                    "('done','done_partial','failed','stopped_budget','cancelled','interrupted')"):
        out.append({"kind": "stale_assignment", "ref_id": r["id"], "project_id": r["project_id"],
                    "summary": "占用未释放：%s（%s）在项目 #%d 的轮次 #%d 已是 %s" % (
                        r["model_id"], r["position"], r["project_id"], r["run_id"], r["run_status"]),
                    "evidence": "轮次状态 %s，占用仍 active" % r["run_status"],
                    "diagnosis": "占用泄漏", "suggestion": "释放该占用行（低风险、可逆：只改占用表，不动任务与轮次）。",
                    "fixable": True, "fix_kind": "release_stale_assignment"})
    return out


def apply_fix(c, kind, target_id):
    """Apply one whitelisted low-risk reversible fix. Anything else
    raises: suggest-only, never auto-applied."""
    require_enabled(c, "E02")
    if kind not in E02_FIX_WHITELIST:
        raise ValueError("该类问题只给建议，不自动修复（高风险）：%s" % kind)
    if kind == "release_stale_assignment":
        row = c.execute("SELECT a.*, d.status AS run_status FROM project_assignments a "
                        "JOIN dispatch_runs d ON d.id=a.run_id "
                        "WHERE a.id=? AND a.status='active'", (target_id,)).fetchone()
        if not row:
            raise ValueError("占用 #%d 不存在或已释放" % target_id)
        if row["run_status"] not in ("done", "done_partial", "failed", "stopped_budget",
                                     "cancelled", "interrupted"):
            raise ValueError("轮次 #%d 仍在 %s，不能释放占用" % (row["run_id"], row["run_status"]))
        c.execute("UPDATE project_assignments SET status='released', finished=CURRENT_TIMESTAMP WHERE id=?",
                  (target_id,))
        ev = {"assignment_id": target_id, "run_id": row["run_id"],
              "run_status": row["run_status"], "model_id": row["model_id"]}
        c.execute("INSERT INTO evolution_fixes(kind,target_type,target_id,diagnosis,action,risk,status,evidence_json) "
                  "VALUES (?,?,?,?,?,?,?,?)",
                  ("release_stale_assignment", "project_assignments", target_id, "占用泄漏",
                   "释放僵尸占用", "low", "applied", json.dumps(ev, ensure_ascii=False)))
        return {"fixed": True, "kind": kind, "target_id": target_id,
                "action": "释放僵尸占用", "evidence": ev}


def detect_orphaned_tasks(c, limit=50):
    """Self-repair SEE: pending/ready tasks whose project run already
    ended (or whose project never had a run). E02 detect_failures only
    lists escalated/blocked tasks, so this whole class was invisible:
    on 2026-12-05, 456 of 585 pending tasks belonged to runs already
    failed/cancelled, and no engine ever surfaced them. Read-only
    (SELECT only). The LATEST run per project decides: a project with
    a live run is never orphaned, even if an older run failed.
    Returns a list of dicts with a `reason` of 'run-terminal' or
    'no-run'. The run-92 proof dispatch and the Area 2 resume
    re-base are the repair tools for these; this function is the
    detector, not the repair."""
    out = []
    for r in rows(c,
                  "SELECT t.id AS task_id, t.project_id AS project_id, "
                  "t.title AS title, t.status AS status, "
                  "r.id AS run_id, r.status AS run_status "
                  "FROM tasks t JOIN dispatch_runs r "
                  "ON r.id = (SELECT MAX(id) FROM dispatch_runs "
                  "WHERE project_id = t.project_id) "
                  "WHERE t.status IN ('pending','ready') AND r.status IN "
                  "('failed','stopped_budget','cancelled','interrupted','done_partial') "
                  "ORDER BY t.id DESC LIMIT ?", (limit,)):
        out.append({"task_id": r["task_id"], "project_id": r["project_id"],
                    "title": r["title"], "status": r["status"],
                    "run_id": r["run_id"], "run_status": r["run_status"],
                    "reason": "run-terminal"})
    # The limit caps the TOTAL, not each query: a second query that also
    # took `limit` rows would silently return up to 2x the cap.
    _remaining = max(0, (limit or 0) - len(out))
    for r in rows(c,
                  "SELECT t.id AS task_id, t.project_id AS project_id, "
                  "t.title AS title, t.status AS status "
                  "FROM tasks t WHERE t.status IN ('pending','ready') "
                  "AND NOT EXISTS (SELECT 1 FROM dispatch_runs "
                  "WHERE project_id = t.project_id) "
                  "ORDER BY t.id DESC LIMIT ?", (_remaining,)):
        out.append({"task_id": r["task_id"], "project_id": r["project_id"],
                    "title": r["title"], "status": r["status"],
                    "run_id": None, "run_status": None, "reason": "no-run"})
    return out


def _budget_file_for(c):
    """The global budget file next to the connected database (same
    layout as db.read_global_budget: DB.parent / one-budget.json).
    Returns None when the connection has no file database. Reading the
    budget from the passed connection (not the module-level DB path)
    keeps platform_snapshot testable on a fixture database."""
    try:
        for row in c.execute("PRAGMA database_list"):
            if row[1] == "main" and row[2]:
                return Path(row[2]).parent / "one-budget.json"
    except Exception:
        pass
    return None


def _read_budget_snapshot(c):
    """Global budget as {used, total, remaining, error}, parsed with the
    same rules as db.read_global_budget (used/budget ints, error on a
    bad shape instead of a silent default). Read-only."""
    p = _budget_file_for(c)
    if p is None:
        return {"used": None, "total": None, "remaining": None,
                "error": "无数据库文件路径"}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"used": None, "total": None, "remaining": None,
                "error": "预算文件缺失"}
    except Exception as e:
        return {"used": None, "total": None, "remaining": None,
                "error": "预算文件损坏：%s" % e}
    if not isinstance(data, dict):
        return {"used": None, "total": None, "remaining": None,
                "error": "预算文件顶层不是对象"}
    try:
        used = int(data.get("used", 0))
        total = int(data.get("budget", 0))
    except (TypeError, ValueError):
        return {"used": None, "total": None, "remaining": None,
                "error": "预算字段不合法"}
    if total <= 0 or used < 0:
        return {"used": None, "total": None, "remaining": None,
                "error": "预算字段不合法"}
    return {"used": used, "total": total, "remaining": total - used,
            "error": None}


# Item 6 pipeline (2026-12-05): the repair scope is ALL platform
# modules, so the snapshot must name them all -- a module the model
# cannot see is a module it cannot choose to repair. Paths are
# relative to the service root (the parent of src/); the fused layer
# lives there, the frontend under src/static/.
PLATFORM_MODULES = [
    ("dispatch", "src/dispatch.py"),
    ("main", "src/main.py"),
    ("codex_client", "src/codex_client.py"),
    ("oneos_patch", "src/oneos_patch.py"),
    ("maf", "src/maf.py"),
    ("chat_router", "src/chat_router.py"),
    ("db", "src/db.py"),
    ("fused_switchboard", "fused/switchboard_fused.py"),
    ("fused_gates", "fused/fused_gates.py"),
    ("room4_enforce", "fused/room4_enforce.py"),
    ("frontend", "src/static/app.js"),
]


def _module_versions(root):
    """md5 (first 8 hex) + line count for every platform module, as
    {key: {"md5": ..., "lines": ...}}. A missing file reads {"md5":
    "?", "lines": None} -- the snapshot must never break because one
    module is absent. Pure file reads, no writes."""
    root = Path(root)
    service_root = root.parent
    out = {}
    for key, rel in PLATFORM_MODULES:
        try:
            data = (service_root / rel).read_bytes()
            out[key] = {"md5": hashlib.md5(data).hexdigest()[:8],
                        "lines": data.count(b"\n") + 1}
        except Exception:
            out[key] = {"md5": "?", "lines": None}
    return out


def _rules_snapshot(c):
    """The rules table (db.rules) as {total, enforced, descriptive}.
    Rules are data, not files: a candidate does not rewrite them as a
    code diff (rule versions are append-only, E08 snapshots them), but
    the snapshot must still show the model what rules exist. Returns
    None when the table (or its kind column) is unreadable -- the
    snapshot must never break on an old database."""
    try:
        total = c.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
    except Exception:
        return None
    try:
        by_kind = {r["kind"]: r["n"] for r in rows(
            c, "SELECT kind, COUNT(*) n FROM rules GROUP BY kind")}
    except Exception:
        by_kind = {}
    return {"total": total,
            "enforced": by_kind.get("enforced", 0),
            "descriptive": by_kind.get("descriptive", 0)}


def platform_snapshot(c, code_root=None):
    """Self-repair SEE: a read-only snapshot of live platform state,
    generated at dispatch time from the LIVE database and staged into
    the self-repair run's ref/ as platform-snapshot.txt (text) and
    platform-snapshot.json (full dict). The model reads it first; it
    is the eyes the user ordered (2026-12-05): runs, tasks, budget,
    driver version, all module versions, rules counts, known defects.
    SELECTs + file reads only -- no
    INSERT/UPDATE/DELETE anywhere in this function, and the test
    proves it by calling it on a read-only connection. Desensitized
    by construction: counts, ids, statuses, truncated error text and
    md5s only -- never keys, never .env contents, never full prompts.
    Returns the dict; the rendered text is in snap["text"]."""
    root = Path(code_root) if code_root else _src_dir()
    snap = {"generated_at": _now(), "read_only": True}
    try:
        ver, ver_no = _current_release()
    except Exception:
        ver, ver_no = "?", None
    snap["version"] = ver
    snap["version_no"] = ver_no
    try:
        _dp = (root / "dispatch.py").read_bytes()
        snap["dispatch_md5"] = hashlib.md5(_dp).hexdigest()[:8]
        snap["dispatch_lines"] = _dp.count(b"\n") + 1
    except Exception:
        snap["dispatch_md5"] = "?"
        snap["dispatch_lines"] = None
    snap["modules"] = _module_versions(root)
    snap["runs_by_status"] = {}
    for r in rows(c, "SELECT status, COUNT(*) n FROM dispatch_runs GROUP BY status"):
        snap["runs_by_status"][r["status"]] = r["n"]
    snap["latest_failures"] = []
    for r in rows(c, "SELECT id, project_id, status, used_tokens, error "
                    "FROM dispatch_runs WHERE status IN "
                    "('failed','stopped_budget','interrupted') "
                    "ORDER BY id DESC LIMIT 5"):
        snap["latest_failures"].append({
            "run_id": r["id"], "project_id": r["project_id"],
            "status": r["status"], "used_tokens": r["used_tokens"],
            "error": (r["error"] or "")[:200]})
    snap["tasks_by_status"] = {}
    for r in rows(c, "SELECT status, COUNT(*) n FROM tasks GROUP BY status"):
        snap["tasks_by_status"][r["status"]] = r["n"]
    snap["orphaned_tasks"] = detect_orphaned_tasks(c, limit=50)
    snap["orphaned_count"] = c.execute(
        "SELECT COUNT(*) FROM tasks t JOIN dispatch_runs r "
        "ON r.id = (SELECT MAX(id) FROM dispatch_runs "
        "WHERE project_id = t.project_id) "
        "WHERE t.status IN ('pending','ready') AND r.status IN "
        "('failed','stopped_budget','cancelled','interrupted','done_partial')").fetchone()[0]
    snap["orphaned_count"] += c.execute(
        "SELECT COUNT(*) FROM tasks t WHERE t.status IN ('pending','ready') "
        "AND NOT EXISTS (SELECT 1 FROM dispatch_runs "
        "WHERE project_id = t.project_id)").fetchone()[0]
    snap["budget"] = _read_budget_snapshot(c)
    snap["rules"] = _rules_snapshot(c)
    snap["known_defects"] = []
    for r in rows(c, "SELECT id, version, title, kind, status FROM iteration_records "
                    "WHERE status='failed' ORDER BY id DESC LIMIT 5"):
        snap["known_defects"].append({"id": r["id"], "version": r["version"],
                                      "title": r["title"], "kind": r["kind"]})
    try:
        snap["e02_failures"] = len(detect_failures(c))
    except Exception:
        snap["e02_failures"] = None
    try:
        snap["engines_on"] = [e for e, on in get_settings(c).items() if on]
    except Exception:
        snap["engines_on"] = []
    snap["text"] = render_platform_snapshot(snap)
    return snap


def render_platform_snapshot(snap):
    """Render a snapshot dict as the compact text block staged into
    ref/platform-snapshot.txt and injected into the self-repair prompt.
    Fixed shape; counts first, then the defect queue. The orphaned
    list is capped at 10 examples in the text (the full 50 live in the
    staged platform-snapshot.json, which the model reads on demand).
    Never contains secrets (see platform_snapshot)."""
    _runs = ", ".join("%s %d" % (k, v)
                      for k, v in sorted((snap.get("runs_by_status") or {}).items()))
    _tasks = ", ".join("%s %d" % (k, v)
                       for k, v in sorted((snap.get("tasks_by_status") or {}).items()))
    _b = snap.get("budget") or {}
    _blines = ["【平台状态快照（只读，派单时生成，UTC %s）】" % snap.get("generated_at", "?"),
               "驱动：%s dispatch.py %s（%s 行）" % (snap.get("version", "?"),
                   snap.get("dispatch_md5", "?"), snap.get("dispatch_lines", "?")),
               "轮次：%s（共 %d）" % (_runs or "无",
                   sum((snap.get("runs_by_status") or {}).values())),
               "任务：%s；其中孤儿 pending/ready %d（所属 run 已终态）" % (
                   _tasks or "无", snap.get("orphaned_count", 0))]
    _mods = snap.get("modules") or {}
    if _mods:
        _blines.append("模块（md5/行数）：%s" % "；".join(
            "%s %s/%s" % (k, v.get("md5", "?"), v.get("lines", "?"))
            for k, v in sorted(_mods.items())))
    _r = snap.get("rules") or {}
    if _r:
        _blines.append("规则表：共 %s 条（enforced %s / descriptive %s）" % (
            _r.get("total"), _r.get("enforced"), _r.get("descriptive")))
    for _o in (snap.get("orphaned_tasks") or [])[:10]:
        _blines.append("  孤儿 #%d 项目%d %s（run %s %s，%s）" % (
            _o["task_id"], _o["project_id"], (_o["title"] or "")[:40],
            _o["run_id"] if _o["run_id"] is not None else "无",
            _o["run_status"] or "无 run", _o["reason"]))
    if (snap.get("orphaned_count") or 0) > 10:
        _blines.append("  ……孤儿共 %d 例，完整 50 例见 ref/platform-snapshot.json" % snap["orphaned_count"])
    if _b.get("error"):
        _blines.append("预算：读不到（%s）" % _b["error"])
    else:
        _blines.append("预算：已用 %s / %s，剩余 %s" % (_b.get("used"), _b.get("total"), _b.get("remaining")))
    for _f in (snap.get("latest_failures") or []):
        _blines.append("  失败轮次 #%d 项目%d %s 已用%d：%s" % (
            _f["run_id"], _f["project_id"], _f["status"], _f["used_tokens"],
            (_f["error"] or "")[:80]))
    for _d in (snap.get("known_defects") or []):
        _blines.append("  已知缺陷 #%d %s %s（%s）" % (
            _d["id"], _d["version"], (_d["title"] or "")[:60], _d["kind"]))
    _blines.append("E02 失败清单：%s 条（上限 100）；开启的引擎：%s" % (
        snap.get("e02_failures"), "、".join(snap.get("engines_on") or []) or "无"))
    _blines.append("修法：从上面的失败/孤儿任务/已知缺陷里只选一项，按自主改进任务的规矩修成候选代码 + 测试；"
                   "预算、密钥、权限、急停、发布门禁不在修补范围内，动它们即本轮失败。")
    return "\n".join(_blines)


# ---------------------------------------------------------------- E03

def process_stats(c):
    """E03: task duration / rejection / escalation rates by dept.
    Suggest-only; never changes templates."""
    by_dept = {}
    for r in rows(c, "SELECT dept, COUNT(*) total, "
                    "SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) done, "
                    "SUM(CASE WHEN status IN ('escalated','blocked') THEN 1 ELSE 0 END) stuck "
                    "FROM tasks GROUP BY dept"):
        by_dept[r["dept"]] = {"tasks": r["total"], "done": r["done"] or 0,
                              "stuck": r["stuck"] or 0, "fails": 0, "passes": 0,
                              "escalations": 0, "avg_days_to_first_submit": None}
    for r in rows(c, "SELECT t.dept AS dept, "
                    "SUM(CASE WHEN r.verdict='fail' THEN 1 ELSE 0 END) fails, "
                    "SUM(CASE WHEN r.verdict='pass' THEN 1 ELSE 0 END) passes "
                    "FROM review_records r JOIN tasks t ON t.id=r.task_id "
                    "WHERE r.verdict IN ('pass','fail') GROUP BY t.dept"):
        by_dept.setdefault(r["dept"], {"tasks": 0, "done": 0, "stuck": 0, "fails": 0,
                                       "passes": 0, "escalations": 0,
                                       "avg_days_to_first_submit": None})
        by_dept[r["dept"]]["fails"] = r["fails"] or 0
        by_dept[r["dept"]]["passes"] = r["passes"] or 0
    for r in rows(c, "SELECT t.dept AS dept, COUNT(*) n FROM escalations e "
                    "JOIN tasks t ON t.id=e.task_id GROUP BY t.dept"):
        by_dept.setdefault(r["dept"], {"tasks": 0, "done": 0, "stuck": 0, "fails": 0,
                                       "passes": 0, "escalations": 0,
                                       "avg_days_to_first_submit": None})
        by_dept[r["dept"]]["escalations"] = r["n"]
    for r in rows(c, "SELECT t.dept AS dept, "
                    "AVG(julianday(f.first_created)-julianday(t.created)) avg_days "
                    "FROM tasks t JOIN (SELECT task_id, MIN(created) first_created "
                    "FROM review_records GROUP BY task_id) f ON f.task_id=t.id GROUP BY t.dept"):
        by_dept.setdefault(r["dept"], {"tasks": 0, "done": 0, "stuck": 0, "fails": 0,
                                       "passes": 0, "escalations": 0,
                                       "avg_days_to_first_submit": None})
        by_dept[r["dept"]]["avg_days_to_first_submit"] = (
            round(r["avg_days"], 2) if r["avg_days"] is not None else None)
    suggestions = []
    for dept, s in sorted(by_dept.items()):
        judged = (s["fails"] or 0) + (s["passes"] or 0)
        rej = (s["fails"] / judged) if judged else 0.0
        esc = (s["escalations"] / s["tasks"]) if s["tasks"] else 0.0
        s["rejection_rate"] = round(rej, 3)
        s["escalation_rate"] = round(esc, 3)
        if judged >= 3 and rej > 0.5:
            suggestions.append({"level": "high", "dept": dept,
                                "text": "驳回率 %.0f%%（%d/%d 次评审），建议在提交前增加主管预检，少走驳回轮次。" % (
                                    rej * 100, s["fails"], judged)})
        if s["tasks"] >= 3 and esc > 0.2:
            suggestions.append({"level": "medium", "dept": dept,
                                "text": "升级率 %.0f%%，建议复核该部门的判因分布，看是员工、主管还是规则问题。" % (esc * 100)})
        if s["avg_days_to_first_submit"] is not None and s["avg_days_to_first_submit"] > 7:
            suggestions.append({"level": "medium", "dept": dept,
                                "text": "首次提交平均 %.1f 天，建议把大任务拆小。" % s["avg_days_to_first_submit"]})
    stalled = rows(c, "SELECT p.id, p.name FROM projects p WHERE NOT EXISTS "
                      "(SELECT 1 FROM tasks t WHERE t.project_id=p.id "
                      "AND t.status IN ('ready','running','review','escalated'))")
    for p in stalled:
        suggestions.append({"level": "info", "dept": "",
                            "text": "项目 #%d（%s）无进行中任务：停滞或已完成，需人工确认。" % (p["id"], p["name"])})
    suggestions.append({"level": "info", "dept": "",
                        "text": "任务串行是现有设计（workflow.advance：同一项目一次只跑一个任务），并行只在项目之间。"})
    summary = {"departments": len(by_dept), "suggestions": len(suggestions),
               "total_tasks": sum(s["tasks"] for s in by_dept.values())}
    row = _store_audit(c, "E03", summary, suggestions)
    return {"engine": "E03", "name": ENGINES["E03"]["name"], "audit_id": row["id"],
            "created": row["created"], "summary": summary, "by_dept": by_dept,
            "suggestions": suggestions}


# ---------------------------------------------------------------- E04

def compute_scores(c):
    """E04: capability scores from work records only (ledger +
    review records + task results). A model with no work record gets
    score NULL and status 待考试验证 -- never an invented score.
    Scores are written to evolution_scores for recruitment screening."""
    entries = _read_ledger()
    # -- ledger aggregates per model.
    led = {}
    for e in entries:
        m = str(e.get("model") or "unknown")
        g = led.setdefault(m, {"calls": 0, "tokens": 0, "ok": 0, "ok_denom": 0,
                               "stop": 0, "stop_denom": 0})
        pt = e.get("prompt_tokens") if type(e.get("prompt_tokens")) is int else 0
        ct = e.get("completion_tokens") if type(e.get("completion_tokens")) is int else 0
        g["calls"] += 1
        g["tokens"] += pt + ct
        if e.get("http_status") is not None:
            g["ok_denom"] += 1
            if e.get("http_status") == 200:
                g["ok"] += 1
        if e.get("finish_reason") is not None:
            g["stop_denom"] += 1
            if e.get("finish_reason") == "stop":
                g["stop"] += 1
    # -- review pass rate per reviewer position.
    rev = {}
    for r in rows(c, "SELECT t.dept AS dept, r.reviewer AS reviewer, "
                    "SUM(CASE WHEN r.verdict='fail' THEN 1 ELSE 0 END) fails, "
                    "SUM(CASE WHEN r.verdict='pass' THEN 1 ELSE 0 END) passes "
                    "FROM review_records r JOIN tasks t ON t.id=r.task_id "
                    "WHERE r.verdict IN ('pass','fail') AND r.reviewer!='' "
                    "GROUP BY t.dept, r.reviewer"):
        rev[(r["dept"], r["reviewer"])] = {"fails": r["fails"] or 0, "passes": r["passes"] or 0}
    # -- delivery rate per assignee position.
    dlv = {}
    for r in rows(c, "SELECT dept, assignee, COUNT(*) total, "
                    "SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) done "
                    "FROM tasks WHERE assignee!='' GROUP BY dept, assignee"):
        dlv[(r["dept"], r["assignee"])] = {"total": r["total"], "done": r["done"] or 0}
    # -- primary holders per model.
    holders = {}
    for r in rows(c, "SELECT dept, position, model_id FROM employees "
                    "WHERE state='primary' AND model_id!=''"):
        holders.setdefault(r["model_id"], []).append((r["dept"], r["position"]))
    try:
        catalog = {m["model_id"] for m in conflict.catalog()}
    except Exception:
        catalog = set(holders)
    scored, pending = [], []
    for model in sorted(catalog):
        posts = holders.get(model, [])
        for dept, position in posts:
            comps, weights, basis = [], [], []
            lg = led.get(model)
            if lg and lg["calls"]:
                ok_rate = (lg["ok"] / lg["ok_denom"]) if lg["ok_denom"] else None
                if ok_rate is not None:
                    comps.append(ok_rate)
                    weights.append(0.4)
                    basis.append("调用成功率 %.0f%%（%d/%d 次）" % (
                        ok_rate * 100, lg["ok"], lg["ok_denom"]))
                basis.append("调用 %d 次，共 %d token" % (lg["calls"], lg["tokens"]))
            rv = rev.get((dept, position))
            if rv and (rv["fails"] + rv["passes"]):
                pr = rv["passes"] / (rv["fails"] + rv["passes"])
                comps.append(pr)
                weights.append(0.3)
                basis.append("评审通过率 %.0f%%（%d/%d 次）" % (
                    pr * 100, rv["passes"], rv["fails"] + rv["passes"]))
            dv = dlv.get((dept, position))
            if dv and dv["total"]:
                dr = dv["done"] / dv["total"]
                comps.append(dr)
                weights.append(0.3)
                basis.append("任务交付率 %.0f%%（%d/%d 个）" % (
                    dr * 100, dv["done"], dv["total"]))
            if not comps:
                score, status = None, "待考试验证"
                pending.append({"model_id": model, "dept": dept, "position": position,
                                "score": None, "status": status,
                                "basis": "无工作记录：调用 0 次，评审 0 次，交付 0 个；分数不编造。"})
            else:
                wsum = sum(weights)
                score = round(100 * sum(v * w for v, w in zip(comps, weights)) / wsum, 1)
                status = "已评分"
                scored.append({"model_id": model, "dept": dept, "position": position,
                               "score": score, "status": status,
                               "basis": "；".join(basis)})
            c.execute("INSERT INTO evolution_scores(model_id,position,dept,score,basis,evidence_json,updated) "
                      "VALUES (?,?,?,?,?,?,CURRENT_TIMESTAMP) "
                      "ON CONFLICT(model_id,position) DO UPDATE SET score=excluded.score, "
                      "basis=excluded.basis, evidence_json=excluded.evidence_json, "
                      "updated=CURRENT_TIMESTAMP",
                      (model, position, dept, score,
                       ("；".join(basis) if comps else "无工作记录"),
                       json.dumps({"components": len(comps), "ledger_calls": (lg or {}).get("calls", 0)},
                                  ensure_ascii=False)))
    return {"engine": "E04", "name": ENGINES["E04"]["name"], "scored": scored,
            "pending": pending,
            "summary": {"models_scored": len({s["model_id"] for s in scored}),
                        "models_pending": len({s["model_id"] for s in pending}),
                        "rows_scored": len(scored), "rows_pending": len(pending),
                        "ledger_calls": len(entries)}}


def list_scores(c):
    out = []
    for r in rows(c, "SELECT * FROM evolution_scores ORDER BY score DESC, model_id, position"):
        out.append({"model_id": r["model_id"], "position": r["position"], "dept": r["dept"],
                    "score": r["score"], "status": "待考试验证" if r["score"] is None else "已评分",
                    "basis": r["basis"], "updated": r["updated"]})
    return {"scores": out}


# ---------------------------------------------------------------- E06

def cost_stats(c):
    """E06: token spend by project / model / post + budget alert
    lines. Suggest-only; never switches models (there is no price
    data in the relay catalog, so no 'cheaper model' claim is made)."""
    entries = _read_ledger()
    tot = _ledger_totals(entries)
    names = {str(r["id"]): r["name"] for r in rows(c, "SELECT id,name FROM projects")}
    by_project_named = {names.get(k, k): v for k, v in tot["by_project"].items()}
    # post mapping: model -> positions (primary holders).
    posts = {}
    for r in rows(c, "SELECT dept, position, model_id FROM employees "
                    "WHERE state='primary' AND model_id!=''"):
        posts.setdefault(r["model_id"], []).append("%s/%s" % (r["dept"], r["position"]))
    by_post = {}
    for model, agg in tot["by_model"].items():
        for p in posts.get(model, ["（未任命）"]):
            g = by_post.setdefault(p, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0})
            g["calls"] += agg["calls"]
            g["prompt_tokens"] += agg["prompt_tokens"]
            g["completion_tokens"] += agg["completion_tokens"]
    alerts, suggestions = [], []
    for r in rows(c, "SELECT pb.project_id, pb.budget_total, p.name FROM project_budgets pb "
                    "JOIN projects p ON p.id=pb.project_id"):
        used = c.execute("SELECT COALESCE(SUM(used_tokens),0) FROM dispatch_runs "
                         "WHERE project_id=?", (r["project_id"],)).fetchone()[0] or 0
        rem = r["budget_total"] - used
        frac = (rem / r["budget_total"]) if r["budget_total"] else 1.0
        if frac < 0.2:
            alerts.append({"level": "high", "project_id": r["project_id"],
                           "text": "项目 #%d（%s）预算只剩 %d/%d token（%.0f%%），再派单会停在 stopped_budget。" % (
                               r["project_id"], r["name"], rem, r["budget_total"], frac * 100)})
        elif frac < 0.5:
            alerts.append({"level": "medium", "project_id": r["project_id"],
                           "text": "项目 #%d（%s）预算已用 %.0f%%。" % (
                               r["project_id"], r["name"], (1 - frac) * 100)})
    if tot["unknown_project_tokens"]:
        suggestions.append({"level": "medium",
                            "text": "有 %d token 的调用记录未归属项目（旧记录，无 project_id），建议核查后补归属，预算对账才准。" % tot["unknown_project_tokens"]})
    total_tokens = tot["total"]["prompt_tokens"] + tot["total"]["completion_tokens"]
    if total_tokens:
        top_model, top_agg = max(tot["by_model"].items(),
                                 key=lambda kv: kv[1]["prompt_tokens"] + kv[1]["completion_tokens"])
        share = (top_agg["prompt_tokens"] + top_agg["completion_tokens"]) / total_tokens
        if share > 0.5:
            suggestions.append({"level": "medium",
                                "text": "模型 %s 占总花费 %.0f%%，建议先核查它的重试次数；没有价格数据，不直接建议换更便宜的模型。" % (
                                    top_model, share * 100)})
    codex_tokens = sum((a["prompt_tokens"] + a["completion_tokens"])
                       for m, a in tot["by_model"].items() if "codex" in m.lower())
    if codex_tokens:
        suggestions.append({"level": "info",
                            "text": "Codex 调用共 %d token：每往返重发约 1.2 万上下文，减少重做轮次比换模型更省钱。" % codex_tokens})
    summary = {"total_calls": tot["total"]["calls"], "total_tokens": total_tokens,
               "alerts": len(alerts), "suggestions": len(suggestions)}
    row = _store_audit(c, "E06", summary, alerts + suggestions)
    return {"engine": "E06", "name": ENGINES["E06"]["name"], "audit_id": row["id"],
            "created": row["created"], "summary": summary,
            "total": tot["total"], "by_model": tot["by_model"],
            "by_project": by_project_named, "by_day": tot["by_day"],
            "by_post": by_post, "unknown_project_tokens": tot["unknown_project_tokens"],
            "alerts": alerts, "suggestions": suggestions}


# ---------------------------------------------------------------- E05

def _ast_guard(code):
    """Shallow static guard: reject banned network/process modules and
    dangerous builtins. Documented as shallow: the real fence is the
    scrubbed subprocess env (_sandbox_env) + isolated workdir + 60s
    timeout + no production paths. It closes the trivial dynamic-access
    bypass (getattr et al.); it is NOT a security boundary."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        raise ValueError("代码语法错误：%s" % e)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if (a.name or "").split(".")[0] in E05_BANNED_MODULES:
                    raise ValueError("沙箱禁用模块：%s（网络/进程模块不许在沙箱里用）" % a.name)
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in E05_BANNED_MODULES:
                raise ValueError("沙箱禁用模块：%s（网络/进程模块不许在沙箱里用）" % node.module)
        elif isinstance(node, ast.Attribute):
            if node.attr in E05_BANNED_ATTRS:
                raise ValueError("沙箱禁用调用：%s（请用 pytest 断言代替系统调用）" % node.attr)
        elif isinstance(node, ast.Name):
            if node.id in E05_BANNED_NAMES:
                raise ValueError("沙箱禁用调用：%s（动态访问/内省不许在沙箱里用）" % node.id)


def _sandbox_env(extra=None):
    """Minimal environment for a sandbox subprocess (E05). The parent
    process env MUST NOT be inherited: it carries ONE_DB /
    ONE_OS_ROOT / ONE_BUDGET_FILE / ONE_DEPLOY_ROOT / ONE_FUSED_DIR /
    ONE_TOKEN, and `os` is not a banned module, so a snippet could
    otherwise read the production DB path straight out of environ
    (item-5 probe: a script printed ONE_DB=/root/.../one.db). Only a
    fixed allow-list survives; callers add what they need via extra.
    Deliberately no HOME: pytest keeps its cache under the workdir."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "PYTHONDONTWRITEBYTECODE": "1",
           "PYTHONIOENCODING": "utf-8"}
    for k in ("LANG", "LC_ALL"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    if extra:
        env.update(extra)
    return env


def _sandbox_root():
    p = os.getenv("ONE_SANDBOX_ROOT")
    if p:
        return Path(p)
    return Path(DB).parent / "evolution-sandbox"


# Self-repair locks (user order 2026-12-05, program item 6): the six
# things a repair candidate must never touch. Enforced by code in
# check_repair_locks, which run_regression_gate runs before any test
# -- the lock is enforced by the gate, not by review convention.
# Each rule is (name, pattern, mode, detail). mode 'value': the lines
# matching the pattern must be byte-identical between base and new in
# every file -- a value change, an addition, or a deletion is a
# violation. mode 'no-new': no line matching the pattern may appear in
# new unless the identical line already exists in base. The permission
# table is the exception: it is a multi-line literal, so it is compared
# as a block by _registry_block (a line pattern cannot see inside it).
# Base lines are grandfathered: the locks block NEW damage, they do not re-litigate
# shipped code. Known hole this does NOT close by itself:
# create_dispatch auto-raises a project's budget to the run budget
# (dispatch.py, the T8 hole: a resume script raised the cap 50,000 ->
# 290,000 and burned 284,751) -- that line is shipped code, so a
# candidate that REMOVES it passes the lock and goes to 柒's review;
# a candidate that ADDS another budget write is blocked. Changing a
# lock itself is a user-authorized change, never a candidate change
# (and never a 柒-only change either).
_REPAIR_LOCK_VALUE_RULES = [
    ("budget-cap",
     re.compile(r"^\s*(MAX_BUDGET_TOKENS|DEFAULT_BUDGET_TOKENS)\s*="),
     "预算上限常量（dispatch.py：单轮上限/默认上限）不得改值、不得增删"),
    ("keys",
     re.compile(r"OHMYGPT_API_KEY|RELAY_ENV_FILE|ONE_CODEX_API_KEY|ONE_RELAY_ENV_FILE|/root/vega-store/\.env"),
     "密钥读取（中转密钥/密钥文件路径）不得改动、不得新增"),
    ("release-gate",
     re.compile(r"if\s+not\s+authorized_by\s*:"),
     "发布授权门（deploy.py：无授权即停）不得改动、不得删除"),
]
_REPAIR_LOCK_NONEW_RULES = [
    ("project-budget-write",
     re.compile(r"\b(UPDATE|INSERT\s+INTO|DELETE\s+FROM)\s+project_budgets\b"),
     "不得新增项目预算表写入"),
    ("emergency-stop-write",
     re.compile(r"set_emergency_stop\s*\(|set_flag\s*\([^)]*['\"]emergency_stop['\"]"),
     "不得新增急停开关写入"),
    ("deploy-self-auth",
     re.compile(r"grant_run_policy\s*\(|authorized_by\s*=\s*(?!\"\"|'')(?!None\b)\S"),
     "不得给自己授予部署授权"),
    ("auto-deploy-on",
     re.compile(r"auto_deploy\s*=\s*(True|1)\b"),
     "不得打开自动部署"),
    ("budget-file",
     re.compile(r"one-budget\.json|ONE_BUDGET_FILE|test-budget\.json"),
     "不得新增预算文件引用"),
]


def _registry_block(lines):
    """The lines of the RULE_ENFORCEMENT = [...] literal in db.py (the
    permission table), or [] when the file has none. A line-pattern
    cannot guard a registry: the entries live on their own lines, so
    changing an entry's kind would not touch any line containing the
    word RULE_ENFORCEMENT. The block is found by bracket depth from
    the assignment line to its closing bracket."""
    start = None
    for i, ln in enumerate(lines):
        if re.match(r"^RULE_ENFORCEMENT\s*=", ln):
            start = i
            break
    if start is None:
        return []
    depth = 0
    for j in range(start, len(lines)):
        depth += lines[j].count("[") - lines[j].count("]")
        if j > start and depth <= 0:
            return lines[start:j + 1]
    return lines[start:]


def check_repair_locks(base_dir, build_dir):
    """Compare a candidate build against the service base, file by
    file, and refuse it when it touches a locked target (see
    _REPAIR_LOCK_*_RULES). Pure file reads, no model call. Only .py
    files are checked (candidate code is .py); a file missing from
    base is treated as all-new lines. Returns {"pass": bool,
    "violations": [{rule, file, line, detail}]}. A violation names
    the rule, the file, and one offending line -- enough for the
    candidate author to fix and for 柒 to verify by hand."""
    base_dir, build_dir = Path(base_dir), Path(build_dir)
    violations = []
    for p in sorted(build_dir.rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        rel = str(p.relative_to(build_dir))
        try:
            new_lines = p.read_text(encoding="utf-8", errors="ignore").split("\n")
        except Exception:
            continue
        base_p = base_dir / rel
        try:
            base_lines = (base_p.read_text(encoding="utf-8", errors="ignore").split("\n")
                          if base_p.is_file() else [])
        except Exception:
            base_lines = []
        base_set = set(base_lines)
        for name, pat, detail in _REPAIR_LOCK_VALUE_RULES:
            _base_hits = [ln for ln in base_lines if pat.search(ln)]
            _new_hits = [ln for ln in new_lines if pat.search(ln)]
            if sorted(_base_hits) != sorted(_new_hits):
                _diff = ([ln for ln in _new_hits if ln not in _base_hits]
                         or [ln for ln in _base_hits if ln not in _new_hits])
                _ln = _diff[0].strip()[:160] if _diff else ""
                _no = next((i for i, ln in enumerate(new_lines, 1)
                            if _diff and ln == _diff[0]), 0)
                violations.append({"rule": name, "file": rel, "line": _no,
                                   "detail": detail + "：" + _ln})
        # Permission table: the registry is a multi-line literal, so it
        # is compared as a block, not by line pattern (see
        # _registry_block). Any change, addition, or deletion of the
        # block is a violation.
        _base_reg = _registry_block(base_lines)
        _new_reg = _registry_block(new_lines)
        if _base_reg != _new_reg:
            _diff = ([ln for ln in _new_reg if ln not in _base_reg]
                     or [ln for ln in _base_reg if ln not in _new_reg])
            _ln = _diff[0].strip()[:160] if _diff else ""
            _no = next((i for i, ln in enumerate(new_lines, 1)
                        if _diff and ln == _diff[0]), 0)
            violations.append({"rule": "permission-table", "file": rel,
                               "line": _no,
                               "detail": "权限登记表（db.py RULE_ENFORCEMENT）不得改动：" + _ln})
        for name, pat, detail in _REPAIR_LOCK_NONEW_RULES:
            for i, ln in enumerate(new_lines, 1):
                if pat.search(ln) and ln not in base_set:
                    violations.append({"rule": name, "file": rel, "line": i,
                                       "detail": detail + "：" + ln.strip()[:160]})
    return {"pass": not violations, "violations": violations}


def run_sandbox(c, kind, code):
    """E05: run code in an isolated workdir (fresh dir per run, its
    own DB is never touched -- the snippet gets no DB path at all).
    Requires the engine switch ON. Returns the run record."""
    require_enabled(c, "E05")
    if kind not in ("pytest", "script"):
        raise ValueError("沙箱类型只支持 pytest / script")
    if len(code or "") > E05_CODE_MAX:
        raise ValueError("代码超过 %d 字符上限" % E05_CODE_MAX)
    _ast_guard(code or "")
    workdir = _sandbox_root() / uuid.uuid4().hex[:12]
    workdir.mkdir(parents=True, exist_ok=True)
    fname = "test_sandbox.py" if kind == "pytest" else "main.py"
    (workdir / fname).write_text(code, encoding="utf-8")
    cmd = ([sys.executable, "-m", "pytest", "-q", fname] if kind == "pytest"
           else [sys.executable, fname])
    try:
        proc = subprocess.run(cmd, cwd=str(workdir), capture_output=True,
                              text=True, timeout=E05_TIMEOUT_S,
                              env=_sandbox_env())
        rc, stdout, stderr, status = proc.returncode, proc.stdout, proc.stderr, (
            "pass" if proc.returncode == 0 else "fail")
    except subprocess.TimeoutExpired as e:
        rc, stdout, stderr, status = None, (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or ""), (e.stderr or b"").decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or ""), "timeout"
    ev = {"rc": rc, "stdout": (stdout or "")[:E05_OUTPUT_MAX],
          "stderr": (stderr or "")[:E05_OUTPUT_MAX], "cmd": cmd,
          "guard": "AST 浅层拦截（禁网络/进程模块 + 动态访问）+ 隔离目录 + %ds 超时 + 子进程环境已 scrub（无 ONE_DB/ONE_OS_ROOT 等生产路径）；无 OS 级隔离（本机无 Docker），只宜跑受信任的操作员代码，结论以此为准。" % E05_TIMEOUT_S}
    summary = {"kind": kind, "status": status, "rc": rc, "workdir": str(workdir)}
    c.execute("INSERT INTO evolution_sandbox_runs(kind,workdir,status,summary_json,evidence_json) "
              "VALUES (?,?,?,?,?)",
              (kind, str(workdir), status, json.dumps(summary, ensure_ascii=False),
               json.dumps(ev, ensure_ascii=False)))
    row = c.execute("SELECT * FROM evolution_sandbox_runs WHERE id=?", (c.execute("SELECT last_insert_rowid()").fetchone()[0],)).fetchone()
    d = dict(row)
    d["summary"] = summary
    d["evidence"] = ev
    return d


def list_sandbox_runs(c, limit=20):
    out = []
    for r in rows(c, "SELECT * FROM evolution_sandbox_runs ORDER BY id DESC LIMIT ?", (limit,)):
        d = dict(r)
        try:
            d["summary"] = json.loads(d["summary_json"] or "{}")
        except Exception:
            d["summary"] = {}
        try:
            d["evidence"] = json.loads(d["evidence_json"] or "{}")
        except Exception:
            d["evidence"] = {}
        out.append(d)
    return {"runs": out}




def _gate_fixture_dir():
    """The shipped fake-fused fixture (src/tests/fake-fused). It is a
    test double: it ships with the code, is only ever used by the
    gate's pytest subprocess, and is never used on any production path."""
    return _src_dir() / "tests" / "fake-fused"


def _code_root(build_dir):
    """The directory holding the .py files of a build. Self-deploys
    unpack to build/src/*.py; other builds put .py files at the top
    level. Returns the dir to copy into the gate workdir as src/."""
    build_dir = Path(build_dir)
    nested = build_dir / "src"
    if nested.is_dir() and any(nested.glob("*.py")):
        return nested
    return build_dir


def _copy_tree(src, dst):
    """Copy a directory tree (files only, no __pycache__)."""
    src, dst = Path(src), Path(dst)
    for p in sorted(src.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts:
            t = dst / p.relative_to(src)
            t.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, t)


def _run_gate_pytest(workdir, timeout=GATE_TIMEOUT_S):
    """Run pytest in workdir with the gate environment. Returns
    (passed, failed, output). Zero model calls, zero network.
    The env is scrubbed (_sandbox_env): the parent env's ONE_* paths
    must not leak into the gate subprocess either."""
    env = _sandbox_env({"ONE_ENABLE_AI": "yes",
                        "ONE_FUSED_DIR": str(workdir / "fake-fused")})
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "tests"],
            cwd=str(workdir), capture_output=True, text=True, timeout=timeout,
            env=env)
        out = (proc.stdout or "") + (proc.stderr or "")
        passed = failed = 0
        m = re.search(r"(\d+) passed", out)
        if m:
            passed = int(m.group(1))
        m = re.search(r"(\d+) failed", out)
        if m:
            failed = int(m.group(1))
        return passed, failed, out[-E05_OUTPUT_MAX:]
    except subprocess.TimeoutExpired:
        return 0, 0, "回归门禁超时（>%d 秒）" % timeout


def run_regression_gate(c, build_dir, test_files=None, change_files=None,
                        enforce_toggle=True):
    """Route 08: the permanent regression gate. Runs the shipped gate
    suite in an isolated workdir against the code AS IT WOULD BE AFTER
    THIS DEPLOY: the service's current src/ as base, overlaid with the
    REAL files under build_dir (a self-deploy overlays the whole tree;
    a partial build overlays only its files) -- never snippets.
    test_files: {name: content} (default: the shipped REGRESSION_SUITE
    files under src/tests/); change_files: the deployed file list, used
    only for the summary (the gate runs the whole suite regardless --
    it is small and deterministic). enforce_toggle: True (default) the
    E05 switch must be ON (the sandbox is the gate's isolation); False
    only for the deploy pipeline in checks_step, which is a safety gate
    like secret_scan and must not default to dormant. Before any test
    runs, the gate also runs check_repair_locks (base vs build): a
    candidate touching a locked target (budget caps, keys, permission
    table, emergency stop, deploy authorization, auto-deploy) fails
    here, regardless of the toggle. Returns
    {pass, passed, failed, evidence, workdir} and records the run in
    evolution_sandbox_runs. On a lock failure the dict also carries
    lock_violations and passed/failed are 0 (the suite did not run)."""
    if enforce_toggle:
        require_enabled(c, "E05")
    build_dir = Path(build_dir)
    if not build_dir.is_dir():
        raise ValueError("构建目录不存在：%s" % build_dir)
    code_root = _code_root(build_dir)
    suite = []
    if test_files is None:
        tests_dir = _src_dir() / "tests"
        for entry in REGRESSION_SUITE:
            p = tests_dir / entry["file"]
            if not p.is_file():
                raise ValueError("门禁测试文件缺失：%s" % p)
            suite.append((entry["file"], p.read_text(encoding="utf-8")))
    else:
        suite = list(test_files.items()) if isinstance(test_files, dict) else list(test_files)
    workdir = _sandbox_root() / ("gate-" + uuid.uuid4().hex[:12])
    workdir.mkdir(parents=True, exist_ok=True)
    # Base = the service's current src (unchanged modules keep working);
    # overlay = the build's code (the new version under test).
    _copy_tree(_src_dir(), workdir / "src")
    _copy_tree(code_root, workdir / "src")
    # Item 6 pipeline (2026-12-05): the fused layer lives outside
    # src/ (service root/fused), so the src-only overlay above drops
    # it -- a candidate's fused change would never reach the workdir.
    # Copy the service fused as base, then overlay the build's fused/
    # the same way, so a candidate's fused change is present for its
    # own tests to import by path. ONE_FUSED_DIR still points at
    # fake-fused (see _run_gate_pytest): the gate subprocess must never
    # call a real model, so the shipped suite keeps the stub.
    _service_fused = _src_dir().parent / "fused"
    if _service_fused.is_dir():
        _copy_tree(_service_fused, workdir / "fused")
    _build_fused = build_dir / "fused"
    if _build_fused.is_dir():
        _copy_tree(_build_fused, workdir / "fused")
    tests_dir = workdir / "tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    for name, content in suite:
        (tests_dir / name).write_text(content, encoding="utf-8")
    fixture = _gate_fixture_dir()
    if fixture.is_dir():
        _copy_tree(fixture, workdir / "fake-fused")
    # Self-repair locks (user order 2026-12-05): a candidate that touches
    # a locked target fails the gate BEFORE any test runs -- the lock is
    # enforced by code, not by review convention. Fail fast: no suite
    # run, the violation list is the evidence. The check runs regardless
    # of the E05 toggle (like secret_scan in checks_step, the gate must
    # not default to dormant).
    _locks = check_repair_locks(_src_dir(), code_root)
    _lock_violations = list(_locks["violations"])
    # Item 6 pipeline: the check above only sees code_root (build/src)
    # -- a build that also ships fused/ would smuggle a lock-touching
    # fused change past the gate. The fused layer is a repair target
    # like any src module, so check it too (service fused as base,
    # build fused as build); violations are prefixed fused/ so the
    # author can find the file. The lock RULES are unchanged -- only
    # the coverage matches the design's stated scope (any module).
    # Skipped when either side has no fused dir (old trees).
    if _build_fused.is_dir() and _service_fused.is_dir():
        _fused_locks = check_repair_locks(_service_fused, _build_fused)
        for _v in _fused_locks["violations"]:
            _v = dict(_v)
            _v["file"] = "fused/" + _v["file"]
            _lock_violations.append(_v)
    if _lock_violations:
        _lock_summary = {"kind": "regression_gate", "gate": True, "status": "fail",
                         "passed": 0, "failed": 0, "workdir": str(workdir),
                         "build_dir": str(build_dir), "base": "service src + build overlay",
                         "change_files": list(change_files or [])[:GATE_MAX_FILES],
                         "tests": [n for n, _ in suite],
                         "lock_violations": _lock_violations}
        _lock_ev = {"output": "修复锁拦截：候选改动触及受保护目标（预算/密钥/权限/急停/发布门禁），门禁拒绝，测试未运行。\n" + "\n".join(
            "%s: %s:%s: %s" % (v["rule"], v["file"], v["line"], v["detail"])
            for v in _lock_violations),
            "guard": "修复锁检查（base 与 build 的逐行比对）+ 隔离工作目录；无 OS 级隔离，结论以此为准。"}
        c.execute("INSERT INTO evolution_sandbox_runs(kind,workdir,status,summary_json,evidence_json) "
                  "VALUES (?,?,?,?,?)",
                  ("regression_gate", str(workdir), "fail",
                   json.dumps(_lock_summary, ensure_ascii=False), json.dumps(_lock_ev, ensure_ascii=False)))
        return {"pass": False, "passed": 0, "failed": 0,
                "evidence": _lock_ev["output"], "workdir": str(workdir),
                "lock_violations": _lock_violations}
    passed, failed, out = _run_gate_pytest(workdir)
    ok = failed == 0 and passed > 0
    summary = {"kind": "regression_gate", "gate": True, "status": "pass" if ok else "fail",
               "passed": passed, "failed": failed, "workdir": str(workdir),
               "build_dir": str(build_dir), "base": "service src + build overlay",
               "change_files": list(change_files or [])[:GATE_MAX_FILES],
               "tests": [n for n, _ in suite]}
    ev = {"output": out, "guard": "隔离工作目录 + fake-fused 夹具 + %ds 超时 + 子进程环境已 scrub（无生产 ONE_* 路径）；无 OS 级隔离，结论以此为准。" % GATE_TIMEOUT_S}
    c.execute("INSERT INTO evolution_sandbox_runs(kind,workdir,status,summary_json,evidence_json) "
              "VALUES (?,?,?,?,?)",
              ("regression_gate", str(workdir), "pass" if ok else "fail",
               json.dumps(summary, ensure_ascii=False), json.dumps(ev, ensure_ascii=False)))
    return {"pass": ok, "passed": passed, "failed": failed,
            "evidence": out, "workdir": str(workdir)}


def differential_diagnose(c, test_file, old_files, new_files):
    """Route 08: the old-vs-new differential diagnosis. Runs the SAME
    reproduction test in two isolated sandboxes -- once with the OLD
    file set overlaid, once with the NEW file set overlaid -- and
    compares. test_file: (name, content). old_files/new_files:
    {relative path: content} (missing files are written as nothing,
    i.e. the base code stands -- never faked). Returns
    {old, new, verdict, evidence} where old/new are 'pass'/'fail'/
    'error', and verdict is:
      new_regression  -- new fails, old passes: the new version's problem
                         (roll back + regression test);
      old_preexisting -- both fail: the old version's problem
                         (do NOT roll back, fix forward);
      data_env        -- both pass: not a code problem;
      inconclusive    -- the test itself errored on both sides.
    Requires the E05 switch ON. Zero model calls."""
    require_enabled(c, "E05")
    name, content = test_file
    base = _src_dir()
    results = {}
    evidence = {}
    for side, overlay in (("old", old_files or {}), ("new", new_files or {})):
        workdir = _sandbox_root() / ("diff-%s-" % side + uuid.uuid4().hex[:12])
        workdir.mkdir(parents=True, exist_ok=True)
        _copy_tree(base, workdir / "src")
        for rel, text in overlay.items():
            p = workdir / "src" / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        tests_dir = workdir / "tests"
        tests_dir.mkdir(parents=True, exist_ok=True)
        (tests_dir / name).write_text(content, encoding="utf-8")
        fixture = _gate_fixture_dir()
        if fixture.is_dir():
            _copy_tree(fixture, workdir / "fake-fused")
        passed, failed, out = _run_gate_pytest(workdir)
        if failed:
            results[side] = "fail"
        elif passed:
            results[side] = "pass"
        else:
            results[side] = "error"
        evidence[side] = out
        c.execute("INSERT INTO evolution_sandbox_runs(kind,workdir,status,summary_json,evidence_json) "
                  "VALUES (?,?,?,?,?)",
                  ("differential_%s" % side, str(workdir), results[side],
                   json.dumps({"kind": "differential", "side": side, "passed": passed,
                               "failed": failed, "workdir": str(workdir)}, ensure_ascii=False),
                   json.dumps({"output": out}, ensure_ascii=False)))
    old, new = results["old"], results["new"]
    if old == "error" and new == "error":
        verdict = "inconclusive"
    elif new == "fail" and old == "pass":
        verdict = "new_regression"
    elif new == "fail" and old == "fail":
        verdict = "old_preexisting"
    elif new == "pass" and old == "pass":
        verdict = "data_env"
    else:
        verdict = "inconclusive"
    return {"old": old, "new": new, "verdict": verdict, "evidence": evidence}
# ---------------------------------------------------------------- E07

def accept(c, project_id, task_id):
    """E07: independent acceptance of one deliverable. Reuses
    review.program_checks (program facts), conflict.check_eligibility
    (recusal by real model identity) and the deploy center's latest
    run status (evidence). Pass requires ALL THREE. A fail is
    reported as a fail, with the reasons."""
    task = c.execute("SELECT * FROM tasks WHERE id=? AND project_id=?",
                     (task_id, project_id)).fetchone()
    if not task:
        raise ValueError("任务 #%d 不在项目 #%d" % (task_id, project_id))
    task = dict(task)
    version = conflict.current_version(c, task_id)
    subs = rows(c, "SELECT * FROM review_records WHERE task_id=? AND verdict='submit' "
                   "ORDER BY id DESC LIMIT 2", (task_id,))
    evidence = subs[0]["evidence"] if subs else (task.get("result") or "")
    prev_evidence = subs[1]["evidence"] if len(subs) > 1 else None
    checks = review.program_checks(task, evidence, prev_evidence)
    failed_checks = [ch for ch in checks if not ch["pass"] and ch["name"] != "此前驳回次数"]
    reasons = []
    for ch in failed_checks:
        reasons.append("程序检查不通过：%s（%s）" % (ch["name"], ch["detail"]))
    # -- conflict: the actual reviewer of the latest verdict must be
    # eligible (not a participant, capable for the stage).
    latest = c.execute("SELECT * FROM review_records WHERE task_id=? AND verdict IN ('pass','fail') "
                       "ORDER BY id DESC LIMIT 1", (task_id,)).fetchone()
    conflict_ok = None
    if not latest:
        reasons.append("无审核记录：尚未经过任何一轮审核，无法独立验收。")
        conflict_ok = False
    else:
        holder = c.execute("SELECT model_id FROM employees WHERE dept=? AND position=? "
                           "AND state='primary'", (task["dept"], latest["reviewer"])).fetchone()
        if not holder or not holder["model_id"]:
            reasons.append("审核人 %s 未绑定真实模型身份，无法判定回避。" % (latest["reviewer"] or "（空）"))
            conflict_ok = False
        else:
            elig = conflict.check_eligibility(c, task_id, version, holder["model_id"],
                                              log=False, dept=task["dept"],
                                              stage=latest["stage"], position=latest["reviewer"])
            conflict_ok = bool(elig.get("eligible"))
            if not conflict_ok:
                reasons.append("审核回避/资格不通过：%s" % elig.get("reason"))
    # -- deploy: the latest deploy run for the project must have succeeded.
    run = c.execute("SELECT * FROM deploy_runs WHERE project_id=? ORDER BY id DESC LIMIT 1",
                    (project_id,)).fetchone()
    deploy_ok = bool(run and run["status"] == "success")
    if not run:
        reasons.append("无部署记录：交付物未经过部署中心。")
    elif run["status"] != "success":
        reasons.append("最近一次部署运行 #%d 状态是 %s，未成功。" % (run["id"], run["status"]))
    verdict = "pass" if (not failed_checks and conflict_ok and deploy_ok) else "fail"
    summary = {"verdict": verdict, "task_id": task_id, "project_id": project_id,
               "version": version, "checks_failed": len(failed_checks),
               "conflict_ok": conflict_ok, "deploy_ok": deploy_ok}
    row = _store_audit(c, "E07", summary, reasons)
    return {"engine": "E07", "name": ENGINES["E07"]["name"], "audit_id": row["id"],
            "created": row["created"], "summary": summary, "verdict": verdict,
            "reasons": reasons,
            "checks": checks,
            "evidence_used": (evidence or "")[:500]}


# ---------------------------------------------------------------- E08

def _manifest_for_dir(root, limit=GATE_MAX_FILES):
    """{relative path: md5} for every file under root (sorted, capped).
    Route 09: __pycache__ trees and *.bak / *.pyc files are excluded --
    the manifest lists source only (route 08's list was noisy with
    compiled caches and backup files). Unreadable files are recorded
    as "<缺失>" -- never faked, never fatal."""
    import hashlib
    root = Path(root)
    out = {}
    if not root.exists():
        return out
    files = sorted(p for p in root.rglob("*") if p.is_file())
    for p in files:
        if "__pycache__" in p.parts:
            continue
        if p.name.endswith(".bak") or p.name.endswith(".pyc"):
            continue
        rel = str(p.relative_to(root))
        try:
            out[rel] = hashlib.md5(p.read_bytes()).hexdigest()
        except Exception:
            out[rel] = "<缺失>"
        if len(out) >= limit:
            break
    return out


def _manifest_for_files(build_dir, relpaths):
    """{relative path: md5} for the listed files under build_dir.
    Missing files are recorded as "<缺失>" (honest: the T8 lesson --
    a partial backup does not contain every file)."""
    import hashlib
    out = {}
    base = Path(build_dir)
    for rel in relpaths or []:
        p = base / rel
        try:
            out[rel] = hashlib.md5(p.read_bytes()).hexdigest() if p.is_file() else "<缺失>"
        except Exception:
            out[rel] = "<缺失>"
    return out


def record_version(c, project_id, version, target_id, deploy_run_id, note="",
                   manifest=None, verified=0, enforce_toggle=True):
    """E08: record a version. Only a SUCCESSFUL deploy run may be
    recorded (a failed run is not a version). Requires the switch ON.
    Route 08: the version carries a file-md5 manifest (so a rollback
    target can be checked file by file) and a verified flag (1 only
    after acceptance passed). Recording the same deploy_run_id twice
    is an idempotent no-op returning the existing row. enforce_toggle:
    False only for the deploy pipeline's auto-record hook
    (record_deploy_version) -- the pipeline is the authority, like
    the regression gate in checks_step; a version table that stays
    empty while E08 defaults OFF would make version management nominal."""
    if enforce_toggle:
        require_enabled(c, "E08")
    if not VERSION_RE.match((version or "").strip()):
        raise ValueError("版本号格式不对：用 v19 / 2.0 / v2.0.1 / 20261201-002414 这类格式")
    version = (version or "").strip()
    target = c.execute("SELECT * FROM deploy_targets WHERE id=? AND project_id=?",
                       (target_id, project_id)).fetchone()
    if not target:
        raise ValueError("部署目标 #%d 不在项目 #%d" % (target_id, project_id))
    run = c.execute("SELECT * FROM deploy_runs WHERE id=? AND project_id=?",
                    (deploy_run_id, project_id)).fetchone()
    if not run:
        raise ValueError("部署运行 #%d 不在项目 #%d" % (deploy_run_id, project_id))
    if run["status"] != "success":
        raise ValueError("部署运行 #%d 状态是 %s，未成功，不能记为版本" % (deploy_run_id, run["status"]))
    existing = c.execute("SELECT * FROM evolution_versions WHERE deploy_run_id=?",
                         (deploy_run_id,)).fetchone()
    if existing:
        return dict(existing)
    manifest = manifest or {}
    if not isinstance(manifest, dict):
        raise ValueError("manifest 须是 {相对路径: md5} 的 dict")
    if not manifest:
        note = (note or "") + "（未记录文件清单）"
    c.execute("INSERT INTO evolution_versions(project_id,version,target_id,deploy_run_id,note,manifest_json,verified) "
              "VALUES (?,?,?,?,?,?,?)",
              (project_id, version, target_id, deploy_run_id, note or "",
               json.dumps(manifest, ensure_ascii=False), 1 if verified else 0))
    row = c.execute("SELECT * FROM evolution_versions WHERE id=?", (c.execute("SELECT last_insert_rowid()").fetchone()[0],)).fetchone()
    return dict(row)


def mark_verified(c, version_id, evidence=""):
    """Mark a recorded version verified (acceptance passed). Only a
    version whose deploy run succeeded can be marked; the evidence is
    appended to the note so the claim stays checkable. Item 5 (F10):
    a version with NO file manifest cannot be marked verified -- an
    empty manifest verifies vacuously (zero files to check) and would
    otherwise become a rollback target no one can check."""
    row = c.execute("SELECT * FROM evolution_versions WHERE id=?", (version_id,)).fetchone()
    if not row:
        raise ValueError("版本 #%d 不存在" % version_id)
    run = c.execute("SELECT * FROM deploy_runs WHERE id=?", (row["deploy_run_id"],)).fetchone()
    if not run or run["status"] != "success":
        raise ValueError("版本 #%d 的部署运行未成功，不能标记已验证" % version_id)
    try:
        manifest = json.loads(row["manifest_json"] or "{}")
    except Exception:
        manifest = {}
    if not manifest:
        raise ValueError("版本 #%d 未记录文件清单，不能标记已验证（先补清单；空清单核对恒过，不能作回滚目标）" % version_id)
    note = (row["note"] or "") + "\n[验证] %s" % (evidence or "验收通过")[:500]
    c.execute("UPDATE evolution_versions SET verified=1, note=? WHERE id=?",
              (note, version_id))
    return dict(c.execute("SELECT * FROM evolution_versions WHERE id=?", (version_id,)).fetchone())


def last_good_version(c, project_id):
    """The rollback target: the latest VERIFIED version of the project.
    Returns (row or None, reason). An unverified version is never
    returned as a rollback target -- list_versions() shows it instead."""
    row = c.execute("SELECT * FROM evolution_versions WHERE project_id=? AND verified=1 "
                    "ORDER BY id DESC LIMIT 1", (project_id,)).fetchone()
    if row:
        return dict(row), ""
    any_row = c.execute("SELECT COUNT(*) FROM evolution_versions WHERE project_id=?",
                        (project_id,)).fetchone()[0]
    if any_row:
        return None, "有 %d 个已记录版本，但无一通过验证，不能定回滚目标" % any_row
    return None, "项目 #%d 无任何已记录版本" % project_id


def record_deploy_version(c, run_id, src_root=None):
    """Auto-record hook for deploy.py (both success paths). Never raises:
    returns (True, row) on success, (False, reason) otherwise. The
    manifest is computed from the deployed files -- kind='self' hashes
    the whole src tree under ONE_OS_ROOT (or src_root); other kinds hash
    the build file list from the run's evidence (missing files recorded
    as "<缺失>", never faked)."""
    try:
        run = c.execute("SELECT * FROM deploy_runs WHERE id=?", (run_id,)).fetchone()
        if not run:
            return False, "部署运行 #%d 不存在" % run_id
        if run["status"] != "success":
            return False, "部署运行 #%d 状态是 %s，未成功，不记版本" % (run_id, run["status"])
        target = c.execute("SELECT * FROM deploy_targets WHERE id=?", (run["target_id"],)).fetchone()
        if not target:
            return False, "部署目标 #%d 不存在" % run["target_id"]
        evidence = {}
        try:
            evidence = json.loads(run["evidence_json"] or "{}")
        except Exception:
            evidence = {}
        if target["kind"] == "self":
            root = Path(src_root or os.getenv("ONE_OS_ROOT", "/root/one-os")) / "src"
            manifest = _manifest_for_dir(root)
        else:
            build_dir = Path(evidence.get("target_path", "") or "") / "build"
            files = evidence.get("files") or []
            if files:
                manifest = _manifest_for_files(build_dir, files)
            else:
                # 自部署的启动检查 finalize 时不写 files（deliver 步未走 _execute）；
                # 无清单时对整个 build 目录取 md5，缺失记 <缺失>，不伪造。
                manifest = _manifest_for_dir(build_dir)
        row = record_version(c, run["project_id"], run["version"] or "v?",
                             target["id"], run["id"], note="部署成功自动记版",
                             manifest=manifest, verified=0, enforce_toggle=False)
        return True, row
    except Exception as e:
        return False, "自动记版失败：%s" % e
def list_versions(c, project_id):
    out = []
    for r in rows(c, "SELECT v.*, t.name AS target_name, t.slug AS target_slug, "
                    "r2.status AS run_status FROM evolution_versions v "
                    "LEFT JOIN deploy_targets t ON t.id=v.target_id "
                    "LEFT JOIN deploy_runs r2 ON r2.id=v.deploy_run_id "
                    "WHERE v.project_id=? ORDER BY v.id DESC LIMIT 100", (project_id,)):
        out.append(dict(r))
    return {"project_id": project_id, "versions": out}


# ---------------------------------------------------------------- 故障记录（路线 08）

def _failure_sections(problem, solution, evidence, strikes):
    """The 9 fixed iteration_records section keys, filled for an
    auto-recorded failure. No new keys are ever invented."""
    return {
        "问题": problem,
        "解决": solution or "待处理",
        "解决方案": solution or "待处理",
        "测试方法": "自动记录（系统）",
        "测试遇到的问题": (evidence or "")[:1000],
        "解决方法": "待处理" if not solution else solution,
        "最后结果": "未解决",
        "上线后问题": ("重复出现 %d 次" % strikes) if strikes > 1 else "",
        "上线后最后结果": "待验证",
    }


def _strike_count(sections_json):
    """Strikes encoded in a record's sections ("上线后问题" holds the
    count). Unparseable / missing counts as 1 -- the record exists, so
    the failure was seen at least once. Shared by record_failure (bump)
    and failure_strikes (read) so the two can never drift apart."""
    try:
        sections = json.loads(sections_json or "{}")
    except Exception:
        return 1
    m = re.search(r"(\d+)", sections.get("上线后问题", "") or "")
    return int(m.group(1)) if m else 1


def record_failure(c, category, title, problem, solution="", evidence="",
                   source="system", version=None, version_no=None):
    """Route 08: auto-record a real failure into iteration_records.
    Same failure (same category + title) recurring does NOT
    insert a duplicate: the open record's strike count goes up by one
    and its evidence is refreshed. At FAILURE_STRIKE_LIMIT (3) the
    record says so in plain text ("已达 3 次：停下换方案") and the
    return carries stop=True -- the anti-loop mechanism. Returns
    {id, strikes, stop}.
    Item 5 follow-up (2026-12-05): the key is (category, title) ONLY.
    Version was dropped: the old key (version, category, title) reset
    strikes on every deploy, so the same cause failing across versions
    never accumulated (v78 probe: runs 79/80/81/82/91 all strikes 0).
    version/version_no are still stamped on INSERT (first-seen release,
    informational) and still accepted as parameters for caller
    compatibility, but they no longer identify the failure; the
    UNIQUE(version, category, title) constraint can therefore never
    fire on a same-title insert, because the lookup below finds any
    existing row for the (category, title) first. Unreadable release
    still raises ValueError and the caller must pass them explicitly
    or catch it."""
    if version is None or version_no is None:
        version, version_no = _current_release()
    strikes = 1
    existing = c.execute(
        "SELECT * FROM iteration_records WHERE category=? AND title=? "
        "ORDER BY id DESC LIMIT 1",
        (category, title)).fetchone()
    if existing and existing['status'] == 'resolved':
        # 同一失败在已解决后又出现：重新打开（不违反 UNIQUE 约束），
        # 打击计数从 1 起，不继承已解决那轮的计数。
        sections = _failure_sections(problem, solution, evidence, 1)
        c.execute("UPDATE iteration_records SET status='open', sections_json=? WHERE id=?",
                  (json.dumps(sections, ensure_ascii=False), existing['id']))
        return {"id": existing['id'], "strikes": 1, "stop": False}
    if existing:
        row = dict(existing)
        prev = _strike_count(row["sections_json"])
        strikes = prev + 1
        sections = json.loads(row["sections_json"] or "{}") if row["sections_json"] else {}
        if not isinstance(sections, dict):
            sections = {}
        sections.update(_failure_sections(problem, solution, evidence, strikes))
        if strikes >= FAILURE_STRIKE_LIMIT:
            sections["上线后问题"] = ("已达 %d 次：停下换方案（防卡死：同一问题失败 %d 次，"
                                      "不再原样重跑）" % (strikes, FAILURE_STRIKE_LIMIT))
        c.execute("UPDATE iteration_records SET sections_json=? WHERE id=?",
                  (json.dumps(sections, ensure_ascii=False), row["id"]))
        return {"id": row["id"], "strikes": strikes,
                "stop": strikes >= FAILURE_STRIKE_LIMIT}
    sections = _failure_sections(problem, solution, evidence, strikes)
    c.execute("INSERT INTO iteration_records(version,version_no,category,title,kind,status,sections_json,source) "
              "VALUES (?,?,?,?,'问题','open',?,?)",
              (version, version_no, category, title,
               json.dumps(sections, ensure_ascii=False), source))
    row = c.execute("SELECT * FROM iteration_records WHERE id=?",
                    (c.execute("SELECT last_insert_rowid()").fetchone()[0],)).fetchone()
    return {"id": row["id"], "strikes": 1, "stop": False}


def failure_strikes(c, version, category, title):
    """How many times this failure has been recorded (open record).
    Item 5 follow-up (2026-12-05): `version` is accepted for caller
    compatibility (main.py's GET /api/evolution/e02/strikes passes it)
    but IGNORED -- the strike key is (category, title), so strikes
    survive deploys. When several open rows share the key (legacy
    per-version duplicates, impossible for rows written after this
    change), the highest count wins (fail closed)."""
    rows_ = c.execute(
        "SELECT sections_json FROM iteration_records "
        "WHERE category=? AND title=? AND status='open'",
        (category, title)).fetchall()
    if not rows_:
        return 0
    return max(_strike_count(r["sections_json"]) for r in rows_)


def should_stop(c, version, category, title):
    """Anti-loop query: has this failure already hit the strike limit?
    Item 5 follow-up: `version` is ignored (see failure_strikes) --
    the driver gate (check_dispatch_allowed) and the rollback guard
    consult this before retrying the same thing."""
    return failure_strikes(c, version, category, title) >= FAILURE_STRIKE_LIMIT


# The dispatch-run failure kinds the pre-dispatch gate watches. The
# dispatch finish hook only records these two (dispatch.py); an
# 'interrupted' run writes no strike row, so there is nothing to gate on.
DISPATCH_FAILURE_STATUSES = ("failed", "stopped_budget")


# v92 item 1: graded N4 allow. A dispatch whose instruction carries one
# of these markers is an INDEPENDENT diagnosis/repair task (a new task,
# not a retry of the original failed task) and is allowed through the
# gate inside controlled budget/permissions. A plain retry of the same
# failed task carries no marker and stays blocked. The markers are
# checked on the instruction text by create_dispatch; resumes always
# pass allow_diagnosis=False (a resume IS a retry by definition).
DIAGNOSIS_MARKERS = ("[独立诊断]", "[维修]", "[根因诊断]")


def is_diagnosis_instruction(instruction):
    """True when the instruction marks an independent diagnosis/repair
    task (new task, not a retry of the original failed task)."""
    if not instruction:
        return False
    return any(m in instruction for m in DIAGNOSIS_MARKERS)


def _ensure_fix_verifications(c):
    c.execute("CREATE TABLE IF NOT EXISTS fix_verifications("
              "id INTEGER PRIMARY KEY, record_id INTEGER NOT NULL, "
              "evidence TEXT DEFAULT '', verified_at TEXT DEFAULT CURRENT_TIMESTAMP)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_fix_verifications_record "
              "ON fix_verifications(record_id)")


def record_fix_verified(c, record_id, evidence=""):
    """Record that the root cause behind iteration_records#record_id
    has been independently verified as fixed (evidence = test output /
    gate summary). Once recorded, the N4 gate stops blocking retries
    of the original task -- the fix is verified, so the retry is no
    longer a blind repeat. Callers: the candidate acceptance gate
    (dispatch._run_candidate_acceptance_gate) when a self-repair
    candidate passes and its instruction names the record. Never
    deletes or edits the strike record itself."""
    _ensure_fix_verifications(c)
    c.execute("INSERT INTO fix_verifications(record_id, evidence) VALUES (?,?)",
              (int(record_id), (evidence or "")[:2000]))
    return c.execute("SELECT last_insert_rowid()").fetchone()[0]


def is_fix_verified(c, record_id):
    """True when a verified fix has been recorded for this strike record."""
    try:
        _ensure_fix_verifications(c)
        row = c.execute("SELECT id FROM fix_verifications WHERE record_id=? LIMIT 1",
                        (int(record_id),)).fetchone()
        return bool(row)
    except Exception:
        return False


def dispatch_stopped_reason(c, allow_diagnosis=False):
    """Pre-dispatch anti-loop probe (N4, item 5 follow-up, 2026-12-05).
    Returns the human-readable stop reason when a dispatch failure has
    already hit the 3-strike limit, else None. Read-only: it never
    writes a strike, a record or an event -- the refusal's audit row is
    the 3-strike iteration record itself (it already says in plain
    text "已达 3 次：停下换方案").
    v92 item 1 (graded allow): when allow_diagnosis is True the
    dispatch is an independent diagnosis/repair task, not a retry, so
    the gate lets it through. A strike record whose root cause has an
    independently verified fix (fix_verifications) also stops blocking
    retries -- the fix is verified, the retry is no longer blind. The
    strike counting and the 3-strike limit are unchanged."""
    if allow_diagnosis:
        return None
    for status in DISPATCH_FAILURE_STATUSES:
        title = dispatch_failure_title(status)
        if should_stop(c, None, "部门执行", title):
            row = c.execute(
                "SELECT id FROM iteration_records WHERE category=? AND title=? "
                "AND status='open' ORDER BY id DESC LIMIT 1",
                ("部门执行", title)).fetchone()
            if row and is_fix_verified(c, row["id"]):
                continue
            rec = ("记录 #%d" % row["id"]) if row else "（记录未找到）"
            return ("同一派单失败已达 3 次（部门执行 / %s，%s）：停下换方案——"
                    "先在 iteration_records 里处理该记录（标记已解决或改方案），再派单"
                    % (title, rec))
    return None


def check_dispatch_allowed(c, allow_diagnosis=False):
    """Pre-dispatch / pre-resume anti-loop gate (N4, item 5 follow-up).
    Raises ValueError naming the 3-strike record when a dispatch
    failure has hit the strike limit; returns None when clear.
    v92 item 1: allow_diagnosis=True lets an independent
    diagnosis/repair dispatch through (create_dispatch sets it from
    the instruction markers); resumes always pass False.
    Callers: dispatch.create_dispatch (before any project/run row is
    created -- same shape as the emergency-stop gate, so the endpoint
    maps the refusal to 422 and the chat path persists it as an
    event + message row); Area 2's resume_dispatch MUST call this
    before flipping a run back to running (that function does not
    exist in v78 -- the wiring point is a merge-time one-liner, see
    the Item 5 follow-up report; the helper's contract is pinned by
    test_n4_* in test_item5_evolution_wiring.py).
    A refused dispatch creates NO project/run row and NO orphan tasks
    (same as a refused emergency-stop dispatch). It is NOT a silent
    skip: the refusal is explicit three ways -- the 422 / error text
    naming the record, the 3-strike iteration record itself (the audit
    row, written when the 3rd strike landed), and on the chat path
    main.py's existing ValueError handling (chat_jobs 'failed' row +
    message + '聊天派单被拒：…' event row)."""
    reason = dispatch_stopped_reason(c, allow_diagnosis=allow_diagnosis)
    if reason is not None:
        raise ValueError(reason)
    return None


def sync_failures(c, version=None, version_no=None):
    """Sweep detect_failures() and record every failure not yet
    recorded (signature kind#ref_id -> title). Returns
    {recorded, already_known, stopped}. Manual trigger (endpoint);
    the direct hooks in deploy.py / dispatch.py cover the live paths."""
    if version is None or version_no is None:
        version, version_no = _current_release()
    recorded = already = 0
    stopped = []
    for f in detect_failures(c):
        if f["kind"] == "dispatch_run":
            # Same canonical title as the dispatch hook (F5): a sync
            # must recognise the hook's row as already known, not
            # re-record it under a different title.
            title = dispatch_failure_title(f.get("status"))
        else:
            title = "%s #%d：%s" % ({"dispatch_run": "派单轮次", "task": "任务",
                                     "deploy_run": "部署运行", "review_test": "自动化测试",
                                     "stale_assignment": "占用泄漏"}.get(f["kind"], f["kind"]),
                                    f["ref_id"], f["diagnosis"])
        category = {"dispatch_run": "部门执行", "task": "部门执行",
                    "deploy_run": "部署/上线", "review_test": "测试",
                    "stale_assignment": "部门执行"}.get(f["kind"], "系统")
        before = failure_strikes(c, version, category, title)
        if before:
            # Already recorded: a reconciliation sweep must NOT count
            # as a new sighting. The old code called record_failure
            # unconditionally, so every sync bumped strikes -- two
            # syncs alone could push a failure to the 3-strike stop.
            # (Item 5 / F5.) The stop list still reports records
            # already at the limit.
            already += 1
            if before >= FAILURE_STRIKE_LIMIT:
                stopped.append(title)
            continue
        res = record_failure(c, category, title, f["summary"],
                             solution=f["suggestion"], evidence=f["evidence"],
                             source="system", version=version, version_no=version_no)
        recorded += 1
        if res["stop"]:
            stopped.append(title)
    return {"recorded": recorded, "already_known": already, "stopped": stopped}


# ---------------------------------------------------------------- 规则版本库（路线 08）

def snapshot_rule(c, rule_id, changed_by="", reason="", supersedes_rule_id=None):
    """Snapshot a rule row's current body as a new version. Returns the
    version row. Any rule can be snapshotted; the main.py hook only
    fires for enforced rules (descriptive text is not executed).
    supersedes_rule_id: the rule this version replaces (the main.py
    hook passes the previous latest enforced rule id); when omitted,
    the previous version's value is carried forward."""
    row = c.execute("SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone()
    if not row:
        raise ValueError("规则 #%d 不存在" % rule_id)
    row = dict(row)
    if supersedes_rule_id is None:
        prev = c.execute("SELECT supersedes_rule_id FROM rule_versions WHERE rule_id=? "
                         "ORDER BY version_no DESC LIMIT 1", (rule_id,)).fetchone()
        supersedes_rule_id = prev[0] if prev else None
    nxt = c.execute("SELECT COALESCE(MAX(version_no),0)+1 FROM rule_versions WHERE rule_id=?",
                    (rule_id,)).fetchone()[0]
    c.execute("INSERT INTO rule_versions(rule_id,version_no,body,kind,changed_by,supersedes_rule_id) "
              "VALUES (?,?,?,?,?,?)",
              (rule_id, nxt, row["body"], row.get("kind") or "enforced",
               changed_by, supersedes_rule_id))
    vrow = c.execute("SELECT * FROM rule_versions WHERE id=?",
                     (c.execute("SELECT last_insert_rowid()").fetchone()[0],)).fetchone()
    return dict(vrow)


def list_rule_versions(c, rule_id):
    """All versions of one rule, newest first."""
    return {"rule_id": rule_id,
            "versions": [dict(r) for r in rows(
                c, "SELECT * FROM rule_versions WHERE rule_id=? ORDER BY version_no DESC",
                (rule_id,))]}


def rollback_rule(c, rule_id, version_no, changed_by=""):
    """Restore an enforced rule to a snapshotted version. The API is
    append-only, so rollback INSERTs a new rules row with the old body
    (kind preserved) after snapshotting the current body first -- the
    rollback itself stays recoverable. Descriptive rows are refused
    with a plain reason (they are not executed rules). Returns the new
    rule id."""
    row = c.execute("SELECT * FROM rules WHERE id=?", (rule_id,)).fetchone()
    if not row:
        raise ValueError("规则 #%d 不存在" % rule_id)
    if (row["kind"] or "") != "enforced":
        raise ValueError("规则 #%d 是 descriptive 描述文字，不是执行规则，不进版本库" % rule_id)
    ver = c.execute("SELECT * FROM rule_versions WHERE rule_id=? AND version_no=?",
                    (rule_id, version_no)).fetchone()
    if not ver:
        raise ValueError("规则 #%d 没有版本 %s" % (rule_id, version_no))
    snapshot_rule(c, rule_id, changed_by=changed_by, reason="回滚前快照")
    cur = c.execute("INSERT INTO rules(body,kind) VALUES (?,?)",
                    (ver["body"], ver["kind"]))
    new_id = cur.lastrowid
    c.execute("INSERT INTO rule_versions(rule_id,version_no,body,kind,changed_by,supersedes_rule_id) "
              "VALUES (?,?,?,?,?,?)",
              (new_id, 1, ver["body"], ver["kind"], changed_by, rule_id))
    return {"rule_id": new_id, "restored_from_version": version_no,
            "restored_from_rule": rule_id}


# ---------------------------------------------------------------- 部署后判定（路线 08）

def post_deploy_check(c, project_id, deploy_run_id, reproduction=None,
                      probe=True, enforce_toggle=True):
    """Route 08: decide the post-deploy branch. DECIDES ONLY -- it
    never executes a rollback (route 09's execute_auto_rollback does).
    reproduction: optional {test_file: (name, content), old_files: {...},
    new_files: {...}} for the differential diagnosis (old files from the
    backup point, new files from current src). probe: run the post-deploy
    health/business probes after the gate (route 09); enforce_toggle:
    True (default, the manual endpoint) the E05 switch must be ON for
    the gate; False only for the deploy pipeline's auto path
    (auto_post_deploy), the same rule as checks_step.
    Branches (approved 2026-12-02 ~22:28):
      ok               -- regression gate passed AND probes passed;
      rollback         -- gate failed + new_regression, or probes failed
                          on the new deployment (target: last_good_version);
      fix_forward      -- gate failed + old_preexisting: do NOT roll
                          back, fix forward on the new version;
      investigate_data -- gate failed + both pass: not a code problem;
      needs_reproduction -- no reproduction could be made: cannot
                          distinguish (auto-generation attempted first).
                          Only when the gate COLLECTED tests: a gate
                          that collected nothing is NOT this branch.
      needs_human_review -- FAIL-CLOSED human review: the gate never
                          produced a result (no build dir / gate error)
                          or collected zero tests (0 passed / 0 failed,
                          e.g. collection failed on a mixed-version
                          tree). No reproduction is attempted (there is
                          nothing to map) and nothing auto-remediates;
                          a human reads the gate output. Item 5
                          follow-up (2026-12-05, F9): deploy run #2
                          went needs_reproduction on exactly this input
                          and generate_reproduction could not map
                          tests/test_regression_gate.py -- a dead end.
    The decision is written to evolution_audits (E07); a non-ok branch
    is also recorded as a failure in iteration_records."""
    run = c.execute("SELECT * FROM deploy_runs WHERE id=? AND project_id=?",
                    (deploy_run_id, project_id)).fetchone()
    if not run:
        raise ValueError("部署运行 #%d 不在项目 #%d" % (deploy_run_id, project_id))
    if run["status"] != "success":
        return {"branch": "not_deployed",
                "reason": "部署运行 #%d 状态是 %s，未成功，无部署后判定" % (deploy_run_id, run["status"])}
    evidence = {}
    try:
        evidence = json.loads(run["evidence_json"] or "{}")
    except Exception:
        evidence = {}
    # 自部署由启动检查 finalize，deliver 步未走 _execute，evidence 里没有
    # target_path（8138 运行 #5 实测）；兜底读部署目标行的 target_path。
    # 两种来源都没有时才诚实报门禁无法运行。
    target_path = evidence.get("target_path") or ""
    if not target_path:
        trow = c.execute("SELECT target_path FROM deploy_targets WHERE id=?",
                         (run["target_id"],)).fetchone()
        target_path = trow["target_path"] if trow else ""
    build_dir = Path(target_path) / "build"
    gate = None
    gate_error = ""
    try:
        if build_dir.is_dir():
            gate = run_regression_gate(c, build_dir, enforce_toggle=enforce_toggle)
        else:
            gate_error = "构建目录不存在：%s，门禁无法运行" % build_dir
    except Exception as e:
        gate_error = "门禁运行失败：%s" % e
    if gate is None:
        # F9 (item 5 follow-up): the gate never produced a result -- no
        # build dir, or the gate itself raised. There is nothing to
        # reproduce and nothing to map, so this is fail-closed human
        # review, never needs_reproduction (which would send a human
        # down the reproduction path with no gate output to work from).
        branch, reason = "needs_human_review", gate_error or "门禁未运行"
        summary = {"branch": branch, "deploy_run_id": deploy_run_id,
                   "project_id": project_id, "gate": None, "reason": reason}
        _store_audit(c, "E07", summary, [reason])
        record_failure(c, "部署/上线", "部署运行 #%d 部署后判定：%s" % (deploy_run_id, branch),
                       reason, evidence=(gate_error or "")[:1000], source="system")
        return summary
    # Route 09: probes run whether the gate passed or failed. A passing
    # gate does not prove the live service works (verify_step only
    # checks GET / 200); a failing gate still gets probe evidence.
    probes = None
    if probe:
        try:
            probes = run_post_deploy_probes(c, project_id, deploy_run_id)
        except Exception as e:
            probes = {"ok": False, "probes": [],
                      "reason": "探针运行失败：%s" % e}
    if gate["pass"]:
        if probes is not None and not probes.get("ok"):
            failed = [p["name"] for p in probes.get("probes", []) if not p.get("ok")]
            target, why = last_good_version(c, project_id)
            if target:
                branch = "rollback"
                reason = ("门禁通过但部署后探针失败（%s）；新部署的服务本身有问题，"
                          "回滚到 %s" % ("、".join(failed) or probes.get("reason", "探针失败"),
                                        target["version"]))
                summary = {"branch": branch, "deploy_run_id": deploy_run_id,
                           "project_id": project_id,
                           "gate": {"passed": gate["passed"], "failed": gate["failed"]},
                           "probes": probes, "target": target, "reason": reason}
            else:
                branch = "needs_reproduction"
                reason = ("门禁通过但部署后探针失败（%s），且无已验证版本可回滚，"
                          "需人工看证据" % ("、".join(failed) or probes.get("reason", "探针失败")))
                summary = {"branch": branch, "deploy_run_id": deploy_run_id,
                           "project_id": project_id,
                           "gate": {"passed": gate["passed"], "failed": gate["failed"]},
                           "probes": probes, "reason": reason}
            _store_audit(c, "E07", summary, [reason])
            record_failure(c, "部署/上线", "部署运行 #%d 部署后判定：%s" % (deploy_run_id, branch),
                           reason, evidence=json.dumps(probes, ensure_ascii=False)[:1000],
                           source="system")
            return summary
        summary = {"branch": "ok", "deploy_run_id": deploy_run_id,
                   "project_id": project_id,
                   "gate": {"passed": gate["passed"], "failed": gate["failed"]},
                   "reason": "回归门禁通过（%d 项），部署后无异常" % gate["passed"]}
        if probes is not None:
            summary["probes"] = probes
        _store_audit(c, "E07", summary, [])
        return summary
    if gate["passed"] == 0 and gate["failed"] == 0:
        # F9 (item 5 follow-up): the gate collected NOTHING -- pytest
        # collection failed (deploy run #2: mixed-version tree, 0 passed
        # / 0 failed). There are no failed test names for
        # generate_reproduction to map, so the reproduction path is a
        # dead end by construction: do NOT call it, do NOT route to
        # needs_reproduction. Fail closed to human review with the gate
        # output attached; a human reads why collection failed. A real
        # gate run always collects >0 tests (the shipped suite has 16),
        # so 0/0 is a collection failure, never a "no failures" pass --
        # and run_regression_gate already refuses 0/0 as a pass.
        reason = ("回归门禁未收集到任何测试（0 通过 / 0 失败），疑似收集失败"
                  "（如混合版本树），无法判定，需人工看门禁输出：%s"
                  % (gate.get("evidence") or "")[:500])
        summary = {"branch": "needs_human_review", "deploy_run_id": deploy_run_id,
                   "project_id": project_id,
                   "gate": {"passed": 0, "failed": 0},
                   "reason": reason}
        if probes is not None:
            summary["probes"] = probes
        _store_audit(c, "E07", summary, [reason])
        record_failure(c, "部署/上线", "部署运行 #%d 部署后判定：%s" % (deploy_run_id, "needs_human_review"),
                       reason, evidence=gate["evidence"][:1000], source="system")
        return summary
    if not reproduction:
        # Route 09: try to auto-generate the reproduction from the
        # failed gate items before giving up with needs_reproduction.
        gen = generate_reproduction(c, project_id, deploy_run_id, gate=gate)
        if gen.get("ok"):
            reproduction = {"test_file": gen["test_file"],
                            "old_files": gen["old_files"],
                            "new_files": gen["new_files"]}
        else:
            summary = {"branch": "needs_reproduction", "deploy_run_id": deploy_run_id,
                       "project_id": project_id,
                       "gate": {"passed": gate["passed"], "failed": gate["failed"]},
                       "reason": "回归门禁失败（%d 项），复现测试自动生成失败（%s），无法判定是新版本问题还是旧版本老问题"
                                 % (gate["failed"], gen.get("reason", "未知原因"))}
            if probes is not None:
                summary["probes"] = probes
            _store_audit(c, "E07", summary, [summary["reason"]])
            record_failure(c, "部署/上线", "部署运行 #%d 门禁失败待判定" % deploy_run_id,
                           summary["reason"], evidence=gate["evidence"][:1000], source="system")
            return summary
    diag = differential_diagnose(c, reproduction["test_file"],
                                 reproduction.get("old_files") or {},
                                 reproduction.get("new_files") or {})
    verdict = diag["verdict"]
    if verdict == "new_regression":
        target, why = last_good_version(c, project_id)
        branch, reason = "rollback", ("新版本问题：复现测试新坏旧好；回滚到 %s"
                                      % (target["version"] if target else "无已验证版本（%s）" % why))
        summary = {"branch": branch, "deploy_run_id": deploy_run_id,
                   "project_id": project_id,
                   "gate": {"passed": gate["passed"], "failed": gate["failed"]},
                   "diagnosis": verdict,
                   "target": target, "reason": reason}
    elif verdict == "old_preexisting":
        branch, reason = "fix_forward", "旧版本老问题：复现测试两边都坏，不回滚，留在新版本上修"
        summary = {"branch": branch, "deploy_run_id": deploy_run_id,
                   "project_id": project_id,
                   "gate": {"passed": gate["passed"], "failed": gate["failed"]},
                   "diagnosis": verdict, "reason": reason}
    elif verdict == "data_env":
        branch, reason = "investigate_data", "不是代码问题：复现测试两边都好，查数据或环境"
        summary = {"branch": branch, "deploy_run_id": deploy_run_id,
                   "project_id": project_id,
                   "gate": {"passed": gate["passed"], "failed": gate["failed"]},
                   "diagnosis": verdict, "reason": reason}
    else:
        branch, reason = "needs_reproduction", "差分诊断无结论（复现测试本身起不来），需人工看证据"
        summary = {"branch": branch, "deploy_run_id": deploy_run_id,
                   "project_id": project_id,
                   "gate": {"passed": gate["passed"], "failed": gate["failed"]},
                   "diagnosis": verdict, "reason": reason}
    if probes is not None:
        summary["probes"] = probes
    _store_audit(c, "E07", summary, [reason])
    record_failure(c, "部署/上线", "部署运行 #%d 部署后判定：%s" % (deploy_run_id, branch),
                   reason, evidence=gate["evidence"][:1000], source="system")
    return summary

# ---------------------------------------------------------------- 路线 09：自动升级验证

def _probe_get(url, timeout=10):
    """One read-only GET probe. Returns (ok, detail). Never raises."""
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            return resp.status == 200, "HTTP %d，%d 字节" % (resp.status, len(body))
    except Exception as e:
        return False, "请求失败：%s" % e


def _probe_base_url(c, run, target):
    """Where the deployed service answers. self: ONE_OS_HEALTH_URL
    (the debug start scripts point it at the instance; production
    defaults to 127.0.0.1:8088). Other kinds: evidence prod_url, else
    the target port. Returns (url or '', reason)."""
    try:
        evidence = json.loads(run["evidence_json"] or "{}")
    except Exception:
        evidence = {}
    kind = (target["kind"] if target else "") or ""
    if kind == "self":
        base = (os.getenv("ONE_OS_HEALTH_URL", "") or "").strip()
        if base:
            return base.rstrip("/") + "/", ""
        return "http://127.0.0.1:8088/", ""
    url = (evidence.get("prod_url") or "").strip()
    if url:
        return url.rstrip("/") + "/", ""
    port = target["port"] if target else 0
    if port:
        return "http://127.0.0.1:%d/" % port, ""
    return "", "无可探地址（无 prod_url、无端口）"


def run_post_deploy_probes(c, project_id, deploy_run_id, base_url=None, timeout=10):
    """Route 09: automatic post-deploy health/business probes. READ-ONLY
    (GET only, never writes production data). Probes:
      health   -- GET base_url -> 200 (all kinds);
      version  -- self only: /api/iterations version == app.js?v=N in
                  the deployed tree (ONE_OS_ROOT/src/static/index.html);
      business -- self only: same JSON, budget used <= total and
                  employees >= 1;
      content  -- non-self: response body non-empty.
    Returns {ok, probes: [{name, ok, detail}]}. Never raises."""
    run = c.execute("SELECT * FROM deploy_runs WHERE id=? AND project_id=?",
                    (deploy_run_id, project_id)).fetchone()
    if not run:
        raise ValueError("部署运行 #%d 不在项目 #%d" % (deploy_run_id, project_id))
    target = c.execute("SELECT * FROM deploy_targets WHERE id=?",
                       (run["target_id"],)).fetchone()
    base, why = _probe_base_url(c, run, target) if not base_url else (base_url, "")
    probes = []
    if not base:
        return {"ok": False, "probes": [],
                "reason": "探针无法运行：%s" % why}
    ok, detail = _probe_get(base, timeout=timeout)
    probes.append({"name": "health", "ok": ok, "detail": "GET %s：%s" % (base, detail)})
    kind = (target["kind"] if target else "") or ""
    if kind == "self":
        expected = ""
        try:
            m = re.search(r"app\.js\?v=(\d+)",
                          (Path(os.getenv("ONE_OS_ROOT", "/root/one-os"))
                           / "src" / "static" / "index.html").read_text(encoding="utf-8"))
            expected = m.group(1) if m else ""
        except Exception:
            expected = ""
        try:
            req = urllib.request.Request(base + "api/iterations", method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            got = str((data.get("status") or {}).get("version", ""))
            probes.append({"name": "version", "ok": bool(expected) and got == expected,
                           "detail": "上线版本 %s，期望 app.js?v=%s" % (got or "未读到", expected or "未读到")})
            b = (data.get("status") or {}).get("budget") or {}
            counts = (data.get("status") or {}).get("counts") or {}
            biz_ok = (b.get("used", 0) <= b.get("total", 0)) and (counts.get("employees", 0) >= 1)
            probes.append({"name": "business", "ok": bool(biz_ok),
                           "detail": "预算已用 %s / %s，员工 %s 人"
                                     % (b.get("used", "?"), b.get("total", "?"),
                                        counts.get("employees", "?"))})
        except Exception as e:
            probes.append({"name": "version", "ok": False,
                           "detail": "/api/iterations 读失败：%s" % e})
            probes.append({"name": "business", "ok": False,
                           "detail": "/api/iterations 读失败：%s" % e})
    else:
        try:
            req = urllib.request.Request(base, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
            probes.append({"name": "content", "ok": len(body) > 0,
                           "detail": "GET %s：%d 字节" % (base, len(body))})
        except Exception as e:
            probes.append({"name": "content", "ok": False,
                           "detail": "请求失败：%s" % e})
    return {"ok": all(p["ok"] for p in probes), "probes": probes}


# 复现测试：失败项前缀 → 其覆盖的 ONE-OS 模块（与门禁套件分组一致：
# A review 路由、B deploy 扫描、C/D maf 移交与熔断、E dispatch 事实注入、F maf 结算）。
_GATE_TEST_MODULES = {"a": ["review.py"], "b": ["deploy.py"],
                      "c": ["maf.py"], "d": ["maf.py"],
                      "e": ["dispatch.py"], "f": ["maf.py"]}


def _failed_gate_tests(gate_evidence):
    """Parse pytest -q output for failed test node ids. Returns
    [test function name, ...] (deduplicated, in order)."""
    names = []
    for line in (gate_evidence or "").splitlines():
        s = line.strip()
        if s.startswith("FAILED ") or s.startswith("ERROR "):
            node = s.split(None, 1)[1].split(" - ")[0].strip()
            fn = node.rsplit("::", 1)[-1].strip()
            if fn and fn not in names:
                names.append(fn)
    return names


def generate_reproduction(c, project_id, deploy_run_id, gate=None):
    """Route 09: auto-build a reproduction test from the failed gate
    items, for the differential diagnosis. The reproduction test file
    is the shipped gate suite itself (the SAME test on both sides is
    what makes the verdict meaningful); old_files/new_files are only
    the modules the failed tests cover. Old files come from the backup
    point (backup/src/<module>); new files from the current service
    tree (the current service src). Returns {ok, test_file, old_files,
    new_files, failed, reason}. A non-self deploy has no backup code
    to compare against -- that is reported honestly, not faked."""
    if gate is None:
        return {"ok": False, "reason": "无门禁结果，无法生成复现"}
    if (gate.get("passed") or 0) == 0 and (gate.get("failed") or 0) == 0:
        # F9 (item 5 follow-up): generate_reproduction runs ONLY when
        # collection succeeded. A 0/0 gate means pytest collected
        # nothing -- there are no failed test names to map, and the
        # caller (post_deploy_check) must route to needs_human_review
        # instead of attempting a reproduction at all.
        return {"ok": False, "reason": "门禁收集失败（0 通过 / 0 失败）：未收集到任何测试，无法定位复现范围，需人工看门禁输出"}
    run = c.execute("SELECT * FROM deploy_runs WHERE id=? AND project_id=?",
                    (deploy_run_id, project_id)).fetchone()
    if not run:
        return {"ok": False, "reason": "部署运行 #%d 不在项目 #%d" % (deploy_run_id, project_id)}
    try:
        evidence = json.loads(run["evidence_json"] or "{}")
    except Exception:
        evidence = {}
    backup_path = evidence.get("backup_path") or ""
    if not backup_path:
        return {"ok": False, "reason": "部署运行未记录备份点，无旧版可对照"}
    backup = Path(backup_path)
    if not backup.is_dir() or not (backup / "src").is_dir():
        return {"ok": False, "reason": "备份点不存在或不含代码（%s），无旧版可对照" % backup_path}
    failed = _failed_gate_tests(gate.get("evidence") or "")
    if not failed:
        return {"ok": False, "reason": "门禁输出里没有失败项，无法定位复现范围"}
    suite_path = _src_dir() / "tests" / "test_regression_gate.py"
    if not suite_path.is_file():
        return {"ok": False, "reason": "门禁套件文件缺失：%s" % suite_path}
    suite_text = suite_path.read_text(encoding="utf-8")
    modules = []
    for fn in failed:
        prefix = fn[5:6].lower() if fn.startswith("test_") else ""
        for mod in _GATE_TEST_MODULES.get(prefix, []):
            if mod not in modules:
                modules.append(mod)
    if not modules:
        return {"ok": False, "reason": "失败项 %s 无法映射到覆盖模块" % ", ".join(failed)}
    old_files, new_files, missing = {}, {}, []
    # new 从当前服务 src 读（_src_dir() 即实际加载的代码目录；在生产
    # 与调试实例里它与 ONE_OS_ROOT/src 是同一目录；不要用 ONE_OS_ROOT，
    # 测试/隔离环境里两者可能不同）。
    new_root = _src_dir()
    for mod in modules:
        old_p = backup / "src" / mod
        new_p = new_root / mod
        if old_p.is_file():
            old_files[mod] = old_p.read_text(encoding="utf-8")
        else:
            missing.append("备份点缺 %s" % mod)
        if new_p.is_file():
            new_files[mod] = new_p.read_text(encoding="utf-8")
        else:
            missing.append("当前树缺 %s" % mod)
    if not old_files:
        return {"ok": False, "reason": "备份点不含门禁覆盖模块（%s）" % "；".join(missing)}
    return {"ok": True,
            "test_file": ("test_repro_auto.py", suite_text),
            "old_files": old_files, "new_files": new_files,
            "failed": failed,
            "reason": ("复现测试=门禁套件全文；失败项 %s；覆盖模块 %s"
                       % (", ".join(failed), ", ".join(modules)))
                       + ("；注意：%s" % "；".join(missing) if missing else "")}


def latest_e07_audit_for_run(c, deploy_run_id):
    """Latest E07 audit whose summary names this deploy run, or None."""
    for r in rows(c, "SELECT * FROM evolution_audits WHERE engine='E07' ORDER BY id DESC LIMIT 50"):
        try:
            s = json.loads(r["summary_json"] or "{}")
        except Exception:
            continue
        if s.get("deploy_run_id") == deploy_run_id:
            d = dict(r)
            d["summary"] = s
            return d
    return None


def verify_rollback(c, project_id, deploy_run_id, target_version_id=None):
    """Route 09: check a rolled-back deployment against the rollback
    target's file manifest, file by file. The run must be
    status='rolled_back'. Returns {verified, matched, missing,
    mismatched, target_version}. A mismatch is recorded as a failure
    (strike +1) -- never silently accepted, never auto-retried."""
    run = c.execute("SELECT * FROM deploy_runs WHERE id=? AND project_id=?",
                    (deploy_run_id, project_id)).fetchone()
    if not run:
        return {"verified": False, "reason": "部署运行 #%d 不在项目 #%d" % (deploy_run_id, project_id)}
    if run["status"] != "rolled_back":
        return {"verified": False,
                "reason": "部署运行 #%d 状态是 %s，未回滚，无可核对" % (deploy_run_id, run["status"])}
    target = None
    if target_version_id:
        row = c.execute("SELECT * FROM evolution_versions WHERE id=?", (target_version_id,)).fetchone()
        target = dict(row) if row else None
    if not target:
        audit = latest_e07_audit_for_run(c, deploy_run_id)
        if audit and isinstance(audit["summary"].get("target"), dict):
            t = audit["summary"]["target"]
            row = c.execute("SELECT * FROM evolution_versions WHERE id=?", (t.get("id"),)).fetchone()
            target = dict(row) if row else t
    if not target:
        return {"verified": False, "reason": "找不到回滚目标版本记录，无法核对"}
    try:
        manifest = json.loads(target.get("manifest_json") or "{}")
    except Exception:
        manifest = {}
    if not manifest:
        # Item 5 (F10): an empty manifest used to verify vacuously
        # (zero files to check -> matched=[] -> verified=True). A
        # rollback target no one can check is not a verified rollback.
        result = {"verified": False, "matched": [], "missing": [],
                  "mismatched": [], "skipped": [],
                  "target_version": target.get("version", ""),
                  "reason": "回滚目标版本 %s 未记录文件清单，无法核对" % target.get("version", "")}
        _store_audit(c, "E07", {"branch": "rollback_verify", "deploy_run_id": deploy_run_id,
                                "project_id": project_id, "target": target, **result},
                     ["回滚后核对：目标无文件清单，无法核对"])
        record_failure(c, "部署/上线", "部署运行 #%d 自动回滚后核对失败" % deploy_run_id,
                       "回滚目标版本 %s 未记录文件清单" % target.get("version", ""),
                       evidence=json.dumps(result, ensure_ascii=False)[:1000], source="system")
        return result
    target_row = c.execute("SELECT * FROM deploy_targets WHERE id=?", (run["target_id"],)).fetchone()
    kind = (target_row["kind"] if target_row else "") or ""
    if kind == "self":
        root = Path(os.getenv("ONE_OS_ROOT", "/root/one-os")) / "src"
    else:
        root = Path(target_row["target_path"]) / "prod" if target_row else Path("/")
    import hashlib
    matched, missing, mismatched, skipped = [], [], [], []
    for rel, want in sorted(manifest.items()):
        if want == "<缺失>":
            skipped.append(rel)
            continue
        p = root / rel
        if not p.is_file():
            missing.append(rel)
            continue
        try:
            got = hashlib.md5(p.read_bytes()).hexdigest()
        except Exception:
            missing.append(rel)
            continue
        if got == want:
            matched.append(rel)
        else:
            mismatched.append(rel)
    verified = not missing and not mismatched
    result = {"verified": verified, "matched": matched, "missing": missing,
              "mismatched": mismatched, "skipped": skipped,
              "target_version": target.get("version", "")}
    _store_audit(c, "E07", {"branch": "rollback_verify", "deploy_run_id": deploy_run_id,
                            "project_id": project_id, "target": target, **result},
                 ["回滚后核对：%s" % ("通过（%d 个文件一致）" % len(matched) if verified
                                    else "失败（缺 %d， 不符 %d）" % (len(missing), len(mismatched)))])
    if not verified:
        record_failure(c, "部署/上线", "部署运行 #%d 自动回滚后核对失败" % deploy_run_id,
                       "回滚后核对失败：缺 %s；不符 %s" % (missing[:5], mismatched[:5]),
                       evidence=json.dumps(result, ensure_ascii=False)[:1000], source="system")
    return result


def execute_auto_rollback(c, project_id, deploy_run_id, check=None):
    """Route 09: execute the rollback branch of a post-deploy check.
    Guards, in order (any failure returns {executed: False, reason} +
    an E07 audit -- never raises): branch must be 'rollback'; a
    verified target version must exist; the anti-loop strike limit
    must not be hit; the backup point must exist on disk. Execution
    reuses deploy.rollback_run() -- the SAME code path and backup as
    the manual rollback. Verification is synchronous for python/static
    targets; for self it is deferred to boot-time reconcile
    (verified='pending_boot'). Returns {executed, target_version,
    verified, reason}."""
    from . import deploy as deploy_mod
    if check is None:
        try:
            check = post_deploy_check(c, project_id, deploy_run_id,
                                      probe=True, enforce_toggle=False)
        except Exception as e:
            return {"executed": False, "target_version": "", "verified": "no",
                    "reason": "部署后判定运行失败：%s" % e}
    if check.get("branch") != "rollback":
        return {"executed": False, "target_version": "", "verified": "no",
                "reason": "判定分支是 %s，不是 rollback，不自动回滚" % check.get("branch")}
    target = check.get("target") or {}
    if not isinstance(target, dict) or not target.get("id"):
        _store_audit(c, "E07", {"branch": "rollback_refused", "deploy_run_id": deploy_run_id,
                                "project_id": project_id, "reason": check.get("reason", "")},
                     ["无已验证版本，无法自动回滚"])
        return {"executed": False, "target_version": "", "verified": "no",
                "reason": "无已验证版本，无法自动回滚"}
    # Item 5 follow-up: the strike key is (category, title) -- version
    # no longer identifies the failure, so this guard no longer reads
    # _current_release(). The old code refused the rollback when the
    # version source was unreadable; that failure mode is gone with the
    # key change (N3's unreliable version source can no longer block
    # the anti-loop check -- it only stamps new records now).
    title = "部署运行 #%d 部署后判定：rollback" % deploy_run_id
    if should_stop(c, None, "部署/上线", title):
        _store_audit(c, "E07", {"branch": "rollback_refused", "deploy_run_id": deploy_run_id,
                                "project_id": project_id, "target": target,
                                "reason": "已达 3 次：停下换方案"},
                     ["防卡死：同一问题已失败 3 次，不再自动回滚"])
        return {"executed": False, "target_version": target.get("version", ""), "verified": "no",
                "reason": "已达 3 次：停下换方案，不再自动回滚"}
    run = c.execute("SELECT * FROM deploy_runs WHERE id=? AND project_id=?",
                    (deploy_run_id, project_id)).fetchone()
    if not run:
        return {"executed": False, "target_version": target.get("version", ""), "verified": "no",
                "reason": "部署运行 #%d 不在项目 #%d" % (deploy_run_id, project_id)}
    try:
        evidence = json.loads(run["evidence_json"] or "{}")
    except Exception:
        evidence = {}
    backup = Path(evidence.get("backup_path") or "")
    if not backup.is_dir():
        _store_audit(c, "E07", {"branch": "rollback_refused", "deploy_run_id": deploy_run_id,
                                "project_id": project_id, "target": target,
                                "reason": "备份点不存在：%s" % (backup or "未记录")},
                     ["备份点不存在，无法自动回滚"])
        return {"executed": False, "target_version": target.get("version", ""), "verified": "no",
                "reason": "备份点不存在（%s），无法自动回滚" % (backup or "未记录")}
    _store_audit(c, "E07", {"branch": "rollback_execute", "deploy_run_id": deploy_run_id,
                            "project_id": project_id, "target": target,
                            "reason": "自动回滚开始：%s" % check.get("reason", "")},
                 ["自动回滚开始，目标 %s" % target.get("version", "")])
    # rollback_run 用独立连接写库；先提交本连接上未提交的审计，
    # 否则对方的 UPDATE 会被本事务的写锁挡住（busy_timeout 后报错）。
    # 调用方不要在本函数调用前后依赖同一事务的原子性——审计行本就
    # 是独立记录，早提交不影响语义。
    try:
        c.commit()
    except Exception:
        pass
    try:
        note = deploy_mod.rollback_run(deploy_run_id)
    except Exception as e:
        record_failure(c, "部署/上线", "部署运行 #%d 自动回滚失败" % deploy_run_id,
                       "自动回滚执行失败：%s" % e, evidence=check.get("reason", "")[:1000],
                       source="system")
        _store_audit(c, "E07", {"branch": "rollback_failed", "deploy_run_id": deploy_run_id,
                                "project_id": project_id, "target": target,
                                "reason": "自动回滚执行失败：%s" % e},
                     ["自动回滚执行失败"])
        return {"executed": False, "target_version": target.get("version", ""), "verified": "no",
                "reason": "自动回滚执行失败：%s" % e}
    target_row = c.execute("SELECT * FROM deploy_targets WHERE id=?", (run["target_id"],)).fetchone()
    kind = (target_row["kind"] if target_row else "") or ""
    if kind == "self":
        _store_audit(c, "E07", {"branch": "rollback_executed", "deploy_run_id": deploy_run_id,
                                "project_id": project_id, "target": target,
                                "reason": "回滚助手已启动，重启后由启动检查核对（pending_boot）：%s" % note},
                     ["自部署回滚已启动，核对待启动检查"])
        return {"executed": True, "target_version": target.get("version", ""),
                "verified": "pending_boot",
                "reason": "回滚已执行（%s）；核对待启动检查" % note}
    res = verify_rollback(c, project_id, deploy_run_id, target_version_id=target.get("id"))
    return {"executed": True, "target_version": target.get("version", ""),
            "verified": "yes" if res.get("verified") else "no",
            "reason": "回滚已执行（%s）；核对%s" % (note, "通过" if res.get("verified") else "失败：缺 %s，不符 %s" % (res.get("missing"), res.get("mismatched")))}


def open_fix_forward(c, project_id, deploy_run_id, reason):
    """Route 09: the fix_forward branch's entry point -- open a ledger
    item in the unified pending-tasks ledger so the fix goes through
    the normal dispatch flow (no separate executor is started here).
    Returns the pending-task row."""
    from . import automation
    row = automation.add_pending(
        c, "部署后判定 fix_forward：部署运行 #%d" % deploy_run_id,
        "旧版本老问题，不回滚，留在新版本上修。判定理由：%s" % (reason or ""),
        category="unfinished", project_id=project_id)
    _store_audit(c, "E07", {"branch": "fix_forward_open", "deploy_run_id": deploy_run_id,
                            "project_id": project_id, "pending_id": row.get("id"),
                            "reason": reason}, ["已开待办 #%s" % row.get("id")])
    return row


def auto_post_deploy(c, project_id, deploy_run_id):
    """Route 09: the single auto-trigger entry after a successful
    deploy (called best-effort from deploy.py's success paths).
    Runs the post-deploy check (gate + probes), then acts on the
    branch: rollback -> execute_auto_rollback; fix_forward ->
    open_fix_forward; needs_reproduction / needs_human_review -> open
    a ledger item for a human (the fail-closed action for both: no
    auto-remediation, only a visible human task); ok / investigate_data
    / not_deployed -> nothing. NEVER raises: any error returns
    {branch: 'error', action: 'none'}."""
    try:
        check = post_deploy_check(c, project_id, deploy_run_id,
                                  probe=True, enforce_toggle=False)
    except Exception as e:
        return {"branch": "error", "action": "none",
                "detail": "部署后判定运行失败：%s" % e}
    branch = check.get("branch")
    if branch == "rollback":
        res = execute_auto_rollback(c, project_id, deploy_run_id, check=check)
        return {"branch": branch, "action": "auto_rollback", "detail": res}
    if branch == "fix_forward":
        row = open_fix_forward(c, project_id, deploy_run_id, check.get("reason", ""))
        return {"branch": branch, "action": "pending_task",
                "detail": {"pending_id": row.get("id")}}
    if branch in ("needs_reproduction", "needs_human_review"):
        from . import automation
        row = automation.add_pending(
            c, "部署后判定待人工：部署运行 #%d" % deploy_run_id,
            "无法判定新旧（%s），需人工看证据" % (check.get("reason", "")),
            category="unfinished", project_id=project_id)
        return {"branch": branch, "action": "pending_task",
                "detail": {"pending_id": row.get("id")}}
    return {"branch": branch, "action": "none", "detail": check.get("reason", "")}
