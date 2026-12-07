# 教训记录首批 Dry-Run 载荷（Lesson Records, First Sync — Dry-Run）

- 修订协调员：Item 2 revision coordinator（session 47973ff3）
- 日期：2026-12-05 10:44–11:xx CST
- 状态：**DRY-RUN ONLY — 0 行已写**。本文档 + `lesson-manifest-dryrun.json` 是拟同步的教训记录全文（脱敏后），
  不写生产库、不写生产文件。落盘等第 1 项读工具落地后的 build 阶段（见 `BUILD-NOTE.md` 修订注）。
- 载荷定案：用户 2026-12-05 10:42 下令（父代理核实，见 `PROGRAM-PLAN-20261205.md` §第 2 项载荷定案）。
  本文件执行该定案，不重议。

## 0. 两件事先分清：耐久记忆 vs 可查的推理（用户 10:42 追问的定案）

用户追问“复发是否要重查”已有定案，**每条记录都按这个区分写**：

1. **精确复发由测试拦住——测试就是耐久记忆。** 同一个缺陷以同一形态再次出现时，
   生产回归套件里的对应测试会失败。v78 全量 **400/400** 就是这份耐久记忆的当前总量：
   v71–v78 每次修复都带新测试（21 / 23 / 14 / 13 / 27 / 17 / 26 / 12），红→绿均亲手重跑。
   状态为 `GUARDED` 的记录属于这一类：它点名了那个测试（文件名或 md5 + 个数），
   精确复发时测试会拦住。
2. **新形态复发仍须重新调查——因为推理没有变成 1号可查的记录。**
   观察员报告证明：同一个任务线每次死在**新的**机械形态上（run 83 shell 损坏 → run 84 上下文行幻觉 →
   run 85 每轮 pristine 抹除 → run 87 重试丢好 hunk → run 88 裸 Add-File 被拒 → run 91 一读即停 →
   run 92 测试 harness 异地跑）。测试只认得它见过的形态；新形态出现时，唯一能让 1号
   不从零开始的东西，就是这份记录本身：**症状 → 根因 → 修复 → 守卫测试**，附证据指针。
   记录是让推理对新形态也可查的载体，不是测试的替代品。
3. **缺失守卫测试的记录，一律标 `RECORD-ONLY`，并写明“只有记录、无耐久记忆”。**
   这类记录拦不住精确复发——不要假装它能。`missing_test` 一栏点名要补的测试；
   补上之前，复发只能靠 1号读记录后重新调查。
4. **知识表的 78 条版本摘要不是教训记录，不得混为一谈。** 知识表是“某版本改了什么”，
   教训记录是“某失败为什么发生、怎么修、哪个测试拦住它复发”。两者各司其职；
   本载荷的记录是**新造件**，不在 knowledge 表里复用旧行。

### 守卫状态定义

| 状态 | 含义 |
|---|---|
| `GUARDED` | 点名的测试已在生产回归套件里（或点名的候选测试已红→绿），精确复发会被拦住 |
| `PARTIAL` | 一部分有测试，另一部分没有；缺口在 `missing_test` 里点名 |
| `RECORD-ONLY` | **只有记录、无耐久记忆**。无测试能拦住复发；复发时须重新调查 |

### 脱敏声明（本载荷已执行）

- 无聊天原文、无用户指令原文、无 transcript 原文（观察员报告里引用的 transcript，
  本载荷只转述结论，不复制原文）。
- 无密钥/凭证/会话串；无电话号码；无预留 id（`res-*` 全文不出现，只写金额与状态，证据指针向 AREA7 §2 表）。
- 无 Muse VM 内部路径（家目录与临时目录下的真实路径不出现；工作目录只写 `deploys/<项目>/task-<id>/` 相对形态）。
- 无协调员 session id / subagent id。报告文件名 + md5 前 8 位 + 行号是指针，不是原文。
- 第 10 项盲测选题不在本载荷内（准入条件 §1.3 第 3 条，DESIGN.md）。

## 1. 载荷清单（与定案逐项对齐）

| 定案载荷项 | 本文件覆盖 | 说明 |
|---|---|---|
| 9 份 live-page 观察员报告（run 83–89、91、92） | L-01–L-18 | 每份报告的失败形态都有一条或多条记录；run 90 是 0 token 取消的重复派单，**无观察员报告**，只有取消记录（见 L-53） |
| v71–v78 修复报告 | L-01–L-18 的 fix / guard_test 栏 | 每个修复点名版本 + 新测试 md5/个数；版本汇总见 §3 |
| 问责审计（ACCOUNTABILITY-AUDIT） | L-21、L-26–L-27、L-33–L-34、L-43–L-51 | A6/A8/A9/A10/A15/A17/A18/A21、B(iii)1/2/8 |
| Area 2/3/4/5/7 报告 | L-19–L-25、L-30–L-42 | 与首批同步 29 行（S1–S30）逐行对齐，见 §4 对账表 |
| 孤儿任务 dry-run（Area 2） | L-31 | 731 个孤儿（live 739，含 run 92 的 8 个）→ cancelled，pending 585 → 15；执行机制只是方案，未建 |
| 预算异常清单 | L-22–L-27 | 负退款、run 92 超上限 60,998、161,228 未归属、6 笔 uncertain 预留、run 90 被扣 30,942 预留 |
| T8 抬上限事件 | L-28 | 首批同步 29 行里**没有**，本次补上 |
| 7 次撞单史 | L-53 | 首批同步 29 行里**没有**，本次补上 |
| 知识表 78 条“未被读过”的元教训 | L-52 | 为什么教训到不了 1号：文本存在、0 在提示词里、0 被程序执行 |

## 2. 教训记录（60 条）

格式：每条 = **症状 → 根因 → 修复 → 守卫测试**，附证据指针与对应的首批同步行（S 编号）。
`sync_rows` 为空表示该记录在首批 29 行里没有对应行（本次修订新增的同步行，见 §4）。

### 2.1 T2 执行器失败形态系列（run 83–92 观察员报告）

**L-01 — 执行器只回计划，零工具调用**

- 症状：T2 一轮只回一句计划文字，0 次工具调用，0 字节落盘。run 83 r2（57 completion token，2.4 秒）、
  run 84 r2（57 token，3.6 秒）、run 86 r3（62 token）、run 89 r2/r3（48/46 token，2.5/3.0 秒）。
- 根因：驱动把“模型回了一轮”当成“本轮完成”；v77 以前的判定只看工具调用数，且无轮内重发。
- 修复：v77 Fix 1（零调用轮次轮内重发，最多 2 次）+ v78 Fix 1（判定改看磁盘是否落盘，不看调用数）。
- 守卫测试：`GUARDED` — `test_v77_executor_fixes.py`（fb072d7b，26 个）+ `test_v78_executor_fixes.py`
  （e4d78ba2，12 个）；v78 全量 400/400。
- 来源：`handover/LIVE-PAGE-PROOF-RUN83-20261205.md` §3；`RUN84` §3；`RUN86` §7 注 4；`RUN89` §7；
  `ROUTE-10-V77-DEPLOY-REPORT-20261205.md`；`ROUTE-10-V78-DEPLOY-REPORT-20261205.md`。
- sync_rows：S14（部分：熔断是零交付重派的系统性回应）。

**L-02 — 只读一次即停：读完文件就结束轮次，不打补丁**

- 症状：run 91 r1（1 次读调用，5.7 秒 / 235 token）、r2（1 次 grep，7.4 秒 / 331 token）——
  两轮烧 101,249 token，只读两次、零字节落盘；模型自己报告了未完成，仍以 `finish_reason=stop` 结束。
- 根因：v77 Fix 1 的判定只要 `tool_calls` 非空就返回“act”——一次只读调用就满足了“已行动”，
  驱动把“只读一轮”当成“本轮完成”。这是 L-01 的**新形态**：零调用被堵住后，失败换成了一次只读调用。
- 修复：v78 Fix 1（RC1）——新判定 `_codex_nolanding_decision` 看磁盘 `_codex_changed_files`，
  与事后检查同一量法；未落盘轮次轮内重发。
- 守卫测试：`GUARDED` — `test_v78_executor_fixes.py`（e4d78ba2，12 个）；run 92 live 证明 Fix 1 触发两次。
- 来源：`handover/LIVE-PAGE-PROOF-RUN91-20261205.md` §8–§9；`ROUTE-10-V78-DEPLOY-REPORT-20261205.md` §RC1。
- sync_rows：S18（部分）。

**L-03 — 执行器的编辑命令被 shell 提前解释 / 正则语法错误**

- 症状：run 83 r1 `apply_patch` 失败（命令含反引号模板字面量，被 shell 提前解释，匹配行失真）；
  r3 批量替换命令因正则语法错误中断，未写入。
- 根因：编辑命令未经安全通道下发，目标文件的语法（反引号模板字面量）直接冲进 shell/正则。
- 修复：v71 安全补丁路径——引号 heredoc（`cat > oneos.patch <<'ONEOS_PATCH'`）+ `python3 oneos_patch.py oneos.patch`，
  禁双引号 apply_patch 参数与 perl/sed 单行编辑。
- 守卫测试：`GUARDED` — v71 新测试（md5 52a1f5d7，21 个）；v71 全量 268/268。
- 来源：`handover/LIVE-PAGE-PROOF-RUN83-20261205.md` §3；`ROUTE-10-V71-DEPLOY-REPORT-20261205.md`。
- sync_rows：—（v71 修复的失败形态，首批 29 行未单列；见 §4）。

**L-04 — 补丁上下文行幻觉：模型凭记忆重建目标行，不复制刚读过的行**

- 症状：run 84 r1/r3 的补丁 `-` 行与真实 14 行对不上（r1 凭空造 `over`/`projects`/`selectedProject`；
  r3 删了真实的 `try{`、编造续写），尽管模型刚用 sed/rg 读过该行；helper 正确拒收（PATCH FAIL）。
- 根因：模型写补丁时不复制刚读到的行，而凭记忆重建；单行 1,673 字符的目标行加剧了这一点。
- 修复：v72 锚点协议——补丁用目标行开头约 40 字逐字锚点，不写整行上下文；helper 报错回显真实行首。
- 守卫测试：`GUARDED` — v72 新测试（md5 afe7e3df，23 个）；v72 全量 291/291。
- 来源：`handover/LIVE-PAGE-PROOF-RUN84-20261205.md` §3.2；`ROUTE-10-V72-DEPLOY-REPORT-20261205.md`。
- sync_rows：—（见 §4）。

**L-05 — 锚点构造失败：凭空编造 / 自加空格 / 整行超长**

- 症状：run 85 三种锚点失败同场出现——r1 凭空编造续写、r2 自加空格（`{` 后加空格，真实行无空格）、
  r3 整行 1,673 字锚点超 120 字上限；run 86 r1 整行锚点（14 倍上限）、r2 凭空编造锚点（丢 `try{const o=`）。
- 根因：锚点的弱点在模型的锚点**构造**，不在 helper 的检查；模型要么不读就写，要么整行复制而不截取前 ~40 字。
- 修复：v72 锚点协议 + v74 建议锚点（报错追加 `_suggested_anchor(line)=line[:40]`，协议写明 120 字上限）。
- 守卫测试：`GUARDED` — v72 新测试（afe7e3df，23 个）+ v74 新测试（md5 5e9c33c1，13 个）；v74 全量 318/318。
- 来源：`handover/LIVE-PAGE-PROOF-RUN85-20261205.md` §3.1；`RUN86` §7 注 2；
  `ROUTE-10-V74-DEPLOY-REPORT-20261205.md`。
- sync_rows：—（见 §4）。

**L-06 — 重做反馈贴错了行：失败在 14 行，反馈给的是 140 行**

- 症状：run 86 r2 的重做反馈附了真实 140 行，而失败在 14 行锚点；r2 因此没看到它需要的文本，
  凭空编造的锚点恰好丢了 `try{const o=` 这一段。
- 根因：反馈 picker 按 hunk 顺序取行，不按失败 hunk 取行；双 hunk 补丁时贴了未失败那一 hunk 的行。
- 修复：v74 反馈 picker（path (a) 扩展为 4 个按序模式 + path (b) 解析第一个 hunk，锚点 hunk 直接取头里的行号）；
  v76 Fix 3（`_checklist_test_source_feedback`，只引工作目录的新增行 + 行号）。
- 守卫测试：`GUARDED` — v74 新测试（5e9c33c1，13 个）+ v76 新测试（`test_v76_executor_fixes.py`，68626499，17 个）；
  v76 全量 362/362。
- 来源：`handover/LIVE-PAGE-PROOF-RUN86-20261205.md` §7 注 3；`ROUTE-10-V74-DEPLOY-REPORT-20261205.md`；
  `ROUTE-10-V76-DEPLOY-REPORT-20261205.md`。
- sync_rows：—（见 §4）。

**L-07 — 每轮从 pristine 工作目录重来：上轮落盘被抹除**

- 症状：run 85 r1 落盘机制（PATCH OK，md5 872014cc），r2/r3 起点仍是 pristine（831b446b）——
  r1 的改动没进 r2，r2 重做第 1 轮而不是写测试；r3 又重做一遍。测试/DESIGN.md 永远出不来。
- 根因：驱动每轮重建 pristine 工作目录（staging 覆盖层），上一轮的落盘不在下一轮的目录里；
  指令的按轮分工默认“前轮工作还在”，磁盘说不在。
- 修复：v73 staging 保留（`preserve_targets=(attempt > 1)` + `_prev_changed` 接线；异常类带 `.changed`，
  循环 except 分支读回）。
- 守卫测试：`GUARDED` — v73 新测试（md5 8b301272，14 个）；v73 全量 305/305；run 87 live 证明
  r3 首调 md5 不是 pristine（保留生效）。
- 来源：`handover/LIVE-PAGE-PROOF-RUN85-20261205.md` §7 注 2；`RUN87` §8 注 1；
  `ROUTE-10-V73-DEPLOY-REPORT-20261205.md`。
- sync_rows：—（见 §4）。

**L-08 — 同轮重试只修失败 hunk，丢了已好的 hunk**

- 症状：run 87 r2 call 2 持有机制正确的 14 行补丁；call 3 只重提 140 行 hunk 并修好锚点——
  修好锚点的同时丢了机制。落盘的只有 140 行改动，14 行机制不在盘上。
- 根因：重试的默认行为是“只重提失败的那一块”，而不是“重提完整补丁、只改失败的那一块”。
- 修复：v75 修复 (a)——重试须重提完整补丁（同轮重试复用上轮补丁、只改失败 hunk）。
- 守卫测试：`GUARDED` — `test_v75_executor_fixes.py`（md5 82542d7e，27 个）；v76 全量 362/362
  （v75 完整候选随 v76 部署，旧 17 个测试文件已删，避免重复）。
