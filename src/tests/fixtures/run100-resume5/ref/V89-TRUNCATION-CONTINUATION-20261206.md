# v89 候选报告：run 100 第五次续跑死因修复（截断续写合并与复核闭环）

**状态：待柒验证。** 本候选未部署、未续跑、未派观察员、未新建 run/项目。柒没有验证过这个候选。
**日期：** 2026-12-06
**基底：** 生产 v88（dispatch ed932ec7、maf 843354e2、main 2d8576f1、evolution b32444c2）
**候选目录：** `~/workspace/one-os-debug/route-10/v89-truncation-continuation-candidate/`

## 1. 死因（run 100 第四次续跑，2026-12-06 07:25:13–08:04:25 CST，failed）

- error「前置任务 blocked：需求与验收标准，停止后续任务」；本轮 run 行 +343,418（564,758→908,176），上限 1,500,000，**不是预算死的**；任务 907 blocked，908 ready，909–915 pending，零候选。
- 第 11 种新机制：analyst 单次输出上限 32,768，三次输出全部撞上限。MAF 超时 0 次复发（v87 的 600 秒修复生效）。
  - r1：截断后续写 curl 28 失败；
  - r2：续写合并错乱——17 字锚点（文件名 `repro_t1_regex.py`，在附录表里重复出现）落在断点前 657 字处，合并切掉 657 字好尾文，自检报「拼接重叠段出现 3 次（应为 1 次）」（步骤 1339 原文）；
  - r3：合并成功（30 字重叠、restart 0），dept 通过，quality 驳回（步骤 1342 原文：「程序报六项定义不齐；TC3-2b改写版未落入正文，历史TC未补齐，续写未复核。」）。
- 观察员报告：`~/workspace/one-os-debug/handover/obs-run100-resume4/OBS-RUN100-RESUME4-20261206.md`（已读全文）。

## 2. 定性（亲手实测，见 §6）

### (a) 合并与复核

- r2 的真正错误是**锚点选错**（17 字巧合匹配在附录表里），不是自检误报。v88 合并在合成 r2 输入上复现生产数字：overlap 17、restart 657、自检失败「出现 3 次」，原稿被切 674 字。
- r3 复核员审的是截断版旧片段：reviewer-r3.txt（2189 字）开头即称“检查此前分析员产出的 T1 文档片段”；终稿 §8 附录 A 有 14 行，复核说“只列了 8 行即中断”——审的是截断版。
- r3 夹具可完整还原：终稿 14,332 字 = 截断原稿 12,752 字 + 续写 1,610 字 − 30 字重叠；v88 合并函数重跑得到 spliced True、overlap 30、restart 0、merged == final（逐字节一致）。
- **重要：evidence 里的 r2 文件不是第四次续跑的 r2。** 服务器 product 目录显示 r2 文件日期为 2026-12-05 21:54（第三次续跑时期），r3 文件为 2026-12-06 00:04（第四次续跑）。第四次续跑的 r1/r2 失败时在写文件前就 raise（合并失败 / 续写失败），所以 -r2 文件仍是第三次续跑的（r2.json：run_id `maf-sequential-224d4c17`，completion 18033，未截断）。真正的第四次续跑 r2 截断原稿不在磁盘上（fused/calls.jsonl 只存元数据：r2 analyst 23:53:57 UTC，completion 32768，text_chars 13963，无正文）。只有 r2 续写文件是真的（1968 字节，2026-12-05 23:54，头写“原稿 13963 字，续写 876 字、29160 Token”）。因此 r2 测试用**真实续写 + 合成原稿**（合成部分已在测试注释中明确标注；合成原稿按生产签名构造：span 单次出现、其后恰 657 字、尾部为观察员引用的真实截断点“…ref/repro_t”）。

### (b) 「六项定义不齐」——误报 + 无留证

- 在真实 r3 终稿上实测：`_t1_completeness` 返回 (False, 6 条缺失)。原因是文档全文只出现一次“六项”，在 §6 第 66 行“`_t1_completeness`（:6507）——六项完整性检查，**只作提示、不拦**”——即检查自己的名字；旧代码随后退回全文档扫描，把 §6 的门禁枚举清单（1–4 项）误当成六项验收标准清单。
- quality 引用的是证据注记里的一句话，产物目录中没有任何程序输出留证——观察员记为“待查”是对的。
- 修复 = 两件：不误报（仅当“六项”不是检查名时才触发计数）+ 程序输出落盘。

