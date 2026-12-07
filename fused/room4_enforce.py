# ONE-OS copy of Room 4 room4_enforce.py (2026-12-01).
# Paths re-pointed to ONE-OS data dir; Room 4 files untouched.
# V39 (2026-12-02): the budget FILE is the sole authority for the cap
# (`budget`) and `used`. ONE_BUDGET_TOTAL is only the default initial
# value for an explicit operator bootstrap of a NEW file; no write path
# may use it to overwrite the file's own `budget` again.
#!/usr/bin/env python3
"""Room 4 enforcement module — server-side ONLY (2026-11-30).

Two hard rules the user ordered for Room 4:
  1. Token budget: 1,000,000 tokens total, cumulative, Room 4 only.
     No round limit, no other limits. When the budget is used up,
     Room 4 STOPS and escalates to the user (no auto-refill, no
     silent continuation, no spending past the cap).
  2. Anti-repetition: a message adding no new information (no new
     fact / argument / proposal / evidence) is empty talk. Three
     consecutive rounds of empty talk -> BAN the discussion and
     re-discuss from a fresh angle. Detection is by meaning
     (content overlap), not exact string match.

This module is the ONLY place that touches the budget file and the
Room 4 change log. The Room 4 switchboard copy and the Room 4 API
routes import it. Room 4's AIs must NEVER edit this file: it is
program code (enforcement), not a rule file. Every enforcement
event is written to the change log so the user can review it.

The change-log file is the durable record. The history-store ledger
entry is a convenience copy for the page; the page's own history
POST (last-write-wins) may supersede it, exactly like Room 3's
server ledger entries.
"""
import fcntl
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone

ONE_BUDGET_TOTAL = int(os.environ.get("ONE_BUDGET_TOTAL", "1000000"))
# 预算文件默认仍是生产路径（行为不变）；调试实例可经 ONE_BUDGET_FILE
# 环境变量重指向自己的预算文件，避免调试调用写进生产计数器。
# 此前是写死的绝对路径：任何导入真实 fused 模块的进程（包括调试实例）
# 都会写生产预算文件，与 db.read_global_budget（跟 ONE_DB 走）不一致。
# Change log / history live next to the instance's database (ONE_DB),
# or in ONE_DATA_DIR when set. Default is unchanged for production
# (/root/one-os/data). Before this they were hard-coded, so an isolated
# instance wrote its call history into production's data directory.
_DATA_DIR = os.environ.get("ONE_DATA_DIR") or (
    os.path.dirname(os.environ["ONE_DB"]) if os.environ.get("ONE_DB") else "/root/one-os/data")
BUDGET_FILE = os.environ.get("ONE_BUDGET_FILE") or os.path.join(_DATA_DIR, "one-budget.json")
CHANGELOG_FILE = os.path.join(_DATA_DIR, "one-change-log.jsonl")
HISTORY_FILE = os.path.join(_DATA_DIR, "one-history.json")
HISTORY_MAX = 5 * 1024 * 1024


class Room4BudgetExceeded(RuntimeError):
    """Room 4's 1,000,000-token budget is used up. Stop, ask the user."""


class BudgetConfigError(RuntimeError):
    """Budget file missing / corrupt / unreadable: FAIL-STOP.
    Never auto-create a default file, never fall back to a default cap.
    New paid calls must be refused and the error reported."""


class BudgetReconcileRequired(RuntimeError):
    """An `uncertain` (timeout / unknown-result) reservation with the same
    key is still pending reconciliation: a retry is blocked until the
    earlier call's outcome is reconciled."""


# ---------------------------------------------------------------- budget

def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _cst_hhmm():
    cst = datetime.now(timezone.utc) + timedelta(hours=8)
    return "%02d:%02d" % (cst.hour, cst.minute)


