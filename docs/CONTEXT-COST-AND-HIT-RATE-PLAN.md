# YoAi 上下文开销与命中率全面审计及优化方案

> 状态：审计与方案（本轮未修改任何业务代码、未修改用户数据库；所有用户数据读取均为只读或复制到临时目录）。
> 日期：2026-12-24
> 范围：桌面端 YoAiAgent、Core 0.62.7（锁定版，`core.lock.json`）协作方式、runtime 任务循环、模型网关计量、工具发现/装载、知识库与长期记忆注入。
> 原则：**不改 Core 0.62.7 内核源码**，所有主改在 `src/yoai/` 与 `apps/desktop-tauri/runtime/` 通过公开参数、包装层、出站治理实现；确有必要的 Core 层问题在文末列成上游建议清单。

---

## 0. 先给结论（一页纸版）

### 0.1 实测账本里最扎眼的 6 个数字

数据来源：本机桌面数据目录 `runs/usage.jsonl`（66 条运行，2026-12-17～12-24）、`runs/model_health.jsonl`（146 条模型调用健康记录）、`sessions/history/*.db`（35 个会话库）、`sessions/thinking/*.jsonl`（按 `run_id` 精确关联回真实用户输入）。离线 token 数用本机 `tiktoken`（`o200k_base`）精确分词测量。

| 指标 | 实测值 | 含义 |
|---|---:|---|
| prompt tokens 占总 token 比例 | **98.0%**（151.1 万 prompt vs 3.08 万 completion） | 钱和延迟几乎全花在“反复把上下文读进去”，不是花在生成回答上 |
| 每轮 prompt tokens（64 轮非零） | 中位 **13,138**，P90 **54,771**，最大 **125,215** | 尾部很重，3 轮超过 8 万、19 轮超过 2 万 |
| 用户输入字符数 vs 该轮 prompt tokens（65 条按 `run_id` 精确配对） | 输入中位约 **8 个字符**，`prompt / 输入字符数` 中位数 **2,009 倍** | 发一个“😭”（1 字）耗 1.26 万～1.81 万 prompt tokens；发“1”最高耗 5.46 万 |
| 0 工具调用（`tool_calls=0`）的运行 | **45/64**（约 70%）非零运行，合计烧掉 **57.89 万 prompt tokens（占全部 prompt 38.3%）** | 大量纯聊天/无工具轮也在背全套工具和历史的重壳 |
| `model_calls >= 2` 但 `tool_calls = 0` | **8/66** 轮，合计 **90,129** prompt tokens | 什么都没调，却跑了至少两轮完整上下文（高度疑似护栏追问） |
| 工具失败计数 | 72 次工具调用仅记 **1** 次 `tool_failures` | 工具失败口径只认极少数异常路径，大量业务失败/报错字符串被当成成功，后续命中率与评测指标被高估 |

补充计量失真事实（同样重要）：

- `model_health.jsonl` 有 **146** 次逻辑模型调用记录（合计 **169** 次 HTTP 尝试，16 次调用重试超过 1 次、最多 3 次），而 `usage.jsonl` 全部 `model_calls` 加起来只有 **124** 次——**22 次逻辑调用（约 18%）游离在按 run 记账的模型调用数之外**（旁路异步调用、压缩等），169-146=23 次重试尝试也不在 `model_calls` 口径里。
- `usage.jsonl` 的 66 条记录里 65 条 `status="done"`（唯一非 `done` 是 1 条 `cancelled`），连 12-22 那次 HTTP 503 `model_maintenance` 失败也记成 `done`。状态字段把失败抹平了（12-24 提交 `638bc3d` 已修新 run 的收口，但历史账本不会回溯，且旧历史库里的污染内容仍在被重发）。

### 0.2 开销过高的本质：不是“历史太长”，而是 6 个乘数叠加

**1）每次模型调用的固定底座就有约 8,000～10,000 tokens（还没算历史）**

离线用真实 `YoAiAgent` 装配、录制实际发往 `achat(messages, tools)` 的内容并用 `tiktoken` 精确分词：

- 全新会话、只发一句短话、0 历史：**单次调用约 8,096 tokens**——其中 `tools=` 完整 JSON Schema（48 个工具 spec）约 **6,564 tokens**，系统提示（Core 模板 + `catalog_text` 工具名与摘要列表）约 **1,516 tokens**，用户消息本身约 6～10 tokens。
- 桌面 runtime 在默认 48 个 spec 之外，还通过 `extra_tool_specs` 追加定时任务和业务任务工具（`runtime_agent.py:95-97`；此前代码注释记录二者各 7 个），实际工具数约 60 个上下，固定底座约 **9,000～10,000 tokens/次**。
- 路由层 `YoAiRouter`（`src/yoai/routing.py:43-79`）只要 registry 非空且没判为 CLARIFY，**一律强制 `Strategy.REACT`**，把“😭”“1”“哇塞”这类纯闲聊也送进带完整 schema 的 ReAct 循环。
- 为什么不走 Core 自带的 `DIRECT`（`use_tools=False` 时确实不传 `tools=` schema，`react.py:66-81`）？代码注释写得很清楚（`routing.py:8-14`）：DIRECT 不注入 schema 却仍在系统提示里放文本工具目录，导致模型照着文本目录把工具调用写成正文伪代码（DSML），引发“静默假调用”。也就是说，**当前架构只有“全量 schema（贵）”和“零 schema 但给文字目录（会诱发幻觉工具调用）”两个极端，缺一个“少量核心工具真实 schema 的轻量模式”**。

**2）同一次用户任务内部，工具结果呈 O(N²) 重发，且 Core 的压缩/裁剪对它结构性失效**

- 在单次 `core.astream` 里，每调用一轮工具，所有历史消息（含全部工具结果）都会作为下一次模型调用的输入重新发送并计费。若单轮任务做 N 次模型调用，平均工具结果上下文为 `R`，仅工具结果部分的累计 prompt 就是约 `R × N(N-1)/2` 的量级（例如第 8 次调用时前缀里已经堆了 7 轮工具结果，总消耗是最后一次上下文大小的数倍）。
- Core 的摘要压缩 `select_compaction_range`（`kernel/compaction.py:125-140`）按 **user 轮首** 切分，且 `keep_recent_rounds=3`：当 `len(user轮首) <= 3` 时直接返回 `None`。**一次任务内连续跑 10 轮工具，在消息列表里也全部属于同一个 user 轮，永远满足不了“可压缩的旧轮数”，所以循环内摘要压缩根本不会触发。**
- Core 的硬裁剪 `Context.enforce_budget`（`kernel/context.py:174-185`）同样按 user 轮整轮丢弃，且明写“**宁可超预算也保留最后一轮（含其工具消息）**”——当前这个 user 轮内堆了多少工具输出都不会被硬裁剪保护。
- YoAi 已经有一层出站治理 `ContextGovernor`（挂在 `GatewayModelProvider._govern_outbound`，`gateway_provider.py:51-70`），它确实在每次调用前做折叠，但默认参数同样偏“防爆窗”而不是“省成本”：
  - 最近 **4 条**工具结果保留完整（仅超 **8,000 字符**才头尾截断）→ 光这 4 条上限就能占 **32,000 字符**；
  - 更早的工具结果折叠到 **600 字符**（`context_governor.py:14-17, 228-239, 296-327`）。折叠成 600 字符的短存根后模型丢了细节，容易**再次调用读取/搜索工具**，反而增加轮数与累计 prompt；
  - 它**只管工具结果和 tool_calls 参数，不管历史 assistant 长文**（除了总量超线后的兜底丢弃/缩短）；
  - 它的总预算上限是 `budget_for_model["budget_tokens"] × 0.9 = 91,800` 估算 token（`context_governor.py:219-226`），只统计 `messages` **不统计 `tools` schema 的 6.5k～9k tokens**。

**3）跨轮历史里 95% 的 token 是模型自己过去的长篇回复；而且跨轮丢掉了工具结果**

对真实会话库精确分词注入回放：

| 测试会话库 | 历史消息数 | 注入后单次模型调用总估算（tiktoken 实测，48 工具） | 用户历史原文 token | 助手历史原文 token | 系统提示 token | tools schema token |
|---|---:|---:|---:|---:|---:|---:|
| 全新空历史 | 0 | **8,096** | ~6（当前输入） | 0 | 1,516 | 6,564 |
| `68e03522d1ca.db`（4 轮问答） | 8 | **13,759** | 55 | **5,582** | 1,516 | 6,564 |
| `fa85b1a42d87.db`（41 轮对话） | 82 | **18,137** | **503** | **9,216** | 1,516 | 6,564 |

`fa85b1a42d87` 离线回放单次估算 **18,137**，与真实账本里那次“😭”的 **18,074** prompt tokens 几乎完全吻合——证明单次请求的构成已经被准确还原。关键结构问题：

- 用户原话加起来只有 503 tokens，**assistant 过去的 Markdown 长报告占了 9,216 tokens（历史文本的 95%）**，每一轮都原文重发。
- Core 的压缩触发线是 `int(context_max_tokens × 0.85)`，而 `context_max_tokens` 默认是窗口 128K × 0.8 = **102,000**，即 **86,700 估算 message tokens**（名义窗口的 68%）才触发压缩（`agent.py` `_context_max_tokens`/`_compaction_policy` 构造段，`model_context.py:80-91`）。普通聊天要到七八万 message tokens 才压，**assistant 长报告在 1～5 万区间里可以无限期原样滚雪球**。
- 持久化历史表 `history` 的 `tool_calls` 列全为空（Core 收尾只 `_append_history` 写入最终 user 文本和最终 assistant 文本，`kernel/astream.py:243-245`），**中间工具原始返回不落长期历史**。好处是跨轮不带工具原始 JSON；坏处是下一轮用户问“刚才搜到的第 2 条是什么/按上次那个结果继续”，模型看不到原始工具结果，只能**重新调工具再查一遍**，增加轮次与上下文。

**4）收尾阶段最多叠 4 道“重新开完整 Core run”的护栏，既重发全量上下文又污染用户历史**

`apps/desktop-tauri/runtime/runtime_tasks.py` 在一个用户任务的主循环结束后，顺序串了 4 个检查，命中就调 `_consume(...)`：

1. 假完成护栏（`runtime_tasks.py:393-407`）：`_consume(CLAIM_NUDGE)`
2. 空头承诺护栏（`runtime_tasks.py:412-431`）：`_consume(action_promise_prompt(text))`
3. 验收失败返工（`runtime_tasks.py:438-454`）：`_consume(repair_prompt(verification))`（只通过 `not did_repair` 挡后面的自检，**挡不住前面的 claim/action 已触发后接着再触发 repair**）
4. 高风险自检（`runtime_tasks.py:460-483`）：`_consume(self_check_prompt(...))`

每一次 `_consume` 都是一次**新的 `core.astream(提示词)`**（`runtime_tasks.py:371`）：

- 新 run 从持久历史重新构建 `Context`，把系统提示、工具 schema、历史对话再完整发一遍；且 `run_model_calls` 把追加 run 的调用数累加进当前 `usage.jsonl`，而 prompt tokens 是共享 `total_usage` 差值，口径混乱。
- Core 在收尾时把这个提示词原样作为 **`role="user"` 写进持久历史**（`kernel/astream.py:139, 243`）。已在真实库里找到实锤：
  - 会话 `1820e4c88670.db` 第 7 行 user 消息原文就是 `你上一条回复宣称已经完成了，但本轮**没有任何工具调用记录**……`；
  - 全部 286 条 assistant 历史里有 **9 条**正文含 `[模型网关错误]` JSON（12-24 之前的失败答复直接留在历史里，后续每轮都在给模型重读网关报错，干扰判断）。
- 新 run 返回的 `t2/t3/t4` 若非空就**直接覆盖原答案 `text`**（`runtime_tasks.py:401-402, 423-424, 448-449, 475-476`）。追问的模型如果理解偏了（比如以为用户在问别的、或只回了句“请确认参数”），原始好答案就被冲掉；同时模型在历史里看到一连串“系统提示口吻的 user 消息”，角色认知混乱，命中率继续下降。
- 此外 `Goal` / `Plan` 模式（`build_mode_input`，`runtime_sessions.py:170-181`）和任务板/知识块注入（`agent.py:1125-1146`）都是把额外说明**拼在 user 任务字符串前**再传给 `core.astream`（最后拼成 `…【当前请求】\n用户原文`）。目前这些块恰好多为空或模式为 normal（历史库里 `【当前请求】` 实测 0 条），**但只要开启 Plan/Goal 模式、或知识库/任务板一旦非空，这些临时块就会作为 user 原话永久落库并在后续每轮重发**。这是一个已被代码路径证实、尚未大规模爆发的隐患。

