#!/usr/bin/env python3
"""ROOM 4 fused switchboard (production copy for Room 4, 2026-11-30).
Copied from /root/vega-store/fusion-test/switchboard_fused.py
(md5 604d39702372694bbda6081561794ce0); the fusion-test copy and the
production switchboard are untouched. Room 4 = the experimental room:
same shell/content as Room 3, but its builds run this fused
switchboard, and its rules are Room 4's own (rules/ next to this file).

Differences from the fusion-test copy:
  * Real deploy paths (PIPELINE_ROOT=/root/pipeline,
    DEPLOY_ROOT=/var/www/ai-room-2-2/apps,
    DEPLOY_BASE_URL=https://192-204-25-118.sslip.io/apps) - Room 4
    builds are real builds, deployed under r4- project names.
  * Token budget (user order 2026-11-30): 1,000,000 tokens total,
    cumulative, enforced in call_model() via room4_enforce (the single
    choke point for every Room 4 model call). No round limit, no other
    limits. When the budget is gone the call is refused and the run
    escalates to the user.
  * No step-8 caps: the fused test copy's 10-round / 140,000-token
    step-8 cap is removed (user order: no round limit). The 1M budget
    is the only brake.
  * Anti-repetition (user order 2026-11-30): three consecutive rounds
    with no new information ban the discussion; stage 3 restarts once
    from a fresh angle, then escalates; stage 8 bans identical fix
    outputs and escalates. Enforced by room4_enforce (program code,
    not editable by Room 4's AIs).
  * Rules load from this copy's own rules/ (Room 4's own charter +
    rules, with the Room 4 appendix: budget, anti-repetition, the
    absolute Room 3 boundary, the change log).

Switchboard (总机程序) for Watanabe's AI chain. v1.1.

Reads OHMYGPT_API_KEY and OHMYGPT_BASE_URL from /root/vega-store/.env
at runtime. Calls the OpenAI-compatible relay with curl (subprocess).
The key is passed only as a curl argument, never written to disk,
stdout or any log.

Routing (fixed rules):
  image  -> google/gemini-3-flash-preview  (eyes)
  review -> anthropic/claude-sonnet-5      (reviewer)
  test   -> openai/gpt-5-mini              (tester)
Anything else -> NEEDS_COMMANDER, stop, do not guess.

Review loop: maker -> reviewer (PASS/FAIL + reasons), rounds unlimited (2026-11-28 user order),
then ESCALATE_TO_USER.

Every model call is logged as one JSON line in calls.jsonl
(timestamp, model, role, prompt_tokens, completion_tokens, verdict).
The key and image data are never logged.

v1.1 changes (vs v1, 2026-11-27):
  1. Daily call cap + per-task token budget are now ENFORCED in code.
     v1's README promised them (50 calls/day, 12000 tokens/task) but
     the v1 code had no cap logic at all, so nothing ever stopped.
     Defaults (2026-11-27, his call): no daily call cap (0 = unlimited),
     No per-task token cap (unlimited, 2026-11-28 user order); override with env
     SWITCHBOARD_DAILY_CAP / SWITCHBOARD_TASK_TOKEN_CAP.
  2. New `test` command: one real GPT-5-mini call ("Reply with
     exactly: OK"), logged like any other call. v1's `route test`
     only printed the model id and never called GPT, so the tester
     path could never be verified through the program.
  3. `test`/`describe` exit cleanly with a Chinese message when the
     .env file or a key is missing (v1 raised a traceback from
     load_env when the file itself was absent).
Prompts, routing, curl call, review loop and log format are unchanged.

v1.2 changes (vs v1.1, 2026-11-28):
  1. Room 2's 7 roles are routable: `route commander-tech|commander-strategy|
     maker|reviewer|tester|final|backup` prints the relay model id, and with
     a prompt argument it really calls that model (role system prompt +
     your text), logs the call and prints the reply. Grok (final) has NO
     veto: it only confirms and suggests, it can never stop the chain.
     Qwen (backup) is used only when the maker fails, or in MAX mode.
  2. New `pipeline <project> "<instruction>"` command: runs the 10-stage
     website pipeline (requirements -> architecture -> plan review ->
     task split -> build -> workflows -> test -> fix & retest -> deploy ->
     ops), each stage writing its real deliverable under
     /root/pipeline/<project>/, stage 9 deploying the finished site to
     https://192-204-25-118.sslip.io/apps/<project>/ (HTTPS, nginx).
     Review loops run unlimited rounds with no per-task token cap
     (2026-11-28 user order).
  3. `route` with a prompt now really calls the model (v1.1 only printed
     the id for image/review/test); without a prompt it still just prints
     the id, so old usage is unchanged.

v1.3 changes (vs v1.2, 2026-11-28):
  1. Five-layer rules in rules/ next to switchboard.py: L0 charter summary
     (27 articles, extracted from the live Room 2 page), L1 iron rules,
     L2 one file per role (12 roles), L3 project rules; L4 is the stage
     task, assembled per call. Every route/pipeline model call gets a
     system prompt assembled from L1 + the role's L2 file (+ L4 task).
     5 new role routes: product, visual, ops, finance, security.
     Grok (final) stays 收尾确认 only: no veto language anywhere in its
     L2 file or in prompts sent to it (program enforces no-veto).
  2. Locked acceptance checks: acceptance.json is written at pipeline
     start (fixed from the instruction + fixed website rules). After
     stage 9 deploys, a verification step fetches the LIVE deployed URL
     and checks all items; the run is DONE only if all pass, otherwise
     FAILED naming the failing checks. Checks are listed in run_summary.json.
  3. Git evidence: after a successful deploy, evidence.json (SHA-256 of
     each deliverable + the deployed file, URL, tokens, verdict, run id,
     timestamp) is written and the project is committed to a LOCAL git
     repo at /root/pipeline/.git (one commit per run, never pushed).
     .gitignore excludes queue.db, *.log, stop.flag, model_scores.json.
  4. Stop flag: between pipeline stages, /root/pipeline/<project>/stop.flag
     halts the run gracefully (status "stopped"); a stale flag is removed
     at pipeline start.
  5. Model catalog check: before stage 1, /root/vega-store/switchboard/
     model_catalog.json (if present) must contain every model id the
     switchboard's own route table requires, else the run fails before
     spending any tokens. Missing catalog file = warning, proceed.

v1.4 changes (vs v1.3, 2026-11-29, user order):
  1. Pipeline step 8 auto-fix loop: 5-round cap removed (rounds
     unlimited); stop.flag / fund freeze still halt it.
  2. Ledger (calls.jsonl) gains image_count, image_sha256, http_status,
     finish_reason; hard call failures are logged before raising.
  3. describe route is now the Doubao chain: Gemini (eyes) writes a
     6-field structured description; Claude (reviewer) judges ONLY
     that text, never the photo. The photo stays with Gemini.
"""

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone

from PIL import Image

# FUSED: unified security gateway (A0-A5 program enforcement).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fused_gates import (check_permission, c7_gate, grok_advisory,
                         check_materials)  # noqa: E402
# Room 4 enforcement (token budget + anti-repetition + change log).
# Program code, never a rule file: Room 4's AIs must not edit it.
import room4_enforce as r4enforce  # noqa: E402

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = "/root/vega-store/.env"
# 成本台账默认仍是 fused 目录下的 calls.jsonl（行为不变）；调试实例
# 可经 ONE_CALLS_FILE 环境变量重指向自己的台账文件。此前是写死的
# BASE_DIR 路径：任何导入真实 fused 模块的调试进程都会把调用记录
# 写进生产台账（与 gateway 的 ONE_CALLS_FILE 口径不一致）。
LOG_PATH = os.environ.get("ONE_CALLS_FILE", os.path.join(BASE_DIR, "calls.jsonl"))

# v1.3: five-layer rules live next to this file. L4 (the stage task) is
# assembled per call, not a file.
RULES_DIR = os.path.join(BASE_DIR, "rules")
# v1.3: relay model catalog (written by a separate catalog-sync script).
# Overridable for tests: SWITCHBOARD_MODEL_CATALOG=/tmp/test-catalog.json
CATALOG_PATH = os.environ.get(
    "SWITCHBOARD_MODEL_CATALOG",
    "/root/vega-store/switchboard/model_catalog.json")
# No hardcoded WhatsApp number (2026-11-30 user decision):
# the number lives ONLY in the project requirements.md
# (single source of truth); it is never written in code.

# v1.1: spending guards. DAILY_CALL_CAP 0 = no daily limit (his call
# 2026-11-27: unlimited daily calls). Env override, e.g. SWITCHBOARD_DAILY_CAP=100.
# 2026-11-28 user order: per-task token cap removed (TASK_TOKEN_CAP 0 = no limit).
DAILY_CALL_CAP = int(os.environ.get("SWITCHBOARD_DAILY_CAP", "0"))
TASK_TOKEN_CAP = int(os.environ.get("SWITCHBOARD_TASK_TOKEN_CAP", "0"))  # 0 = no limit (2026-11-28 user order: caps removed)

MODELS = {
    "eyes": "google/gemini-3-flash-preview",
    "reviewer": "anthropic/claude-sonnet-5",
    "tester": "openai/gpt-5-mini",
    # v1.2: Room 2's 7 roles (relay model ids from the Room 2 page).
    "commander-tech": "anthropic/claude-opus-5-5",
    "commander-strategy": "google/gemini-4-argon",
    "maker": "openai/gpt-6.2-sol",
    "room-reviewer": "deepseek/deepseek-v4-pro",
    "room-tester": "qwen/qwen4-max",
    "final": "xai/grok-4.7",
    "backup": "openai/gpt-5",  # S10 (2026-11-30 user decision D3): was Qwen, which is also the room-tester — one model must not both build and test in the same pipeline run. GPT-5 is a builder only (in the relay catalog).
    # v1.3: 5 new roles (first assignment, adjustable later).
    "product": "google/gemini-4-argon",
    "visual": "google/gemini-4-argon",
    "ops": "qwen/qwen4-max",
    "finance": "deepseek/deepseek-v4-pro",
    "security": "anthropic/claude-opus-5-5",
}

ROUTES = {
    "image": "eyes",
    "review": "reviewer",
    "test": "tester",
    # v1.2: Room 2 roles. "reviewer"/"tester" here are Room 2's DeepSeek
    # reviewer and Qwen tester; "review"/"test" stay the v1.1 ones.
    "commander-tech": "commander-tech",
    "commander-strategy": "commander-strategy",
    "maker": "maker",
    "reviewer": "room-reviewer",
    "tester": "room-tester",
    "final": "final",
    "backup": "backup",
    # v1.3: 5 new roles.
    "product": "product",
    "visual": "visual",
    "ops": "ops",
    "finance": "finance",
    "security": "security",
}

DESCRIBE_PROMPT = (
    "你是鞋类销售团队的眼睛。请客观描述这张图，不要猜测、不要补充图里没有的信息。"
    "按以下 6 个字段输出（中文），没有的字段写“无”，看不清的写“无法辨认”：\n"
    "1. 画面类型（商品/截图/人物/场景/其他）\n"
    "2. 图中出现的所有文字（原样抄录，标明位置）\n"
    "3. 主体（人物/商品/物件）及其颜色、数量、材质\n"
    "4. 主体在画面中的位置与布局关系\n"
    "5. 背景、光线、其他关键细节\n"
    "6. 图中模糊或看不清、无法确认的部分，明确标注“无法辨认”\n"
    "不要编造尺码或价格。"
)

