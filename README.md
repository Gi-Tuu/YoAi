# YoAi — 会记住你、也会主动做事的个人智能体

[![tests](https://github.com/Gi-Tuu/YoAi/actions/workflows/tests.yml/badge.svg)](https://github.com/Gi-Tuu/YoAi/actions/workflows/tests.yml)

YoAi 是一个跑在你自己电脑上的开源个人智能体。它记得你是谁、在做什么、想达成什么，
能按时间或事件主动替你做事，还能从每一次真实执行里攒证据，一点点长出更擅长某类任务的"分身"。

- **记住你**：个人事实、长期目标、带时间的事件记忆，跨会话共享，重启不丢。
- **主动做事**：定时任务、事件触发（新建目标、目标停滞等）、应用重开后提示被打断的对话。
- **能动手**：读写工作区文件、联网搜索、受限终端、MCP 外部工具、技能包——写操作默认弹窗确认。
- **会进化（实验中）**：执行证据 → 能力边界看板 → 候选分支 → 隔离验证 → 人工批准，全程可审计、可回滚。

YoAi 是 [YAI Agent Core](https://github.com/Gi-Tuu/yai-agent-core) 之上的**产品层**：
Core 负责"一次任务怎么完成"（规划、工具执行、权限、事件流），YoAi 负责"长期地认识你、替你做事"。

> 许可证：**PolyForm Noncommercial 1.0.0**——可以学习、研究、个人使用，**不可商用**。见 [`LICENSE`](LICENSE)。

---

## 成熟度一览

我们按"能用 / 实验 / 未做"诚实分层。标"实验"的部分技术已接通，但产品价值还没被真实数据证实，不作为能力承诺。

| 能力 | 状态 | 说明 |
|---|---|---|
| 桌面工作台（Tauri 2 + React） | 能用 | 对话、会话管理、项目模式、过程 / 思考可见、流式输出、文件改动卡片、纸墨双主题 |
| 个人事实 / 长期目标 / 事件记忆 | 能用 | 多会话共享同一份记忆，读写前自动同步，不会互相覆盖 |
| 定时任务与事件触发 | 能用（默认开启） | 一次 / 间隔 / 每天 / 每周 / cron、目标事件、对话里直接创建；支持「线上守望模式」（异常去重防刷屏、恢复报平安）与「零 Token 纯探针先行」（正常轮次纯 Python 检查 HTTP/POST/请求头/证书临期/响应变慢，0 Token 不叫醒模型）；仅在应用打开时运行 |
| 业务任务中心 | 能用 | 多步骤流程（内置与自定义模板）、定时 / 事件触发、产物收集、失败自动重试与排队、步骤间 IM 检查点审批；审批只解锁步骤间检查点，不解锁写操作 |
| 知识库与待确认收件箱 | 能用 | 项目 / 全局知识条目、关系图谱、自动沉淀候选（去重合并、噪声控制、人工确认后回填）、按任务检索并注入上下文 |
| 消息通道（IM） | 能用 | Telegram 双向对话（主动推送 / 回复 / 审批按钮 + 6 位短码确认）；飞书、钉钉、企业微信、Discord 出站 webhook；白名单默认拒绝 |
| Android 手机端与设备互联 | 代码已落地（新交互待真机验收） | 独立 Kotlin App（`v0.16.6`）经端到端加密中继与桌面互联：双向聊天 / 派任务、原生系统推送横幅、通知栏「允许 / 拒绝」审批按钮、手机选图分片传给电脑看图修 bug、定时任务无状态遥控（查看 / 立即运行 / 暂停恢复）；任务执行结果回传手机 |
| 私人工作台（原生内嵌） | 能用 | 保留原版工作台 UI 内嵌进桌面端，同时作为 YoAi 原生工具暴露给智能体，智能体与工作台读写同一份本地数据 |
| 外部连接器 | 能用 | 通用外部服务连接器底座；GitHub 原生工具，以及 Gitee、Render、Cloudflare R2 连接器 |
| 实操工具 | 能用 | 文件读写（写限工作区子目录）、多源聚合联网搜索与安全抓取（含免 Key DuckDuckGo 源）、受限终端、打开浏览器、子代理 `spawn_agent` |
| 电脑操作（对标 Skydive） | 可用（Windows 已收口） | 截屏（归一化坐标网格）、窗口列表、UIA 元素树、鼠标/键盘动作、动作批处理；支持免焦点操控（`auto` 瞬借即还 / `strict` 免打扰，纯后台 UIA 优先，跨窗口 ref 硬拦截与 UWP 句柄兼容）；执行类默认弹窗确认、急停 Ctrl+Alt+Q、审计日志 |
| Blender 建模 | 工具链可用（复杂任务收益待提升） | 探测、场景摘要、后台执行 bpy 脚本、渲染预览 PNG；本机 Blender 5.3 往返通过，复杂建模任务成功率仍在改进 |
| MCP 外部工具 | 能用 | stdio / Streamable HTTP / SSE；暂不支持 OAuth |
| 技能包（Skill） | 能用 | 脚本包 / 资源包、本地与远程市场、签名链与 CT 回执校验、依赖隔离安装 |
| 多智能体通讯 | 能用 | 群聊、外部智能体单聊（CLI 模板 / OpenAI 兼容 API / 信箱桥 MCP 自定义接入），会话与智能体可重命名、清空、删除、启停；分级接入（能自动回答的 / 只能唤起的）诚实标注 |
| 长期记忆层（temporal memory） | 能用 / 持续演进 | 双层记忆（摘要事件 + 原话情景索引 `*.utterances.json`）：事件时间线、宽窗口证据、时间版本、词项+原话融合检索；LoCoMo 285 题反超全上下文直读，LongMemEval-S 长历史 100 题 59.0%→92.0%、未见留出集纯原话层 83.0% 高于 `raw` 79.0%（见下文"评测"，judge 口径见说明） |
| RSI 自我进化 | 实验 | R0–R6.3 全链接通（含能力画像、基因维度与 Thompson 路由），自动触发与路由默认关闭，晋升必须人工批准；收益仍在观察期 |
| Windows 正式安装包 | 能用（未做商业代码签名） | NSIS / MSI 内置可移植 Python 3.13 与依赖，目标机无需预装 Python；会话数据写入用户 AppData；更新包使用独立的 minisign updater 签名并带启动失败自动回滚守卫 |
| 开机自启与重启恢复 | 能用（需在设置中开启） | 写入当前用户启动项（`HKCU\...\Run`），登录后带 `--autostart` 静默驻留托盘；调度器启动时补记中断运行、按策略重试/补跑错过任务，被打断的前台对话提示重新发送 |
| 关闭窗口后托盘常驻 | 能用 | 点关闭只收进托盘，对话、定时任务和事件监听继续运行；托盘可唤回或真正退出 |
| 锁屏未登录时运行、弱网专项适配 | 未做 | 见文末"已知限制" |

## 快速开始

> 已有内置 Python 的 Windows 安装包（NSIS / MSI，尚未代码签名），可直接安装到未预装 Python 的机器；
> 打包步骤见 [`WINDOWS-BUILD.md`](apps/desktop-tauri/docs/WINDOWS-BUILD.md)。下面是从源码运行的方式。

### 1. 准备

| 依赖 | 用途 |
|---|---|
| Python 3.11+（开发用 3.13） | 智能体本体与 runtime |
| [YAI Agent Core](https://github.com/Gi-Tuu/yai-agent-core) 源码 | 内核，不随本仓库分发 |
| Node.js 22 | 桌面前端 |
| Rust stable（Windows 需 MSVC 工具链） | 桌面宿主 |

```bash
git clone https://github.com/Gi-Tuu/YoAi.git
git clone https://github.com/Gi-Tuu/yai-agent-core.git
```

把 Core 和 YoAi 放成兄弟目录，测试会自动找到 Core；也可以用环境变量 `YAI_CORE_SRC` 显式指定。
Core 的依赖按 Core 仓库的说明安装。

#### 锁定 YAI Agent Core 版本

仓库根目录的 `core.lock.json` 固定当前适配的稳定内核：版本号、上游 commit 和 `src/yai_core/**/*.py` 的内容指纹。当前锁定 `0.62.8`（tag `v0.62.8` 合入 `main` 的提交 `c19378a`：工具 schema 计入预算、临时注入尾部挂载）。

- 校验本地 Core：`python tools/core_lock.py --check`（Core 不在兄弟目录时加 `--core-root "路径"`，或设置 `YAI_CORE_SRC`）
- 校验已安装/打包副本：`python tools/core_lock.py --installed "路径/到/yai_core"`
- Windows 打包脚本 `apps/desktop-tauri/scripts/prepare-python.ps1` 在复制前校验 `--check`、复制后校验 `--installed`，版本、commit 或文件指纹不一致会直接拒绝构建
- 有意升级 Core：切到目标 tag/commit，跑完全量测试后执行 `python tools/core_lock.py --update --core-root "路径"` 更新锁文件并提交
- 仅源码开发/测试仍直接 import 外部 Core；安装版内是构建时复制进去的独立副本，不受外部 Core 仓库后续更新影响（除非重新打包）

### 2. 先跑测试（离线，不需要任何 API Key）

```bash
cd YoAi
pip install pytest pytest-asyncio anthropic pillow   # 与 CI 一致
python -m pytest -q

cd apps/desktop-tauri
npm install
npm run typecheck && npm test
```

### 3. 配置模型（可选）

不配置也能用：YoAi 会回退到**离线演示模型**，可以体验记忆、目标、界面，但回答很简单。

| 网关类型 | 配置方式 |
|---|---|
| OpenAI 兼容 | Core 的 `.env` 里写 `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `LLM_MODEL`；或者同时设置 `YOAI_BASE_URL` / `YOAI_API_KEY` / `YOAI_MODEL` 三个环境变量覆盖 |
| Anthropic 兼容 | 环境变量 `ANTHROPIC_BASE_URL` / `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_MODEL`，走 Core 官方 `AnthropicProvider` |

实测可用过的网关：讯飞星辰 spark-x2.6、百度百炼（DeepSeek）。更多候选与实测记录见
[`MODEL-GATEWAY-CANDIDATES.md`](docs/MODEL-GATEWAY-CANDIDATES.md)。
key 只读进内存，不回显、不写日志、不进结果。

### 4. 启动桌面端

```bash
# Windows（PowerShell 用 $env:NAME="..."）
set YOAI_PYTHON=<能 import yoai 与 yai_core 的 python.exe>
set YAI_CORE_SRC=<YAI Agent Core 目录>

cd apps/desktop-tauri
node scripts/dev.mjs
```

窗口打开后可以试试：

```
记住我偏好深色主题
创建一个目标：这周读完一本书
20 分钟后提醒我喝水
我有哪些定时任务？
在 notes 目录写一个 hello.txt，内容是你好
```

左侧导航：**对话 · 通讯 · 星球 · 定时 · 边界 · MCP · 技能 · 元策略**。

### 只想用命令行

```bash
# 需要能 import yoai 与 yai_core（Linux / macOS 用冒号分隔）
set PYTHONPATH=src;<YAI Agent Core 目录>\src

python -m yoai.cli "记住我偏好深色主题"   # 单次任务
python -m yoai.cli --tools               # 列出工具
python -m yoai.scheduler list            # 管理定时任务（add / enable / disable / remove / runs）
```

## 它是怎么组织的

```
┌──────────────────────────────┐
│  桌面前端  React + TypeScript   │  对话、定时、边界看板、MCP / 技能管理……
└──────────────┬───────────────┘
               │  Tauri 2（Rust）：拉起 Python 子进程，转发消息
┌──────────────┴───────────────┐
│  runtime   JSONL IPC v1         │  命令 → 智能体事件流 → 界面消息
├──────────────────────────────┤
│  YoAi 产品层  src/yoai/          │  记忆、目标、调度、证据、进化、MCP、技能、通讯
├──────────────────────────────┤
│  YAI Agent Core                │  规划、路由、工具执行、权限审批、事件流
└──────────────────────────────┘
```

**和 Core 的边界**：Core 是产品内核，可以改，但改动必须能跟随 Core 自身升级。
目前 YoAi 的能力都通过 Core 的公开扩展点实现（`AgentCore`、工具内省、路由继承、文件系统电池等），
Core 源码不需要私有补丁。

| 目录 | 内容 |
|---|---|
| `src/yoai/` | 产品层：`agent.py` 组装入口；`context.py` / `goals.py` / `temporal_memory.py` 记忆；`scheduler/` 定时任务；`evidence/` 执行证据与归因；`evolution/` 进化树；`mcp/`、`skills/`、`chat/`、`adapters/` 扩展与通讯 |
| `apps/desktop-tauri/` | 桌面端：`src/` 前端、`src-tauri/` Rust 宿主、`runtime/` Python 桥 |
| `tests/` | Python 测试（离线、无需 key） |
| `bench/` | 评测脚本（不在桌面默认路径里） |
| `docs/` | 设计、根因复盘、评测与项目台账 |
| `tools/` | 维护脚本，例如 `sync_runtime_copies.py` |

## 安全与隐私

**写操作默认要你点头。** 每个会话独立设置权限档位：

| 档位 | 行为 |
|---|---|
| 智能（默认） | 只读与记忆 / 目标类工具自动执行；写文件、执行命令、删除记忆、建定时任务等弹窗确认 |
| 手动 | 每个工具调用都弹窗确认 |
| 完全放行 | 全部自动执行——只在你信任的环境里用 |

**没人在场时更严格。** 定时任务运行时没人能点弹窗，所以只允许只读和记忆类工具；
执行命令、写文件、删除记忆、MCP / 技能写操作、再去管理定时任务这些工具**永远不会**自动放行，
即使会话设成了"完全放行"。

**把外部内容当作不可信。** 网页、外部智能体、MCP 返回的内容都可能夹带指令。
权限放得越宽，这类注入越可能沿着调用链摸到写操作——这是当前架构最需要警惕的地方。

**哪些数据会离开你的电脑：**
- 对话内容 → 你配置的模型网关；
- `web_search` 的查询词 → 当前启用的搜索来源（默认 Tavily Keyless，可配置 SearXNG / Serper / Brave / Exa / freeserp）；`web_fetch` → 你让它抓取的网址（启用 Jina Reader 时公开链接会发给 Jina）；
- MCP / 技能 / 外部智能体 → 你自己接入的那些服务。

记忆、目标、会话历史、执行证据都只存在本地数据目录里。

## 对话指令

输入框里打 `/` 会弹出指令菜单（或点工具栏「指令 /」），指令不进入对话上下文：

| 指令 | 作用 |
|---|---|
| `/help` | 列出全部指令 |
| `/compact [重点提示]` | 立即把当前上下文压成一份摘要（可指定要保留的重点） |
| `/clear` | 清空当前会话上下文（会话保留，原始记录仍可审计） |
| `/new [会话名]` | 新建会话 |
| `/model [模型 ID]` | 查看可用模型或切换模型 |
| `/permission [readonly\|smart\|manual\|full]` | 查看或切换权限档位 |
| `/status` | 查看会话、模型、权限、上下文占用与自动压缩配置 |
| `/memory` | 查看已记住的个人事实与长期目标 |
| `/plan [off]` | 切换到 Plan 模式：权限临时锁定只读，只调研并输出可执行计划；`/plan off` 退出 |
| `/goal [off]` | 切换到 Goal 模式：按目标与验收标准持续执行，迭代上限自动提高到 24；`/goal off` 退出 |
| `/mode [normal\|plan\|goal]` | 查看或切换当前会话的工作模式 |

工作模式也可在输入框工具栏「模式」下拉里直接切换，按会话独立保存：

- **普通**：按当前权限档位直接执行任务。
- **Plan**：强制只读（写操作会被策略直接拒绝），模型先调研范围、步骤、风险与验收标准并输出计划，不假装实施；退出后恢复原权限档位。
- **Goal**：目标驱动执行，输入会附带当前进行中的长期目标；模型拆解步骤、持续调工具推进并逐条验收，迭代上限从默认值临时提高到至少 24，退出后恢复。

对话里用鼠标选中的文字可以直接拖进输入框：插入到输入框当前光标/选区位置，没有光标时接在末尾，输入区会显示虚线高亮与「松开放入输入框」提示。

自动上下文压缩默认开启，并**按当前模型的上下文窗口对齐**：工作预算 ≈ 窗口 × 80%（向下取整到千 token，例如 128K→102000、200K→160000、1M→800000），达到预算的 85% 触发压缩，小窗口（≤64K）只保留最近 2 轮，其余保留 3 轮。窗口优先取模型配置页里填的「上下文窗口」`context_window`（或环境变量 `YOAI_MODEL_CONTEXT_WINDOW`），其次按模型名推断（claude→200K、gemini/gpt-4.1→1M、gpt-5→400K、deepseek/spark/glm/qwen/kimi→128K），未知模型走保守默认 128K。`YOAI_CONTEXT_COMPACT=0` 可关闭自动压缩。

## 常用环境变量

| 变量 | 作用 |
|---|---|
| `YOAI_PYTHON` / `YAI_CORE_SRC` | 桌面端用哪个 Python、Core 在哪 |
| `YOAI_DATA_DIR` | 数据目录（默认：源码运行时为项目根下 `output/`） |
| `YOAI_SCHEDULER=0` | 关闭定时任务（默认开启；预置任务默认全关，不会自己跑） |
| `YOAI_SCHEDULER_FRESH=0` | 定时任务每次运行改为看得到之前的运行（默认每次全新上下文） |
| `YOAI_PERMISSION_MODE=allow_all` | 启动时全部放行（仅测试用） |
| `YOAI_BUILTIN_TOOLS=0` | 关闭文件 / 联网 / 终端 / 电脑操作 / Blender 等实操工具 |
| `YOAI_COMPUTER=0` | 关闭电脑操作工具（默认开，仅 Windows 有实操） |
| `YOAI_VISION_BASE_URL` / `YOAI_VISION_API_KEY` / `YOAI_VISION_MODEL` | 可选：给 `computer_task` 配一个能吃图的 OpenAI 兼容网关（三者齐全才启用，截图以 0–1000 网格图附给模型）；不配则走 UIA 控件树文本感知 |
| `YOAI_MAX_ITERS` | 单轮工具循环上限（默认沿用 Core 的 6；建模等多步任务可调到 12–20，代码内也可 `YoAiAgent(max_iters=...)` 显式传，钳制 1–50） |
| `YOAI_CONTEXT_COMPACT=0` | 关闭自动上下文压缩（默认开启） |
| `YOAI_CONTEXT_MAX_TOKENS` | 上下文 token 预算（默认按当前模型窗口对齐：窗口 × 80%；显式设置时优先，`0` 改走字符口径） |
| `YOAI_CONTEXT_MAX_CHARS` | 上下文字符预算（默认 `120000`，token 口径关闭时生效） |
| `YOAI_MODEL_CONTEXT_WINDOW` | 模型上下文窗口（tokens，可选；也可在模型配置页填「上下文窗口」，优先级高于模型名推断） |
| `YOAI_BLENDER=0` | 关闭 Blender 建模工具（默认开；没装 Blender 时如实报不可用） |
| `YOAI_BLENDER_BIN` | 显式指定 Blender 可执行文件（默认自动探测 PATH 与常见安装目录） |
| `YOAI_READONLY_ROOTS` | 额外只读挂载的目录（分号分隔），用于让智能体查看宿主机上的项目 |
| `YOAI_EVOLUTION=1` | 每次对话后尝试显式进化（默认关闭） |
| `YOAI_STREAM=0` | 关闭流式输出 |
| `YOAI_MODEL_TIMEOUT` | 单次模型调用总时长上限（秒，默认不设；卡住由传输层超时处理） |

## 评测

长期记忆在 **LongMemEval** 全量 500 题上，按"每轮对话递增写入"的真实使用方式测得
**87.2%（436/500，Wilson 95% 区间 84.0–89.8%）**，换网关全量复跑同分。

需要说明：本机没有 OpenAI key，评分用的 judge 由官方的 gpt-4o 换成了 DeepSeek，
**所以这个分数不能和官方榜单直接比较**。方法、对照实验与根因分析见
[`FINAL-SUMMARY.md`](docs/FINAL-SUMMARY.md)，复现命令在同一文档第八节。

**LoCoMo 285 题同题配对（2026-12-28，`seed=20261228`）**：在严格同模型、同 285 题一一配对、
不改判分器与题目、零裁判 token 条件下，YoAi 内置记忆链路（回放写入 + `memory_query` 检索）相对
裸模型全上下文直读（`raw`）实现主指标与总分双反超：

| 模型 | 指标口径 | `raw`（全上下文直读） | `memory`（记忆检索） | 差值 |
|---|---|---|---|---|
| `deepseek-v4.1-flash` | cat1~4 非对抗微平均（n=220） | 58.80% | **62.22%** | **+3.42** |
| `deepseek-v4.1-flash` | cat1~5 总微平均（n=285） | 66.09% | **68.73%** | **+2.64** |
| `dots3-note-prev`（跨模型 held-out，冻结代码零调参） | cat1~4 非对抗微平均（n=220） | 58.11% | **60.07%** | **+1.96** |
| `dots3-note-prev` | cat1~5 总微平均（n=285） | 65.56% | **68.13%** | **+2.57** |

关键机制突破（均在代码层完成，未靠堆手册）：压缩 `memory_query` 返回以避开 Core 上下文治理
4000 字工具结果截断与旧工具消息折叠（3050 字符预算装填 + 相关原句抽取 + 近重复合并）、检索核心字段
与宽窗口 `evidence` 计分分离及防跨人串答约束。剩余弱项为 cat3 开放推断（两模型均小幅落后，n=14）
与 Dots 侧 cat4 单跳事实（-3.59 点），留待后续通用机制继续改进。原始评测产物目录（本地）：
`bench_results/locomo_tr_v4_compact_285/` 与 `bench_results/locomo_v2_full_285/`（含 `paired_comparison.json`）。

**LongMemEval-S 真长历史（S 集，每题 ~48 个会话、~11 万 token）机制补全（2026-12-31）**：
此前 87.2% 的口径是每题只给少量证据会话的 Oracle 口径；在 **真长历史 S 集**上，基线摘要记忆仅 **59.0%**。
通过纯代码机制补全（不加手册/工具描述规则、不改判分器、0 付费 token）后，在同一批冻结的摘要记忆库、
同一答题模型 `dots3-note-prev` 下做严格同题配对：

| 方案（LongMemEval-S 100 题分层抽样，seed=20261231） | 准确率 | 说明 |
|---|---|---|
| 基线（v1 摘要事件记忆） | 59.0% | 跨会话聚合 37.0%、单会话助手 45.5% |
| 纯检索/去重/治理折叠修复（不动记忆库） | 61.0% | 跨会话聚合升至 48.1% |
| **双层记忆：原话情景层 + 检索/治理修复（干净只读复测）** | **92.0%** | 跨会话 88.9%、时间推理 96.3%、用户单会话 100%；修好 36 / 退化 3 |
| v2 高密度摘要回放 + 原话层（全链路） | 89.0% | 更密的 LLM 摘要回放并未超过「普通摘要 + 原话层」 |
| `raw`（同模型直接读全部原文对照） | 80.0% | 含 8 题安全审核拒绝/空回复；其 92 题有效作答子集为 84.8% vs 记忆 92.4% |

在另外抽出的 **100 道完全未见留出题**（与原 100 题零重叠）上，仅离线建纯原话索引（不抽摘要、0 模型 token 写入）
即取得 **`memory` 83.0% vs `raw` 79.0%**（0 空回复 vs `raw` 5 空回复，拒答识别均为 7/7）。

核心机制：① 新增原话情景索引层（`*.utterances.json` sidecar，长发言分片重叠存 + BM25/短语检索，0 模型 token），
补全摘要模型漏抽导致「整轮原话从未入库」的架构漏洞；② `memory_query` 融合事件摘要与原话命中、修复去重吞数字；
③ 出站上下文治理对 `memory_query` 保留最近 4 次完整、更早折叠为蒸馏事实行。生产默认开启原话层（可用
`utterance_index_enabled=False` 关闭，只读评测即显式关闭以保证零写回）。

> 口径提醒：judge 为免费 `glm-4-flash`（非官方 gpt-4o，抽查发现约 1/100 量级误判），不可与官方榜单横比。
> 详见 [`LongMemEval-S基线测评报告_2026-12-31.md`](LongMemEval-S基线测评报告_2026-12-31.md) 与
> [`LongMemEval-S机制补全报告_2026-12-31.md`](LongMemEval-S机制补全报告_2026-12-31.md)；复现脚本 `bench/run_longmemeval_s.py`。

## 原生「无限画布」（视频 / 生图 / 3D 建模协作）

无限画布是 YoAi 内置的可视化创作空间，由 YoAi 本体通过原生工具（`canvas_query` / `canvas_action` 等）直接读取与操作，无需 ComfyUI：

- **任务队列与可靠性**：固定 worker 池并发（`YOAI_CANVAS_MAX_CONCURRENT`，默认 3）、排队/运行中取消（连子进程 Blender/FFmpeg 一起终止）、失败一键重试、重启自动把残留任务恢复为「已中断」并支持断点续跑；撤销/重做（Ctrl+Z / Ctrl+Shift+Z）不会打断正在运行的任务。
- **画布基本功**：小地图、Ctrl+F 搜索卡片并居中高亮、Shift+拖空白或框选模式多选、分组框与整组移动、卡片复制粘贴（含跨画布与连线保留）、右键在文件资源管理器中定位素材。
- **参数化 3D 与本地渲染**：除基础几何体外支持车削（花瓶/杯皿）、NURBS 曲线管、多边形拉伸、立体文字（中文自动加载系统字体）、镜像/阵列/加厚修改器；支持 STL/OBJ/GLB 导入转 GLB 与预览、导出 STL/OBJ、bmesh 几何质检（非流形边/零面积面/极薄警告）、视觉看渲染图自动修正（最多一轮，模型不支持识图时自动跳过）以及本地渲染 360° 转盘 MP4。
- **YoAi 多步创作链与上下文联动**：底部协作条或右键「让 YoAi 继续改」锁定目标卡后一句话交给本体继续创作；「⚡ 创作链」支持「概念图 → 参数化 3D → 360° 转盘」与「概念图 → 参考图精修 → 3D → 转盘」模板，自动连线、失败停住、重试从失败步骤断点续跑而不重跑已完成步骤。
- **渠道预设与成本透明**：内置魔搭免费文生图（`Qwen/Qwen-Image`）与参考改图（`Qwen/Qwen-Image-Edit-2509`，参数 `image_url` + 异步轮询）、火山 Seedream / Seedance 等预设，模型候选可下拉也可手填，标注免费/计费提示；火山模型列表可先免费查询确认开通情况。
- **作品导出与归档**：选中作品或整画布可导出 zip（附 `manifest.json` 与说明，自动剔除密钥字段并脱敏），或归档到项目目录 `canvas-assets/`、工作台备忘录。

> 提示：魔搭免费生图高峰期单张约 2~4 分钟属正常现象（超时上限已放到 420 秒并支持随时取消）；3D 建模与 360° 转盘走本机 Blender 渲染，不消耗外部 API 额度。

## 文档导航

| 想了解 | 从这里开始 |
|---|---|
| 项目现在的真实状态 / 接下来做什么 | [`PROJECT-LEDGER-STATUS.md`](docs/PROJECT-LEDGER-STATUS.md) · [`PROJECT-LEDGER-PLAN.md`](docs/PROJECT-LEDGER-PLAN.md) |
| 定时任务与事件触发 | [`SCHEDULER-PLAN.md`](docs/SCHEDULER-PLAN.md) · [`SCHEDULER-IM.md`](docs/SCHEDULER-IM.md) · [`SCHEDULER-SMOKE-CHECKLIST.md`](docs/SCHEDULER-SMOKE-CHECKLIST.md) |
| 自我进化（RSI） | [`RSI-PRODUCT-RESEARCH.md`](docs/RSI-PRODUCT-RESEARCH.md) · [`RSI-PROMOTION-PLAN.md`](docs/RSI-PROMOTION-PLAN.md) · [`RSI-TREE-V2-DESIGN.md`](docs/RSI-TREE-V2-DESIGN.md)（设计中） |
| MCP 与技能包 | [`MCP-SUPPORT.md`](docs/MCP-SUPPORT.md) · [`SKILL-SUPPORT.md`](docs/SKILL-SUPPORT.md) |
| 桌面端协议与构建 | [`IPC-PROTOCOL.md`](apps/desktop-tauri/docs/IPC-PROTOCOL.md) · [`WINDOWS-BUILD.md`](apps/desktop-tauri/docs/WINDOWS-BUILD.md) |
| 权限与会话隔离 | [`PERMISSION-SESSION-ISOLATION.md`](docs/PERMISSION-SESSION-ISOLATION.md) |
| 终端与浏览器工具 | [`TERMINAL-AND-BROWSER.md`](docs/TERMINAL-AND-BROWSER.md) |
| 联网搜索增强 | [`WEB_SEARCH.md`](docs/WEB_SEARCH.md) |
| 记忆评测与根因复盘 | [`FINAL-SUMMARY.md`](docs/FINAL-SUMMARY.md) · [`ASSISTANT-ROOT-CAUSE-BREAKTHROUGH.md`](docs/ASSISTANT-ROOT-CAUSE-BREAKTHROUGH.md) · [`LongMemEval-S机制补全报告_2026-12-31.md`](LongMemEval-S机制补全报告_2026-12-31.md) |
| 多智能体通讯与外部接入 | [`COMMUNICATION-PLAN.md`](docs/COMMUNICATION-PLAN.md) · [`AGENT-PROBE.md`](docs/AGENT-PROBE.md) · [`BRIDGE-MAILBOX.md`](docs/BRIDGE-MAILBOX.md) |

## 开发与贡献

- 改动前后都跑一遍 `python -m pytest -q`；动了前端再跑 `npm run typecheck && npm test && npm run build`。
- 正式 Windows 安装包构建统一走 `apps/desktop-tauri/scripts/build-release.ps1`：它会自动同步最新
  `src/yoai` / `yai_core` 进内嵌 Python、校验 `core.lock.json` 版本锁与电脑操控/互联依赖门禁，并自动把
  `%USERPROFILE%\.yoai\updater.key` 的**文本内容**写入 `TAURI_SIGNING_PRIVATE_KEY` 完成 minisign 签名
  （无密码 key 后台直接出 `.sig`、退出码为 0；传文件路径会走交互密码提示卡住）。不要直接裸跑 `npm run tauri build`。
- 桌面 runtime 只保留 `apps/desktop-tauri/runtime/` 一份源码；`tauri build` 前会通过
  `npm run sync-runtime` 自动生成 `src-tauri/resources/runtime/`（已忽略不入库），
  `tests/test_runtime_copies.py` 会检查生成副本是否与源码一致，不需要手动同步。
- 文档与沟通用简体中文，含中文的文件一律 UTF-8 无 BOM。
- 提交 PR 前请阅读 [`CONTRIBUTING.md`](CONTRIBUTING.md)，并在 PR 描述里同意 [`CLA.md`](CLA.md)。

## 已知限制

- 定时任务需要应用处于运行状态；可在设置里开启“开机自启（托盘后台）”，登录后自动静默启动。关闭/关机期间错过的任务，下次启动时补跑一次；锁屏未登录期间不会运行。
- "上次被中断"的对话只能用原输入**重新发送**——Core 没有断点续跑接口，YoAi 不假装能从中间继续。
- Windows 正式安装包未做 Authenticode 商业代码签名，首次下载运行可能出现 Windows SmartScreen 提示；应用内自动更新使用独立的 minisign 更新签名（私钥仅存于发布者本机，不进仓库）与启动失败自动回滚。公网最新 Release 落后于本机迭代版本时，「检查更新」提示已是最新版属正常现象。
- 手机端说明：Android App 源码与 APK 构建产物在独立目录/仓库维护（未发布到应用商店，需手动安装 APK）；手机遥控定时任务与发图派任务要求手机与电脑经中继在线且已完成端到端加密握手（离线指令直接丢弃不补发）。桌面默认不自动接受手机派来的任务，需在电脑互联面板点「接受」或手动开启「自动接受已配对手机派来的任务 / 图片」。v0.16.5/v0.16.6 的通知栏按钮、分片发图与任务遥控已通过公网中继协议级实测，真机 UI 点击验收尚未完成。
- MCP 未支持 OAuth；技能市场不会下载未登记的地址。
- 长期记忆以本机存储为主，跨设备记忆实时同步未做；LongMemEval-S 真长历史单跳与跨会话检索已由双层记忆大幅改善，开放推断类复杂问题与裁判噪声仍有改进空间（见「评测」）。
- 进化树正在从"补工具 / 补标签"转向"按能力偏好选节点"的新设计，见 [`RSI-TREE-V2-DESIGN.md`](docs/RSI-TREE-V2-DESIGN.md)。
- 弱网 / 低带宽专项适配未做（互联中继链路已有自动重连，但未做弱网 QoS 与图片分片弱网重传增强）。

## 许可证

[PolyForm Noncommercial License 1.0.0](LICENSE) · Copyright (c) 2026 YoAi contributors。
允许个人学习、研究、实验等非商业用途，禁止商业使用。
