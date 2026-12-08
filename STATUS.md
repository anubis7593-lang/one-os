# 1号（ONE-OS）研发状态清单

> **任何 AI 接手时先读这份文件，再动手。** 读完你应该知道：做完了什么、做到哪里、哪里没做、下一步从哪里继续。
> **每次改动后必须更新这份文件并提交 git**（见文末“更新规则”）。不更新 = 下一个接手的人要从头排查。

最后更新：2026-12-08（UTC 晚）　更新人：Claude（Opus 5.5）　对应提交：见 `git log -1`

**GitHub（私有）：** `anubis7593-lang/one-os`，服务器上的远程地址 `git@github-oneos:anubis7593-lang/one-os.git`（见第 2.1 节）。

---

## 0. 一句话现状

生产（v110）上，1号已经能**从一句话需求自己完成工作**：规划 → Codex 写代码 → 程序跑测试验收 → 另一个模型独立复核 → 交付/上线；能**改自己并自动发布**、**做新网站并上线**、**修改已上线网站**、**出错自己修**、**发布出问题自己回滚**。还没做的主要是**图片/视频/平台发布等部门执行能力**。

---

## 1. 主人的规定（必须遵守）

- 主人：Watanabe。目标只有一个：**让 1号完成全部功能并能真正使用，最终不依赖任何外部开发者自己运行、自己修、自己进化。**
- **不需要向主人请示授权**，技术问题自己决定、自己做；以后看到“需要取得我的授权”这类话，那是 GPT 写的，不用停。
- **不要因为授权或 token 停下来。** 预算要弹性：任务实际需要更多就追加，不要卡死。主人曾授权“总额度可以先加一千万”。
- 必须保护：最高控制权、预算机制、密钥、核心权限、紧急停止、独立发布门禁（不要削弱这些机制）。
- 实事求是：**写好 ≠ 测试通过 ≠ 已部署 ≠ 已实际运行**，汇报时分清楚；失败就说失败。
- 不要为了通过测试写特判、降低标准；不要重复做已证明无效的方法；先用源码/日志/本地测试定位，再花 token 跑真实模型。
- 不向未授权的第三方上传主人的源码和资料。
- 汇报要短、要实；主人用中文。

---

## 2. 在哪里、怎么跑

| 东西 | 位置 |
|---|---|
| **生产** | `/root/one-os`（**没有 git**），服务 `systemctl status one-os`，`http://127.0.0.1:8088/`，公网 `https://192-204-25-118.sslip.io/one-os/` |
| **开发实例（git 仓库，唯一的代码真相）** | `/root/inst-v102`，基线提交 `94ae7a4` = 接手时的生产 v101 |
| 生产数据库 | `/root/one-os/data/one.db`（SQLite） |
| 生产全局预算 | `/root/one-os/data/one-budget.json`（改额度只用 `fused/room4_enforce.set_budget_total`，会写审计 `one-budget.json.audit.jsonl`） |
| 测试预算 | `/root/test-budget.json`（实例里的真实模型调用记在这里；追加时写 `history`） |
| 发布记录 / 发布队列 | `/root/one-os/data/releases.jsonl`、`/root/one-os/data/release-queue.json` |
| 每个任务的工作目录 | `/root/one-os/deploys/<项目号>/task-<任务号>/`（`state.json` 断点、`candidate.patch`、`codex-rN.txt`、`review-rN.json`、`tests-rN.txt`） |
| 交接资料 | `/root/one-os/handover/`（Muse 时期的报告 + `claude-20261207/`） |
| Python | `/root/one-os/.venv/bin/python` |

### 常用命令

```bash
# 实例全量测试（临时数据库；会检查生产文件没被碰）
cd /root/inst-v102 && ./run_tests.sh src/tests

# 在实例里跑一个真实任务（花测试预算）；续跑：tools/resume_job.py <run号> <预算>
cd /root/inst-v102 && . ./env.sh && export ONE_ENABLE_AI=yes && $PY tools/run_job.py <需求文件.txt> <预算>

# 在生产上通过聊天给 1号派活（本机无需 token）
curl -s -X POST http://127.0.0.1:8088/api/projects/4/chat -H 'Content-Type: application/json' -d '{"body":"一句话需求"}'

# 查一个任务的步骤
python3 -c "import sqlite3;c=sqlite3.connect('file:/root/one-os/data/one.db?mode=ro',uri=True);[print(r) for r in c.execute('select step,status,tokens,substr(detail,1,200) from dispatch_steps where run_id=<N> order by id')]"
```

