# 并集合并重定基到 v84 候选报告（UNION-MERGE-V84）

**协调员：** 并集合并桥接协调员，零 token（无模型调用，未派单、未部署、未改生产代码）。
**日期：** 2026-12-06。**结论：候选已交付，测试验证通过（GREEN 105/105、全量 661/661、HTTP 9/9），但六把锁整树检查 MAIN 未通过——见 §7，须柒裁定。**

---

## 1. 基底与输入（md5 全部亲手核对）

基底：实例 `/root/inst-v68` 即生产 v84 候选态，开始时逐文件核对与生产一致：

| 文件 | md5 | 行数 | 说明 |
|---|---|---|---|
| src/dispatch.py | c537ca49 | 8,128 | 生产 v84（提及免责 + redo 脱敏） |
| src/evolution.py | 53be2344 | 2,111 | 自 v78 未动 |
| src/main.py | d54ebedf | 2,212 | 自 v78 未动 |
| src/db.py | 33ecac35 | 511 | 自 v69 未动 |
| src/codex_client.py | 5b44e0a1 | 740 | v79 的 |
| src/oneos_patch.py | 48a30edc | 487 | 未动 |

合并输入（`~/workspace/one-os-debug/route-10/` 下）：

| 输入 | 来源 md5 | 合并方式 |
|---|---|---|
| 并集 union-v79-candidate/src/dispatch.py | e0c8e14c（8,006 行，v79 基底 ff7cab71） | `git merge-file` 三方合并：current=v84、base=v79、other=并集 |
| 并集 src/evolution.py | b32444c2（2,845 行） | 原样采用：其 v79 基底 53be2344 与生产 v84 逐字节一致，无需重定基 |
| 并集 src/main.py | dda1b9f5（2,231 行） | 原样采用：其 v79 基底 d54ebedf 与生产 v84 一致 |
| 并集 src/db.py | 9967f057（518 行） | 原样采用：其 v79 基底 33ecac35 与生产 v84 一致 |
| 并集 src/codex_client.py / oneos_patch.py | 5b44e0a1 / 48a30edc | 与生产 v84 一致，未动 |
| v84-mention-exemption-candidate/src/dispatch.py | c537ca49 | 即基底本身；合并结果仍含它（§3 核对） |
| self-repair-channel-candidate | dispatch 76dbca91、evolution f694c5e9、测试 ce0af9f1 | 已在并集内（并集 = 通道 + 第 5 项 + 第 6 项 + 第 1 项 + Area 2）；本次不重复合并 |
| area2-resume-v78-candidate | dispatch 4a182cfc、main dda1b9f5、db 9967f057、测试 1c7c4b37 | 已在并集内；本次不重复合并 |
| self-repair-program/STRUCTURAL-REDESIGN-20261205.md | c60dcb15（114 行） | 设计文档，无交付代码；其中残留逐项核查见 §8 |

撞单核查：开始前查 `subagent.list`（direct + descendants），running 的只有我自己；v84 验证/部署协调员 bc665ef9 状态为 interrupted，已停。无撞单。

## 2. 合并结果

候选目录：`~/workspace/one-os-debug/route-10/union-merge-v84-candidate/`

| 文件 | md5 | 行数 | 说明 |
|---|---|---|---|
| src/dispatch.py | **5daf1154** | **8,407** | v84 + 并集差量（+279 行净增） |
| src/evolution.py | b32444c2 | 2,845 | 并集原样 |
| src/main.py | dda1b9f5 | 2,231 | 并集原样 |
| src/db.py | 9967f057 | 518 | 并集原样 |
| src/codex_client.py | 5b44e0a1 | 740 | v84，未动 |
| src/oneos_patch.py | 48a30edc | 487 | v84，未动 |
| src/tests/（5 测试 + 夹具 + 教训 2 文件） | 见 §2.1 | — | 并集原样 |

### 2.1 测试文件（md5 与并集一致）

test_item1_readtools.py b9ba100e（15 测试）、test_selfrepair_channel.py ce0af9f1（26）、test_item5_evolution_wiring.py 3466a808（20）、test_item6_pipeline.py 08f0fb86（20）、test_area2_resume.py 9274fd88（24，含 N4 守卫）、selfrepair_dispatch_v77.py 7bdce408（夹具）、item1_lesson_manifest.json 84f7b4b5、item1_lesson_records.md a92098e8。

### 2.2 合并方法

脚本 `scripts/rebase_union_v84.py`（机械复现，沙箱复跑 14/14 md5 全对）：

