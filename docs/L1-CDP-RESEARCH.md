# L1 GUI 客户端 CDP 接管可行性研究

> 状态：调研结论，**未改产品代码**。实测日期 2026-12-19，Windows 本机。
> 探针方式：用一次性 `--user-data-dir`（临时目录，不登录、不触碰真实用户配置与会话）启动应用并带 `--remote-debugging-port=<随机端口>`，11 秒后请求 `http://127.0.0.1:<port>/json/version` 与 `/json/list`，随后结束进程并删除临时目录。

## 一、结论先行

1. **技术上可行**：本机 6 个 Electron / VSCode 系应用（ZCode、MiniMax Code CN、DeepSeek Harness、WorkBuddy、Trae CN、Qoder CN）**全部接受** `--remote-debugging-port`，端口返回可用的 DevTools WebSocket，能拿到真正的 page target。
2. **但不能无脑做**：CDP 接管有四个硬约束——必须带参数**重启**应用（会打断用户当前窗口）、DOM 选择器随版本变化、调试端口**无鉴权**（本机任意进程可连，等价交出会话令牌与页面读写权）、自动操作第三方客户端存在条款与风控风险。
3. **更优路径存在**：部分「L1 应用」其实自带了官方非交互入口，不该走 CDP：
   - **OpenCode**：官方 `opencode acp`（ACP stdio server）、`opencode run`（一次性执行，`--format json`、`--session`、`--continue`、`--auto`），本机 2.4.2 已装且后台服务在跑（`127.0.0.1:28894`，`opencode api` 可调）。
   - **DeepSeek Harness**：同机已有 npm 全局 `dsh` CLI（`dsh --profile headless "任务"` 已被 `dsh-run.ps1` 日常使用）与第三方 `deepseek-acp`（ACP 适配器）。
   - 这两者应归入 **L2 自定义 CLI / ACP**，不纳入 CDP 接管范围。
4. **纯 GUI 应用仍只能 CDP**：Trae CN、Qoder / Qoder CN、MiniMax Code CN、ZCode、WorkBuddy、ChatGPT（Store 版未探测）。其中 Qoder CN 的 `collaboration-cli` 只服务协作云项目（host-bound launcher），Trae CN 的 `bin/trae-cn` 是 VS Code 风格 CLI（开目录、装扩展），都不能发对话。

## 二、CDP 实测结果

| 应用 | 可执行文件 | `--remote-debugging-port` | 渲染进程 | 页面 target |
|---|---|---|---|---|
| ZCode | `E:\agent\zcode\ZCode.exe` | ✅ | Chrome/152.0.7977.130 | `file:///.../app.asar/out/renderer/index.html?restoreSession` |
| MiniMax Code CN | `E:\agent\MiniMax Code CN\MiniMax Code.exe` | ✅ | Chrome/148.0.7778.280 | `app://./archon` |
| DeepSeek Harness | `E:\agent\dsh\DeepSeek Harness.exe` | ✅ | Chrome/152.0.7977.130 | `dsh-app://app/` |
| WorkBuddy | `E:\agent\WorkBuddy\versions\5.13.1\WorkBuddy-app.exe` | ✅ | Chrome/138.0.7204.251 | `file:///.../app.asar/renderer` |
| Trae CN | `E:\agent\Trae CN\Trae CN.exe` | ✅ | Chrome/142.0.7444.235 | `vscode-file://vscode-app/...` |
| Qoder CN | `E:\agent\Qoder CN\Qoder CN.exe` | ✅ | Chrome/150.0.7871.250 | `qoder-cn-app://renderer/index.html?...`（2 个 page） |

说明：
- 以上探测只验证到「启动到首页、可连 DevTools」，**未登录、未发送任何消息**；真实登录态下输入框、发送按钮、流式结束判定的 DOM 尚未验证。
- Qoder（国际版）、ChatGPT（WindowsApps 版）未单独探测；ChatGPT 客户端对应的 `codex` CLI / ACP 适配器已在本机全局 npm 里，优先官方通道。

## 三、非 CDP 入口盘点

