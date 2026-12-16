# ONE OS · 离线验收交接

核对基线：`master@6045f72`（交接 `a905ddd` 后 3 次提交）。本地候选分支 `fix/offline-deploy-preflight` 包含聊天附件修复 `c982a1f`。下列是验收条件，不是通过记录。交接时的生产版本、前端资源版本与 Git 提交号不可互相代替。

## 已实现、可离线测

1. **项目与岗位**：用两个临时项目切换、刷新，确认附件和草稿不串项目。核对六部门岗位映射；用模拟考核验证候选人和证据制作人不得自评。岗位存在不代表对应执行器可用。
2. **原任务恢复**：失败、预算停止或中断后，续跑保留项目号、运行号和累计用量；重复点击不再派单，已取消任务不重启。单独验证自动续跑退避与次数上限。
3. **自动化与部署**：用替身验证 n8n 未绑定、急停、余额不足时不执行，重复请求只执行一次。新站与修改已有站都检查发布授权；未授权或已撤销时不得部署。网站部署不等于社交平台发帖。
4. **媒体现状**：有附件收发、视频校验和抽帧。用样本检查大小限制、可读性和错误提示；抽帧成功不能证明生成短片。

## 需真实连接或补执行器

先在隔离环境复核一次真实中断恢复、独立复核与回滚记录，再用已授权的 n8n 测试工作流核对执行编号、状态和证据回写。招聘考核、E01–E08 的真实业务效果仍待验证。

图片、短视频和社交发布尚未完成端到端验收。接入后依次验证：一张再批量换景，检查旧鞋残影、颜色、标识、光影；生成 10–15 秒短片并下载复播；仅在指定平台的测试账号保存草稿、读回核对，重试不重复。不得把同屏展示当作真人上脚，或把草稿当作已发布。

## 需用户决定

确认业务范围、素材使用权限、测试账号、费用上限和正式发布范围；维持已暂停事项。先记录候选提交、测试通过／失败／跳过数及未测项，再决定是否上线。


## 这轮可交付（2026-12-15，未上线）

- 执行 `bash tools/test_offline.sh`。需要 Python 3.12、项目的 FastAPI 环境、pytest、httpx、Pillow 及 Node.js；可用 `ONE_TEST_DEPENDENCIES` 指向本地依赖目录。执行前不读取生产配置，脚本逐次建临时 HOME 和 SQLite。
- 已测：107 个 Python 用例均通过（另 6 个子用例不重复计数），8 个 Node 用例均通过。全部是白名单，**不是全仓库**；测试未访问用户模型、线上反代、真实 n8n 或外部平台。
- 生成新站和修改原站：未选网站自动部署时只留草稿和待授权记录，不启动任何预发布/生产服务；授权后才从第 1 步开始，实际发布前复核本次及原项目权限。聊天与派单面板均能从关联记录得到链接。1 号的正式自发布队列是另一条独立路径，测试项目不进该队列。
- 图片工具：最多 10 张依次换同一个背景，每张独立预览下载。商品图支持透明 PNG 或四边完整同一底色；背景须先是空景。只验证保留的完全不透明像素的解码后 RGB；半透明边缘和 ICC 色彩观感不做逐像素承诺。短片使用浏览器编码 10/15 秒竖屏原图，不生成真人试穿；iPhone 实机编码与保存未测。
- E02：补齐本地草稿、认证、门禁、按项目去重和回写证据。测试用合成工作流和真实本地路由，不自动启动 n8n、不把模拟标成真实发布。作为待接工作的起点，需要隔离 n8n 实例和明确的发布平台权限；没有这些条件不发布真实内容。

## Ultra 验收增量（未部署）

- 24 项清单中的 #20 和 #21 升为离线通过：新建与修订共用同一轮次循环，同时保留目标、提示词和授权差异；冷启动基线测试可由取消或急停真正终止进程，不把取消写成缓存或失败。新旧取消对照见 `src/tests/test_baseline_cancellation.py`，共享轮次断点见 `src/tests/test_shared_rounds.py`。
- `bash tools/test_offline.sh`：134 Python + 8 Node 全过；另 28 个 Python 子测试不重复计数。加入了真实 FastAPI 本地授权回归、E02 回包验证和图片蒙版。
- `bash tools/smoke_local_http.sh`：真本机 HTTP，页面和脚本 200；未认证项目列表 401；合成授权后正确项目 200。无生产和真实凭据。
- Chrome 用 `tools/qa_product_clip.html` 的两张合成图录制 10 秒 MP4（720×1280），格式保护通过后实际解码并播放。iPhone 与下载后重开仍没有验收。格式首部检查会拒绝明显坏文件，但不是完整逐帧验证。
- 基础图片工具增加可选黑白蒙版；使用同尺寸二值 PNG、白色修复、黑色不动；留干净的取样边。真实 FastAPI + 合成图测试了去掉标记旧物、不改变不透明商品像素和拒绝错误蒙版。不能自动识别旧鞋或准确还原被遮挡背景，#22 仍未完成。
- E02 草稿现在会校验返回结构，残缺和错误回包会记录失败；真实 n8n 实例、凭据绑定、导入和激活仍未验收。平台真实发布未做。

