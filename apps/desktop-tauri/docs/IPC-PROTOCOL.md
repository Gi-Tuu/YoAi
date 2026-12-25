# Desktop IPC 协议 v1（Tauri ↔ Python Runtime）

> 版本化、结构化、按 task_id/run_id 隔离。Python 内核语义零改动——
> runtime 只是把 `YoAiAgent.astream()` 的事件流翻译成 JSONL。

## 传输

- **通道**：Tauri 侧启动 Python 子进程，stdin 写命令、stdout 读事件，均为 **JSON Lines**（每行一个 JSON 对象，UTF-8，`\n` 结尾）。
- **stderr**：仅日志，不参与协议；runtime 必须保持 stdout 干净（只有协议行）。
- **方向**：
  - 前端 → Python：`Command`（经 Tauri Rust 桥转发）
  - Python → 前端：`Message`（经 Tauri Rust emit 到 webview）

## 通用字段

所有消息都有：

| 字段 | 类型 | 说明 |
|---|---|---|
| `v` | 1 | 协议版本，不认识则忽略并回 `error` |
| `type` | string | 消息类型 |
| `task_id` | string | 任务 ID（客户端生成，全链路携带） |
| `run_id` | string | 运行 ID（同一 task 重跑时变化） |
| `seq` | int | 同一 run 内单调递增，前端据此去重/排序 |

## 命令（前端 → Python）

### `hello`（握手，无 task）

```json
{"v":1,"type":"hello","client":"tauri","protocol":1}
```
响应 `ready`（见下）。用于启动状态与版本协商。

### `task.start`

```json
{"v":1,"type":"task.start","task_id":"t_1","run_id":"r_1","input":"记住我喜欢深色主题"}
```
启动一个任务。runtime 创建 asyncio task，`astream(input)` 逐事件推送。

### `task.cancel`

```json
{"v":1,"type":"task.cancel","task_id":"t_1","run_id":"r_1"}
```
取消指定 run。取消后发 `status(cancelled)`，后续该 run 的事件丢弃。

### `session.list` / `session.switch`

```json
{"v":1,"type":"session.list"}
{"v":1,"type":"session.switch","session_id":"s_xxx"}
```
会话管理（对应旧桌面端 SessionManager）。

### `config.get` / `config.set`

```json
{"v":1,"type":"config.get"}
{"v":1,"type":"config.set","patch":{"auto_approve":false}}
```
设置读写（对应旧设置页）。

### `shutdown`

```json
{"v":1,"type":"shutdown"}
```
优雅退出：取消所有任务、落盘、关闭 stdout。Tauri 退出时发。

## 消息（Python → 前端）

### `ready`（握手响应）

```json
{"v":1,"type":"ready","protocol":1,"python":"3.13","tools":["..."],"sessions":[...],"config":{}}
```

### `status`

```json
{"v":1,"type":"status","task_id":"t_1","run_id":"r_1","seq":0,
 "state":"queued|running|done|failed|cancelled","detail":""}
```

### `event`（Core / YoAi 事件透传）

```json
{"v":1,"type":"event","task_id":"t_1","run_id":"r_1","seq":7,
 "event":"tool_call","data":{"tool":"remember_fact","arguments":{}}}
```

`event` 取值 = Core `EventType` 全部值 + YoAi 自定义 `thinking` / `delta`。
**只使用现有可公开事件与状态，不新增/猜测模型未提供的内部推理内容**——
`thinking` 是模型真实返回的 reasoning 增量（经 provider 拦截），不是编造。

### `final`

```json
{"v":1,"type":"final","task_id":"t_1","run_id":"r_1","seq":42,"text":"最终答案..."}
```
对应 `done` 事件的 `final_text`，单独成类便于前端定稿。

### `approval.request`（用户确认）

```json
{"v":1,"type":"approval.request","task_id":"t_1","run_id":"r_1","seq":9,
 "tool":"file_create","question":"确认写入？","detail":"..."}
```
前端弹窗后回命令：
```json
{"v":1,"type":"approval.reply","task_id":"t_1","run_id":"r_1","allow":true}
```

### `error`

```json
{"v":1,"type":"error","task_id":"t_1","run_id":"r_1","seq":-1,
 "stage":"startup|runtime|protocol","message":"..."}
```

## 顺序、去重、取消规则

