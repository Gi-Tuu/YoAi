# 智能体能力放大器（harness 层）

> 2026-12-21。目标不是给某一家模型做专用适配，也不是把任务转交给更强模型；
> 而是让**任何模型接入 YoAi 后，都因为外围 harness 表现更好**：复杂任务完成率更高、
> 假完成更少、失败能恢复、长任务不断线，最终把公开智能体评测分数推向前列。

## 一、放大器分层（已有基础）

| 层 | YoAi 已有能力 | 放大的模型短板 |
|---|---|---|
| 上下文与记忆 | 增量摘要压缩（按模型窗口预算）、**任务工作台（本次新增）**、知识库自动注入、时间记忆、ContextGovernor、子代理隔离上下文 | 长上下文遗忘、早期目标丢失、多步任务跑偏、工具输出挤爆窗口 |
| 工具与环境 | 内置文件/终端/代码工具、浏览器与电脑操作、MCP、Skill、通用自定义搜索源、**工具失败恢复与渐进披露（本次新增）** | 只能空谈不能落地；环境和外部系统接不上；临时错误就放弃、几十个 schema 淹没小模型 |
| 执行可靠性 | 有工具即注入完整 schema（ReAct）、模型自动故障转移/熔断、超时与重试、任务断点、宣称完成护栏、**验收失败返工（本次新增）** | 不调工具、只说不做、请求失败中断、失败后不复核 |
| 验证与反馈 | ReceiptVerifier / 状态断言、证据落盘与归因、能力边界看板、RSI 进化闭环、**高风险操作收尾可验证自检（本次新增）** | 自称成功不可信；缺少可回归的改进信号 |
| 评测 | **harness 门禁（本次新增）**、LongMemEval 等适配与脚本、证据基线 | 没有测量就没有「往第一跑」的方向 |

## 二、本次新增：验收失败自动返工（2026-12-21）

**问题**：Core 的 `outcome_verifier` 在 DONE 事件上给出 `verified_failure`，说明有明确失败的
工具收据（例如读文件失败），但 runtime 之前仍直接把这一轮当最终答复收尾，模型没有机会
看到失败结论并修复。

**做法**：

- `src/yoai/verification/repair.py`：`should_repair()` 只认 `verified_failure`；
  `repair_prompt()` 把验收原因和失败工具收据摘要拼成返工提示，要求先检查真实状态再修复，
  做不到就如实说明。
- `apps/desktop-tauri/runtime/runtime_tasks.py`：在 claim guard 之后检查 DONE 上的
  `verification`；命中后带着返工提示追问**一次**，最终回复用返工轮的结果（仍只发一条
  `final` / `status=done`），并把两轮 `model_calls` 累加。
- 开关：`YOAI_VERIFY_REPAIR=0` 可关；Plan 模式跳过（只读调研无副作用要修）。
- 安全边界：只对 `verified_failure` 触发，不对 `partial` / `unknown` 触发——
  后者可能是写操作副作用未知，盲目重试会重复执行；返工提示也要求先核查状态。
- 观测：返工后证据采集取第二轮 DONE 的验收结论，成功修复会如实记为成功。

**回归测试**：`tests/test_verify_repair.py` 8 项（判定/提示词 3 项 + runtime 端到端 5 项：
返工一次、成功不触发、只返工一次、开关可关、Plan 模式跳过）。

## 三、本次新增：任务工作台（2026-12-21）

**问题**：上下文压缩后模型容易忘记「当前任务做到第几步、哪一步失败过」；长期 Goal
太重，不适合每个多步任务都建。

**做法**：

- `src/yoai/task_board.py`：按 `session_id` 保存当前会话的任务工作台（目标、步骤状态
  pending/doing/done/blocked、备注），`task_boards.json` 原子写 + 多会话共享同步；
  默认 24 小时过期（`YOAI_TASK_BOARD_TTL_H`），全部步骤完成后不再自动注入。
- 新工具：`task_plan_update(action='set')`（建立/重写计划，同名步骤保留原状态与备注）、
  `task_plan_update(action='update')`（更新步骤状态/备注，认中文状态词）、`get_task_plan`（显式查看）。
- 注入：`YoAiAgent.astream` 在知识库注入前拼上工作台摘要，原始请求仍以
  `【当前请求】` 结尾；与当前请求无关时模型可忽略。
- 权限：`task_plan_update` 进智能档自动白名单（只改内部计划元数据）；
  `get_task_plan` 进智能档与只读档；子代理排除这两个工具，避免改写主会话计划。
- 开关：`YOAI_TASK_BOARD=0` 关闭。

