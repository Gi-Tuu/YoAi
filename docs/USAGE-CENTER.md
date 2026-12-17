# 运行观察与成本中心（v0.2.0）

YoAi 桌面端左栏「会话与任务 → 用量」进入，设置 →「模型」也可跳转。全部数据来自本机，不访问网络、不上传。

## 数据来源

- `runs/usage.jsonl`：runtime 每轮结束追加的一行用量记录，含 `run_id / task_id / session_id / session_name / model_id / status / duration_ms / prompt_tokens / completion_tokens / total_tokens / model_calls / tool_calls / tool_duration_ms / tool_failures / final_chars / ts`。
- `audit/security.jsonl`：工具调用、工具结果与审批审计。旧版 usage 记录缺少 `tool_calls` / `tool_failures` 时按 `run_id` 从审计日志补齐；工具耗时仅新记录提供。
- `config.json`：`usage_daily_token_budget` 保存每日 token 预算（0 或缺失表示不启用）。

## 页面内容

- **时间窗口**：今日 / 近 7 天 / 近 30 天 / 全部；展示 token（输入/输出）、模型调用、工具调用与耗时、失败率、平均耗时、会话/模型数。
- **每日 token 预算**：设上限后展示用量条；达到 80% 提示「接近上限」，100% 提示「已超出」；支持快捷档位与关闭。
- **费用估算**：手动填写每百万 token 的输入/输出单价，按当前窗口 token 估算；单价保存在浏览器本地 `localStorage`，只作估算，不自动扣款。
- **近 14 天 token 柱状图**：按本地日期聚合，悬停显示当日 token / 轮次 / 工具调用。
- **模型分布 / 会话摘要 / 最近运行**：按模型、会话、单轮分别汇总；点击会话名可跳回对应会话。
- **工具与审批**：近 7 天工具调用、工具结果、审批次数、被拒绝次数与工具调用排行。

## 接口（runtime 协议）

- 前端 → runtime：`{"v":1,"type":"usage.get"}`、`{"v":1,"type":"usage.set_budget","daily_token_limit":500000}`
- runtime → 前端：`{"v":1,"type":"usage.state","report":{...}}`

统计逻辑在 `src/yoai/usage_stats.py`，接口测试在 `tests/test_usage_stats.py` 与 `tests/test_tauri_runtime.py`，界面测试在 `apps/desktop-tauri/tests/usage-page.test.tsx`。

## 旧记录说明

旧版本运行记录没有模型调用数和工具耗时字段，页面按 0 显示；升级后的新运行开始记录这些字段。审计日志中工具调用次数仍会为旧记录补齐。