1. **顺序**：同一 run 内 `seq` 严格递增；跨 run 用 `(task_id, run_id)` 分组。
2. **去重**：前端按 `task_id+run_id+seq` 建 Set，重复 seq 丢弃。
3. **取消**：`task.cancel` 后该 run 不再产生新事件；已入队的事件可继续消费完（保证不半截）。
4. **重跑**：同一 task 新 run_id，前端按 run_id 分开存储，不覆盖历史。
5. **异常**：runtime 异常不静默——发 `error` + `status(failed)`；子进程退出由 Tauri 检测并提示。

## TypeScript 类型

见 `src/types/ipc/`（入口 `index.ts`）（与本文件一一对应，改协议必须同步改类型与 runtime）。

## v1 扩展（2026-11-25 旧端搬迁）：会话管理 / 通讯 / 星图

旧 PySide6 端删除后，其全部能力经以下追加消息进入新端。**原有消息全部不变**，仅追加。

### 新命令（前端 → runtime）

| type | 字段 | 行为 |
|---|---|---|
| `session.state` | — | 回推一份 `snapshot` |
| `session.create` | `name` | 新建会话并切换，回推 `snapshot` |
| `session.switch` | `session_id` | 切换会话（重载历史），回推 `snapshot` |
| `session.rename` | `session_id`,`name` | 重命名，回推 `snapshot`（空名回 error） |
| `session.delete` | `session_id` | 从列表删除（历史文件保留），回推 `snapshot` |
| `chat.state` | — | 回推 `chat.state` |
| `chat.history` | `target` | 回推带 `history_target`+`history` 的 `chat.state` |
| `chat.send` | `target`,`text` | 先回 `chat.msg(own=true)`，peer 回复逐条 `chat.msg` 推送 |
| `chat.new_group` | `name` | 建群（拉入全部现有 peer），回推 `chat.state` |
| `chat.add_member` | `target`,`peer_id` | 群拉人，回推 `chat.state` |
| `chat.add_external` | `target`,`name` | 注册外部智能体并加入群，回推 `chat.state` |
| `archive.get` | — | 回推 `archive.state`（进化档案全节点） |

### 新消息（runtime → 前端）

| type | 关键字段 | 说明 |
|---|---|---|
| `snapshot` | `sessions`,`current_id`,`history`,`model`,`facts`,`goals`,`write_stats`,`tools` | 会话全景；done 后自动回推刷新侧栏 |
| `chat.state` | `conversations`(peer/group),`external`,可选 `history_target`+`history` | 通讯页全景 |
| `chat.msg` | `target`,`sender`,`name`,`content`,`own` | 单条聊天消息 |
| `archive.state` | `nodes[]`（depth 已算好） | 星图绘制数据 |

### v1 追加（右侧工具方格：浏览器 / 查看文件）

| type | 字段 | 行为 |
|---|---|---|
| `browser.open` | `url` | 仅 `http/https`；交系统浏览器作为 iframe 被拒时的兜底，成功回 `browser.opened` |
| `fs.list` | `path` | 列当前项目根（项目会话）或 `data_dir/workspace`（聊天会话）内的目录，回 `file.tree` |
| `fs.read` | `path` | 只读文本，最多 20 万字符，回 `file.content`；越界/非文件回 `error(stage=file)` |

对应新消息：`browser.opened{url}`、`file.tree{root,label,path,entries[]}`、
`file.content{root,path,content,size,truncated}`；错误阶段新增 `file`/`browser`。
终端面板不新增命令——命令作为普通 `task.start` 交给 YoAi 调 `shell_run`，审批沿用既有通道。

### v1 追加（附件 / 消息动作 / 分享）

| type | 字段 | 行为 |
|---|---|---|
| `attachment.prepare` | `path` | 复制本地文件到 `<data_dir>/attachments/<session>/`，文本类抽取进上下文，回 `attachment.ready` |
| `attachment.remove` | `id` | 发送前移除登记的附件文件 |
| `message.retract` | `index` | 撤回用户消息及其回答：写隐藏区间，回 `message.updated` + `snapshot` |
| `message.edit` | `index`,`input`,`task_id`,`run_id` | 隐藏旧分支并按新文本发新任务 |
| `task.regenerate` | `index`,`input`,`task_id`,`run_id` | 隐藏上一条助手回答并重跑 |
| `share.export` | `path`,`content`,`count` | 导出本地 `.md`/`.html`，回 `share.exported` |

新消息：`attachment.ready{attachment}`、`message.updated{kind,index,detail}`、
`share.exported{path,count}`；`snapshot.history[]` 追加 `idx`（原始历史序号）供动作定位。
错误阶段新增 `message`/`share`。撤回/编辑采用软删除+分支，原始 Core 历史不物理删除。

