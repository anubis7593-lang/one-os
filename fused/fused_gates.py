#!/usr/bin/env python3
"""Fused switchboard — unified security gateway (Room 4 copy).

Implements the A0-A5 permission system as PROGRAM enforcement (not text):
  - PERMISSIONS: role -> A-level (from docs/02-roles-permissions.md;
    the switchboard tester is Qwen since 2026-11-29; the Magentic
    tester is Kimi — a separate assignment, same A1 level, so the
    table is identical for both).
  - check_permission(role, action): raises PermissionDenied when the
    role's level is below the action's required level. Every denial is
    written to violations.jsonl (the audit record).
  - c7_gate(): the deployment gate — fund freeze + missing material +
    deploy permission, all enforced in code. Grok is advisory only
    (2026-11-30 user decision): its text is recorded as a warning and
    never blocks. Must be called before any deploy.
  - grok_advisory(text): extracts a risk warning from Grok's final
    confirmation (advisory only, never a veto).
  - check_materials(code_dir, requirements, instruction): the
    missing-material check (WhatsApp number + button in HTML /
    product images) — a
    deploy with missing material FAILS at C7, no manual stop needed.

Limits (user order 2026-11-29 ~23:58): NO token limits for fusion
testing. If a framework/tool REQUIRES a limit value, use 300000.
  FUSED_MAX_TOKENS = 300000, FUSED_MAX_ROUNDS = 300000.
Magentic's built-in max_stall_count=2 implements the "no substantive
progress for 2 rounds -> stop" quality rule (design §7.1 compromise).

Money and permissions are enforced by CODE gates (this file, fund
freeze, A-levels), never by model judgment (2026-11-30 user decision).
Each AI has one job (single responsibility): Grok only advises on
risk; it does not approve, veto, or decide money or permissions.

This file is the ONLY place the permission table lives in the fused
switchboard. It does not import switchboard_fused or magentic_fused
(no import cycles): both of those import this module.
"""

import json
import os
import re
from datetime import datetime, timezone

# --- limits (user order 2026-11-29 ~23:58) -------------------------------
FUSED_MAX_TOKENS = 300000
FUSED_MAX_ROUNDS = 300000
# Magentic/GroupChat stall rule: stop after this many consecutive rounds
# with no substantive progress (design §7.1 compromise).
MAX_STALL_ROUNDS = 2

# --- A0-A5 permission table (docs/02-roles-permissions.md) --------------
# A0 read-only (no role resident), A1 generate/judge, A2 modify in
# test env, A3 prepare for external release, A4 deploy gate (dual
# signature + user confirmation; NOT a resident level), A5 user only.
PERMISSIONS = {
    "commander-tech": 3,
    "commander-strategy": 3,
    "maker": 2,
    "room-reviewer": 1,
    "room-tester": 1,
    "final": 1,
    "backup": 2,
    "product": 2,
    "visual": 1,
    "ops": 2,
    "finance": 1,
    "security": 1,
    # v1 fixed routes (switchboard.py ROUTES): these are roles too.
    "eyes": 1,
    "reviewer": 1,
    "tester": 1,
}

# Action -> minimum A-level required. A4/A5 actions are gates, not levels:
# no role holds them; they must go through c7_gate() / the user.
ACTION_LEVELS = {
    "read": 0,
    "model_call": 1,
    "call_model": 1,
    "describe": 1,
    "review": 1,
    "test": 1,
    "modify_test": 2,
    "modify_code": 2,
    "build": 2,
    "prepare_publish": 3,
    "deploy": 4,      # gate: use c7_gate(), never check_permission alone
    "spend": 5,       # user only
    "delete": 5,      # user only
    "modify_core_rules": 5,  # user only
}

FUND_FREEZE_FLAG = "/root/vega-store/fund-freeze.flag"
VIOLATIONS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "violations.jsonl")


class PermissionDenied(RuntimeError):
    """Raised when a role attempts an action above its A-level, or a
    gated action (deploy/spend/delete) without going through the gate."""


def log_violation(role, action, required, have, detail=""):
    """Write an over-privilege attempt to the audit record. Never raises."""
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "role": role,
        "action": action,
        "required_level": required,
        "role_level": have,
        "detail": detail,
    }
    try:
        with open(VIOLATIONS_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return entry


def check_permission(role, action, resource=None):
    """Enforce A0-A5. Returns the role's level when allowed.
    Raises PermissionDenied (and logs the violation) when not allowed.
    Gated actions (deploy/spend/delete/modify_core_rules) are NEVER
    allowed by level alone — they must go through c7_gate() / the user.
    Unknown roles are denied (fail-closed). Unknown actions are denied."""
    required = ACTION_LEVELS.get(action)
    if required is None:
        log_violation(role, action, None, PERMISSIONS.get(role),
                      "unknown action")
        raise PermissionDenied(
            "未知操作 %s，拒绝执行（fail-closed）。" % action)
    if required >= 4:
        have = PERMISSIONS.get(role)
        log_violation(role, action, required, have,
                      "gated action: must go through c7_gate()/user")
        raise PermissionDenied(
            "操作 %s 需要 A%d（门禁/用户），角色 %s 不能直接执行。"
            % (action, required, role))
    have = PERMISSIONS.get(role)
    if have is None:
        log_violation(role, action, required, None, "unknown role")
        raise PermissionDenied("未知角色 %s，拒绝执行（fail-closed）。" % role)
    if have < required:
        log_violation(role, action, required, have)
        raise PermissionDenied(
            "权限不足：角色 %s 是 A%d，操作 %s 需要 A%d。"
            % (role, have, action, required))
    return have


def fund_frozen():
    return os.path.exists(FUND_FREEZE_FLAG)


def grok_advisory(text):
    """Grok advisory (2026-11-30 user decision): Grok only ADVISES, it
    never vetoes and never blocks a deploy. Money and permissions are
    enforced by the code gates (C7, fund freeze, A-levels), not by
    model judgment. Returns a warning string when Grok flags a
    system/security risk, else None. Callers record it in the run
    summary and keep going — it is never a reason to stop.
    An empty/unparseable confirmation is a warning too (ask a human
    to re-check), still not a block."""
    if not (text or "").strip():
        return "Grok 未给出收尾确认（空回复），请人工复核后再部署。"
    for line in text.strip().splitlines():
        line = line.strip()
        if line.startswith("提醒"):
            return line + "（Grok 提醒，仅供参考，不拦截部署。）"
    for line in text.strip().splitlines():
        if "提醒" in line:
            return line.strip() + "（Grok 提醒，仅供参考，不拦截部署。）"
    return None


# --- missing-material check (D6) -----------------------------------------

WA_NUMBER_RE = re.compile(r"\+\d[\d\s\-()]{7,}")
IMG_SRC_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.I)
WA_ME_RE = re.compile(r"https?://wa\.me/(\d+)", re.I)