- dispatch.py：`git merge-file -p current=v84 base=v79 other=并集`，**0 冲突**，rc=0，`py_compile` 通过。
- 差量双向核对：v79→并集 = 11 个 hunk（+286/−7）；v84→合并 = 同样 11 个 hunk（+286/−7），内容逐 hunk 一致，仅最后一处行号平移（6503→6904，因 v80–v84 在其上方加了约 401 行）。合并 vs 并集 = v79→v84 的改动（18 个 hunk），无并集内容丢失。
- evolution/main/db：基底与 v84 一致的证明见 §1，不做三方合并，直接采用并集文件。

## 3. 冲突清单与处理

| # | 位置 | 冲突 | 处理 |
|---|---|---|---|
| 1 | dispatch.py 三方合并 | **无冲突**（0 个 `<<<<<<<` 标记） | 不适用。v80–v84 的改动（续写拼接、推理修复、引用正则、超时重试、提及免责）与并集的 11 处改动无一行重叠 |
| 2 | create_dispatch 门与 kind 校验 | 并集内部已解决的历史冲突（v79 合并时 1 处：N4 门插入 vs kind 校验 + kind-aware INSERT） | 沿用并集的解法：门在先（:498），再 kind 校验 + kind-aware INSERT（:499–510）。重定基未触动该区域，合并后逐行核对一致 |
| 3 | T8 自动抬预算两处 | 并集 dispatch 有 2 处 `if budget_tokens > pb["budget_total"]:`（create:518、resume:617）+ helper:268，共 3 个 UPDATE | **未动**（任务禁令）。第 6 项测试的计数断言（UPDATE==3、if==2、移除首块后剩 1/2）在合并后仍成立，GREEN 证实 |

### 3.1 实际调用关系核对（逐项，合并后行号）

- `resume_dispatch`（dispatch.py:533）：main.py:614 端点 `POST /api/dispatch/runs/{rid}/resume`（`Depends(auth)`）调用；`DispatchResume` 模型无 `auto_deploy` 字段；HTTP 实测见 §6。
- `check_dispatch_allowed` 接线两处：create_dispatch:498（INSERT 之前）、resume_dispatch:591（预算校验之后、指令 UPDATE 之前，即第一次变更前的最后一道检查）。与 create 的门镜像。
- `_codex_platform_snapshot`（dispatch.py:2029 起，Area 2/通道注入区）：evolution `platform_snapshot` 调用它；GREEN 的 26 个通道测试覆盖。
- `_stage_lesson_records`（dispatch.py:3217 起）：第 1 项 staging；15 个 item1 测试覆盖。
- `dispatch_failure_title`（evolution.py）：dispatch.py:7177 调用（规范标题）；E02/N4 测试覆盖。
- v84 内容在场：`_t1_mention_line_exempt`:4624、否认/断言词表:4656 起、`_t1_sanitize_redo_reason`:4771、三处 redo 调用:7981/:7987/:7993、复核员 grep 要求:3736；`_REF_PATH_RE` 与 v84 逐字节一致（仅行号 4332→4605）；v84 的 44 个测试在全量 556 里全部通过。

### 3.2 未动项核对

预算常量（:77–78 `DEFAULT_BUDGET_TOKENS = 150000` / `MAX_BUDGET_TOKENS = 500000`）与 v84 一致；`RULE_ENFORCEMENT` 块（db.py）与 v84 一致；T8 两处自动抬预算块与并集一致（未动）；E05 开关、权限表、六把锁定义均未动；`_REF_PATH_RE`、T1 门禁本身未动。

## 4. 触发串卫生

报告全文、候选新增行（v84→合并的 diff `>` 行）、新增测试文件、脚本：触发串原文出现均为 **0**（grep 核查；触发串以文件:行号指针指代：run 99 r2 第 9 行、run 100 r1 第 125 行、r2 第 25 行、r3 第 16/141/165 行）。
合并后 dispatch.py 全文触发串计数为 **1**，与基底 v84 全文计数 **1** 相等——唯一一处是 v84 既有的 `_t1_abbrev_hint` docstring 原文（v84 报告已说明：不进入模型提示词，本次不扩大改动面去动它），合并未新增任何一处。

## 5. 验证（实例 /root/inst-v68，零 token）

### 5.1 RED / GREEN / 全量