**回归测试**：`tests/test_task_board.py` 6 项（状态更新与重写保留、参数校验/清空、
会话隔离/持久化/过期、全完成不注入、agent 注册与注入、中文状态词）。

## 四、本次新增：工具失败恢复与渐进披露（2026-12-21）

**问题**：一方面，临时性工具错误（超时、断网、429/5xx）会原样丢给模型，小模型常原样
重试或直接放弃；另一方面，工具数量到几十个后全部 schema 一次注入，小模型容易被淹没、
选错工具。

**做法**：

- `src/yoai/tool_resilience.py`：
  - 给所有 ToolSpec.handler 包一层韧性壳。只读工具（`bootstrap.READONLY_ALLOWED`
    同一份名单）+ 临时性错误自动重试（默认 2 次、0.4s 起线性退避，`YOAI_TOOL_RETRY_ATTEMPTS`
    / `YOAI_TOOL_RETRY_DELAY` 可调）；写/执行类工具**绝不自动重试**，只补充
    「先核实状态再决定」的提示，避免重复副作用。
  - 失败时按错误类型追加可行动建议（权限被拒、路径不存在、参数 schema 不合法、临时网络错误）。
  - `YOAI_TOOL_RESILIENCE=0` 可关闭。
- 渐进披露（当前**默认关闭**；`YOAI_TOOL_DISCLOSURE=1` 开启）：
  - 常驻核心工具（`CORE_ALWAYS`：任务工作台、记忆、目标（含 `list_goals`）、联网、文件主干、子代理、发现工具等）；
    其余工具不注入 schema。
  - 新增 `find_tools(query, limit)` 按名称/描述打分搜索隐藏工具；`load_tools(names)` 把选中的
    工具装回当前会话 registry（下一轮模型就能看到并调用）。`list_tools` 在披露模式下列出全部工具并标注
    `loaded` / `requires_load`；Core 自带的 `request_capability` 在披露模式下保留。
  - 显式 `tool_filter` 返回 `None` 仍按旧契约表示不限制（全量工具），不被披露层改写。
- 权限：`find_tools` 进只读/智能白名单，`load_tools` 进智能白名单；子代理排除这两个工具，
  避免操作主会话注册表。

**实测与默认化决策（2026-12-21，`tools/disclosure_bench.py`）**：
- 同一组任务、同一小模型（`deepseek-v4.1-flash`）下，schema 从 47 个 / 17,355 字符降到
  22 个 / 7,105 字符（数量 -53%、字符 -59%）。
- 但 6 个代表性任务的小样本里（剔除网关 429/超时等模型错误后）：全量模式选对 5/6，
  按需披露模式选对 4/6；失败样本包括模型直接拿相近常驻工具替代（`file_read` 选了 `file_list`、
  `kb_query` 选过 `memory_query`），以及先 `find_tools → load_tools` 才调目标工具带来的额外轮次。
- 结论：**暂不默认开启**，避免为了省 schema 丢掉工具选择准确率；保留 `YOAI_TOOL_DISCLOSURE=1`
  供后续调优（扩大样本、补核心工具集、强化“相近工具不能替代、先搜索装载”指令）后再评估开关。

**第二轮：解决相近常驻工具替代与发现/装载轮次成本（2026-12-21）**：
- **相近工具区分提示**：`apply_disambiguation_hints` 给易混淆常驻工具的描述追加一句明确分工
  （`file_list`↔`file_read`、`get_task_plan`↔`task_plan_update`、`memory_query`↔`kb_query`、
  `remember_fact`↔`kb_write`、`web_search`↔`web_fetch`），只改 YoAi 侧 ToolSpec 描述，不动 Core。
- **任务级预装载**：`auto_preload_names` 按当前用户任务里的高置信关键词（如“测试”→`run_tests`、
  “git”→`git_inspect`、“LSP”→`lsp`、“知识库”→`kb_query`）在模型首轮前预装载最多 2 个隐藏工具；
  只对当轮生效（不写入 `_dynamic_tools`），下一轮换任务自动收回，schema 通常只从 22 涨到 23～24。
- **find_tools 自动装载**：`find_tools` 搜索命中隐藏工具前 2 个时直接自动装载，结果返回
  `auto_loaded` 与“下一轮直接调用，无需再调 load_tools”提示；3 轮（找→装→调）压成 2 轮，
  预装载命中的任务直接 1 轮完成。未命中预装载关键词的长尾/插件工具仍有完整兜底。
