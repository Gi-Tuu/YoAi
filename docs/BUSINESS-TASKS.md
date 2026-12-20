# 业务任务中心（业务工作流）

YoAi 的业务任务不是"一次对话"，而是一条可验收、可重试、可交付的业务链：
输入材料 → 按依赖执行步骤 → 人工确认 → 生成产物 → 可选 IM 推送 → 完成后归档到知识库。

当前版本（0.2.15 开发线）提供内置样板链「会议纪要跟进」、通用「自定义业务任务」，以及可扩展的用户自定义业务模板。

## 1. 内置模板

### 会议纪要跟进（`meeting_followup`）

1. **提取行动项**（`extract_actions`，需要人工确认）：只从纪要中提取明确信息，输出 Markdown 表格并保存 `行动项清单.md`。
2. **生成行动项跟进表**（`build_followup_table`）：依赖第 1 步，保存 `行动项跟进表.csv` 与 `行动项跟进表.md`。
3. **生成跟进提醒**（`reminder_and_summary`）：依赖第 2 步，保存 `跟进提醒.md`。

必填输入：会议纪要 / 转写文本（`transcript`）。可选输入：会议主题、参会人、默认截止时间。

### 自定义业务任务（`custom`）

单步 `execute`：按目标、补充材料、验收标准完成一次性整理/分析/报告，保存 `业务任务结果.md`（需要表格时另存 `.csv`）。必填输入：任务目标（`goal`）。

### 自定义业务模板

- 在业务页面「模板管理」中新建、复制内置模板、编辑或删除自定义模板；内置模板只读、不可覆盖或删除。
- 模板结构：名称、一句话说明、描述、输入字段（`key/label/type/required/placeholder`，键名需小写字母开头，最多 20 个）与 1–20 个执行步骤；步骤支持标题、指令、验收标准、`depends_on`、人工确认、额外允许工具。
- 步骤指令与验收标准可用 `{{字段key}}` 引用任务输入，执行时自动替换为对应值（单值最多 4000 字）。
- 自定义模板保存在 `<data_dir>/business/templates/<id>.json`；被任务引用时拒绝删除，需先删除或改换对应任务。
- 模板通过 `business.template_save` / `business.template_delete` 管理，状态推送的 `templates` 同时包含内置与自定义模板。

## 2. 任务模型

- 任务状态：`draft`（草稿）→ `queued`（排队）→ `running`（执行中）→ `waiting_approval`（待确认）→ `completed` / `failed` / `cancelled`。
- 步骤状态：`pending` / `running` / `waiting_approval` / `completed` / `failed` / `skipped`；支持 `depends_on`、DAG 环检测、每步 `requires_approval`、`acceptance`、`allowed_tools`、`attempt`、`logs`。
- 失败原因 `reason_code`：如 `agent_error`、`empty_output`、`agent_incomplete`、`approval_rejected`、`cancelled`、`interrupted`、`dependency_blocked`、`internal_error`。
- 任务保留最近 20 次运行记录（`runs`，每条带 `trigger` 与中文 `trigger_label`）、最多 40 个产物引用、每步最近 80 条日志。
- 自动重试配置：`retry_max`（0–5）、`retry_backoff_s`（5–3600 秒）；运行态 `retry_state` 记录 `{attempt, max, next_retry_at, delay_s, reason_code}`。

## 3. 执行与人工确认

- 业务任务在专用会话「💼 业务任务」中串行执行，不会切换用户当前会话，也不会和普通聊天抢占。
- 每一步开始前清空上下文窗口（`RunWindowMemory`），提示词只带任务目标、验收标准、输入材料、已完成步骤摘要和当前步骤要求。
- 每步运行前锁定为无人值守白名单策略：只读工具 + `business_write_artifact`；`business_create` / `business_run` / `business_approve` 等永远不会在无人值守模式放行。
- 步骤写出的最终回答自动保存为 `<序号>_<步骤标题>.md`，保证任何成功步骤都有可回溯交付物。
- 遇到 `requires_approval` 步骤，产出结果后停在 `waiting_approval`，推送（若配置）并等待业务页面确认：
  - 确认并继续：记录审批人/备注，从下一步继续，已完成步骤不重跑；
  - 驳回并停止：任务置 `failed`，`reason_code=approval_rejected`，保留现场和产物。
