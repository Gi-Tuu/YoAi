# 电脑操作能力 + 建模能力 规划（对标 OpenAI Skydive）

> 2026-12-16 建立。状态：**P0（电脑操作底座）、P4（Blender 工具链 + 建模 Skill 包 + 建模基准脚本）已落地**；**P1 闭环 `computer_task` 已实现**（UIA 文本感知 + 脚本化/真实模型实测通过，真机三任务验收待跑）；P2 视觉通路：已实测当前讯飞网关不支持视觉（spark-x2.6 接受 image_url 但看不懂图、deepseek 路由 400），代码已预留 `YOAI_VISION_*` 网关开关，待接一个能看图的模型；P3 叠加层（透明高亮窗 + 状态控制条 + 暂停/继续/停止）已落地待目视验收；P5 已有建模基准脚本，桌面 10 任务基准待开工；后续进度见 `PROJECT-LEDGER-STATUS.md` / `PROJECT-LEDGER-PLAN.md`。
> 目标：让 YoAi 具备「看屏幕、动键鼠、跨应用完成桌面任务」的电脑操作能力（对标 OpenAI Skydive），
> 以及「在 Blender 里真正建出可看、可用的 3D 模型」的建模能力。

---

## 0. 一句话

Skydive 强在「实时感知 + 极速执行 + 随时可打断」，建模强在「用代码而不是用鼠标捏」。
YoAi 的路线：**原生键鼠/截屏/UI 自动化工具底座 → 看-想-做闭环 → 叠加层与急停 → Blender 代码驱动建模 + 渲染回看**。

---

## 1. 对标拆解：Skydive 有什么，YoAi 现在缺什么

Skydive（OpenAI，2026-12-14 发布，macOS ChatGPT 桌面端，Windows 尚未上线）的核心事实：

| 维度 | Skydive 做法 | YoAi 现状 | 差距 |
|---|---|---|---|
| 感知 | 连续屏幕视频流（不是"截一张想一下"），边看边做 | 无任何屏幕采集能力 | **从 0 建** |
| 输入 | 原生点击/键入/切应用，约 300 次点击/分钟，延迟极低 | 只有 shell_run / open_url，不能动鼠标键盘 | **从 0 建** |
| 模型 | GPT-6.1 Terra（快模型，流式多模态） | 讯飞 spark-x2.6 / DeepSeek，**未验证视觉输入**；Core 上下文已支持图片块，但 YoAi 自写 OpenAI 兼容适配器只处理纯文本 | **要先解决视觉模型** |
| 交互 | 语音或打字随时打断、随时改口；人一动鼠标就暂停 | 单次任务对话，可停止生成，无桌面接管概念 | 要建 |
| 反馈 | 屏幕上叠加层标注自己在干嘛、高亮位置 | 过程面板只在 YoAi 窗口里 | 要建（Tauri 透明置顶窗） |
| 跨应用 | 任意桌面应用，不改被操作软件 | 只能操作文件/代码/网页（无头） | 要建 |
| 评测 | OSWorld 2.1（人类 1.6h 的任务约 2 分钟） | 无桌面操作评测 | 后续自建小基准 |
| 成熟度 | macOS 先发，Pro/企业用户 | Windows 本地 + 自己的 runtime | 平台不同，不必照抄 |

同时注意真实评测里的结论（差评实测）：**Skydive 用鼠标在 Blender 里捏模型，效果明显不如用代码生成**。
所以「建模能力」不按 Skydive 的鼠标路线走，而是 **bpy 代码驱动 + 渲染图回看 + 必要时 GUI 操作兜底**。

---

## 2. 本机环境侦察（2026-12-16）

- 显示：Windows 桌面，逻辑分辨率 1707×1067（高 DPI 缩放，截屏/输入必须做 DPI aware）。
- YoAi 运行时 Python：`C:\Users\sheng\AppData\Local\Programs\Python\Python314\python.exe`，已装 Pillow / numpy / cv2 / pytest / anthropic / httpx；
  **没有** pyautogui / uiautomation / pywinauto / mss / pynput / comtypes / pywin32。
  → 键鼠注入用 ctypes 调 `SendInput`，截屏用 `PIL.ImageGrab`，**零新增依赖**；UI Automation 作为可选依赖（没装就如实降级）。
- Blender：`D:\soft\Blender\5.3\blender.exe`（Blender 5.3 已安装，YoAi 尚无任何 Blender 工具）。
- 模型网关（Core `.env`）：`LLM_MODEL=spark-x2.6`，`LLM_STRONG_MODEL=deepseek-*`，均为文本/工具调用模型；是否支持图像输入待实测。
- YoAi 工具现状：51 个（记忆/目标、文件、联网、代码与 LSP、定时、MCP、技能、子代理），**没有任何 GUI 感知或输入工具**。
- Core 侧基础：`kernel/context.py` 支持 `multimodal` 内容数组；`llm/anthropic.py` 会把 `image_url` data URI 转成 image 块；`openai_compat.py` 声明 `yai_multimodal=True`。
  YoAi 自写 `models/openai_compat_adapter.py` 的 `_extract_text` 只看字符串 content，图片会丢；需要补一条多模态通路。