REVISE_PROMPT_TEMPLATE = (
    "你是鞋类销售团队的眼睛。你之前对这张图的结构化描述被审核员检查出以下问题：\n{reasons}\n\n"
    "请再看一遍图，按同样的 6 个字段重写描述（画面类型、图中文字、主体及颜色数量材质、"
    "位置布局、背景光线、看不清的部分标“无法辨认”），逐条修正上面列出的问题。"
    "不要猜测、不要补充图里没有的信息，不要编造尺码或价格。"
)

REVIEW_PROMPT_TEMPLATE = (
    "You are an independent reviewer. Below is a description of the shoe in "
    "the attached photo, written by another AI. Check it against the photo. "
    "Reply in Chinese. Your first line must be exactly PASS or FAIL. Then "
    "list every error or missing important detail, if any. Do not invent a "
    "size or price.\n\nDescription to check:\n{description}"
)


# v1.4 (2026-11-29, Doubao chain): the reviewer judges ONLY the structured
# description text, never the photo. Gemini is the eyes; Claude reasons
# from the text. The photo is deliberately NOT attached to this call.
# REVIEW_PROMPT_TEMPLATE above is superseded (it required the photo).
REVIEW_STRUCTURED_TEMPLATE = (
    "你是一名独立审核员。下面是一段由另一名 AI 看图后写出的结构化描述（你没有看到原图，"
    "只能根据这段文字判断）。请检查：1）6 个字段是否齐全；2）有没有编造图里没有的信息"
    "（如尺码、价格、品牌）；3）看不清的部分有没有标“无法辨认”；4）各字段之间有没有"
    "自相矛盾。只根据文字本身判断，不要猜测图里有什么。\n"
    "用中文回复。第一行必须是 PASS 或 FAIL（只能是这两个词），然后列出所有问题（如有）。"
    "\n\n待审核的结构化描述：\n{description}"
)


# ---------------------------------------------------------------------------
# v1.2: Room 2 role prompts + 10-stage website pipeline.
# ---------------------------------------------------------------------------

ROLE_SYSTEM = {
    "commander-tech": "你是 AI 协作间 2 号房间的技术总指挥 Claude，负责技术方案和架构决策。回答简洁，不编造。",
    "commander-strategy": "你是 AI 协作间 2 号房间的战略总指挥 Gemini，负责商业方向和市场判断。回答简洁，不编造。",
    "maker": "你是 AI 协作间 2 号房间的制作官 GPT，按方案制作成品。只做被要求的事，不编造细节、价格、尺寸。",
    "reviewer": "你是 AI 协作间 2 号房间的独立审核官 DeepSeek，独立审核成品，对照原始资料。第一行必须是 PASS 或 FAIL，然后列出问题。",
    "tester": "你是 AI 协作间 2 号房间的测试官 Qwen，真实运行测试，逐项给证据。只报告真实测到的结果。",
    "final": "请对给出的项目做收尾检查：确认是否完整，指出遗漏或风险，给出建议。只给确认和建议，不做决定。",
    "backup": "你是 AI 协作间 2 号房间的候补制作官。只在主制作不可用或 MAX 模式需要备份方案时工作，规则与制作官相同。",
    # v1.3: 5 new roles (first assignment, adjustable later).
    "product": "你是 AI 协作间 2 号房间的产品官，负责选品与市场判断。回答简洁，不编造销量、价格、库存。",
    "visual": "你是 AI 协作间 2 号房间的视觉官，负责看图判断产品照片。回答简洁，看不清就说看不清，不编造品牌、型号、尺寸、价格。",
    "ops": "你是 AI 协作间 2 号房间的运营官，负责日常运营执行：上架、检查、跟进。回答简洁，给步骤清单。",
    "finance": "你是 AI 协作间 2 号房间的财务官，负责费用与利润核算。数字必须可复算：分项列出，注明日期、来源和公式，不编造汇率、费用、价格。",
    "security": "你是 AI 协作间 2 号房间的安全官，负责安全检查：密钥与隐私是否外泄、权限是否越界。只上报问题，不读、不写、不复述任何密钥。",
}

# Room 4 (2026-11-30): real production paths. Room 4 builds are real
# builds, deployed to the live /apps/ namespace under r4- project names.
PIPELINE_ROOT = os.environ.get("FUSED_PIPELINE_ROOT",
                             "/root/pipeline")
DEPLOY_ROOT = os.environ.get("FUSED_DEPLOY_ROOT",
                           "/var/www/ai-room-2-2/apps")
DEPLOY_BASE_URL = os.environ.get("FUSED_DEPLOY_BASE_URL",
                               "https://192-204-25-118.sslip.io/apps")

S1_REQUIREMENTS_TEMPLATE = (
    "你是 AI 协作间 2 号房间的战略总指挥 Gemini。用户要做一个网站，需求如下："
    "{instruction}\n\n写一份简短的需求说明书（中文）：目标用户、核心功能（分条）、"
    "页面清单、语言要求。不要编造价格和尺寸。控制在 400 字以内。只输出说明书内容，"
    "不要多余解释。"
)

S2_ARCHITECTURE_TEMPLATE = (
    "你是 AI 协作间 2 号房间的技术总指挥 Claude。根据以下需求说明书，写一份简短的"
    "技术架构设计（中文）：技术选型（静态单页 HTML+CSS+JS）、文件结构、页面区块、"
    "关键交互。控制在 400 字以内。只输出设计内容。\n\n需求说明书：\n{requirements}"
)

S3_REVIEW_TEMPLATE = (
    "你是 AI 协作间 2 号房间的独立审核官 DeepSeek。检查以下架构设计是否满足需求说明"
    "书。第一行必须是 PASS 或 FAIL，然后逐条列出每个问题（对照需求）。不要编造。\n\n"
    "需求说明书：\n{requirements}\n\n架构设计：\n{architecture}"
)

S3_REVISE_TEMPLATE = (
    "你是 AI 协作间 2 号房间的技术总指挥 Claude。审核官发现架构有这些问题：\n"
    "{reasons}\n\n按问题逐条修改架构设计，输出修改后的完整架构（中文，400 字以内）。"
    "只输出设计内容。"
)

S4_TASKS_TEMPLATE = (
    "你是 AI 协作间 2 号房间的技术总指挥 Claude。把以下架构设计拆成任务清单（中文）："
    "页面、样式、交互、测试、部署，每项一行，标明依赖。控制在 300 字以内。只输出清单。"
    "\n\n架构设计：\n{architecture}"
)

S5_BUILD_TEMPLATE = (
    "你是 AI 协作间 2 号房间的制作官 GPT。根据以下需求和架构，制作一个完整的单页网站，"
    "输出一个完整的 HTML 文件（内联 CSS 和 JS，不依赖任何外部图片、字体或 CDN——项目自带的图片文件除外：需求里点名的本地图片如 product.jpg 必须按需求引用，例如 <img src=\"product.jpg\">）。"
    "页面语言按需求来。保持简洁：整个 HTML 控制在 2000 词以内，CSS 精简，不要多余装饰。"
    "只输出 HTML 代码，不要任何解释，不要 markdown 代码块标记；"
    "HTML 的注释里也不要写说明文字。"
    "HTML 结束后（</html> 之后），另起一行写 ---DELIVERY--- ，"
    "再写交付说明（中文）：做了什么、用了哪些原始资料、要注意什么。"
    "交付说明不进 HTML，是单独给经营者看的文件。\n\n"
    "需求：\n{requirements}\n\n架构：\n{architecture}"
)

S6_WORKFLOW_TEMPLATE = (
    "你是 AI 协作间 2 号房间的制作官 GPT。为这个单页网站写一份简短的自动化工作流说明"
    "（中文）：访客怎么咨询下单（WhatsApp 按钮）、订单怎么记录、每天检查什么（部署地址"
    "是否能打开）。控制在 300 字以内。只输出工作流内容。"
)

S7_TEST_TEMPLATE = (
    "你是 AI 协作间 2 号房间的测试官 Qwen。测试以下单页网站的 HTML 代码。逐项检查："
    "HTML 是否完整（html/head/body 闭合）、有没有外部依赖（外部图片、外部字体、CDN——项目自带的本地图片文件如 product.jpg 是本地文件，不算外部依赖，必须按需求引用）、链接和按钮"
    "是否都有对应目标、文字有没有乱码或占位符。"
    "必需元素（逐项对照需求核对，缺任何一个就判 FAIL）：需求里点名的 WhatsApp 订购按钮——页面里必须有 wa.me 链接，号码与需求一致；需求里点名的产品图片——页面里必须有对应的 <img>。没有按钮或没有图片的页面一律 FAIL；链接为零不等于没有问题。"
    "第一行必须是 PASS 或 FAIL，然后逐项列出结果，有问题才引用相关代码片段。"
    "\n\n需求：\n{requirements}\n\nHTML 代码：\n{html}"
)

S8_FIX_TEMPLATE = (
    "你是 AI 协作间 2 号房间的制作官 GPT。测试官发现以下问题：\n{reasons}\n\n"
    "修复 HTML。修复时必需元素以需求为准：WhatsApp 订购按钮的号码和产品图片的文件名都按需求里的来，不要自己编号码、不要删掉按钮或图片。\n\n"
    "按钮链接必须原样照抄下面的完整地址，一字不改，一位数字都不能改，也不要写成模板占位符或变量名：\n{expected_wa}\n"
    "照这个例子写（只改按钮文字，链接一字不改）：<a href=\"{expected_wa}\">Enquire on WhatsApp</a>\n"
    "按钮必须能点、能跳转：必须有 href，必须是上面那个地址；禁止写没有 href 的按钮，禁止 disabled、禁止 inert、禁止 aria-disabled，禁止写“暂时不可咨询”之类的文案。\n\n"
    "产品图片的文件名也必须原样照抄下面的文件名：\n{expected_img}\n"
    "照这个例子写：<img src=\"{expected_img}\" alt=\"产品图\">\n\n"
    "需求：\n{requirements}\n\n"
    "输出完整修复后的 HTML 代码（内联 CSS/JS）。只输出 HTML，不要解释、不要 markdown 标记。"
    "\n\n原 HTML：\n{html}"
)

FINAL_TEMPLATE = (
    "你是风险提醒员，做交付前的收尾检查。先核对成品、审核报告、测试记录三样是否齐全；"
    "再检查以下系统与安全风险：密钥泄露、数据丢失、未经授权的支出、未经授权改生产环境、"
    "系统故障、安全漏洞、权限越界、外部恶意指令、重复执行。发现上述风险，第一行写"
    "「提醒：<风险>」并写清依据；没有上述风险，第一行写「确认」，再附建议。"
    "你只负责提醒，不否决、不拦截、不叫停——钱和权限由程序门禁把关，不由你决定。"
    "产品与商业决策（做什么产品、上架什么、卖什么、定什么价）由最高管理者一人决定，你只提建议，"
    "不拦截。控制在 200 字以内。\n\n项目：{project}\n"
    "需求：{requirements}\n测试结论：{test_verdict}\n部署地址：{deploy_url}"
)


class BudgetExceeded(RuntimeError):
    """v1.2: per-task token budget (or daily call cap) hit: stop, report, do not spend more."""


def sanitize_project(name):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name or ""):
        raise ValueError("项目名只能用小写字母、数字和连字符，例如 test-landing")
    return name


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def extract_html(text):
    """Pull a complete HTML document out of a model reply (strips fences/prose)."""
    if not text:
        return None
    t = text.strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    # S14 (2026-11-30): doctype is case-insensitive in HTML.
    _m = re.search(r"<!DOCTYPE", t, re.IGNORECASE)
    start = _m.start() if _m else t.find("<html")
    if start < 0:
        return None
    end = t.rfind("</html>")
    if end < 0:
        return None
    return t[start:end + len("</html>")]


