# 项目台账二 · 计划（接下来做什么）

> 2026-11-23 建立。只记录待办，不写已完成（完成项移入 `PROJECT-LEDGER-STATUS.md`）。

| # | 待办 | 状态 | 下一步 | 需拍板 |
|---|---|---|---|---|
| 3 | 进化机制重启 | 暂停 | 解决"工具白名单限制反降分"根因 | — |
| 6 | UI 美化 | 后置 | — | — |
| 7 | README 对外版 | 后置 | 仍偏内部视角，面向开源访客重写；当前测试数 521 passed + 3 skipped、前端 48 passed，模型配置见 `RESPONSES-PROVIDER-SETUP.md` | — |
| 8 | judge 换官方 gpt-4o | 未做 | 需 OpenAI key；唯一无法靠免费额度解决的项 | — |

> 项 2（生产侧记忆写入保障）**已完成并移出**：真实生产验证兜底接管成功、
> 中文事实信号 bug 已修，结果见状态台账。B/C 仍默认关（opt-in），
> "是否需要改默认"转为观察项，不再单列待办。

## 2026-11-24 已完成（从计划移出，结果见状态台账）

- DIRECT 静默失败根治（工具优先路由）
- UI 错误可见（error 事件显示 + 部分失败状态）
- 实操工具 18 个（文件读写 + 联网，写有 gate）
- 过渡语 re-ask（模型只说"我去查"不执行）
- exe 未更新 / session 路径开关遗漏（重新打包 + 自检验证）
- 进程残留 + 多实例（真 cancel + QLocalSocket 单实例）
- Core 权限 3 档落地（auto + 审批弹窗，allow_all 环境变量开关）
- Anthropic tool_result 400（改用 Core 官方转换，thinking 坑转项 10）
- ~~#9 Core thinking 更新~~：**已合并**——thinking 分支 d4a2204 已 fast-forward 进 Core main
  （用户拍板"都是我的项目，帮我合并"，无需再转发需求），Core 测试 63 passed
- ~~#10 thinking 本地绕法~~：**不再需要**——主对话已迁到 Core 官方 AnthropicProvider，
  thinking 块回传自动生效；见 MODEL-MIGRATION-CORE-ANTHROPIC.md

### 2026-11-24 晚 · 产品能力补全（已完成，从计划移出）

- 工具热加载（旧会话不重启 + 插件目录 mtime 加载）
- 基础实操：`shell_run` 受限终端（审批弹窗）+ `open_url` 系统浏览器
- 消息 Markdown 渲染（含表格；先转义后解析防注入）
- 执行过程/thinking 正文可见 + DONE 后折叠（可展开回看）
- 真·token 流式输出（Anthropic 与桌面 Suanli SSE 两条路径均验证；`YOAI_STREAM=0` 回退）
- 思考碎片合并成一段 + 默认折叠只留入口
- 全部文档见 `TERMINAL-AND-BROWSER.md` / `MARKDOWN-RENDERING.md` /
  `PROCESS-AND-THINKING-UI.md` / `STREAMING-OUTPUT.md`；总览第九节已同步

## 维护约定

- 完成一项 → 从本表移除或标完成，结果写进状态台账对应行。

### 2026-11-25 · 旧端UI搬迁与清理（已完成，从计划移入）

- 旧 PySide6 端 UI 全部能力搬入 Tauri 新端 + 旧端源码清理删除（28 删除/13 修改/4 新增）
- 详见 `docs/OLD-UI-MIGRATION.md`
- GUI 目视验证已完成并 commit；当前为稳定态

### 2026-11-25 下午 · 已关闭的事项

- 原生浮窗（悬停出桌面）：5 轮尝试全部白屏，已放弃并回退（提交 b74379a）；
  结论写进项目 MEMORY.md 与 DESKTOP-SWITCH.md，不再重试
- 模型总时长硬上限（60s→180s 均误杀长推理）：默认取消（`model_timeout=None`）；卡住靠 socket 读超时、重连靠 transport_retries；`YOAI_MODEL_TIMEOUT=<正数>` 可显式加回
- 只读工具可发现性（模型误判"能力缺失"）：已修描述文案 + 回归测试
- 残留调试环境变量 `YOAI_RUNTIME_LOG`：已清除（用户级）

### 2026-11-26 · 已关闭的事项

- 模型总时长上限误杀长推理：默认取消，卡住/重连交给传输层（见上）
- 右侧工具方格：浏览器 / 终端 / 查看文件三格已加到现有三卡下方，均为可用面板；
  终端不绕过审批，文件面板只读且锁在项目根/workspace；见 `docs/TOOL-DOCK.md`
- 消息动作与附件：设计已拍板并实施，归属矩阵见 `docs/MESSAGE-ACTIONS-DESIGN.md`；
  软删除+分支、文本抽取附件、本地 md/html 分享
- RSI 全链（R0~R5）、MCP（stdio/HTTP/SSE）、Skill（脚本包/市场/签名链/CT/R4 元策略）
  已实施并推送，详见状态台账与 `FINAL-SUMMARY.md` 第十节。
- R5 技能页 GUI 目视验证：20:37 你确认通过，CT 状态/按钮/透明日志展示正常，无代码改动。

### 2026-11-27 · 已关闭的事项

- 定时任务 S1/S1.1/S2：五份 runtime 同步，默认开启（`YOAI_SCHEDULER=0` 可显式关闭）；当时全量 377 passed + 3 skipped；
  13:52 真实 Core + 真实模型一次性任务 smoke 通过（`state=ok`，无弹窗/无被拒工具）。
  PR #1 已 squash 合并进 `master`（`67542be`）；CI 曾因 Linux venv 路径假设失败，
  已用 `41f28a9` 修正测试后 CI pass。