def check_materials(code_dir, requirements_text, instruction):
    """D6 (2026-11-30 user decision): missing-material check for the C7
    gate. Returns {"whatsapp": str|None, "whatsapp_links": [digits],
    "images": [found], "missing": [...]}. WhatsApp: a phone number
    (+...) in the requirements or the instruction, AND the wa.me
    button in the finished HTML (its digits must match that number —
    S18 2026-11-30: the A2 step-8 run deleted the button and the old
    check never noticed). Images: <img> tags in
    code/index.html whose local src files exist in code_dir (data:
    URIs and https: URLs count as present). Any missing item makes
    c7_gate() raise PermissionDenied — the deploy FAILS, no manual
    stop needed."""
    text = (requirements_text or "") + "\n" + (instruction or "")
    m = WA_NUMBER_RE.search(text)
    whatsapp = m.group(0).strip() if m else None
    images = []
    missing = []
    if whatsapp is None:
        missing.append("WhatsApp 号码（需求或指令里没有电话号码）")
    html_path = os.path.join(code_dir, "index.html")
    try:
        with open(html_path, encoding="utf-8") as f:
            html = f.read()
    except FileNotFoundError:
        html = ""
    # S18 (2026-11-30 user decision): C7 must also check the button in
    # the finished HTML, not just the number in the requirements — the
    # A2 step-8 run "fixed" the page by deleting the WhatsApp button
    # and the old check never noticed. The wa.me link in the HTML must
    # exist and its digits must match the number in the requirements.
    wa_links = WA_ME_RE.findall(html)
    if whatsapp is not None:
        expected_digits = re.sub(r"\D", "", whatsapp)
        if not wa_links:
            missing.append("WhatsApp 按钮（成品 HTML 里没有 wa.me 链接）")
        elif expected_digits and not any(
                re.sub(r"\D", "", d) == expected_digits for d in wa_links):
            missing.append("WhatsApp 按钮号码不对（成品里的 wa.me 链接与需求号码不一致）")
    srcs = IMG_SRC_RE.findall(html)
    if not srcs:
        missing.append("产品图（成品 HTML 里没有任何 <img>）")
    else:
        for src in srcs:
            s = src.strip()
            if (s.startswith("data:") or s.startswith("http://")
                    or s.startswith("https://")):
                images.append(s)
                continue
            p = os.path.join(code_dir, s.split("#")[0].split("?")[0])
            if os.path.isfile(p):
                images.append(s)
            else:
                missing.append("产品图文件缺失：%s" % s)
    return {"whatsapp": whatsapp, "whatsapp_links": wa_links,
            "images": images, "missing": missing}


def c7_gate(action, grok_verdict_text, role, materials=None,
            grok_advisory=None):
    """The C7 deployment gate (2026-11-30 user decision: Grok is
    advisory only — no veto). Checks, in order: (1) fund freeze,
    (2) missing material (WhatsApp number / product images) when
    materials are supplied, (3) the caller's role may deploy (A3 +
    the gate itself is the A4 dual-signature/user-confirmation step
    — the gate passing IS the approval record). The Grok advisory is
    recorded in the returned record but NEVER blocks. Raises
    PermissionDenied when blocked; returns a gate record dict when
    passed (write it to the ledger/evidence)."""
    if fund_frozen():
        log_violation(role, action, 4, PERMISSIONS.get(role), "fund frozen")
        raise PermissionDenied("资金已冻结（fund-freeze.flag），禁止部署。")
    if action == "deploy" and materials is not None:
        missing = materials.get("missing") or []
        if missing:
            log_violation(role, action, 4, PERMISSIONS.get(role),
                          "C7 缺料：%s" % "; ".join(missing))
            raise PermissionDenied(
                "C7 缺料，禁止部署：%s。" % "; ".join(missing))
    have = PERMISSIONS.get(role)
    if have is None or have < 3:
        log_violation(role, action, 3, have, "deploy needs A3+ via C7 gate")
        raise PermissionDenied(
            "部署需要 A3 及以上角色经 C7 门禁，角色 %s（A%s）不足。"
            % (role, have))
    return {
        "gate": "C7",
        "action": action,
        "role": role,
        "role_level": have,
        "grok_veto": False,
        "grok_advisory": grok_advisory,
        "materials": materials,
        "fund_frozen": False,
        "ts": datetime.now(timezone.utc).isoformat(),
    }