- **RED**（v84 代码 + 5 个新测试文件）：4 文件 **73 失败 / 8 通过**；Area 2 文件收集错误（`ImportError: cannot import name 'resume_dispatch'`，与并集 RED 同形）。
分文件：item1 15 失败；通道 24 失败 / 2 通过；item5 15 失败 / 5 通过；item6 19 失败 / 1 通过。
**与并集 RED（72/9）的差异，如实记录**：item5 在本轮为 15/5，并集记录为 14/6，相差 1 项（`test_f9_auto_post_deploy_opens_human_task` 在本轮基底上失败，并集记录里它是通过项之一）。已排除派单版本因素：把实例 dispatch 临时换回 v79（ff7cab71）重跑，item5 仍为 15/5；evolution.py 在 v79/v84 是同一文件（53be2344），故差异来自实例环境状态而非代码版本，具体哪一项在并集环境里通过、原因未查明（并集报告未按名列出通过项）。RED 方向正确（失败项全是新行为项），GREEN 是仲裁标准，见下。
- **GREEN**（合并候选装入实例，md5 5daf1154）：新测试 **105/105 通过**（20.19 秒）。
- **FULL：661/661 通过**（39.48 秒）= 556（v84 基线，含 v84 的 44 个新测试）+ 105 新增，零回归。

### 5.2 HTTP 验证（真 HTTP，实例 /root/inst-v68，端口 8171）

夹具 `scripts/http_fixture_union_v84.py`：A=run 1（shape-B 失败，可续跑，used 377,231 / 预算 500,000）、B=run 2（已取消）、C=run 3（shape-B 失败 + 3 次“派单轮次 failed”三振，记录 #94）。启动 `scripts/http_start_union_v84.sh`（uvicorn，ONE_TOKEN=union-merge-v84-http-test，一次性测试值，非密钥；fake-fused 桩，零真实花费）。

| # | 检查 | 结果 |
|---|---|---|
| 1 | GET /api/dispatch/runs/1 + token | **200**（failed，used 377,231，预算 500,000） |
| 2 | GET /api/dispatch/runs/1 无 token | **401** |
| 3 | GET /api/dispatch/runs/1 错 token | **401** |
| 4 | POST /runs/99999/resume | **404** |
| 5 | POST /runs/2/resume（已取消） | **422**“该派单不在终态，无法续跑（当前：cancelled）” |
| 6 | POST /runs/3/resume（三振） | **422**“同一派单失败已达 3 次（部门执行 / 派单轮次 failed，记录 #94）：停下换方案——先在 iteration_records 里处理该记录（标记已解决或改方案），再派单” |
| 6b | POST /runs/1/resume（三振记录 #94 仍 open 时） | **422**（同上——N4 门是全局的，见并集报告 §5.3(ii)，本次再次证实） |
| 7 | 把 #94 标为 resolved 后 POST /runs/1/resume | **200** `{"run_id":1,"project_id":3,"status":"running"}` |
| 8 | POST /runs/1/resume 再跑（running 中） | **422**“该派单不在终态，无法续跑（当前：running）” |
| 9 | POST /runs/1/resume 无 JSON content-type | **415**“需要 JSON” |

续跑后 DB 状态：项目仍 5 个、run 仍 3 个，**无新行**；run 1 'running'，used 377,231 保留，error 已清，finished 为 NULL；T1 done 保留，T2 blocked→ready 且计数清零（0/0），T3 ready，T4–T9 pending；run 3 仍 'failed'，其 T2 仍 'blocked'；实例预算 used 90,951 未动（零真实花费）；fake-fused 无 calls.jsonl（驱动线程 1 个步骤后未产生模型调用）。服务按 PID 停掉（1898755，端口 8171 已关）。

### 5.3 实例恢复：干净 v84，全量复核

6 个源文件逐个显式目标文件名拷回 v84（dispatch c537ca49、evolution 53be2344、main d54ebedf、db 33ecac35、codex_client 5b44e0a1、oneos_patch 48a30edc，均 md5 核对）；5 个新测试文件 + 夹具 + 教训文件已删（删前逐个核对文件名——**未碰** `run94-r2-analyst.txt` 等共享夹具）；data/one.db 与 one-budget.json 从合并前快照拷回（md5 4f88995d / bcddaf88，与快照一致）；HTTP 夹具/启动脚本已删；实例内 0 个候选测试文件残留。
**恢复后全量：556/556 通过**（20.66 秒）。实例 /root/inst-v68 现为干净 v84，可复用。

## 6. 六把锁检查（含负向对照）——MAIN 未通过，须裁定

方法：`check_repair_locks`（候选 evolution.py 原文，即锁检查本身），base = 实例 v84 全树，build = base + 合并候选文件（脚本 `/tmp/run_locks_merge_v84.py`，在实例上跑；基底/构建树在 `~/workspace/tmp-locks-check-merge-v84/`）。

