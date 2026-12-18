# YoAi 下一代桌面客户端（Tauri 2 + React + TS）

> 独立新工程，旧 PySide6 桌面端（`src/yoai/desktop/`）**保留不动**，作为迁移期回退方案。
> Python 内核零改动：runtime 只消费 `YoAiAgent.astream()` 的真实事件流。

## 桌面工具窗口

从右侧工具栏或浮窗标题栏拖过应用边界并松手，或点击 ↗，会按需创建无父级的 Tauri 窗口。拖动独立窗口标题栏回到主窗口内部松手，或点击 ↙，即可恢复原浮窗或分屏位置。主窗口最小化后仍可使用独立窗口，退出整个应用会结束全部窗口。

主窗口持有唯一的 Python 运行时、会话与审批状态。独立窗口通过同源 BroadcastChannel 同步工具字段和所需的摘要，文件窗口复用原有只读 IPC。仅布局持久化到本地，跨窗口移动浏览器会重新加载已打开的网址。桌面窗口入口为 `src/components/DesktopPanel.tsx`，宿主命令在 `src-tauri/src/panels.rs`。

## 输入框与待发送队列

任务运行时按 Enter 添加下一条消息。悬停纸条堆展开，拖动序号排序，双击文字编辑。拖动整组把手可浮动、右侧分屏或独立到桌面。上移到首位会等当前任务完成，立即发送会中断当前任务。

队列由主窗口 App 统一调度，编辑中和手动暂停时停止自动出队。独立队列只接收展示文本和编辑状态，附件正文由主窗口保留。队列仅在当前会话内有效，切换会话或退出会清空。

## 目录

```
apps/desktop-tauri/
├── src/                    React 前端（工作台/过程面板/悬浮胶囊/Markdown）
├── src-tauri/              Rust 宿主（启动 Python 子进程、JSONL IPC、托盘、生命周期）
├── runtime/                Python IPC runtime（命令→astream→JSONL 事件）
├── tests/                  前端单测 + 性能基准 + runtime 协议测试
├── docs/                   IPC 协议 / 功能对应 / Windows 构建 / 性能记录
└── scripts/                开发启动 + Windows 构建
```

## 快速验证（不依赖 Rust 编译）

```bash
# 1. Python runtime 测试（真 agent 构造 + 事件翻译，mock 任务）
python -m pytest tests/test_runtime_protocol.py -q

# 2. 前端类型检查 + 单测
npm install
npm run typecheck
npm test

# 3. 性能基准
npx vitest run tests/perf.bench.test.ts

# 4. Runtime 真实握手（不需要 Tauri）
echo '{"v":1,"type":"hello","client":"test","protocol":1}' | python runtime/yoai_runtime.py
```

## 启动桌面端（需 Rust 工具链）

```bash
set YOAI_PYTHON=<含 yoai 与 yai_core 的 python.exe>
set YAI_CORE_SRC=<Core/src 路径>
node scripts/dev.mjs
```

## 当前状态（诚实）

- ✅ P0：真实 Agent 任务经 IPC 跑通（`status`→事件流→`final`→`done`，实测 "1+1" 返回 "2"）
- ✅ P0：过程面板虚拟化（10,000 事件 DOM 行恒为 3，渲染 2.2ms）
- ✅ P0/P1：主工作台、Markdown、工具卡片、审批弹窗、悬浮胶囊、托盘
- 🟡 Rust 原生构建：环境 Rust 工具链下载中（网络慢），**Tauri 端到端尚未实测**
- ⏳ 设置页、会话页、多显示器/DPI、嵌入式 Python 打包（详见 `docs/FEATURE-MAPPING.md` / `WINDOWS-BUILD.md`）

详细文档：`docs/IPC-PROTOCOL.md`、`docs/FEATURE-MAPPING.md`、
`docs/WINDOWS-BUILD.md`、`docs/PERFORMANCE.md`。

## 主窗口开合

