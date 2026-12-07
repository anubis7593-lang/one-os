# v89 部署报告：截断续写三档锚点合并 + 续写终稿重新复核闭环

- 部署时间：2026-12-06 09:10 CST（部署协调员，零 token）
- 批准：柒已亲手验证候选、已裁定可部署，版本槽定为 89（v88 之后下一顺位）；开放项 3 按柒裁定：复核结论“不通过”只记录、不拦提交，`_MAF_REVIEWER_GATE_ENABLED` 保持默认关
- 候选：`route-10/v89-truncation-continuation-candidate/`，报告 `V89-TRUNCATION-CONTINUATION-20261206.md`（ab408db3）；dispatch `9d10a6c9`（8,836 行，+301 行净增，基底 v88 `ed932ec7`）、maf `843354e2`、main `2d8576f1`、evolution `b32444c2` 均未动；新测试 `test_v89_truncation_continuation.py`（2daf7560，22 个）、更新后的 `test_v81_reasoning_fix.py`（57458626，仅两处 mock）、夹具 `tests/fixtures/run100-resume4/`（5 个文件）
- 改动：dispatch.py 三档锚点合并（breakpoint → long → suffix → 直接拼接）+ 自检 (d) 锚点限定 + 复核闭环（合并成功后重审终稿，4096 token，最多 2 次调用）+ 六项报告误报修复与落盘 + TC 门禁（延期段不计分、引用感知切分）。门禁口径、T8、六锁规则、预算、权限、密钥、maf.py、main.py、evolution.py 均未动。

## 部署前

- 生产 v88：dispatch `ed932ec7`（8,535 行）、maf `843354e2`、main `2d8576f1`、evolution `b32444c2`；MainPID 2101008，active，健康 200；知识 88、迭代 236；run 100 failed（908,176/1,500,000），0 running；无 running/review 任务；生产预算 used 20,514,072、剩余 1,485,928
- 撞单核查：`subagent.list` direct + descendants，running 的只有本协调员；v89 候选协调员 8403ed7f 已完成，无撞单
- 候选文件 md5 核实：dispatch `9d10a6c9`、新测试 `2daf7560`、v81 `57458626`、夹具 5 个 md5（r3.json `5b6daab2`、r3-analyst `d1f69e7d`、r3-continuation `eca31f4b`、r2-continuation `a8af0a28`、r3-reviewer `2a79b3db`）均与简报/候选报告一致；base-v88 dispatch = 生产 v88 的 `ed932ec7`；v81 diff 仅两处 mock（与报告一致）；夹具 diff 仅新增 run100-resume4；候选树内 maf/main/evolution 与生产 v88 md5 完全一致（只改 dispatch.py）

## 备份

| 文件 | 字节 | md5 |
|---|---|---|
| `/root/one-os-backup-v89-20261206.tar.gz` | 48,541,893 | `5506ce2d27f275b424ec618ca761c1a9` |
| `/root/one-os/data/one.db.bak-v89-20261206` | 11,952,128 | `7df83d350b59a9a401636d276ced830b` |
| `/root/one-budget.json.bak-v89-20261206` | — | `99c073236b4cc4d31ea1ec31d7dee0e5`（与生产预算文件 md5 一致） |

注：tar 第一次因 live 数据目录瞬时文件变化退 1（`one-os/data: file changed as we read it`，与 v86/v88 同类已知现象），第二次干净。最终包已验证：`tar -tzf` 通过，包内 `one-os/src/dispatch.py` md5 = 生产 v88 的 `ed932ec7`，回滚用 src 完好；DB bak 经 sqlite3 backup API 制作，integrity ok，runs 100，run 100 failed 908,176；预算文件未动。

## 部署

- 传输：staging tar（8 个文件）经 ssh stdin 重定向（scp 已坏），落盘 `/tmp/v89-staging`，tar md5 `0fffede2`，文件逐个 md5 核对无误
- 拷入 `/root/one-os/src/`（逐个写明目标文件名）：dispatch `9d10a6c9`（8,836 行）、新测试文件 `test_v89_truncation_continuation.py`（`2daf7560`）、更新后的 `test_v81_reasoning_fix.py`（`57458626`）、夹具 `tests/fixtures/run100-resume4/` 5 个文件，拷完当场 md5 核对全部一致；新符号就位：`_maf_merge_continuation`、`_MAF_REREVIEW_MAX_TOKENS`、`_T1_TC_DEFER_MARKERS`
- `app.js?v=88` → `?v=89`（`src/static/index.html`）
- 重启前再次确认：无在途 run、无 running/review 任务、run 100 仍 failed（908,176）；无生产派单进程（仅 Dec 01/02 的测试实例 uvicorn，与生产 8088 无关）
- 重启：MainPID 2101008 → **2168738**，active，健康 200；生产 md5 复核 dispatch `9d10a6c9`、maf `843354e2`、main `2d8576f1`、evolution `b32444c2`；run 100 仍 failed（908,176），runs 总数仍 100（未新建 run）

## 线上验证

- 已部署生产代码上新测试 **22/22 通过**（`src/tests/test_v89_truncation_continuation.py`，从 `/root/one-os` 根目录实跑，0.56 秒）
- v81 测试 **19/19 通过**（`src/tests/test_v81_reasoning_fix.py`，0.38 秒）
- 预算未变：used 20,514,072、剩余 1,485,928
- 知识同步：知识 **89** + 迭代 **237**（`v89 截断续写三档锚点合并 + 续写终稿重新复核闭环部署`，done；sync 脚本 `sync_knowledge_v89.py`，材料 `v89-title.txt` / `v89-body.txt` / `v89-seed.json`）

## 残留

- v89 只解决截断续写合并与复核闭环 + 六项误报 + TC 门禁；**不解决** r1 的 curl 28（续写调用之外的网络失败，不在本轮范围）、“承诺改写”检查器（未实现，留给柒决定）、r2 真实原稿不可恢复（测试原稿为合成，按生产签名构造）
- 复核结论“不通过”只记录、不拦提交（柒裁定，`_MAF_REVIEWER_GATE_ENABLED` 默认关）；复核本身必做，失败即本轮失败
- T8 自动抬预算仍开两处（create、resume，未动）
- 超时预留继续 pending，不结算、不手改；核销与否由用户决定
- run 100 仍 failed（908,176/1,500,000），任务 907 blocked（quality），908 ready，909–915 pending；零候选

## 下一步

续跑 run 100（项目 104，第五次）由程序总协调员 / 下一 watchdog 轮次定夺，不盲目再续跑；本协调员任务到此结束，不续跑、不派观察员。