**5）用量账本用“共享计数器前后差值”算账，并发与旁路调用互相串账，缓存命中数据被直接丢弃**

- `GatewayModelProvider.total_usage` 是 provider 实例上的字典（`gateway_provider.py:49`），而 runtime 只创建**一个** provider 实例供所有会话和所有后台任务共用（`runtime_agent.py:87, 132`：`model_factory=lambda: provider`）。
- `usage.jsonl` 的 `prompt_tokens = usage_end - usage_start`（`runtime_tasks.py:600-603`）。这意味着：
  - 两个会话同时跑、或定时任务/业务任务/子代理在同一时间窗调用同一个 provider，**并发窗口内别人的 token 会被一起算进本轮**（甚至两边各记一遍）；
  - 后台异步任务 `_schedule_evidence_classify`（`runtime_evolution.py:57-87`，默认 `YOAI_EVIDENCE_CLASSIFY=1` 开启）在主 run 结束落盘证据后异步调 `self.agent.model`（主模型 provider）补标签，它额外记一条 `role="main"` 的 `model_health` 记录，但**不进任何 run 的 `model_calls`**，其 token 却留在 `provider.total_usage` 里，污染下一轮差值。这正是 `model_health` 里“主 run 结束后 5～12 秒多一条 `role="main"` 调用”的主要来源，也解释了为什么有记录显示“1 次模型调用、0 工具调用”却有 **44,948** prompt tokens。
  - 模型 HTTP 重试（`model_health` 中 16 次调用发生了多次尝试）若底层已处理 prompt 或超时重发，也会体现在 `total_usage` 里，但 `model_calls` 不会体现重试倍数。
- **缓存与思考 token 黑洞**：底层 `openai_compat_adapter.py:611-625` 其实已经解析了 `cached_tokens` 和 `reasoning_tokens`，但 `GatewayModelProvider._ask_once` 构造 `TokenUsage` 时只取 `prompt_tokens/completion_tokens/total_tokens`（`gateway_provider.py:111-119`），`accumulate_usage`（:72-77）和 `_usage_snapshot`（`runtime_helpers.py:118-123`）也只保留这三项。**结果是我们完全看不到 DeepSeek/网关的前缀缓存命中率**（而命中缓存通常价格差数倍），也没法区分 12-24 那 67 字 completion 里有没有隐藏思考开销。
- `ContextGovernor` 治理统计（`saved_tokens`、`tool_results_folded` 等）只放在内存 `last_governance` / `last_call_meta["context"]`，从不写入 `usage.jsonl` 或 `model_health.jsonl`——**现有治理到底省了多少、是不是因为折叠导致模型重搜，完全无账可查**。
- `Context` 压缩/裁剪和 `ContextGovernor` 都用启发式 `estimate_tokens`（中文 1 字 1 token，其余 4 字符 1 token，注释自标误差 ±30%，且**不含 `tools=` schema**）。实测 48 工具 schema JSON 启发式估算 6,237，tiktoken 精确值 6,564（**低估约 5%**）；对带缩进 JSON、代码与工具输出包装，偏差可能更大。**压缩触发线 86,700 估算 token 对应的实际 API prompt tokens 往往是 9.3 万～10.5 万甚至更高，离真实窗口红线很近，却离“省钱”极远。**

**6）知识库与长期记忆注入链“空转”，跨会话记忆基本靠不住，只能死抱冗长会话历史**

实测桌面数据目录：

- `data/knowledge/` 目录下 **0 个文件**。取最近 30 条真实用户输入调用 `KnowledgeStore.context_block('global', q, max_chars=1400)`，**命中 0/30**。`agent.py:1136-1142` 的 `knowledge_context` 默认开启、每轮都在跑检索函数，但注入永远为空。根因不是单纯排序差，而是**入库源头没进正式库**：自动沉淀 `extract_candidates` 多数走“待确认候选（pending）”需用户在 UI 手动确认（`_capture_knowledge_after_run`，`runtime_knowledge.py:105-120`），长期不确认 → 正式库 0 条 → 注入 0 命中 → 模型只能依赖历史和重新提问。
- Core 主动记忆召回 `auto_recall` 在 `YoAiAgent` 上为 **`None`**（未配置），不会自动召回长期记忆。
- 全局个人事实文件 `sessions/shared/context.json` 仅 **586 字节**，共享事件 `temporal_memory.json` 仅 **1,198 字节**（一个项目目录另有 1.7KB 事实）。虽然工具表里有 `memory_query`、`remember_fact`（二者把 `facts`、`fact_tag`、`events` 等 9 种模式塞进一个工具，description/schema 较长），但模型得**主动想起来调 `memory_query` 且选对 mode** 才能拿到记忆；默认路由又没有一个轻量记忆预注入，跨会话连贯性自然差。

### 0.3 命中率低的本质：5 类“命中率”同时漏，不只是模型能力问题

把用户体感“命中率极低”拆开，每一类都有实证：

| 命中率维度 | 现状证据 | 核心原因 |
|---|---|---|
| ① 工具可达与发现命中 | 真实历史第 76 行：模型说“工具列表里没有 `web_search`，调了 `request_capability` 回「未在宿主能力目录中找到匹配的工具」”，随后放弃搜索并给出错误结论 | `agent.py:317` 给 Core 传了 `"discovery": StaticCatalog([])`（**非 None 但恒空**），绕过了 Core“只有配发现源才注册 `request_capability`，避免给模型注定无法兑现的工具”的保护（`core.py:253-256`）。只要 `tool_filter`、skill 白名单或渐进披露把某个工具藏起来，模型一调 `request_capability` **100% 扑空** |
| ② 工具选择命中（选错工具） | 12-21 渐进披露对比评测（`d63c14e`，47 工具/17,355 字符基线）：披露后平均轮次从 **1.0 涨到 1.67**，选对数 **5/6 → 4/6**，典型错选 `file_read→file_list`、`task_plan_update→get_task_plan`、`kb_query→memory_query` | 隐藏目标工具不在 schema 里，而语义相近的常驻工具在，模型只能拿相近工具替代；之后加的关键词预装载（`PRELOAD_KEYWORDS`）是硬编码词表（只覆盖 20 个工具、每任务最多预装 2 个），对中文口语、指代省略（“再跑一次刚才那个”“帮我处理下那个表”）覆盖不足 |
| ③ 工具发现入口互相打架 | 默认同时常驻 `list_tools`、`find_tools`、`request_capability` 三个找工具入口；`list_tools` 一次返回 **6,991 字符 / 3,241 tokens**（`indent=1` 美化 JSON 带完整描述）；`request_capability` 排在最前且描述承诺“内核会尝试从宿主能力目录发现并注册匹配的新工具”（与实际空目录矛盾） | 职责重叠 + 描述误导 + 返回体臃肿。模型一次 `list_tools` 就吃掉约 3.2k tokens，再读多轮对话更是雪上加霜；非披露模式下 `find_tools` 搜到的工具本来就在列表里（它“已装载下一轮直接调用”的提示只在披露模式出现），对模型帮助有限 |
| ④ 检索/记忆命中 | 知识库 `context_block` 近 30 条真实输入 **0/30** 命中（库为空）；Core `auto_recall=None`；全局事实仅 586B | 入库卡在待确认人工审批 → 正式库空 → 注入空转；无自动事实回填进 prompt；记忆只能靠工具主动查询，且 `memory_query` 与 `kb_query` 边界对模型不直观 |
| ⑤ 任务完成与行动命中 | 66 轮里约 70% `tool_calls=0`；至少 9 条历史 assistant 回复是 `[模型网关错误]`；12-24 出现模型回“我重试一下”后 `tool_calls=0` 仍以 `done` 收尾；一次简单唱词/短句出现 8 轮 `mc>=2, tc=0` | 网关免费层 429/503（146 次模型健康记录中 5 次逻辑失败、16 次重试，P90 延迟 **37.2 秒**、最大 **115.8 秒**）拖慢并打断执行链；追问式护栏新开 run 冲掉原答案、污染历史；工具结果跨轮不落历史导致续问断片 |

> 注意样本偏差说明：上述 66 条 `usage.jsonl` 里用户确实大量在闲聊/测试短句，所以“0 工具调用”本身不完全等于失败；真正的硬伤是**这些 1 字符的闲聊也被迫每次背着 1.2 万～1.8 万的 prompt 上下文跑，且工具一多就发生隐藏/找不到、相近工具替代**。

---

## 1. 根因分层清单（含代码位置、量级估计与严重度）

评级说明：🔴 = 直接造成数量级级浪费或确定性死循环/误导，优先处理；🟠 = 显著放大 token 或拉低命中；🟡 = 结构性隐患或观测缺口。

### A. 固定输入开销层

| 编号 | 根因 | 代码位置 | 影响机制与量级 | 严重度 |
|---|---|---|---|---|
| A1 | `YoAiRouter` 有工具即强制 REACT，所有闲聊/表情都带全套工具 schema | `src/yoai/routing.py:43-79` | 每次主模型调用固定多背 `tools` schema（实测 48 工具 6,564 tiktoken，桌面含调度/业务工具约 8k+） | 🔴 |
| A2 | `DIRECT` 策略二选一太极端：无 schema 但系统提示带工具文字目录，诱发正文伪工具调用 | `routing.py:8-21` 注释；Core `astream.py:33-44, 126-127`、`react.py:66-81` | 导致不敢用 DIRECT 省 schema；而且 Core 即便 DIRECT 也在系统提示里放 `catalog_text`（当前 49 工具 `catalog_text` 2,870 字符、估 1,657 token，系统提示总约 1,516 tiktoken 已含轻目录） | 🟠 |
| A3 | Core 系统提示 `catalog_text` 与 `tools=` JSON Schema 双份描述工具 | Core `astream.py:33-44`、`registry.py:80-90` | 每个工具名称与摘要进一次系统提示（约 1.5k token），完整描述与参数又进 `tools=`（6.5k+ token）；系统提示还硬编码教模型用 `compose_tool`、`create_code_tool`、`request_capability`（部分在当前配置根本未注册） | 🟠 |
| A4 | Schema 预算被调到 160 直接关闭 Core 聚焦；早期聚焦本身是“多一次 LLM 调用只给目录选名字” | `agent.py` `YOAI_SCHEMA_BUDGET`（默认 `"160"`）；Core `planning.py:180-245` | 工具数 ≤160 时每轮 100% 全量 schema。Core 原聚焦之所以漏 `web_search`，是因为它额外花一次 LLM 调用、让模型只看一行摘要猜工具名，猜错就回退全量或漏装 | 🟠 |

### B. 单轮内上下文膨胀与压缩失效层

| 编号 | 根因 | 代码位置 | 影响机制与量级 | 严重度 |
|---|---|---|---|---|
| B1 | 单 user 轮内工具结果 O(N²) 重发，且 Core 压缩与硬裁剪都按 user 轮切分 | Core `compaction.py:109-140`、`context.py:163-185` | 一次任务跑 5～11 次工具都在一个 user 轮里：摘要压缩直接返回 None，硬裁剪“宁可超预算也保留最后一轮”→ 实测 13 字输入的任务烧出 **125,215** prompt tokens（`mc=7, tc=11`） | 🔴 |
| B2 | 工具结果默认截断上限 16,000 字符，YoAi 未在 `core_kwargs` 传更小 `tool_result_char_limit` | Core `core.py:123`、`config.py:115`；`context_governor.py:228-239` | 单条工具结果最多 1.6 万字符才在 Core 截断；出站 `ContextGovernor` 保留最近 4 条 × 8,000 字符（4 条最多 3.2 万字符），多轮搜索/读文件/命令输出叠加可观 | 🔴 |
| B3 | `ContextGovernor` 总预算线高达 `budget_for_model × 0.9 = 91,800` 估算 token，且不算 `tools` schema | `context_governor.py:219-226, 244-256`、`gateway_provider.py:65`（`govern(messages)` 未传 `tools`） | 它是防爆窗安全阀不是成本阀门；只有在估算 token 超 91.8k 时才走第 4/5 步丢轮/缩短正文 | 🔴 |
| B4 | 旧工具结果直接截成 600 字符存根，无可恢复引用指针，易诱发重读/重搜 | `context_governor.py:155-178, 315-319` | 省了点眼前的 token，但模型失去关键参数/行号/URL 后又调一次工具，整轮前缀再重发一遍（治理收益被二次调用吃回） | 🟠 |
| B5 | `Context` 硬裁剪在单轮超预算时保留全部当前工具消息；`wrap_tool_output` 每条还包不可信标签 | `context.py:177-184`；Core `loop.py:692-700` | 兜底保护在最大单轮场景下等于没有；多工具循环时消息条数与标签开销递增 | 🟠 |