### v1 追加（RSI R0 用户反馈信号）

| type | 字段 | 行为 |
|---|---|---|
| `feedback.record` | `kind`,`task`,`run_id`,`note?` | 记录复制/分享/编辑/撤回/重新生成动作，绑定最近执行证据，写 `evidence/feedback.jsonl`，回 `feedback.recorded` |

`kind` 极性：负向=`retract`/`edit`/`regenerate`，正向=`copy`/`share`，中性=`continue`。
**R0 只采集，不触发进化、不写进化档案。**

### v1 追加（RSI R1 能力边界看板）

| type | 字段 | 行为 |
|---|---|---|
| `boundary.get` | — | 聚合近 30 天执行证据与 R0 反馈信号，回 `boundary.state` |

`boundary.state.report` 含总览（样本数/成功率/返工率）与按能力标签的 `rows[]`：
每行带成功率、Wilson 区间、返工率、正向信号、相对基线、状态分级。
**R1 只统计展示，不触发进化、不写进化档案。**

### v1 追加（RSI R2.1 shadow 触发）

| type | 字段 | 行为 |
|---|---|---|
| `rsi.trigger` | `tags?` | 对指定（或全部）薄弱能力边界运行触发引擎；只生成 candidate 节点，回 `rsi.triggered` 并刷新档案/看板 |

`rsi.triggered.decisions[]` 含 `tag/created/reason/node_id`。触发条件：样本 ≥20、
边界 weak、能力/路由归因 ≥60%、环境归因 <20%、7 天冷却内无同方向候选。
**候选生命周期保持 candidate，不进路由、不晋升。**

### v1 追加（RSI R2.2 隔离验证）

| type | 字段 | 行为 |
|---|---|---|
| `rsi.validate` | `node_id` | 对 candidate 节点用 held-out validation 证据跑 child/parent 成对验证，回 `rsi.validated` 并刷新档案 |

`rsi.validated.validation` 带 `verdict`、`note`、样本量、`report`（Wilson 区间）与 `promoted=false`。
**R2.2 只判定不晋升**，生命周期不变；晋升属于 R3。

### v1 追加（R3.1 受控晋升）

`rsi.validate` 完成后 runtime 自动应用晋升规则，并追加推送 `rsi.promoted`，
`decision` 含 `node_id/from_state/to_state/changed/reason/verdict`。
**只可能 candidate→probation 或 candidate→retired；probation→active 属 R3.2，需 trial + 人工批准。**

### v1 追加（R3.2 试用与批准）

| type | 字段 | 行为 |
|---|---|---|
| `rsi.trial_start` | `node_id`,`scope`,`max_n?` | 启动 tag scope 试用，返回 `trial.state`；路由临时覆盖到 probation 节点 |
| `rsi.trial_stop` | `trial_id`,`reason?` | 停止试用并清除路由覆盖 |
| `rsi.trial_report` | `trial_id` | 返回 `trial.report`（child/parent 样本、成功率、返工、成本、硬门槛） |
| `rsi.promote_active` | `trial_id`,`approved_by`,`reason?` | 人工批准后 probation→active，写 `approval.recorded` |
| `rsi.reject` | `trial_id`,`reason?` | 拒绝并 retired |

新增 `trial` 样本类别，与 evolution/validation 隔离；`ExecutionEvidence` 带 `trial_id`/`trial_role`。

### v1 追加（R3.3 parent shadow 与回滚）

| type | 字段 | 行为 |
|---|---|---|
| `rsi.rollback` | `node_id` | 手动检查 active 节点近 30 天回归，命中则 retired 并回退父节点，回 `rsi.rolled_back` |

真实任务命中 running trial 时，主证据标 `trial/child`，后台用隔离 agent 跑 parent 并落 `trial/parent`；
两侧证据带同一 `trial_id`，不推 UI 事件。active 节点每次真实任务后自动跑回归监控。

### v1 追加（定时任务 S2 / S4）

由 `src/yoai/scheduler/host.py` 处理；默认开启，设 `YOAI_SCHEDULER=0` 显式关闭时 runtime 只读回答。