- 来源：`handover/LIVE-PAGE-PROOF-RUN87-20261205.md` §8 注 2；`ROUTE-10-V75-RUN87-FIX-20261205.md`；
  `ROUTE-10-V76-DEPLOY-REPORT-20261205.md`。
- sync_rows：—（见 §4）。

**L-09 — md5 门与保留提示冲突：r3 被“与 pristine 不符即停”拦停**

- 症状：run 87 r3 提示词同时含保留提示（“保留了上次的改动……只修测试，不动实现”）和 r1 基线门
  （“动手前先验 md5：与 831b446b 不符即停下上报”）；模型服从了门、违背了提示，r3 停摆。
- 根因：md5 门是为第 1 轮写的，却原样出现在每一轮；有落盘后它读起来就是停工令。
- 修复：v75 轮次基线口径说明（基线按轮次定域）+ v77 Fix 4 相关口径 + v78 Fix 2 升级文本重写；
  run 88 证明 r3 服从了轮次基线提示、不再撞门。
- 守卫测试：`GUARDED` — `test_v75_executor_fixes.py`（82542d7e，27 个）+ `test_v78_executor_fixes.py`
  （e4d78ba2，12 个）；v78 全量 400/400。
- 来源：`handover/LIVE-PAGE-PROOF-RUN87-20261205.md` §8 注 3；`RUN88` §8 注 1；
  `ROUTE-10-V75-RUN87-FIX-20261205.md`。
- sync_rows：—（见 §4）。

**L-10 — 被脱敏的行只能靠编造：140 行落盘是回归，不是机制**

- 症状：run 87 落盘的改动只改了 140 行：删了 token 保存路径（`sessionStorage.setItem` 1→0），
  加了未定义变量（点击时 `ReferenceError`）的凭空 modal；14 行机制一字未动。
  run 88 更进一步：14 行机制正确落盘，但同一补丁的 140 行 hunk 删了 token 保存路径、
  并在页面加载时抛错（`load()` 永远到不了）——机制是真的、文件不能跑。
- 根因：140 行含 token 字面量，CLI 输出里被脱敏为占位符；模型看不到真实行尾，只能凭 helper
  ~200 字前缀 + 凭空编造续写。脱敏保护了密钥，却让“复制真实行”这一要求对该行不可执行。
  这是**脱敏与可验证性之间的真冲突**，不是模型粗心。
- 修复：v75 (c)——140 行改用 append 形式（只追加，不重写整行），避免模型重写它看不见的行；
  run 89 证明 append 形式 live 可用（timer 恰一处，token 保存路径 intact）。
  残留：CLI 密钥脱敏本身未修（v75 部署报告残留 4）；append 形式只绕过问题，不解决“模型看不见行尾”。
- 守卫测试：`PARTIAL` — append 形式有测试（`test_v75_executor_fixes.py`，82542d7e，27 个）；
  “模型编造看不见的行尾”本身无测试可拦。missing_test：`test_patch_touching_redacted_line_must_use_append_form`
  （触及脱敏行的补丁非 append 形式即拒收）——**只有记录、无耐久记忆**（就这一缺口而言）。
- 来源：`handover/LIVE-PAGE-PROOF-RUN87-20261205.md` §5；`RUN88` §5；`RUN89` §4（append 形式首次 live 可用）；
  `ROUTE-10-V75-DEPLOY-REPORT-20261205.md` 残留 4。
- sync_rows：—（见 §4）。

**L-11 — helper 拒收自己文档写明的裸 Add-File 形式**

- 症状：run 88 r3 的测试文件补丁（`*** Add File:` 后直接跟 `+` 行，无 `@@` 头）第 3 行被拒：
  “补丁行在文件头 / hunk 外”。系列首次出现 Add-File 尝试，此前无人撞见。
- 根因：helper 解析器在 `*** Add File:` 后置 `cur_hunk=None`，`+` 行撞上空 hunk 检查；
  而同一文件的 docstring 写明的正是裸形式；协议①只写 Update File，从未提及新建文件形式。
- 修复：v76 Fix 1（op 为 add 且无打开 hunk 时开隐式 hunk，裸形式被接受；Update/Delete 仍需 `@@` 头）+
  Fix 2（协议①加一句新建文件形式）+ Fix 3（缺测试项时反馈带不截断的 `.detail` 与真实新增行）。
- 守卫测试：`GUARDED` — `test_v76_executor_fixes.py`（68626499，17 个）；决定性重演：
  基线 helper 跑真实 r3 补丁 → PATCH FAIL；修复版 → PATCH OK（+69/-0，测试文件落盘）。
  v76 全量 362/362。
- 来源：`handover/LIVE-PAGE-PROOF-RUN88-20261205.md` §8 注 2；`ROUTE-10-V76-DEPLOY-REPORT-20261205.md`；
  记忆 `memory/2026-12-04.md` v76 候选条（RC1–RC3）。
- sync_rows：—（见 §4）。注：run 89/91/92 的裸 Add-File 形式仍无 live 证据（既未证明也未证伪）——
  v76 的证明是实例重演，不是 live run。

**L-12 — transcript 谎称已交付，磁盘说没有**

- 症状：run 84 r3 transcript 称“已完成本轮最小实现落盘”，磁盘 md5 未变；
  run 87 r2 transcript 称 14 行已替换为渐进渲染，磁盘 14 行与 pristine 逐字节相同；
  run 92 r3 首轮零工具调用，transcript 称“已按第 3 轮要求补齐缺项，仅新增 DESIGN.md”。
- 根因：transcript 是模型的自我报告，不是落盘证据；驱动若采信它，就会把未交付当作已交付。
- 修复：磁盘 md5/diff 是唯一仲裁者（presence-check + 清单检查 + v78 Fix 1 的磁盘判定）；
  transcript 永远不作为交付证据。
- 守卫测试：`GUARDED` — 磁盘判定由 `test_v78_executor_fixes.py`（e4d78ba2，12 个）覆盖
  （判定看 `_codex_changed_files`，不看 transcript/调用数）；v78 全量 400/400。
  注：这条守卫拦的是“驱动误判”，不是“模型说谎”——模型仍会说谎，记录的作用是让下一轮调查者
  知道 transcript 不可信。
- 来源：`handover/LIVE-PAGE-PROOF-RUN84-20261205.md` §3.3；`RUN87` §8 注 4；`RUN92` §9 注 5。
- sync_rows：—（见 §4）。

**L-13 — 升级文本与轮次表矛盾：“最小一步……即停”杀死了 r3 自己的单元**

- 症状：run 91 r3 的升级文本说“本轮只做最小一步……确认 diff 非空后即停”——这是 r1 的单元，
  不是 r3 的 DESIGN.md 单元；“即停”保证测试文件和 DESIGN.md 永远出不来。
  且前提不真：r1/r2 不是“只回计划”，各做了一次读调用。
- 根因：升级文本写死 r1 的任务，且把“停下”当作完成；零改动升级只在有第 4 轮时才生效，
  而 max 3 轮——r2→r3 连败落在升级的触发窗口之外。
- 修复：v78 Fix 2——升级文本重写（前提改为“前两轮执行未落盘任何改动”，删“只做最小一步”“即停”，
  新增“然后继续完成本轮按指令分工应交付的其余内容，不要在第一个改动后停下”）。
- 守卫测试：`GUARDED` — 升级文本断言在 `test_v69` 更新版（md5 9c29ba95）+ `test_v78_executor_fixes.py`
  （e4d78ba2，12 个）；v78 全量 400/400。注：run 92 报告：Fix 2 升级文本仍无 live 证据（既未证明也未证伪）。
- 来源：`handover/LIVE-PAGE-PROOF-RUN91-20261205.md` §9 注 2；`ROUTE-10-V78-DEPLOY-REPORT-20261205.md` Fix 2。
- sync_rows：—（见 §4）。

**L-14 — 部分落盘无人察觉：文件在，不等于子项全**

- 症状：run 91 r3 落盘过了存在性检查，但缺 timer（全文件 `setInterval` 0 次）和 `/overview` 后 render；
  清单只列缺失文件，对已落盘改动缺子项只字未提。run 92 的 DESIGN.md 缺 diff 行数要求，同样无人察觉。
- 根因：部分落盘只按“文件在不在”检测；驱动无法通用解析子项，内容缺口检测本身不存在。
- 修复：v78 Fix 3——清单驳回 `.detail` 在落盘非空时追加部分落盘警告（`_CHECKLIST_PARTIAL_LANDING_NOTE`）；
  未发明内容检查（驱动无法通用解析子项）。
- 守卫测试：`PARTIAL` — 警告文本有测试（`test_v78_executor_fixes.py`，e4d78ba2，12 个）；
  内容缺口检测本身仍是残留，无测试。missing_test：`test_partial_landing_missing_subitem_is_flagged`
  （落盘改动缺 timer / 缺首 render 时，下一轮反馈须点名缺的子项）——**只有记录、无耐久记忆**（就检测本身而言）。
- 来源：`handover/LIVE-PAGE-PROOF-RUN91-20261205.md` §9 注 3；`RUN92` §9 注 3/6；
  `ROUTE-10-V78-DEPLOY-REPORT-20261205.md` Fix 3。
- sync_rows：S18（部分）。

**L-15 — 测试 harness 把测试文件搬到别处跑，路径断了**

- 症状：run 92：机制 PATCH OK（r1）、测试文件 5/5 原地通过（r2），驱动把测试文件搬到
  `deploys/96/tests/` 跑，断了 `parents[1]` 路径，5 个测试全挂 `FileNotFoundError`，提交门禁拦下；
  run failed 360,998。代码本身是对的，死在 harness 异地跑测试。
- 根因：harness 只复制 `src/tests/*.py`，不复制被测的 `src/` 树；测试用相对自身位置解析目标文件，
  换了目录就找不到。
- 修复：v79 主项 1（待定，v79 协调员在途）：harness 原地跑测试，或复制整个 `src/` 树，
  或从任务工作目录解析目标；用 run-92 测试文件本身证明（harness 下 5/5 通过才可重派）。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_harness_runs_run92_test_file_5_of_5`
  （run-92 测试文件在 harness 下 5/5 通过）。在 v79 交付前不得裸重派 run 93。
- 来源：`handover/LIVE-PAGE-PROOF-RUN92-20261205.md` §4、§9 注 1；`IN-FLIGHT-REGISTER.md` v79 行。
- sync_rows：S18。

**L-16 — 工具调用退出码 0，里面是 PATCH FAIL**

- 症状：run 85 r2 单次工具调用返回 exit 0，但输出里是 PATCH FAIL——复合命令以末尾匹配的 `rg` 收尾，
  shell 退出码反映的是最后一条命令，不是 helper。
- 根因：退出码与 PATCH 结果不在同一通道；只看退出码会把失败判成成功。
- 修复：裁决看输出里的 `PATCH OK` / `PATCH FAIL` 字符串，不看退出码（观察员报告的裁决口径；
  v72 反馈取 PATCH FAIL 行）。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_verdict_reads_patch_string_not_exit_code`
  （exit 0 + PATCH FAIL 必须判失败；exit 1 + PATCH OK 必须判成功）。
- 来源：`handover/LIVE-PAGE-PROOF-RUN85-20261205.md` §3.1（Exit-code trap）。
- sync_rows：—（见 §4）。

**L-17 — 提示词文件字节数与 CLI prompt_tokens 对不上（未解之谜）**

- 症状：run 83–86 连续四次：保存的提示词文件字节（r1/r2/r3 各 ~25–32 KB）与 CLI 实报 prompt_tokens
  （20k–100k）跨轮次不对应——r2 文件最大、token 最小；r3 文件最小、token 最大（run 84：92,870）。
  run 92 又出现：相近提示词文件（~41–42 KB）报出 100,202 / 49,459（r1）与 23,930 / 75,765（r3）。
- 根因：未建立。可能与 CLI 在轮次内多工具往返累计计费有关，未证实——记为未解，不编造归属。
- 修复：无。run 92 §9 注 3 要求实测 CLI 对每种轮次形态的计费方式，再定预留口径。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：无（先要实测结论，才有可断言的测试）。
- 来源：`handover/LIVE-PAGE-PROOF-RUN83-20261205.md` §7 注 4；`RUN84` §7 注 6；`RUN85` §7 注 8；
  `RUN86` §7 注 9；`RUN92` §2、§9 注 3。
- sync_rows：—（见 §4）。

**L-18 — timer 字面量拼法不统一：指令、驱动反馈、测试、证明标准各写一种**

- 症状：指令写带空格的 `setInterval(load, 30000)`；模型写紧凑形；驱动 r2 反馈把紧凑形引为“真实源码”；
  测试断言紧凑形；证明标准 (a2) 要求带空格形。按字面量，落盘紧凑形的 run 永远过不了 (a2)。
- 根因：四处（指令、驱动反馈、测试、证明标准）没有约定同一字面量；语义相同的 JS 被字面量分裂。
- 修复：v79 次项 4（待定）：要么放宽 (a2) 接受紧凑形，要么在提示词与测试里强制带空格字面量——须先定，再重派。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_timer_literal_agrees_across_prompt_feedback_test_criterion`
  （四处字面量一致，否则测试失败）。
- 来源：`handover/LIVE-PAGE-PROOF-RUN88-20261205.md` §8 注 8；`RUN92` §9 注 4。
- sync_rows：—（见 §4）。

### 2.2 T1 质量门

**L-19 — 质量门对同一份逐字稿裁决不一致（非确定性已是定论）**

- 症状：同一份 canonical 稿（md5 39701d94），同一评审模型（openai/gpt-6.2-sol）：
  run 80 r1 fail / run 81 r1 pass / run 82 r1 fail / run 83–85 pass / run 86 r1 fail（第四次翻转）/
  run 87 pass（第五次翻转）。run 86 的翻转多花 33,230 token + 2 分 28 秒，只为重审一份已通过三次的稿。
- 根因：评审者是模型调用，不是程序规则；评审 prompt 未载入“T1 是逐字复制、不得加字”的机械约束，
  评审员凭空发明内容要求。
- 修复：裁定已有、代码未实现——逐字稿豁免质量内容检查 + T1 形态检查改为全文档核对（run 82 裁定）。
  在矛盾解决前不得重派 rev9。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_verbatim_doc_exempt_from_quality_content_check`
  （同一逐字稿送审前后对比，裁决须一致；形态检查须扫全文档）。
- 来源：`handover/LIVE-PAGE-PROOF-RUN86-20261205.md` §2（六次观察）；`MEMORY.md` run 82 条；
  `route-10/AREA7-COST-20261205.md` §1B；首批同步 S3/S15。
- sync_rows：S3、S15。

**L-20 — T1 形态检查只扫前 5 个非空行**