### C. 跨轮历史与持久化层

| 编号 | 根因 | 代码位置 | 影响机制与量级 | 严重度 |
|---|---|---|---|---|
| C1 | assistant 历史长文原样永久重发（实测占历史文本 95% token），无分级摘要/滑窗瘦身 | `history` DB（`fa85` 库 41 条 assistant 共 13,607 字符≈9,216 token）；Core 压缩阈值 86,700 估算 token | 普通聊天 1～5 万 token 区间长期不触发压缩，模型回复越长、后续每轮越贵 | 🔴 |
| C2 | 4 道护栏通过 `_consume()` 新开完整 Core run 追问，追问提示词以 `role="user"` 落库，结果覆盖原答案 | `runtime_tasks.py:393-483`；Core `astream.py:139, 243`；实测 `1820e4c88670.db` 第 7 行残留 `CLAIM_NUDGE` | 每触发一次多一整轮全量 prompt + 工具 schema；污染 user 历史、角色错乱；新文本覆盖旧文本降低回答质量。实测 8 轮 `mc>=2, tc=0` 烧 9 万 prompt | 🔴 |
| C3 | 历史库里残留 9 条 `[模型网关错误]` 助手回复仍在后续每轮重发；`ConversationMemory.history()` 每次压缩叠加一条新的 system 摘要而不合并 | 历史 DB 实测；`src/yoai/conversation_actions.py:168-177, 193` | 历史里堆报错 JSON 干扰模型判断；多次压缩后队首摘要块线性增加且位置在历史前，影响结构与缓存 | 🟠 |
| C4 | 模式提示、知识块、任务板块拼进 `task` 传给 `core.astream`，一旦非空就会随 user 消息原样落库；普通聊天 `change_context` 无 `session_id` 导致任务板 key 恒为 `"default"` | `agent.py:1125-1149`；`runtime_sessions.py:170-181`、`agent_modes.py:32-67`；`runtime_agent.py:110-120`（仅 project 模式设 `change_context`）；`task_board.py:156-157, 287-288` | 潜在持久污染：Plan/Goal 模式提示约 250～500 字、Goal 活跃目标最多 5 个×8 步会反复拼进 user 历史；任务板在聊天模式下所有会话共用 `"default"` 键（24h 过期），存在跨会话看板串台隐患 | 🟠 |
| C5 | 中间工具调用与结果不落长期历史，跨轮续问原始依据丢失 | Core `astream.py:243-245`（只 append 最终 user/assistant 文本） | 跨轮追问细节需重新调工具查一遍；但盲目把全部工具结果存进历史又会让 C1 爆炸——需要“轻量工具摘要+产物引用”而非全量原文 | 🟠 |

### D. 工具发现、选择与装载层

| 编号 | 根因 | 代码位置 | 影响机制与量级 | 严重度 |
|---|---|---|---|---|
| D1 | `discovery=StaticCatalog([])` 恒空，导致 `request_capability` 100% 失败，且工具描述、系统提示、反思提示都在教模型调它 | `src/yoai/agent.py:317`；Core `core.py:253-256`、`astream.py:39`、`loop.py:756-763`、`meta_tools.py:161-171` | 一旦工具被白名单/过滤隐藏，模型调用后必收“未在宿主能力目录中找到匹配”，浪费一整轮模型调用（约 1.3 万～2 万 prompt）+ 工具轮，还经常据此误判“宿主没装这个工具” | 🔴 |
| D2 | `find_tools`、`load_tools`、`list_tools`、`request_capability` 四个发现/装载入口并存，职责重叠且描述有误导 | `agent.py:676-712`（`list_tools`）；`tool_resilience.py:395-468`（`find_tools`/`load_tools`）；`CORE_ALWAYS`（`tool_resilience.py:203-212`）同时常驻 `list_tools, find_tools, load_tools, request_capability` 4 个查找类工具 | 模型不知道该调哪个；`list_tools` 用 `json.dumps(..., indent=1)` 带全量 description 输出 **3,241 tiktoken**；`load_tools` 非披露模式下实际无效但仍在工具列表里 | 🟠 |
| D3 | 白名单/渐进披露重算时 `_apply_tool_filter` 清空重建 `registry._tools`，顺序与集合随任务关键词变化；动态发现工具在显式 `tool_filter` 模式下可能被下一次白名单重建清掉 | `agent.py:714-774`（:772-773 `reg._tools.clear()`） | 工具数组和系统提示 `catalog_text` 每轮可能变 → **前缀缓存从 system 提示起就失效**；白名单重建只取 `self._all_tool_specs` + 披露模式部分 meta，Core `request_capability` 运行时新注册但不在 `_all_tool_specs` 的工具会被抹掉 | 🟠 |
| D4 | 相近常驻替代与词表预装载局限 | `tool_resilience.py:214-265`（`DISAMBIGUATION_HINTS`、`PRELOAD_KEYWORDS` 20 个固定词条，最多预装 2 个） | `DISAMBIGUATION_HINTS` 只改了工具完整 `description`，而 `catalog_text` 取的是 `summary`（可能不含追加提示）；关键词预装载对指代、省略、口语触发召回有限 | 🟠 |

### E. 计量、缓存与可观测性层

| 编号 | 根因 | 代码位置 | 影响机制与量级 | 严重度 |
|---|---|---|---|---|
| E1 | `provider.total_usage` 全进程共享，用前后差值算单 run token，并发会话/定时任务/旁路串账 | `gateway_provider.py:49, 72-77`；`runtime_agent.py:87, 132`；`runtime_tasks.py:600-603` | 单 run 账上的 prompt_tokens 不等于该 run 实际发送的 prompt tokens（如 1 次调用却记 44,948）；并发时重复计费统计 | 🔴（导致误判与错误优化方向） |
| E2 | `cached_tokens` 与 `reasoning_tokens` 在 `GatewayModelProvider` 组装 `TokenUsage` 时丢弃；治理统计 `last_governance` 不落盘 | `gateway_provider.py:111-119`、`runtime_helpers.py:118-123` | 无法计算前缀缓存命中率（无法判断“账面 prompt 高但实际缓存命中便宜”还是“真全量未命中”）；无法评估现有 ContextGovernor 收益 | 🔴（观测缺口） |
| E3 | `model_health` 的 `role` 按主链默认 `"main"` 记录，旁路补标签等后台模型调用混入主对话健康与重试统计；146 次调用 169 次尝试（重试率约 15.5%） | `model_failover.py:152, 560-565, 608-611`；`runtime_evolution.py:69, 78` | 重试直接重发大 prompt 并增加 TTFT/延迟（P90 延迟 37.2s）；429/503 重试期间还可能触发上层超时放弃与再重试 | 🟠 |
| E4 | 工具失败与 run 状态记账口径失真：`tool_failures` 72 次只记 1 次，`status` 65/66 为 `done`（修复前） | `runtime_tasks.py:600-608` 及周边 `tool_timing` 统计 | 命中率、工具可靠性、评测门禁指标被严重高估 | 🟠 |
| E5 | Core 导入源环境陷阱：全局 `YAI_CORE_SRC` 设了源码目录，但直接跑 Python 时 site-packages 排在 `sys.path` 前面会导入**旧版 Core**（无 `context_max_tokens`/`estimate_tokens`） | 实测系统 Python314 site-packages `AgentCore.__init__` 不支持 `context_max_tokens`，被 `agent.py` 的签名守卫**静默跳过**；安装版 Python 是 0.62.7 正常 | 开发与跑脚本时容易在“旧 Core 无 token 预算、无压缩 max_tokens”的状态下得出完全错误的结论；YoAi 应有运行时 Core 版本自检告警 | 🟠 |

---

## 2. 先把“命中率”和“开销”变成可计算的指标

没有分口径的指标，优化只能靠体感。建议把所有指标拆成两套，写入每次 run 的记录里。

### 2.1 成本指标（按每个真实用户 run 聚合，含所有子调用与重试）

1. `first_call_prompt_tokens`：本 run 第一次主模型调用的 prompt tokens（反映固定底座 + 跨轮历史负担，不受后续工具膨胀干扰）。
2. `total_prompt_tokens` / `total_completion_tokens`：本 run **所有**模型请求（主循环每次迭代 + 所有护栏追问 + repair/self-check + compaction 摘要 + 证据分类 + 子代理 + 底层 HTTP 重试尝试）的真实 `usage` 求和，按 `run_id` 归集，不再用共享计数器差值。
3. `side_prompt_tokens_ratio`：旁路/护栏/compaction/子代理 prompt tokens 占总 prompt 的比例。
4. `tools_schema_tokens_est` 与占比：每次调用 `tools=` 序列化后的估算 token（用校准后的估算器）及其占 `prompt_tokens` 比例。
5. `cached_tokens` 与 `cache_hit_ratio = cached_tokens / prompt_tokens`：透传落盘；若网关响应里**根本没有返回该字段**记 `None`（“不支持上报”），不要记 `0`（“0 命中”）——两者意义完全不同。
6. `context_governor` 收益指标：把 `saved_tokens`、`tool_results_folded`、`messages_dropped` 写进调用日志，关联观察“折叠之后是否紧接着重复调用同一工具”的比率（`refetch_after_fold_rate`），防止假省 token。

### 2.2 命中率指标（6 个维度分别度量，不再混为一个词）

1. **工具 Top-1 / Top-3 选择命中率**：给定任务，模型首次调用的工具是否就是标注的最优工具（Top-1），或首次候选集合是否覆盖正确工具（Top-3）。
2. **首轮 schema 可达率（Recall of Injected Schemas）**：任务需要的正确工具，其完整 JSON Schema 在**第一次模型调用**时就已经在 `tools` 里的比例。这个指标专门抓“渐进披露漏装目标工具”——如果首轮 schema 可达率低，后面再多轮发现都是亡羊补牢。
3. **发现收敛成本**：需要经过 `find_tools`/`list_tools`/`request_capability` 才能调到目标工具的任务占比与平均额外模型轮数；以及 `request_capability` 空命中率（改造前恒为 100%）。
4. **工具有效成功率**：按真实业务结果判定，而非只看 Python 异常——`web_search` 全部源失败或 `fallback` 后仍空结果/全低相关、`shell_run` 返回非零退出码、工具返回 `{"error": ...}` 结构、`file_read` 路径越权/不存在，都计为失败；区分“参数错误”“权限拒绝”“上游服务错误”“业务无结果”。
5. **检索注入有用率**（用于知识库/记忆注入）：分两个子指标——
   - 召回率/覆盖：相关记忆是否被检索到（有标注集时算 Recall@K）；
   - 精度/干净度：注入的条目里真正与当前问题相关、被模型最终回答实际采用的比例（防止为了把 0/30 提上去而狂塞无关记忆涨上下文）。
6. **任务一次通过率与假行动率**：不触发任何追问/repair 即成功交付的 run 比例；以及“回复含已完成/将重试承诺但实际 0 工具收据”的比例（改造前已有 `claim_guard`/`action_guard` 触发日志，把触发次数和触发后是否真正拿到收据一并落账）。

---

## 3. 优化总体思路

围绕四句话改，不推倒重来：

1. **先修账本，再动结构**：没有按调用归属的 token 账和前缀缓存账，任何优化效果都测不准，必须第一步做（纯观测、零行为风险）。
2. **把“落库的用户历史”和“发给模型的上下文”分开**：用户历史落库永远只存干净的用户原话与最终有效答复；模式说明、任务板快照、知识注入、护栏纠偏、检索摘要都走**运行时组装视图**，绝不伪装成 user/assistant 发言写进数据库。历史读取侧做分级瘦身（保事实、压长文），出站前做统一预算。
3. **工具发现收敛成“一套搜索、两个入口（底层同一个函数）”**：`request_capability` 接上真实可发现目录（修复恒空 `StaticCatalog` 死胡同，同时让它和 `find_tools` 共用同一个搜索后端与权限过滤）；合并精简 `find_tools`/`load_tools`/`list_tools` 的冗余。schema 注入从“全量 vs 全藏”改为**“稳定的小核心 + 本地零延迟打分按需扩容 + 会话内只增不删保缓存”**。
4. **工具循环内的成本治本级在“工具结果”，不在反复重开 run**：单 user 轮内用出站治理把老工具结果压成**带关键字段和取回路径的结构化摘要**，让循环内上下文增长接近 O(N) 而非 O(N²)；护栏纠偏改为**单次、合并优先级、当轮内完成、不落用户历史、不乱覆盖答案**。