- 失败/取消后「从断点重试」：`attempt` 递增，从首个未完成步骤继续；已完成步骤不重复执行。
- 「重新运行」：清空步骤输出、产物与审批记录，整链重跑。
- 失败自动重试：仅 `agent_error` / `empty_output` / `agent_*` 等可恢复失败自动安排重试；`approval_rejected`、`dependency_blocked`、`internal_error`、`cancelled`、`interrupted` 不自动重试。退避时间为 `retry_backoff_s × 2^(attempt-1)`（封顶 3600 秒），到期后以 `auto_retry` 来源从断点续跑；重试成功或进入待确认时清空 `retry_state`，耗尽后保留失败状态等待人工处理。
- 执行优先队列：人工审批续跑（`approval`）优先于手动/智能体/手动重试/IM/测试触发，其后是定时与自动重试，事件触发最低；同优先级保持先进先出，队列上限 100 个。
- 进程退出时正在运行/排队的任务在下次启动时标记为 `failed/interrupted`，运行记录同步收尾。

## 4. 产物与归档

- 产物目录：`<data_dir>/business/artifacts/<task_id>/<run_id>/`。
- `business_write_artifact(name, content)` 仅运行期有效；只接受纯文件名，单文件上限 2MB，一次运行最多约 10 个工具产物。
- 业务页面可打开产物（仅限当前任务产物目录内且登记过的文件）或复制路径。
- 任务全部步骤完成后，自动归档/更新一条知识库条目「业务任务 · <标题>」，来源 `source=business`，标签包含「业务任务」与模板名；有项目归属时写入项目作用域，否则写入全局作用域。

## 5. IM 推送

- 每个任务可配置 `notify_targets`（如 `telegram:<chat_id>`、`feishu`、`dingtalk`、`wecom`、`discord`）与 `notify_on`（`completed` / `waiting_approval` / `failed`），以及 `notify_files`。
- 通知标题包含任务状态、标题、模板、进度、最后步骤摘要；完成时最多附带 5 个产物文件；待确认/失败通知包含下一步操作提示。
- 业务页面支持手动「推送到 IM」（重发当前状态），不依赖 `notify_on`。
- 待确认通知会附带 `approval: {task_id, step_id, title}`；支持内联按钮的渠道（如 Telegram）发送「✅ 批准继续 / ❌ 驳回停止」按钮，回调数据为 `bab:<task_id>:1|0`，经统一 `business_approval` 动作鉴权后调用 `approve`（备注「IM 按钮确认」）。
- `/biz` 支持列表；`/biz show <id>`（别名 `detail / 详情 / 查看`）输出状态、进度、触发方式、待确认摘要、自动重试进度、错误原因、产物与可用指令。

## 6. 定时 / 事件触发

业务任务的 `trigger` 支持三类：`manual`（手动 / 智能体调用）、`schedule`（定时）、`event`（事件）。触发规则随任务落盘，运行态（`next_fire_at`、`last_fired_at`、`last_result`、`last_error`、`last_skip_at`、`last_skip_reason`、`last_source`）保存在 `task.trigger` 内。

- **定时触发**：复用调度器 `yoai.scheduler.models.Trigger` 与 `next_fire_time`，支持 `once / interval（≥300 秒）/ daily / weekly / cron` 与 `tz`；不写入调度器 `jobs.json`，由业务模块每 30 秒（`tick_s`）检查一次。
  - `misfire=run_once` 补跑一次；`misfire=skip` 在错过超过 5 分钟后跳过并记录原因。
  - 到点时任务仍在排队/运行/等待人工确认，会跳过本次并推进下一次，记录 `last_skip_reason`。
  - 一次性触发成功后清空下次时间，不会重复执行；暂停状态不计算下次时间。
- **事件触发**：支持 `app_started / goal_created / goal_status_changed / goal_stale / business_task_completed / business_task_failed / business_task_waiting_approval / im_message`。
  - 目标事件通过 `yoai.goals.add_goal_listener` 订阅并线程安全地投递回业务事件循环；业务任务自己改目标且忙碌时不会自触发。
  - 业务任务生命周期会自动发出完成、失败、待确认事件，可用于「任务完成后触发下游任务」。
  - 事件链深度上限为 5，`source_task_id` 防止任务自己触发自己。
  - `im_message` 支持 `platform / chat_type / chat_id / contains` 条件，`contains` 为大小写不敏感子串匹配。