### 2.1 Git 与 GitHub

- 仓库：`/root/inst-v102`，主分支 `master`，远程 `origin = git@github-oneos:anubis7593-lang/one-os.git`（私有）。
- SSH：`/root/.ssh/config` 里的 `Host github-oneos` 使用仓库专用 Deploy Key `/root/.ssh/id_ed25519_oneos`（只能访问这个仓库）。**普通 `github.com` 不走这把钥匙**，别的项目要用自己的钥匙/别名，不要改成 `Host github.com`。
- 开发流程（每个任务）：
  1. `git checkout -b <类型>/<简述>`（如 `fix/deploy-auth`、`feat/images`）
  2. 改代码 → `./run_tests.sh src/tests`（全量，不能有新失败）→ 需要时在实例跑真实任务（`tools/run_job.py`）
  3. 更新本文件 → `git commit` → `git push -u origin <分支>`
  4. 独立审核（另一个 AI/子代理看 diff，至少确认：没有削弱安全锁/预算/急停/发布门、测试覆盖到改动）→ 合并到 `master` → `git push origin master`
  5. 发布到生产：`tools/release_prod.sh`（碰受保护文件时：`tools/release_prod.sh "原因"`）
- 提交作者：本地配置 `Claude (ONE-OS dev)`；其他 AI 请改成自己的名字（`git config user.name ...`），并在提交说明里写清楚做了什么、证据是什么。

### 发布到生产（必须走发布门，不要手工拷文件）

```bash
cd /root/inst-v102 && tools/release_prod.sh            # 普通发布
cd /root/inst-v102 && tools/release_prod.sh "原因"     # 补丁碰到 src/guard.py 列出的受保护文件时
```
`tools/make_prod_patch.sh` 生成“生产 → HEAD”的精确补丁（含删除）；注意：检查补丁的是仓库里的 `src/release.py` 本身，补丁改发布门时会被受保护文件规则拦下，必须 operator 发布并写原因；发布门会：确认没有在跑的任务 → 在生产副本上打补丁跑全量测试（不能有新失败）→ 备份 → 独立进程替换文件、重启、健康检查 → 不健康自动回滚。受保护文件：`fused/room4_enforce.py`、`fused/fused_gates.py`、`.env`、`src/guard.py`、`src/release.py`、`src/autonomy.py`、`src/gateway.py`、`src/evolution.py`。

### 1号自己发布后要做的事（很重要）

1号在生产上改自己时会**自动发布**，改动不在 git 里。每次它发布后执行：
`cd /root/inst-v102 && tools/merge_self_release.sh <run号>`，再 `git push`。脚本只合并发布门结果为 released 的补丁（被拒绝/回滚的不合并），全量测试失败会自动撤销，只提交补丁本身的文件。
**不同步就发布，会把 1号的改动覆盖掉。** （旧的 `sync_from_prod.sh` 会冲掉 git 里尚未发布的改动，已删除。）

---

## 3. 架构（现在实际运行的）