所有特性都用独立环境变量/配置开关灰度，默认从保守档起步，离线门禁达标后再翻默认值，可一键回滚。

---

## 4. 分阶段实施方案

### 阶段 0：账本校准与离线测量基座（预计 1～2 天，纯观测零行为变化）

#### 0.1 用 `contextvars` + 调用点标签替代 `total_usage` 差值

- 新增轻量模块（如 `src/yoai/models/call_context.py`）：
  - 定义 `ContextVar`：`current_run_id`、`current_purpose`（取值：`main_loop` / `guard_claim` / `guard_action` / `guard_repair` / `guard_selfcheck` / `compaction` / `evidence_classify` / `subagent` / `title` / `background`）、`http_attempt_index`。
- 在 `GatewayModelProvider`（以及 `CoreAnthropicProvider` / Responses 路径统一封装）每次**拿到真实 `ModelResponse.usage` 的地方**（注意要在底层 adapter 每次 HTTP 尝试后记录，而不只是最终成功那一次——若 adapter 提供逐次 attempt 回调或把每次尝试 usage 汇总在 `last_call_meta.attempt_usages` 中，优先取逐次 usage；网关若失败响应不带 usage 则记 `prompt_tokens=0, unknown_billed=True`）：
  - 写入独立 JSONL 文件 `runs/model_calls.jsonl`（一行一次模型逻辑调用或一次 HTTP 尝试，字段：`ts, run_id, session_id, purpose, model_id, provider_id, ok, status, prompt_tokens, completion_tokens, cached_tokens, reasoning_tokens, attempts, latency_ms, tools_chars, messages_chars, governor`）。
  - `run_id` 和 `purpose` 的传递：在 `runtime_tasks.py` 主任务入口用 `contextvars` 包裹整个 async task；后台任务（`_schedule_evidence_classify`、`compaction`）在创建 asyncio task 前 `ctx = contextvars.copy_context()` 并显式设 `purpose="evidence_classify"`，避免自动继承父上下文后把后台调用又算回刚结束的 `run_id`！（Python `asyncio.create_task` 默认会拷贝当前 contextvar——**这是必须显式覆盖 `run_id=None, purpose=...` 的坑**，否则旁路调用又会串到原 run 名下。）
- 在 `GatewayModelProvider` 透传缓存字段：
  - `openai_compat_adapter` 已解析 `cached_tokens` / `reasoning_tokens`（`openai_compat_adapter.py:617-625`），让 `TokenUsage` 若不支持这两个字段，则在 `GatewayModelProvider` 里直接读 `result.meta["usage"]` 原始字典累加到 `self.total_usage["cached_tokens"]`、`self.total_usage["reasoning_tokens"]`，写入 `model_calls.jsonl` 时区分 `cached_reported: bool`（判断 `raw_usage` 或 `prompt_tokens_details` 是否真实存在该键，而不只看值是否为 0）。
- `usage.jsonl` 保留兼容字段，但数值改为**从本 run 的 `model_calls` 记录聚合求和**（旧无 `run_id` 历史记录保留原样）；`model_calls` 改为真实的本 run 逻辑模型调用次数，`http_attempts` 单独新增一列记录含重试的真实 HTTP 尝试数。`status` 与 `tool_failures` 按真实失败口径写。

#### 0.2 修正工具失败与状态判定

- 在 runtime 收集 `TOOL_RESULT` 时综合判断 `ok`、`error` 字段、以及返回内容是否为 `{"error": ...}` JSON 或含明确 `exit_code != 0`（仅对 `shell_run` 等有明确结构的工具解析，不做粗暴全文关键词匹配以免误判正常文本）。
- 写 `usage.jsonl` 时若本轮发生过模型网关错误（现有 `638bc3d` 已修一部分）或未恢复的模型异常，状态写 `failed`；有工具失败但模型已自行恢复并交付的写 `done` 但保留 `tool_failures > 0`。

#### 0.3 建立零 API 成本的离线回放器 B1（解决“一改就要打真模型、撞上 429”的痛点）

- 新增工具脚本 `tools/context_replay_bench.py`：
  - 用录制假模型（`ScriptedModel` 子类，记录每次 `achat` 收到的 `messages` 与 `tools`，并在指定轮次回放预设 `ToolCallRequest`）驱动真实的 `YoAiAgent` 与 runtime 上下文组装逻辑。
  - 预置三类固定场景（脱敏合成数据，不提交用户隐私原文到仓库）：
    - S1 纯闲聊/表情短输入（1 字～10 字），空历史 / 40 轮历史；
    - S2 多轮搜索任务（模拟 `web_search` 返回 8～10 条带摘要 JSON，每次 6,000～12,000 字符），跑 5～8 轮工具；
    - S3 代码/文件任务（`file_read`/`grep_search`/`file_patch` 混合 8～12 次工具调用）。
  - 输出指标：每次模型调用的 `tiktoken`（若本机有）或校准 token 数、`tools` schema token、系统提示 token、工具结果累计 token、历史 token、估算整轮累计 prompt token、Core 内部 `ctx.total_cost()` 与真实估算 prompt 的偏差、护栏触发次数。
  - 这样每次改 `ContextGovernor`、schema 路由或历史瘦身，**1 秒内、零 API 费用、不受 429 影响**就能跑出精确的边际变化。

#### 0.4 运行时 Core 版本自检（防 E5 导入陷阱）

- 在 `YoAiAgent._configure_core` 启动时检查 `yai_core.__file__` 与 `context_max_tokens` 参数支持情况：
  - 若 `YOAI_MODEL_CONTEXT_WINDOW`/`context_max_tokens` 本应生效但底层 `AgentCore` 签名不支持（说明导到了旧 site-packages Core），记录明确 WARNING 诊断并发到前端日志/自检页（提示当前加载的 Core 路径与版本，建议锁定或检查 `PYTHONPATH`），不再静默降级。
  - 离线测试/脚本统一在 `conftest.py` 或启动脚本里确保 `core.lock.json` 对应 Core src 位于 `sys.path` 最前（`YAI_CORE_SRC` 若为 `<core>/src` 直接插 `YAI_CORE_SRC`，若为根目录插 `YAI_CORE_SRC/src`，并校验 `yai_core.__file__` 落在该路径内）。

**阶段 0 验收**：跑现有全量 pytest 与 runtime 副本一致性测试，不引入任何模型行为变化；打开一次真实短对话后能在 `runs/model_calls.jsonl` 里看到带 `run_id` 和 `purpose` 的逐次记录，主 run 结束几秒后出现的 `evidence_classify` 记录 `run_id=None`，且 `usage.jsonl` 不再把它算进下一句对话。

---

### 阶段 1：P0 快赢（护栏收口 + 发现链修复 + 历史防污染与清理，预计 2～3 天）

目标：不改模型、不改 Core，先把确定性的浪费和死胡同堵死。

#### 1.1 护栏纠偏从“新开 run + user 落库 + 覆盖原文”改为“单轮最多一次、合并优先级、不进长期历史”

改动位置：`apps/desktop-tauri/runtime/runtime_tasks.py`（393～483 行区段）与 `src/yoai/` 下相关 prompt 模块。

- **优先级合并与封顶**：一个用户消息整个生命周期最多触发 **1 次**额外纠偏 run（保留硬上限保护）。优先级按“事实证据”从高到低排序，先判第一个命中的，不再顺序叠加：
  1. 若有明确 `verified_failure` 验收失败 → 走 `repair`（优先于自检）；
  2. 若做过高风险写操作且触发 `should_self_check` → 走 `self_check`；
  3. 若有动作动词的真实未执行宣称（`should_reask`）或高置信空头承诺（`is_stall_text`）→ 走合并后的 `action_promise_prompt`（先收紧 `is_stall_text` 负样本，见下）。
- **不落用户历史**（关键）：纠偏文本不再作为新 user 任务持久化。两种实现二选一，推荐 A：
  - A. 用 `ConversationMemory` / `ConversationActions` 包装层记录本次追加写入的 `(hide_from, hide_until)` 区间，纠偏 run 结束**立即在同一轮收尾前把注入的 nudge user 消息隐藏**（`ConversationActions` 已有现成的按区间隐藏读视图、底层原文仍可审计的机制，无需改 Core），这样后续所有轮次 `history()` 都看不到这条内部提示；同时注意**追加 run 产生的新 assistant 答复**如何处理——若采纳为最终回复，用一条干净的消息替换/保留（保留原始回答的审计副本在 run trace），不把 nudge 暴露为 user。
  - B. 更彻底的做法（推荐与阶段 2 的历史视图解耦一起落地）：给 `core.loop` 提供一次性的“当轮瞬态纠偏”能力——直接复用当前 `ctx` 追加一条 `role="system"` 或临时 `user` 消息并在**同一个 `Context` 内**续跑 ReAct 1～2 步（不新建 `Context`、不重发全部历史、不写 `append_history`）。Core 的 `_react_cycle` 是内部方法但公开可读，若不便于直接调用其内部函数，就用方案 A 的包装层隐藏兜底，保证**零污染落库 + 单次封顶**。
- **不盲目覆盖答案**：记录 `original_text`。仅当纠偏后产生了有效结果（`receipts_after > receipts_before`，或 repair 后 verification 不再失败，或模型明确给出了包含新事实的实质回答）时才替换 `text`；若纠偏后仍然 0 工具且回复只是要求用户补充/再次空承诺，保留原回答的核心内容并附上简短诚实的未执行说明（而不是让 nudge 后的答非所问冲掉原文）。
- **收紧 `is_stall_text` 误伤**（`src/yoai/models/stall.py`）：
  - 现在 `_PROMISE_END_RE` 里有“看 / 找 / 跑 / 改 / 确认 / 处理”等宽泛动词，非承诺排除词 `_NON_COMMITMENT_HINTS` 只看当前最后分句——像“我们来玩个游戏吧，你先看我表现，我马上就来”这种分句可能被误命中；要求尾句承诺**必须同时满足**：含即时行动副词（`马上|现在|这就|立刻|重新|再` 与动词紧邻）**或**整段回复长度 < 40 字且不含已完成事实；对唱歌、讲故事、角色扮演、安慰等纯生成任务增加负样本上下文判定（用户输入无检索/执行/修改意图词时不走工具强制纠偏，尤其 `action_promise_prompt` 不应硬逼模型去“调工具唱歌”）。
  - 建立**负样本回归集**：把历史里 8 个 `mc>=2, tc=0` 的真实输入和模型回复（以及“我唱给你听”“马上来”等生成场景）作为测试用例，确保 100% 不触发工具强制追问；保留 12-24 截图原案例（“模型服务在维护……我重试一下。”）100% 能正确触发或已由 fail-closed 拦截。

#### 1.2 修复 `request_capability` 死胡同：接真实可发现目录 + 与 `find_tools` 共用搜索后端

改动位置：`src/yoai/agent.py:317` 与 `src/yoai/tool_resilience.py`。

- 新增一个轻量类 `YoAiToolCatalog`（实现 Core `discovery` 需要的两个方法：`async def discover(self, need: str, *, task: str, available: list[str]) -> list[ToolSpec]` 与 `def list_discoverable(self) -> list[dict[str, str]]`）。
  - 候选集来自 `agent._all_tool_specs`（动态读取，包含会话内插件热加载的新工具，但不要包含 Core 动态临时工具）。
  - `discover` 内部直接调用现有的 `search_tool_specs(agent, need + "\n" + task, limit=...)`（或按 `need` 与 `task` 分别加权打分合并），过滤掉 `available`（已注册的）后返回**原始 `ToolSpec` 对象**（不经 `StaticCatalog` 的 `build_spec(fn)` 重建，完整保留原 schema、描述和扩展属性）。
  - **权限与安全过滤必须在返回前做**（关键安全边界）：
    - 若当前是子代理（`allow_subagents=False` 或子代理上下文），绝不返回 `spawn_agent`、`spawn_agents` 及一切明确列入子代理禁用清单的工具；
    - 若当前是定时任务/业务任务/IM 无人值守会话（存在 `tool_filter` 白名单或 `NEVER_UNATTENDED` 限制），`discover` 的候选必须**先与当前 `tool_filter` 允许集、`skill` 白名单或无人值守允许集求交集**，不能因为工具原本被白名单排除，反而通过 `request_capability` 绕道把它注册进来！（对“用户当前会话白名单暂时没装载、但属会话可加载全集”的工具允许发现；对“策略明确禁止”的工具一律不可发现。）
  - 保持 Core 在 `request_capability` 前的 `authorize_tool_call` 权限闸照常工作（Core `meta_tools.py:115-121` 自动执行）。