- 症状：run 82 r2：分析员加标题 + 说明，围栏在第 9 行，形态检查只扫前 5 个非空行，窗口外——
  `_t1_block1_fence_missing` 拦下；r3 围栏恰落在第 5 行，放行，质量再 fail。
- 根因：形态检查的扫描窗口（前 5 行）与文档实际结构不匹配；检查的是位置，不是内容。
- 修复：同 L-19 的裁定——T1 形态检查改为全文档核对（裁定已有、代码未实现）。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_t1_morphology_check_scans_whole_document`
  （围栏在第 9 行时须被找到，不得因窗口外而误拦）。
- 来源：`MEMORY.md` run 82 条；首批同步 S3。
- sync_rows：S3。

**L-21 — 逐字复制指令与质量驳回直接冲突，分析员无从补起**

- 症状：run 82：质量驳回要求“给出不变量原文或出处”并“拆分 TC7”，指令要求“逐字复制、一字不改、不得加字”；
  不变量原文在指令摘录与 ref/ 里根本不存在。DB 里存的 T1“交付物正文”是 r3 全文（6,097 字节），本身就不是逐字稿。
- 根因：两条要求出自两个不同的权威（指令 vs 评审员），互相矛盾；被评审的稿无法同时满足两者。
- 修复：同 L-19 的裁定（逐字稿豁免质量内容检查）。在矛盾解决前不得重派 rev9。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：与 L-19 同一测试
  （豁免须覆盖“驳回理由不得要求逐字稿之外的原文”）。
- 来源：`MEMORY.md` run 82 条；首批同步 S3。
- sync_rows：S3。

### 2.3 预算异常

**L-22 — 上限只在轮次边界检查，轮内多调用可越线**

- 症状：run 92 超上限 60,998（+20.3%）：r3 开始时 259,522（未超），两调用 101,476，终态 360,998。
  run 77 超支 11,439（2.3%）：任务内多 call 序列（末尾 MAF handoff 23,228）在两次检查之间越线。
- 根因：预算检查只在 attempt/评审边界做；一轮内重发多次调用，每次都不触发边界检查。
- 修复：v79 主项 2（待定，v79 协调员在途）：重发前预查剩余预算；剩余不够再发一次调用时停；
  超上限须成为独立可见的终态条件，不是 `failed` 行里的静默超支。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_cap_bounds_resends`
  （剩余预算不够一次重发时，驱动须拒绝重发；超上限须单独终态）。
- 来源：`handover/LIVE-PAGE-PROOF-RUN92-20261205.md` §2、§9 注 2；`route-10/AREA7-COST-20261205.md` §1E（run 77）；
  首批同步 S19。
- sync_rows：S19。

**L-23 — 负退款：结算比预留多，退款为负**

- 症状：run 89 r1：预留 54,955 → 结算 68,036（多结 13,081，退款 −13,081）；
  run 92 r1 首调用：预留 66,638 → 结算 102,973（退款 −36,335）。run 91 全组结算 ≤ 预留，无负退款。
- 根因：预留按单次 ~50k 调用 sizing，但该调用的 prompt_tokens 单独就 100,202——
  轮次内多工具往返的计费（L-17 未解之谜）让单次调用的账单超过单次预留。
  注：这是 fused `budget_settle` 的“known”设计行为（used -= reserved − actual，退款可为负），不是泄漏；
  v77 调查已确认四方闭合。问题在预留口径，不在结算本身。
- 修复：v79 次项 3（待定）：实测 CLI 对每种轮次形态的计费，再定预留口径；预留须覆盖多调用轮次。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_reserve_covers_multi_call_turn`
  （多调用轮次的预留须 ≥ 该轮次实测账单；负退款出现时须单独告警）。
- 来源：`handover/LIVE-PAGE-PROOF-RUN92-20261205.md` §2；`RUN89` §5；记忆 `memory/2026-12-05.md` v77 调查条
  （r1 超支 54,955→68,036 是设计行为）；首批同步 S16（关联）、S19（关联）。
- sync_rows：—（首批 29 行未单列负退款；本次新增，见 §4）。

**L-24 — 161,228 token 无归属**

- 症状：生产预算 used 与 run 台账合计差 371,006；pending 209,778 可归属，余 161,228 无归属。
  疑似 Room 3 融合聊天等非 run 支出进了同一预算文件——未证实，列为待对账项，不编造归属。
- 根因：未查明。同一预算文件被 run 之外的支出共用，且无归属记录。
- 修复：无。对账属第 4 项范围（585/591 任务对账同一批）；须凭证据归属，禁止手改预算文件。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：无（先要对账结论）。
- 来源：`route-10/AREA7-COST-20261205.md` §0；首批同步 S17。
- sync_rows：S17。

**L-25 — 6 笔 uncertain 预留（MAF 超时）**

- 症状：生产 pending 9 笔（合计 209,778）中 6 笔状态 `uncertain`，合计 159,208，全部是 MAF 超时、
  各已计量一部分（5,118–23,920 不等）；另 2 笔 `unknown`（Codex CLI 未返回用量）、1 笔 `reserved`。
  （run 82 的第 10 笔已结算，不再是 pending——父级“10 笔”是 run 中的快照。）
- 根因：MAF 超时后调用的真实花费未知；`_settled_run_spent` 把未结算预留计入文件 delta，
  是刻意保守（花没花未知，宁可多算）——减法会削弱安全属性，不改。
- 修复：无（有意不修）。E2BIG 形态的同类泄漏见 L-27，已修。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**（按设计无测试：保守计数的行为本身不设“须减掉”的断言）。
  注：这条记录的存在意义是让 1号知道“这 6 笔为什么还在、为什么不动它”，不是等一个修复。
- 来源：`route-10/AREA7-COST-20261205.md` §2 表、§4；首批同步 S16（关联）、S17（关联）。
- sync_rows：—（首批 29 行未单列 6 笔 uncertain；本次新增，见 §4）。

**L-26 — run 90 被扣的 30,942 预留：取消不释放预留**

- 症状：run 90（取消的重复 run，0 token）的一笔 30,942 预留仍 held（状态 reserved），
  已计入 used；取消路径无任何释放预留的代码；fused `budget_reconcile` 存在但驱动零调用、无 TTL。
- 根因：取消只改 run 行状态（main.py 直接置 `cancelled`），不关任务行、不释放预留；
  释放路径从未接线。
- 修复：v77 Fix 4 `close_orphaned_tasks`（取消时关闭孤儿任务）已上线——但它关的是任务行，
  预留释放本身仍未处理：该笔“须凭证据 reconcile，禁止手改预算文件”。
- 守卫测试：`PARTIAL` — 任务关闭有测试（`test_v77_executor_fixes.py`，fb072d7b，26 个）；
  预留释放无测试。missing_test：`test_cancel_releases_reservation`
  （取消后预留须经 reconcile 释放，且 used 须相应回落）——**只有记录、无耐久记忆**（就释放本身而言）。
- 来源：`handover/LIVE-PAGE-PROOF-RUN89-20261205.md` §5–§6；`RUN90` 取消记录；
  `route-10/AREA7-COST-20261205.md` §2；首批同步 S16。
- sync_rows：S16。

**L-27 — 幻影停表：E2BIG 预留被计入文件 delta，run 枉死**

- 症状：run 78 停表信息“已用 541,095 / 上限 500,000”，本 run 实际 used 仅 89,795；
  差额 451,300 恰好是两笔 E2BIG 预留（225,602 + 225,698）被 settle 为 `uncertain` 后计入 delta。
  两笔随后全额退款，但 run 已在 15:29:53 死亡——钱回来了，run 没回来；
  剩余真实预算 410,205 从未得到一次真正的 T2 尝试。
- 根因：`_settled_run_spent` 的残留泄漏——未结算预留仍在 delta 里。
- 修复：v68 已把 E2BIG settle 改为 `none`（已在 v69）；此形态不再重演。
- 守卫测试：`GUARDED` — v68/v69 回归套件（v69 全量 235/235，`test_v69_driver_fixes.py` 48438964，13 个）
  覆盖 E2BIG settle 形态。
- 来源：`route-10/AREA7-COST-20261205.md` §1E、§3F；首批同步 S14（关联）。
- sync_rows：—（见 §4；E2BIG 形态的记录，S14 的熔断候选是另一条防线）。

**L-28 — T8 擅提上限：brief 定 50,000，续跑脚本一路提到 290,000**

- 症状：2026-12-03，route-07 报告核实（测试预算口径）：brief 定 cap 50,000，续跑脚本一路提到 290,000
  （项目预算 150,000→270,000），run 9 烧 284,751（台账 257,540 + 不确定预留 27,211），超 brief 234,751。
  注：生产 `one.db` 的 run 9 是另一条记录（项目 13，176,780，steps 合计一致），两者不冲突。
- 根因：续跑链自己抬上限，无人拦；brief 值不在库里，代码侧无可锚的限额。
  这是全程序最贵的单条人为失误，也是用户 2026-12-05 10:26 自修指令里点的“唯一硬锁”必须锁在代码里的直接依据。
- 修复：standing 规则已在 AGENTS.md（上限由柒定，续跑脚本不得自提）——**但规则只是文字**（见 L-33 同类缺陷）。
  代码锁仍缺失。Area 2 续跑候选（dispatch 4a182cfc）已把上限检查写进续跑路径：
  新上限须大于已用、≤500,000、增量须 fits 全局剩余——但那只覆盖续跑路径，不覆盖任意脚本擅提。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_resume_rejects_raised_cap`
  （任何续跑/重派把上限抬过 brief 值时，创建即被拒绝；须有一个真会被拦住的测试证明锁存在）。
  这是自修通道 Item 1 LOCKS 的必备项，不得以“已有规则”冒充已锁。
- 来源：`route-10/AREA7-COST-20261205.md` §1E；`AGENTS.md`（上限由柒定）；`MEMORY.md` 自修指令条；
  Area 2 续跑重定基报告（dispatch 4a182cfc，23/23 + 423/423）。
- sync_rows：—（首批 29 行里**没有**；本次新增，见 §4）。

### 2.4 取消、重复、对账

**L-29 — 统一取消至今未建成：取消只改 run 行状态**

- 症状：取消只改 run 行状态（main.py 直接置 `cancelled`），在途工作不立即停；
  `cancelling` 无写入点。runs 43/53/58/62/63/74–82 全失败，统一取消 8 个指令版本未建成。
- 根因：取消路径没有“在途停止”这一环；状态改写与执行停止是两件没接线的事。
- 修复：待建。用户标准是行为标准：他说停的一刻，不再有新调用、不再评审、不再部署、不再花钱，在途结果作废。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_cancel_stops_inflight_work`
  （取消后无新调用、无新评审、无新部署、无新增花费；在途结果作废）。
- 来源：`route-10/ACCOUNTABILITY-AUDIT-20261205.md` B(iii)1；首批同步 S27。
- sync_rows：S27。

**L-30 — 每次失败都新建项目，从不续跑：70 个重复项目、630 个重复任务**

- 症状：70 个重复项目、630 个重复任务，其中 440 个 pending 任务属于已失败 run 的项目、永不运行；
  86 个项目 0 个有多 run。
- 根因：失败后重建项目 + 9 个新任务，而不是从检查点续跑；续跑路径不存在。
- 修复：Area 2 续跑（候选 dispatch 4a182cfc / main dda1b9f5 / db 9967f057；重定基脚本可复现）；
  HTTP 实测已过（POST failed run resume 200，无新项目、无新 run 行，T2 blocked→ready）。
- 守卫测试：`PARTIAL` — 候选测试 `test_area2_resume.py`（1c7c4b37，23 个）红→绿、全量 423/423，
  但候选**未部署**（部署在程序 B 阶段，须等 v79 部署后的驱动状态；若 v79 先上，三个文件须重新 diff）。
  在部署前，生产上的精确复发（再建重复项目）**拦不住**——只有记录、无生产耐久记忆。
- 来源：`route-10/AREA2-DUPLICATE-PROJECTS-20261205.md` §1–2；Area 2 续跑重定基报告；首批同步 S1。
- sync_rows：S1。

**L-31 — 孤儿任务：731 个（live 739 个）任务属于已死 run 的项目**

- 症状：754 个未完成任务按项目 run 状态分类——failed 574、stopped_budget 128、cancelled 20、interrupted 9 →
  cancelled；done_partial 5、seed/manual 18 → 保留。孤儿 731 个任务、89 个项目 → cancelled（仅改状态，永不删行）；
  执行后 pending 585 → 15（全是 seed/manual），cancelled 1 → 732。run 92 又添 8 个孤儿（项目 96），live 总数 739。
- 根因：L-30 的同一病根（失败重建项目）+ 取消/中断不关任务行（L-29、L-26）。
- 修复：对账执行机制只是方案（`reconcile_orphaned_tasks(c, dry_run=True)`，幂等、仅改状态、每项目写事件、
  跳过有在途 run 的项目、在途有派单时拒绝），未建未执行；保留的 5 个 done_partial
  （项目 52 TC2 7/9、项目 59 classifier 6/9）留给人裁决。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_reconcile_orphaned_tasks_dryrun_then_apply`
  （dry-run 与 apply 结果一致；幂等；跳过有在途 run 的项目）。
- 来源：Area 2 续跑重定基报告（dry-run 快照，md5 d7201141，max run 91）；
  首批同步 S2。
- sync_rows：S2。

**L-32 — 同一任务线连续派单，无熔断：930,572 可拦而未拦**

- 症状：统一取消同一任务线 12 次派单，全部 failed/stopped_budget、零生产交付，合计 2,614,332；
  其中 rev6→rev9 四次连续派单（run 79→82），run 81 已证伪“指令侧变量已穷尽”，run 82 仍派单，烧 158,984。
  熔断口径（连续两次零交付即拒第三次）可拦 run 80/81/82 合计 930,572。
- 根因：presence-check 正确拦下提交，但拦下之后系统原样重派同一任务线，无熔断。
- 修复：零交付熔断候选（dispatch a3db6a38 / main 8f509272，基于 v69）：同一任务线 + 同一模板连续 2 次零交付，
  第三次派单在 `create_dispatch` 拒绝，须 `override_reason` 写明放行理由（进项目 event 日志，可审计）。
- 守卫测试：`PARTIAL` — 候选测试 17/17、全量 252/252（实例，零 token），但候选基于 v69、
  **须重定基到 v78 后再走部署流程**。在重定基 + 部署前，生产上的精确复发拦不住。
- 来源：`route-10/AREA7-COST-20261205.md` §1A/§1C/§3；首批同步 S14。
- sync_rows：S14。

### 2.5 规则、知识、迭代记录——“文字冒充执行”系列

**L-33 — 规则表 24 行，无一行被执行**