---

## 3. 能力设计

### 3.1 电脑操作工具底座（`src/yoai/computer_tools.py`）

感知类（只读，进 smart / readonly 白名单）：

| 工具 | 作用 |
|---|---|
| `screen_capture` | 截当前屏/指定显示器/指定窗口；参数：scale（默认 0.5 省 token）、坐标网格叠加、返回文件路径 + 图像块；支持区域裁剪 |
| `screen_info` | 显示器数量/分辨率/DPI/缩放、当前前台窗口（标题/进程/边界）、光标位置 |
| `window_list` | 列出可见顶层窗口：句柄、标题、进程名、是否前台、边界 |
| `desktop_tree` | Windows UI Automation 元素树（控件类型/名称/边界/可用动作），作为不依赖视觉的文本感知；未装 `uiautomation` 时如实返回不可用 |

执行类（**不自动放行**，smart/manual 档每次弹窗；readonly 档直接拒绝；定时/无人值守一律禁止）：

| 工具 | 作用 |
|---|---|
| `mouse_action` | move / click（左中右、单双击）/ drag / scroll / 相对位移；坐标基于最近一次截图的坐标系，自动换算 DPI |
| `key_action` | type（逐字或粘贴输入）/ press 组合键（如 ctrl+s）/ key_down / key_up / hotkey 序列 |
| `window_action` | 激活 / 最大化 / 最小化 / 关闭（需确认）/ 移动调整大小 |
| `computer_batch` | 一轮内一次执行多步动作（点击、等待、键入混合），减少模型往返次数——这是逼近 Skydive 速度的关键 |

### 3.2 感知设计（没有视觉模型也能跑， 有视觉模型更像 Skydive）

- **一等公民是截图**：截屏缩放到合适尺寸，叠加 0–1000 归一化坐标网格（模型报归一化坐标，宿主换算真实像素），返回给多模态模型。
- **文本兜底**：`desktop_tree`（UIA）+ 窗口列表 + OCR（可选）把界面转成带坐标的元素列表，纯文本模型也能点。
- **多模态通路**：`computer_agent` 预留 `YOAI_VISION_BASE_URL / YOAI_VISION_API_KEY / YOAI_VISION_MODEL` 三件套，齐全时把每轮最新截图（JPEG data URI，带 0–1000 网格）作为 `image_url` 块附在观察消息里；不配则纯文本感知。
  **2026-12-16 实测**：讯飞网关 `/v1/models` 只列出 `spark-x2.6`；带 `image_url` 的请求返回 200 但模型在 reasoning 里说「图片的 base64 是文本模型读不了的」、不识别颜色 → 文本模型，不吃图；`deepseek/deepseek-v4.1-flash-1017` 带图返回 400 `no category route found`。P2 需要另接视觉网关（如智谱 GLM-4V、通义 qwen-vl、Gemini 等）或换支持视觉的模型，把三件套填上即可启用。
- **模板匹配 / 等待稳定**：轮询等待画面变化停止再继续（替代固定 sleep）。

### 3.3 闭环与交互（对标 Skydive 的"实时"）

- `computer_task` 子代理式循环：观察 → 决策 → 动作批 → 观察核验 → 直到完成或失败，步数/时长上限；
  每步落审计日志（动作、坐标、截图路径），可选接入 YoAi 过程面板与证据系统。
- **叠加层**：Tauri 透明置顶窗，显示「YoAi 正在操作」状态条、即将点击位置的高亮圈、暂停/停止按钮；标注层只显示不拦截输入。
- **随时打断**：全局急停热键（默认 Esc 连按两次或 Ctrl+Alt+Q）立即中止循环并释放按住的键；用户移动鼠标到角落也可触发暂停（可配）。
- **速度目标**：本地动作毫秒级；主要瓶颈是模型往返，靠动作批处理 + 小截图 + UIA 直点压缩轮次。不承诺 Skydive 的 17–26 倍数字（那是模型侧流式架构）。

### 3.4 安全与隐私

- 新权限边界：执行类工具永不进 smart / readonly 白名单；smart/manual 每次弹窗并显示「将点击/输入什么、目标窗口是谁」。
- 定时任务、事件触发、子代理默认**禁用**执行类工具（无人值守不能动用户电脑）。
- 首启提示：截屏内容会离开本机发往模型网关；截图默认只存本地工作区 `output/computer/`，可关。
- 审计：每次动作写 `output/computer/audit.jsonl`（时间、工具、参数、前台窗口、结果）。
- 敏感输入保护：检测到密码框/受保护字段时拒绝键入（UIA `IsPasswordProperty`）。

### 3.5 建模能力（`src/yoai/blender_tools.py`）