主窗使用透明、无原生阴影的 WebView。主入口安装 `src/lib/windowMotion.ts`，按真实主题按钮位置裁切工作台，`windowScene.ts` 绘制飞行、撞击和收束。独立工具窗与叠加层跳过这一流程。点击或 Esc 可跳过开屏，通用设置可关闭动效，系统减少动态效果时同步停用。

右上角 × 仍然收进托盘。系统关闭请求按已有偏好处理，托盘退出始终退出。原生端发出 window://gather 后等待主窗确认，最长 1.25 秒，隐藏或最小化时直接处理。隐藏后唤回使用 window://awaken。

## 星球与进化谱系

星球页读取现有的 archive.state，亮色绘制古树，暗色绘制星系。图中按 parent_id 连接，缺失父节点时独立显示，候选仅在同一父节点、同一明确能力标签、没有下游分支时聚合。搜索按名称、ID 和能力匹配。图中淡化的祖先只提供路径，列表与匹配数量只计算命中项。聚焦节点保留该节点和后代，可返回全图。

拖动平移，滚轮以指针为中心缩放，点击缩放百分比适应窗口。点选节点打开详情，Esc 关闭。原有验证、试用、审批与回滚由详情中的操作按钮触发。谱系计算在 src/lib/lineage.ts，视图和绘图在 src/components/GalaxyMap.tsx 与 GalaxyArt.tsx。

## 侧边栏与设置

侧栏保留新对话、搜索和更多。通过「更多」或「设置 → 通用 → 侧边栏固定入口」选择快捷项，默认显示星球、定时和通讯。模型、用量等快捷项直达设置详情。按固定顺序保存在本机 yoai-sidebar-links，首次读取兼容旧版 yoai-sidebar-pins。

项目可以展开查看会话。通过行尾菜单置顶项目或单独的会话，置顶项保存在本机 yoai-conversation-favorites。设置详情页按 Esc 返回原分类或搜索结果，再按一次退出设置。

顶部快捷项与置顶区分别支持拖动排序。将会话拖到项目名称中央并确认，可切换项目工作目录与记忆范围，保留历史与置顶状态。置顶项目行的上下边缘用于排序。运行中的任务和定时专用会话不允许迁移。

## 设置与用量

设置分类沿用主界面的墨浪与光波过渡。模型配置与用量可在详情顶部互切，两个页面首次访问时按需加载，同一次详情内保留输入。返回分类或关闭设置前请保存修改。模型管理分为我的模型、智能调度和健康监测。用量概览展示今日统计、默认按周一对齐的近 26 周热力图（可切换近 7 或 14 天曲线），以及近 30 天模型和会话用量前五。悬停或键盘聚焦查看单日统计。运行详情可切换汇总周期，保留完整排行表、工具审批和最近运行。

模型圆环按近 30 天 Token 总量计算，前五项之外归入「其他」。热力图悬停或键盘聚焦可看当天模型和会话分布，各显示前四项和剩余合计。保存预算后等待本地统计回传并核对上限。

## 进化管理

设置中的进化管理按创建日期显示非根分支，筛选使用当前状态。展开后可对照父分支配置和有分项记录的最近评测，旧报告缺失的评测数据不会补算。首页只读取档案，验证、试用和审批仍在星球页操作。验证可能改变候选状态；生成元策略提案与批准元策略仍通过元策略页进行。

## 消息通道

设置 → 消息通道可把聊天工具接入 YoAi。Telegram 支持双向对话：白名单用户私聊或群内 @机器人 即可派任务，`/new`、`/stop`、`/status`、`/whoami` 管理会话，需要审批的操作以「允许 / 拒绝」内联按钮发回聊天，也可直接文字回复允许或拒绝。飞书、钉钉、企业微信、Discord 通过群机器人 webhook 单向推送桌面任务的完成、失败和审批提醒。凭证保存在数据目录 `channels.json`，界面只显示是否已保存，不回显原文；总开关关闭即停止全部连接。每个聊天绑定一个独立会话，不混入主窗口会话。
