# YoAi v0.2.8 电脑操控真机基准报告

- 时间：2026-12-19 17:54 ~ 18:11（本地）
- 环境：Windows 11 本地桌面，YoAi 源码 `src/`（与 v0.2.8 同源码），分辨率 1707×1067
- 模型：`deepseek/deepseek-v4.1-flash-1214-free`（TokenRouter，用户当前配置）
- 视觉网关：未配置（`YOAI_VISION_MODEL` 为空，`vision_attachments` 恒为 0）
- 任务口径：`computer_task(perception="auto")`，`max_steps=8`，默认 `time_limit=100s`；画图任务另跑一轮 `240s`

## 结果

| 任务 | 感知模式 | 结果 | 步数 | 耗时 | token | 自校验 |
|---|---|---|---|---|---|---|
| notepad_save（单测试跑） | ondemand | 成功 | 3 | 33.6s | 11,840 | 通过：文件含“YoAi真实基准 2026” |
| notepad_save（全量轮） | ondemand | 超时 | 1 | 117.6s | 5,766 | 未通过：未生成文件 |
| explorer_rename | ondemand | 超时 | 1 | 127.5s | 5,752 | 未通过：未建目录 |
| calc_math | ondemand | 超时 | 1 | 120.2s | 5,603 | 未通过：界面未见 56088 |
| wait_delayed_notepad | realtime | 超时 | 1 | 125.1s | 5,857 | 未通过：剪贴板为空 |
| paint_drag_line（全量轮） | realtime | 超时 | 1 | 122.5s | 5,690 | 脚本校验 bug（已修） |
| paint_drag_line（240s 重跑） | realtime | 超时（实际拖拽完成） | 3 | 277.7s | 18,261 | 通过：真实 drag 执行 + 画面变化检测 |

全量轮 5 个任务合计 10 次模型调用、28,668 tokens，全部在“超过时间上限 100s”处停住，未出现崩溃、急停或权限错误。

## 观察

1. **控制链路本身可用**：试跑中记事本从打开、输入中文、另存为到写入指定路径全部一次通过；画图重跑第 3 步完成“坐标点击直线工具 → 从 (900,1000) 拖到 (1900,1000)”，动作后校验 `changed_pct≈1.3%`、`change_event=true`，实时模式（词命中：拖拽/画图/画布）与平滑拖拽均正常工作。
2. **主要瓶颈是模型网关延迟，不是电脑操作**：同一免费网关单次调用延迟在 6s ~ 100s+ 间波动（18:12 连续两次 45s 超时）。`_default_model_call` 固定 90s 超时、重试 1 次；`computer_task` 的 `time_limit_s` 只在轮次之间生效，一次慢调用直接耗尽整轮 100s 预算。因此全量轮每个任务只走完第 1 步就超时。
3. **元素引用失效复验按设计生效**：画图第 2 步模型点 `ref=e44`，因控件树已变化被拒绝（只执行 1/4 步）；模型下一步自行改用坐标恢复成功。代价是多烧 1 步，提示“失败原因/动作列表写入 trace”很有必要——目前只能靠基准脚本旁路抓 `computer_batch` 返回。
4. **省算力路径已验证**：普通任务（记事本/资源管理器/计算器）均判定为 `ondemand` 且 `vision_attachments=0`；实时任务才启动 0.12s 采样监视器并产生 `change_event`。由于未配置视觉角色，附图升维路径本轮没有真机验证。

## 建议下一步

1. 把模型调用超时与 `computer_task` 剩余时间绑定（并记录每轮模型耗时/错误到 trace），避免慢网关把任务预算一口气吃光。
2. 在 `step_record` 中记录动作名列表与 `computer_batch` 错误摘要，真机排障不用再外挂脚本。
3. 等网关恢复稳定后，用同一套 `tools/computer_bench.py` 复跑 explorer / calc / wait 三项（或给任务配置更快的评测模型），得到不受网关延迟污染的基线。
4. 配置视觉角色后再单独验证“需要看图时附图”的路径与 token 成本。

原始结果文件：`benchmarks/computer_bench_dev.json`、`benchmarks/computer_bench_0.2.8.json`、`benchmarks/computer_bench_paint.json`。