- 同时修 `_apply_tool_filter`（`agent.py:714-774`）：
  - 目标工具集除了白名单内 spec，**保留会话内已经通过 `request_capability` / `find_tools` / `load_tools` 动态装载的工具集合 `_dynamic_tools`**（只要它们没超出硬安全策略边界），不再出现“刚发现装载完，下一轮关键词变了就被 `_tools.clear()` 抹掉”的情况。

#### 1.3 收敛工具查找入口的冗余与臃肿输出

- `list_tools`（`agent.py:676-712`）：
  - 去掉 `indent=1` 改紧凑 JSON 或紧凑文本行（`name: 40字内摘要`）；摘要截断到 40～60 字符、不带换行符。
  - 非披露模式下没有区分价值时，给模型的描述引导改为“仅当你连工具名都不确定时才调用；平时优先直接看已给工具或用 `find_tools` 按关键词查”，减少模型没事先调一次 `list_tools` 白烧 3,200 token 的行为。
- `CORE_ALWAYS`（`tool_resilience.py:203-212`）清理：
  - `request_capability`（Core meta）已能真实发现工具后，`find_tools` 与 `request_capability` 二选一作为面向模型的主力发现入口即可（Core 的 `request_capability` 是 meta-tool 会自动从目录发现；YoAi 的 `find_tools` 走普通工具执行）。
  - 推荐统一方式：保留 `find_tools` 作为轻量搜索（schema 很小、不需要审批弹窗），在 `discovery` 配置里继续支持 `request_capability`（兜底兼容 Core 提示），但在 `CORE_ALWAYS` 里去掉 `load_tools`（普通工具且非披露模式无意义），并让 `find_tools` 在披露模式下直接完成自动装载（现有逻辑已支持）。进一步评估是否把 `find_tools` 与 `list_tools` 合并成一个 `tool_search(query="", limit=6, load=True)`——合并能少一个常驻工具名，但要同步更新引用这两个名字的测试与 `CORE_ALWAYS`，放在阶段 1 单独小步提交、不强行和目录修复绑在一起。
- 修正 `catalog_text` 与 `description` 提示不一致（D4）：`ToolRegistry.catalog` 的 `summary` 若只取首行前 N 字，`DISAMBIGUATION_HINTS` 追加在末尾就进不了系统提示目录。检查 `catalog()` 的摘要生成规则，确保易混淆区分句的**核心半句**放在 `description` 的第一句（前 40 字内），让目录摘要和完整 schema 都能吃到区分提示，且控制长度不膨胀。

#### 1.4 堵住“注入块拼进 user task 落库”的源头 + 可逆清理历史污染

- 源头分离（`src/yoai/agent.py:1125-1149` 与 `runtime_sessions.py:170-181`）：
  - 原则：传给 `core.astream` 的 `task` 尽量保持**干净用户原文**（或仅在 Core 内部需要时保留，但写入持久化 `memory` 时剥离包装前缀）。
  - 在 `ConversationMemory` 的 `append_history` 方法里做防护（YoAi 包装层，零 Core 改动）：
    - 若收到 `role="user"` 的落库文本含有系统拼接标记（如尾部含 `\n\n【当前请求】\n`），提取 `【当前请求】\n` 之后的真实用户原文写入底层 store（前面注入的临时知识块/任务板快照**不落历史**）；识别并跳过护栏 nudge 文本（作为兜底保险，与 1.1 双保险）。
  - 模式提示（Plan/Goal）改为**当前轮瞬态 system 提示**：在 `YoAiAgent` 侧通过包装模型的出站或 `Context` 消息处理注入当前轮（注意位置放在当前轮附近而不是头部 `transient_system`，理由见 5.3 前缀缓存稳定性一节），确保每轮模式切换即时生效、历史里只留用户真实输入、历史 UI 也不会出现满屏的“【当前处于 Plan 模式…】”。
  - 顺带修普通聊天任务板 key：`SessionManager` / `SessionManager` 创建聊天 session agent 时给 `change_context` 注入 `"session_id": session.id`（核对 `session.py` 统一在 session 工厂注入，而不是每个调用方各写各的），避免所有聊天共用 `"default"` 看板串台。

- 存量历史污染的可逆清理（提供独立小工具 `tools/cleanup_history_context.py`，**默认 dry-run，加 `--apply` 才执行**）：
  - 先对每个待改 DB 做备份（`xxx.db.bak-YYYYMMDD-HHMM`）。
  - **优先用 `ConversationActions` 隐藏机制而非物理删除**：找到命中以下特征的 user 行下标——系统护栏追问原文（`CLAIM_NUDGE` 前缀、`action_promise_prompt` 固定开头、repair/self-check 固定提示前缀）——记录 `kind="hide", hide_from=idx, hide_until=idx+1` 区间隐藏，使模型视图与 UI 默认视图不再看到，原始 DB 行完整保留可随时撤销。
  - 对 9 条含 `[模型网关错误]` 的 assistant 行：同样用 `ConversationActions` 隐藏对应单条下标（若对应 user 提问也只剩报错而无价值，可成对隐藏该轮；保守起见只隐藏 assistant 错误行、保留用户原提问），**不改动原始 SQLite 内容**。

#### 1.5 知识库空库短路 + 低风险高置信事实自动入库闭环（先止血空转，再小步蓄水）

- `context_block` 空库短路（`agent.py:1136-1142`）：在 `KnowledgeStore` 上缓存正式条目计数（`list_entries` 或专用 `count()`，变更时失效），当正式条目数为 0 时直接跳过检索与渲染，省掉每轮无谓查询与异常风险。
- 解决“永远 0 入库”的机制死结（谨慎开启，避免记忆污染）：
  - 当前 `extract_candidates` 大多进 pending 等人工确认。方案：**只把极高置信度的显式记忆指令自动落正式库**（如用户明确说“记住：…”、“以后我叫你…”、“我的偏好是…”、“以后都默认…”等窄触发模式，且内容不含临时密码/token 等敏感字段——复用现有 secret/key 脱敏过滤），其余保持进 pending 待确认不变。
  - 自动落库的高置信事实设置 `source="auto_explicit"`、可在知识页一键删除/撤销；这样 `context.json` 和知识库能逐渐有少量真实、干净、高价值的条目，`context_block` 才真正有东西可注入。
  - 知识注入本身加**相关性与篇幅硬约束**：即使库里有数据，每次 `context_block` 最多取 **2～3 条**、总注入块限制在 **600～800 字符**以内（当前 `YOAI_KNOWLEDGE_CONTEXT_CHARS=1400` 偏大，1400 中文字约 1,000+ token，无关注入反而稀释注意力并烧 token）。注入后记录事件供阶段 2 统计“注入有用率”。

**阶段 1 验收标准**：
- 新增 pytest 覆盖：护栏追问后 `agent` 的 `history()` 视图**不含**任何 nudge 字符串；单用户消息最多 1 次额外纠偏；`YoAiToolCatalog.discover` 能命中未常驻的 `kb_query`/`grep_search` 等工具，且在无人值守白名单/子代理禁用场景下不会返回越权工具；`_apply_tool_filter` 重建后动态装载工具不被误删；`【当前请求】` 前缀注入非空时落库 user 仅为原文；任务板按真实 session id 隔离。
- 存量清理工具 dry-run 报告列出 9 条错误 assistant 行和 ≥1 条 nudge user 行的精确位置，`--apply` 后模型读取 `history()` 不再包含它们，原始 DB 备份可还原。
- 离线回放器 B1 对比：同一 S2 多工具任务在 P0 后减少了无效发现/护栏循环，单轮历史读取不含内部追问与报错 JSON。

---

### 阶段 2：P1 结构性降本与工具命中率（核心收益来源，预计 4～6 天，分项独立开关灰度）

这一阶段解决最硬的四块：固定 schema 底座、单轮内工具 O(N²) 重发、历史 assistant 长文滚雪球、前缀缓存稳定性。

#### 2.1 工具 schema 智能精简：核心轻量模式 + 本地打分扩容 + 会话内“只增不删”

开关：`YOAI_TOOL_ROUTE_V2`（默认 `"0"` 起步，离线门禁通过后翻默认）。

设计要点（专门避开历史上 Core 聚焦和旧 DIRECT 踩过的两个坑）：

1. **不搞“额外一次 LLM 调用选工具”**（那是 Core `planning.py:198-216` 聚焦又贵又会漏 `web_search` 的原因）。改为纯本地、毫秒级、零 API 成本的混合打分：
   - 复用并升级 `search_tool_specs` 的匹配逻辑：关键词/BM25 + 工具中文别名与场景词表（把现有 `PRELOAD_KEYWORDS` 从 20 个工具补全到全部可选工具，并增加口语同义词，如“搜一下/查查/网上有没有”→`web_search`，“看屏幕/截图/点一下”→电脑族工具，“定时/几点提醒”→调度工具，“记下来/知识库”→区分 `kb_*` 与 `remember_*`）+ 指代承接（若上一轮刚调过 `web_search`，本轮出现“再跑一次/换个词再搜/继续查”则预装 `web_search` 和查询改写相关参数上下文）。
2. **三档工具集策略**：
   - **轻量核心模式（纯闲聊/简单问答/无工具意图）**：当输入满足高置信非工具条件（如短表情/单字/纯寒暄，无搜索/文件/修改/查询外部事实意图词；可用 Core 父类 `AdaptiveRouter` 规则 + YoAi 轻量规则判定，**不额外调 LLM**）时，不注入全部 50～60 个工具，只注入一个精简但**真实可 function-call** 的核心集（建议 8～10 个，如 `web_search`、`web_fetch`、`file_read`、`file_list`、`now`、`memory_query`、`find_tools`（精简合并版）、`remember_fact` 等）。
     - 关键点：**既传这些核心工具的真实 JSON Schema，也让系统提示里的 `catalog_text` 与当前实际可见工具保持一致**（通过 `registry` 白名单自然一致）。彻底消除旧 DIRECT“只给文字目录不给 schema”的弊端。schema 体量从约 6.5k～9k tokens 降到约 **1.5k～2.2k tokens**；若模型判断仍需其他工具，调一次 `find_tools`（会立即自动装载并扩入本轮 schema）即可，不会死锁。
   - **任务模式（有明确工具任务）**：`精简核心集 + 本地打分 Top-K 预装载工具 + 本会话已装载工具`，首轮直接把最可能用到的 12～22 个工具完整 schema 注入（常见搜索/读写文件任务首轮 schema 可达率目标 ≥95%，0 发现轮直接调用）。
   - **全量兜底**：当模型在一轮里出现工具调用失败或明确说缺工具、或本地打分置信度低于下限且输入涉及复杂任务时，下一轮自动扩回更大的安全子集或全量（有界，最多一次），保证能力上限不被阉割。
3. **会话内工具集合“只增不删” + 稳定排序（保护前缀缓存与命中率）**：
   - 不要每轮因为用户新说了一句不同关键词就把上一轮已经装载、模型已经见过的工具卸载掉（卸载既可能让模型想继续用却找不到，又会改动 `tools` 数组导致前缀缓存失效）。
   - 改为维护一个会话级 `active_tool_names: set[str]`：初始为当轮预装集合，之后**只往里面加**（上限如 35～40 个 schema，达到软上限后再按 LRU 淘汰最久未出现在模型视野中的非核心工具），并且**传给 `tools=` 的 schema 顺序固定**（按 `CORE` 顺序再按首次加入时间/名称稳定排序，而不是 dict 插入/清空顺序）。
   - 同步修改 `_apply_tool_filter`：不再粗暴 `reg._tools.clear()` 清空后重排导致顺序抖动；若确需增删，按稳定排序重建，并尽量只在 `active_tool_names` 真的变化时才动 `registry`。显式 `tool_filter` / `skill` 白名单收紧时仍以安全白名单为硬上限（安全策略优先于缓存优化）。