| 应用 | 发现 | 可用性判断 |
|---|---|---|
| OpenCode | `resources\opencode-cli.exe` v2.4.2；npm 全局 `opencode`；子命令 `run`、`acp`、`api`、`session`、`service` | **推荐接入（L2）**，无需 CDP |
| DeepSeek Harness | npm 全局 `dsh`（`--profile headless`）；第三方 `deepseek-acp` 0.9.0；`dsh-run.ps1` 已在用 Codex++ 代理 | **推荐接入（L2）**，无需 CDP |
| WorkBuddy | `app.asar` 内有 `main/acp.js`（ACP 编解码），但主入口 `main/index.js` 未引用 `acp`，asar 内没有 `bin/wb`，安装目录也没有公开 CLI；`resources/wb-guest-sdk` 是插件 SDK | 有内部 ACP 组件、暂无公开稳定入口；CDP 仅作备选且按易碎对待 |
| Qoder CN | `resources\collaboration-cli`（`@ali/qoder-collab-cli 0.1.7`），桌面 Agent 操作协作云项目用 | 不是聊天接口，不适用 |
| Trae CN | `bin\trae-cn.cmd` 调 `out\cli.js`（VS Code CLI） | 只能开目录/装扩展，聊天需 CDP |
| ZCode / MiniMax | asar 里有 ACP SDK / app-server 协议名，但未找到公开 CLI 入口 | 聊天需 CDP |

## 四、CDP 接管怎么做（架构草案，未实施）

### 4.1 连接与操作
- 连接：`GET http://127.0.0.1:<port>/json/list` → 取 `type=page` 的 `webSocketDebuggerUrl` → WebSocket 发送 `Runtime.evaluate`、`Input.dispatchMouseEvent`、`Input.insertText`、`DOM.*`、`Page.captureScreenshot` 等命令。
- 发消息：按可访问性语义定位输入框（role / placeholder / aria-label / data-testid），聚焦后用 `Input.insertText` 或原生 setter + `input` 事件写入，再用真实键鼠事件点发送（`isTrusted=true`）。**不要**直接改前端框架内部 store，版本一换即碎。
- 收回复：轮询或 MutationObserver 观察消息列表；完成判定用「停止按钮 → 发送按钮」状态回切、`aria-busy` 消失 + 文本稳定 N 秒；超时要能中止并报错。
- 适配层：一应用一适配器，带「版本白名单 + 选择器自检」；自检失败明确返回「该版本暂不支持接管」，**绝不盲目点击**。

### 4.2 启动方式（关键风险点）
- CDP 端口必须在进程启动时带 `--remote-debugging-port` 才存在，无法给已运行实例热开。
- 因此接管模型只能是「**由 YoAi 以接管模式启动（或经用户确认后重启）**」：
  1. 检测目标应用是否在运行；在运行 → 告知会关闭并重启该应用，需要用户确认；
  2. 用随机端口 + 用户原有 `--user-data-dir` 启动（保留登录态）；
  3. 操作结束立即结束该实例并普通重启（或让用户手动重开）。
- **禁止**常驻固定端口。CDP 无鉴权，暴露期间本机任意进程都能读写页面、读 Cookie/令牌、调内部接口；端口应随机、只绑 `127.0.0.1`（Electron 默认）、不要加 `--remote-allow-origins=*`。

### 4.3 安全与边界
- 只做「用户显式发起的单条消息」：不自动点授权/支付/升级/登录弹窗，遇到弹窗把状态回报给用户。
- 外部回复内容、页面文本一律当不可信数据，不得反向驱动 YoAi 的 CDP 操作（沿用提示注入边界）。
- 每次发送会真实消耗用户在该客户端的额度；默认应在发送前有确认或明确开关。
- 对接管失败的应用保持 L1 标注（仅唤起），自检通过且本实例由 YoAi 启动显示「已接管」才临时可会话。

### 4.4 建议接入分级
1. **第一批（官方入口，零风险）**：OpenCode（`opencode acp` 或 `run`）与 DeepSeek Harness（`dsh` / `deepseek-acp`）走 L2 CLI/ACP。
2. **第二批（CDP，按应用逐个启用）**：先做 1 个应用打通「重启接管 → 发消息 → 收回回复 → 退出恢复」闭环，再扩到其余；每个应用单独做版本自检。
3. **不做**：内置代码编辑器（Trae CN）的写文件/改代码操作自动化，只做对话收发；不做批量/定时向第三方客户端发消息。

## 五、若批准落地前还需真机验证的清单

1. 真实登录态下：输入框、发送按钮、回复容器的稳定选择器（各应用）。
2. 发送「只回复 OK」并收回回复的完整往返（会消耗少量额度）。
3. 流式结束判定、超时、停止生成的取消路径。
4. 应用内工具调用确认、额度/更新/登录弹窗的识别行为。
5. 「重启接管」对用户当前窗口的影响（会话是否自动恢复）。
6. 端口暴露时间窗口与结束后实例是否真正退出。

## 六、主要风险摘要

- **稳定性**：第三方客户端 UI 随时改版，DOM 适配会断；必须失败即报、不假成功。
- **安全**：调试端口=本机任意进程可接管该应用会话；只能在用户知情下短暂开启。
- **合规**：自动操作客户端可能触犯第三方条款/风控；仅做用户自己主动发起的对话。
- **成本**：消息由对方客户端内的 Agent 额度结算，YoAi 侧不承担也无法拦截。