- S4 前端定时页方案与实机 smoke 清单已落文档（`SCHEDULER-S4-UI-PLAN.md` /
  `SCHEDULER-SMOKE-CHECKLIST.md`）。
- S3 `schedule_*` 对话工具与 S4 前端页：Python 全量 393 passed / 3 skipped，前端 36 passed，
  typecheck/build 通过；真模型验证创建/列举定时任务均成功。PR #2 已 squash 合并进 `master`（`9ce38bc`）。
- S5 共享记忆覆盖修复 / 目标事件 / 中断提示 / 新上下文 / 定时运行证据：Python 全量 420 passed / 3 skipped，
  前端 41 passed，typecheck/build 通过，runtime 五副本一致；PR #3 已 squash 合并进 `master`（`296bdec`）。
  新上下文真模型对照通过：`FRESH=1` 看不到上一轮、`FRESH=0` 看得到。
- S4 GUI 目视：21:10 你确认通过；页头按钮与窗口控件重叠已修复，`dist/YoAi.exe` 重打包为 `7aa60dd4…`；PR #4 已 squash 合并进 `master`（`54edb82`）。
- 公网 CT 服务 / gossip 审计：21:20 你拍板**暂时不做**；保持现状（只校验外部 CT 回执、显式 `ct_anchor`、不自动提交公网）。

- 12-08 RSI 证据链修复 + R6.1：Python 全量 460 passed / 3 skipped，前端 41 passed，typecheck/build 通过，runtime 五副本一致。PR #5（`59279b9` 文档）与 PR #6（`696cd9b` 代码）均 squash 合并进 master，CI pass。真机回填：验收 38 / 网关 2 / 标签 58，files 基线排除 18；看板 67 样本 94.7%，memory 36 样本 / 35 可判定 / 33 成功；GUI 目视通过。修红 1 处（`rederive_evidence.py::_load` 未注册 sys.modules，Python 3.13 dataclasses 崩溃），未放宽断言。

- R6.3（PR #7 `c2c0da4`）：基因维度 + 差异化判据（与父/兄弟 ≥2 维不同）+ §4.6 规则表变异；工具只偏好不删除；旧档案加载行为不变。472 passed / 3 skipped。
- R6.2 + 同格替换（PR #8 `1b57ffb`）：Thompson 采样路由默认关（`YOAI_ROUTER=ts`），关时逐字与旧版一致（真实档案 7 任务验证）；§4.2 后半同格替换 + 旧精英 retired，新节点仍只 probation。顺带修 R3 维度白名单遗留 bug。482 passed / 3 skipped。

- 12-09 真实使用反馈修复（PR #9 `7a8b10a`）：#11 断言误判（工单"验收："条款/回顾表述不再硬判 failure）、#13 否定式标签（"不要写文件"不标 files）、#14 temporal 词典（日期/几号/星期/周末/今天）。6 条真实小任务证据 + 9 项回归测试，全量 491 passed / 3 skipped。历史证据重算（两份备份，原判定留痕 `verification.rederived`），看板 95.0%、memory 94.3%、temporal 0→3。#4–#7 协议问题只记录未改代码。

## 当前待办（2026-12-09 01:15 口径）

上表 #3（进化机制重启）、#6（UI 美化）、#8（judge 换官方 gpt-4o）仍有效；#7（README 对外版）已由 PR #5 完成。其中 #8 是唯一依赖外部 key 的项目。新增/细化的当前项：

| # | 待办 | 状态 | 下一步 | 需你拍板 |
|---|---|---|---|---|
| 9 | RSI 真实数据观察期 | 进行中 | 正常使用积累反馈与边界证据；某标签样本 ≥20 且状态 weak 才生成候选，不硬造 | — |
| 20 | R6.4 冷启动先验 + 探索上限 | 暂缓（23:55 你拍板） | R6.1–R6.3 先跑一段真实数据再评估；届时再看 Beta 继承打折（α、β 各乘 0.3）+ 目标标签乐观先验、探索 ≤10%、高风险按动作信号不探索、探索优先定时任务 | 暂不动工 |
| 21 | 电脑操作 P1 闭环（`computer_task` 看-想-做循环、文本感知/UIA 元素树接入） | 已实现（待真机三任务验收） | `computer_agent.py` + `tests/test_computer_agent.py` 16 项；已装 `uiautomation`，真实模型只读实测 1 步 5.1s；下一步在你不用电脑时跑真机三任务（记事本写存/浏览器搜索/设置改项） | 验收时需占用桌面 |
| 22 | 视觉通路 P2（多模态图片块透传 + 视觉模型实测） | 代码就绪、缺视觉模型 | 已实测讯飞网关无视觉模型（spark-x2.6 读不了图，DeepSeek 带图 400）；`computer_agent` 已预留 `YOAI_VISION_BASE_URL/API_KEY/MODEL` 三件套与截图 data URI，填上能看图的网关即可用 | 需选视觉模型/网关 |
| 23 | 叠层与交互 P3（Tauri 透明置顶窗、状态/高亮/暂停） | 待开工 | 依赖 P1 闭环 | — |
| 24 | Blender 建模 P4 后续：建模 Skill 包（流程方法论）+ 建模基准 | 已完成（基准真跑待复测） | 工具链 `blender_tools.py` 4 工具 + 技能包 `skills/blender-modeling/`（`skill.json`+`playbook.md`，`python tools/install_skill.py` 安装）+ 基准 `tools/modeling_bench.py`（mug/earbuds_case 客观判分，需 `YoAiAgent(max_iters=14)` 或 `YOAI_MAX_ITERS`）；首次真跑发现 6 轮上限不够已修参数，网关慢待复跑 | 可让我现在装到 output/skills 或等你空闲时跑 |