4. **消除“相近常驻替代”**：
   - 本地预装载引入**工具族成对规则**：如任务涉及文件读取/查看目录，`file_list` 与 `file_read` 成对进入；涉及项目资料/知识检索时，`kb_query` 与 `memory_query` 若无法 100% 确定边界，优先一起放进 schema（只差一个工具几百字符 schema，比选错工具再重跑一轮省得多）；确需单选时在 schema `description` **首句**用判别式短句 + 1 行具体例子区分（例：`memory_query`：“查你记住的用户个人信息/偏好/历史事件（如‘我生日哪天’）。查文档资料请用 kb_query。”；`kb_query`：“查项目知识库里的笔记/资料/文档。查个人事实偏好请用 memory_query。”）。
   - `kb_delete` 等危险工具**绝不放进预装或常驻**（它们本来就不该因为本地关键词误命中而主动出现在模型面前；保留按需显式发现/用户指令触发，并继续受原权限审批策略约束）。

#### 2.2 Schema 描述与参数瘦身（保参数名和语义不动）

- 离线测量显示 `kb_write`（1,053 字符 schema / 403 字符描述）、`lsp`（907 / 341）、`task_plan_update`（732 / 243）等工具 description 很长，很多字段参数重复描述。
- 做法：逐个审查 Top 20 大 schema 工具的描述与 JSON Schema 参数 `description` 字段，把冗长使用教程从工具 `description` 中提炼为一句话职责 + 关键约束，细节参数说明收敛进对应字段（避免同一句话在工具级描述和每个参数 `description` 里重复三遍）。**不改任何参数名、类型、必填项与默认值**，确保所有现有调用与 prompt 例子兼容。
- 配合 2.1 减少单次注入工具数，这块在任务模式下预计还能把每个工具平均 schema token 再压 15%～30%（以 B1 离线测量为准，不做拍脑袋预期）。

#### 2.3 工具结果“分层留存 + 可恢复存根”治理，真正压住单轮 O(N²) 膨胀

开关：`YOAI_TOOL_RESULT_SLIM_V2`（默认 `"0"` → `"1"`）。

目标：在不动 Core 源码的前提下，利用现有的 `ContextGovernor` 出站钩子（已经每次模型调用前都会跑），把单轮内工具上下文增长压住，同时避免“折叠太狠导致模型反复重读”。

1. **把 `tools` schema 纳入预算口径**：扩展 `GatewayModelProvider._govern_outbound(self, messages, tools=None)` 与 `ContextGovernor.govern(messages, tools=None)`（`tools` 参数默认 None 兼容旧调用），`_over_budget` 把 `tools` 估算 token 算进去。并且**不要改 `ContextGovernor` 的去预算触发逻辑导致误丢当前任务**，只是把真实固定开销算清楚。
2. **调整工具结果留存参数默认值（仅在 V2 开关开启时生效，旧配置显式设过 env 的尊重用户设置）**：
   - `keep_recent_tools`：从 4 → **2**（只有最近 2 条工具结果保留完整细节）；
   - `tool_output_max_chars`（新结果截断）：从 8,000 → **4,000 字符**（仅对超长单条结果做头尾保留截断；代码/文件类保留行号区间提示）；
   - `old_tool_output_max_chars`（旧结果折叠）：从 600 → **450～600 字符**，但把“简单掐头去尾”升级为**按工具类型抽取关键字段的结构化存根**（纯本地规则、零模型调用）：
     - 搜索结果：保留查询词、`succeeded`/`fallback_used` 状态、前 3～4 条结果的 `标题 + URL + 核心相关摘要 100 字`（若原结果相关度低，保留低相关标记，防止模型误以为已找到）；
     - 文件读取/代码：保留文件路径、起止行号、函数/类名大纲或关键行预览（500 字符内）；
     - 命令/shell：保留命令、退出码、末尾错误关键行（stderr 最后 15 行摘要）与输出总行数；
     - 通用兜底：前 200 字符 + 后 250 字符。
3. **建立可恢复引用（解决 B4“折叠后被迫重搜”的核心）**：
   - 工具原始完整结果在 Core 里本来就落在本轮 ctx（`ContextGovernor` 只是在发往模型的副本上折叠，原始 ctx 和审计轨迹仍在）；但为了跨轮/压缩后仍可追溯，把超过 4,000 字符的工具完整返回在 runtime 侧顺手落盘到本会话产物目录（`data/runs/tool_outputs/<run_id>/<call_id>.json` 或会话 artifacts 目录），在折叠存根末尾附一行极短指针：`[完整结果已存 <短路径>，需细节可用 file_read 按行段读取]`。
   - 注意路径权限：`data/runs/tool_outputs/` 需加入当前会话 `file_read` 的允许读取范围（或通过专门的只读 `read_tool_output(call_id, start, end)` 内部工具按句柄读取，避免开放宽泛目录权限——用专用小工具更安全且不会暴露其他 run 文件，推荐专用只读句柄工具 `read_artifact` 或扩展现有只读读取接口的白名单路径）。句柄要**绑定当前 session_id 校验归属**，防止跨会话读取他人产物。
4. **去重缓存**：同一轮内若模型连续 3 次调用**完全相同工具+完全相同参数**且结果未变，第 2、3 次返回极短重复提示（如 `与上方第 2 次调用参数完全相同，结果未变，请勿重复调用；如需刷新请改变参数`）并计入工具循环停滞提示——避免模型卡死在重复调用同一失败/相同结果工具上（Core 已有部分失败反思提示，但相同成功结果的重复读取同样烧钱）。

**估算收益机制**（目标区间待 B1 实测）：单轮 10 次工具调用场景下，因为第 3 条以前的工具输出都被压到 500 字符左右的结构化摘要，工具结果累计 token 不再是每条 4k～8k 线性堆到 50k+，而稳定在“最近 2 条完整（约 8k～12k）+ 8 条短存根（约 2k～3k）”≈ **10k～15k tokens 封顶平台期**，单轮内多次模型调用总 prompt 可下降 **40%～65%**。

#### 2.4 跨轮历史分级瘦身（解决 assistant 长文占 95% 历史 token 与 C5 断片）

开关：`YOAI_HISTORY_SLIM_V2`（默认 `"0"` → `"1"`）。

约束：**UI 展示的完整历史与 SQLite 原始记录一字不动**，只改“喂给模型的历史读视图”（正好在 `ConversationMemory.history()` 这一层做，Core 无需改动）。

设计（缓存友好 + 保事实 + 少调模型）：

- 把历史分成三段，**顺序固定**：
  1. **头部滚动摘要区（位置固定在最前，接近稳定）**：把早于“最近 6 个用户轮”的旧对话压成 **1 条**合并摘要（不再像现在 `conversation_actions.py:176` 那样每次压缩叠一条新 system 摘要）。摘要尽量用**规则抽取优先 + 增量更新缓存**：
     - 每条被滚出窗口的旧 assistant 长回复先经过本地结构化压缩（保留第一段结论、标题层级要点、所有路径/URL/日期/关键数值与文件名，目标每条 150～350 字符；旧 user 原话本身很短全部保留或仅列要点）；
     - 只有当“滚动摘要文本本身”超过阈值（如 4,000 字符）时，才用 `model_for_role("compaction")`（独立便宜模型角色，且记账 `purpose="compaction"`）把它浓缩成新的滚动摘要并持久化到 `ConversationActions` 的 compaction 记录里——**多次压缩更新的是同一份滚动摘要记录，而不是追加一堆摘要消息**。跨多次 run 复用同一份滚动摘要字节，前缀缓存友好。
  2. **中段过渡轮（倒数第 3～6 个用户轮）**：user 原话**完整保留**（因为通常只有几个字到几十个字符，却包含关键指令细节）；assistant 回复若在本地 24h/当前会话内刚生成不久且未超 2 次对话，可保留原文或截到 1,200 字符带要点头尾（保守起步建议：倒数第 3～4 轮 assistant 超 1,200 字符才压成 600 字符要点，倒数第 5～6 轮压到 400 字符）。这样绝大多数短问答历史几乎无损，只有长篇报告被瘦身。
  3. **最近 2 个完整用户轮**：一字不改原样保留（模型对近期上下文最敏感，保住连贯性与缓存尾部）。
- **轻量工具痕迹（治 C5 跨轮断片）**：当前持久历史完全不落中间工具调用，导致追问“刚才那个网页/文件”时模型不知道之前查过什么。可以在持久化时（由 runtime 包装层在收尾时把本轮的轻量工具收据摘要写成一条**紧凑的内部参考块附在当轮 assistant 原文之后或作为隐藏元数据**，仅模型视图注入、UI 不显示）：
  - 形式例如：`[上轮参考：调用了 web_search("蜜雪冰城 主题曲") → 命中3条，首条 https://...；file_read(src/a.py) 行1-120]`，总长限制 **≤300～500 字符**，只给“查过什么、关键出处是什么”的索引。模型据此能直接用 `web_fetch` 打开具体 URL 或 `file_read` 指定行号，而不是从零再搜一遍；同时几十个字开销几乎可忽略。
  - 实现位置：存入 SQLite 时仍写干净的 assistant 正文（保证 UI 干净），额外的“工具索引摘要”放进 `ConversationActions` 的旁路映射（key 为 history 消息下标或消息 id），`ConversationMemory.history()` 读视图时拼到对应 assistant 消息尾部供模型参考。零 Core 改动、UI 零影响、可随撤回同步隐藏。

#### 2.5 统一三层预算口径 + 建立“成本经济水位”

- **统一估算口径**：
  - 增加在线校准系数 `token_est_scale`：每次拿到模型响应的真实 `prompt_tokens` 后，与发送前对 `messages + tools` 的启发式估算值对比，计算 EMA 平滑比例（限制在 `0.7～1.6`，按模型名缓存）。例如实测发现某模型把 JSON schema 算得比启发式高 12%，后续压缩/预算判断自动乘 1.12 校准——不需要内置庞大 tokenizer，纯标准库零依赖就能大幅缩小 ±30% 误差。
  - Core `context_max_tokens`（通过公开参数传入）与 `ContextGovernor.max_tokens` 都用同一个包含 `tools` schema 估算与格式开销的口径。
- **保留防爆窗硬线，新增成本经济软线**：
  - Core 硬保护线（`context_max_tokens` 0.85）继续作为最终兜底，防止任何情况下撑爆模型窗口。
  - 新增成本经济软线（由 `ContextGovernor` 执行，纯出站视图治理，不丢持久历史）：不是按 91.8k 这么高的线才动作，而是分档设定“单轮发送目标预算”（可配置，保守默认示例）：
    - 轻量闲聊模式：目标 prompt ≤ 3,500 tokens（超出时先压历史中段 assistant 长文与无关工具目录）；
    - 常规 ReAct 任务：前 3 次模型调用软目标 ≤ 18,000 tokens；超过 3 次模型调用的长任务软目标 ≤ 26,000～32,000 tokens（超出时进一步收紧旧工具存根与中段历史摘要，而非丢弃用户最新指令）。
  - 单轮内确实无法压缩而超硬线的极端情况：改进 YoAi 出站 `ContextGovernor` 对当前轮内工具结果的保留策略（因为 Core 的 `enforce_budget` 保最后一轮不动，所以最后一道防线就在 `ContextGovernor`——在软线之上再加一道“同轮工具结果总预算”，例如当前 user 轮内全部工具结果出站总 token 超 30k 时，从最早的开始折叠成结构化存根，永远保留最近 2 条完整），把 Core “单 user 轮不裁”的盲区在 YoAi 层补上。

#### 2.6 前缀缓存友好（如果 TokenRouter/DeepSeek 链路支持自动前缀缓存，这一项直接省钱）

