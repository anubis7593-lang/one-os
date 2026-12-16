"""ONE-OS execution engine (2026-12-07).

One job = goal -> plan -> Codex works in a git workspace -> the PROGRAM
verifies (tests, compile, locks, scope) -> an independent model reviews
(binary pass/fail) -> deliver. Failures from verification or review are
sent back into the SAME Codex session, up to MAX_ROUNDS.

Why this replaces the T1-T9 document chain for real work:
- Codex has real tools (shell, files). It reads what it needs itself, so
  prompts stay short; the old 200k-character prompts made it stop after
  one message (186 historical runs, none over 60 s, at most 4 tool calls).
- A model saying "verified" is not evidence. The engine runs the tests
  itself and compares failures against the baseline.
- Every step is checkpointed in state.json, so a resumed run continues
  from the last finished round instead of starting over.

Two kinds of target:
- "self": change ONE-OS itself. The workspace is a copy of ONE_OS_ROOT's
  src/ and fused/. The result is a candidate patch + evidence; putting it
  live is release.py's job (backup, staging test, apply, health check,
  rollback), never this module's.
- "new": build a new project from an empty workspace.
"""
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from .db import db

TEMPLATE = "自主执行"
TASK_TITLE = "自主执行"
MAX_ROUNDS = int(os.getenv("ONE_ENGINE_MAX_ROUNDS", "4"))
CODEX_TIMEOUT_S = int(os.getenv("ONE_ENGINE_CODEX_TIMEOUT", "1800"))
TEST_TIMEOUT_S = int(os.getenv("ONE_ENGINE_TEST_TIMEOUT", "900"))
PLANNER_MODEL = os.getenv("ONE_ENGINE_PLANNER", "anthropic/claude-sonnet-5")
REVIEWER_MODEL = os.getenv("ONE_ENGINE_REVIEWER", "anthropic/claude-sonnet-5")
# Fallbacks: one model returning empty/erroring must not fail a job
# (run 110: the reviewer returned empty text twice and the job died).
PLANNER_MODELS = [PLANNER_MODEL, "anthropic/claude-opus-5-5", "openai/gpt-6.2-sol"]
# Coder tiers (2026-12-07). Token cost = per-request context x requests;
# luna's fixed per-request overhead is ~8k vs sol's ~12k (measured), and it
# is the cheaper model. Start at the tier the plan's size suggests; move up
# one tier when a round fails on a problem that already failed once.
CODER_TIERS = [("openai/gpt-5.6-luna", "medium"), ("openai/gpt-6.2-sol", "medium"), ("openai/gpt-6.2-sol", "high")]
SIZE_TIER = {"small": 0, "medium": 0, "large": 1}   # medium starts cheap (luna), escalates on repeated failure; large starts on sol
REVIEWER_MODELS = [REVIEWER_MODEL, "anthropic/claude-opus-5-5", "openai/gpt-6.2-sol"]
CODER_EFFORT = os.getenv("ONE_ENGINE_EFFORT", "medium")
PYTHON = os.getenv("ONE_ENGINE_PYTHON", "/root/one-os/.venv/bin/python")
DIFF_REVIEW_CHARS = 60000
# Flexible job budget (owner, 2026-12-07): a cap is an estimate, not a wall.
# A job that runs out while it still has rounds left gets more (+50% of its
# first cap, at least 300k) up to EXTEND_MAX_FACTOR x the first cap. The hard
# stop is the GLOBAL budget: extensions never eat into the last
# GLOBAL_RESERVE tokens.
EXTEND_MAX_FACTOR = float(os.getenv("ONE_ENGINE_EXTEND_MAX_FACTOR", "4"))
EXTEND_MIN_STEP = int(os.getenv("ONE_ENGINE_EXTEND_MIN_STEP", "300000"))
GLOBAL_RESERVE = int(os.getenv("ONE_ENGINE_GLOBAL_RESERVE", "500000"))
REVIEW_ALLOWANCE = int(os.getenv("ONE_ENGINE_REVIEW_ALLOWANCE", "300000"))
# One Codex round may use at most max(ROUND_MIN_LIMIT, first budget) tokens
# (and never more than the job's remaining hard cap). Run 116: a single round
# used 6.2M (113 tool calls). The round is killed at the limit; the partial
# work in the workspace goes through the normal checks.
ROUND_MIN_LIMIT = int(os.getenv("ONE_ENGINE_ROUND_MIN_LIMIT", "2000000"))
# Every Codex tool call re-sends the whole context, so context size times
# call count is the cost. Measured (run 109): three search outputs of
# 16-30k chars lifted every later request to ~40k tokens. Cap tool output
# kept in context and compact long sessions.
CODEX_CONTEXT_LIMITS = {"tool_output_token_limit": int(os.getenv("ONE_ENGINE_TOOL_OUTPUT_LIMIT", "3000")),
                        "model_auto_compact_token_limit": int(os.getenv("ONE_ENGINE_COMPACT_LIMIT", "80000"))}

# Files a "self" job must never touch, whatever the goal says. These are the
# owner's locks (budget, keys, e-stop, release gate); evolution's
# check_repair_locks additionally checks locked VALUES inside .py files.
from .guard import LOCKED_PATHS, is_locked  # noqa: E402  (the list lives in guard.py)
COPY_IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", ".pytest_cache", "*.bak-*", "calls*.jsonl", "*.tar.gz")


class EngineError(Exception):
    pass


def ask_any(job, prompt, models, role, max_tokens):
    """gateway.ask with model fallback. Returns (text, model, tokens). Raises
    Stop('interrupted') when every model failed: the job is paused and
    the autonomy loop resumes it later, instead of failing it."""
    from . import gateway
    errors = []
    spent = 0
    for m in dict.fromkeys(models):
        job.check_stop()
        try:
            text, total = gateway.ask(prompt, model=m, project_id=job.pid, role=role, max_tokens=max_tokens)
            job.add_tokens(total)
            spent += int(total or 0)
            if text and text.strip():
                return text, m, spent
            errors.append("%s: 空回复" % m)
        except gateway.GatewayError as e:
            if "紧急停止" in str(e) or "预算" in str(e):
                raise
            errors.append("%s: %s" % (m, str(e)[:200]))
    raise Stop("interrupted", "模型暂时都不可用，任务暂停，稍后自动续跑：%s" % "；".join(errors))


class Stop(Exception):
    """Cancelled / e-stopped / out of budget: end the run now."""
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status, self.msg = status, msg