# ---------------------------------------------------------------- budget
# V39 (2026-12-02) 预算系统修复。根因（8131 验证的 18,446 幻影花费）：
# meter 把“用量可解析”等同于“调用发生过”，结算路径没有任何费用状态
# 通道——用量一缺失，预留就无主沉淀。本次修通道，不只修一行。
#
# 规则（用户 2026-12-02 ~19:15 定）：
#  1. 预算文件是上限（budget）与已用（used）的唯一权威；写路径永远不
#     写 budget，只有 operator 的 bootstrap_budget_file /
#     set_budget_total 能写（带审计记录）。
#  2. 结算五态由调用方显式传入，绝不由“用量缺失”推断：
#     known（有真实用量，按实结算）、unknown（真实调用成功但无用量：
#     保留预留、挂 pending 待结算，绝不退还）、none（确认未产生费用才
#     全额退）、uncertain（超时/结果未知：保留额度、挂 pending、禁盲目
#     重试）、simulated（模拟测试：拒绝写入真实账本）。
#  3. 每笔预留带唯一编号，结算按编号幂等；pending 列表持久化在预算
#     文件里，重启不丢，永不静默退还、永不静默丢弃。
#  4. 配置缺失/损坏/读取失败 → BudgetConfigError，失败即停：拒绝新的
#     付费调用并报告异常，不自动建默认文件、不回落默认上限。


def _audit_path():
    """Audit trail lives beside the budget file it governs, so test and
    production audits never mix."""
    return BUDGET_FILE + ".audit.jsonl"


def _audit(kind, **fields):
    """Append one audit line. Never raises (accounting evidence must not
    break a call). Rotates the file past 1 MiB, keeping the last 2000
    lines."""
    try:
        entry = {"ts": _now_iso(), "kind": kind}
        entry.update(fields)
        path = _audit_path()
        if os.path.exists(path) and os.path.getsize(path) > 1024 * 1024:
            try:
                with open(path, encoding="utf-8") as f:
                    lines = f.readlines()[-2000:]
                with open(path, "w", encoding="utf-8") as f:
                    f.writelines(lines)
            except Exception:
                pass
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        pass


def _validate_budget_data(data):
    """Raise BudgetConfigError unless data is a usable budget file.
    Accepts the historic shape {"budget": int, "used": int}; `pending`
    defaults to [] when absent. Integral floats are coerced to int."""
    if not isinstance(data, dict):
        raise BudgetConfigError("预算文件损坏：顶层不是 JSON 对象：%s" % BUDGET_FILE)
    budget = data.get("budget")
    if isinstance(budget, bool) or not isinstance(budget, (int, float)) \
            or budget <= 0 or int(budget) != budget:
        raise BudgetConfigError("预算文件损坏：budget 字段不合法（须为正整数）：%s" % BUDGET_FILE)
    used = data.get("used")
    if isinstance(used, bool) or not isinstance(used, (int, float)) \
            or used < 0 or int(used) != used:
        raise BudgetConfigError("预算文件损坏：used 字段不合法（须为非负整数）：%s" % BUDGET_FILE)
    data["budget"] = int(budget)
    data["used"] = int(used)
    pending = data.get("pending", [])
    if not isinstance(pending, list):
        raise BudgetConfigError("预算文件损坏：pending 字段不合法（须为列表）：%s" % BUDGET_FILE)
    for e in pending:
        if not isinstance(e, dict) or not isinstance(e.get("id"), str) \
                or not e.get("id"):
            raise BudgetConfigError("预算文件损坏：pending 项缺 id：%s" % BUDGET_FILE)
        amount = e.get("amount")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) \
                or amount < 0 or int(amount) != amount:
            raise BudgetConfigError("预算文件损坏：pending 项 amount 不合法：%s" % BUDGET_FILE)
        if e.get("state") not in ("reserved", "unknown", "uncertain"):
            raise BudgetConfigError("预算文件损坏：pending 项 state 不合法：%s" % BUDGET_FILE)


def _read_budget_locked(f):
    """Read + validate the budget file under an already-held lock.
    Raises BudgetConfigError on any problem. Never invents a default."""
    try:
        f.seek(0)
        data = json.load(f)
    except json.JSONDecodeError as e:
        raise BudgetConfigError("预算文件损坏无法解析：%s：%s" % (BUDGET_FILE, e))
    except Exception as e:
        raise BudgetConfigError("预算文件读取失败：%s：%s" % (BUDGET_FILE, e))
    _validate_budget_data(data)
    data.setdefault("pending", [])
    return data


def _write_budget_locked(f, data):
    """Write back under an already-held lock. Preserves the file's own
    `budget` field: NO write path in this module may set it from an
    environment default. Only the explicit operator functions
    bootstrap_budget_file / set_budget_total write `budget`."""
    data["updated_at"] = _now_iso()
    f.seek(0)
    f.truncate()
    json.dump(data, f, ensure_ascii=False)
    f.flush()
    os.fsync(f.fileno())