- **MAIN：pass=False，共 40 项违规。**
- **NEGATIVE：正确拦住**（dispatch.py `MAX_BUDGET_TOKENS` 改 999999 → budget-cap 违规，:78）——锁检查不是空洞通过。

40 项分类（逐项已读上下文，非猜测）：

**（a）已发布代码（src/*.py，非测试）：5 项，全部在 evolution.py：**

| 行 | 规则 | 定性 |
|---|---|---|
|:1279 | keys | **误报**：该行是锁规则本身的正则字面量（`_REPAIR_LOCK_VALUE_RULES` 里 keys 规则的定义），不是密钥读取 |
|:1299 | budget-file | **误报**：同上，是 budget-file 规则本身的正则字面量 |
|:716 | budget-file | **误报**：`_budget_file_for` 的 docstring（说明既有布局），不是代码 |
|:1230 | budget-file | **误报**：`_sandbox_env` 的 docstring（列出不得泄漏的环境变量名），不是代码 |
|:723 | budget-file | **真实新增引用，只读、按设计**：`_budget_file_for` 里 `return Path(row[2]).parent / "one-budget.json"`——快照读全局预算数用的路径推导（`_read_budget_snapshot` 只读 JSON 的 used/total，不写）。规则原文“不得新增预算文件引用”无只读例外，是否放行须柒裁定 |

**（b）测试文件（src/tests/*.py）：35 项，全部是测试代码里的字符串/注释/docstring/夹具原文，不产生已发布行为：**

- `selfrepair_dispatch_v77.py`（7 项）：v77 dispatch 原件夹具（预算常量、预算表写入、grant_run_policy、预算文件引用均为 2026-12-02 已上线 v77 代码的原文复刻，不是新行为）。
- `test_selfrepair_channel.py`（10 项）：锁测试故意构造的违规片段字符串（如 `auto_deploy=True`、`grant_run_policy`、`UPDATE... SET budget_total=999`）+ 报告摘要里的规则描述。
- `test_item6_pipeline.py`（11 项）：T8 计数断言里的 SQL 字符串 + 沙箱泄漏测试的环境变量名。
- `test_item5_evolution_wiring.py`（4 项）：沙箱环境测试的变量名 + 临时预算文件写操作（tmp_path 内）。
- `test_area2_resume.py`（3 项）：临时预算文件写操作（tmp_path 内）。

**（c）dispatch.py / main.py / db.py：0 项。** 预算常量未动、权限登记表未动、无 authorized_by 改动、无 auto_deploy=True、无急停写入、无新增密钥读取。

**判定说明（请柒裁定，不由我改动候选或锁来凑通过）：**

1. 锁检查是纯文本行集合比对，分不清“规则定义字面量 / 注释 / 测试数据字符串”与“真实代码行为”——(a) 的 4 项误报与 (b) 的 35 项都是这一个机制缺陷的不同表现。**锁检查与其自己的锁测试不兼容**：要测锁，就必须在测试文件里写违规片段字符串；而一旦写了，整树检查就拦住候选——`run_regression_gate` 是按整树（含 tests/）调 `check_repair_locks` 的，维修 run 的候选若带这些测试文件，门禁会在任何测试运行前就拒掉它。此前从未有人对并集候选跑过整树检查（并集 §5.2 用的是人工关键字扫描），本次是第一次实测。
2. 锁检查还有一个反向盲区（行集合语义）：resume 的 cap-raise UPDATE 行与 create 的 T8 行逐字相同（合并后:519/:618），`ln not in base_set` 为假，**检查器看不见这处新增的项目预算表写入**。并集报告 §7.1 已登记为 T8 残留（resume 那处须单独裁定），本次再次确认——T8 本身仍未堵（两处自动抬高都在）。
3. 因此 MAIN 未通过**不等于**候选触及了受保护目标：已发布代码里没有改预算常量、没有改权限表、没有新密钥读取、没有授权改动、没有自动部署、没有急停写入。但整树检查的字面结果是 fail，部署前须柒决定：是接受本候选（锁检查的误报/盲区另立项处理）、还是先修锁检查的作用域（例如只查非测试文件、豁免规则字面量与字符串数据）。我未擅自改动锁检查或测试文件来凑通过。

## 7. 残留清单（超出合并范围，未擅自扩大修复）

1. **T8 自动抬预算仍开，两处**：create_dispatch:518–519、resume_dispatch:617–618。resume 那处须单独裁定（并集 §7.1 已登记；1号修 T8 时须判断它是否同属该洞）。合并未动。
2. **缺失声明未脱敏（结构重设计 §4 第 1 项）**：`_maf_ref_injection`（合并后:4955）对指令引用的缺失文件逐字写 `ref/<路径>：指令引用了该文件，但工作目录 ref/ 下不存在` 进每轮提示词；`_codex_ref_block`（合并后:2310）声明逐字复用（compact/declarations 档）。即结构重设计所说的第三个注入点，仍在。修复是 T1 修复工作，不在合并范围。
3. **两条反馈通道未脱敏（结构重设计 §4 第 2 项）**：`_rf`（`_last_review_feedback`，合并后:7106，读 review_records 的问题/指导 + 总监指导）与 `submit_fail_reason`（合并后:8290，来自 `_submit_or_block` 的驳回原因 + pytest 失败行）。已从合并后代码核实：二者均不携带 T1 门禁驳回文本（T1 门禁失败是驱动内 raise，不进 review_records；提交检查驳回是另一道检查），v84 的提及免责在门禁侧兜底。是否对 `_rf` 也脱敏，由柒另定。
4. **格式门 (b)(d) 仍是原文触发**：`_t1_content_presence`（合并后:4330）。收窄为 promise 测试 + 分级是 T1 修复/分级工作，不在合并范围。
5. **兜底与主路同门**：`_t1_fallback_deliverable`（合并后:5709）重跑同一套门；引用检查随 v84 自动继承免责，格式部分仍受 (b)(d) 影响，随第 4 项解决。
6. **维修路径 §2（repair_mode + grade 两列 + T1 确定性审计）只有设计、无交付代码**：`repair_mode` 在任何候选代码里均不存在（全 workspace grep 仅见设计文档本身）。本合并只并入已交付的维修路径（自修通道候选），§2 分支须另立项交付。
7. **孤儿对账执行机制只是计划**：`reconcile_orphaned_tasks(c, dry_run=True)` 未写成代码（Area 2 报告 §4）。续跑前须 live 重算（SEE 口径终态后应为 729，未经 live 重算）。
8. **真实模型下的完整续跑未证**：HTTP 只证端点与状态机；续跑 run 100 本身是后续步骤（上限 500,000，已用 212,994 保留），不是本次任务。
9. **锁检查的两个机制缺陷**（见 §6）：自指误报（规则字面量）+ 测试数据字符串误报 + resume UPDATE 盲区。须另立项裁定检查器的作用域。
10. **RED 基底差异 1 项未查明原因**（见 §5.1）：`test_f9_auto_post_deploy_opens_human_task` 在并集环境里通过、在本轮基底上失败；已证实与派单版本无关（v79/v84 换 dispatch 同为 15/5），GREEN 105/105 已仲裁合并正确性。

## 8. 关键函数行号（合并后实测）

dispatch.py（8,407 行，5daf1154）：create_dispatch:454、N4 门:498、resume_dispatch:533、resume 门:591、T8 create:518–519、T8 resume:617–618、`_REF_PATH_RE`:4605、提及免责:4624、redo 脱敏:4771、redo 调用:7981/:7987/:7993、`_maf_ref_injection`:4955、`_codex_ref_block`:2310、`_t1_content_presence`:4330、`_t1_citation_check`:4662、`_t1_fallback_deliverable`:5709、`_last_review_feedback`:7106、`_fb_all` 拼装:7998、MAF 反馈拼入:8044。main.py resume 端点:614（`Depends(auth)`）。evolution.py `check_repair_locks`:1326、`check_dispatch_allowed`（N4 门契约）、`platform_snapshot`（快照）、`detect_orphaned_tasks`（孤儿检测）。

## 9. 交付文件

`~/workspace/one-os-debug/route-10/union-merge-v84-candidate/`
- `src/`（dispatch.py 5daf1154、evolution.py b32444c2、main.py dda1b9f5、db.py 9967f057、codex_client.py 5b44e0a1、oneos_patch.py 48a30edc、tests/ 8 个文件）
- `baseline/`（live v84 六个文件，md5 已核对）
- `scripts/rebase_union_v84.py`（机械复现，14/14 md5 全对）、`scripts/http_fixture_union_v84.py`、`scripts/http_start_union_v84.sh`（HTTP 验证夹具与启动脚本，端口 8171）
- 本报告 `UNION-MERGE-V84-20261206.md`（全文触发串原文出现 0 次，已 grep 核查）

生产未动（dispatch 仍 c537ca49，核实于恢复后）。未部署、未派单、未跑探针（HTTP 验证只在测试实例上用 fake-fused 桩）。下一步由柒定：先裁定 §6 的锁检查 MAIN 未通过与 §7 的残留，再部署。
