# YoAi 打包版真机基准报告（候选 v0.2.9 前验收）

- 时间：2026-12-19 21:20 ~ 21:32（本地）
- 环境：Windows 11 本地桌面；模型 `deepseek/deepseek-v4.1-flash-1214-free`（TokenRouter）；视觉未配置
- 启动口径：真实打包资源布局（Tauri release exe + `resources/runtime` + `resources/python` 内嵌解释器，移除开发机 `YOAI_PYTHON` 覆盖），每次使用 `dist/output` 的隔离副本；通过 WebView2 CDP 读取前端 `data-launch-ready="true"` 作为首屏可用时间
- 操作口径：`tools/computer_bench.py`，`computer_task(perception="auto")`，`max_steps=8`，`time_limit_s=120`，真实键鼠操作

## 打包版启动

| 轮次 | 首屏 ready |
|---|---|
| 1（冷启动） | 4215 ms |
| 2 | 1606 ms |
| 3 | 1316 ms |
| 中位数 | **1606 ms** |

说明：
- 对比直接运行 `dist\YoAi.exe` 时发现开发机 `YOAI_PYTHON` 指向源码 venv，会绕过随包 Python；真实安装包不受该环境变量影响。按真实打包资源布局、使用内嵌 Python 后，warm 启动约 1.3~1.6s，冷启动 4.2s，属于可接受范围。
- `dist\YoAi.exe` 便携目录本身只有旧 `runtime/`，没有 `python/`，所以便携副本仍依赖开发机 venv；正式发布/更新必须走安装包（含 `resources/python`）。

## 真机电脑操作基准

| 任务 | 结果 | 步数 | 耗时 | 调用次数 | token | 自校验 |
|---|---|---:|---:|---:|---:|---|
| notepad_save | 通过 | 5 | 83.4s | 5 | 27,809 | 文件含“YoAi真实基准 2026” |
| explorer_rename | 通过 | 5 | 80.9s | 5 | 26,235 | 已重命名为 yoai_bench_renamed |
| calc_math | 通过 | 3 | 43.1s | 3 | 10,584 | 界面含 56088 |
| wait_delayed_notepad | 失败（网关超时） | 6 | 120.8s | 5 | 19,362 | 剪贴板为空 |
| paint_drag_line | 通过 | 3 | 60.4s | 3 | 11,736 | drag=True, mode=realtime |

**汇总：5 个任务 4 个通过（verify_pass=4/5），共 21 次模型调用、95,726 tokens、约 388.5s。**
对比 v0.2.8 全量轮 0/5，本轮 4/5；唯一失败是免费网关在任务末段单次调用耗尽剩余预算（`模型调用超时：剩余时间预算不足`），不是电脑控制链路错误。

## 基准中暴露并已修复的问题

- 首跑 `notepad_save` 在第 1 次模型调用后报 `TypeError: int() argument ... not 'list'`：同步 failover 成功返回的 `meta["attempts"]` 是尝试记录列表，`computer_agent` 遥测把它当整数计数。
- 已加 `_attempt_count()` 兼容 int / 列表两种口径，并补回归测试；修复后复跑 notepad_save 通过。
- 原始结果：`benchmarks/computer_bench_0.2.9_notepad.json`、`benchmarks/computer_bench_0.2.9_rest.json`。

## 是否发布 v0.2.9

建议**可以发**：启动 warm 1.3~1.6s 可接受，电脑操控在免费慢网关下已从 0/5 提升到 4/5，且本轮发现的阻塞性遥测 bug 已修复。发布前需要：
1. 确认未提交的前端/runtime WIP 不混入本次 tag（当前工作区有大量未提交改动，需在干净提交上构建）。
2. 重新构建安装包（NSIS/MSI）并在新构建上复跑本报告的启动与 notepad/calc 冒烟。