def _open_budget(mode):
    """Open the budget file, translating a missing/unopenable file into
    BudgetConfigError (fail-stop: never auto-create)."""
    try:
        return open(BUDGET_FILE, mode, encoding="utf-8")
    except FileNotFoundError:
        raise BudgetConfigError(
            "预算文件缺失：%s（须由 operator 显式引导创建，不自动建默认文件）" % BUDGET_FILE)
    except OSError as e:
        raise BudgetConfigError("预算文件无法打开：%s：%s" % (BUDGET_FILE, e))


def ensure_budget_file():
    """Validate the budget file exists and parses. Returns budget_status().
    Raises BudgetConfigError when missing / corrupt / invalid: callers
    must refuse new paid calls, never silently create a default file."""
    with _open_budget("r") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_SH)
        try:
            _read_budget_locked(f)
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    return budget_status()


def bootstrap_budget_file(total=None, actor="operator", reason=""):
    """Operator-only: create a NEW budget file with an authorized total.
    `total` defaults to ONE_BUDGET_TOTAL (the env value, only as an
    explicit-bootstrap initial value). Refuses when the file already
    exists (never overwrite). This is one of only two code paths that
    write the `budget` field; the other is set_budget_total. AI-callable
    code must never call these."""
    if total is None:
        total = ONE_BUDGET_TOTAL
    if not isinstance(total, int) or isinstance(total, bool) or total <= 0:
        raise ValueError("bootstrap 总额须为正整数")
    if os.path.exists(BUDGET_FILE):
        raise BudgetConfigError("预算文件已存在，拒绝覆盖：%s" % BUDGET_FILE)
    parent = os.path.dirname(BUDGET_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)
    data = {"budget": total, "used": 0, "updated_at": _now_iso(),
            "pending": []}
    fd = os.open(BUDGET_FILE, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with os.fdopen(os.dup(fd), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)
    _audit("bootstrap", budget=total, actor=actor, reason=reason)
    return budget_status()


def set_budget_total(total, actor="operator", reason=""):
    """Operator-only: change the budget cap. Requires a non-empty reason
    (audit). Reads the current file (must exist and be valid), records
    old -> new in the audit trail. This is the only other code path that
    writes the `budget` field; reserve / settle / restart never touch it.
    AI (including 1 号's own agents) has no endpoint or executor that
    reaches this function."""
    if not isinstance(total, int) or isinstance(total, bool) or total <= 0:
        raise ValueError("预算总额须为正整数")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("改预算上限须写明原因（审计）")
    with _open_budget("r+") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            data = _read_budget_locked(f)
            old = data["budget"]
            data["budget"] = total
            _write_budget_locked(f, data)
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    _audit("set_budget_total", old=old, new=total, actor=actor,
           reason=reason)
    return budget_status()


def budget_status():
    """Current budget state (read-only snapshot) from the FILE's own
    `budget` field. Raises BudgetConfigError when the file is missing,
    corrupt or unreadable (fail-stop: callers must refuse new paid
    calls)."""
    with _open_budget("r") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_SH)
        try:
            data = _read_budget_locked(f)
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    budget = data["budget"]
    used = data["used"]
    remaining = max(0, budget - used)
    return {"budget": budget, "used": used,
            "remaining": remaining, "exhausted": remaining <= 0,
            "updated_at": data.get("updated_at"),
            "pending": len(data.get("pending") or [])}