## 驾驶舱任务同步候选（本地 Chrome 验证，未部署）

- 首页、项目中心和任务调度前台每 10 秒读取任务状态；标签返回前台、网络恢复时主动重读。任务变更通知不包含项目或任务内容。项目页只更新数据区域，保留对话输入和打开的审核详情。
- 使用真实 FastAPI 与临时 SQLite，Chrome 实测任务 #9111 领取后变为工作中。后台标记完成后，项目页未刷新约 9.8 秒显示已验收。模拟接口断开时标为未同步并保留最后一次状态；恢复后立即跟上待审核，首页显示待审核 1，任务调度显示同一任务待审核。
- 这是本地前台检查，未做生产反代、实机切换网络、后台标签限流和长时间弱网的验收。没有更换首页美术稿、连接模型或操作真实任务。

### Task polling: slow requests and open history

- Baseline for this fix: local candidate `e72e717` (cumulative patch base: `6045f72`). No remote push, deployment, or model calls.
- Before: two timer ticks while a project read was unresolved produced six requests; a successful earlier reply could no longer update the page. An open history or focused control could also leave the displayed task stale while reporting "synced".
- Acceptance: run `bash tools/test_offline.sh` in the isolated environment. The project UI regression drives the actual app functions with a DOM/network stand-in: multiple ticks retain one read and one queued follow-up; a slow reply is applied, open history is kept and the page shows pending, closing history permits the next refresh to repaint, and history-only changes repaint too. The request uses a 30-second deadline.
- Scope: these are deterministic frontend regressions and local HTTP smoke tests, not hosted reverse-proxy, physical-network, or mobile browser acceptance. Next, verify one signed-in test project under the real isolated reverse proxy, with a deliberately slow reply and an open history panel.

### Loopback reverse proxy with an application path prefix

`bash tools/smoke_local_http.sh` runs a localhost reverse proxy at the synthetic
`/one/` mount and forwards trusted HTTPS scheme metadata to Uvicorn on loopback.
It exercises the real static files and API against a fresh test database.
Missing and incorrect tokens return 401 without exposing the synthetic record;
a correct token returns the record. A browser-style origin on a token-authenticated
synthetic write returned 403 before the fix and returns 201 after it; the smoke
also verifies that other origins still return 403. This did not access a hosted
test site, terminate real TLS, or verify the user's deployed proxy configuration.

### Isolation, media and draft hardening candidate (Dec 15)

- n8n replay keys and saved runs cannot change project/workflow ownership; local
  regressions do not call the configured n8n. This does not prove that a real n8n
  instance executes or reports back exactly once.
- Organization findings stay in the recruitment-owned tables and audit events.
  New exam and trial submissions reject a competing completion; historical
  records are not moved. For E01 and iteration history, select a confirmed
  archive via `ONE_ARCHIVE_PROJECT_ID` if applicable. With no archive selected,
  these views do not infer project #2. Retired and private titles are excluded.
- E07 requires a final approval of the current submission; E08 rejects a run
  that does not belong to the declared deployment target. Existing data is not
  rewritten. Linking an individual task to deployment evidence remains a
  separate acceptance step.
- Rollback regression uses temporary candidate files and a loopback health
  responder; no real service restarts. A separate proposal for guarding
  nonzero restart results is not in this candidate because the release gate
  is protected.
- Automatic background cleanup is opt-in for a single central subject on a
  simple background. Complex/uncertain images return an explicit rejection;
  use an empty reference scene or a hand-marked mask instead. This is not
  shoe recognition and cannot reconstruct unseen detail. The integrated
  image route uses synthetic fixtures to compare output with a known empty
  reference and verify that a busy scene is rejected.