### (c) TC3-2a/2b 与历史 TC——定性

- 终稿 §0.2 确有 TC3-2a/2b 逐字断言（带 `["..."]` 列表），但那是溯源引用块；§0.3 承诺“本文档正文（第 3 节 TC3-2b）将该句改写为‘同时比照候选 A 对应断言下半段的三振验证要求’”，而 §3 实际是“第 3 项——MAF 预算预查”（五项修复条目之一），根本没有 TC3-2b 条目——改写版确实未落入正文（观察员核对属实）。
- `_t1_listed_tcs(终稿)` = 3，但组成是错的：TC3-2a（§0.2，计入）、§7 历史 TC 段（计入——它自述“尚未验证，留待 T2”，是延期占位）、TC3-2a-方案（§0.3，计入）；TC3-2b（§0.2）因断言正文内含“TC3-2a”字样被朴素切分从中断开、其“原始指令引用”行划给下一段而不计入（文档 §0.3 自己诊断过此问题）；§1–§5 的 F 系列 TC 是散文形式（无 `["..."]` 列表、无“原始指令引用”行），计 0；§7 自称 9 条 F 系列 + TC-GATE 1 条，与门禁实测 3 条对不上。
- **定性结论：驱动写不出模型的内容；指令须写明（v88 已让目标行可见，但模型仍未落地）；门禁须核查形式。** v89 加两项程序修复：（i）含延期标记的 TC 段不计分；（ii）引用感知切分（`["..."]` 列表内的 TC 编号不切分）。
- **诚实汇报：这两项修复不改变本稿的总数（仍为 3），check-1 仍放行；“改写版未落入正文”的判定本身仍属 quality 评审员的判断，驱动无法判定“改写版”语义。** 未实现一次性的“承诺改写”检查器（误报风险，留给柒决定，记为开放项，见 §8）。

## 3. 改动（build-v89/dispatch.py，8,535 → 8,836 行，+301 行净增；diff 417 行）

| # | 位置（live grep） | 内容 |
|---|---|---|
| 1 | :6104–:6116 常量；:6123–:6220 `_maf_merge_continuation` 重写 | 三档锚点：breakpoint（restart ≤ 64 且 overlap ≥ 10）→ long（overlap ≥ 100，任意位置）→ suffix（续写开头是原稿尾部的后缀，如 "repro_t" 7 字）→ 否则直接拼接。info 新增 `anchor_kind`。 |
| 2 | :6222 `_maf_merged_text_complete` | 自检 (d) 只对 breakpoint/long 锚点执行全局唯一计数；suffix 锚点跳过（短 span 会作为子串出现在别处，且后缀拼接按构造不可能重复内容）。无 `anchor_kind` 的旧调用方保持旧行为。 |
| 3 | :6313–:6362 `_MAF_REREVIEW_MAX_TOKENS` = 4096、`_build_rereview_prompt`、`_maf_rereview_merged` | 复核闭环 helper：用 reviewer/verifier agent 的 instructions + 终稿全文调 `gateway.ask`（role="reviewer"，max_tokens 4096，结论先行“通过/不通过”），最多 2 次调用；无复核员 spec 或调用失败/返回空时 raise RuntimeError。 |
| 4 | :6396 `maf_execute`；接线 :6572–:6610；证据 :6768–:6780；used :6874 | 合并成功后、写 JSON 前插入复核闭环：仅当被续写 agent 是第一具名输出（交付物）时才重审；被续写的是后位 agent 自己的输出时不重审。旧复核文本保存到 `task-<tid>-maf-<mode>-reviewer-truncated-r<attempt>.txt`；新复核文本写 `...-reviewer-rereview-r<attempt>.txt`；res 里 reviewer 输出条目被替换（text 为新复核，`rereview: True`，`rereview_file` / `superseded_review_file` 标记，usage 为复核调用 token 数）；`used` 累加复核 token；证据注记由旧句“本轮复核意见针对的是截断前版本，续写部分未经本轮复核”改为“续写终稿已重新复核，结论：通过/不通过，复核文本见文件 X（截断前版本复核意见见文件 Z）”。复核结论是否拦提交仍走已有的 `_MAF_REVIEWER_GATE_ENABLED` 开关（默认关）。续写文件头的旧句保持原样（它描述的是工作流内复核的历史事实）。 |
| 5 | :5454 `_T1_SIX_ITEM_CHECK_NAME`；:5457–:5543 `_t1_completeness_report`；:5544 `_t1_completeness` wrapper | (b) 触发条件改为排除检查名“六项完整性检查”的“六项”出现；report 返回 JSON 可序列化 dict（ok / missing / six_items{triggered, items{n:{present, complete, chars}}, measured_from} / definitions{required, present}）。原签名 wrapper 保持不变。 |
| 6 | :4090–:4159 `_T1_TC_DEFER_MARKERS`、`_T1_ASSERT_LIST_RE`、`_t1_tc_segments`、`_t1_listed_tcs` | (c) 引用感知切分；含延期标记（"待 T2" / "留待 T2" / "尚未验证" / "待补全" / "T2 实测补全" / "T2 补齐"）的段不计分。 |
| 7 | maf_execute 内六项报告落盘 | `task-<tid>-t1-completeness-r<attempt>.json` + 无后缀最新副本（best-effort），证据注记引用文件名。 |