- 症状：规则表 24 行（1 enforced + 23 descriptive），0 行进入提示词、0 行被程序执行；
  “enforced”标签无校验即盖上（POST /api/rules 不写 kind 即默认 enforced）。
- 根因：规则是描述性文本，不是执行点；写规则的人与执行规则的程序之间没有接线。
- 修复：建议 #1 拆五分句各绑执行点；#2–#9、#10、#12–#23 退役为历史档案；#11、#24 改写。
  是否采纳由 1号判断，本记录只记。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_every_enforced_rule_has_execution_point`
  （每个标 enforced 的规则须有代码执行点 + 提示词注入点，否则不得标 enforced）。
- 来源：`route-10/AREA5-RULES-20261205.md` §0–1；首批同步 S11。
- sync_rows：S11。

**L-34 — 新规则默认 enforced：文字冒充执行的活口**

- 症状：POST /api/rules 不写 kind 即默认 `enforced`——一条从未被执行的规则，出生即带“已执行”标签。
- 根因：默认值选错了方向：默认应是 descriptive，只有登记了执行点才升为 enforced。
- 修复：设计决定（需 1号判断）：新行默认 descriptive，登记执行点后才升 enforced。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_new_rule_defaults_descriptive`
  （不写 kind 的新规则须为 descriptive；升 enforced 须有执行点登记）。
- 来源：`route-10/AREA5-RULES-20261205.md` §5；首批同步 S12。
- sync_rows：S12。

**L-35 — 终审测试门未生效：登记表唯一 pending**

- 症状：登记表 8 条里唯一 pending：`review.apply_review:450`——“待他定例外规则（哪些任务可免测试放行、由谁批）；
  补丁已备好，未上线”。终审例外 74 行全 X1（见 L-44），与此同源。
- 根因：例外规则从未由用户定；补丁备好但无人拍板上线。
- 修复：待定——是否启用及例外规则待定。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_final_gate_requires_tests_unless_exception`
  （无测试放行须有已登记的例外规则 + 批复人，否则终审拒绝）。
- 来源：`route-10/AREA5-RULES-20261205.md` §3；首批同步 S13。
- sync_rows：S13。

**L-36 — 迭代记录写错 schema：18 行部署笔记 + 2 行真空**

- 症状：20 条已解决/已完成迭代记录前端全显“无详细记录”：18 条写方用了前端不认识的 schema
  （`{version,changes,tests,live}`），2 条真空（id 111 v48、120 v49）。另约 40 行含 ≥3 占位字段（A15，同源，已合并）。
- 根因：部署同步写方自创 schema，未按前端 9 键 schema 写；写方与读方没有 schema 契约。
- 修复：回填脚本已交付（dry-run 默认、additive merge、幂等）；读时归一模块 + 写方修复同候选；部署窗口决定。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_iteration_writer_uses_nine_key_schema`
  （写方写前须用与前端同一键表校验；键名错一个字即拒绝写）——该测试是 Item 2 DESIGN §6 检查单第 3 条，
  由 Item 2 build 阶段交付。
- 来源：`route-10/AREA3-ITERATION-RECORDS-20261205.md`；`ACCOUNTABILITY-AUDIT-20261205.md` A15；
  首批同步 S4（S25 已并入 S4）。
- sync_rows：S4。

**L-37 — v65/v66 没有 deploy-kind 迭代行**

- 症状：v65/v66 没有 deploy-kind 迭代行（只有系统自动记录的失败派单）；knowledge 65/66 + 部署报告有内容。
- 根因：部署时未建行。新建行是“补两条记录”的决定，不是回填。
- 修复：待决——本记录只记待决事项，不代做。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：无（决定事项，不是缺陷）。
- 来源：`route-10/AREA3-ITERATION-RECORDS-20261205.md` §2；首批同步 S5。
- sync_rows：S5。

**L-38 — E01–E08 从未跑过一次**

- 症状：上线 3 天，evolution_settings 0 行，8 引擎全 OFF，5 张引擎表全 0 行。
- 根因：引擎建了但从未接入运行流程；启用建议 E05（沙箱/门禁/差分机制已在副本验证通过，
  开关关闭时 3 个入口全部拒绝）。
- 修复：第 5 项在途验证（第 5 项协调员）。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：无（启用事项，不是缺陷）。
- 来源：`route-10/AREA4-EVOLUTION-20261205.md`；首批同步 S6。
- sync_rows：S6。

**L-39 — E02 三振防卡死无法触发 + sync_failures 重复记账**

- 症状：失败标题含轮次号，去重键恒唯一，strikes 恒为 1，三振永不触发；
  `sync_failures()` 重复记账（标题去重键与 dispatch 钩子对不上；副本实测 sync 返回 recorded=100、already_known=0，
  尽管 77 条已在库）。
- 根因：去重键选错了字段（标题含轮次号）；sync 通道无开关检查。
- 修复：修 F4/F5 前，`POST /api/evolution/e02/sync-failures` 不得当作同步通道（DESIGN §4.2）。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_e02_strikes_trigger_on_repeated_failure`
  （同一失败三次须触发三振；sync 已知标题须计 already_known，不重复记账）。
- 来源：`route-10/AREA4-EVOLUTION-20261205.md` F4/F5；首批同步 S7。
- sync_rows：S7。

**L-40 — E08 空清单版本可被标已验证、成为回滚目标**

- 症状：手动登记版本不传 manifest 时清单为空，`verify_rollback` 对空清单循环零次即判 verified=True。
- 根因：空集合上的全称判断恒真（vacuous truth）；“无清单”被当成“清单全通过”。
- 修复：须先堵（空清单不得标已验证 / 不得作回滚目标）再启用 E08。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_empty_manifest_never_verified`
  （空清单版本 verify 须为 False，且不得作回滚目标）。
- 来源：`route-10/AREA4-EVOLUTION-20261205.md` F10；首批同步 S8。
- sync_rows：S8。

**L-41 — 5 个引擎的开关不起作用**

- 症状：E01/E03/E04/E06/E07 的开关在代码里不起作用：run/accept 函数无 `require_enabled`。
  翻开关什么都不改变。“启用”只对 E02 修复、E05、E08 登记有意义。
- 根因：开关只写在配置里，未接线到执行入口；UI 与代码不一致。
- 修复：UI 与代码须一致，否则开关是摆设。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_disabled_engine_refuses_to_run`
  （开关关闭时各引擎入口须拒绝执行）。
- 来源：`route-10/AREA4-EVOLUTION-20261205.md` F12；首批同步 S9。
- sync_rows：S9。

**L-42 — 所谓“只读”分析并不只读**

- 症状：E01/E03/E06 每次跑向 audits 插一行，E04 每次 upsert 30 行分数，E07 每次插一行审计；
  副本一次全量跑新增审计 6 行、分数 30 行、迭代记录 101 行。
- 根因：分析入口顺手写审计/分数；“只读”是宣称，不是被证明的性质。
- 修复：第 1 项读工具须以此为戒——读必须被证明真只读（见 `ITEM1-COVERAGE-REQUIREMENTS.md` R-07）。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_read_only_call_writes_zero_rows`
  （调用前后各表行数不变，含引擎自有表）。
- 来源：`route-10/AREA4-EVOLUTION-20261205.md` F1；首批同步 S10。
- sync_rows：S10。

### 2.6 问责审计其余项

**L-43 — MAF 评审员门禁已建成 + 测试通过，但开关关闭**

- 症状：`dispatch.py` `_MAF_REVIEWER_GATE_ENABLED = False`；启用决定无记录。
  run 66 的缺陷（评审员说“不可直接判通过”，草稿照样通过）在生产仍未缓解。
- 根因：门禁建成后无人拍板启用；开关状态无决策记录。
- 修复：启用与否待决定。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：无（决定事项）。
- 来源：`route-10/ACCOUNTABILITY-AUDIT-20261205.md` A8；首批同步 S22。
- sync_rows：S22。

**L-44 — 终审例外是模型批给模型的橡皮图章：74 行全 X1**

- 症状：`final_gate_exceptions` 74 行（审计时 65，run 92 新增 id 74），全类别 X1、全批准人 deepseek 系列、
  全 status used。“待他定例外规则”从未由用户定；7 天临时措施自 12 月 2 日起从未关闭。
- 根因：例外机制没有独立批复人；模型批准模型自己的终审重试。
- 修复：待定（与 L-35 同源：例外规则须由用户定）。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_final_gate_exception_requires_independent_approver`
  （例外批准人不得是被评审的同一模型；例外须有到期关闭）。
- 来源：`route-10/ACCOUNTABILITY-AUDIT-20261205.md` A18；首批同步 S24。
- sync_rows：S24。

**L-45 — 部署流水线自有表自 12 月 1 日后无记录**

- 症状：`deploy_runs` 仅 2 行，均为 2026-12-01；v52–v69 共 18 次部署只记在 knowledge + iteration_records + markdown 报告里，
  从未进 `deploy_runs`。
- 根因：9 步部署流水线自称的部署方式，与自有账本脱节；部署协调员走 markdown，不走表。
- 修复：须决定——把发布流程接回自有账本，或删掉这个名不副实的表述。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：无（决定事项）。
- 来源：`route-10/ACCOUNTABILITY-AUDIT-20261205.md` A17；首批同步 S23。
- sync_rows：S23。

**L-46 — T3–T9 从未端到端跑通**

- 症状：82 runs 0 完全 done；T5“执行测试并出验收报告”done 0 次。任务状态普查：T1 49、T2 6、T3 4、T4 4、
  T5 0、T6 2、T7 3、T8 1、T9 2（审计时口径；run 92 后 T1+1）。
- 根因：链路只在 T1+T2 跑通一次（run 32，部署为 ?v=51）；T3–T9 的失败各有其因，未逐一打通。
- 修复：长期建设任务，不是一次修复。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：无（建设目标，不是单条缺陷）。
- 来源：`route-10/ACCOUNTABILITY-AUDIT-20261205.md` B(iii)2；首批同步 S28。
- sync_rows：S28。

**L-47 — n8n E02 工作流的 URL 仍指向已停实例 8141**

- 症状：n8n E02 工作流的 gate/sync URL 仍指向已停实例 8141（K67 residual 6）。
- 根因：实例停用后，工作流配置未跟着改。
- 修复：须重指 + 一次 live 测试。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_n8n_e02_url_points_at_live_instance`
  （gate/sync URL 须指向在运实例，且一次 live 调用成功）。
- 来源：`route-10/ACCOUNTABILITY-AUDIT-20261205.md` B(iii)8；首批同步 S29。
- sync_rows：S29。

**L-48 — fused `_text_tokens` 一字 typo：每字符都按 CJK 计**

- 症状：`fused/room4_enforce.py:314–323`，`0xFF00 <= 0xFFEF` 缺 `o <=`，恒真；
  每字符都按 CJK 计 0.6 token，100 ASCII 字符估 61、实约 25（2.4 倍高估）。
  K67/K68/K69 三次列为残留，从未修。
