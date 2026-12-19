# v0.2.10 随包 Python 电脑操控冒烟

- 时间：2026-12-19 22:24 ~ 22:29
- 解释器：`apps/desktop-tauri/src-tauri/target/release/resources/python/python.exe`（Python 3.13.15）
- 包来源：`target/release/resources/python/Lib/site-packages/yoai`（确认 `yoai.__file__` 指向随包目录，且 `_attempt_count` 修复存在）
- 入口：复制 `tools/computer_bench.py` 到临时目录，避免其把仓库 `src/` 插入 `sys.path`；数据目录使用 `dist/output` 隔离副本
- 模型：`deepseek/deepseek-v4.1-flash-1214-free`

| 任务 | 结果 | 步数 | 耗时 | 调用 | token | 感知模式 | 自校验 |
|---|---|---:|---:|---:|---:|---|---|
| notepad_save | 通过 | 4 | 90.5s | 4 | 14,239 | ondemand | 文件内容 `YoAi真实基准 2026` |
| calc_math | 通过 | 2 | 67.3s | 2 | 5,819 | ondemand | 界面含 56088 |
| paint_drag_line | 通过 | 4 | 113.9s | 4 | 17,628 | realtime | drag=True |

**合计 3 项全通过（3/3），10 次模型调用、37,686 tokens、约 271.7s。** 发布包内的随包 Python 电脑操控链路与源码行为一致。