未动：maf.py、main.py、evolution.py、T8、六把锁检查本身、预算文件、生产代码。

### 文件 md5

| 文件 | md5 |
|---|---|
| base-v88/dispatch.py（= 生产 v88） | ed932ec79bd0261447880952217cd47c |
| build-v89/dispatch.py（候选） | 9d10a6c99ee287ac5001ed894a93cef1 |
| base-v88/build-v89 maf.py（未动） | 843354e2c38a454a1719fc8efed64b00 |
| base-v88/build-v89 main.py（未动） | 2d8576f1bf25fbe421bb0aa20d25ddd7 |
| base-v88/build-v89 evolution.py（未动） | b32444c2dd6adfb688153aaffea3c2a7 |
| 夹具 run100-resume4-r3.json | 5b6daab270b5ab44987a7c144b666887 |
| 夹具 run100-resume4-r3-analyst.txt（终稿） | d1f69e7d8a7d5aea116bf6844cad9bd7 |
| 夹具 run100-resume4-r3-analyst-continuation.txt | eca31f4b5a261b2a4ab41259f4b9a5b3 |
| 夹具 run100-resume4-r2-analyst-continuation.txt（真实 r2 续写） | a8af0a28051d717cd2f7257ff8316259 |
| 夹具 run100-resume4-r3-reviewer.txt（旧复核） | 2a79b3db1a0e7239eba4a91863159880 |

证据文件与服务器原始文件 md5 逐一核对一致（2026-12-06 08:xx，`/root/one-os/deploys/104/task-907/`）。

## 4. 新测试

`build-v89/tests/test_v89_truncation_continuation.py`（22 个测试，v80/v88 风格，`from src import dispatch`）：

- 夹具完整性（5）：r3 切分还原（tc == 12752，merged[tc:] == 续写原文，原稿尾/续写头断言）、r2 续写真实性（头写原稿 13963 字/续写 876 字、原文以 `repro_t1_regex.py` 开头、文件名出现 3 次）、fixture md5 pin、**不存在伪造的 r2 原稿夹具**（断言 -r2 文件不存在，并写明原因）、旧复核审的是截断版（“文档片段”、“§8 附录 A 只列了 8 行即中断”）。
- r3 合并回归（1）：spliced True、overlap 30、restart 0、anchor breakpoint、merged == final、自检 True（base 上也通过，是 guard 测试）。
- r2 合成原稿（2）：GREEN 断言（suffix 拼接 overlap 7、restart 0、自检 True、接缝干净、原稿尾部保留）；另有文档测试，用旧规则的本地复刻 pin 生产数字（overlap 17、restart 657、span 出现 3 次、自检失败文案逐字一致）。
- 后缀修复单测（3）：半词截断、干净续写不拼接、远处长唯一匹配（≥100 字）仍拼接。
- (b) 真实终稿完整性（4）：v89 返回 (True, [])；report 的 six_items.triggered False、measured_from "check-name-only"、可 json 序列化；真实六项验收标准清单仍被检查（有/缺第 5 项两种合成情形）；仅提检查名不触发。
- (c) 真实终稿 TC 组成（3）：总数 3、TC3-2b §0.2 计入、§7 延期段排除；单测：含延期标记的段不计分、不含则计分；断言内自引用 TC 编号不切分。
- 复核接线（4，v81 harness 形状）：复核跑在合并终稿上（证据含“续写终稿已重新复核，结论：通过”且不含旧句、rereview/truncated 两个文件内容正确、JSON 标记、used 含复核 token）；复核结论“不通过”时仍成功（gate 默认关）但证据写明不通过；复核失败（两次 ask 均抛错）时 maf_execute 抛 RuntimeError 提及重新复核；被续写者是 reviewer 时不调复核（ask 只调 1 次，证据写“续写补全的是 reviewer 自己的输出”）。