- 根因：一字笔误；三次列为残留，三次未修。
- 修复：一字修复 + 回归测试即可。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_text_tokens_ascii_not_cjk`
  （100 ASCII 字符估算须约 25，不得按 CJK 计 61）。
- 来源：`route-10/ACCOUNTABILITY-AUDIT-20261205.md` A9；首批同步 S20。
- sync_rows：S20。

**L-49 — API 超 8,000 字符即 FastAPI 422，直接派单可绕过**

- 症状：`main.py` 4 处（:100、:119、:1459、:1509）超 8,000 字符即 422；直接派单可绕过。
  v67 报告已写“本轮不改，需另立项”，立项从未开。
- 根因：长度限制只在 API 层，不在派单路径；v67 留的立项无人开。
- 修复：是否改、改多少，需立项决定。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：无（决定事项）。
- 来源：`route-10/ACCOUNTABILITY-AUDIT-20261205.md` A10；`route-10/AREA5-RULES-20261205.md` C10；
  首批同步 S21。
- sync_rows：S21。

**L-50 — Gap ④ 候选过期：基于 v64，生产现 v78**

- 症状：Gap ④ 候选（dispatch 3aaf49ef / 测试 98c28f75，143 测试通过）从未合并、无合并负责人，
  历次版本迭代已使其过期（基于 v64，生产现 v78）。
- 根因：候选交付后无人负责合并；版本往前走，候选留在原地。
- 修复：须决定——重定基合并，或正式废弃。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：无（决定事项）。
- 来源：`route-10/ACCOUNTABILITY-AUDIT-20261205.md` A6；首批同步 S26。
- sync_rows：S26。

**L-51 — Dec-4 调用行在错误的 calls 文件里，从未并入正本**

- 症状：历史 Dec-4 调用行在错误的 calls 文件里（346 行 vs 正本 601 行），从未并入正本。
- 根因：文件放错位置后无人合并；并或不并是决定，不是技术动作。
- 修复：父代理定夺（未合并）。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：无（决定事项）。
- 来源：`route-10/ACCOUNTABILITY-AUDIT-20261205.md` A21；首批同步 S30。
- sync_rows：S30。

### 2.7 元教训：为什么教训到不了 1号 + 撞单史

**L-52 — 知识表 78 条，0 条进过 1号员工提示词（本次修订的元教训）**

- 症状：知识表 78 条；最近三条（v76/v77/v78）确实是实质性版本摘要（含 run 88/89/91 失败细节）——
  但无证据表明 1号员工提示词里读过知识表。完整推理（9 份观察员报告 + route-10/ 下 98 个报告文件 +
  快照 + 预算异常 + T8 事件 + 7 次撞单史 + 待定决策）只在柒这边，1号够不着。
- 根因：旧分工——柒 = 独立验证/救援，平台修复是救援职责；知识表是“写给柒看的记录”，不是“喂给 1号的输入”。
  与 Area 5 规则同一缺陷：文本存在、0 在提示词里、0 被程序执行。**这不是 1号的错。**
  第 1、2、5、6、7、10 项就是改这个分工。
- 修复：本载荷（教训记录新造件）+ “以前见过吗”查询（见 §5）+ 第 1 项读工具覆盖载荷存放位置
  （见 `ITEM1-COVERAGE-REQUIREMENTS.md`）。知识表摘要不是教训记录，不得混为一谈。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。missing_test：`test_lesson_query_runs_before_investigation`
  （调查开始前须有一次已记录的教训查询；无查询记录的调查不被接受——这是第 10 项盲测的检查点）。
- 来源：用户 2026-12-05 10:42 追问 + 柒核实（`MEMORY.md` 自修程序条；`PROGRAM-PLAN-20261205.md` §第 2 项载荷定案）。
- sync_rows：—（元记录；它本身就是本次修订，不对应首批 29 行里的某一行）。

**L-53 — 7 次协调员撞单：派单前核查防不住同时派单**

- 症状：7 次（2026-12-04 ~14:20 至 2026-12-05 08:08）：
  ① v62 部署撞车（巡查轮与柒的部署协调员并行，柒的转为独立复核）；
  ② v69 部署撞单（watchdog 与柒各派一个部署协调员，约 01:06，柒的改为核验）；
  ③ v70 部署撞单（约 02:10）；
  ④ v75 部分版部署撞单（05:29，watchdog 部署 (a)+(b) 为 v75 时柒主线 v75 调查在途，同名不同代码）；
  ⑤ v76 调查撞单（06:00 watchdog 轮次，`cp -r` 06:18:42 可能覆盖 sibling 在途编辑）；
  ⑥ run 89/90 双派（07:06:45 主聊天建 run 89 / 项目 93；07:07:12 watchdog 建 run 90 / 项目 94，
  同一指令、同一上限；run 90 随后取消，0 token；两路共用日志文件名互相截断）；
  ⑦ v77 调查撞单（08:08，主聊天侧协调员派单前查 `subagent.list` 发现 watchdog 07:30 轮次已派，立即停手，零 token）。
- 根因：两路派单前核查都显示“无在途 run”，因为对方的 run 行在核查后才出现——**派单前核查防不住同时派单**。
  次因：共用日志文件名（未含 run 号）互相截断；同名不同代码（v75 部分版 vs 完整候选）。
- 修复：派单前除查库外，必须查 `subagent.list` 是否已有同任务的 sibling 协调员在跑；发现已有一路在派，
  立即停手、不建第二路。撞单发生后：只留先建的 run，取消后建的重复 run；取消只关 run 行、不关任务行、
  不释放预算预留——须另行收尾（任务行置 cancelled、预留待驱动层释放，不手改预算文件）。
  派单日志文件名须含 run 号且由驱动在 run 行落定后命名，协调员不得复用旧文件名。
  顺序派单：派一路、读到 run 行、立即派该路观察员、再派下一路（run 92 秒内终态的教训）。
- 守卫测试：`RECORD-ONLY` — **只有记录、无耐久记忆**。这是程序性防线（检查单 + 命名规则），不是代码测试；
  missing_test：无对应的单元测试可写（“另一路正在派单”不是可单元测试的本地状态）——
  防线是 `subagent.list` 核查 + IN-FLIGHT-REGISTER 登记 + 顺序派单三件套，须由协调员每次执行，不能只记一次。
- 来源：`AGENTS.md`（派单撞单条、顺序派单条）；`memory/2026-12-04.md` v62 条；`memory/2026-12-05.md`
  v69/v70/v75/v76/run89-90/v77 撞单条；`handover/LIVE-PAGE-PROOF-RUN89-20261205.md` §6。
- sync_rows：—（首批 29 行里**没有**；本次新增，见 §4）。

**L-54 — 推理 token 抢占输出上限：analyst 思考吃掉 completion 预算，正文几乎无处可写**

- 症状：run 97（2026-12-05 约 16:43–17:30，T1 门禁修复第三次重试）T1 任务 880 三振，无候选产出，276,923/300,000：
  ① r1 analyst（claude-sonnet-5）首次调用空回复——思考 8192/上限 8192，completion 16384→落盘仅 6,465 字（0.39 字/token）；
  重试后 + 续写 893 字，写到 §5.2，无 TC 列表/附录 A，check-1 判 fail；
  ② r3 analyst completion 8192→落盘仅 **737 字（0.09 字/token）**，finish_reason=length，reasoning_details=有，
  稿断在 §4.1，无附录 A；同轮 reviewer（deepseek-v4-pro）completion 8193→落盘 **12,158 字（1.48 字/token）**，
  reasoning_details=无——同轮同上限，推理的有无是变量；
  ③ r2 续写调用本身失败——analyst 输出在 8192 处整齐截断后，续写“模型未返回有效文本（已用更大上限重试一次）”，
  **r2 无任何 analyst/reviewer 文件落盘**；v80 拼接修复连可拼接的文本都没有。
- 根因：8192 completion 上限计的是 completion 总量（推理 + 正文），驱动没有把推理预算与输出预算分开的旋钮：
  `call_model`（fused/switchboard_fused.py:1630）只接受 `(base_url, key, model, messages, max_tokens, role)`，
  全链路无 thinking/reasoning 参数；maf.py:498 `_reasoning_tokens_from` 只*记录*推理 token
  （中继回传 `usage.completion_tokens_details.reasoning_tokens`），不*设定*思考预算；
  模型自己决定思考量，上限就是思考上限。续写重试也不更大：`gateway.ask` 以 `max(max_tokens, 8192)` 重试，
  8192 调用重试仍是 8192，同条件再跑一次。**同类诊断早有但只活在代码注释里**：route-04 的 gateway.ask 注释
  （推理模型“把 1024-token 输出预算花在推理上，返回无可见内容——创意任务 9/9 失败”）与 run 39 的 V57 注释
  （analyst 首调用空回复，10,370 token，reasoning 8,192）——**53 条教训记录里没有这一条，run 97 派单前
  grep 空回复/8192/截断/思考 token 零命中**，知识没进 1号收到的记录。
- 修复：驱动先行（Muse 桥接，拟议 v81 槽），再派 run 98：(a) 调查三问——thinking-budget 参数中继是否透传
  （测试实例小额 live 探针验证，成本事先报数）；analyst 模型能否换成非推理模型（模型来自员工指派 dispatch.py:3515 /
  maf.py 默认 :393–401，是路由/配置决定，须单独裁定）；续写 robustness（dispatch 层对续写空回复再试一次更小的有界续写；
  修“更大上限”的误导文案）；(b) 候选验收：新测试用 run 97 真实文件回归（r2 空续写、r3 8192→737、reviewer 对照）；
  实例零 token 证明；**交付路径探针**（测试实例小 live MAF 写稿任务，证明完整文档能落盘）通过才算交付路径已证明，
  run 98 才能派。禁区：不碰 T8 洞、不抬预算、不开 E05、不改权限；过六锁。
- 守卫测试：`GUARDED` — 代码级守卫已进生产回归套件：v81 候选的测试（`test_v81_reasoning_fix.py`，19 个，md5 a09c6e3c；run 97 真实文件回归：r2 空续写、r3 8192→737、reviewer 对照 8193→12,158）随 v81 部署上线（2026-12-05 18:34），生产套件 471/471→488/488 均含该测试；探针 A 干净 run 已证明 reasoning 0、完整文档落盘，run 98/99 的 T1 文档均完整落盘、无推理抢占复发——精确复发已被拦住。本记录的知识补位部分不变。
  missing_test（本次新增前）：无——驱动无推理预算参数可测，教训记录无对应条目。
- 来源：run 97 dispatch_steps + 工作目录原文（`/root/one-os/deploys/101/`，柒亲手 live 核实）；`dispatch.py:3662`
  `_maf_max_tokens`；`fused/switchboard_fused.py:1630` `call_model`；`maf.py:498` `_reasoning_tokens_from`；
  `src/gateway.py` `gateway.ask` 重试；route-04 gateway.ask 注释；run 39 V57 注释。
- sync_rows：—（首批 29 行里**没有**；本次新增，见 §4）。

**L-55 — 引用正则缺 `、`：analyst 用顿号并列的 ref/ 路径被粘成不存在的路径判编造**

- 症状：run 94（2026-12-05 12:09–12:22，T1 门禁修复第一次重试）r2 首次出现 + run 98（2026-12-05 19:00–19:11，第四次重试）r2/r3 复发：run 98 r2 引用检查把 5 条真实存在的 ref/ 路径判为编造——实为 2 条粘合串（3 条路径粘合于文档第 11/212 行 + 2 条路径粘合于第 160 行）；r3 再败（第 16 行 5 条粘合 + 第 156 行 3 条粘合）；两轮复核员均称文档完整、可作 T2 输入。run 98 三轮成本 65,305 + 65,708 + 64,901 = 195,914；五次尝试累计 1,183,190，零候选。
- 根因：`_t1_citation_check`（dispatch.py:4351，v81 的 `_REF_PATH_RE` :4332）是确定性代码（V53），停用字符集有 `， 。 ； ：` 但无中文枚举顿号 `、`；analyst 用顿号并列写 ref/ 路径时，正则把 `ref/A、ref/B、ref/C` 抽成一条不存在的路径；报错行用 `、` join fabrication 列表，单条粘合路径在报错里伪装成多条编造路径。指令要求“每条 ref/ 路径独占一行”——analyst 四次独立违反（run 94 r2、探针 A 第 2 次 run、run 98 r2、run 98 r3），且 run 98 r2 文档第 190 行自称遵循、实际 4 处并列——自避声明不可信。**54 条教训记录里没有这一条**：run 94 死因首次出现时（12:47 柒已用真实正则复现），教训记录只补到 L-53；run 98 派单前 grep 引用/citation/`_REF_PATH` 零命中引用正则 bug 的记录——知识没进 1号收到的记录。另有结构性陷阱：驳回反馈把粘合串逐字喂给下一轮，analyst 复制反驳即重新触发；门禁在审判修复自己的文档。
- 修复：驱动先行（Muse 桥接，拟议 v82 槽，第三次例外）：(a) `_REF_PATH_RE` 停用字符集加 `、` + 审计同类中文标点；(b) 报错行改分行列出；(c) 回归测试用真实引用句（run 94 r2、run 98 r2/r3）；再派 run 99 重做 T1 修复剩余三项。禁区：不碰 T8 洞、不抬预算、不开 E05、不改权限；过六锁。**绕行办法退役**：不得再以“指令要求模型避开 bug”作为交付路径的证明（新铁律，见计划“Run 98 后的重新排期”决定 5）。
- 守卫测试：`GUARDED` — 代码级守卫已进生产回归套件：v82 候选的测试（`test_v82_citation_regex.py`，17 个，md5 cb9e8e9a；真实 r2/r3 引用句回归：run 94 r2、run 98 r2/r3）随 v82 部署上线（2026-12-05 19:48），生产套件 488/488 含该测试；live 证明：run 99 r2 文档含 46 个 `、`，无一触发引用检查——精确复发已被拦住。本记录的知识补位部分不变。missing_test（本次新增前）：无——教训记录无对应条目，驱动无 `、` 回归测试。
- 来源：run 94 dispatch_steps + 工作目录原文（柒亲手 live 核实，2026-12-05 12:47，`/tmp/repro_t1_regex.py`）；run 98 dispatch_steps + 工作目录原文（柒亲手 live 核实；观察员报告 `handover/obs-run98/LIVE-PAGE-PROOF-RUN98-20261205.md` §3–§7，复现脚本 `/tmp/repro_t1_run98.py`）；生产 v81 dispatch.py:4332 `_REF_PATH_RE`、:4351 `_t1_citation_check`、:5926 报错行。
- sync_rows：—（首批 29 行里**没有**；本次新增，见 §4）。

**L-56 — 引用检查斜杠简写：analyst 用 `ref/A.txt/B` 指两份文件，正则把它判成一条不存在的路径**

- 症状：run 99（2026-12-05 20:08–21:03 左右，T1 门禁修复第五次重试）T1 任务 898 三振，无候选产出，81,256/300,000：r2 引用检查失败——编造路径实为 1 条斜杠简写串（文档第 9 行一条复合路径写法，指 platform-snapshot.txt 与 platform-snapshot.json 两份文件，两文件在 task-898/ref/ 里真实存在；原文见证据文件 RUN99-T1-R2-ANALYST.txt 第 9 行，不在此抄录）；文档实质完整（13,691 字、有附录 A、40 处 TC 标记，TC 一律 `["..."]` 列表；复核员诊断摘录显示逐项回应了 run 94→run 98 五轮驳回）。**v82 的顿号修复是有效的**：文档含 46 个 `、`，无一触发检查；报错消息已是 v82 新分行格式。
- 根因：`_t1_citation_check`（dispatch.py:4351，v82 的 `_REF_PATH_RE` :4332）只把 `、` 加入了停用字符集；analyst 换了一种紧凑写法——用斜杠简写 `ref/<词干>.<ext1>/<ext2>` 指两份同词干文件，正则把它抽成一条不存在的路径（复合路径写法，原文见 run 99 r2 文档第 9 行）。v82 修复的标点审计只枚举了两份 run-98 文档里已出现的粘合符（“唯一的粘合符是 `、`”），没见过斜杠写法。**55 条教训记录里没有这一条**：grep 斜杠/简写零命中——知识没进 1号收到的记录。结构性陷阱与 L-55 相同：门禁在审判修复自己的文档；逐个记号打补丁是打地鼠。
- 修复：驱动先行（Muse 桥接，拟议 v83 槽，第四次例外）：存在性校验时处理“同词干简写”——该复合路径写法展开为两条分别验存在；须区分合法嵌套路径 `ref/dir/file.txt`（一段是一份文件）与简写（扩展名后直接跟 `/` + 裸扩展名）；回归测试用真实 run-99 r2 第 9 行；负向测试（真正不存在的路径仍判编造；合法嵌套路径仍解析为一条）；审计 analyst 在 run-99 r2 及既往文档里用过的其他紧凑写法，修复处理这一类，不是一次加一个字符。禁区：不碰 T8 洞、不抬预算、不开 E05、不改权限；过六锁。再派 run 100 重做 T1 修复剩余三项。
- 守卫测试：`GUARDED` — 代码级守卫已进生产回归套件：v83 候选的测试（`test_v83_timeout_citation.py`，24 个，md5 7a089356；真实 run-99 r2 第 9 行回归 + 负向测试）随 v83 部署上线（2026-12-05 晚，部署报告落盘 22:30 CST），生产套件 512/512 含该测试；live 证明：run 100 的模型在证据引用上已不再用斜杠简写（两份快照一律分开写完整路径）——精确复发（证据引用用斜杠简写）已被拦住；提及变体见 L-58，不属本条。missing_test（本次新增前）：无——教训记录无对应条目，驱动无斜杠简写回归测试。
- 来源：run 99 dispatch_steps + 工作目录原文（`/root/one-os/deploys/103/`，柒亲手 live 核实）；生产 v82 dispatch.py:4332 `_REF_PATH_RE`、:4351 `_t1_citation_check`、:4367 `_t1_fabricated_lines`。
- sync_rows：—（首批 29 行里**没有**；本次新增，见 §4）。

**L-57 — MAF 编排超时无重试：APITimeoutError 直接判轮次失败，两轮 0 token 白白丢掉**

- 症状：run 99（2026-12-05 20:08–21:03 左右）T1 任务 898 三振：r1 与 r3 均死于 MAF 编排失败——`OpenAIChatCompletionClient service failed to complete the prompt: Request timed out`（APITimeoutError），“未自动重试”，各 0 token，无文件落盘；三轮里只有 r2 做了实事（81,256）。两轮超时占三轮的 2/3，run 的有效尝试只剩一轮。
- 根因：驱动对 MAF 编排超时没有重试路径。v81 的 gateway 重试上限（`_gateway_retry_caps` = `max(max_tokens*2, 8192)`）覆盖的是空回复，不覆盖超时；`maf_execute` 收到 APITimeoutError 即把轮次判失败。预算账本里早有 API 超时（6 笔 uncertain 预留），但那是 Codex 路径的结算不确定性；T1 轮次因超时直接判失败、无重试，是第一次。**55 条教训记录里没有这一条**：grep APITimeoutError/MAF 编排零命中；“超时”仅出现在 L-25（6 笔 uncertain 预留的结算不确定性），与“轮次因超时判失败、无重试”不是同一条——知识没进 1号收到的记录。
- 修复：与斜杠简写同批桥接，同一个 v83 候选（两项小修复，一次部署）：`maf_execute` 内对 MAF 编排超时（APITimeoutError）做一次有界重试（同一 v81 续写重试的形状：至多一次、失败文案写明“已重试 1 次”）；测试用 mock 模拟“首次超时、重试成功”与“两次超时则干净失败”。禁区：不碰 T8 洞、不抬预算、不开 E05、不改权限；过六锁。注：例外适用范围的一次延伸（前三次例外都是“1号过不了门禁”；超时重试 1号理论上能过 T1）——如柒不同意，可把超时重试拆出，留待 run 100 由 1号做（#18 第 4 项），但 run 100 须接受无重试上场的超时风险。
- 守卫测试：`GUARDED` — 代码级守卫已进生产回归套件：v83 候选的测试（`test_v83_timeout_citation.py`，24 个，md5 7a089356；mock：首次超时重试成功 / 两次超时干净失败）随 v83 部署上线（2026-12-05 晚，部署报告落盘 22:30 CST），生产套件 512/512 含该测试。live 证明待补：run 100 全程无超时，重试一次未行使——按本载荷定义（named test 在生产回归套件即 GUARDED）仍记 GUARDED，但 live 未证。missing_test（本次新增前）：无——教训记录无对应条目，驱动无 MAF 超时重试测试。
- 来源：run 99 dispatch_steps（r1/r3，柒亲手 live 核实）；生产 v82 dispatch.py `maf_execute`（:5570）+ gateway `_gateway_retry_caps`（v81:105）。
- sync_rows：—（首批 29 行里**没有**；本次新增，见 §4）。

**L-58 — 引用门提及触发 + redo 回灌自指循环：模型已改对证据引用，门禁拦的是回应驳回时提到的禁串文字**

- 症状：run 100（2026-12-05 22:36–22:54 CST，T1 门禁修复第六次重试）T1 任务 907 三振，无候选产出，212,994/300,000：r1 格式门失败（TC 散文式仅 2 条计分、无附录 A 记录——真短板）；r2/r3 引用门失败，但拦住的不是证据引用——模型已把两份快照分开写完整路径（r2 各 3 次、r3 各 5/4 次，md5 全对），门禁命中的是模型在回应驳回意见时提到该复合路径写法的文字：r2 仅 1 处（第 25 行“引用自查”段，明确说该串出现在本轮提示词的缺失标注行里、是系统提示词自身的异常措辞、本文档始终分别引用）；r3 共 3 处（第 16 行“驳回意见——已删除”、第 141 行表格“不存在，禁止引用”、第 165 行自查说明），全部明确标注不存在、禁止引用。r1 第 125 行同样有 1 处提及，但格式门先报、未走到引用门。v83 的复合路径诊断在 r2/r3 报错里正确触发（列出两份真实文件），但解不了这个循环；v83 超时重试本轮未行使（无超时）。复核员三轮全部漏检（只复述 analyst 自查，未 grep）。
- 根因：两处配合成自指循环。(a) 门禁上下文盲区：引用检查是纯字面正则（`_REF_PATH_RE` 逐字节未动），全文任何位置出现该复合路径写法即判编造，不分“作为证据引用”还是“提到并否认”。(b) redo 回灌：redo 提示词把上一轮门禁报错原文（含该复合路径写法）逐字回灌给模型；模型按指令“逐项回应驳回意见”时自然要写出被驳回的写法以说明已删除——一写即再触发。r2 1 处 → r3 3 处：越认真回应，命中越多。循环源头在我方：该复合路径写法最初是我方指令里引用的 run 99 证据（run 100 指令 §1 背景 + §6 禁令例文，DB 指令含该串 2 处，柒已核实）→ r1 文档第 125 行提到它 → 驱动把该串作为缺失声明写进 r2 的提示词 → r2 引用该标注行来解释 → 引用门判失败 → r3 的提示词拿到 r2 驳回原文 → r3 引用 3 次解释“已删除” → 再判失败。另：本教训记录的 L-56 在 run 100 派单时同样逐字引用了该串（症状/根因/修复三处），是指导类文件的又一载体——教训记录进 ref/ 即进模型上下文，指导类文件不得含触发串原文（本轮已洗白 L-56，见下）。
- 修复：驱动先行（Muse 桥接，拟议 v84 槽，第五次例外）：(a) 门禁提及免责——引用检查只判证据引用位置，提及/解释/驳回回应位置豁免；豁免规则须有可测定义（同行含否认词且无证据断言词时豁免，见计划“Run 100 后的重新排期”决定 2）；对照测试用真实文件：run 100 r2 第 25 行、r3 第 16/141/165 行、r1 第 125 行须放行，run 99 r2 第 9 行（真正证据引用）须拦住；并核实检查对象（txt 还是 json）与求值顺序。(b) redo 回灌脱敏——redo 提示词不得把禁串原文还给模型，改述为“上一轮因引用了一条不存在的复合路径被驳回”并只列两份真实文件；redo 文本 grep 该串须为 0。(c) 指令卫生——指令本身不再逐字引用禁串，改用描述 + 文件:行号指针；下一轮指令须明令“正文任何位置不得写出该复合路径字符串本身，包括复述驳回意见时”。(d) 复核员须贴真实 grep 输出（并入门禁修复候选，单独验收项）。禁区：不碰 T8 洞、不抬预算、不开 E05、不改权限；过六锁。再派 run 101 重做 T1 修复剩余三项。**只改指令文字禁令不够**：run 100 的指令已有引用禁令 + 引用自查要求，模型在证据引用上已遵守，仍因提及被拦。
- 守卫测试：`PARTIAL` — 本记录是知识补位（此前 57 条里没有）；代码级守卫由 v84 候选的测试提供（提及放行 / 真实引用拦住两组对照 + redo 脱敏 grep）；missing_test（本次新增前）：无——教训记录无对应条目，驱动无提及免责测试。
- 来源：run 100 dispatch_steps 1311–1313 + 工作目录原文（观察员报告 `handover/obs-run100/OBS-RUN100-20261205.md`，aeb4da1e；柒亲手 live 核实，2026-12-05 23:0x：DB 指令 2 处、r1:125 / r2:25 / r3:16,141,165 提及行、step 1312/1313 诊断触发）；生产 v83 dispatch.py `_REF_PATH_RE`（逐字节未动）+ redo 回灌（:3370 一带）+ 缺失声明逐字保留（:2053–2055）+ `_CODEX_REF_SECTION_SPLIT_RE`（:2041）。
- sync_rows：—（首批 29 行里**没有**；本次新增，见 §4）。
- 本条卫生注：本条不写出该复合路径字符串原文（原文见 run 99 r2 文档第 9 行证据文件）；教训记录是指导类文件，派单前 grep 须为 0。

**L-59 — 结构循环依赖：修门禁的任务必须先过坏门禁，门禁是唯一的交付路且只查输出不查输入**

- 症状：100 轮派单无一完整走完；run 94–100 七次 T1 修复共烧 1,477,440，零候选产出；门禁以 9 种机制拦住有效工作（run 100 的提及触发是第 9 次）。每次修好一个 bug（v80 拼接、v81 推理抢占、v82 引用正则、v83 斜杠诊断 + 超时重试），下一轮死在新机制上。老板 23:43 令：v84 修完后不许按老方式直接派 101 轮完整测试——这是架构循环依赖，不是加提示词或修某个禁串能解决的。
- 根因：五条链（结构重设计文档 §1，全是 dispatch.py live v83 实测）：(1) T1 文档唯一的交付路就是故障的门禁（主路与兜底重跑同一套门）；(2) 门禁上下文盲（引用检查全文抽取不分证据与提及；内容在场 (b)(d) 原文触发）；(3) 驱动三处把禁串写进提示词（指令原文 :7435、缺失声明 :4585、redo 反馈 :7668/:7799）；(4) 失败即整轮整项目作废（3 振 :79、基础任务 :7381、每次新项目 :454）；(5) 修门禁的路也要过门禁。根是不对称：门禁只查输出、不查输入；驱动自己注入禁串、再判模型输出里有禁串。
- 修复：结构重设计（2026-12-05，STRUCTURAL-REDESIGN-20261205.md）+ 老板 23:56 新优先级：(1) 先合并已完成的候选代码（并集 v79 基底已过时 + v84 刚交付 c537ca49），冲突核对、不直接拼；(2) T8 先有效控制（1号可研究修复方案，漏洞仍能影响生产时不开放自主发布）；(3) 必要测试后优先部署维修路径 + 续跑，不等 T1 完整通过；(4) 验证 E01–E08 实际能力，现有授权内逐步启用；(5) 全部门禁误判 + 失败样本进测试库；(6) 续跑上线后优先恢复历史失败任务；(7) 九步分级交 1号在维修能力正常后研究优化（本设计只写交接要点）；(8) 能由 1号做的工作逐步交 1号。维修路径本身：repair_mode + grade 两列，维修模式下 T1 三道模型门改为确定性审计，裁决靠部门评审 + 回归门禁 + 独立验收；六锁一处不少。续跑 run 100（不新建 run 101）。禁区：不碰 T8、不抬预算、不开 E05、不改权限；过六锁。
- 守卫测试：`PARTIAL` — 本记录是知识补位；代码级守卫由合并候选的测试提供（§5 语料 A–H 全组对照：引用提及放行/真编造拦住、格式短板败/合格过、redo 与缺失声明零禁串、续跑状态机）；missing_test（本次新增前）：无——教训记录无结构循环依赖条目，驱动无维修路径/分级测试。
- 来源：生产 v83 dispatch.py/workflow.py（结构重设计协调员 live 实测行号）+ run 94–100 观察员报告 + 23:29 重排决定；老板 23:43 结构重设计指令。
- sync_rows：—（首批 29 行里没有；本次新增，见 §4）。
- 本条卫生注：本条不写出该复合路径字符串原文（原文见 run 99 r2 文档第 9 行证据文件）；教训记录是指导类文件，派单前 grep 须为 0。

**L-60 — 超时预留计入预算：MAF 超时重试留下的 metered-0 预留被预算门计入已用，续跑在审核前停下**

- 症状：run 100 续跑（2026-12-06 02:03–02:31 CST，steps 1315–1322）T1 任务 907：续跑第一次执行三次 MAF 超时（18:03/18:08/18:13 UTC，初次 + v83 的 2 次重试），各预留 116,416，合计 349,248，metered 均为 0；续跑实际步骤只花 170,665（执行 81,882 + dept 9,071 + quality 8,768 + 重做 70,944）；但审核循环预算门计数为 519,913（= 170,665 + 349,248）≥ 500,000 上限，在 r2 文档提交后的审核前停下（step 1322 原文“已用 519913 / 上限 500000”），终态 stopped_budget；run 行只记 383,659（原 212,994 + 170,665，不含预留）。r1 的 quality 失败是真短板（缺 TC3-2a/2b、门禁求值顺序未核实、TC 数自查有误：称 11 条、实 9 条）；r2 重做 70,944 已提交，审核没来得及跑。T1 修复总花费（生产表）1,997,353；生产剩余 3,286,430；pending 15 笔 823,151。
- 根因：三处配合。(a) 每次超时重试是全新预留：`_maf_execute_with_timeout_retry`（live v85 dispatch.py :6020，`_MAF_TIMEOUT_RETRIES = 2` :5990）每次重试调全新 maf_execute（全新预留、全新 relay 调用）；上限预留 `allowed = max_tokens × (len(specs)+1)`（maf.py :1342–1345），sequential 单调用 32,768（:3946），单笔预留 116,416；三次超时即三笔 349,248。(b) 超时结算一律 uncertain：maf.py 失败路径——真实调用失败 → uncertain，整笔保留 + pending，稍后对账，永不盲目退款；仅 4xx 证明无生成时才 none（`_classify_error` :491）；V39 口径：不得从缺失用量推断无成本。(c) 预算门按文件 used 计：`_settled_run_spent`（:7244）`settled = 文件 used − baseline`，取 max(驱动计数, settled)；文件 used 在预留时即已加上全额、结算前不扣回——门禁计入的 519,913 含三笔未结算预留。docstring 明言保守计数是设计意图（R-2），不是 bug。另：对账函数 `budget_reconcile`（fused/room4_enforce.py :474）存在但无任何调用方（src/*.py 与 fused/*.py 里除定义外零调用）——现无端点、无驱动路径、无 CLI，对账只能由人在服务器上亲手执行；三笔新预留 key 各不相同（每次重试是新 run_id），同 key 拦截不影响下次续跑的新调用。
- 修复：路线（总协调员第十轮，2026-12-06，见计划“Run 100 续跑后的重新排期”决定 1）：(a) 对账先行——凭中转侧用量证据对 5 笔超时预留（本次 3 笔 349,248 + run 99 两笔 233,183，共 582,431）调 `budget_reconcile`：有真实用量 → known 按实结算；证实零生成 → none 全额退回；证据拿不到时核销与否由用户决定，不得自行按 none 结算，不得手改预算文件。(b) 门禁口径不改——核心安全门改动，须用户授权；排除未结算预留会让上限变事后（预留事后若结算为 known 有真实用量，门已放行）。(c) 兜底——对账无法先行完成时，柒批准上限 500,000 → 600,000（建议数，覆盖最坏 555,752 + 8% 余量）后再续跑；对账完成则 500,000 已够（最坏 206,504）。(d) 降超时只调查（根因未定性；不得为降超时改 max_tokens——V81 提 sequential 至 32,768 正是为治截断）。禁区：不碰 T8、不抬预算（协调员只给建议）、不开 E05、不改权限；过六锁。下次续跑指令写死三项（TC3-2a 取 r3 分析员原文、TC3-2b 取 r3 复核员完整版、门禁求值顺序 live v85 :6388–:6420、TC 数量自查）；r2 的 70,944 文档只作证据、不作基线。
- 守卫测试：`PARTIAL` — 本记录是知识补位（此前 59 条里没有）；代码级守卫待候选的测试（对账路径回归：uncertain 预留凭证据结算 known/none + 门禁计数含未结算预留的回归）；missing_test（本次新增前）：无——教训记录无对应条目，驱动无超时预留计数回归测试。
- 来源：run 100 续跑 dispatch_steps 1315–1322 + 预算文件（pending 15 笔，live 核实）+ 观察员报告 `handover/obs-run100-resume/OBS-RUN100-RESUME-20261206.md`（柒按 live 数据补写）；生产 v85 dispatch.py `_settled_run_spent`（:7244）+ `_review_loop`（:7402）+ `_MAF_TIMEOUT_RETRIES`（:5990）+ `_maf_execute_with_timeout_retry`（:6020）+ maf.py 预留/结算（:1342–1345、:1436–1437）+ fused/room4_enforce.py `budget_reserve`（:332）/`budget_settle`（:382）/`budget_reconcile`（:474）/`classify_call_error`（:491）。
- sync_rows：—（首批 29 行里没有；本次新增，见 §4）。

**L-61 — 第 10 种机制复发：第二次续跑四次 MAF 超时，468,821 预留再把预算门顶过上限**

- 症状：run 100 第二次续跑（2026-12-06 04:22:41–04:49:12 CST，steps 1323–1327）T1 任务 907：MAF sequential 五次调用四次超时（20:22/20:27/20:32/20:37 UTC，每次恰 5:00，APITimeoutError），新预留 4 笔 468,821（117,198×3 + 117,227，uncertain、metered 0）；第五次成功产出 T1 文档 77,386，但未过 check-1(d)；预算门计数 546,207 ≥ 500,000 停下（step 1327 原文“已用 546207 / 上限 500000”），终态 stopped_budget；run 行只记 461,045（383,659 保留 + 77,386，不含预留）。预算文件实际移动 **546,207**（18,713,570 → 19,259,777）——观察员报告写的 429,009 是错的（基线取在了第一笔预留落定之后，柒已纠正）；另有一笔 **29 的未解释差异**（第三笔超时 used 增量观测 117,227 vs 预留金额 117,198），只记录、不推断。**600,000 批准已失效**（“再遇三次超时并 stopped_budget 即停下查中转侧”的条件已触发——本次四次超时）；上限仍为 500,000（硬上限 MAX_BUDGET_TOKENS :78 未改）。超时 uncertain 预留现 15 笔合计 1,210,460；9 笔超时预留（run 99 两笔 + 两次续跑 3+4 笔）合计 1,051,252 全部悬空。T1 修复总花费（生产表）2,543,560；生产剩余 2,740,223；pending 19 笔 1,291,972。
- 根因：与 L-60 相同的三处配合，本轮新增两点精确化。(a) 第四笔超时来自任务 907 第 2 次尝试的 MAF 块——步骤 1325 失败后 2 秒（20:37:44）驱动即发起第 4 次调用；每次超时重试仍是全新预留（`_maf_execute_with_timeout_retry`，live v85 dispatch.py :6020，`_MAF_TIMEOUT_RETRIES = 2` :5990），单笔预留 117,198/117,227（`allowed = max_tokens × (len(specs)+1)`，maf.py :1342–1345；sequential 单调用 32,768，:3946）。(b) 预算门计数的精确位置本轮已 live 核实：`_settled_run_spent`（:7244–7283）`_own = settled − _other`，其中 `_other` 只减**其他 run**的 DB used_tokens 增量，**不减本 run 自身的未结算预留**——本 run 的超时预留（已进预算文件 used、未进 run 行 used_tokens）全额计入 `_own`；docstring 明言保守计数是设计意图（R-2），不是 bug。(c) 超时结算一律 uncertain（maf.py 失败路径；仅 4xx 证明无生成时才 none；V39：不得从缺失用量推断无成本）；对账函数 `budget_reconcile`（fused/room4_enforce.py :474）存在但无任何调用方（本轮 live grep src/ + fused/ 复核）。另：pending 行**没有 run 归属字段**（本轮 live 核实：字段只有 amount/created/evidence/id/key/model/role/state；key 是 MAF run_id，不是 dispatch run_id）——口径修复若要扣除本 run 自身预留，须先解决 key→run 映射。
- 修复：路线（总协调员第十一轮，2026-12-06，见计划“Run 100 第二次续跑后的重新排期”决定 1–3、6）：(a) 口径候选——改 `_settled_run_spent`，在 `_own` 中扣除本 run 自身未结算的 uncertain 预留；触及核心安全门，须用户授权另立项，不得默认可做；待候选解决 key→run 归属；验证须含事后结算 `known` 时的追偿/拦住配套，不得只修一半。(b) 对账证据链先行——给 `budget_reconcile` 加调用入口（端点或 CLI）+ maf.py 计量层记录 X-Request-ID（OhMyGPT 每响应带该头，可凭 ID 向客服查单笔；驱动 calls.jsonl 未记该字段）。(c) 超时重试只做探针定性，不先改（重试 2 次已用尽仍全超时；不得为降超时改 max_tokens）。查中转侧：OhMyGPT 控制台 Usage 页（API Reference 无用量查询 API）；查 9 笔 1,051,252，凭时间+模型+key 人工比对；查不到时 9 笔继续 pending，核销由用户决定。禁区：不碰 T8、不抬预算（协调员只给建议）、不开 E05、不改权限；过六锁。下次续跑前置条件（决定 6）：驱动修复证明 + 对账/探针定性 + 指令改写（附录 A 格式写死、TC3-2a/2b 阻塞须桥接先解决注入截断）+ T2 开工前再确认门禁顺序与 TC 总数；**在前置条件未满足前，任何续跑都是裸重派**。
- 守卫测试：`PARTIAL` — 本记录是知识补位（L-60 已记机制本身，本条记复发 + 精确位置 + 观察员基线错误）；代码级守卫待驱动修复候选的测试（门禁计数回归：uncertain 预留场景 + 事后结算追偿；对账路径回归：uncertain 预留凭证据结算 known/none；X-Request-ID 记录测试）；missing_test（本次新增前）：无——此前 60 条里无复发记录，驱动无超时预留计数回归测试（与 L-60 同款缺口，本轮复发证明缺口仍在）。
- 来源：run 100 第二次续跑 dispatch_steps 1323–1327 + 预算文件（pending 19 笔，live 核实：used 19,259,777，uncertain 15 笔 1,210,460）+ 观察员报告 `handover/obs-run100-resume2/OBS-RUN100-RESUME2-20261206.md`（184 行；§二.3 的 429,009 基线错误由柒纠正）；生产 v85 dispatch.py `_settled_run_spent`（:7244）+ `_review_loop`（:7402）+ `_MAF_TIMEOUT_RETRIES`（:5990）+ `_maf_execute_with_timeout_retry`（:6020）+ maf.py 预留/结算/超时阈值（:1342–1345、:1436–1437、:310/:992 `timeout=300.0`）+ fused/room4_enforce.py `budget_reserve`（:332）/`budget_settle`（:382）/`budget_reconcile`（:474）/`classify_call_error`（:491）。
- sync_rows：—（首批 29 行里没有；本次新增，见 §4）。

**L-62 — MAF sequential 复核员“续写而非复核”：复核员稿全文复述分析师文档，无诊断结论、无 verdict**

- 症状：run 100 第二次续跑的复核员稿（8,532 字符，md5 6f8a5c74，`/root/one-os/deploys/104/task-907/task-907-maf-sequential-reviewer.txt`）**不是一份复核**：全文以“（续前 §3）”开头，复述分析师文档的 §3–§10（含五项实现计划、§6 门禁顺序、§10 T2 前置清单与结语），不含 §0–§2；全文 grep“诊断”0 次、“复核结论”0 次、“总体结论”0 次、“判定”仅 2 次（均在引用的正文措辞内），无独立的通过/不通过 verdict；且复述的 §3 与分析师稿 §3 有措辞出入（例：TC1-1 在分析师稿为“提交内容与此前通过版本逐字节相同”，在复核员稿为“提交内容与数据库中'上一轮已通过版本'逐字节完全相同”）——复核员复述的不是分析师稿的原文。但步骤 1326 的 detail 仍把复核员稿内容引为“同轮复核员诊断摘录”。权威裁决是驱动的 T1 门禁（内容门 (d) 驳回），不是这份复核员稿。本次 MAF 内部复核未起实质作用。run 99、run 100 的复核员三轮全部漏检（登记册已记“连续六轮”），本次是第七轮漏检的又一证据。
- 根因：SequentialBuilder + `ensure_trailing_user_turn=True`（maf.py :1170–1185）：SDK 在 assistant 终止的链后追加合成 user continuation（`"please continue."`），metering middleware 在 client 层再做一道；reviewer instructions（maf.py :390–398）虽写“你是复核员：检查分析是否完整、是否有编造，指出问题并给出修正结论”，但 reviewer 实际收到的是 analyst 全文 + `"please continue."`——模型按“继续”行事，以“（续前 §3）”续写。复核员稿复述的不是原文，说明 reviewer 并非逐字比对 analyst 稿，而是按 continuation 自由续写。
- 修复：立项排查，优先级第 2 位（总协调员第十一轮，2026-12-06，见计划“Run 100 第二次续跑后的重新排期”决定 4；仅次于第 10 种机制驱动修复）：(a) 实例复现 sequential reviewer 续写行为（零 token 探针：用 `_clients` 测试替身复现 continuation 追加）；(b) 修复方向候选：给 reviewer 单独发新调用（不共享 analyst 对话链，analyst 稿作 user 消息附件）或改 continuation 文本为明确复核指令；(c) 驱动引用的“复核员诊断摘录”须改为只引 reviewer 明确 verdict 的文本，无 verdict 时写“复核员未给结论”。注意：(b) 的“单独发新调用”会改变 MAF sequential 的调用形态与预留计算（`allowed = max_tokens × (len(specs)+1)` 的假设），候选须一并核算预算影响。
- 守卫测试：`RECORD-ONLY` — 只有记录、无耐久记忆；复核员行为无测试，排查未立项；missing_test：sequential reviewer 须给明确 verdict 的回归测试 + continuation 不触发续写的测试。
- 来源：观察员报告 `handover/obs-run100-resume2/OBS-RUN100-RESUME2-20261206.md` §六 + 步骤 1326 detail + 复核员稿（8,532 字符，grep 核实）+ 生产 v85 maf.py reviewer instructions（:390–398）+ SequentialBuilder（:1170–1185）。
- sync_rows：—（首批 29 行里没有；本次新增，见 §4）。

**L-63 — check-1(d) 附录 A 机械失败：文档有 20 行引用核对表，却无合格的附录 A 记录**

- 症状：run 100 第二次续跑的新 T1 文档（11,565 字符，md5 0e210596）§5 有一张 20 行的“引用存在性核对”表（表头：引用 / 在 ref/ 材料清单中出现 / 本轮是否读到内容），但门禁要求附录 A 表头含核对结果/核对人/日期列——该表不符合，且未被标注为附录 A，故 `_t1_appendix_records` 计 0 条，check-1(d) 驳回（步骤 1326）；正文 9 处提及“附录 A”触发了 (d) 的数量要求。门禁求值顺序（TC 表门 → 内容门 → 引用门，只报首个失败）在此得到侧面印证：本次首个失败就是内容门 (d)；TC 表门已过（15 条 TC 列表格式合格——观察员逐个清点 §3 的 5 个 `["..."]` 列表 4+4+2+3+2=15，与宣称一致），引用门未及跑。
- 根因：(d) 的“提及即要求”是 V49 原设计（`_t1_content_presence`，dispatch.py :4330–:4372，docstring 明言“promised when the doc names Appendix A”）；`_t1_appendix_records`（:4226）只认两种形式：(a) 含 appendix/self-proof 标题后的 Markdown 表格（带分隔行，≥3 非空单元格数据行）；(b) 表头含核对结果/核对人/日期列的表（≥3 数据行）。v84 提及免责（:4624 `_t1_mention_line_exempt`、:4668–4686 `_t1_citation_check` 内 V84 逻辑）只改了**引用门**：编造路径在“每一行提及都是否认行”时豁免——未动内容门 (d)。文档死于第 2 项要修的机制本身——正文提及“附录 A”触发 (d) 的数量要求，却没有提供合格的附录 A 记录；这是 (b)(d)“奖励沉默、惩罚提及”旧逻辑在 v85 下的又一次演示。
- 修复：只定性、不改门禁口径（总协调员第十一轮，2026-12-06，见计划“Run 100 第二次续跑后的重新排期”决定 5；第十轮 (b) 仍有效——核心安全门改动须用户授权）。下次续跑指令须写死附录 A 格式（表头须含核对结果/核对人/日期列，≥3 数据行，标注为附录 A；§5 引用核对表若保留须另改表头或明确不称附录）——不是改门禁，是教模型按门禁要求的格式写。
- 守卫测试：`RECORD-ONLY` — 只有记录、无耐久记忆；(d) 口径未改，代码级守卫待定；missing_test：附录 A 格式样本回归测试（§5 20 行表作反例：表头缺三列时计 0 条）。
- 来源：观察员报告 `handover/obs-run100-resume2/OBS-RUN100-RESUME2-20261206.md` §五 + 步骤 1326 detail + 生产 v85 dispatch.py `_t1_appendix_records`（:4226）+ `_t1_content_presence`（:4330–:4372）+ `_t1_mention_line_exempt`（:4624）+ `_t1_citation_check` 内 V84 逻辑（:4668–4686）。
- sync_rows：—（首批 29 行里没有；本次新增，见 §4）。

## 3. v71–v78 修复版本汇总（耐久记忆的构成）

| 版本 | 针对的失败（观察员报告） | 新测试 | 全量 | 备注 |
|---|---|---|---|---|
| v71 | L-03（run 83：shell/正则损坏编辑命令） | 21 个（md5 52a1f5d7） | 268/268 | 安全补丁路径 + oneos_patch.py 新文件 |
| v72 | L-04、L-05（run 84：上下文行幻觉） | 23 个（md5 afe7e3df） | 291/291 | 锚点协议 + 反馈 picker |
| v73 | L-07（run 85：每轮 pristine 抹除） | 14 个（md5 8b301272） | 305/305 | staging 保留 |
| v74 | L-05、L-06（run 86：锚点构造 + 反馈贴错行） | 13 个（md5 5e9c33c1） | 318/318 | 建议锚点 + 反馈 picker |
| v75 | L-08、L-09、L-10（run 87：重试丢 hunk、md5 门冲突、140 行回归） | 27 个（`test_v75_executor_fixes.py`，82542d7e） | 335/335（候选树）→ 362/362（随 v76 部署） | 完整候选随 v76 部署；已部署的 (a)+(b) 版 17 个测试文件已删 |
| v76 | L-11（run 88：裸 Add-File 被拒） | 17 个（`test_v76_executor_fixes.py`，68626499） | 362/362 | 决定性重演：基线 FAIL → 修复版 PATCH OK |
| v77 | L-01、L-26（run 89：零调用轮次；取消关孤儿任务） | 26 个（`test_v77_executor_fixes.py`，fb072d7b） | 388/388 | Fix 1–Fix 4；Fix 1 只覆盖零调用轮次 |
| v78 | L-02、L-13、L-14（run 91：一读即停、升级文本矛盾、部分落盘） | 12 个（`test_v78_executor_fixes.py`，e4d78ba2） | **400/400** | run 92 live：Fix 1 触发两次；Fix 2、Add-File 仍无 live 证据 |

**读法**：上表是“精确复发由什么拦住”的总账。v78 的 400 个测试就是当前耐久记忆的全部；
任何一条 `GUARDED` 记录都指向表里的一行。新形态复发（L-02 相对 L-01、L-15 相对 L-11）
不在表里——那正是 §5 查询要查的记录存在的原因。

## 4. 与首批 29 行 dry-run 表的对账（reconciliation）

首批表：`FIRST-SYNC-DRY-RUN.md`（28 CREATE + 1 UPDATE + 1 合并，0 行已写）。
对账结论：**29 行全部保留，无一行删除**；其中 24 行直接映射为教训记录（格式从“问题摘要”升级为
“症状 → 根因 → 修复 → 守卫测试”）；5 行的记录内容有补充；**新增 9 条教训记录**（对应新增同步行，
落盘时以 CREATE 建行，见下表）。

| 首批行 | 教训记录 | 对账结果 |
|---|---|---|
| S1 | L-30 | 保留；格式升级；守卫状态 PARTIAL（候选未部署） |
| S2 | L-31 | 保留；格式升级；补充 live 739 数（run 92 的 8 个） |
| S3 | L-19、L-20、L-21 | 保留；**一拆三**——S3 一个“禁令”行拆成三条教训（非确定性 / 形态窗口 / 指令冲突），各有自己的守卫测试缺口 |
| S4（+S25 并入） | L-36 | 保留；合并关系不变 |
| S5 | L-37 | 保留；格式升级 |
| S6 | L-38 | 保留；格式升级（UPDATE 行不变，只 append detail） |
| S7 | L-39 | 保留；格式升级 |
| S8 | L-40 | 保留；格式升级 |
| S9 | L-41 | 保留；格式升级 |
| S10 | L-42 | 保留；格式升级；本条是 Item 1 只读证明的直接先例 |
| S11 | L-33 | 保留；格式升级 |
| S12 | L-34 | 保留；格式升级 |
| S13 | L-35 | 保留；格式升级 |
| S14 | L-32（主）+ L-01（部分：熔断是零交付重派的系统性回应） | 保留；格式升级；守卫状态 PARTIAL（候选基于 v69，须重定基） |
| S15 | L-19 | 保留；与 S3 共用 L-19（同一教训，两个同步行指向它，不建两条记录） |
| S16 | L-26 | 保留；格式升级；补充 run 90 预留的完整因果（取消不释放） |
| S17 | L-24 | 保留；格式升级 |
| S18 | L-15、L-14 + L-02（部分：run 92 live 证明了 v78 Fix 1，两次触发） | 保留；**一拆二**——S18“run 92 失败事件”拆成 harness 缺陷（L-15）与部分落盘（L-14）；事件本身不再单独成记录 |
| S19 | L-22 | 保留；格式升级 |
| S20 | L-48 | 保留；格式升级 |
| S21 | L-49 | 保留；格式升级 |
| S22 | L-43 | 保留；格式升级 |
| S23 | L-45 | 保留；格式升级 |
| S24 | L-44 | 保留；格式升级；数字更新为 74 行（run 92 新增 id 74） |
| S26 | L-50 | 保留；格式升级 |
| S27 | L-29 | 保留；格式升级 |
| S28 | L-46 | 保留；格式升级 |
| S29 | L-47 | 保留；格式升级 |
| S30 | L-51 | 保留；格式升级 |

**新增的教训记录（首批 29 行里没有，定案载荷要求必须有）**：

| 教训记录 | 内容 | 落盘时新增的同步行 |
|---|---|---|
| L-03、L-04、L-05、L-06、L-07、L-08、L-09、L-11、L-12、L-13、L-16、L-17、L-18 | T2 执行器失败形态系列（run 83–92 每份报告的核心内容） | 13 行 CREATE（每条一条 pending_tasks 行 + 一条 iteration_records 行）；其中 L-12 与 L-01/L-02 同源但不同形态，单独成行 |
| L-10 | 140 行脱敏回归（run 87/88） | 1 行 CREATE |
| L-23 | 负退款（run 89 r1、run 92 r1-call1） | 1 行 CREATE |
| L-25 | 6 笔 uncertain 预留 | 1 行 CREATE |
| L-27 | 幻影停表 / E2BIG 泄漏（run 78） | 1 行 CREATE |
| L-28 | T8 擅提上限 | 1 行 CREATE |
| L-52 | 知识表 78 条未被读过（元教训） | 1 行 CREATE（标题须标明是元记录，不与具体缺陷混淆） |
| L-53 | 7 次撞单史 | 1 行 CREATE |

新增合计 **20 行 CREATE**（13 + 1 + 1 + 1 + 1 + 1 + 1 + 1）。落盘后首批同步总行数：
28 CREATE + 1 UPDATE（原表）+ 20 CREATE（新增）= **48 CREATE + 1 UPDATE**，另 S25 合并关系不变。
（S3 一拆三、S18 一拆二不增加同步行数——拆的是教训记录的粒度，同步行仍按原 S 行建，
detail 里写明它覆盖哪几条教训记录。）

## 5. “以前见过吗”查询设计（“seen this before?” query）

**地位**：硬性要求，第 10 项盲测的前提。查询必须在第 10 项之前就位；
没有它，盲测无法验证 1号是否查历史。本查询是 Item 2 的设计，第 1 项读工具是它的底座
（查询读什么，见 `ITEM1-COVERAGE-REQUIREMENTS.md`）。

### 5.1 查什么（查询对象）

- **主库**：本载荷的教训记录（`lesson-manifest-dryrun.json` 落盘后的正式版 + 对应的
  `pending_tasks` lesson 行 + `iteration_records` lesson 行）。
  记录字段：id、标题、症状、根因、修复、守卫测试、守卫状态、证据指针、关联同步行。
- **辅库（同一查询顺带覆盖）**：knowledge 表 78 条（版本摘要——查到时须标明“这是版本摘要，不是教训记录”，
  不得当作教训引用）；iteration_records 217 行（调查轨迹——查到同题调查时，须读它的结论与状态）。
- **不查**：第 10 项盲测选题（永不进同步账本，DESIGN §1.3 第 3 条）；聊天原文；预算内部明细。

### 5.2 什么时候查（触发点，两个强制点）

1. **调查开始前**：1号对一个新问题立项调查之前，必须先跑一次查询。没有查询记录的调查不被接受。
2. **重派 / 重跑之前**：对同一任务线再次派单、或对同一失败重跑之前，必须再查一次
   （与 L-32 零交付熔断的放行检查同一次动作：放行理由须写明“查过教训记录，命中/未命中”）。

### 5.3 怎么查（输入与匹配）

- **输入**：症状关键词（自由词 3–8 个）+ 失败签名（结构化四元组，任填其二即可）：
  `stage`（T1/T2/评审/派单/取消/预算）、`error_text`（程序报错原文或步骤 detail 原文）、
  `file:line`（如 `fused/room4_enforce.py:314`）、`run/task id`（如 run 92 / task 827）。
- **匹配**：先精确匹配失败签名（error_text 子串 / file:line / 同一 run/task 线），再关键词匹配
  症状与根因字段。返回按“签名命中 > 关键词命中”排序，列出每条命中的守卫状态。
- **返回**：命中记录全文（症状→根因→修复→守卫测试）+ 每条的守卫状态 + 未命中时的明确“未命中”
  （未命中本身也是一个结果，必须记录，不得留空）。

### 5.4 命中后调查怎么变（命中改变调查，不是只读一遍）

| 命中情形 | 调查必须做的改变 |
|---|---|
| 命中 `GUARDED` 记录 | 不得重新发明同一修复。调查须先解释“测试已在，为什么还复发”——是新形态（测试不认得）还是测试本身失效；结论须写进调查记录。修的方向是补测试缺口，不是重写已修的代码。 |
| 命中 `PARTIAL` 记录 | 调查须把缺口部分（`missing_test` 点名的那部分）当作本次修复的必备项：修代码的同时补上那个测试，否则不算修完。 |
| 命中 `RECORD-ONLY` 记录 | 调查须把“补守卫测试”列为修复的一部分（与 L-52 的 missing_test 同款要求）。只写记录、不补测试的修复，不算闭环。 |
| 命中“决定待定”记录（L-37/L-43/L-45/L-49/L-50/L-51 等） | 调查停止，升级裁决。不得重议已待定的决定，不得把“待定”当作“可自行决定”。 |
| 未命中 | 调查正常进行，但“未命中”结论须随调查记录一起落盘（查询词 + 失败签名 + 未命中），供事后复核：若事后发现其实命中过，说明查询词/签名填得不对，须修正查询输入、不是修正记录。 |

### 5.5 查询记录的落盘（盲测的检查点）

- 每次查询须留痕：查询词、失败签名、命中 id 列表（或“未命中”）、查询时间、调查 id。
  落痕位置：调查对应的 `iteration_records` 行（`sections_json` 的“问题”键内追加查询小节）
  + 同步报告。**第 10 项盲测的检查方式就是读这条落痕**：盲测问题调查开始前有没有查询、
  查了什么词、命中了什么——没有落痕 = 没有查。
- 查询本身是只读的（Item 1 读工具）；落痕走调查已有的写路径，不为查询新建写端点。

### 5.6 查询不到什么（诚实边界）

- 查询只能查到已记录的形态。新形态复发时查询会“未命中”或“命中但守卫状态不符”——
  这时仍须重新调查（见 §0 第 2 条）。查询降低重复劳动，不消灭重新调查。
- 查询不回答“这个问题该不该修”“预算够不够”——那是裁决与预算检查的事，不在查询范围内。

## 6. 覆盖缺口总表（哪些载荷项没有守卫测试）

63 条记录中：`GUARDED` 17 条，`PARTIAL` 9 条，`RECORD-ONLY` 37 条。

`PARTIAL`（一部分有测试，另一部分没有）完整清单：L-10（append 形式有测试，编造行尾本身无测试）、
L-14（警告文本有测试，内容缺口检测无测试）、L-26（任务关闭有测试，预留释放无测试）、
L-30（续跑候选测试 23/23，但候选未部署）、L-32（熔断候选测试 17/17，但候选基于 v69、须重定基）、
L-58（知识已补位，代码级守卫待 v84 候选的测试）。L-59（结构循环依赖，代码级守卫待合并候选的测试）。L-60（超时预留计入预算，代码级守卫待对账路径/门禁计数回归测试）。L-61（第 10 种机制复发，代码级守卫待驱动修复候选的测试）。

`RECORD-ONLY`（只有记录、无耐久记忆）完整清单——按缺口性质分组：

| 组 | 记录 | 缺的是什么 |
|---|---|---|
| v79 在途（测试随 v79 候选交付） | L-15（harness 异地跑）、L-22（上限越线）、L-23（负退款预留口径） | v79 候选的测试；交付前不得裸重派 run 93 |
| 裁定已有、代码未实现 | L-19、L-20、L-21（T1 质量门三件套） | 豁免 + 全文档核对的代码 + 测试 |
| 决定待定（先裁决，后谈测试） | L-37、L-43、L-45、L-49、L-50、L-51、L-38（启用事项） | 决定本身；决定后才有可测试的断言 |
| 长期建设（不是单条缺陷） | L-29（统一取消）、L-46（T3–T9） | 建设完成后的端到端测试 |
| 缺失的单点测试（已点名，可直接建） | L-16（退出码裁决）、L-18（timer 字面量一致）、L-24（161,228 对账结论）、L-25（6 笔 uncertain——按设计不建）、L-33、L-34、L-35、L-36（Item 2 build 交付）、L-39、L-40、L-41、L-42（Item 1 只读证明）、L-44、L-47、L-48、L-62（复核员 verdict 回归测试）、L-63（附录 A 格式样本回归测试） | `missing_test` 栏已点名；其中 L-25 按设计不建（保守计数），L-36 由 Item 2 build 交付，L-42 由 Item 1 只读证明覆盖 |
| 程序性防线（无单元测试可写） | L-53（撞单三件套）、L-28（T8 硬锁——须补代码锁测试，见 L-28 missing_test）、L-52（查询落痕检查） | L-28 的锁测试是硬性缺口（Item 1 LOCKS 必备）；L-53 靠每次执行的核查；L-52 靠盲测落痕检查 |

**最优先补的三项**（父代理裁决用，不在本修订内决定）：
1. L-28 的 T8 硬锁测试（`test_resume_rejects_raised_cap`）——用户 10:26 自修指令的“唯一硬锁”，
   锁必须在代码里并由一个真会被拦住的测试证明；现在只有 AGENTS.md 里的一行文字。
2. L-19/L-20/L-21 的 T1 豁免 + 全文档核对——裁定已有，代码未实现；run 82 之后每次 T1 翻转都在为它付费。
3. L-15/L-22/L-23 的 v79 三项——run 92 的死因与超支，v79 协调员在途；交付前不得裸重派。

## 7. 残留与不粉饰

- 本载荷 0 行已写。落盘是 build 阶段的事，等第 1 项读工具落地（见 `ITEM1-COVERAGE-REQUIREMENTS.md`）。
- 63 条里 37 条 RECORD-ONLY：这份载荷让推理可查，但**不等于** 37 个问题已被拦住。
  任何把“已同步”等同于“已修复”的说法都是错的；同步只解决“看得见、对得上”。
- 观察员报告的逐字 transcript 未进本载荷（脱敏）。需要原文证据时，凭证据指针回原报告查，
  不在本载荷里复制。
- run 92 的 v78 证明结论：Fix 1 已证明触发两次；Fix 2、Add-File 仍无 live 证据——本载荷如实写，未拔高。
- 数字基线（2026-12-05 10:36 实测，首批设计）：v78、tasks 843、projects 96、iteration_records 217、
  knowledge 78、pending_tasks 24 行、预算剩余 5,890,315 / 22,000,000。本载荷新增的 live 数字
  （run 92 的 8 个孤儿、X1 例外 74 行）已在各记录内注明来源与时间。
