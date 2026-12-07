# v88 部署报告：MAF ref/ 行号定向窗口——材料注入截断修掉

- 部署时间：2026-12-06 07:00 CST（部署协调员，零 token）
- 批准：柒已亲手验证候选、已裁定可部署，版本槽定为 88（v87 之后下一顺位）
- 候选：`route-10/v88-truncation-fix-candidate/`，报告 `V88-TRUNCATION-FIX-20261206.md`（e1f58cad）；dispatch `ed932ec7`（8,535 行，+123 行）、新测试 `test_v88_truncation_fix.py`（c9f23eb3，8 个）、夹具 `tests/fixtures/run100-resume3/`（真实续跑指令 + 25 个 ref/ 文件）
- 改动：dispatch.py `_maf_ref_block` 行号窗口逻辑 + docstring（diff 全文 158 行，全部落在:5132–:5319 区间；135 行新增、12 行删除）。门禁口径、T8、六锁规则、预算、权限、密钥、maf.py、main.py、evolution.py 均未动。

## 部署前

- 生产 v87：dispatch `52efba8d`（8,412 行）、maf `843354e2`、main `2d8576f1`；MainPID 2081351，active，健康 200；知识 87、迭代 235；run 100 failed（564,758/3,201,268），0 running；无 running/review 任务；生产剩余 1,933,256（used 20,066,744/22,000,000），pending 25 笔
- 撞单核查：`subagent.list` direct + descendants，running 的只有本协调员；v88 候选协调员 98d5d1e9、v87 部署协调员 834a093e 均已完成，无撞单
- 候选文件 md5 核实：报告 `e1f58cad`、dispatch `ed932ec7`、测试 `c9f23eb3`、夹具关键 md5（指令 `5ae1a1ee`、ANALYST `f095e241`、REVIEWER `6492d32a`）均与简报/候选报告一致；候选树内 maf/main/evolution 与生产 v87 md5 完全一致（只改 dispatch.py）

## 备份

| 文件 | 字节 | md5 |
|---|---|---|
| `/root/one-os-backup-v88-20261206.tar.gz` | 47,815,673 | `d98c078aa71eafb0a1f3adff441f650c` |
| `/root/one-os/data/one.db.bak-v88-20261206` | 11,890,688 | `46888072b2322139b3264b5b117ad4a3` |
| `/root/one-budget.json.bak-v88-20261206` | — | `73ed62bdfddfc7e87b055ddadd7de329`（与生产预算文件 md5 一致） |

注：tar 三次均因 live 数据目录瞬时文件变化退 1（`one-os/data: file changed as we read it`，服务运行中写瞬时文件，目录 mtime 移动；与 v86 首次同类现象）。最终包已验证：`tar -tzf` 通过（5,228 条），包内 `one-os/src/dispatch.py` md5 = 生产 v87 的 `52efba8d`，回滚用 src 完好；DB 一致性快照另有 sqlite3 backup API 的.bak（46888072）。预算文件未动。

## 部署

- 传输：staging tar（28 个文件）经 ssh stdin 重定向（scp 已坏），落盘 `/tmp/v88-staging`，tar md5 `b5c630c7` 与本地一致，文件逐个 md5 核对无误
- 拷入 `/root/one-os/src/`（逐个写明目标文件名）：dispatch `ed932ec7`（8,535 行）、新测试文件 `test_v88_truncation_fix.py`（`c9f23eb3`）、夹具 `tests/fixtures/run100-resume3/` 26 个文件（指令 + 25 个 ref/），拷完当场 md5 核对全部一致
- `app.js?v=87` → `?v=88`（`src/static/index.html`）
- 重启前再次确认：无在途 run、无 running/review 任务、run 100 仍 failed；无生产派单进程（仅 Dec 01/02 的测试实例 uvicorn，与生产 8088 无关）
- 重启：MainPID 2081351 → **2101008**，active，健康 200；生产 md5 复核 dispatch `ed932ec7`、maf `843354e2`、main `2d8576f1`；run 100 仍 failed（564,758），runs 总数仍 100（未新建 run）

## 线上验证

- 已部署生产代码上新测试 **8/8 通过**（`src/tests/test_v88_truncation_fix.py`，从 `/root/one-os` 根目录实跑，0.21 秒；含真实指令 + 真实 ref/ 下 10 行非空目标行进入 head 块）
- 生产 dispatch.py：``计 4 次；`_maf_ref_line_ranges`:5147、`_maf_ref_window_section`:5180
- 预算未变：used 20,066,744、剩余 1,933,256、pending 25 笔
- 知识同步：知识 **88** + 迭代 **236**（`v88 MAF ref/ 行号定向窗口部署`，done；sync 脚本 `sync_knowledge_v88.py`，材料 `v88-title.txt` / `v88-body.txt` / `v88-seed.json`）

## 残留

- v88 只解决“材料注入截断致目标行看不见”，**不解决复核员“续写而非复核”**（另有排查结论，修复方向待定）与短板 (i) 的其余部分
- 下次续跑前置两项均已就位（v87 上线 + 注入截断修掉），但续跑本身不在本次任务内；run 100 第四次续跑顺序由程序总协调员 / watchdog 轮次定夺，不盲目再续跑
- T8 自动抬预算仍开两处（create、resume，未动）
- 21 笔超时预留 1,913,714 继续 pending（uncertain、metered 0），不结算、不手改；核销与否由用户决定
- run 100 仍 failed（564,758/3,201,268），任务 907 blocked（quality），908 ready，909–915 pending；零候选

## 下一步

续跑 run 100（项目 104）由程序总协调员 / 下一 watchdog 轮次（06:30）定夺；本协调员任务到此结束，不续跑、不派观察员。
