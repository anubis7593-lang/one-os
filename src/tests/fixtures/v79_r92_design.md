# LIVE PAGE v1 设计与实现说明（T2 第3轮）

## 基线与边界
- 执行轮次：第 3 次执行（本轮仅交付 DESIGN.md + 最终核对）。
- 本轮基线（驱动口径）：`src/static/app.js` md5 为 `9e2329eda8b545e1b033a6f3953a3e79`（已核对一致）。
- 代码边界：本轮不新增实现代码改动；仅补齐文档交付物 `DESIGN.md`，并核对前两轮落盘结果是否在场。
- 不覆盖范围：不改 `src/static/index.html`、不改样式、不改接口路径、不新增端点。

## 已落盘机制改动（第1轮在场核对）
目标文件：`src/static/app.js`

1. 渐进渲染接线（`load()` 内）
- `/overview` 返回后即 `render()`（前置票据检查）。
- 所选项目详情返回后即 `render()`（前置票据检查）。
- 其余数据调用完成后均继续 `render()`（前置票据检查）。
- 末尾保留原有 `render()`，且末尾 `render()` 前存在最终票据检查。

2. 自动刷新接线（文件末尾）
- 末尾存在定时器：`setInterval(load,30000);`
- 回调直接传 `load`，未包匿名函数。
- 定时器装配位置在 `load()` 外（文件末尾初始化区域），避免重复装配。

3. 票据仲裁兜底
- 末尾 `render()` 前存在最终检查：`if(ticket!==sequence)return;render()`。
- 作用：防止旧轮次在新轮次之后执行末尾渲染覆盖新数据。

## 测试接线（第2轮在场核对）
测试文件：`src/tests/test_live_page_app_js.py`

- 覆盖 TC1–TC5（源码级断言，不跑浏览器）：
  - TC1：首个早期 `render()` 时序位置（详情后、最后 await 前）。
  - TC2：`setInterval(load,30000)` 在场且仅一处。
  - TC3：`render()` 八页引用与面板函数定义保持在场。
  - TC4：末尾 `render()` 前紧邻票据检查，且定时器回调直接为 `load`。
  - TC5：除 `/overview` 与项目详情外其余 `api` 调用保持 `.catch(()=>null)`。

## 最终核对记录（本轮执行）
1. 磁盘门禁项在场
- 目标文件存在且 md5 已变更（相对 v69 pristine）。
- 测试文件在场：`src/tests/test_live_page_app_js.py`。
- 设计文档在场：`DESIGN.md`（本轮新增）。

2. grep 机制核对
- `setInterval(load,30000)`：在场且仅 1 处。
- `if(ticket!==sequence)return;render()}`：在 `load()` 末尾在场。

3. diff 形态（磁盘实测）
- 本轮新增文件：`DESIGN.md`（非空）。
- 本轮不改实现代码，符合第3轮“不得新增代码改动”的分工约束。

## 如何验证（执行说明）
- 源码级机制验证：由派单系统运行 `src/tests/test_live_page_app_js.py` 的 TC1–TC5。
- 部署后行为验证（父代理）：
  1) 仪表盘在 overview+详情后提前出现（非等待全部接口）；
  2) 页面每 30 秒自动触发一次 `load()`；
  3) 慢请求/重叠轮次下旧轮次不覆盖新轮次渲染。

## 未证实项（如实披露）
- 本轮未在浏览器端实测真实弱网、多标签页并发场景；该项需部署后由父代理复核。
- 本轮未自行运行 pytest（按指令由派单系统独立验证）。