- The browser product clip requires that a generated portrait video decode
  its first frame before enabling the download. Local synthetic Chrome sample:
  recorded MP4, 720 × 1280, approximately 10 seconds; real iPhone Safari and
  photorealistic on-foot generation are separate, unverified capabilities.
- Local social drafts use atomic project-scoped idempotency and return
  `local_draft`, never a platform receipt. A synthetic video and concurrent
  retries were exercised; no third-party upload, real post, or publishing
  authorization was involved.

### n8n trigger reservation (without real n8n)

The dedicated run trigger claims pending state in SQLite before making one
webhook request. Duplicate clicks do not send again; the emergency stop and
budgets are checked again after network preflight. A reply lost after a known
callback does not erase that result. Unknown delivery stays pending
verification instead of creating permission to resend. Tests include real
loopback HTTP with an n8n-protocol stand-in, plus controlled concurrent API
requests; they are not validation against a real n8n runtime or external service.

### Dispatch cancellation (real local worker; synthetic model outputs)

`src/tests/test_dispatch_asgi_chain.py` exercises the real ASGI dispatch
API, worker thread, SQLite, temporary Git workspace and generated ZIP. It
covers successful handoff, rejected review, invalid plan, and cancellation
or emergency stop at review return, ZIP packaging, deployment handoff, or
self-update queue entry. The unchanged implementation failed eight of the
same eleven cases. After the fix, new/changed side effects are blocked in
those cases; an already-committed ZIP is retained, an unstarted deploy is
retired. This does not withdraw a job already launched in another process,
cover separate revision deployment, or count as real model-chain or
production verification.

### Cockpit source merge and independent browser smoke

This candidate keeps the supplied navigation and cockpit styling while reading
the existing authenticated ONE OS dashboard APIs. The cockpit and
collaboration screens use the new layout; seven other destination modules
retain their current functionality under the shared shell. The three visual
demo entry screens are not authentication. Global totals use all applicable
tasks; current-project rows are bounded at 50. Daily usage gaps stay empty.

Independent Chrome, synthetic SQLite isolated preview: the second project's
task and conversation replaced the first project's data, without any old
conversation left in the panel; a stored state change updated accepted task
total from 3/6 to 4/6 without reload. A simulated 503 kept the last data with a
stale warning; a simulated 401 cleared private data. The 390px phone iframe
exhibited no horizontal document overflow and its navigation operated.
The sidebar reaches the collaboration view and the image module mounts
the local-only social draft UI. These checks did not publish a real draft,
test iPhone hardware, or use live/authenticated production data.

Follow-up `1926236`: the project and task interiors also use the supplied
style. Project search/filtering reports task acceptance, not deployment.
Independent Chrome checked the search list, switch to #911, review detail,
then switch to #912; a real SQLite fixture update made #9123 move from
running to review without reload and did not bring back a task from #911.
An isolated ASGI regression separately exercised a real task claim and
verified its history; production and external approval actions were not used.

A further product-image check on the four supplied private photos found
six explicit rejections (three target scenes × default/auto), no downloads
or assets. This is not a completed compositing job. The new optional reviewed
subject PNG mask is independent of scene repair: it is opt-in for a single
source image, caps the original alpha and does not alter opaque source RGB.
An ASGI regression exercises the two masks together, rejects malformed/wrong
inputs and confirms no database asset writes. Node DOM regressions ensure a
single product mask never silently applies to a batch. Accurate full shoe
segmentation and reconstruction of obscured complex scenes are still open.

Organization and knowledge follow-up: independent Chrome checked two actual
test holders for the technical post and their declared qualification text. It
then switched test projects; the current project's private note replaced the
previous private note, while shared knowledge remained visible. Search by a
word appearing only in the shared body selected that entry. An isolated ASGI
test also rejected a foreign private reference and persisted a shared one once;
no production employees, notes or references were changed. These views refresh
on entry/manual refresh, not by push.

Resource, control and operations follow-up: synthetic but real-backend Chrome
reads recorded cost entries, a rule marked pending, and a failed deployment
with its unresolved review note. Switching project removes the other project's
deployment record. Nine business views now have their own layout; this does
not turn the original art's simulated entries or invented server health into
features. Home/collaboration/project/task data refresh automatically subject
to stale/authorization checks; other pages refresh when entered or requested.

Both the explicit subject-mask upload and the local point-by-point outline use
the same API field. The editor never uploads the image or selects a subject
automatically, and does not export a mask without user confirmation. The
isolated cross-language test checks native Canvas-produced PNGs against the
Python decoder when that optional test environment is present. The standard
suite has no new native dependency.