# ---------------------------------------------------------------- helpers

def _root():
    return Path(os.getenv("ONE_OS_ROOT", "/root/one-os"))


def _deploy_root():
    from . import deploy
    return Path(deploy.DEPLOY_ROOT)


def _sh(cmd, cwd, timeout=120, env=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout, env=env)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def _git(ws, *args, timeout=60):
    return _sh(["git", "-c", "user.name=ONE-OS", "-c", "user.email=one-os@localhost",
                "-c", "core.quotepath=off"] + list(args), ws, timeout)


def _extract_json(text):
    """First JSON object in a model reply (tolerates ```json fences)."""
    if not text:
        return None
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    cands = [m.group(1)] if m else []
    i = text.find("{")
    if i != -1:
        depth = 0
        for j in range(i, len(text)):
            if text[j] == "{":
                depth += 1
            elif text[j] == "}":
                depth -= 1
                if depth == 0:
                    cands.append(text[i:j + 1])
                    break
    for c in cands:
        try:
            v = json.loads(c)
            if isinstance(v, dict):
                return v
        except Exception:
            continue
    return None


class Job:
    """State of one engine run, checkpointed to <taskdir>/state.json."""

    def __init__(self, run_id):
        from . import dispatch as d
        self.d = d
        self.run_id = run_id
        with db() as c:
            run = c.execute("SELECT * FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
            if not run:
                raise EngineError("run %s 不存在" % run_id)
            self.pid = run["project_id"]
            self.instruction = run["instruction"]
            self.budget = int(run["budget_tokens"] or 0)
            self.spent = int(run["used_tokens"] or 0)
            t = c.execute("SELECT * FROM tasks WHERE project_id=? ORDER BY id LIMIT 1",
                          (self.pid,)).fetchone()
            if not t:
                raise EngineError("项目 %s 没有任务" % self.pid)
            self.tid = t["id"]
        self.dir = _deploy_root() / str(self.pid) / ("task-%d" % self.tid)
        self.ws = self.dir / "ws"
        self.state_path = self.dir / "state.json"
        self.state = {}
        if self.state_path.is_file():
            try:
                self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
            except Exception:
                self.state = {}

    # -- bookkeeping
    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def step(self, name, detail="", tokens=0, status="ok"):
        with db() as c:
            self.d.log_step(c, self.run_id, name, str(detail)[:4000], int(tokens or 0), status)

    def add_tokens(self, n):
        n = int(n or 0)
        if n <= 0:
            return
        self.spent += n
        with db() as c:
            c.execute("UPDATE dispatch_runs SET used_tokens=used_tokens+? WHERE id=?", (n, self.run_id))

    def check_stop(self):
        if self.d._estopped():
            raise Stop("cancelled", "紧急停止已启用")
        if self.d._cancelled(self.run_id):
            raise Stop("cancelled", "用户取消")
        if self.budget and self.spent >= self.budget and not self.extend_budget():
            raise Stop("stopped_budget", "派单预算已用完（%d/%d），且不能再追加：%s" % (
                self.spent, self.budget, self.state.get("extend_refused", "")))

    def extend_budget(self):
        """Raise this run's cap (and its project's cap) when it ran out
        but may still finish. Returns True if the cap was raised."""
        first = int(self.state.setdefault("first_budget", self.budget))
        hard = int(first * EXTEND_MAX_FACTOR)
        gb = self.d.read_budget()
        global_left = (gb["total"] - gb["used"]) if gb.get("total") else None
        if self.state.get("verified_round") and self.state.get("verified_round") == self.state.get("round"):
            # Program checks passed; only the (cheap) review is left. Never
            # stop a job here -- run 116 spent 9.3M and died one step short.
            if global_left is None or global_left > GLOBAL_RESERVE + REVIEW_ALLOWANCE:
                old = self.budget
                self.budget = max(self.budget, self.spent + REVIEW_ALLOWANCE)
                with db() as c:
                    c.execute("UPDATE dispatch_runs SET budget_tokens=? WHERE id=?", (self.budget, self.run_id))
                self.state.setdefault("extensions", []).append({"from": old, "to": self.budget, "spent": self.spent, "why": "review pending"})
                self.save()
                self.step("预算自动追加", "%d → %d（程序验收已通过，只差复核，不能在这里停）" % (old, self.budget))
                return True
        if self.state.get("round", 0) >= MAX_ROUNDS:
            self.state["extend_refused"] = "已到最大轮数"
            return False
        if self.budget >= hard:
            self.state["extend_refused"] = "已追加到首次上限的 %.0f 倍（%d）" % (EXTEND_MAX_FACTOR, hard)
            return False
        if global_left is not None and global_left <= GLOBAL_RESERVE:
            self.state["extend_refused"] = "全局预算只剩 %d（保留 %d）" % (global_left, GLOBAL_RESERVE)
            return False
        new = min(hard, max(self.budget, self.spent) + max(first // 2, EXTEND_MIN_STEP))
        if global_left is not None:
            new = min(new, self.spent + global_left - GLOBAL_RESERVE)
        if new <= self.spent:
            self.state["extend_refused"] = "全局余额不足以再追加"
            return False
        old = self.budget
        self.budget = new
        with db() as c:
            c.execute("UPDATE dispatch_runs SET budget_tokens=? WHERE id=?", (new, self.run_id))
            pb = self.d.project_budget(c, self.pid)
            need = pb["used"] + (new - self.spent)
            if pb["budget_total"] < need:
                c.execute("UPDATE project_budgets SET budget_total=?,updated=CURRENT_TIMESTAMP WHERE project_id=?",
                          (need, self.pid))
        self.state.setdefault("extensions", []).append({"from": old, "to": new, "spent": self.spent})
        self.save()
        self.step("预算自动追加", "%d → %d（已用 %d；首次上限 %d，最多 %d）" % (old, new, self.spent, first, hard))
        return True

    def cancel_requested(self):
        try:
            return self.d._estopped() or self.d._cancelled(self.run_id)
        except Exception:
            return False

    def write(self, name, text):
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / name).write_text(text, encoding="utf-8")
        return str(self.dir / name)


# ---------------------------------------------------------------- planning

PLAN_PROMPT = """你是 ONE-OS（1号，一个自主 AI 公司系统）的总规划。把下面的用户需求整理成一份可执行的工作单。

用户需求：
<<<
{instruction}
>>>

判断 target：
- "self"：需求是修改/改进 ONE-OS 自身（它的源码在 src/，Python FastAPI 后端 + src/static 前端）。
- "new"：需求是做一个新的项目/网站/程序/文档，与 ONE-OS 自身代码无关。

只输出一个 JSON 对象，不要输出别的：
{{"target": "self" 或 "new",
  "title": "不超过 20 字的任务名",
  "goal": "用 2-5 句话写清楚要达成什么（保留用户给出的关键事实、约束、文件名；去掉与实现无关的历史叙述）",
  examples：用户需求里提到或能直接推出的具体例子（0-6 个，原样保留用户给的字符串）；没有具体行为可举例时给空列表。
  注意：上线/部署/访问网址由系统在复核通过后自动完成。acceptance 和 goal 只写成品文件本身（在工作区副本里改什么、改后文件里应有什么），不要写“线上地址已更新”“生产文件已修改”“部署成功”“能通过网址访问到”之类上线之后才成立的要求，也不要写服务器路径（/root/...）。
  注意：执行者本来就在一个隔离副本里工作，测试、复核、发布由系统程序负责。goal 和 acceptance 里不要写“在隔离工作区做”“不动生产”“提交 diff/回滚方案/测试日志”“部门/主管/审批/部署”之类的流程要求，只写要实现的功能和可检查的结果。
  "acceptance": ["3-8 条可以被程序或读代码客观检查的验收点"],
  "examples": [{{"input": "具体输入（原样，如用户给出的消息、参数、文件内容）", "expected": "期望的具体结果"}}],
  "size": "small（改一两个文件、逻辑清楚）| medium（几个文件或需要先查清原因）| large（新功能/新项目/跨模块）",
  "notes": "可选：风险或注意事项，没有就写空字符串"}}"""


def plan(job):
    if job.state.get("plan"):
        return job.state["plan"]
    job.check_stop()
    text, model, total = ask_any(job, PLAN_PROMPT.format(instruction=job.instruction[:30000]),
                                 PLANNER_MODELS, "maker", 4000)
    p = _extract_json(text)
    if not p or p.get("target") not in ("self", "new") or not p.get("goal"):
        job.step("规划", "规划输出无法解析：%s" % (text or "")[:500], total, "error")
        raise EngineError("规划输出无法解析")
    p["acceptance"] = [str(a) for a in (p.get("acceptance") or [])][:8]
    ex = []
    for e in (p.get("examples") or [])[:6]:
        if isinstance(e, dict) and str(e.get("input", "")).strip():
            ex.append({"input": str(e["input"]).strip(), "expected": str(e.get("expected", "")).strip()})
    p["examples"] = ex
    p["size"] = p.get("size") if p.get("size") in SIZE_TIER else "medium"
    job.state["plan"] = p
    job.state.setdefault("tier", SIZE_TIER[p["size"]])
    job.save()
    est = ""
    try:
        from . import lessons
        med, n = lessons.estimate(p["target"], p["size"])
        if med:
            est = "；预估约 %d token（同类 %d 个已完成任务的中位数）" % (med, n)
    except Exception:
        pass
    job.step("规划", "target=%s；%s；规模 %s → %s；验收 %d 条，例子 %d 个%s" % (
        p["target"], p.get("title", ""), p["size"], CODER_TIERS[job.state["tier"]][0],
        len(p["acceptance"]), len(p.get("examples") or []), est), total)
    return p


# Short project map: Codex looks for AGENTS.md first. Without it, it spent
# its first calls listing and grepping the whole tree (16-30k-char outputs
# that every later request then re-sent).
AGENTS_MD = """# ONE-OS 源码地图（只读这里需要的部分，不要整文件读大文件）
- src/main.py：FastAPI 接口（/api/...）。聊天入口 chat_send；派单 /api/dispatch。
- src/chat_router.py：聊天意图（classify_smart 模型判断，classify 关键词兜底）、状态回答、交付回帖。
- src/engine.py：执行引擎（规划→Codex→程序验收→复核→交付）。src/autonomy.py：自修复、发布队列、自动续跑。
- src/release.py：发布门。src/lessons.py：失败经验。src/codex_client.py：Codex 调用。src/gateway.py：单次模型调用与预算预查。
- src/dispatch.py：派单记录与预算（create_dispatch / resume_dispatch / log_step / 项目预算），约 700 行；所有任务都走 engine。
- src/deploy.py：部署中心。src/db.py：SQLite 表结构（init）。src/static/：前端（app.js 行很长，用 rg -o 截取，不要 sed 整行）。
- 测试：src/tests/，运行 `/root/one-os/.venv/bin/python -m pytest -q src/tests/<文件>`；conftest 自动用临时数据库。src/tests/fixtures/ 是录制数据，不用读。
- 不要改（受保护，改了会被拒绝）：fused/room4_enforce.py、fused/fused_gates.py、.env、src/guard.py、src/release.py、src/autonomy.py、src/gateway.py、src/evolution.py；也不要改预算上限常量、密钥读取、急停、发布门。engine.py 可以改（1号需要能修自己的引擎）。
"""


# ---------------------------------------------------------------- workspace

def _pytest_cmd(paths):
    return [PYTHON, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rfE",
            "--tb=short", "-o", "addopts="] + list(paths)


def _test_env(ws):
    env = dict(os.environ)
    for k in ("ONE_DB", "ONE_BUDGET_FILE", "ONE_DATA_DIR", "ONE_ENABLE_AI", "OHMYGPT_API_KEY"):
        env.pop(k, None)
    env["ONE_OS_ROOT"] = str(ws)
    env["ONE_FUSED_DIR"] = str(Path(ws) / "fused")
    env["ONE_DEPLOY_ROOT"] = str(Path(ws) / ".deploys")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _failed_ids(output):
    return sorted(set(re.findall(r"^(?:FAILED|ERROR) (\S+)", output, re.M)))


def _summary_line(output):
    lines = [l for l in output.strip().splitlines() if re.search(r"\d+ (passed|failed|error)", l)]
    return lines[-1].strip("= ") if lines else (output.strip().splitlines() or ["(无输出)"])[-1]


def run_tests(ws, paths, *, cancel_check=None):
    """Run pytest in the workspace with a temp DB/budget (conftest) and the
    workspace as ONE_OS_ROOT. Returns (rc, failed_ids, summary, output).
    Cancellation is a Stop, never a test failure or a cacheable result."""
    cmd, env = _pytest_cmd(paths), _test_env(ws)
    try:
        if cancel_check is None:
            rc, out = _sh(cmd, ws, TEST_TIMEOUT_S, env=env)
        else:
            # Reuse only the local process-group runner, not a Codex call.
            # It kills and reaps pytest on cancellation, including its workers.
            from .codex_client import _run_killable, CodexCancelled
            try:
                result = _run_killable(cmd, "", TEST_TIMEOUT_S, env, ws,
                                       cancel_check=cancel_check, poll_s=0.2)
            except CodexCancelled:
                raise Stop("cancelled", "基线测试取消或急停，测试进程已终止") from None
            rc, out = result.returncode, result.stdout + result.stderr
    except subprocess.TimeoutExpired:
        return 1, ["<timeout>"], "测试超时（%d 秒）" % TEST_TIMEOUT_S, ""
    return rc, _failed_ids(out), _summary_line(out), out


def _self_test_paths(ws):
    return [p for p in ("src/tests",) if (Path(ws) / p).is_dir()]


def prepare_workspace(job, p):
    if job.state.get("ws_ready"):
        return
    if job.ws.exists():
        shutil.rmtree(job.ws)
    job.ws.mkdir(parents=True)
    if p["target"] == "self":
        root = _root()
        for sub in ("src", "fused"):
            if (root / sub).is_dir():
                shutil.copytree(root / sub, job.ws / sub, ignore=COPY_IGNORE)
    # rg/grep ignore file: keep large test fixtures (recorded prompts and
    # run snapshots, some 300 KB) out of Codex's searches.
    (job.ws / ".ignore").write_text("src/tests/fixtures/\n*.bak-*\nsrc/iteration_seed.py\n", encoding="utf-8")
    if p["target"] == "self":
        (job.ws / "AGENTS.md").write_text(AGENTS_MD, encoding="utf-8")
    (job.ws / ".gitignore").write_text(
        "__pycache__/\n*.pyc\n.pytest_cache/\n.deploys/\ndata/\n", encoding="utf-8")
    _git(job.ws, "init", "-q")
    _git(job.ws, "add", "-A")
    rc, out = _git(job.ws, "commit", "-q", "--allow-empty", "-m", "baseline")
    if rc != 0:
        raise EngineError("工作区初始化失败：%s" % out[-300:])
    _, head = _git(job.ws, "rev-parse", "HEAD")
    job.state["baseline_commit"] = head.strip()
    if p["target"] == "self":
        # Baseline failures: tests that already fail before any change are
        # not blamed on the candidate. Cached per source tree hash.
        _, tree = _git(job.ws, "rev-parse", "HEAD^{tree}")
        cache = _deploy_root() / ".engine-cache" / ("baseline-%s.json" % tree.strip())
        if job.cancel_requested():
            raise Stop("cancelled", "基线测试前已取消或急停")
        if cache.is_file():
            base = json.loads(cache.read_text(encoding="utf-8"))
        else:
            rc, failed, summary, _ = run_tests(job.ws, _self_test_paths(job.ws),
                                              cancel_check=job.cancel_requested)
            # Also catch a request racing pytest's last poll and exit.
            if job.cancel_requested():
                raise Stop("cancelled", "基线测试结束时已取消或急停")
            base = {"failed": failed, "summary": summary}
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
            _git(job.ws, "clean", "-qfdx", "-e", ".deploys")
        job.state["baseline_failed"] = base["failed"]
        job.step("准备工作区", "1号源码副本；基线测试：%s（已有失败 %d 个，不计入本任务）"
                 % (base["summary"], len(base["failed"])))
    else:
        job.state["baseline_failed"] = []
        job.step("准备工作区", "新项目空工作区")
    job.state["ws_ready"] = True
    job.save()


# ---------------------------------------------------------------- Codex

def _work_prompt(p):
    acc = "\n".join("- " + a for a in p["acceptance"]) or "- （无）"
    if p["target"] == "self":
        where = ("你在 ONE-OS（1号）源码的一个隔离副本里工作（当前目录，git 管理）。"
                 "src/ 是 Python FastAPI 后端，src/static/ 是前端，src/tests/ 是 pytest 测试。"
                 "当前目录就是隔离环境：直接修改这里的文件，不要另建副本、不要把改动放到别的目录。")
        rules = ("1. 先读相关代码，找到根因，做通用的实现或修复，不要为某个具体例子写特判，不要为了通过测试降低原有逻辑的标准。\n"
                 "2. 为改动补充或更新 src/tests/ 下的 pytest 测试，测试要能在改动前失败、改动后通过。\n"
                 "3. 用 `%s -m pytest -q src/tests/<相关测试文件>` 只运行与改动相关的测试；失败就继续修，直到通过。全量测试由系统程序负责，你不要跑全量。\n"
                 "4. 不得修改预算、密钥、急停、权限、发布门相关的代码和文件（fused/room4_enforce.py、fused/fused_gates.py、.env 等）；只在当前目录内工作。\n"
                 "5. 完成后用几句话说明：根因/做法、改了哪些文件、测试结果。" % PYTHON)
    else:
        where = "你在一个新项目的空工作区里工作（当前目录，git 管理）。"
        rules = ("1. 做出完整可用的成品，不要留占位符或 TODO。\n"
                 "2. 如果是程序，写 pytest 测试（放在 tests/ 下）并用 `%s -m pytest -q` 运行到通过；"
                 "如果是网站，入口是 index.html，引用的本地文件都要存在。\n"
                 "3. 只在当前目录内工作。\n"
                 "4. 完成后用几句话说明做了什么、怎么使用、测试结果。" % PYTHON)
    env_facts = ("\n运行环境（事实）：Python 解释器 %s（已装 pytest、fastapi、httpx、playwright 库，但服务器没有安装浏览器，"
                 "不要写依赖 Chromium/浏览器的测试；网页请用解析 HTML/CSS 的方式测试）；有 node；没有外网依赖安装权限时不要 pip install。\n" % PYTHON)
    ex = ""
    if p.get("examples"):
        ex = ("\n具体例子（每个例子都必须写成一个测试用例，输入字符串原样出现在测试代码里，并断言期望结果）：\n"
              + "\n".join("- 输入：%s → 期望：%s" % (e["input"], e["expected"]) for e in p["examples"]) + "\n")
    return "%s\n\n目标：%s\n\n验收要点：\n%s\n%s\n工作要求：\n%s\n%s" % (where, p["goal"], acc, ex, rules, env_facts)


def codex_round(job, prompt):
    from . import codex_client
    job.check_stop()
    tier = CODER_TIERS[min(job.state.get("tier", 1), len(CODER_TIERS) - 1)]
    job.state["model"] = tier[0]
    try:
        return _codex_call(job, prompt, tier)
    except codex_client.CodexCancelled:
        raise Stop("cancelled", "用户取消，Codex 进程已终止")


def round_token_limit(job):
    first = int(job.state.get("first_budget") or job.budget)
    hard = int(first * EXTEND_MAX_FACTOR)
    return max(300000, min(hard - job.spent, max(ROUND_MIN_LIMIT, first)))


def _codex_call(job, prompt, tier):
    from . import codex_client
    out, total = codex_client.run_with_budget(
        job.pid, prompt, str(job.ws), timeout=CODEX_TIMEOUT_S, model=tier[0], token_limit=round_token_limit(job),
        resume_id=None, reasoning_effort=job.state.get("effort") or tier[1],
        cancel_check=job.cancel_requested, usage_before=job.state.get("session_usage"),
        config_overrides=CODEX_CONTEXT_LIMITS)
    job.add_tokens(total)
    if out.get("thread_id"):
        job.state["thread_id"] = out["thread_id"]
    if out.get("session_usage"):
        job.state["session_usage"] = out["session_usage"]
    u = out.get("usage") or {}
    job.state.setdefault("usage_log", []).append(
        {"round": job.state.get("round", 0), "model": tier[0], "input": u.get("input_tokens"),
         "cached": u.get("cached_input_tokens"), "output": u.get("output_tokens")})
    calls = out.get("tool_calls") or []
    rnd = job.state.get("round", 0)
    job.write("codex-r%d.txt" % rnd, "%s\n\n工具调用 %d 次：\n%s" % (
        out.get("text", ""), len(calls),
        "\n".join("- %s: %s -> exit %s" % (c["name"], c["arguments"][:300], c.get("exit_code"))
                  for c in calls)))
    cut = "；用量到本轮上限已中止" if out.get("token_limit_hit") else ""
    job.step("Codex 第 %d 轮" % rnd, "%s；耗时 %ss，工具调用 %d 次，改动 %d 个文件%s" % (
        tier[0], out.get("elapsed_s"), len(calls), len(out.get("changed_files") or []), cut), total,
        "error" if cut else "ok")
    return out


# ---------------------------------------------------------------- verification

def _changed_files(ws, base):
    _git(ws, "add", "-A")
    _, out = _git(ws, "diff", "--cached", "--name-status", base)
    files = []
    for ln in out.splitlines():
        parts = ln.split("\t")
        if len(parts) >= 2:
            files.append((parts[0][0], parts[-1]))
    return files


def _diff(ws, base):
    _git(ws, "add", "-A")
    _, out = _git(ws, "diff", "--cached", "--stat", base)
    _, full = _git(ws, "diff", "--cached", base)
    return out, full


def verify(job, p):
    """Program checks. Returns (ok, problems, evidence)."""
    ws, base = job.ws, job.state["baseline_commit"]
    problems, ev = [], {}
    changed = [f for f in _changed_files(ws, base) if not f[1].startswith(".deploys/")]
    ev["changed"] = ["%s %s" % f for f in changed]
    if not changed:
        return False, ["没有任何文件改动。目标还没有实现，请直接修改文件。"], ev
    if p["target"] == "self" and not any(path.startswith("src/") for _, path in changed):
        problems.append("没有修改 src/ 下的任何文件（改动只有：%s）。请直接修改当前目录 src/ 里的源码，不要放到别的目录。"
                        % ", ".join(f for _, f in changed[:5]))
    for _, path in changed:
        if is_locked(path):
            problems.append("改动了受保护文件 %s（预算/密钥/急停/权限/发布门），必须撤销这处改动。" % path)
    py = [path for st, path in changed if st != "D" and path.endswith(".py")]
    for path in py:
        try:
            compile((ws / path).read_bytes(), path, "exec")
        except (SyntaxError, ValueError) as e:
            problems.append("语法错误：%s：%s" % (path, str(e)[:300]))
    if p["target"] == "self":
        from . import evolution
        base_dir = job.dir / ".base"
        if not base_dir.exists():
            _git(ws, "worktree", "add", "-q", "--detach", str(base_dir), base)
        # Only the files this job changed: Codex may leave scratch copies
        # (ignored by git) that must not be mistaken for the candidate.
        view = job.dir / ".lockview"
        if view.exists():
            shutil.rmtree(view)
        for _, path in changed:
            if path.endswith(".py") and (ws / path).is_file():
                (view / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ws / path, view / path)
        view.mkdir(exist_ok=True)
        locks = evolution.check_repair_locks(base_dir, view)
        for v in (locks.get("violations") or [])[:10]:
            problems.append("触及安全锁 %s：%s:%s %s" % (v.get("rule"), v.get("file"), v.get("line"), v.get("detail")))
        code = [x for x in py if not x.startswith("src/tests/")]
        tests = [x for x in py if x.startswith("src/tests/")]
        if code and not tests:
            problems.append("改了代码（%s）但没有新增或修改任何 src/tests/ 下的测试。请补测试。" % ", ".join(code[:5]))
        missing = _examples_not_in_tests(ws, tests, p.get("examples") or [])
        if missing:
            problems.append("这些具体例子没有写成测试用例（输入字符串须原样出现在 src/tests/ 的测试里并断言期望结果）：%s"
                            % "；".join("「%s」→ %s" % (e["input"], e["expected"]) for e in missing))
        rc, failed, summary, out = run_tests(ws, _self_test_paths(ws))
        _git(ws, "clean", "-qfdx", "-e", ".deploys", "-e", "src/tests")
        base_failed = set(job.state.get("baseline_failed") or [])
        new_fail = [f for f in failed if f not in base_failed]
        old_fail = [f for f in failed if f in base_failed]
        # State the facts so nobody downstream mistakes pre-existing
        # failures for a regression (run 109: the reviewer did, and sent
        # Codex on a 52-call round chasing failures this change never caused).
        ev["tests"] = "全量测试：%s。其中改动前就已失败的 %d 个（与本次无关：%s）；本次改动新增失败 %d 个。" % (
            summary, len(old_fail), ", ".join(old_fail[:5]) or "无", len(new_fail))
        ev["new_failures"] = new_fail
        job.write("tests-r%d.txt" % job.state.get("round", 0), out[-200000:])
        if new_fail:
            tail = out[-6000:]
            problems.append("全量测试出现新的失败（改动前不失败）：%s\n测试输出末尾：\n%s" % (
                ", ".join(new_fail[:20]), tail))
        if not failed and rc not in (0, 5):
            problems.append("测试运行异常（退出码 %d）：%s" % (rc, out[-3000:]))
    else:
        files = [path for st, path in changed if st != "D"]
        has_tests = any(re.search(r"(^|/)tests?/|test_.*\.py$", f) for f in files)
        if any(f.endswith(".py") for f in files):
            if not has_tests:
                problems.append("程序项目没有 pytest 测试。请在 tests/ 下补测试并运行通过。")
            else:
                rc, failed, summary, out = run_tests(ws, [])
                ev["tests"] = summary
                job.write("tests-r%d.txt" % job.state.get("round", 0), out[-200000:])
                if rc != 0:
                    problems.append("测试未通过：%s\n%s" % (summary, out[-6000:]))
        htmls = [f for f in files if f.endswith(".html")]
        for h in htmls:
            text = (ws / h).read_text(encoding="utf-8", errors="ignore")
            for ref in re.findall(r'(?:src|href)=["\']([^"\'#?]+)', text):
                if re.match(r"^(https?:|//|mailto:|data:|tel:|javascript:)", ref):
                    continue
                if not (ws / Path(h).parent / ref).exists():
                    problems.append("%s 引用的本地文件不存在：%s" % (h, ref))
    return (not problems), problems, ev


def _examples_not_in_tests(ws, test_files, examples):
    """Examples whose input text does not appear in any changed test file.
    Matching ignores whitespace and quote style, so a test may wrap or
    re-quote the string."""
    if not examples:
        return []
    norm = lambda t: re.sub(r"[\s'\"“”‘’\\]", "", t)
    blob = ""
    for f in test_files:
        try:
            blob += norm((Path(ws) / f).read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            pass
    return [e for e in examples if norm(e["input"])[:60] not in blob]


# ---------------------------------------------------------------- review

REVIEW_PROMPT = """你是独立代码复核员。另一个 AI 按下面的目标改了代码；程序测试已经跑过。请只根据目标和验收要点判断这次改动是否真正完成。

目标：{goal}

验收要点：
{acceptance}

必须满足的具体例子：
{examples}

实现者的说明：
{summary}

程序验收结果：{tests}

改动（git diff）：
{diff}

判断标准：
- 改动是否真正实现了目标和每条验收要点（不是只改了表面、不是只对某个例子写特判）。
- 是否有明显的 bug、会破坏原有功能的改动、或为了通过测试而降低原有逻辑标准的做法。
- 测试是否真的检查了目标行为；每个具体例子是否都有测试、且按代码逻辑确实会得到期望结果（请对照 diff 推演）。
- 程序验收结果里注明“改动前就已失败”的测试与本次改动无关，不得据此判不通过；只看“本次改动新增失败”。
- 上线/部署由系统在复核通过后自动完成：不要因为“网站还没上线”“线上页面还是旧的”“生产文件未更新”判不通过，只看工作区里的文件改动是否满足目标。
- 不要因为代码风格、缺少文档或你个人偏好判不通过。

只输出一个 JSON 对象：
{{"verdict": "pass" 或 "fail", "problems": ["不通过时，每条写清楚：哪个文件哪里、什么问题、应该怎么改"]}}"""


def review(job, p, summary, ev):
    from . import gateway
    job.check_stop()
    stat, full = _diff(job.ws, job.state["baseline_commit"])
    if len(full) > DIFF_REVIEW_CHARS:
        full = full[:DIFF_REVIEW_CHARS] + "\n…（diff 过长已截断，完整统计：\n%s）" % stat
    prompt = REVIEW_PROMPT.format(
        goal=p["goal"], acceptance="\n".join("- " + a for a in p["acceptance"]),
        examples="\n".join("- 输入：%s → 期望：%s" % (e["input"], e["expected"]) for e in p.get("examples") or []) or "（无）",
        summary=(summary or "（无）")[:4000], tests=ev.get("tests") or "无测试（非程序项目）",
        diff=full)
    text, model, total = ask_any(job, prompt, REVIEWER_MODELS, "reviewer", 8000)
    v = _extract_json(text) or {}
    verdict = str(v.get("verdict", "")).lower()
    problems = [str(x) for x in (v.get("problems") or [])][:10]
    if verdict not in ("pass", "fail"):
        verdict, problems = "fail", ["复核输出无法解析：%s" % (text or "")[:300]]
    job.write("review-r%d.json" % job.state.get("round", 0),
              json.dumps({"verdict": verdict, "problems": problems, "raw": text}, ensure_ascii=False, indent=1))
    job.step("独立复核 第 %d 轮" % job.state.get("round", 0),
             "%s（%s）；%s" % (verdict, model, "；".join(problems)[:1500]), total, "ok" if verdict == "pass" else "error")
    # The reviewer may have been in flight when the user pressed stop.
    # Recheck both new and revision deliveries without extending the budget.
    with db() as c:
        _require_active_delivery(c, job)
    return verdict == "pass", problems


# ---------------------------------------------------------------- finish

def _require_active_delivery(c, job):
    """Read stop state on the caller's connection, inside its write lock if mutating."""
    row = c.execute(
        "SELECT status, (SELECT value FROM system_flags WHERE key='emergency_stop') "
        "FROM dispatch_runs WHERE id=? AND project_id=?", (job.run_id, job.pid)
    ).fetchone()
    if not row or row[0] != "running":
        raise Stop("cancelled", "派单已停止，不再交付")
    if row[1] == "1":
        raise Stop("cancelled", "紧急停止已启用")


def _set_task(job, status, result):
    with db() as c:
        if status == "done":
            c.execute("BEGIN IMMEDIATE")
            _require_active_delivery(c, job)
        c.execute("UPDATE tasks SET status=?, result=? WHERE id=?", (status, result[:4000], job.tid))


def _finish(job, status, error="", deliver_url=""):
    try:
        from . import lessons
        pl = job.state.get("plan") or {}
        lessons.record_job(job.run_id, pl.get("target"), pl.get("size"), status, job.state.get("round", 0),
                           job.spent, sorted({u.get("model") for u in job.state.get("usage_log", []) if u.get("model")}))
    except Exception:
        pass
    with db() as c:
        c.execute("UPDATE dispatch_runs SET status=?, error=?, deliver_url=?, finished=CURRENT_TIMESTAMP "
                  "WHERE id=? AND status='running'", (status, error[:2000], deliver_url, job.run_id))
        from .workflow import event
        event(c, job.pid, "执行引擎结束：%s %s" % (status, error[:200]))


def is_test_project(c, project_id):
    row=c.execute("SELECT kind FROM projects WHERE id=?", (project_id,)).fetchone()
    return bool(row and row["kind"]=="test")


def deliver(job, p, summary, ev):
    stat, full = _diff(job.ws, job.state["baseline_commit"])
    patch = job.write("candidate.patch", full)
    report = ("# %s\n\n目标：%s\n\n## 验收要点\n%s\n\n## 实现说明\n%s\n\n## 程序验收\n测试：%s\n改动：\n```\n%s\n```\n"
              % (p.get("title", ""), p["goal"], "\n".join("- " + a for a in p["acceptance"]),
                 summary, ev.get("tests") or "（无）", stat))
    job.write("report.md", report)
    if p["target"] == "self":
        result = "候选改动已通过程序验收与独立复核，等待发布：%s" % patch
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            _require_active_delivery(c, job)
            if is_test_project(c, job.pid):
                result = "测试项目只交付自改候选，不进入发布队列：%s" % patch
            else:
                from . import autonomy
                try:
                    if autonomy.queue_release(job.run_id, patch, p.get("title", "")):
                        result += "（已进入自改发布队列：无进行中任务时由独立发布门处理）"
                except Exception:
                    result += "（未确认加入自改发布队列，请核对发布记录）"
        _set_task(job, "done", result)
        job.step("交付", result)
        _finish(job, "done", "", "")
    else:
        url, detail = deploy_new(job, p)
        if url:
            result = "成品已完成并上线：%s" % url
        else:
            result = "成品已完成（%s），未上线：%s" % (job.ws, detail)
        _set_task(job, "done", result)
        job.step("交付", result, 0, "ok" if url or "等待手动授权" in detail or detail.startswith("测试项目") else "error")
        _finish(job, "done", "" if url else detail, url or "")


DEPLOY_EXCLUDE = (".git", "__pycache__", ".venv", ".pytest_cache", ".deploys", "node_modules")


def _deployable(ws):
    """(kind, reason): python app if it has an entry point that serves
    PORT, static site if it has index.html, else not deployable."""
    if any((ws / n).is_file() for n in ("app.py", "main.py", "server.py")):
        return "python", ""
    if (ws / "index.html").is_file():
        return "static", ""
    return None, "没有可部署的入口（index.html 或 app.py/main.py/server.py），交付物是文件"


def deploy_new(job, p):
    """Put a finished new project online through the deploy center
    (staging, health check, backup/rollback are the deploy pipeline's).
    Without current dispatch authorization the artifact is saved but
    no deploy worker starts (not even staging).
    Returns (public_url or '', detail)."""
    import io
    import zipfile
    from . import deploy
    kind, why = _deployable(job.ws)
    if not kind:
        return "", why
    buf = io.BytesIO()
    root = job.ws.resolve()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(job.ws.rglob("*")):
            rel = f.relative_to(job.ws)
            if set(rel.parts).intersection(DEPLOY_EXCLUDE) or rel.name in (".gitignore", ".ignore"):
                continue
            if f.is_file():
                if not f.resolve().is_relative_to(root):
                    return "", "交付文件指向工作区外：%s" % rel
                zf.write(f, str(rel))
    raw = buf.getvalue()
    if len(raw) > 2 * 1024 * 1024:
        return "", "交付包 %d 字节超过 2 MiB 上限" % len(raw)
    try:
        with db() as c:
            c.execute("BEGIN IMMEDIATE")
            chat_row = c.execute("SELECT revision_deploy_run_id FROM chat_jobs WHERE run_id=?",
                                 (job.run_id,)).fetchone()
            dispatch_row = c.execute("SELECT site_deploy_run_id FROM dispatch_runs WHERE id=?", (job.run_id,)).fetchone()
            prior = dispatch_row["site_deploy_run_id"] or (chat_row["revision_deploy_run_id"] if chat_row else None)
            if prior:
                existing = c.execute("SELECT status,evidence_json FROM deploy_runs WHERE id=?", (prior,)).fetchone()
                if existing and existing["status"] == "awaiting_authorization":
                    return "", "部署记录 #%d 等待手动授权" % prior
                if existing and existing["status"] == "success":
                    return deploy.deployed_url(existing["evidence_json"]), ""
                if existing:
                    return "", "查看现有部署记录 #%d（%s）" % (prior, existing["status"])
            # ZIP creation can take time. Check again under the same write lock
            # as the asset/target insert, not just before packing the workspace.
            _require_active_delivery(c, job)
            aid = c.execute("INSERT INTO assets(project_id,name,content,size) VALUES (?,?,?,?)",
                            (job.pid, "engine-%d.zip" % job.run_id, raw, len(raw))).lastrowid
            if is_test_project(c, job.pid):
                return "", "测试项目只交付资料 #%d，不创建部署记录" % aid
            name = (p.get("title") or "project-%d" % job.pid)[:40]
            tid, _, _, _ = deploy.create_target(c, job.pid, kind, name, aid)
            approval = deploy.dispatch_authorization(c, job.run_id)
            drid, _ = deploy.insert_run(c, tid, approval, hold=not approval)
            c.execute("UPDATE dispatch_runs SET site_deploy_run_id=? WHERE id=?", (drid, job.run_id))
            if chat_row:
                c.execute("UPDATE chat_jobs SET revision_deploy_run_id=? WHERE run_id=?", (drid, job.run_id))
        # Once the row commits it can be seen by either deploy entry point.
        # Stop must retire both unstarted auto and manual authorization records.
        try:
            with db() as c:
                _require_active_delivery(c, job)
        except Stop:
            with db() as c:
                c.execute("UPDATE deploy_runs SET status='cancelled',authorized_by='',finished=CURRENT_TIMESTAMP "
                          "WHERE id=? AND project_id=? AND target_id=? AND status=? "
                          "AND step_index=0 AND authorized_by=?",
                          (drid,job.pid,tid,'running' if approval else 'awaiting_authorization',approval or ''))
            raise
        if not approval:
            return "", "部署记录 #%d 等待手动授权，尚未启动预发布" % drid
        deploy.execute_run(drid, 0, approval)
        st, url, detail = job.d.poll_deploy(drid, timeout_s=300)
    except Stop:
        raise
    except Exception as e:
        return "", "部署失败：%s" % e
    job.step("部署", "%s %s %s" % (st, url, detail))
    if st == "success" and url:
        return url, ""
    if st == "awaiting_authorization":
        return "", "部署记录 #%d 已通过预发布检查，等待手动授权" % drid
    return "", "部署未成功（%s）：%s" % (st, detail)


# ---------------------------------------------------------------- main loop

def _round_prompt(job, p):
    rnd = job.state["round"]
    feedback = job.state.get("pending_feedback")
    prompt = _work_prompt(p)
    try:
        from . import lessons
        adv = lessons.advice_block(exclude_run=job.run_id)
        if adv:
            prompt += "\n" + adv + "\n"
    except Exception:
        pass
    if feedback:
        # A fresh Codex session per round: the work so far is in the
        # git workspace, so only the change list and the problems are
        # needed. Resuming carried every earlier turn (context grew
        # 12k -> 100k per request; one round cost 1.6M tokens).
        stat, _ = _diff(job.ws, job.state["baseline_commit"])
        prompt += ("\n\n这是第 %d 轮。工作区里已经有上一轮的改动（相对基线）：\n```\n%s\n```\n"
                   "上一轮没有通过验收，问题如下，请在现有改动基础上修复：\n\n%s\n"
                   % (rnd, stat.strip()[-3000:] or "（无改动）",
                      "\n\n".join("%d. %s" % (i + 1, x) for i, x in enumerate(feedback))))
    return prompt


def _round_retry(job, stage, problems, cut_note):
    feedback = list(problems) + ([cut_note] if cut_note else [])
    try:
        from . import lessons
        sigs = lessons.record(job.run_id, stage, problems)
        again = lessons.repeated(job.state.get("sigs"), sigs)
        # Free-text review complaints about the same defect are worded
        # differently every round (b4: 4 review fails, never matched).
        # Two failed rounds in a row at the same stage count as a repeat.
        if not again and job.state.get("last_fail_stage") == stage:
            again = ["%s-twice" % stage]
        job.state["last_fail_stage"] = stage
        job.state["sigs"] = sorted(set(job.state.get("sigs") or []) | set(sigs))
        if again:
            # Same problem a second time: the method did not work.
            # Change it instead of retrying the same way.
            if job.state.get("tier", 1) < len(CODER_TIERS) - 1:
                job.state["tier"] = job.state.get("tier", 1) + 1   # stronger model next round
            else:
                job.state["effort"] = "high"
            feedback = list(feedback) + [
                "注意：同一类问题（%s）已经第二次出现，说明上一轮的做法无效。"
                "请先重新分析原因，换一种实现方法，不要重复上一轮的改法。" % "、".join(again)]
            job.step("换方法", "重复的问题：%s；下一轮用 %s，并要求换做法" % (
                "、".join(again), CODER_TIERS[min(job.state.get("tier", 1), len(CODER_TIERS) - 1)][0]))
    except Exception as e:
        job.step("经验记录失败", str(e)[:300], 0, "error")
    job.state["verified_round"] = None
    job.state["pending_feedback"] = feedback
    job.state["last_problems"] = problems
    job.save()


def _run_rounds(job, p, *, revision, build_prompt, retry, publish):
    """Run both project and revision checks through one checkpointed loop.

    A verified checkpoint skips coding even at MAX_ROUNDS. New-site/self
    resumes historically re-check without recording the same round again;
    revisions re-save successful checks and record any new failure.
    """
    while True:
        rnd = job.state.get("round", 0)
        recheck = bool(rnd and job.state.get("verified_round") == rnd)
        cut_note = None
        if not recheck:
            if rnd >= MAX_ROUNDS:
                problems = "；".join(job.state.get("last_problems") or [])[:1500]
                if revision:
                    raise EngineError("已做 %d 轮仍未通过：%s" % (rnd, problems))
                raise EngineError("已做 %d 轮仍未通过，最后的问题：%s" % (MAX_ROUNDS, problems))
            rnd += 1
            job.state["round"] = rnd
            job.save()
            out = codex_round(job, build_prompt(job, p))
            job.state["last_summary"] = out.get("text", "")
            if not revision and out.get("token_limit_hit"):
                cut_note = ("上一轮因用量过大（%d token）被中止，工作区里是它做到的部分。下一轮请更聚焦：只读和改必要的文件，"
                                "不要反复运行全量测试，只跑相关的测试文件。" % int((out.get("usage") or {}).get("total_tokens") or 0))
        ok, problems, evidence = verify(job, p)
        resumed_project = recheck and not revision
        label = "程序验收（续跑复查）" if resumed_project else "程序验收 第 %d 轮" % rnd
        job.step(label, "通过" if ok else "；".join(problems)[:1500], 0, "ok" if ok else "error")
        stage = "verify"
        if ok:
            if not resumed_project:
                job.state["verified_round"] = rnd
                job.save()
            stage = "review"
            summary = job.state.get("last_summary", "") if resumed_project else job.state["last_summary"]
            ok, problems = review(job, p, summary, evidence)
            if ok:
                publish(job, p, summary, evidence)
                return
        if resumed_project:
            job.state.update(verified_round=None, pending_feedback=problems)
            job.save()
        else:
            retry(job, stage, problems, cut_note)


def run(run_id):
    job = Job(run_id)
    try:
        _set_task(job, "running", "")
        p = plan(job)
        prepare_workspace(job, p)
        _run_rounds(job, p, revision=False, build_prompt=_round_prompt,
                    retry=_round_retry, publish=deliver)
    except Stop as s:
        job.step("停止", s.msg, 0, "error")
        _set_task(job, "ready" if s.status == "interrupted" else "blocked", s.msg)
        _finish(job, s.status, s.msg)
    except Exception as e:
        import traceback
        tb = traceback.format_exc()
        msg = "%s: %s" % (type(e).__name__, e)
        job.step("失败", msg + "\n" + tb[-1500:], 0, "error")
        _set_task(job, "blocked", msg)
        _finish(job, "failed", msg)
        try:
            from . import autonomy
            rid = autonomy.on_engine_failure(job.run_id, job.instruction, e, tb)
            if rid:
                job.step("自修复", "已发起自修复任务 run #%d" % rid)
        except Exception:
            pass