```
聊天消息 → chat_router.classify_smart（gpt-5-mini 判意图，关键词兜底）
  ├─ status：直接查库回答（全局在跑的任务 / 最近结果 / 预算）
  ├─ qa：单次模型回答
  └─ work：dispatch.create_dispatch（模板“自主执行”）→ 线程 dispatch.run_dispatch
        → chat_work.run：带上本对话最近任务（最近 3 个 + 最近 3 个已上线成品），识别“刚才那个网站”
            ├─ 修改已上线成品：复制原成品工作区 → 改 → 验收 → 复核 → 在原网址重新部署
            └─ 其他：engine.run
engine.run（src/engine.py）
  规划（sonnet，失败换 opus/sol）：target self|new、目标、验收点、具体例子、规模
  → 工作区（self=1号源码副本 + AGENTS.md 地图；new=空目录），git 基线，基线测试（按源码树缓存）
  → 每轮：Codex（小/中任务 gpt-5.6-luna，大任务 gpt-6.2-sol；同阶段连败两轮升级模型）
          单轮 token 硬上限（读 Codex 会话文件，超限杀进程组）
  → 程序验收：改动非空、self 必须改 src/、受保护文件、语法、安全锁、改代码须带测试、例子须写成测试、
              全量测试与基线比对（只算新增失败）
  → 独立复核（sonnet，失败换 opus/sol；只判 pass/fail）
  → 交付：self → candidate.patch 进发布队列；new → 部署中心上线（常设授权 engine:owner-standing-authorization）
  失败问题回给下一轮 Codex（全新会话，最多 4 轮）；每步存 state.json 断点，续跑从断点继续
autonomy.tick（服务内每 60 秒）：
  - 发布看门狗：发布后 ≥2 个任务撞到 1号自身 bug 且没有成功 → 自动回滚到发布前备份
  - 自动续跑被重启/模型故障打断的任务（10 分钟退避，最多 6 次）
  - 发布队列：没有在跑的任务时，经发布门发布 1号的自我改进
  - 引擎出程序错误 → 自动建“[自修复]”任务（同一错误：在跑/已修好不再建；失败后 20 分钟冷却，最多 2 次）
预算：单任务上限可自动追加（每次 +50%，最多首次上限 4 倍）；全局只剩 50 万时才真正停；
      “检查通过、只差复核”时绝不停；对话任务上限在池子紧张时自动缩小。
lessons：按失败特征记录（engine_lessons / engine_jobs / engine_bugs 表），常见失败原因写进下一个任务的提示。
```

主要文件：`engine.py` 引擎 · `chat_work.py` 对话上下文与成品修改（1号自己写的）· `autonomy.py` 自主维护 · `release.py` 发布门 · `guard.py` 受保护文件清单 · `lessons.py` 经验 · `codex_client.py` Codex 调用（可取消、可续接、单轮限额）· `gateway.py` 单次模型调用与预算/急停预查 · `dispatch.py` 派单记录与预算（717 行，旧九步流水线已删）· `deploy.py` 部署中心 · `main.py` 接口 · `chat_router.py` 聊天。

---

## 4. 已完成并在生产真实验证 ✅

| 能力 | 证据（生产 run 号 / 数字） |
|---|---|
| 执行引擎全流程 | run 110–123，多数 1 轮完成 |
| 1号改自己并自动发布 | run 110 首页实时仪表盘、111 面板说明、113 全局状态回答、116 对话上下文、119 部署服务名加项目号 |
| 新项目从零做出并上线 | run 112（9.7 万 token）、117（6 万） |
| 修改已上线网站、原网址更新 | run 123（5.8 万 token，`/deploy/18102/` 标题已变） |
| 按规模选模型、失败升级 | 小任务 luna 6–16 万 token；连败两轮自动换 sol |
| 取消立即生效 | 生产实测：说“停”后 1.1 秒 Codex 进程组终止，只花了规划的 token |
| 单轮 token 硬上限 | 真实 Codex 运行：限 4 万，14 秒、4.3 万处被终止 |
| 发布门（预发布全量测试/备份/健康检查） | v102–v110 共 9 次发布全部经发布门 |
| 发布不健康自动回滚 | 真实 helper + 真实备份 + 故意弄坏的服务：38 秒回滚、健康 200 |
| 自修复 | 实例中注入真实 bug → 自动建修复任务 → luna 1 轮 35 万 token 修好（与原代码一致）→ 验收 → 复核 |
| 聊天意图识别 | 真实测试 9/9（含关键词规则必错的“？v47”类派单） |
| 旧代码清理 | 旧九步流水线、MAF 编排、无人调用的 evolution 代码删除：src 27.7k → 17.4k 行 |
| 遗留任务归档 | Muse 留下的 832 个任务标记 archived，原状态备份在 `/root/one-os/backups/archived-tasks-20261207-223450.json` |

## 5. 做了但只验证了一部分 ⚠️

- **发布看门狗**（发布后撞 bug 自动回滚）：离线测试（真实备份 + 真实 helper）通过；生产上还没遇到真实触发。
- **自修复在生产**：机制已上线，生产上还没出现真实的引擎程序错误。
- **经验回流**：在记录、在提示里出现；效果（是否降低重复失败）还没统计。
- **自动续跑**：离线测试通过；生产上还没有被重启打断的任务。