| type | 字段 | 行为 |
|---|---|---|
| `schedule.list` / `schedule.state` | — | 回 `schedule.state` |
| `schedule.save` | `job` | 新建（不带 id）或编辑（带 id，只合并可编辑字段）；回 `schedule.ack` + `schedule.state` |
| `schedule.delete` | `job_id` | 删除任务（运行记录保留） |
| `schedule.toggle` | `job_id`,`enabled` | 暂停 / 恢复 |
| `schedule.run_now` | `job_id` | 立即额外运行一次，不改变原定时间 |
| `schedule.cancel` | `job_id` | 停止正在进行的运行 |
| `schedule.runs` | `job_id?`,`limit?` | 回 `schedule.runs`；`job_id` 为空 = 全部任务 |

消息：`schedule.state {enabled, jobs[], session_id, session_name}`（`jobs[]` 额外带 `schedule_text/running/waiting`）、
`schedule.ack {command, ok, message}`、`schedule.run_started|run_finished|run_interrupted {run}`、
`schedule.job_disabled {job}`、`schedule.runs {job_id, runs[]}`。
**未开启时**：`list/state/runs` 照常回答（`enabled=false`，从磁盘只读，目录不存在不创建）；其余命令回 `schedule.ack ok=false`。

### v1 追加（S5-2 被打断的对话轮次）

| type | 字段 | 行为 |
|---|---|---|
| `task.interrupted_list` | — | 回 `task.interrupted` |
| `task.interrupted_dismiss` | `run_id` | 忽略这一条，回 `task.interrupted` |

`hello` 之后 runtime 主动推一次 `task.interrupted {items[]}`；每项 `run_id/task_id/session_id/session_name/input/truncated/started_at/interrupted_at`。
"重新发送"由前端用同样的 `input` 发新的 `task.start`（不是断点续跑）。

### 行为约定

1. `task` 事件序列规则不变；`snapshot` 与 run 事件流相互独立。
2. `done` 后 runtime 自动追加一份 `snapshot`（记忆/事实/目标侧栏即时刷新）。
3. final 文本由 runtime 清理 `<tool_output>` 后发出；final 为空时用本轮流式文本兜底。
4. 错误可见性：`error/permission_denied/budget_exceeded` 事件照常透传，前端在正文渲染警示并把完成态标为“部分失败”。

### v1 追加（2026-12-12：只读权限档位 `readonly`）

权限档位由三档（`full`/`smart`/`manual`）追加第四档 `readonly`（追加枚举值，旧客户端忽略即可）：

| 命令 / 消息 | 参数 | 说明 |
|---|---|---|
| `permission.set` | `level="readonly"` | 切到只读访问：白名单外工具一律直接拒绝（`deny_all`），不弹窗、不可批准绕过 |
| `permission.set_default` | `level="smart"` | 设置新会话默认档位（`permission_default`），不影响已存在会话 |
| `permission.state` | `level="readonly"`, `default_level="smart"` | 回推当前档位与说明，追加新会话默认档位字段 `default_level`（旧客户端忽略即可） |

语义：`readonly` 白名单只含纯只读工具（查记忆/目标/文件/项目/定时任务、联网检索、只读挂载）；记忆与目标写入、文件与项目写、删除、执行命令、定时变更、`open_url` 均不在内。档位仍按会话独立持久化（`config.json`）；定时任务会话的权限仍由调度器锁定，不跟随档位（既有行为不变）。

### v1 追加（2026-12-12：证据落盘确认 `evidence.recorded`）

`final` 先发出、证据随后在旁路落盘（约晚 1s），前端无从知道本轮是否计入证据；runtime 在证据真正写完/写失败后追加推送本消息（追加消息类型，旧前端忽略即可）。

| 字段 | 说明 |
|---|---|
| `task_id` / `run_id` / `seq` | 与 `final` 同一套标识 |
| `evidence_id` | 落盘成功的证据 id（`recorded=false` 时为空） |
| `recorded` | `true`=已落盘；`false`=落盘失败 |
| `error` | 失败原因（`recorded=true` 时为空） |

前端据此在该轮回复头显示「证据✓」（悬停看 evidence_id）；收到 `recorded=false` 不显示标记。仅主对话链路（`task.start` 且证据存储可用）发此消息；无 collector 的路径不发。

## 命令与推送对照总表（2026-12-12 补，反馈 #4/#5）

**双通道分工**（反馈 #4）：`task.start` 是主对话任务链——走完整 agent 循环，产证据、
验收、审批、RSI 计分；`chat.send` 是通讯页的群聊 peer 通道（`channel.send`）——
只有消息回显与 peer 回复，**不落证据、不验收、不进 RSI**，这是设计如此。
需要被计入的任务请用 `task.start`（前端「对话」页）。