- 前缀缓存的前提是**请求序列化后从头开始尽量长的一段字节完全一致**。检查当前架构里三个破坏点：
  1. `tools` 数组与 `catalog_text` 顺序/集合每轮变动 → 用 2.1 的“会话内只增不删 + 固定排序”解决；
  2. `transient_system`（Core `context.py:206-207`）插在基础 system **之后、历史之前**（`loop.py:288-321` 的 `host_state.render()` 也是走这里，且每次 `host_state` 变化都会改这段文字）。**如果在这里放每轮变化的当前步数、任务板进度、实时时间，后面所有历史消息的前缀缓存都会失效。**
     - 做法：把按会话基本不变的信息（权限模式、项目根目录、固定环境说明）放头部且只在真正变化时更新；把高频变动的进度/实时时间/本轮临时提醒放到**消息列表最末尾**（例如附加在当次模型调用的最后一条 user 消息尾部的一个 `<runtime_state>` 小块，或在出站包装层给最后一条 user 消息追加极短状态行——注意该小块只存在出站 `messages` 副本，绝不写回 `ctx.messages` 或持久历史，这样历史前缀字节依然完全不变！）。
  3. 历史插入位置：`ConversationMemory.history()` 目前把多条 `【早期对话摘要】` system 消息插在队首（`conversation_actions.py:176`），且每多一次压缩就在最前面插一条，等于从 index 1 就开始变字节 → 改成 2.4 的**单份滚动摘要**（只在真的发生新滚动压缩时才更新，平时 N 轮字节完全一致）。
- 阶段 0 落盘的 `cached_tokens` 将直接告诉我们：当前网关到底有没有开前缀缓存、命中率是多少。如果 TokenRouter 根本不返回或不支持缓存，以上改造依然靠减少 token 量直接省费省时间，不依赖缓存也能成立。

**阶段 2 验收标准（离线门禁先行，全部可一键关闭开关回滚）**：
- 在 B1 回放器与扩编后的工具路由评测（不少于 120 条合成标注用例，覆盖闲聊、表情、中文口语搜索、文件读取/修改、知识查询、记忆查询、定时任务、业务任务、指代承接、否定句“别搜了直接说”等）上达到：
  - 纯闲聊/无工具短句单次调用 prompt tokens：P50 从约 8,000～13,000 降到 **≤ 3,000～3,500**（目标降幅 ≥65%）；
  - 41 轮真实规模历史（合成等价长度）单次调用 prompt tokens：从约 18,000 降到 **≤ 6,000～8,000**；
  - 8 次工具调用回放任务的累计 prompt tokens：降幅 **≥45%**，且末次模型调用前上下文不再超过经济软线（除非最近 2 个工具结果本身极端巨大）；
  - 首轮 schema 可达率：常见任务 **≥95%**（不低于同口径全量 schema 基线的 98%，即允许误差 ≤2 个百分点，绝不能靠牺牲命中换 token）；
  - 工具 Top-1 命中率：不低于当前全量 schema 基线（若全量基线 <85%，则目标绝对提升，而不是对齐低基线）；
  - `request_capability` 空目录死胡同次数 = 0；因折叠导致紧接着原样重发同一工具调用的比例 `< 3%`。
- 真模型小样本验证（等 TokenRouter 解除 429/maintenance 或切换稳定模型，用 `--only` 跑 15～20 条代表用例）：
  - 任务端到端完成率不低于改造前基线；
  - 实测 `prompt_tokens` 下降幅度与离线估算方向一致，`cached_tokens` 字段正常落账。

---

### 阶段 3：P2 检索与记忆质量进阶（在 P0/P1 稳定验收后推进）

1. **记忆/知识检索命中率与噪声平衡**：
   - 知识库/个人事实检索在纯关键词基础上加轻量查询扩展（抽取中英文实体词、去停用词、同义标签映射；如环境有本地 embedding 模型再开向量混合，不强依赖外部嵌入 API 增加成本和延迟）。
   - 建立带人工标注的小评测集（50～80 条“该注入 / 不该注入 / 该注入哪条”的真实用户问题样本），指标为 Recall@3 和精确率；只有在“该注入”测试集召回达标且“不该注入”误注入率低于阈值后，才开启自动记忆预注入；否则默认保持按需 `memory_query`/`kb_query`。
2. **跨会话任务接续卡**：
   - 会话结束时（或超长会话滚过窗口时）把“最近完成事项 + 未完成下一步 + 关键产物路径”压成 ≤300 字的结构化卡片存于会话元数据，新一轮对话在模型首轮以紧凑 system/尾部状态块注入，替代把旧长报告全量搬过来。
3. **统一工具搜索接口（进一步清理入口）**：
   - 在阶段 1 已把 `request_capability` 与 `find_tools` 打通到同一搜索后端后，把 `find_tools`/`list_tools`/`load_tools` 对外的重叠提示文案收敛成清晰分工（理想终态：只留 `find_tools` 作为模型主动搜索入口，`request_capability` 作为 Core 元工具兜底，去掉无必要的常驻 `load_tools`），并同步更新工具合并后的描述，保持此前已完成的 3 批工具合并成果（从 91 工具降到当前约 48 spec），不回退合并。
4. **向 Core 上游反馈的内核层建议清单**（不在本轮改 Core，供以后锁新版本时讨论）：
   - `Context.enforce_budget` / `select_compaction_range` 增加“单 user 轮内工具消息超预算也可折叠/压缩（不切断 tool_call_id 配对）”的能力；
   - Core `context_max_tokens` 与 `CompactionPolicy` 支持传入工具 schema 开销估计（或由宿主注入 `extra_token_overhead`）；
   - `DIRECT` 策略支持“最小真实 schema 集”或自动移除系统提示中未随 `tools` 下发的 `catalog_text`；
   - `estimate_tokens` 支持可选宿主注入 tokenizer 或校准系数。

---

## 5. 安全、兼容与回滚边界（硬性约束）

1. **严守 Core 锁版**：`core.lock.json` 锁定的 0.62.7 源码零改动；只使用 `AgentCore` 公开构造参数（如 `discovery`、`compaction_policy`、`context_max_tokens`、`tool_filter`、`context_max_chars`）和 YoAi 已有公开/包装扩展点（`GatewayModelProvider._govern_outbound`、`ConversationMemory` 读视图、`ConversationActions` 区间隐藏）。
2. **权限与白名单不可被动态发现绕过**：
   - `YoAiToolCatalog.discover`、`find_tools` 自动装载、本地预装载都必须经过同一个“当前会话允许加载集”过滤函数：它必须同时尊重显式 `tool_filter`、`_skill_whitelist`、定时/业务/IM 无人值守白名单与 `NEVER_UNATTENDED` 清单、子代理禁用工具集、以及 Core `PermissionPolicy` 授权。绝不能让“渐进披露/工具预装载”变成绕过 `readonly` 权限档位或调度器无人值守白名单的后门（授权闸 Core `policy/authorize.py` 按工具名在调用时仍会二次拦截，但**工具发现层就不应该把这些工具暴露出来诱导模型调用**）。
3. **出站治理不改持久化与审计收据**：`ContextGovernor` 继续遵守纯函数契约，只处理发给模型的 `messages` 副本；折叠存根附带的本地完整结果文件读取工具必须校验 `session_id` 归属且为只读。
4. **历史清理绝不物理删除用户数据**：先自动备份 `.bak`，清理动作一律通过 `ConversationActions` 隐藏区间写操作实现，提供还原命令。
5. **开关与回滚**：
   - 每个阶段独立开关：
     - `YOAI_CALL_LEDGER_V2`（阶段 0 记账，默认可直接开，纯观测）
     - `YOAI_GUARD_CONSOLIDATE`（阶段 1 护栏合并与单次封顶，默认开，可设 `0` 退回旧行为）
     - `YOAI_TOOL_CATALOG_REAL`（阶段 1 真实发现目录，默认开，可设 `0` 回退）
     - `YOAI_TOOL_ROUTE_V2`（阶段 2 核心集+本地路由+只增不删，默认先关后灰度）
     - `YOAI_TOOL_RESULT_SLIM_V2`（阶段 2 工具结果结构化存根与句柄，默认先关后灰度）
     - `YOAI_HISTORY_SLIM_V2`（阶段 2 历史分级瘦身与单份滚动摘要，默认先关后灰度）
   - 所有开关在设置页可见或环境变量可控，问题出现时可单独关闭某一项而不影响其他改进。
6. **用户工作区保护**：当前仓库有大量用户未提交的前端与 runtime 源码改动（`apps/desktop-tauri/src/**`、`runtime/` 等）。实施时：
   - 只改本方案涉及的文件，绝不 revert 或混入提交用户的未提交改动；
   - 跑 `tools/sync_runtime_copies.py` 同步 runtime 构建副本以保证 `test_runtime_copies.py` 通过，但 `git add` 时**只按明确文件路径逐个 add**，不用 `git add -A`；
   - 部署到安装版时同步两处 `site-packages\yoai` 并做 Python 烟测，提醒重启桌面端生效。

---

## 6. 预期收益与验收目标（设计目标，非已达成数据）

下表为根据离线 tiktoken 测量与机制推导给出的**目标区间**，需要在阶段 0 拿到干净基线后校准，并在阶段 1/2 用 B1 回放器与真模型小样本实测验证：

| 场景 | 当前实测/推算基线 | 阶段 1（P0）目标 | 阶段 1+2（P0+P1）目标 | 主要贡献来源 |
|---|---:|---:|---:|---|
| 纯闲聊/表情/简单问答 单次模型调用 prompt | 实测 1.05 万～1.8 万（新会话离线 8,096） | 1.0 万～1.5 万（去掉无关目录冗余有限） | **2,500～4,000**（↓65%～80%） | 轻量核心工具集（8～10 个真实 schema）替代全量 50+ schema；短历史天然很轻 |
| 41 轮真实规模对话会话 单次调用 prompt | 离线 18,137（实测 18,074） | **15,000～16,500**（清掉报错与 nudge 残留） | **5,000～7,500**（↓60% 左右） | 历史分级瘦身压掉 95% 的 assistant 旧长文 + 轻量核心 schema（或按需预装） |
| 中等工具任务（4～6 次工具）整任务累计 prompt | 实测同类常见 2 万～5 万 | ↓10%～20%（少了误触发护栏重跑） | **1.2 万～2.5 万**（↓40%～60%） | 首轮高可达预装载（少发现轮）+ 工具存根折叠 + 软预算 |
| 重工具任务（约 10 次工具）整任务累计 prompt | 实测最高 **125,215**（7 次模型调用 11 次工具） | 1 万～3 万 | **4 万～7 万**（↓50%～65%） | 单 user 轮内工具 O(N²) 膨胀被出站结构化存根压平 + 超线后历史不重复膨胀 |
| 护栏导致的无工具额外模型调用 | 8/66 轮（约 12%），合计 9 万 prompt | 次数减少 ≥70%，且**零** nudge 写进 user 历史 | 进一步收敛到 <2% 轮次 | 护栏合并单次封顶 + 触发词负样本收紧 + 不覆盖原答案 |
| 工具发现死胡同（`request_capability` 返回未找到） | 工具一旦隐藏，命中率 **100% 失败** | **0**（接真实目录或返回有效候选） | 0，且首轮 schema 可达率 **≥95%** | 真实 `YoAiToolCatalog` + 统一搜索后端 + 本地预装载 |

> 补充说明：上下文 token 下降的直接收益是响应延迟（TTFT）下降、长任务不易撞窗口/超时、模型注意力更集中（命中率提升）；至于 API 账单省多少钱，还取决于 TokenRouter 是否对 `cached_tokens` 计费打折以及免费层限速策略，所以阶段 0 必须把 `cached_tokens` 先透传记录出来，用真实账单口径复核。

---

## 7. 测试与发布门禁清单

1. **离线单元/集成测试（必须全绿）**：
   - `pytest` 全量通过（运行前确认 `PYTHONPATH` 下 Core 指向 `core.lock.json` 对应的 0.62.7 源码或安装版 0.62.7，不被旧 site-packages 干扰）；
   - 重点新增测试文件建议：
     - `tests/test_model_call_ledger.py`（contextvar 归属、后台 task contextvar 隔离、cached_tokens None/数值区分、并发 run 不串账）；
     - `tests/test_guard_consolidation.py`（单轮单次封顶、nudge 不进 `history()`、负样本 0 触发、不覆盖有效原答案）；
     - `tests/test_tool_catalog_discovery.py`（真实发现、与 `search_tool_specs` 同源、无人值守/子代理/只读白名单不越权、动态装载不被 `_apply_tool_filter` 抹掉）；
     - `tests/test_memory_injection_isolation.py`（知识/看板/Plan/Goal 注入不落 user 历史、任务板按 session_id 隔离、空知识库短路、滚动摘要单份更新）；
     - `tests/test_context_budget_v2.py`（B1 回放器接入断言阈值、O(N²) 曲线压平验证、只增不删工具顺序稳定）。