def expected_contact_url(requirements_text):
    """S11 extraction, factored: expected wa.me URL from requirements text.
    Same logic as run_acceptance_checks: a +... number first, else
    wa.me/<digits>. Returns the full URL, or None (no number in the
    requirements = missing material, never invented)."""
    if not requirements_text:
        return None
    m = re.search(r"\+\d[\d\s\-()]{7,}", requirements_text)
    if m:
        digits = re.sub(r"\D", "", m.group(0))
        if digits:
            return "https://wa.me/" + digits
    m2 = re.search(r"wa\.me/(\d+)", requirements_text)
    if m2:
        return "https://wa.me/" + m2.group(1)
    return None


def expected_image_src(requirements_text):
    """Required product image filename from requirements text: an explicit
    <img src="..."> first, else a code/<file> reference. None if the
    requirements name no image file."""
    if not requirements_text:
        return None
    m = re.search(r"<img[^>]+src=[\"']([^\"']+)[\"']", requirements_text, re.I)
    if m:
        return m.group(1)
    m2 = re.search(r"code/([A-Za-z0-9._\-]+)", requirements_text)
    if m2:
        return m2.group(1)
    return None


def check_fix_html(html, expected_wa, expected_img):
    """FIX 2 (2026-11-30): programmatic pre-check of a maker-fixed page,
    run in the step-8 loop BEFORE the tester is called (0 tokens).
    Verifies the contact link can actually JUMP: an <a> whose href is the
    expected URL (an optional ?text= prefilled suffix is allowed, as in
    acceptance) and that is clickable (no disabled / inert /
    aria-disabled="true"), plus the required product <img>.
    Returns (ok, reasons): ok False means do NOT call the tester -- feed
    the reasons back to the maker instead."""
    reasons = []
    if not html:
        return False, ["修复后没有 HTML"]
    if expected_wa is None:
        reasons.append("需求里没有 WhatsApp 号码（缺料），无法验证按钮链接")
    else:
        wa_re = re.compile(re.escape(expected_wa) + r"(\?[^<>\s]*)?$")
        seen_hrefs = []
        disabled_good = False
        good_link = False
        for tag in re.findall(r"<a\b[^>]*>", html, re.I):
            hm = re.search(r"href=[\"']([^\"']*)[\"']", tag, re.I)
            href = hm.group(1) if hm else None
            if href is not None:
                seen_hrefs.append(href)
            if href is None or "{{" in href or "}}" in href:
                continue
            if href.startswith("javascript:") or href in ("#", ""):
                continue
            if wa_re.match(href):
                low = tag.lower()
                if ("disabled" in low or "inert" in low
                        or 'aria-disabled="true"' in low
                        or "aria-disabled='true'" in low):
                    disabled_good = True
                else:
                    good_link = True
        if not good_link:
            if disabled_good:
                reasons.append("按钮链接是 %s 但被禁用（disabled/inert/aria-disabled)，点不了"
                               % expected_wa)
            elif any("{{" in h or "}}" in h for h in seen_hrefs):
                reasons.append("按钮 href 是模板占位符，不是真实链接（期望 %s）"
                               % expected_wa)
            elif not seen_hrefs:
                reasons.append("页面没有任何带 href 的链接，按钮缺失（期望 %s）"
                               % expected_wa)
            else:
                reasons.append("没有指向 %s 的可点击链接（现有 href：%s）"
                               % (expected_wa, ", ".join(seen_hrefs)))
    img_srcs = IMG_SRC_RE.findall(html)
    if expected_img is not None:
        if expected_img not in img_srcs:
            reasons.append("没有产品图片 <img src=\"%s\">（现有：%s）"
                           % (expected_img,
                              ", ".join(img_srcs) if img_srcs else "无"))
    elif not img_srcs:
        reasons.append("没有产品图片")
    return (not reasons), reasons


def extract_delivery(text):
    # Pull the delivery notes out of a maker reply: the text after
    # the last </html>, following a ---DELIVERY--- marker line.
    # Returns None when the maker wrote no delivery notes.
    if not text:
        return None
    end = text.rfind("</html>")
    if end < 0:
        return None
    tail = text[end + len("</html>"):]
    m = re.search(r"---DELIVERY---\s*(.*)", tail, re.S)
    if not m:
        return None
    notes = m.group(1).strip()
    notes = re.sub(r"\s*```\s*$", "", notes).strip()
    return notes or None


def http_get(url):
    """GET a URL from this server (resolve the sslip host to localhost)."""
    cmd = [
        "curl", "-sk", "--max-time", "30", "--noproxy", "*",
        "--resolve", "192-204-25-118.sslip.io:443:127.0.0.1",
        url, "-w", "\n%{http_code}",
    ]
    proc = subprocess.run(cmd, capture_output=True, timeout=40)
    out = proc.stdout.decode("utf-8", "replace")
    if "\n" in out:
        body, code = out.rsplit("\n", 1)
        try:
            return int(code.strip()), body
        except ValueError:
            return 0, out
    return 0, out


# ---------------------------------------------------------------------------
# v1.3: five-layer rules, stop flag, model catalog check, locked acceptance
# checks, git evidence.
# ---------------------------------------------------------------------------

class StopRequested(RuntimeError):
    """v1.3: stop.flag found between pipeline stages: halt gracefully."""