**前端可发命令**（不在此列的 type 发出会回 `error(stage=runtime)` 的 unknown command）：

| 分组 | 命令 |
|---|---|
| 握手/任务 | `hello`、`task.start`、`task.cancel`、`task.regenerate`、`task.interrupted_list`、`task.interrupted_dismiss` |
| 会话 | `session.list`、`session.switch`、`session.state`、`session.create`、`session.rename`、`session.delete` |
| 配置/模型/权限 | `config.get`、`config.set`、`model.select`、`model.config_get`、`model.config_test`、`search.config_get`、`search.config_set`、`search.config_test`、`permission.get`、`permission.set`、`permission.set_default` |
| 审批答复 | `approval.reply`、`clarify.reply` |
| 通讯 | `chat.state`、`chat.history`、`chat.send`、`chat.new_group`、`chat.add_member`、`chat.add_external` |
| 文件/浏览器/消息 | `archive.get`、`boundary.get`、`feedback.record`、`browser.open`、`fs.list`、`fs.read`、`message.retract`、`message.edit` |
| 定时任务 | `schedule.list`、`schedule.state`、`schedule.save`、`schedule.delete`、`schedule.toggle`、`schedule.run_now`、`schedule.cancel`、`schedule.runs` |
| RSI/进化 | `rsi.trigger`、`rsi.validate`、`rsi.promote_active`、`rsi.reject`、`rsi.rollback`、`rsi.trial_start`、`rsi.trial_stop`、`rsi.trial_report` |
| 技能市场 | `skill.market_list`、`skill.market_add`、`skill.market_add_remote`、`skill.market_refresh_remote`、`skill.market_install`、`skill.market_publish`、`skill.market_remove` |
| 收尾 | `shutdown` |

**服务端主动推送**（runtime 推、前端不可作命令发送；误发 `snapshot` 即源于此）：

`ready`、`snapshot`（`ready` 后及任务 done 后自动推，无需请求）、`status`、`event`、
`final`、`evidence.recorded`、`approval.request`、`error`、`task.interrupted`、
`chat.state`、`chat.msg`、`archive.state`、`permission.state`、`browser.opened`、
`file.tree`、`file.content`、`file.changed`、`attachment.ready`、`message.updated`、
`share.exported`、`evolution.report`、`boundary.state`、`feedback.recorded`、
`trial.state`、`trial.report`、`approval.recorded`、`rsi.rolled_back`、`rsi.meta.state`、
`rsi.meta.ack`、`rsi.promoted`、`rsi.validated`、`rsi.triggered`、`skill.market.state`、
`skill.state`、`schedule.state`、`schedule.ack`、`schedule.run_started`、
`schedule.run_finished`、`schedule.run_interrupted`、`schedule.job_disabled`、`schedule.runs`。


### 全局搜索

`search.local` 接受 `ticket`、`query` 和 `scope`（`all`、`messages` 或 `files`）。空查询取消上次任务。当前会话、项目、个人事实、目标和设置由前端从现有状态筛选。运行时只读查询其余已登记会话可见正文，并按当前工作区的相对路径查找文件。不会调用模型。

`search.results` 通过相同的 `ticket` 返回 `hits`（sid、idx、role、text）、`files` 和 `partial`。每次最多返回 80 条跨会话摘要、60 个文件，目录和文件扫描上限 16,000 项，跳过常见依赖目录、符号链接和目录联接。结果只在搜索面板内使用。

### 项目空间只读预览

项目主页请求 fs.list / fs.read 时附带 project_id 与 ticket。后台只从已登记项目解析根目录，沿用目录越界检查和文本预览上限；找不到项目时返回错误，不回退到当前会话。响应为 project.file，原样带回 project_id、ticket，result 是 file.tree、file.content 或 error。未指定 project_id 的原文件工作台协议不变。浏览项目不切换会话、不改变工具权限。

### 记忆来源与项目成长

对话结束的 knowledge.changed 可附带 session_id、run_id、entry_ids。仅本次新收录的条目携带 ID，候选不计入。桌面端仅在当前会话匹配时向可见的对应项目播放反馈，来源索引仅在本机保留条目与会话 ID。

### 记忆整理（第二期）