- 评测脚本同步模拟预装载与自动装载；新增 4 项单测（预装载、下一轮收回、find_tools 自动装载、
  区分提示），全量 `1051 passed, 9 skipped`。`YOAI_TOOL_DISCLOSURE` 仍默认关闭，待真模型复测通过后切默认。

**回归测试**：`tests/test_tool_resilience.py` 14 项（只读重试、写工具不重试、非临时错误不重试、
参数错误提示、异步重试、开关关闭、默认全量 + find_tools 搜索、默认关闭、披露模式常驻/装载与
list_tools 标注、未知工具提示、任务预装载与回收、find_tools 自动装载、区分提示）。
对比评测脚本：`tools/disclosure_bench.py`（真模型可选，确定性打分）与 `tests/test_disclosure_bench.py`；
评测入口新增 `python tools/eval_suite.py --suite disclosure`。

## 五、本次新增：通用评测门禁（2026-12-21）

**问题**：harness 连续加了任务工作台、验收返工、工具韧性等机制，如果每次只凭感觉
说“变强了”，后续改动很容易悄悄回退。

**做法**：

- `tools/eval_suite.py` 新增 `harness` 套件：固定跑一组确定性能力回归（工具韧性、
  验收返工、高风险自检、任务工作台、工具过滤、子代理隔离、上下文压缩、安全护栏、权限分级），
  不联网、不调模型。
- 结果写入 `bench_results/registry/`，基线为 `evals/baseline-harness.json`；
  `--check` 对照基线，总分下降或曾通过任务退化直接退出码 1。
- 常用命令：
  - `python tools/eval_suite.py --suite harness --check`
  - 确认有意变更后：`python tools/eval_suite.py --suite harness --update-baseline`
- 新增 `tests/test_eval_suite.py` 3 项守护套件目标存在、passed 解析、失败/缺失任务标记。

**当前基线**：harness 9/9，score=1.0（2026-12-21）。

## 六、本次新增：高风险任务收尾可验证自检（2026-12-21）

**问题**：工具调用成功只说明调用没报错，不等于目标真的达成。模型做完写文件、跑
shell、动电脑/Blender、删记忆或调 MCP 后，常常直接凭记忆宣称「已完成」。

**做法**：

- `src/yoai/verification/self_check.py`：`should_self_check()` 在本轮用过高风险工具、
  非 Plan 模式、非 `verified_failure`（后者交给返工）且存在最终答复时触发；
  `self_check_prompt()` 点名高风险工具，并要求先调用只读/检查工具核实真实状态
  （重读文件、看 git_diff、检查退出码/跑测试、截屏、blender_inspect、回读 MCP 状态等），
  再按实际结果汇报；无法验证就如实说明，不许声称完成。
- `apps/desktop-tauri/runtime/runtime_tasks.py`：收尾阶段增加自检轮（每轮最多一次），
  复用 `_consume` 与模型调用计数；若自检轮没有产生任何新工具收据，在最终答复后追加
  `（自检未执行额外验证工具，以上结论未经过独立核查。）`，防止假自检。
- `runtime_helpers.py`：新增 `runtime_self_check_enabled()`（`YOAI_SELF_CHECK=0` 关闭），
  并把 `proj_write` / `proj_patch` / `revert_file_change` 纳入高风险工具集。
- 与已有护栏分工：claim guard 管假宣称，repair 管明确失败收据，self-check 管
  「调用成功但目标状态未核实」。

**回归测试**：`tests/test_self_check.py` 9 项（判定边界、去重保序、提示词要求真实检查、
MCP/删记忆提示、runtime 触发、无新收据加注、只读不触发、开关关闭、Plan 模式跳过）；
`tests/test_eval_suite.py` 同步检查 harness 套件包含该测试。

## 七、下一步优先级（待做，按收益排序）

1. **渐进披露真模型复测后再默认化**：相近常驻工具替代（易混淆工具描述追加分工提示）与
   发现/装载轮次成本（任务级预加载 + `find_tools` 自动装载）已实现并有确定性单测覆盖，
   schema 仍保持约 23～24 个（远小于全量 47 个）；因模型网关不稳定未能完成真模型复测，
   保持 `YOAI_TOOL_DISCLOSURE` 默认关闭，待配额可用时重跑 16 条对比、准确率稳定达到或超过
   全量模式后再切默认。
2. **外部公开评测接入**：把可复现的工具调用/文件修复/多步检索任务扩展到编码与记忆套件，
   记录真实模型分数曲线。
3. **自检成本与命中率观测**：统计自检触发率、自检轮新收据率与追加 caveat 的比例，
   按数据收紧/放宽高风险工具集。