def _estimate_prompt_tokens(messages):
    """Conservative prompt-token estimate (no model call): CJK chars
    cost ~0.6 tokens each, other chars ~0.25, each attached image
    ~1,000 tokens (downscaled to <=1024px). Deliberately high so the
    reservation almost never underestimates the real prompt cost."""
    total = 0.0
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        if isinstance(content, str):
            total += _text_tokens(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    total += _text_tokens(str(part.get("text") or ""))
                elif part.get("type") == "image_url":
                    total += 1000
    return int(total) + 1


def _text_tokens(text):
    cjk = 0
    other = 0
    for ch in text:
        o = ord(ch)
        if (0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF
                or 0x3000 <= o <= 0x303F or 0xFF00 <= 0xFFEF):
            cjk += 1
        else:
            other += 1
    return int(cjk * 0.6 + other * 0.25) + 1


def _new_reservation_id():
    import uuid
    return "res-" + uuid.uuid4().hex[:16]


def budget_reserve(messages, max_tokens, key=None, role=None, model=None):
    """Reserve budget for one model call. Returns
    (reservation_id, reserved, allowed). The reservation is recorded in
    the file's `pending` list under the same file lock, so a crash
    between reserve and settle leaves a traceable pending entry (never
    a number with no owner). The cap is read from the FILE's `budget`
    field. Raises Room4BudgetExceeded when nothing is left, and
    BudgetReconcileRequired when an `uncertain` reservation with the
    same key is still pending (retry only after reconciliation)."""
    prompt_est = _estimate_prompt_tokens(messages)
    with _open_budget("r+") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            data = _read_budget_locked(f)
            if key is not None:
                for e in data.get("pending") or []:
                    if e.get("key") == key and e.get("state") == "uncertain":
                        raise BudgetReconcileRequired(
                            "存在未对账的超时预留（%s），须先对账再重试" % e.get("id"))
            budget = data["budget"]
            used = data["used"]
            remaining = budget - used
            if remaining <= 0:
                raise Room4BudgetExceeded(
                    "4 号 token 预算已用完（%d/%d），已停止，"
                    "请找用户决定是否继续。" % (used, budget))
            if prompt_est >= remaining:
                raise Room4BudgetExceeded(
                    "4 号 token 剩余额度（%d）不够发这一次调用（预估提示词约 %d），"
                    "已停止，请找用户决定是否继续。" % (remaining, prompt_est))
            allowed = min(int(max_tokens or 0), remaining - prompt_est)
            if allowed < 1:
                raise Room4BudgetExceeded(
                    "4 号 token 剩余额度（%d）不够发这一次调用，已停止，"
                    "请找用户决定是否继续。" % remaining)
            reserved = prompt_est + allowed
            res_id = _new_reservation_id()
            data["used"] = used + reserved
            entry = {"id": res_id, "amount": reserved, "state": "reserved",
                     "key": key, "created": _now_iso(),
                     "role": role, "model": model}
            data.setdefault("pending", []).append(entry)
            _write_budget_locked(f, data)
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    _audit("reserve", reservation=res_id, amount=reserved, key=key,
           role=role, model=model)
    return res_id, reserved, allowed


def budget_settle(reservation_id, state, actual_total=None, evidence=None):
    """Settle one reservation by its id, with an explicit cost state.
    Returns (ok, info). Never raises for a bad id / state (idempotent
    no-op + audit warning); raises BudgetConfigError only when the
    budget FILE itself cannot be read or written.
    States (the caller must decide; never infer from missing usage):
      known     — real call, real usage: used -= reserved - actual.
      unknown   — real call succeeded but the response carried no usage:
                  the reservation STAYS spent, the pending entry is marked
                  `unknown` for later reconciliation. NEVER a refund.
      none      — confirmed no cost (gate refused before the call, the
                  call never reached the relay, or an explicitly marked
                  test double): full refund of the reservation.
      uncertain — timeout / error / result unknown: the reservation STAYS
                  spent, the pending entry is marked `uncertain`; a retry
                  with the same key is blocked until reconciled.
      simulated — a simulated / test call: REFUSED. Simulated calls must
                  never touch the real ledger; settling one (or settling
                  an id that was never reserved) is a no-op + warning.
    """
    if state not in ("known", "unknown", "none", "uncertain", "simulated"):
        return False, {"error": "bad_state", "state": state}
    if state == "simulated":
        _audit("settle_refused", reservation=reservation_id, state=state,
               reason="simulated call must never settle the real ledger")
        return False, {"error": "simulated_refused"}
    if state == "known":
        try:
            actual = int(actual_total)
        except (TypeError, ValueError):
            return False, {"error": "actual_required", "state": state}
        if actual < 0:
            return False, {"error": "actual_required", "state": state}
    else:
        actual = None
    with _open_budget("r+") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            data = _read_budget_locked(f)
            pending = data.get("pending") or []
            entry = None
            for e in pending:
                if e.get("id") == reservation_id:
                    entry = e
                    break
            if entry is None:
                _audit("settle_refused", reservation=reservation_id,
                       state=state, reason="unknown_or_already_settled")
                return False, {"error": "unknown_or_already_settled"}
            used = data["used"]
            if state == "known":
                data["used"] = max(0, used - entry["amount"] + actual)
                data["pending"] = [e for e in pending if e is not entry]
                outcome = {"settled": actual,
                           "refunded": entry["amount"] - actual}
            elif state == "none":
                data["used"] = max(0, used - entry["amount"])
                data["pending"] = [e for e in pending if e is not entry]
                outcome = {"settled": 0, "refunded": entry["amount"]}
            elif state == "unknown":
                entry["state"] = "unknown"
                if evidence:
                    entry["evidence"] = str(evidence)[:500]
                outcome = {"settled": None, "kept": entry["amount"],
                           "pending": "unknown"}
            else:  # uncertain
                entry["state"] = "uncertain"
                if evidence:
                    entry["evidence"] = str(evidence)[:500]
                outcome = {"settled": None, "kept": entry["amount"],
                           "pending": "uncertain"}
            _write_budget_locked(f, data)
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    _audit("settle", reservation=reservation_id, state=state, **outcome)
    return True, outcome


def list_pending():
    """Read-only: pending reservations (id, amount, state, key, created,
    role, model, evidence). Raises BudgetConfigError when the file is
    missing / corrupt. This is the reconciliation entry point: run it at
    startup and before any retry of a failed call."""
    with _open_budget("r") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_SH)
        try:
            data = _read_budget_locked(f)
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    return [dict(e) for e in (data.get("pending") or [])]