def load_rule_text(filename):
    """Read one rule file from rules/; missing file -> "" (caller falls back)."""
    try:
        with open(os.path.join(RULES_DIR, filename), encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        return ""


def layered_system(role):
    """v1.3: assemble the system prompt from the layers: L1 iron rules +
    the role's L2 rule file. If an L2 file is missing, fall back to the
    built-in ROLE_SYSTEM text for that role, so the program still works
    when rules/ was not deployed yet. L4 (the task) is the user message,
    not part of the system prompt. NOTE: the final (Grok) L2 file and the
    built-in fallback both use pure task phrasing -- no veto language
    anywhere; Grok's lack of veto is enforced by the program, never by
    telling Grok about it."""
    parts = [load_rule_text("l1_iron_rules.md")]
    l2 = load_rule_text("l2_%s.md" % role)
    parts.append(l2 if l2 else ROLE_SYSTEM.get(role, ""))
    return "\n\n".join(p for p in parts if p)


def stop_flag_path(proj_dir):
    return os.path.join(proj_dir, "stop.flag")


def stop_requested(proj_dir):
    return os.path.exists(stop_flag_path(proj_dir))


def check_stop_or_raise(proj_dir):
    """v1.3: called between pipeline stages; raises StopRequested if the
    API worker (or a human) dropped a stop.flag for this project."""
    if stop_requested(proj_dir):
        raise StopRequested("收到 stop.flag，流水线在阶段之间停下，未继续部署。")


# --- v1.3: model catalog check -------------------------------------------

def catalog_model_ids(path):
    """Parse a relay /v1/models listing: a bare list, or a dict with a
    "models" / "data" list of {"id": ...} or plain strings."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    items = data
    if isinstance(data, dict):
        items = data.get("models") or data.get("data") or []
    ids = set()
    for item in items:
        if isinstance(item, str):
            ids.add(item)
        elif isinstance(item, dict) and item.get("id"):
            ids.add(item["id"])
    return ids


def check_model_catalog():
    """v1.3: required model ids come from this program's own route table
    (MODELS values) at runtime, never hardcoded. Returns
    (ok, missing_ids, warning). Missing catalog file = warning, proceed
    (fail-open); present catalog lacking a required model = fail-closed."""
    required = set(MODELS.values())
    if not os.path.exists(CATALOG_PATH):
        return True, [], "模型目录 %s 不存在，先放行（等目录同步脚本建好后再核对）。" % CATALOG_PATH
    try:
        have = catalog_model_ids(CATALOG_PATH)
    except Exception as exc:  # noqa: BLE001 - a corrupt catalog fails closed
        return False, sorted(required), "模型目录损坏，读不出来：%s" % exc
    missing = sorted(required - have)
    return (not missing), missing, ""


# --- v1.3: locked acceptance checks --------------------------------------

# Fixed at run start from the instruction + the fixed website rules, before
# any model output. acceptance.json stores the definitions; the live run
# records {"id", "name", "pass", "detail"} per check in run_summary.json.
ACCEPTANCE_CHECK_DEFS = [
    {"id": "http_200", "name": "部署页面 HTTP 200",
     "description": "部署地址返回 HTTP 200。"},
    {"id": "required_elements", "name": "必需元素齐全",
     "description": "非空 <title>、正文文字、WhatsApp 链接都存在。"},
    {"id": "no_price_numbers", "name": "无价格数字",
     "description": "没有货币符号 + 数字（如 $/¥/€/£ 后跟数字）。"},
    {"id": "price_on_enquiry", "name": "Price on enquiry 在场",
     "description": "页面写有 Price on enquiry。"},
    {"id": "whatsapp_exact", "name": "WhatsApp 链接正确",
     "description": "WhatsApp 链接是项目需求里指定的号码（可带预填文字），且没有其他 wa.me 号码。"},
    {"id": "no_external_refs", "name": "无多余外部引用",
     "description": "部署 HTML 里没有 wa.me 以外的外部 http/https 引用。"},
]
PRICE_NUMBER_RE = re.compile(r"[$¥€£]\s*\d")
EXTERNAL_URL_RE = re.compile(r"https?://[^\s\"'<>]+")
WA_ME_ANY_RE = re.compile(r"https://wa\.me/[^\s\"'<>]+")
IMG_SRC_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.I)


def build_acceptance(proj_dir, project, instruction, run_id):
    """v1.3: lock the check list at run start, before any model output."""
    data = {
        "project": project,
        "run_id": run_id,
        "instruction": instruction,
        "locked_at": datetime.now(timezone.utc).isoformat(),
        "checks": ACCEPTANCE_CHECK_DEFS,
        "fixed_rules": [
            "页面不写任何价格数字，写 Price on enquiry。",
            "WhatsApp 按钮链接是项目需求里指定的号码。",
            "内容默认英文。",
            "不编造产品细节、尺寸、价格。",
        ],
    }
    write_text(os.path.join(proj_dir, "acceptance.json"),
               json.dumps(data, ensure_ascii=False, indent=2))
    return data


def run_acceptance_checks(project):
    """v1.3: fetch the LIVE deployed URL and check every locked item.
    No model tokens. Returns a list of {"id", "name", "pass", "detail"}."""
    url = DEPLOY_BASE_URL + "/" + project + "/"
    code, body = http_get(url)
    results = []

    def add(cid, name, ok, detail):
        results.append({"id": cid, "name": name, "pass": bool(ok),
                        "detail": detail})

    add("http_200", "部署页面 HTTP 200", code == 200,
        "HTTP %s (%s)" % (code, url))
    # FUSED FIX (V11): the page was not fetched, so no content claim
    # can be verified — fail every content check, never pass vacuously.
    if code != 200:
        for cid, name in (
                ("required_elements", "必需元素齐全"),
                ("no_price_numbers", "无价格数字"),
                ("price_on_enquiry", "Price on enquiry 在场"),
                ("whatsapp_exact", "WhatsApp 链接正确"),
                ("no_external_refs", "无多余外部引用")):
            add(cid, name, False, "页面未取到（HTTP %s），无法验证" % code)
        return results
    title_m = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
    title_text = (re.sub(r"<[^>]+>", "", title_m.group(1)).strip()
                  if title_m else "")
    plain = re.sub(r"<script.*?</script>|<style.*?</style>", " ",
                   body, flags=re.S | re.I)
    plain = re.sub(r"<[^>]+>", " ", plain)
    body_text = re.sub(r"\s+", " ", plain).strip()
    wa_links = WA_ME_ANY_RE.findall(body)
    missing = []
    if not title_text:
        missing.append("title 为空或缺失")
    if not body_text:
        missing.append("正文为空")
    if not wa_links:
        missing.append("无 WhatsApp 链接")
    add("required_elements", "必需元素齐全", not missing,
        "; ".join(missing) if missing
        else "title=%s；正文 %d 字；wa.me 链接 %d 个"
        % (title_text, len(body_text), len(wa_links)))
    # S9 (Room 3 consensus 1, 2026-11-30): HTTP 200 but an empty
    # body must not pass content checks vacuously.
    if not body_text.strip():
        for cid, name in (
                ("no_price_numbers", "无价格数字"),
                ("price_on_enquiry", "Price on enquiry 在场"),
                ("whatsapp_exact", "WhatsApp 链接正确"),
                ("no_external_refs", "无多余外部引用")):
            add(cid, name, False, "页面正文为空，无法验证")
        return results
    price_m = PRICE_NUMBER_RE.search(body)
    add("no_price_numbers", "无价格数字", price_m is None,
        "发现 %r" % price_m.group(0) if price_m
        else "无货币符号 + 数字")
    add("price_on_enquiry", "Price on enquiry 在场",
        "price on enquiry" in body.lower(),
        "找到 Price on enquiry" if "price on enquiry" in body.lower()
        else "页面没有 Price on enquiry")
    # S11 (2026-11-30, A2 re-run; S15 2026-11-30: no hardcoded
    # number): the expected WhatsApp number comes ONLY from THIS
    # project's requirements (the instruction's number). There is
    # NO hardcoded fallback — if the project states no number, the
    # check FAILS (missing material, C7).
    expected_wa = None
    try:
        with open(os.path.join(PIPELINE_ROOT, project, "requirements.md"),
                  encoding="utf-8") as _rf:
            _req = _rf.read()
        _m = re.search(r"\+\d[\d\s\-()]{7,}", _req)
        if _m:
            _digits = re.sub(r"\D", "", _m.group(0))
            if _digits:
                expected_wa = "https://wa.me/" + _digits
        else:
            _m2 = re.search(r"wa\.me/(\d+)", _req)
            if _m2:
                expected_wa = "https://wa.me/" + _m2.group(1)
    except FileNotFoundError:
        pass
    if expected_wa is None:
        add("whatsapp_exact", "WhatsApp 链接正确", False,
            "需求里没有 WhatsApp 号码（缺料），无法验证")
    else:
        _wa_re = re.compile(re.escape(expected_wa) + r"(\?[^\s<>]*)?")
        ok_wa = bool(wa_links) and all(_wa_re.fullmatch(u) for u in wa_links)
        add("whatsapp_exact", "WhatsApp 链接正确", ok_wa,
            "期望 %s；链接：%s" % (expected_wa, "; ".join(wa_links))
            if wa_links else "无 wa.me 链接（期望 %s）" % expected_wa)
    urls = EXTERNAL_URL_RE.findall(body)
    bad = [u for u in urls if not u.startswith("https://wa.me/")]
    add("no_external_refs", "无多余外部引用", not bad,
        "多余外部引用：%s" % "; ".join(sorted(set(bad))) if bad
        else "外部引用只有 wa.me（%d 个）" % len(urls))
    return results


# --- v1.3: git evidence ----------------------------------------------------

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def write_evidence(proj_dir, project, run_id, tokens, review_verdict,
                   deployed_url, acceptance_results):
    """v1.3: evidence.json -- SHA-256 of each deliverable + the deployed
    file(s), deployed URL, run tokens, review verdict, run id, timestamp.
    evidence.json itself, stop.flag and *.log are runtime state, not hashed."""
    files = {}
    for root, _dirs, names in os.walk(proj_dir):
        for fn in sorted(names):
            if fn in ("evidence.json", "stop.flag") or fn.endswith(".log"):
                continue
            p = os.path.join(root, fn)
            files[os.path.relpath(p, proj_dir)] = sha256_file(p)
    deployed = {}
    deploy_dir = os.path.join(DEPLOY_ROOT, project)
    if os.path.isdir(deploy_dir):
        for fn in sorted(os.listdir(deploy_dir)):
            p = os.path.join(deploy_dir, fn)
            if os.path.isfile(p):
                deployed[fn] = sha256_file(p)
    evidence = {
        "project": project,
        "run_id": run_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "deployed_url": deployed_url,
        "total_tokens": tokens,
        "review_verdict": review_verdict,
        "acceptance_checks": acceptance_results,
        "files": files,
        "deployed_files": deployed,
    }
    write_text(os.path.join(proj_dir, "evidence.json"),
               json.dumps(evidence, ensure_ascii=False, indent=2))
    return evidence


GITIGNORE_TEXT = ("queue.db\nqueue.db-shm\nqueue.db-wal\n*.log\nstop.flag\n"
                  "model_scores.json\n")


def git_commit_project(project, run_id, tokens):
    """v1.3: commit the project's deliverables to the LOCAL repo at
    /root/pipeline/.git (one commit per run). Local repo only -- NEVER
    push to any remote. Repo identity is set in the repo config."""
    repo = PIPELINE_ROOT
    if not os.path.isdir(os.path.join(repo, ".git")):
        subprocess.run(["git", "init", repo], capture_output=True,
                       timeout=60, check=True)
    subprocess.run(["git", "-C", repo, "config", "user.name", "pipeline"],
                   capture_output=True, timeout=30, check=True)
    subprocess.run(["git", "-C", repo, "config", "user.email",
                    "pipeline@localhost"],
                   capture_output=True, timeout=30, check=True)
    gi = os.path.join(repo, ".gitignore")
    if not os.path.exists(gi):
        write_text(gi, GITIGNORE_TEXT)
    subprocess.run(["git", "-C", repo, "add", project, ".gitignore"],
                   capture_output=True, timeout=60, check=True)
    status = subprocess.run(["git", "-C", repo, "status", "--porcelain"],
                            capture_output=True, timeout=30)
    if not status.stdout.strip():
        return {"committed": False, "reason": "无改动，未产生新提交"}
    msg = "%s %s %d tokens" % (project, run_id, tokens)
    proc = subprocess.run(["git", "-C", repo, "commit", "-m", msg],
                          capture_output=True, timeout=60)
    if proc.returncode != 0:
        raise RuntimeError("git commit 失败：%s"
                           % proc.stderr.decode("utf-8", "replace").strip())
    rev = subprocess.run(["git", "-C", repo, "rev-parse", "--short", "HEAD"],
                         capture_output=True, timeout=30)
    return {"committed": True,
            "commit": rev.stdout.decode("utf-8").strip(),
            "message": msg}


def evidence_for_project(project):
    """v1.3: build evidence.json + one git commit for an EXISTING project
    from its run_summary.json (used by the `evidence` command to verify
    the evidence/git logic without running a pipeline)."""
    proj_dir = os.path.join(PIPELINE_ROOT, project)
    summary_path = os.path.join(proj_dir, "run_summary.json")
    with open(summary_path, encoding="utf-8") as f:
        summary = json.load(f)
    run_id = summary.get("run_id") or (
        "manual-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"))
    review_verdict = None
    for stage in summary.get("stages", []):
        if stage.get("stage") == 3:
            review_verdict = stage.get("verdict")
    evidence = write_evidence(
        proj_dir, project, run_id, summary.get("total_tokens", 0),
        review_verdict, summary.get("deployed_url"),
        summary.get("acceptance_checks"))
    git_result = git_commit_project(project, run_id,
                                    summary.get("total_tokens", 0))
    return {"evidence": evidence, "git": git_result}


def run_pipeline(env, project, instruction):
    """v1.2: 10-stage website pipeline. Writes real deliverables under
    /root/pipeline/<project>/ and deploys stage 9 to HTTPS. Returns a summary
    dict (also written to run_summary.json). Review loops run unlimited rounds
    with no per-task token cap (2026-11-28 user order)."""
    base_url = env["OHMYGPT_BASE_URL"]
    key = env["OHMYGPT_API_KEY"]
    proj_dir = os.path.join(PIPELINE_ROOT, project)
    code_dir = os.path.join(proj_dir, "code")
    os.makedirs(code_dir, exist_ok=True)
    deploy_url = DEPLOY_BASE_URL + "/" + project + "/"
    tokens_used = 0
    stages = []
    review_rounds = 0
    fix_rounds = 0
    # v1.3: one run id per run (used in acceptance.json, evidence.json,
    # run_summary.json and the git commit message).
    run_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    summary = {
        "project": project,
        "run_id": run_id,
        "instruction": instruction,
        "status": "RUNNING",
        "stages": stages,
        "total_tokens": 0,
        "deployed_url": None,
        "acceptance_checks": None,
        "catalog_warning": None,
        "evidence_git": None,
        "raw_saves": [],
    }
    # v1.3: remove any stale stop.flag so a later run of the same project
    # is not immediately stopped; then lock the acceptance check list
    # before any model output.
    try:
        os.remove(stop_flag_path(proj_dir))
    except FileNotFoundError:
        pass
    build_acceptance(proj_dir, project, instruction, run_id)

    # Resume: if a previous run with the same instruction failed, reuse the
    # deliverables it already produced instead of paying for them again.
    prev = None
    try:
        with open(os.path.join(proj_dir, "run_summary.json"),
                  encoding="utf-8") as f:
            prev = json.load(f)
    except Exception:
        prev = None
    resume = bool(prev and prev.get("instruction") == instruction
                  and prev.get("status") in ("FAILED", "ESCALATE_TO_USER"))

    def existing(rel):
        """Return an existing deliverable's text, or None."""
        try:
            with open(os.path.join(proj_dir, rel), encoding="utf-8") as f:
                t = f.read()
            return t if t.strip() else None
        except FileNotFoundError:
            return None

    def over_budget():
        return TASK_TOKEN_CAP > 0 and tokens_used >= TASK_TOKEN_CAP

    def call_stage(model, prompt, max_tokens, log_role, role=None):
        """One budget-checked model call. Logs every real call. Retries once
        with double headroom when the reply comes back empty (reasoning ate
        the budget). Raises BudgetExceeded or RuntimeError on failure.
        v1.3: when a role is given, the call carries a system message
        assembled from the layers (L1 iron rules + the role's L2 file);
        the stage prompt itself is the L4 task text."""
        nonlocal tokens_used
        if daily_cap_reached():
            raise BudgetExceeded("今日调用已达上限 %d 次，停了，没花钱。" % DAILY_CALL_CAP)
        if over_budget():
            raise BudgetExceeded(
                "本次任务 token 已达上限 %d，停了，交给你定。" % TASK_TOKEN_CAP)
        # FUSED Gate (A0-A5): the role must hold the level for a model
        # call. Raises PermissionDenied (logged to violations.jsonl) when
        # the role is unknown or below A1; the call is never made.
        if role:
            check_permission(role, "model_call")
        messages = ([{"role": "system", "content": layered_system(role)},
                     {"role": "user", "content": prompt}]
                    if role else [{"role": "user", "content": prompt}])
        text, usage, meta = call_model(
            base_url, key, model,
            messages,
            max_tokens=max_tokens,
            role=role,
        )
        tokens_used += (usage or {}).get("total_tokens") or 0
        log_call(model, log_role, usage, meta=meta)
        if not (text or "").strip():
            if over_budget():
                raise BudgetExceeded(
                    "本次任务 token 已达上限 %d，停了，交给你定。" % TASK_TOKEN_CAP)
            text, usage, meta = call_model(
                base_url, key, model,
                messages,
                max_tokens=max_tokens * 2,
                role=role,
            )
            tokens_used += (usage or {}).get("total_tokens") or 0
            log_call(model, log_role + "-retry", usage, meta=meta)
        if not (text or "").strip():
            raise RuntimeError("模型 %s 回了空内容" % model)
        return text

    def note(stage_no, name, filename, spent, extra=None):
        entry = {"stage": stage_no, "name": name, "file": filename,
                 "tokens": spent, "status": "done"}
        if extra:
            entry.update(extra)
        stages.append(entry)

    def save_raw(stage_no, label, raw_text):
        """Diagnosability (2026-11-30, user order: save EVERY failed
        reply). Whenever a stage's model reply is unusable or the stage
        fails on it, keep the raw reply in the project dir (200KB cap,
        same as the step-8 fix_raw save) so the failure is inspectable,
        not a black box. The path is also recorded in
        summary["raw_saves"], so the run summary points at it.
        Never raises."""
        if raw_text is None:
            return None
        fname = "stage%s_raw_%s_%s.txt" % (stage_no, label, run_id)
        path = os.path.join(proj_dir, fname)
        try:
            write_text(path, (raw_text or "")[:200000])
            print("第 %s 步原始回复已保存到 %s（%d 字节）"
                  % (stage_no, path, len(raw_text or "")))
        except OSError as _e:
            print("保存第 %s 步原始回复失败：%s" % (stage_no, _e))
            return None
        summary.setdefault("raw_saves", []).append(path)
        return path

    try:
        # v1.3: model catalog check, before stage 1 and before any token
        # is spent. Required ids come from this program's own route table.
        # Missing catalog file = warning, proceed; present catalog lacking
        # a required model = fail the run now.
        catalog_ok, catalog_missing, catalog_warning = check_model_catalog()
        if catalog_warning:
            summary["catalog_warning"] = catalog_warning
            print("注意：%s" % catalog_warning)
        if not catalog_ok:
            raise RuntimeError(
                "模型目录 %s 缺少所需模型：%s。未花 token，停了。"
                % (CATALOG_PATH, "、".join(catalog_missing)))

        # 1. Requirements (strategy commander Gemini).
        t0 = tokens_used
        requirements = existing("requirements.md") if resume else None
        if requirements is None:
            requirements = call_stage(
                MODELS["commander-strategy"],
                S1_REQUIREMENTS_TEMPLATE.format(instruction=instruction),
                100000, "pipeline-s1-requirements", "commander-strategy")
            write_text(os.path.join(proj_dir, "requirements.md"), requirements)
        note(1, "需求分析", "requirements.md", tokens_used - t0)

        # v1.3: stop flag is checked between stages.
        check_stop_or_raise(proj_dir)
        # 2. Architecture (tech commander Claude).
        t0 = tokens_used
        architecture = existing("architecture.md") if resume else None
        if architecture is None:
            architecture = call_stage(
                MODELS["commander-tech"],
                S2_ARCHITECTURE_TEMPLATE.format(requirements=requirements),
                100000, "pipeline-s2-architecture", "commander-tech")
            write_text(os.path.join(proj_dir, "architecture.md"), architecture)
        note(2, "系统架构设计", "architecture.md", tokens_used - t0)

        # v1.3: stop flag is checked between stages.
        check_stop_or_raise(proj_dir)
        # 3. Multi-AI plan review (DeepSeek reviews, Claude revises, rounds unlimited).
        t0 = tokens_used
        verdict = None
        reasons = ""
        review_text = ""
        prev_review = existing("review_report.md") if resume else None
        if prev_review and prev_review.startswith("结论：PASS"):
            verdict = "PASS"
            m = re.search(r"第 (\d+) 轮", prev_review)
            review_rounds = int(m.group(1)) if m else 1
            review_text = prev_review
        else:
            # Room 4 anti-repetition (2026-11-30, user order): three
            # consecutive review rounds with no new information ban the
            # discussion; it restarts once from a fresh angle, then
            # escalates to the user if it stalls again.
            s3_prior_reviews = []
            s3_rep_streak = 0
            s3_restarted = False
            s3_fresh = ""
            round_no = 0
            while True:
                # D5 (2026-11-30 user decision): stop check INSIDE the
                # review loop — without it a runaway loop cannot be
                # stopped with stop.flag, only by killing the process.
                check_stop_or_raise(proj_dir)
                round_no += 1
                review_rounds = round_no
                review_text = call_stage(
                    MODELS["room-reviewer"],
                    S3_REVIEW_TEMPLATE.format(requirements=requirements,
                                              architecture=architecture) + s3_fresh,
                    100000, "pipeline-s3-review", "reviewer")
                verdict, reasons = parse_verdict(review_text)
                if verdict != "PASS":
                    _r4_empty, _r4_info = r4enforce.is_empty_talk(
                        review_text, s3_prior_reviews)
                    s3_prior_reviews.append(review_text)
                    if _r4_empty:
                        s3_rep_streak += 1
                    else:
                        s3_rep_streak = 0
                    if s3_rep_streak >= 3:
                        r4enforce.log_room4_event(
                            "repetition_ban", "room4-pipeline",
                            "第 3 步审核连续 3 次无新信息，已叫停（新信息占比 %s，最高相似度 %s）。"
                            % (_r4_info.get("new_ratio"),
                               _r4_info.get("max_jaccard")),
                            why="三轮无新信息（用户 2026-11-30 命令：三轮就禁止，重新讨论）",
                            extra={"stage": 3, "round": round_no,
                                   "project": project})
                        save_raw(3, "review-repeat-ban-r%d" % round_no,
                                 review_text)
                        if not s3_restarted:
                            s3_restarted = True
                            s3_rep_streak = 0
                            s3_prior_reviews = []
                            s3_fresh = ("\n\n【重新讨论：前面三轮审核在重复同样的内容，已叫停。"
                                      "换一个全新的角度重新审核，禁止重复之前的理由和结论，"
                                      "只说新的事实、新的论点或新的方案。】")
                            continue
                        raise BudgetExceeded(
                            "第 3 步审核连续 3 次无新信息（已重启一次仍重复），升级交用户。")
                if verdict != "PASS":
                    # Diagnosability (2026-11-30, user order: save EVERY
                    # failed reply). A non-PASS review round is a problem
                    # — keep its raw text; only the last round survives
                    # in review_report.md otherwise.
                    save_raw(3, "review-r%d" % round_no, review_text)
                if verdict == "PASS":
                    break
                architecture = call_stage(
                    MODELS["commander-tech"],
                    S3_REVISE_TEMPLATE.format(reasons=reasons),
                    100000, "pipeline-s3-revise", "commander-tech")
                write_text(os.path.join(proj_dir, "architecture.md"), architecture)
            write_text(os.path.join(proj_dir, "review_report.md"),
                       "结论：%s（第 %d 轮）\n\n%s\n" % (verdict, review_rounds, review_text))
        note(3, "多 AI 方案审核", "review_report.md", tokens_used - t0,
             {"rounds": review_rounds, "verdict": verdict})
        if verdict != "PASS":
            raise RuntimeError("方案审核仍未通过，停在第 3 步，交给你定。")

        # v1.3: stop flag is checked between stages.
        check_stop_or_raise(proj_dir)
        # 4. Task split (tech commander Claude).
        t0 = tokens_used
        tasks = existing("tasks.md") if resume else None
        if tasks is None:
            tasks = call_stage(
                MODELS["commander-tech"],
                S4_TASKS_TEMPLATE.format(architecture=architecture),
                100000, "pipeline-s4-tasks", "commander-tech")
            write_text(os.path.join(proj_dir, "tasks.md"), tasks)
        note(4, "项目任务拆分", "tasks.md", tokens_used - t0)

        # v1.3: stop flag is checked between stages.
        check_stop_or_raise(proj_dir)
        # 5. Parallel development (maker GPT; backup Qwen if the maker call fails).
        t0 = tokens_used
        html = None
        if resume:
            prev_html = existing("code/index.html")
            if prev_html:
                html = extract_html(prev_html)
        if html is None:
            build_label = "maker"
            try:
                html_raw = call_stage(
                    MODELS["maker"],
                    S5_BUILD_TEMPLATE.format(requirements=requirements,
                                             architecture=architecture),
                    100000, "pipeline-s5-build", "maker")
            except BudgetExceeded:
                raise
            except RuntimeError:
                build_label = "backup"
                html_raw = call_stage(
                    MODELS["backup"],
                    S5_BUILD_TEMPLATE.format(requirements=requirements,
                                             architecture=architecture),
                    100000, "pipeline-s5-build-backup", "backup")
            html = extract_html(html_raw)
            if html is None:
                # Diagnosability (2026-11-30): save the raw maker reply
                # so a "no complete HTML" failure is not a black box
                # (the gap behind the three 154/118/179-token stage-5
                # fragments that left nothing to inspect).
                save_raw(5, "build-" + build_label, html_raw)
                raise RuntimeError("制作官回的内容里没有完整 HTML，停在第 5 步。")
            write_text(os.path.join(code_dir, "index.html"), html)
            # S17 (2026-11-30): delivery notes go to a separate
            # DELIVERY.md in the project dir (not code/, so it is
            # not deployed to the web); HTML stays clean.
            delivery = extract_delivery(html_raw)
            if delivery:
                write_text(os.path.join(proj_dir, "DELIVERY.md"), delivery)
        note(5, "多 AI 并行开发", "code/index.html", tokens_used - t0)

        # v1.3: stop flag is checked between stages.
        check_stop_or_raise(proj_dir)
        # 6. Automation workflow development (maker GPT writes the spec; the
        # program adds the executable daily check that implements it).
        t0 = tokens_used
        workflow = existing("workflows.md") if resume else None
        if workflow is None:
            workflow = call_stage(
                MODELS["maker"],
                S6_WORKFLOW_TEMPLATE,
                100000, "pipeline-s6-workflow", "maker")
            write_text(os.path.join(proj_dir, "workflows.md"), workflow)
        check_sh = (
            "#!/bin/sh\n"
            "# 每日检查：部署地址是否能打开（流水线第 6 步的可执行工作流）\n"
            "URL=\"" + deploy_url + "\"\n"
            "curl -sk --max-time 30 --noproxy '*' "
            "--resolve 192-204-25-118.sslip.io:443:127.0.0.1 "
            "-o /dev/null -w '%{http_code}\\n' \"$URL\"\n"
        )
        check_path = os.path.join(proj_dir, "workflows", "daily_check.sh")
        write_text(check_path, check_sh)
        os.chmod(check_path, 0o755)
        note(6, "自动化工作流开发", "workflows.md", tokens_used - t0)

        # v1.3: stop flag is checked between stages.
        check_stop_or_raise(proj_dir)
        # 7. Independent test & review (tester Qwen checks the real HTML).
        t0 = tokens_used
        html_now = open(os.path.join(code_dir, "index.html"),
                        encoding="utf-8").read()
        prev_test = existing("test_report.md") if resume else None
        if prev_test is not None:
            test_verdict, test_reasons = parse_verdict(prev_test)
            test_text = prev_test
        else:
            test_text = call_stage(
                MODELS["room-tester"],
                S7_TEST_TEMPLATE.format(html=html_now, requirements=requirements),
                100000, "pipeline-s7-test", "tester")
            test_verdict, test_reasons = parse_verdict(test_text)
            write_text(os.path.join(proj_dir, "test_report.md"), test_text)
        note(7, "独立测试与审核", "test_report.md", tokens_used - t0,
             {"verdict": test_verdict})

        # v1.3: stop flag is checked between stages.
        check_stop_or_raise(proj_dir)
        # 8. Auto-fix & retest, only if the test failed (rounds unlimited,
        # 2026-11-29 user order; stop.flag / fund freeze still halt it).
        t0 = tokens_used
        if test_verdict != "PASS":
            # FIX 1+2 (2026-11-30): expected contact URL / image are computed
            # from requirements ONCE, pasted verbatim into the fix prompt,
            # and checked programmatically after every fix (0 tokens)
            # before the tester is called.
            expected_wa = expected_contact_url(requirements)
            expected_img = expected_image_src(requirements)
            if expected_wa is None:
                raise RuntimeError("需求里没有 WhatsApp 号码（缺料），第 8 步无法修复按钮。")
            fix_rounds = 0
            # Room 4 (2026-11-30, user order): NO round limit, NO step-8
            # token cap — the fused test copy's 10-round / 140,000-token
            # cap is removed. The 1,000,000-token Room 4 budget
            # (enforced in call_model) is the only brake. The
            # anti-repetition rule still applies: three fix rounds
            # producing the same page in a row ban the loop.
            step8_t0 = tokens_used
            s8_prior_html = []
            s8_rep_streak = 0
            while True:
                check_stop_or_raise(proj_dir)
                fix_rounds += 1
                html_raw = call_stage(
                    MODELS["maker"],
                    S8_FIX_TEMPLATE.format(
                        reasons=test_reasons, html=html_now,
                        requirements=requirements,
                        expected_wa=expected_wa,
                        expected_img=(expected_img if expected_img is not None
                                      else "（需求里没有指定产品图片文件名——保留原图片，不要删掉）")),
                    100000, "pipeline-s8-fix", "maker")
                html = extract_html(html_raw)
                if html is None:
                    # Diagnosability (2026-11-30): save the raw maker reply
                    # so a "no complete HTML" failure is not a black box.
                    raw_path = os.path.join(code_dir, "fix_raw_round%d.txt" % fix_rounds)
                    try:
                        write_text(raw_path, (html_raw or "")[:200000])
                        summary.setdefault("raw_saves", []).append(raw_path)
                        print("第 %d 轮修复后没有完整 HTML，已保存原始回复到 %s（%d 字节，前 300 字：%s）"
                              % (fix_rounds, raw_path, len(html_raw or ""),
                                 (html_raw or "")[:300].replace("\n", " ")))
                    except OSError as _e:
                        print("保存原始修复回复失败：%s" % _e)
                    raise RuntimeError("修复后没有完整 HTML，停在第 8 步。")
                html_now = html
                write_text(os.path.join(code_dir, "index.html"), html_now)
                # Room 4 anti-repetition: the same fixed page three
                # rounds in a row means the maker is stuck — ban the
                # loop and escalate to the user (a real fix that changes
                # even one character counts as a new attempt).
                if s8_prior_html and r4enforce.is_identical_html(
                        html_now, s8_prior_html[-1]):
                    s8_rep_streak += 1
                else:
                    s8_rep_streak = 0
                s8_prior_html.append(html_now)
                if s8_rep_streak >= 3:
                    r4enforce.log_room4_event(
                        "repetition_ban", "room4-pipeline",
                        "第 8 步修复连续 3 次产出相同页面，已叫停，升级交用户。",
                        why="三轮无新内容（用户 2026-11-30 命令：三轮就禁止）",
                        extra={"stage": 8, "round": fix_rounds,
                               "project": project})
                    write_text(os.path.join(proj_dir, "fixes.md"),
                               "修复轮次：%d，连续 3 次产出相同页面，未收敛，升级交用户。\n\n%s\n"
                               % (fix_rounds, test_reasons))
                    raise BudgetExceeded(
                        "第 8 步修复连续 3 次产出相同页面，升级交用户。")
                # FIX 2: programmatic pre-check (0 tokens). Only call the
                # tester when the fixed page has a real, clickable link to
                # the expected URL plus the required image; otherwise feed
                # the precise failure back to the maker and retry.
                pre_ok, pre_reasons = check_fix_html(html_now, expected_wa, expected_img)
                if not pre_ok:
                    test_verdict = "FAIL"
                    test_reasons = ("程序预检 FAIL（未调用测试官）：\n"
                                    + "\n".join("- " + r for r in pre_reasons))
                    write_text(os.path.join(proj_dir, "test_report.md"),
                               test_verdict + "\n\n" + test_reasons + "\n")
                    continue
                test_text = call_stage(
                    MODELS["room-tester"],
                    S7_TEST_TEMPLATE.format(html=html_now, requirements=requirements),
                    100000, "pipeline-s8-retest", "tester")
                test_verdict, test_reasons = parse_verdict(test_text)
                write_text(os.path.join(proj_dir, "test_report.md"), test_text)
                if test_verdict == "PASS":
                    break
            write_text(os.path.join(proj_dir, "fixes.md"),
                       "修复轮次：%d，最终结论：%s\n\n%s\n"
                       % (fix_rounds, test_verdict, test_reasons))
            note(8, "自动修复与重新测试", "fixes.md", tokens_used - t0,
                 {"rounds": fix_rounds, "verdict": test_verdict})
        else:
            write_text(os.path.join(proj_dir, "fixes.md"),
                       "测试一次通过，无需修复。\n")
            note(8, "自动修复与重新测试", "fixes.md", 0,
                 {"rounds": 0, "verdict": "PASS"})

        # v1.3: stop flag is checked between stages.
        check_stop_or_raise(proj_dir)
        # Final confirmation (Grok, risk adviser — 2026-11-30 user
        # decision): advisory only, never blocks. A first line of
        # "提醒：..." is recorded as a warning; money and permissions
        # are enforced by the code gates (C7), not by model judgment.
        t0 = tokens_used
        final_text = call_stage(
            MODELS["final"],
            FINAL_TEMPLATE.format(project=project, requirements=requirements,
                                  test_verdict=test_verdict,
                                  deploy_url=deploy_url),
            100000, "pipeline-final", "final")
        write_text(os.path.join(proj_dir, "final_confirmation.md"), final_text)
        # S8 (2026-11-30 user decision): Grok is advisory only. Its
        # text is recorded as a warning and NEVER blocks the run; money
        # and permissions are enforced by the code gates (C7, fund
        # freeze, A-levels), not by model judgment.
        summary["grok_advisory"] = grok_advisory(final_text)
        note("final", "收尾提醒（Grok，风险提醒）", "final_confirmation.md",
             tokens_used - t0)

        # v1.3: stop flag is checked between stages.
        check_stop_or_raise(proj_dir)
        # FUSED C7 gate (2026-11-30 user decision): Grok is advisory
        # only (no veto). The gate enforces, in code: fund freeze,
        # missing material (WhatsApp number / product images), and
        # deploy permission (A3+ via the gate). The Grok advisory is
        # recorded in the run summary and never blocks. Raises
        # PermissionDenied when blocked; the gate record is kept in the
        # run summary. The deploy itself is to the TEST apps dir only.
        materials = check_materials(code_dir, requirements, instruction)
        grok_advisory_text = grok_advisory(final_text)
        summary["grok_advisory"] = grok_advisory_text
        c7_record = c7_gate("deploy", final_text, "commander-tech",
                            materials=materials,
                            grok_advisory=grok_advisory_text)
        summary["c7_gate"] = c7_record
        # 9. Deploy: copy code/ to the test apps dir and verify over HTTP.
        deploy_dir = os.path.join(DEPLOY_ROOT, project)
        os.makedirs(deploy_dir, exist_ok=True)
        for fn in sorted(os.listdir(code_dir)):
            src = os.path.join(code_dir, fn)
            if os.path.isfile(src):
                shutil.copyfile(src, os.path.join(deploy_dir, fn))
                os.chmod(os.path.join(deploy_dir, fn), 0o644)
        os.chmod(deploy_dir, 0o755)
        code, body = http_get(deploy_url)
        write_text(os.path.join(proj_dir, "deploy.md"),
                   "部署地址：%s\nHTTP 状态：%s\n字节：%d\n时间：%s\n"
                   % (deploy_url, code, len(body),
                      datetime.now(timezone.utc).isoformat()))
        note(9, "网站部署", "deploy.md", 0, {"url": deploy_url, "http": code})
        if code != 200:
            raise RuntimeError("部署后检查 %s 返回 %s，不是 200。" % (deploy_url, code))
        summary["deployed_url"] = deploy_url

        # v1.3: post-deploy acceptance gate -- fetch the LIVE deployed URL
        # and check every locked item. Only ALL-pass lets the run finish.
        acceptance_results = run_acceptance_checks(project)
        summary["acceptance_checks"] = acceptance_results
        failed = [c for c in acceptance_results if not c["pass"]]
        if failed:
            raise RuntimeError(
                "部署后验收未通过：%s。流水线停下，未标记完成。"
                % "、".join("%s（%s）" % (c["name"], c["detail"])
                            for c in failed))

        # v1.3: stop flag is checked between stages.
        check_stop_or_raise(proj_dir)
        # 10. Ops & maintenance report (program-written, no model call).
        # V39: budget_status() raises BudgetConfigError when the file is
        # missing/corrupt — a display line must not fail the pipeline.
        try:
            _r4_used_txt = "%d" % (r4enforce.budget_status().get("used") or 0)
        except Exception:
            _r4_used_txt = "未知（预算配置错误）"
        ops_lines = [
            "# 运维报告 %s" % project,
            "",
            "部署地址：%s" % deploy_url,
            "部署状态：HTTP %s" % code,
            "本次流水线 token：%d（4 号总预算 1,000,000，已用 %s）" % (
                tokens_used, _r4_used_txt),
            "审核轮次：第 3 步 %d 轮，第 8 步 %d 轮" % (review_rounds, fix_rounds),
            "",
            "## 文件清单",
        ]
        for root, _dirs, files in os.walk(proj_dir):
            for fn in sorted(files):
                p = os.path.join(root, fn)
                ops_lines.append("- %s（%d 字节）"
                                 % (os.path.relpath(p, proj_dir),
                                    os.path.getsize(p)))
        ops_lines += [
            "",
            "## 每日检查",
            "跑 %s/workflows/daily_check.sh，返回 200 为正常。" % proj_dir,
            "",
            "## 下一步",
            "内容有变时重新跑流水线；先在测试环境看，再重新部署。",
        ]
        write_text(os.path.join(proj_dir, "ops_report.md"),
                   "\n".join(ops_lines) + "\n")
        note(10, "持续运营与维护", "ops_report.md", 0)

        # v1.3: evidence + git commit, after a successful deploy and a
        # passed acceptance gate. A git failure is recorded but does not
        # fail an otherwise good deploy; evidence.json must exist.
        review_verdict = None
        for stage in stages:
            if stage.get("stage") == 3:
                review_verdict = stage.get("verdict")
        evidence = write_evidence(proj_dir, project, run_id, tokens_used,
                                  review_verdict, deploy_url,
                                  summary["acceptance_checks"])
        try:
            git_result = git_commit_project(project, run_id, tokens_used)
        except RuntimeError as exc:
            git_result = {"committed": False, "error": str(exc)}
        summary["evidence_git"] = git_result
        with open(os.path.join(proj_dir, "ops_report.md"), "a",
                  encoding="utf-8") as f:
            f.write("\n## 证据\n\nevidence.json：%d 个文件已记 SHA-256。\n"
                    % len(evidence["files"]))
            if git_result.get("committed"):
                f.write("git 提交：%s（%s）。\n"
                        % (git_result["commit"], git_result["message"]))
            else:
                f.write("git 未提交：%s。\n"
                        % (git_result.get("reason")
                           or git_result.get("error")))
        summary["status"] = "DONE"
    except StopRequested as exc:
        # v1.3: stop.flag between stages -- graceful halt, not a failure.
        summary["status"] = "stopped"
        summary["reason"] = str(exc)
    except BudgetExceeded as exc:
        summary["status"] = "ESCALATE_TO_USER"
        summary["reason"] = str(exc)
    except (RuntimeError, ValueError) as exc:
        summary["status"] = "FAILED"
        summary["reason"] = str(exc)
    summary["total_tokens"] = tokens_used
    write_text(os.path.join(proj_dir, "run_summary.json"),
               json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def load_env(path):
    env = {}
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip().strip('"').strip("'")
            env[key.strip()] = value
    return env


def _reasoning_tokens(usage):
    """Reasoning tokens: total minus prompt+completion (F-RUN-4). The
    relay counts grok-4.7's reasoning tokens in the total but not in
    completion, so a ledger with only prompt+completion under-counts
    by exactly that gap (run 1: 14,214 tokens across 9 grok rows).
    Computed only when all three numbers are present ints and the
    total covers prompt+completion; otherwise None (old rows lack the
    column; readers use .get)."""
    u = usage or {}
    t, p, c = u.get("total_tokens"), u.get("prompt_tokens"), u.get("completion_tokens")
    if isinstance(t, int) and isinstance(p, int) and isinstance(c, int) and t >= p + c:
        return t - p - c
    return None


def log_call(model, role, usage, verdict=None, meta=None, error=None, project_id=None):
    # v1.4 (2026-11-29): ledger gains image_count, image_sha256,
    # http_status, finish_reason so a failed image delivery can be traced.
    # meta comes from call_model; error is set on hard failures.
    # MAF fix F-MAF-5 (2026-12-02): mode/run_id/agent are now persisted
    # too (they were passed in meta but silently dropped, so a MAF run's
    # rows could not be grouped or attributed). handoff_fallback is
    # recorded only when the handoff was executed by the program
    # fallback (F-MAF-2), never for a model-initiated handoff.
    # The ledger is a JSONL file, not a DB table: adding keys is
    # backward compatible (old rows simply lack them; readers use .get).
    # F-RUN-4 (2026-12-02): total_tokens + reasoning_tokens are now
    # persisted too. log_call only — call_model is untouched.
    meta = meta or {}
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "model": model,
        "role": role,
        "project_id": project_id,
        "prompt_tokens": (usage or {}).get("prompt_tokens"),
        "completion_tokens": (usage or {}).get("completion_tokens"),
        "total_tokens": (usage or {}).get("total_tokens"),
        "reasoning_tokens": _reasoning_tokens(usage),
        "verdict": verdict,
        "image_count": meta.get("image_count", 0),
        "image_sha256": meta.get("image_sha256"),
        "http_status": meta.get("http_status"),
        "finish_reason": meta.get("finish_reason"),
        "mode": meta.get("mode"),
        "run_id": meta.get("run_id"),
        "agent": meta.get("agent"),
        # V58: reasoning_details presence + landed text chars, from
        # the MAF meter (maf.py _record). None on paths that do not
        # measure them (gateway.ask) — honest absence, not zero.
        "has_reasoning_details": meta.get("has_reasoning_details"),
        "reasoning_detail_types": meta.get("reasoning_detail_types"),
        "text_chars": meta.get("text_chars"),
    }
    if meta.get("handoff_fallback"):
        entry["handoff_fallback"] = True
    if error is not None:
        entry["error"] = error
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def count_calls_today(log_path=None):
    """v1.1: how many calls are already logged today (UTC)."""
    path = log_path or LOG_PATH
    today = datetime.now(timezone.utc).date().isoformat()
    count = 0
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    entry = json.loads(line)
                except Exception:  # noqa: BLE001 - skip a bad log line
                    continue
                if str(entry.get("ts", ""))[:10] == today:
                    count += 1
    except FileNotFoundError:
        return 0
    return count


def daily_cap_reached():
    """v1.1: True when today's logged calls hit the daily cap (0 = no limit)."""
    return DAILY_CALL_CAP > 0 and count_calls_today() >= DAILY_CALL_CAP


# Rule-gap fix (2026-11-28): emergency guards, read at call time (no restart
# needed to apply). Fund freeze blocks every model call; disabled models /
# roles are skipped by the switchboard. Neither depends on any model.
FUND_FREEZE_FLAG = "/root/vega-store/fund-freeze.flag"
DISABLED_MODELS_FILE = os.path.join(BASE_DIR, "disabled_models.json")


def fund_frozen():
    return os.path.exists(FUND_FREEZE_FLAG)


def load_disabled_models():
    try:
        with open(DISABLED_MODELS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {"disabled_models": [], "disabled_roles": []}
    if not isinstance(data, dict):
        return {"disabled_models": [], "disabled_roles": []}
    return data


def check_model_allowed(model, role=None):
    """Refuse the call before any token is spent when the fund is frozen
    or the model/role is isolated. Raises RuntimeError (fail closed)."""
    if fund_frozen():
        raise RuntimeError("资金已冻结（fund-freeze.flag），不发起模型调用。")
    disabled = load_disabled_models()
    if model in (disabled.get("disabled_models") or []):
        raise RuntimeError("模型已隔离：%s" % model)
    if role and role in (disabled.get("disabled_roles") or []):
        raise RuntimeError("角色已隔离：%s" % role)


def _image_meta(messages):
    """Count image parts in the request and hash them (sha256 of the raw
    image_url strings). The image bytes themselves are never logged."""
    count = 0
    digest = None
    h = hashlib.sha256()
    for msg in messages or []:
        content = msg.get("content")
        parts = content if isinstance(content, list) else []
        for part in parts:
            if isinstance(part, dict) and part.get("type") == "image_url":
                count += 1
                url = (part.get("image_url") or {}).get("url") or ""
                h.update(url.encode("utf-8"))
    if count:
        digest = h.hexdigest()
    return count, digest


def call_model(base_url, key, model, messages, max_tokens=100000, role=None, timeout_s=180):
    """Call one model via curl. Returns (text, usage, meta).
    meta: {http_status, finish_reason, image_count, image_sha256}.
    Refuses before spending when the fund is frozen or the model/role is
    isolated (check_model_allowed). Retries once on transport/relay errors.
    A hard failure is written to the ledger (with meta + error) before
    raising, so it is never silently swallowed. Empty content is returned
    (callers retry with more headroom); its finish_reason is in meta.
    V91: timeout_s is the per-attempt curl wall clock (default 180,
    unchanged for every existing caller). Long-output callers pass a
    larger value: at ~86 tok/s a 180s window allows at most ~15,500
    output tokens, below the 32,768 cap the dispatch continuation
    carries -- run 100 resume-5 step 1349 timed out 4 curl attempts
    in a row on exactly this wall. The dispatch continuation passes
    600, matching the MAF 600s line (v87)."""
    check_model_allowed(model, role)
    # v1.4: the relay enforces a per-model output cap. gemini-3-flash-preview
    # rejects max_tokens above 65536 (HTTP 400: "supported range is from 1
    # (inclusive) to 65537 (exclusive)"). Clamp to the relay's hard cap.
    # This is not a policy limit — it is the largest value the relay accepts
    # for this model. (Found 2026-11-29: the 100000 default broke describe.)
    _MODEL_MAX_OUTPUT = {"google/gemini-3-flash-preview": 65536}
    if model in _MODEL_MAX_OUTPUT:
        max_tokens = min(max_tokens, _MODEL_MAX_OUTPUT[model])
    # Room 4 (2026-11-30, user order): 1,000,000-token total budget,
    # cumulative, enforced here - the single choke point for EVERY
    # Room 4 model call (chat + pipeline). Reserve before spending;
    # settle with the real usage afterwards (refund the unused part).
    # No round limit, no other limits; when the budget is gone the
    # call is refused and the run escalates to the user.
    _r4_res_id = None
    _r4_reserved = 0
    try:
        _r4_res_id, _r4_reserved, max_tokens = r4enforce.budget_reserve(
            messages, max_tokens)
    except r4enforce.Room4BudgetExceeded as _exc:
        raise BudgetExceeded(str(_exc))
    except r4enforce.BudgetConfigError as _exc:
        raise RuntimeError("预算配置错误：%s" % _exc)
    except r4enforce.BudgetReconcileRequired as _exc:
        raise RuntimeError("须先对账：%s" % _exc)
    image_count, image_sha256 = _image_meta(messages)
    payload = json.dumps(
        {"model": model, "messages": messages, "max_tokens": max_tokens}
    ).encode("utf-8")
    # .env base URL already ends with /v1; appending another /v1 breaks
    # the relay (it returns not_found). Handle both forms.
    base = base_url.rstrip("/")
    url = base + "/chat/completions" if base.endswith("/v1") else base + "/v1/chat/completions"
    # v1.4: capture the HTTP status with a unique marker so it can be
    # logged; the marker is stripped from the body before JSON parsing.
    cmd = [
        "curl", "-s", "--max-time", str(timeout_s), "--noproxy", "*",
        "-w", "\n__HTTP_STATUS__:%{http_code}",
        url,
        "-H", "Authorization: Bearer " + key,
        "-H", "Content-Type: application/json",
        "-H", "User-Agent: curl/8.5.0",
        "-d", "@-",
    ]
    last_error = None
    meta = {"http_status": None, "finish_reason": None,
            "image_count": image_count, "image_sha256": image_sha256}
    for _attempt in (1, 2):
        proc = subprocess.run(cmd, input=payload, capture_output=True, timeout=timeout_s + 20)
        raw = proc.stdout.decode("utf-8", "replace")
        body, sep, status = raw.rpartition("\n__HTTP_STATUS__:")
        if sep:
            try:
                meta["http_status"] = int(status.strip())
            except ValueError:
                meta["http_status"] = None
            raw_body = body
        else:
            raw_body = raw
        if proc.returncode != 0:
            last_error = "curl exit %d" % proc.returncode
            continue
        if meta["http_status"] is not None and meta["http_status"] != 200:
            last_error = "http %s" % meta["http_status"]
            continue
        try:
            data = json.loads(raw_body)
        except Exception as exc:  # noqa: BLE001 - retry on bad output
            last_error = "bad json: %s" % exc
            continue
        if data.get("error"):
            last_error = str(data["error"])
            continue
        choices = data.get("choices") or []
        if not choices:
            last_error = "no choices in response"
            continue
        meta["finish_reason"] = choices[0].get("finish_reason")
        _r4_usage = data.get("usage") or {}
        try:
            _r4_total = int(_r4_usage.get("total_tokens") or 0)
        except (TypeError, ValueError):
            _r4_total = 0
        if not _r4_total:
            try:
                _r4_total = (int(_r4_usage.get("prompt_tokens") or 0)
                             + int(_r4_usage.get("completion_tokens") or 0))
            except (TypeError, ValueError):
                _r4_total = 0
        # V39: usage present -> "known"; a 200 with no usable usage is
        # "unknown" (keep the reservation + pending), never a refund:
        # the old settle(reserved, 0) on missing usage under-counted
        # real spend — the exact direction the user rejected. A settle
        # failure must not lose the answer already obtained: it is
        # recorded in the ledger instead.
        try:
            if _r4_total > 0:
                r4enforce.budget_settle(_r4_res_id, "known", _r4_total)
            else:
                r4enforce.budget_settle(_r4_res_id, "unknown", None,
                                        "relay 200 without usable usage")
        except Exception as _settle_exc:
            log_call(model, role or "unknown", _r4_usage, meta=meta,
                     error="budget_settle_failed: %s" % _settle_exc)
        return choices[0]["message"]["content"], _r4_usage, meta
    # Hard failure after retries: V39 — classify, never refund blindly.
    # A 4xx rejection proves the relay refused before generating
    # ("none", refund); timeout / 5xx / transport failure keeps the
    # reservation ("uncertain", pending + reconcile later).
    try:
        _err_state = r4enforce.classify_call_error(
            meta.get("http_status"), last_error)
        r4enforce.budget_settle(_r4_res_id, _err_state, None, last_error)
    except Exception:
        pass
    log_call(model, role or "unknown", {}, meta=meta, error=last_error)
    raise RuntimeError("model call failed: %s" % last_error)


def downscale_b64(path, max_px=1024, quality=80):
    im = Image.open(path).convert("RGB")
    im.thumbnail((max_px, max_px))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def photo_part(b64):
    return {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}


def parse_verdict(text):
    lines = (text or "").strip().splitlines()
    if not lines:
        return "FAIL", "empty reviewer reply"
    head = lines[0].strip().upper()
    if head.startswith("PASS"):
        return "PASS", text
    # FAIL, or anything unparseable: treat as FAIL (safe, never publish unchecked)
    return "FAIL", text


def describe_photo(env, photo_path):
    base_url = env["OHMYGPT_BASE_URL"]
    key = env["OHMYGPT_API_KEY"]
    b64 = downscale_b64(photo_path)
    photo = photo_part(b64)

    # v1.1: per-task token budget. One describe+review chain costs
    # ~4,000 tokens when it passes round 1 (2026-11-27 live run);
    # No per-task token cap and no round cap (2026-11-28 user order).
    tokens_used = 0

    def over_budget():
        return TASK_TOKEN_CAP > 0 and tokens_used >= TASK_TOKEN_CAP

    if daily_cap_reached():
        return {
            "status": "ESCALATE_TO_USER",
            "description": "",
            "review": "今日调用已达上限 %d 次，停了，没花钱。" % DAILY_CALL_CAP,
            "rounds": 0,
        }
    text, usage, meta = call_model(
        base_url, key, MODELS["eyes"],
        [{"role": "user", "content": [{"type": "text", "text": DESCRIBE_PROMPT}, photo]}],
        role="eyes",
    )
    tokens_used += (usage or {}).get("total_tokens") or 0
    log_call(MODELS["eyes"], "describe", usage, meta=meta)
    description = text
    reasons = ""
    verdict = None
    round_no = 0
    while True:
        round_no += 1
        if over_budget():
            return {
                "status": "ESCALATE_TO_USER",
                "description": description,
                "review": "本次任务 token 已达上限 %d，停在第 %d 轮，交给你定。" % (TASK_TOKEN_CAP, round_no),
                "rounds": round_no,
            }
        # v1.4 (Doubao chain): the reviewer judges ONLY the structured
        # description text. The photo is NOT attached here — Gemini is the
        # eyes, Claude reasons from the text.
        review_text, usage, meta = call_model(
            base_url, key, MODELS["reviewer"],
            [{"role": "user", "content":
                REVIEW_STRUCTURED_TEMPLATE.format(description=description)}],
            role="reviewer",
        )
        tokens_used += (usage or {}).get("total_tokens") or 0
        verdict, reasons = parse_verdict(review_text)
        log_call(MODELS["reviewer"], "review", usage, verdict, meta=meta)
        if verdict == "PASS":
            return {
                "status": "PASS",
                "description": description,
                "review": review_text,
                "rounds": round_no,
            }
        if over_budget():
            return {
                "status": "ESCALATE_TO_USER",
                "description": description,
                "review": "本次任务 token 已达上限 %d，停在第 %d 轮，交给你定。" % (TASK_TOKEN_CAP, round_no),
                "rounds": round_no,
            }
        text, usage, meta = call_model(
            base_url, key, MODELS["eyes"],
            [{"role": "user", "content": [
                {"type": "text", "text": REVISE_PROMPT_TEMPLATE.format(reasons=reasons)},
                photo,
            ]}],
            role="eyes",
        )
        tokens_used += (usage or {}).get("total_tokens") or 0
        log_call(MODELS["eyes"], "revise", usage, meta=meta)
        description = text
    return {
        "status": "ESCALATE_TO_USER",
        "description": description,
        "review": reasons,
        "rounds": round_no,
    }


def test_tester(env):
    """v1.1: one real GPT-5-mini call, so the tester path is verifiable."""
    if daily_cap_reached():
        print("今日调用已达上限 %d 次，停了，没花钱。" % DAILY_CALL_CAP)
        return 1
    text, usage, meta = call_model(
        env["OHMYGPT_BASE_URL"], env["OHMYGPT_API_KEY"], MODELS["tester"],
        [{"role": "user", "content": "Reply with exactly: OK"}],
        max_tokens=100000,  # fused: 100 broke GPT-5-mini reasoning (empty reply); 300000 gets HTTP 400 from the relay (proven 2026-11-29); 100000 works and matches every other switchboard call
        role="tester",
    )
    log_call(MODELS["tester"], "test", usage, meta=meta)
    ok = text.strip() == "OK"
    print(json.dumps(
        {"model": MODELS["tester"], "reply": text, "usage": usage, "ok": ok},
        ensure_ascii=False, indent=2,
    ))
    if not ok:
        print("GPT 回的不是 OK，请看上面 reply。")
        return 1
    return 0


def read_env_or_fail():
    """v1.1: load .env, exit cleanly (no traceback) when it is missing."""
    try:
        env = load_env(ENV_PATH)
    except FileNotFoundError:
        print("找不到钥匙文件 %s，先把钥匙放进服务器再跑。" % ENV_PATH)
        return None
    for var in ("OHMYGPT_BASE_URL", "OHMYGPT_API_KEY"):
        if not env.get(var):
            print("钥匙文件里缺 %s，先补上再跑。" % var)
            return None
    return env


def main(argv):
    if len(argv) < 2:
        print("usage: switchboard.py route <type> [prompt] | describe <photo> | test | pipeline <project> \"<instruction>\" | acceptance <project> | evidence <project> | check-stop <project>")
        return 2
    command = argv[1]
    if command == "route":
        if len(argv) < 3:
            print("usage: switchboard.py route <type> [prompt]")
            return 2
        role = ROUTES.get(argv[2])
        if role is None:
            print("NEEDS_COMMANDER")
            return 2
        if len(argv) == 3:
            # v1.1 behaviour: just print the model id, no call.
            print(MODELS[role])
            return 0
        # v1.2: with a prompt, really call that role's model and log it.
        if argv[2] == "image":
            print("image 路由需要照片，用 describe <photo>。")
            return 2
        env = read_env_or_fail()
        if env is None:
            return 1
        if daily_cap_reached():
            print("今日调用已达上限 %d 次，停了，没花钱。" % DAILY_CALL_CAP)
            return 1
        prompt = argv[3]
        # v1.3: system prompt assembled from the layers (L1 iron rules +
        # the role's L2 file); the task text is the L4 user message.
        messages = [{"role": "system", "content": layered_system(argv[2])},
                    {"role": "user", "content": prompt}]
        try:
            text, usage, meta = call_model(
                env["OHMYGPT_BASE_URL"], env["OHMYGPT_API_KEY"],
                MODELS[role],
                messages,
                max_tokens=100000, role=role)
        except RuntimeError as exc:
            print("调用失败：%s" % exc)
            return 1
        if not (text or "").strip():
            # reasoning ate the budget: retry once with double headroom.
            try:
                text, usage, meta = call_model(
                    env["OHMYGPT_BASE_URL"], env["OHMYGPT_API_KEY"],
                    MODELS[role],
                    messages,
                    max_tokens=100000, role=role)
            except RuntimeError as exc:
                print("调用失败：%s" % exc)
                return 1
        if not (text or "").strip():
            print("模型 %s 回了空内容。" % MODELS[role])
            return 1
        log_call(MODELS[role], "route-" + argv[2], usage, meta=meta)
        print(json.dumps(
            {"model": MODELS[role], "role": argv[2], "reply": text,
             "usage": usage},
            ensure_ascii=False, indent=2))
        return 0
    if command == "describe":
        if len(argv) < 3:
            print("usage: switchboard.py describe <photo>")
            return 2
        env = read_env_or_fail()
        if env is None:
            return 1
        result = describe_photo(env, argv[2])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] == "PASS" else 3
    if command == "test":
        # v1.1: real GPT tester call (one tiny call, ~10 tokens out).
        env = read_env_or_fail()
        if env is None:
            return 1
        return test_tester(env)
    if command == "pipeline":
        # v1.2: 10-stage website pipeline.
        if len(argv) < 4:
            print('usage: switchboard.py pipeline <project> "<instruction>"')
            return 2
        try:
            project = sanitize_project(argv[2])
        except ValueError as exc:
            print(exc)
            return 2
        if not argv[3].strip():
            print("指令不能为空。")
            return 2
        env = read_env_or_fail()
        if env is None:
            return 1
        result = run_pipeline(env, project, argv[3])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        # v1.3: "stopped" (stop.flag) is a clean halt, exit 0 like DONE.
        return 0 if result["status"] in ("DONE", "stopped") else 3
    if command == "acceptance":
        # v1.3: run the locked acceptance checks against the LIVE deployed
        # URL of an existing project. No model tokens.
        if len(argv) < 3:
            print("usage: switchboard.py acceptance <project>")
            return 2
        try:
            project = sanitize_project(argv[2])
        except ValueError as exc:
            print(exc)
            return 2
        results = run_acceptance_checks(project)
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0 if all(r["pass"] for r in results) else 3
    if command == "evidence":
        # v1.3: build evidence.json + one git commit for an existing
        # project from its run_summary.json (no pipeline run, no tokens).
        if len(argv) < 3:
            print("usage: switchboard.py evidence <project>")
            return 2
        try:
            project = sanitize_project(argv[2])
        except ValueError as exc:
            print(exc)
            return 2
        try:
            result = evidence_for_project(project)
        except (FileNotFoundError, RuntimeError) as exc:
            print("证据生成失败：%s" % exc)
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if command == "check-stop":
        # v1.3: report whether a stop.flag exists for a project.
        # Exit 0 = flag present (would stop), 1 = no flag.
        if len(argv) < 3:
            print("usage: switchboard.py check-stop <project>")
            return 2
        try:
            project = sanitize_project(argv[2])
        except ValueError as exc:
            print(exc)
            return 2
        proj_dir = os.path.join(PIPELINE_ROOT, project)
        found = stop_requested(proj_dir)
        print(json.dumps({"project": project,
                          "stop_flag": found,
                          "path": stop_flag_path(proj_dir)},
                         ensure_ascii=False, indent=2))
        return 0 if found else 1
    print("NEEDS_COMMANDER")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