knowledge.state 的条目带 stamp（含关联的版本校验）、paused、可选 origins、distinct。versions 仅供桌面管理页查看历史。knowledge.revise 接收同一范围的 ids、stamps、action 和刷新范围 scope。correct 需 reason/title/content，merge 需 title/content，keep 保留首条，pause 标记冲突，separate 需逐条 conditions，undo 需最新 version。成功返回 knowledge.ack 后刷新状态。修改和关联快照一起原子保存，旧版本不注入对话，永久删除同时清理关联历史。个人事实库独立，不反向改写。聊天纠正仅本地生成建议，确认才提交。

### 双库联动与图谱

个人/全部范围的 knowledge.state 可以携带 personal 文本事实预览（key、value、stamp），条目 fact_keys 表示已确认的键。项目范围不带个人事实预览。knowledge.revise 的 facts 只允许 correct、undo、forget，提交时逐键验证版本和归属。未选择时不触碰个人事实。新回填写入原始键，已纠正的内容禁止被自动回填覆盖。同步前暂存涉及的原始事实，先提交个人事实再原子提交知识图，失败回滚，进程中断后按图内事务编号恢复。版本恢复会检查事实是否再次变动。非文本事实不自动转换或覆盖。

图谱 uses 表示被选入知识库上下文的次数，不是浏览次数，linked 标记已关联的记忆。拖动使用受阻尼弹簧和局部网格排斥，暂停或减少动态效果时保留静态探索。

## 长期目标旅程

桌面端发送 goal.save（ticket、plan），运行时返回 goal.saved（同一 ticket，成功含 id，失败含 error），再推送快照。编辑携带原 updated_at 以拒绝过期修改。steps 仍为字符串列表，checked 逐项对应。due 使用日期，project_id、session_id、job_id、artifact 仅关联已有内容。阶段全部勾选后仍由用户确认完成。

### 旅程记录
阶段通过 station_ids 关联。goal.save 可带一次性 evidence（station、note，以及可选的 session、run、file）。桌面快照的 journey 由运行时追加生成，客户端不能覆盖历史。普通 list_goals 不返回旅程摘录。paused 暂停停滞事件，reminder_days 控制旅程页提示，0 关闭。时刻采用 UTC ISO 8601。

### 路线规划
goal.propose 带 ticket、id、updated_at、prompt、drafts，通过当前模型生成纯文本 JSON 候选，不启用工具。goal.proposals 同票返回 options 或 error，不修改目标。手动草稿保存在本机。goal.save 附 reroute（name、reason、lane、steps、due）时，只提交后续阶段。运行时检查版本，锁定已完成站点、历史游记及 route_marks 坐标，生成追加式 routes 版本。重走旧版也通过同一入口，保留后来的成果。

### 并行路线与全景回放
goal.save 携带 expedition 操作，要求当前 id 与 updated_at。start 在下一个未完成站点创建 2 至 4 条支线；toggle 按队伍 ID 与 lane、step 切换子步骤；join 要求所有必经路线完成并推进一站；retire 仅归档。分队期间主线完成、改道和改步骤受限。team 保存当前队伍，expeditions 为归档，reel 为桌面只读历史快照。回放不重发任务，不修改进度，旧目标从第一份可用快照起回放。

### 联网搜索配置
search.config_get 返回 search.config（config 为脱敏视图，API Key 只保留前后少量字符并附 *_set 标记），search.config_set 带 patch 保存到数据目录 search_config.json 并回 search.config_ack（保存即生效，工具每次调用重新读取），search.config_test 带 patch 与可选 query 做一次草稿测试，回 search.config_ack 并携带 test 摘要（count、providers.succeeded/failed、queries_tried、elapsed_ms、results 预览，以及交叉验证字段 cross_validated/source_count/corroborated_count 与 notice）。自定义源支持两类：custom_providers 接任意 REST 搜索 API（GET/POST + {query}/{size}/{language} 占位符 + results_path/fields 字段映射），mcp_search_sources 接任意 MCP server 的搜索工具（引用已配置 server 名或直接填 url/command，指定 tool_name 与可选 args_template/results_path/fields）。429 限流源自动进入冷却换源。回传脱敏 key 视为未修改；空串会清除已保存 key。Jina Reader 默认关闭，启用后结果附带隐私提示；内网与 localhost 地址始终拒绝。

### 更新旅程
updater://progress 下载阶段最高 99%，无总大小时不展示比例。验签通过后 installing 携带 100% 与 ticket，前端播放落锤或点火后调用 updater_scene_done。安装最多等待 2400ms，关动画时立即确认。目标版本首次收到运行时 ready 时设置一次性抵达标记，主窗口开屏结束后调用 take_update_arrival 消费。安装器启动不代表更新成功。