def budget_reconcile(reservation_id, state, actual_total=None,
                     evidence=None):
    """Resolve one pending reservation with evidence. Only `known`
    (with a real total) or `none` (confirmed no cost) resolve it;
    `unknown` / `uncertain` as a resolution are refused — the entry
    stays pending. Returns (ok, info). Raises BudgetConfigError only
    when the file itself cannot be read or written."""
    if state == "known":
        return budget_settle(reservation_id, "known", actual_total,
                             evidence)
    if state == "none":
        return budget_settle(reservation_id, "none", None, evidence)
    _audit("reconcile_refused", reservation=reservation_id, state=state,
           reason="only known/none resolve a pending entry")
    return False, {"error": "state_cannot_resolve", "state": state}


def classify_call_error(http_status=None, error_text=""):
    """'none' only when the evidence proves no generation happened
    (HTTP 4xx rejection: the relay refused the request before
    generating). Everything else — timeout, 5xx, connection failure,
    unknown — is 'uncertain': keep the reservation and reconcile.
    Conservative by design: when in doubt, keep (never under-count)."""
    if isinstance(http_status, int) and 400 <= http_status < 500:
        return "none"
    text = str(error_text or "")
    if re.search(r"(?i)(error|code|http|status)[^0-9]{0,12}4\d\d\b", text):
        return "none"
    return "uncertain"


# ------------------------------------------------------- repetition check

_STOPWORDS = set(
    "的了是在和与或但如果那么然后所以因为由于虽然尽管为了通过进行可以应该需要"
    "我们你们他们这个那个这些那些什么怎么为什么如何是否是不是有没有一个一下"
    "就都也还对向把被给让由从到以及并或且呢吗吧啊哦嗯好的收到明白了解清楚"
    "我你他她它您咱们大家".split())
_STOPWORD_CHARS = set(
    "的了是在和与或但如果那么然后所以因为由于虽然尽管为了通过进行可以应该需要"
    "我们你们他们这个那个这些那些什么怎么为什么如何是否是不是有没有一个一下"
    "就都也还对向把被给让由从到以及并或且呢吗吧啊哦嗯我你他她它您咱们大家")
# Generic agreement words: a message made of (almost) only these adds
# no fact/argument/proposal/evidence — it is pure agreement.
_AGREE_WORDS = set(
    ["同意", "赞同", "赞成", "没错", "对的", "就是", "这样", "没问题", "好的",
     "可以", "行", "收到", "明白", "了解", "清楚", "观点", "看法", "想法",
     "没错", "正是", "确实", "是的", "对", "嗯"])


def _normalize(text):
    return re.sub(r"\s+", "", str(text or "").lower())


def _content_tokens(text):
    """Meaning tokens: CJK character unigrams (stopword chars removed)
    + ASCII words. Two messages saying the same thing in different
    words still share most of these tokens; a message with new facts
    does not. Unigrams (not bigrams): Chinese paraphrases swap the
    words, so bigrams rarely survive a rewording — unigrams are the
    stabler signal."""
    norm = _normalize(text)
    toks = set()
    for ch in norm:
        if "\u4e00" <= ch <= "\u9fff" and ch not in _STOPWORD_CHARS:
            toks.add(ch)
    for w in re.findall(r"[a-z0-9_]+", norm):
        if len(w) >= 2 and w not in _STOPWORDS:
            toks.add(w)
    return toks