## 5. 测试结果（实例 /root/inst-v68，生产 venv python）

| 运行 | 结果 |
|---|---|
| 新测试 RED（base-v88 树，先同步测试+夹具） | **14 失败 / 8 通过**（8 个通过的是 guard 测试：夹具完整性 5 项、r2 旧规则文档测试、真实六项清单 guard、reviewer 续写不复核 guard） |
| 新测试 GREEN（build-v89 树） | **22/22 通过** |
| 全量回归（build-v89 树，首次） | 699 通过 / **2 失败**——v81 的 `test_continuation_uses_the_workflow_cap` 与 `test_continuation_retries_once_on_failure`（复核调用多一次 ask，mock side_effect 耗尽） |
| 既有测试调整 | 仅改 `tests/test_v81_reasoning_fix.py` 两个测试的 **mock**：side_effect 追加复核响应 `("结论：通过。", 300)`，call_count 1→2 / 2→3，并断言第 1 次调用仍是 32768 上限的续写、第 2/3 次是 4096 上限的 reviewer 复核。**未改它们 pin 的行为**（续写上限 32768、有界重试）。 |
| 全量回归（build-v89 树，mock 补齐后） | **701/701 通过**（基线 679 + 新测试 22） |
| 实例恢复后全量（干净 v88） | **679/679 通过**；实例 src md5 与生产一致（dispatch ed932ec7、maf 843354e2、main 2d8576f1、evolution b32444c2）；新测试与夹具已删除 |

与 v80 已有测试的兼容性已核对：run96-r2（overlap 67，restart 0）、run96-r3（overlap 37，skipped 1，restart 0）、远处重发单测（restart 4）都走 breakpoint 通道，不受影响；clean continuation（run95-r3 等）在全量回归中通过。

## 6. 锁检查

`run_locks_v89.py`（复用 v88 脚本形状，base-v88/evolution.py:1274–:1385 切片；行号已 live 核实：value rules :1274、nonew :1285、_registry_block :1304、check_repair_locks :1326、止于 :1384、run_sandbox :1386）：

- **base-v88 → build-v89：pass: true，violations: []（零违规）。**
- 阴性对照：把 scratch  copy 里 `DEFAULT_BUDGET_TOKENS` 从 150000 改为 999999 → 检查器报 `budget-cap` 违规（dispatch.py:77），pass: false。检查器是活的。

## 7. 已知局限与开放项（须柒裁定）

1. **r2 真实原稿不可恢复**（见 §2(a)）。r2 测试的原稿是合成的（按生产签名构造，合成部分已标注）。若柒认为合成原稿不够强，r2 的 GREEN 只能算“按生产签名复现”，不能算“真实产物回归”。
2. **(c) 总数仍为 3**（见 §2(c)）。两项门禁修复只让组成变 honest，不改变本稿总数；“改写版未落入正文”仍属 quality 判断。未实现“承诺改写”检查器，留给柒决定。
3. **复核结论是否拦提交仍走 `_MAF_REVIEWER_GATE_ENABLED`（默认关）。** 复核本身必做（失败即本轮失败），但“不通过”结论目前只记录、不拦。是否打开 gate 由柒/父代理定夺。
4. 复核调用每次最多 2 次、4096 token；续写终稿很长时复核提示词可能很长（全文进提示词），未做截断——与现有续写提示词的取舍一致，留待后续观察。
5. 本候选未处理 r1 的 curl 28（续写调用本身的网络失败已有 v81 的有界重试；r1 的失败发生在续写调用之外，不在本轮修复范围）。

## 8. 未做之事（红线遵守）

未部署、未续跑、未派观察员、未新建 run/项目（未占 101 号）；未改生产代码、六把锁检查本身、预算文件、T8；未抬上限；未声称柒已验证。实例已恢复干净 v88（§5）。
