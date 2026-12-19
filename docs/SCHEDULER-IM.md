# 定时 / 事件任务接入 IM 通道

定时任务与事件触发任务共用调度引擎，运行结果可以推送到已配置的消息通道，也可以从 Telegram 等双向通道直接创建和管理定时任务。

## 一、结果推送到 IM

在「定时」页新建/编辑任务时，在「结果推送到 IM」区域选择：

- **推送目标**：具体平台 / Telegram 聊天，或「全部已启用推送通道」（`all`）
- **推送时机**：成功时、失败 / 超时 / 中断时（默认全选）
- **附带产物文件**：默认开启

保存到任务上的字段：

```json
"notify_targets": ["telegram:12345", "feishu"],
"notify_on": ["ok", "failed"],
"notify_files": true
```

- 目标格式：`feishu` / `dingtalk` / `wecom` / `discord` / `telegram:<chat_id>` / `telegram`（默认通知聊天）/ `all`
- 安静结果（`NO_REPLY`）、`skipped`、`quiet` 不推送
- 推送在后台任务里执行，网络慢或失败不会阻塞调度
- 失败 / 超时 / 中断通知带重试入口：
  - Telegram 内联按钮「🔁 重试」
  - 文字里有 `/retry <job_id>`，也可在 YoAi 定时任务页点「立即运行」

## 二、产物文件

- 定时任务运行时可以用 `schedule_write_artifact(name, content)` 生成文本产物（UTF-8，单文件 ≤2MB，每次最多 10 个）
- 产物写入 `<data_dir>/scheduler/artifacts/<job_id>/<run_id>/`，不触碰用户其他目录
- 运行记录 `RunRecord.artifacts` 保存清单，前端运行记录展示「产物：文件名」
- 推送文件能力：
  - **Telegram**：`sendDocument` 上传，单文件 ≤40MB
  - **Discord**：webhook multipart 上传，单文件 ≤8MB
  - **企业微信**：`upload_media` → `file` 消息，单文件 ≤20MB
  - **飞书 / 钉钉**：webhook 不支持文件直传，回退为文本内联预览（文本类 ≤50KB 取前 700 字，其余列出文件名）
- 如果任务还通过 `file_change_store` 记录了其他写入文件，运行结束后也会一并收集（最多 10 个）

## 三、IM 反向创建 / 管理定时任务

在 Telegram 等双向通道发送指令（群聊需 @ 机器人）：

```text
/schedule daily 09:00 汇总今天的目标
/schedule every 30m 检查服务状态
/schedule cron 30 9 * * 1-5 整理本周工作
/schedule once 2026-12-20 09:00 提醒我交作业
/schedule weekly 一,三,五@08:30 做计划
/jobs
/job run <id>
/job off <id>
/job on <id>
/job delete <id>
/retry <id>
/task <任务内容>
```

- `/schedule` 创建的任务自动把结果推回当前聊天（`notify_targets=["<platform>:<chat_id>"]`），默认成功和失败都推
- 只能由已授权用户操作
- 失败通知的「重试」按钮回调会检查授权后立即 `run_now`
- 其他指令：`/new`、`/stop`、`/status`、`/whoami`、`/help`

## 四、相关代码

- 调度模型与引擎：`src/yoai/scheduler/models.py`、`engine.py`、`host.py`
- IM 指令解析：`src/yoai/scheduler/im_commands.py`
- 调度工具（含 `schedule_create(..., notify=...)` 与 `schedule_write_artifact`）：`src/yoai/scheduler/tools.py`
- 通道统一出站：`src/yoai/channels/host.py` 的 `push()` / `notify_target_options()`
- 文件上传：`src/yoai/channels/transport.py`、`telegram.py`、`webhook.py`
- 前端：`apps/desktop-tauri/src/components/SchedulerPage.tsx`、`src/types/ipc.ts`