def _bigrams(text):
    norm = _normalize(text)
    chars = [ch for ch in norm if "\u4e00" <= ch <= "\u9fff"]
    out = set()
    for i in range(len(chars) - 1):
        out.add(chars[i] + chars[i + 1])
    return out


def _jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _is_pure_agreement(text, toks):
    """A short message made of (almost) only agreement words."""
    if len(toks) > 15:
        return False
    norm = _normalize(text)
    rest = norm
    for w in sorted(_AGREE_WORDS, key=len, reverse=True):
        rest = rest.replace(w, "")
    rest = "".join(ch for ch in rest if ch not in _STOPWORD_CHARS)
    rest = re.sub(r"[a-z0-9_]+", "", rest)
    return len(rest) <= 2


def is_empty_talk(new_text, prior_texts):
    """Is `new_text` empty talk vs. `prior_texts` (same claim /
    conclusion, reworded, no new fact/argument/proposal/evidence)?
    Returns (is_empty, info dict with new_ratio and max_jaccard).
    Detection is by meaning (token overlap), not exact string match.

    Calibrated 2026-11-30 (see unit test): catches exact repeats,
    near-duplicates, heavy-overlap restatements and pure agreements.
    KNOWN LIMIT (honest): a fully reworded paraphrase that swaps in
    mostly different vocabulary scores the same as a productive
    elaboration on the same topic (both ~0.55 new-ratio) — no overlap
    threshold separates them. Those cases are NOT caught by this
    programmatic detector; the 1,000,000-token budget is the backstop,
    and a model-based judge is the follow-up if the user wants the
    paraphrase case caught too."""
    new_toks = _content_tokens(new_text)
    if not new_toks:
        return True, {"new_ratio": 0.0, "max_jaccard": 0.0, "tokens": 0}
    if _is_pure_agreement(new_text, new_toks):
        return True, {"new_ratio": 0.0, "max_jaccard": 0.0,
                      "tokens": len(new_toks), "agreement": True}
    prior_sets = [_content_tokens(p) for p in (prior_texts or [])]
    union_prior = set()
    for s in prior_sets:
        union_prior |= s
    if not union_prior:
        return False, {"new_ratio": 1.0, "max_jaccard": 0.0,
                       "tokens": len(new_toks)}
    new_ratio = len(new_toks - union_prior) / len(new_toks)
    max_jac = max((_jaccard(new_toks, s) for s in prior_sets), default=0.0)
    new_bi = _bigrams(new_text)
    max_jac_bi = 0.0
    for p in (prior_texts or []):
        max_jac_bi = max(max_jac_bi, _jaccard(new_bi, _bigrams(p)))
    # Empty talk: almost nothing new (<25% new tokens) OR a near
    # duplicate of one earlier message (unigram Jaccard > 0.7 or
    # bigram Jaccard > 0.6).
    is_empty = new_ratio < 0.25 or max_jac > 0.7 or max_jac_bi > 0.6
    return is_empty, {"new_ratio": round(new_ratio, 3),
                      "max_jaccard": round(max(max_jac, max_jac_bi), 3),
                      "tokens": len(new_toks)}