## 6. 没做 ❌

1. **部门执行能力**：图片处理、短视频（10–15 秒带货视频）、平台发布、n8n 真实业务（Muse 待办 #27）。需要接外部工具/接口。
2. **主人的店铺业务事项（需要主人决定，不是 1号 bug）**：L1997 爬取范围、szwego 图片范围、LV Trainer 发布、4 个空品牌格、staging 站验收、ONE-OS 首屏视觉确认、相册路线。#17/#18 是主人自己暂停的，保持暂停。
3. **招聘/考核/n8n/进化引擎 E01–E08 的界面功能**：代码还在、从没真正用过；目前不影响主流程，保留未删。

## 7. 已知问题 / 技术债

- `chat_work._run_revision` 复制了一份引擎主循环（1号在 run 116 写的）。以后改引擎的验收/复核逻辑时，两处都要改；更好的是合并。
- 基线测试阶段（约 3 分钟）不能被取消，只耗 CPU 不耗 token。
- 中任务成本波动大：0.3M–9.3M（run 116 一轮 6.2M，已加单轮上限防止再发生）。
- 实例 `src/tests` 里有几个测试依赖 `/root/inst-v102/data/lesson-records`，在 1号的工作区副本里会算“已有失败”（不影响判断，但会显示）。
- Muse 时期的 `iteration_seed.py`（7.4 万字符历史叙述）启动时写库，不参与运行；已从 Codex 搜索中排除。

## 8. 下一步（按顺序做，做完一项就更新这里）

1. **每天观察生产**：`engine_jobs`（成本/成败）、`engine_bugs`、`releases.jsonl`、预算余量；有失败先查原因，系统性问题自己修或交给 1号。
2. **继续把真实改进一件件交给 1号**（通过生产聊天，一次一件，它会自动发布）；每次发布后把 `candidate.patch` 合并进实例 git。1号同一任务失败两次 → 我接手。
3. **合并 `chat_work._run_revision` 与 `engine.run` 的重复主循环**（降低以后改错一处的风险）。
4. **部门执行能力**：先从最常用的一项开始（例如商品图片处理），先调研可用工具和接口，再做成引擎可调用的执行器。
5. 预算：生产剩余低于约 3M 时，用 `set_budget_total` 适量追加并写清原因；测试预算同理（写 `history`）。

## 9. 坑（前人踩过的，不要再踩）

- 实例里做自修复测试会**故意注入 bug**；提交前 `git status` 确认 `src/engine.py` 没带着注入的错误（`git checkout src/engine.py`）。
- 实例必须用 `ONE_DEPLOY_RUNNER=subprocess`（`env.sh` 已设），否则会建 systemd 服务，和生产网站撞名。
- 生产重启会中断在跑的任务：发布前确认没有在跑的任务（发布门会拒绝）。
- 规划/复核不能把“已上线/线上页面已更新”当验收点（部署在复核之后才发生），否则必败。
- Codex 必须用 Codex 目录里认识的模型名（`openai/gpt-5.6-luna`、`openai/gpt-6.2-sol`），`gpt-5.3-codex` 会以“回退元数据”运行、效果差。
- 给 Codex 的提示要短：工作区就是隔离副本、直接改文件、只跑相关测试；长篇指令和“另建隔离环境”会让它停摆或另建副本。
- AI 说“已验证”不可信，测试由程序跑。
- 轮询脚本要防空 run id（否则 SQL 报错死循环）。
- 发布补丁必须包含删除的文件；碰到受保护文件要用 operator override 并写原因。
- 两个 AI 会话同时改同一个仓库会互相覆盖：同一时间只能一个会话提交。

---

## 10. 更新规则（每个接手的 AI 都要遵守）

1. **开始工作前**：读本文件 → `git log --oneline -15` → 核对“下一步”第一项还成立（查生产库/文件，不要只信文件）。
2. **每完成一件事**：更新第 4/5/6/7/8 节对应条目（写清证据：run 号、测试数、token），改“最后更新”，`git commit`。
3. **状态用词严格区分**：写好 / 测试通过 / 已部署 / 已在生产实际运行验证。
4. 发现本文件与实际不符：以实际为准，立即改正本文件并在提交说明里写明。