2. **Runtime 副本与安装版一致性**：
   - 改动 `apps/desktop-tauri/runtime/` 后跑 `python tools/sync_runtime_copies.py`；
   - `test_runtime_copies.py`、`test_action_chain.py` 通过；
   - 同步安装版 `C:\Users\sheng\AppData\Local\YoAi\resources\python\Lib\site-packages\yoai` 与打包目录 `apps\desktop-tauri\src-tauri\resources\python\Lib\site-packages\yoai`（以及 Tauri target/release 对应资源路径若适用），用安装版 `python.exe` 跑 import 烟测；
   - 遵循用户既有发版偏好：**先攒一批功能收口，跑真机安装验收后再发版**，不频繁让用户反复装包；重启桌面端后先在 3 个旧污染会话和新会话里实测短句 prompt 是否明显下降。

---

## 附：本次审计关键数据复核路径（全部脱敏、可本地复算）

- 用量账本：`C:\Users\sheng\AppData\Roaming\com.yoai.desktop\data\runs\usage.jsonl`（字段时间键为 `ts`，无 `at` 与输入预览字段）
- 模型健康：`...\data\runs\model_health.jsonl`（146 条，`attempts` 合计 169，`role` 全为 `main`）
- 会话历史库：`...\data\sessions\history\*.db`（表 `history(id, scope, role, content, tool_calls, name, created_at)`）
  - `1820e4c88670.db` 第 7 行：`CLAIM_NUDGE` 作为 user 落库实锤
  - `fa85b1a42d87.db` 第 76 行：模型报告 `web_search` 不在列表、`request_capability` 返回未找到；第 80 行 assistant 为 `[模型网关错误]` JSON；全库 assistant 行共检出 9 条含 `[模型网关错误]`
- 输入原文关联：`...\data\sessions\thinking\*.jsonl`（用户原文键名为 **`input`**，不是 `user_input`），按 `run_id` 与 `usage.jsonl` 关联可配 65/66 条
- 离线分词与回放测量脚本参数：本机 Python314 自带 `tiktoken`，编码 `o200k_base`；`YoAiAgent` 离线构造须用 `yai_core.policy.AllowlistPolicy(mode="allow_all")`（或 smart 对应 policy，无 `auto_approve_tools` 参数）与隔离 `tempfile.TemporaryDirectory()` 数据目录。

---

## 阶段 0 / 阶段 1 实施与验收记录（2026-12-24）

- **阶段 0（commit `be2c95c`）**：
  - `src/yoai/models/call_ledger.py` 逐次出站账本（contextvar 隔离主循环/护栏/compaction/后台补标签/影子回放），`usage.jsonl` 写 `usage_source="call_ledger"`、`http_attempts`、`cached_tokens`/`reasoning_tokens` 与 `*_reported` 真实性标记；适配器修复非流式伪造 `cached_tokens: 0` 与流式丢 cache/reasoning 字段。
  - `tools/context_replay_bench.py`（B1 离线回放）基线 `output/context_replay_baseline_stage0.json`；确认 Core 默认 `max_iters=6` 与 42 个工具 schema 约 5,220 tok、默认常驻 19 个工具约 2,301 tok 的现状。
- **阶段 1（P0 快赢）**：
  - **1.1 护栏合并**：`runtime_tasks.py` 四条独立护栏合并为单次选择执行（repair → self_check → action/claim），同一用户消息最多 1 次额外纠偏 run；`HistoryWritePolicy` 使主轮首个 user 只存干净原文（剥离知识/任务板/`【当前请求】`/Plan/Goal 包装），护栏 nudge 与配对 assistant 成对不写长期历史，另有字符串兜底。`stall.py` 增加创作/娱乐负样本排除与 `is_creative_user_request`；`session.py` 给普通聊天会话也注入真实 `change_context["session_id"]` 隔离任务板。
  - **1.2 真实发现目录**：新增 `src/yoai/tool_catalog.py`（`YoAiToolCatalog`）替换 `StaticCatalog([])`，接通 `request_capability` 与 Core 路由缺口发现；遵守 `tool_filter` 白名单、`_yoai_strict_allowlist`（已在 scheduler/business host 标记）、`_skill_whitelist` 与子代理 `SUBAGENT_EXCLUDED_TOOLS` 边界；`kb_delete` 移出关键词自动预装且不经被动发现预装；`_apply_tool_filter` 重建保留合法 `_dynamic_tools`。
  - **1.3 工具瘦身**：`list_tools` 改紧凑 JSON 且描述压成单行 ≤56 字；`DISAMBIGUATION_HINTS` 改为首行前置（`ToolRegistry.catalog()` 的 summary 也能看到区分句）；保留 `load_tools` 在 `CORE_ALWAYS` 以兼容既有契约。
  - **1.4 存量清理与验证**：新增 `yoai/history_cleanup.py` 与 `tools/cleanup_history_context.py`（默认 dry-run 只读、写 `retract` 隐藏区间不改 SQLite 原表、`--restore` 备份还原、幂等）。
    - 真实库全库原始共 9 条含 `[模型网关错误]` 的 assistant 行，其中 2 条此前已被既有隐藏区间覆盖；本次 dry-run 列出剩余 **7 条错误 assistant 行 + 1 条 nudge user 行**（含原计划核对到的 `1820e4c88670` nudge 行、`fa85b1a42d87` 错误行与 `957563a4afac` 的 `tool_use` 配对错误行）。
    - 已对真实数据执行 `--apply`（写入前桌面端未运行；SQLite 原行数未变；`ConversationMemory.history_with_indices()` 复核无泄漏），备份目录：`%APPDATA%\com.yoai.desktop\data\backups\history_cleanup_20261224_205316`。
  - **1.5 知识库**：确认显式「记住」窄触发自动入库（`auto=True`）原本已生效，补上密码/API Key/token 敏感信息过滤；`context_block` 加空库短路、默认注入上限 `1400 → 800` 字符。显式落库已由测试覆盖，`knowledge/graph.json` 待真实新会话产生事实后自然生成。
- **测试结果**：新增 `tests/test_stage1_context_optimizations.py`（14 项）全过；全量 `tests/` **1082 passed / 9 skipped / 0 failed**；`apps/desktop-tauri/tests` 22 passed；`sync_runtime_copies.py` 已同步；改动已同步 4 处 `site-packages/yoai` 与安装版 runtime，并用 4 处打包自带 `python.exe` 完成 import 冒烟测试（需重启桌面端生效）。
- **B1 对比诚实说明**：B1 直接驱动 `core.astream`，不走 `YoAiAgent.astream` 的知识块前缀与 runtime 护栏，所以 S1 首轮 prompt 仍约 2,945 tok（工具 schema 2,301 + system 643）——这正说明下一阶段（阶段 2：工具渐进披露精简核心集、system prompt 精简与历史滚动摘要）才是压降首轮固定开销的主战场。


---

## 阶段 2 实施与离线验收记录（2026-12-24）

### 2A Core 预算与前缀缓存改造（Core commit `0bef76a`，版本 `0.62.8`）
- `src/yai_core/kernel/context.py`：`Context` 支持 `overhead_tokens` 计入 `budget_usage()` / `enforce_budget()`；`llm_messages(..., transient_at_tail=False)` 可把临时系统提示挂到消息尾部，保护前缀缓存命中。
- `src/yai_core/kernel/compaction.py`、`loop.py`、`react.py`、`core.py`：透传 `count_tools_in_budget=False`、`transient_at_tail=False`（默认关闭保持兼容），由 YoAi 通过环境变量 `YOAI_CORE_ECONOMIC_CTX=1`（默认开）启用。
- 新增 `tests/test_economic_context_budget.py`（4 项单测通过）。

### 2B 工具路由 V2（`src/yoai/tool_router.py`，开关 `YOAI_TOOL_ROUTE_V2=1`）
- 基于真实工具池（48 个内建 + schedule/business/kb + Core 元工具）构建字面规则与 `_COMBOS` 组合打分；会话内工具集只增不删并固定排序，保护工具缓存前缀。
- 保护项：`kb_delete` 永不预载（`NEVER_PRELOAD`）；`find_tools` 在 V2 下自动装载前 3 个匹配工具（消除发现/装载额外轮次）；元工具常驻；否定意图在打分、pair_added 与最终选择三处过滤；严格白名单 / Skill 白名单 / 显式 `tool_filter` 不泄漏。
- 脚本/演示占位模型（精确类型 `ScriptedModel` / `DemoModel`）豁免路由，避免固定脚本调用不存在工具报错。
- 热加载插件工具自动加入 `_dynamic_tools`，路由重建不误删。

### 2C 结构化存根与历史三段瘦身（开关 `YOAI_TOOL_RESULT_SLIM_V2=1`、`YOAI_HISTORY_SLIM_V2=1`）
- `src/yoai/tool_output_store.py`：工具结果存盘句柄（8hex_12hex），支持跨会话与路径遍历校验；新增内置只读工具 `read_tool_output` 按句柄回读切片；单条工具结果超阈值结构化存根（搜索保留标题/URL/fallback_used）并保留原文句柄。
- `src/yoai/context_governor.py`：`tools_tokens` 计入预算与软线（`YOAI_CONTEXT_SOFT_MAX_TOKENS`，默认 24000）；修复跨 assistant 紧邻重复工具调用拦截与 `<tool_output>` 换行解析。
- `src/yoai/history_slim.py` + `conversation_actions.py`：最近 2 轮原文、5 轮内 1200→600、7 轮内 800→400、更早超 360→300 的三段压缩；`history_full()` 与手工压缩保持原文；工具痕迹写入 `model_tool_traces.json` 旁路索引仅注入模型视图。
- 软线保护：`ContextGovernor.govern` 接收完整 `tools` 计算 `tools_tokens`。

### 离线门禁与回归结果
- 路由门禁 `tools/tool_route_gate.py`（139 条人工标注真实工具名用例）：首轮可达率 100%、66 条指定 Top-1 命中率 100%（旧 `search_tool_specs` Top-1 基线 33.33%）、`kb_delete` 预载 0、禁止预载 0、严格白名单泄漏 0，6 项 gate 全 true。
- B1 离线回放（`tools/context_replay_bench.py`，对照 `output/context_replay_baseline_stage0.json`）：
  - 5 个开关全关时精确复现基线（误差 ≤0.3%，证明一键回滚有效）。
  - `s1_smalltalk_short` 累计 prompt：2,948 → 1,333（-54.8%，目标 ≤3,000~3,500）。
  - `s1_smalltalk_long_hist`（41 轮规模历史）：6,988 → 5,373（-23.1%，目标 ≤6,000~8,000）。
  - `s2_search_6_rounds` 累计 prompt：57,433 → 31,345（-45.4%，目标 ≥45%）。
  - `s3_code_loop_15_calls` 累计 prompt：95,687 → 13,263（-86.1%）。
  - 补充 8 次工具调用序列回放（Core 单轮默认迭代上限内完成 6 轮工具调用 + 收尾）：49,005 → 15,369（-68.6%）。
  - 注：长对话超 1200 字符报告的额外三段压缩在真实长报告样例（45,821 字符）上单次模型视图降到 12,242 字符（-73.3%）；B1 预填短回复未触发 360 阈值。
- 回归：YoAi 全量 `pytest tests` = 1,098 passed, 9 skipped；桌面测试 + `test_core_lock.py` = 27 passed。
- Core 锁与多副本同步：`core.lock.json` 更新至 `0.62.8` @ `0bef76a6e689`（tree `4f719e93f602`）；安装版、仓库 resources、target debug/release resources、系统 Python 5 处 `site-packages/yai_core` 镜像同步并通过 `core_lock.py --installed` 校验；`src/yoai` 本轮改动文件（含 3 个新模块）同步至 4 处 `site-packages/yoai`（同步前已备份至 `%TEMP%/yoai_sync_backup_20261224_214416`），安装版 Python 无 PYTHONPATH 冒烟通过（Core 0.62.8、经济开关开启、路由正常）。
- 一键回滚：设置 `YOAI_TOOL_ROUTE_V2=0`、`YOAI_TOOL_RESULT_SLIM_V2=0`、`YOAI_HISTORY_SLIM_V2=0`、`YOAI_CORE_ECONOMIC_CTX=0` 即回滚对应特性，无需回退代码。