环境：`D:\soft\Blender\5.3\blender.exe`（路径可配 `YOAI_BLENDER_BIN`，自动探测 PATH）。

| 工具 | 作用 |
|---|---|
| `blender_info` | 探测 Blender 版本与可用性（只读，免确认） |
| `blender_inspect` | 读取 .blend 场景摘要：对象层级、尺寸/面数、材质、相机、灯光、单位（只读） |
| `blender_run` | 在指定工程上后台执行一段 bpy 脚本（`blender -b file.blend --python-expr`/`--python`），返回 stdout 摘要与错误；写操作需确认；脚本工作目录限工作区 |
| `blender_render` | 渲一张预览图（确定性参数：相机/分辨率引擎）落到工作区并返回图像块，供模型自查外观 |

建模方法（写成 YoAi Skill 包，不是硬编码流程）：

1. 需求拆解与参考分析（比例、关键特征、材质语言）→ 2. 灰模/块面 → 3. 细节与拓扑 →
4. 材质与灯光（PBR、程序化节点）→ 5. 渲染到图 → 6. 看图自评、迭代修正 → 7. 导出（.blend / glb / fbx）。

原则：
- **代码驱动精度**：尺寸用毫米级数值约束、修改器非破坏堆叠，能脚本化的绝不用鼠标拖。
- **渲染回看闭环**：每轮改动渲染一次，模型必须"看图说话"再改——这是效果的关键，也依赖多模态通路。
- **GUI 兜底**：只在必须图形界面（着色器编辑器、雕刻笔刷、资产浏览器）时才用电脑操作工具，作为 3.6 的子集。
- 参考图与成品都留在工程目录，便于对比。

### 3.6 两者关系

电脑操作是通用底座，建模是垂直场景：建模主路走 bpy，GUI 操作只做兜底与演示；
电脑操作也可以操作 Blender 界面（对标 Skydive 实测案例），但内部评估标准是「渲染出来的模型质量」。

---

## 4. 分阶段计划与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| P0 底座 | computer_tools 感知/执行工具（ctypes SendInput、ImageGrab、窗口枚举、DPI 换算）+ 权限与审计 + 单元测试 | 离线测试全绿；真机：截屏、移动/点击/键入、切窗口可用；readonly 档拒绝 |
| P1 闭环 MVP | `computer_task` 循环（文本感知 UIA 或视觉）+ 急停热键 + 动作批处理（20 个测试 + 真实模型 1 步 5s 实测；密码框拒绝输入） | 真机完成 3 个任务：打开记事本写一段文字并保存；在浏览器搜索并打开结果；在设置里改一个选项（待跑） |
| P2 视觉通路 | 多模态图片块透传 + 选一个视觉模型实测 + 坐标网格截图（代码已预留 `YOAI_VISION_*` 三件套与截图 data URI；当前网关实测不吃图，待接视觉模型） | 模型能看懂截图并点中目标（标注位置与真实控件偏差在容差内）；3 个纯视觉任务通过 |
| P3 叠层与交互 | Tauri 透明置顶叠加层、状态/高亮/暂停按钮、边做边改口 | 目视验收：操作期间能看到状态与高亮，点暂停立即停下 |
| P4 建模工具链 | blender_info/inspect/run/render + 建模 Skill 包（`skills/blender-modeling/` + playbook.md，`tools/install_skill.py` 安装） | 真机：从一句描述建出一个带材质和灯光的产品级小模型（如马克杯/耳机盒），渲染图可看；能按反馈迭代两轮（工具/Skill 已就绪，模型端到端待稳定网关窗口复跑） |
| P5 评测与提速 | 建模基准 `tools/modeling_bench.py`（mug / earbuds_case，客观判分场景+渲染图）；桌面 10 个任务基准待开工 | 有可复跑分数；记录平均步数与耗时（建模基准首次真跑：Core 默认 6 轮工具预算不够，已加 `YOAI_MAX_ITERS`/`max_iters` 可调；待复跑） |

---

## 5. 风险与待拍板

1. **视觉模型**：已实测：当前讯飞网关（spark-x2.6）接受 `image_url` 但模型自己承认读不了图；DeepSeek 路由带图 400。P2 需接一个能看图的模型网关（`YOAI_VISION_*` 三件套，代码已就绪），过渡期用 UIA 控件树 + 快捷键文本感知。
2. **速度预期**：Skydive 的 17–26 倍来自模型流式架构，YoAi 在文本网关 + 轮次式循环下只能做到「功能对标、速度尽力压缩轮次」，不吹数字。
3. **安全边界**：电脑操作是迄今权限最大的能力（能点任何东西），默认必须弹窗确认；无人值守/定时禁用。
4. **Blender 版本**：本机是 5.3，bpy API 与 4.x 有差异，脚本写法以本机实测为准。
5. **依赖策略**：优先零新增依赖（PIL/numpy/cv2 已有）；UIA 用可选依赖，缺了不假装可用。