def strip_html_text(html):
    """Visible text of an HTML page (tags/attributes/scripts removed),
    for the stage-8 fix comparison."""
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", str(html or ""))
    text = re.sub(r"(?is)<!--.*?-->", " ", text)
    text = re.sub(r"(?is)<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _norm_html(html):
    return re.sub(r"\s+", "", str(html or ""))


def is_identical_html(new_html, prior_html):
    """Strict identity for fix outputs: same page after whitespace
    normalisation. A real fix that changes even one character counts
    as a new attempt; only byte-identical repeats count."""
    if not prior_html:
        return False
    return _norm_html(new_html) == _norm_html(prior_html)


class RepetitionTracker:
    """Counts consecutive empty-talk rounds. Ban at 3."""

    BAN_AT = 3

    def __init__(self):
        self.prior_texts = []
        self.streak = 0

    def observe(self, text):
        """Feed one message. Returns (is_empty, streak, info)."""
        is_empty, info = is_empty_talk(text, self.prior_texts)
        self.prior_texts.append(text)
        self.streak = self.streak + 1 if is_empty else 0
        return is_empty, self.streak, info

    def banned(self):
        return self.streak >= self.BAN_AT

    def reset(self):
        self.prior_texts = []
        self.streak = 0


def detect_chat_repetition(assistant_texts):
    """Walk assistant messages in order; return the trailing run of
    consecutive empty-talk messages (count, last info). Ban when the
    trailing run reaches 3."""
    tracker = RepetitionTracker()
    for t in assistant_texts or []:
        tracker.observe(t)
    return tracker.streak, tracker.prior_texts


def repetition_precheck(assistant_texts):
    """Chat-route pre-check (2026-11-30, user order): walk the assistant
    messages in order; ban when the trailing run of consecutive
    empty-talk rounds reaches 3 (the first message is the baseline, so
    4 identical messages in a row = 3 rounds without new information).
    Returns (banned, info). On a ban, logs the event (which round, what
    was repeated, why) to the change log + history ledger. Never raises
    (fail-open: a detector error must not block chat)."""
    try:
        streak, _ = detect_chat_repetition(assistant_texts)
        if streak >= RepetitionTracker.BAN_AT:
            log_room4_event(
                "repetition_ban", "room4-chat",
                "聊天连续 %d 条消息无新信息，已叫停（4 号防重复规则），0 token 花费。"
                % streak,
                why="三轮无新信息（用户 2026-11-30 命令：三轮就禁止，重新讨论）",
                extra={"streak": streak})
            return True, {"streak": streak}
        return False, {"streak": streak}
    except Exception:
        return False, {}


# ------------------------------------------------------------- change log

def _history_lock_path():
    return HISTORY_FILE + ".lock"


def log_room4_event(kind, actor, summary, before=None, after=None,
                    why=None, extra=None):
    """Record one Room 4 event in BOTH places: the dedicated
    change-log file (durable) and the history store's ledger (so the
    page shows it). Never raises. `kind`: e.g. repetition_ban,
    budget_exhausted, rule_change, lesson, pitfall, build."""
    entry = {"ts": _now_iso(), "kind": kind, "actor": actor,
             "summary": summary}
    if before is not None:
        entry["before"] = before
    if after is not None:
        entry["after"] = after
    if why:
        entry["why"] = why
    if extra:
        entry["extra"] = extra
    try:
        with open(CHANGELOG_FILE, "a", encoding="utf-8") as f:
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            finally:
                try:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
    except Exception:
        pass
    # Convenience copy into the history store's ledger (same shape as
    # Room 3's ledger entries). The page's next full-history POST may
    # supersede it (last-write-wins); the change-log file above is
    # the durable record.
    try:
        lock_fd = os.open(_history_lock_path(),
                          os.O_CREAT | os.O_WRONLY, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            try:
                with open(HISTORY_FILE, encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                data = {}
            ledger = data.get("ledger")
            if not isinstance(ledger, list):
                ledger = []
            ledger.append({"time": _cst_hhmm(), "roleId": actor,
                           "model": kind, "tokens": 0, "result": summary})
            data["ledger"] = ledger[-200:]
            data["updated_at"] = _now_iso()
            for k in ("transcript", "lessons", "evidence", "pitfalls"):
                if not isinstance(data.get(k), list):
                    data[k] = []
            tmp = HISTORY_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, HISTORY_FILE)
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)
    except Exception:
        pass


def write_room4_history(data):
    """Atomic, cross-process-locked write of the full Room 4 history
    (used by the API's POST /api/room4/history)."""
    lock_fd = os.open(_history_lock_path(), os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        tmp = HISTORY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, HISTORY_FILE)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


def read_room4_history():
    """Read the Room 4 history store (empty shape on any problem)."""
    empty = {"transcript": [], "lessons": [], "evidence": [],
             "ledger": [], "pitfalls": [], "updated_at": None}
    try:
        lock_fd = os.open(_history_lock_path(),
                          os.O_CREAT | os.O_RDONLY, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_SH)
            try:
                with open(HISTORY_FILE, encoding="utf-8") as f:
                    d = json.load(f)
            except Exception:
                return empty
            if not isinstance(d, dict):
                return empty
            out = dict(empty)
            for k in ("transcript", "lessons", "evidence", "ledger",
                      "pitfalls"):
                if isinstance(d.get(k), list):
                    out[k] = d[k]
            if isinstance(d.get("updated_at"), str):
                out["updated_at"] = d["updated_at"]
            return out
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)
    except Exception:
        return empty