- **IM 指令**：已授权的非斜杠普通文本会在入队前触发 `im_message` 事件；斜杠指令不触发。`/biz` 可查看任务，`/biz run|approve|reject|retry|cancel <id>` 可远程管理业务任务（id 支持唯一前缀或标题片段）。
- **前端**：新建/编辑弹窗支持选择手动 / 定时 / 事件并配置对应参数，可点击「预览下次触发」调用 `business.trigger_preview` 校验规则并显示下次触发时间，同时配置自动重试次数与退避基数；详情展示触发摘要、下次触发、最近触发结果、跳过/出错原因、自动重试计划，并可暂停/启用自动触发、对定时/事件任务执行「测试触发」（`business.trigger_test`，以 `test` 来源入队）。
- 安全：定时与事件自动入队仍走业务任务既有的无人值守权限白名单、人工确认门、产物归档与 IM 通知链路。

## 7. 权限与数据

- 数据目录：`<data_dir>/business/`
  - `tasks/<task_id>.json`：原子写（临时文件 + fsync + `os.replace`），损坏 JSON 改名为 `.corrupt` 后跳过；
  - `artifacts/<task_id>/<run_id>/`：产物；
  - `templates/<template_id>.json`：自定义业务模板；
  - `meta.json`：专用会话 ID。
- 删除任务会同时清理任务文件与 `artifacts/<task_id>/` 目录（需两步确认；运行/排队中不能删除）。
- 环境变量 `YOAI_BUSINESS=0` 可关闭业务任务模块。
- 业务会话不能移入项目，也不能修改权限档位（固定无人值守白名单）。

## 8. 对智能体暴露的工具

| 工具 | 作用 | 权限 |
| --- | --- | --- |
| `business_list` | 列任务与进度 | 只读，可进无人值守白名单 |
| `business_get` | 查看任务详情、步骤摘要、产物 | 只读 |
| `business_templates` | 查模板与输入字段 | 只读 |
| `business_create` | 按模板创建草稿 | 需确认，无人值守永不放行 |
| `business_run` | 加入执行队列 | 需确认，无人值守永不放行 |
| `business_approve` | 确认/驳回待确认节点 | 需确认，无人值守永不放行 |
| `business_write_artifact` | 运行期保存产物 | 仅业务步骤运行期有效 |

## 9. 前端页面

侧栏「业务」入口（`BusinessPage`）提供：

- 状态统计筛选（全部 / 进行中 / 待确认 / 已完成 / 失败·取消）、看板与列表切换、搜索；
- 任务详情：状态、进度、描述、失败原因、触发方式与下次/最近触发、跳过原因、自动重试配置与计划、测试触发、通知配置、步骤时间线、步骤输出 Markdown、工具日志、产物打开/复制、带中文来源标签的运行记录；
- 待确认卡片：查看步骤摘要、填写备注、确认并继续 / 驳回并停止；
- 新建/编辑弹窗：模板选择、动态输入字段、归属项目、触发方式（手动 / 定时 / 事件）与下次触发预览、自动重试次数与退避基数、IM 通知目标与推送时机、附带产物文件开关；
- 模板管理：查看内置/自定义模板，新建、复制、编辑自定义模板（输入字段与步骤编辑、步骤依赖、人工确认），两步确认删除；
- 生命周期操作：开始执行、从断点重试、重新运行、取消、编辑、两步确认删除、推送到 IM、打开业务执行会话。

## 10. 验证命令

```powershell
# 后端业务测试
& 'C:\Users\sheng\AppData\Local\Programs\Python\Python314\python.exe' -m pytest tests\test_business.py -q

# 全量 Python 回归
& 'C:\Users\sheng\AppData\Local\Programs\Python\Python314\python.exe' -m pytest -q

# 前端
cd apps\desktop-tauri
npm run typecheck
npm test
npm run build
```

## 11. 当前边界

- 业务任务支持手动、定时与事件自动触发；定时排期保存在业务任务自身，不显示在定时任务页，也不占用调度器任务配额。
- 多任务仍共享单个 worker（按优先级排队），事件链上限 5 层；cron 触发依赖已安装的 `croniter`。
- 模板既包含内置模板，也支持用户自定义模板（JSON 存储）；自定义模板暂不支持跨设备同步或导入导出。
- 自动重试只处理可恢复的智能体失败；模型调用层的超时/限流细节仍由模型层重试策略负责。