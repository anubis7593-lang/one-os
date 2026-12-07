# v87 部署报告：MAF 客户端超时 300 秒 → 600 秒

- 部署时间：2026-12-06 06:27 CST（部署协调员，零 token）
- 批准：柒已批准方向（基于超时探针 ffbaed7d 的定性：超时是“慢”不是死——生产同款提示词 600 秒跑完，分析员 381 秒，completion 32,768 撞上限；吞吐约 86 token/秒；300 秒线切在耗时分布中间）
- 候选：`route-10/v87-timeout-600s-candidate/`，报告 `V87-TIMEOUT-600S-20261206.md`（76ab9498）；maf `843354e2`（1,529 行）、新测试 `test_v87_timeout.py`（f8e4e67f）
- 改动：maf.py 两处 `timeout=300.0` → `timeout=600.0`（单调用路径内联客户端 :312、`_make_client` :995）+ 3 行注释。健康检查 `timeout=120.0`、两处 `max_retries=0`、max_tokens 32,768、dispatch.py、main.py、T8、六锁规则均未动。

## 部署前

- 生产 v86：dispatch `52efba8d`、maf `69a45083`、main `2d8576f1`；MainPID 2054065，active，健康 200；知识 86、迭代 234；run 100 failed（564,758/3,201,268），0 running；生产剩余 1,933,256（used 20,066,744/22,000,000）
- 撞单核查：`subagent.list` direct + descendants，running 的只有本协调员；v87 候选协调员已完成，v86 部署+续跑协调员与观察员均已完成，无撞单
- 候选文件 md5 核实：maf `843354e2`、测试 `f8e4e67f`、报告 `76ab9498`，均与简报一致；diff 只有 maf.py 两处超时 + 新测试文件

## 备份

| 文件 | 字节 | md5 |
|---|---|---|
| `/root/one-os-backup-v87-20261206.tar.gz` | 42,786,241 | `46810cd6f5ae3e7122bbd781145293ac` |
| `/root/one-os/data/one.db.bak-v87-20261206` | 11,890,688 | `56b3d9e239d517d18d5246eaf459aefd` |
| `/root/one-budget.json.bak-v87-20261206` | — | `73ed62bdfddfc7e87b055ddadd7de329` |

注：tar 一次成功（exit 0），DB bak 用 sqlite3 backup API 一致性快照。

## 部署

- 传输：tar 经 ssh stdin 重定向（scp 已坏），2 个文件落盘 `/tmp/v87-staging`，md5 与候选逐个一致
- 拷入 `/root/one-os/src/`：maf `843354e2`（1,529 行）、新测试文件 `test_v87_timeout.py`（`f8e4e67f`），拷完当场 md5 核对全部一致
- `app.js?v=86` → `?v=87`（`src/static/index.html`）
- 重启前再次确认：无在途 run、无 running/review 任务、run 100 仍 failed；无生产派单进程（仅一条 Dec 02 的 route07-resume 测试实例 uvicorn，端口 8125，与生产 8088 无关）
- 重启：MainPID 2054065 → **2081351**，active，健康 200；生产 md5 复核 maf `843354e2`、dispatch `52efba8d`、main `2d8576f1`；run 100 仍 failed（564,758），runs 总数仍 100（未新建 run）

## 线上验证

- 生产 maf.py：`timeout=300.0` 计 0 次、`timeout=600.0` 计 2 次（:312、:995）、`timeout=120.0` 计 1 次；两处改动行均带 `max_retries=0`
- `_make_client` 构造出的客户端超时 **600.0**、max_retries 0（只构造，不发真实调用）
- 知识同步：知识 **87** + 迭代 **235**（`v87 超时 300→600 秒部署`，done）

## 残留

- v87 只解决“调用本身总超时”，**不解决短板 (i)**：TC3-2a/2b 逐字断言仍缺，根因是材料注入截断 660 字符/文件（决定 6.1 要求桥接在下次续跑前修掉）
- 下次续跑前置条件仍是两项都就位（v87 上线 + 注入截断修掉），否则第四次续跑仍会死在 quality
- 600 秒的代价：真正卡死的调用要等满 600 秒才失败（原来 300 秒）；预留记账不变
- T8 自动抬预算仍开两处（create 与 resume，未动）
- 21 笔超时预留 1,913,714 继续 pending（uncertain、metered 0），未结算、未手改；核销与否由用户决定
- run 100 仍 failed（564,758/3,201,268），任务 907 blocked（quality），908 ready，909–915 pending；零候选

## 下一步

注入截断修复与下次续跑顺序由程序总协调员 / watchdog 轮次定夺；不盲目再续跑。
