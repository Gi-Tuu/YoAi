# 传信桥 · MCP 信箱桥

> 目标：让 Trae CN / Qoder / MiniMax / ZCode / WorkBuddy 这类**没有官方 CLI/ACP 入口的纯图形界面客户端**，也能和 YoAi 双向传信。
> 原则：只借 ACP / AgentAPI / agent-desktop / MCP 的「发信、取信、状态、事件」思路，协议、存储、服务全部是 YoAi 自己的，**不引入任何第三方桥接项目或二进制**，也不绑定外部项目。

## 它怎么工作

```
YoAi 通讯页 ──发信──▶ <data_dir>/bridge/<agent_id>/<letter_id>.json
                              ▲                     │
                     yoai_mailbox_pull       yoai_mailbox_reply
                              │                     ▼
                 目标应用里的 Agent（Trae CN / Qoder …）
                              │
                     YoAi runtime 每 1.5s 轮询领取回信
                              ▼
                   回信自动出现在 YoAi 单聊会话里
```

- **不暴露端口、不需要令牌**：双方只读写 YoAi 数据目录下的 JSON 信件文件，每个智能体一个独立目录。
- **取信是拉取式**：对方 Agent 调用一次 `yoai_mailbox_pull` 就取走所有待取信件（pending → pulled），并拿到每封信的 `letter_id`、正文与附件路径；再用 `yoai_mailbox_reply(letter_id, text, files?)` 回信（`files` 可选，用于回传产物路径）。
- **超时不判死**：YoAi 等待 `timeout_s` 秒没等到回信时，会话里显示 `[已投递] 信件已投递…等待对方取信超时`；信件保留在信箱里，对方之后取信并回信，回信仍会被 runtime 轮询领回并追加到同一会话。
- **回信只送一次**：每封信带 `delivered_to_chat` 标记，领取时加锁并原子写回，避免适配器与轮询重复投递。

## 任务化与文件传递

- **发任务**：外部智能体单聊输入框旁点「发任务」，可填写标题、目标、截止时间并附带最多 5 个本地文件（单个 ≤ 10 MB）。任务以任务卡展示，状态为 `待投递 / 执行中 / 等待回信 / 已完成 / 失败 / 已取消 / 已超时`，支持取消与重试。
- **输入附件**：YoAi 将附件保存到 `<data_dir>/comms_tasks/<task_id>/inputs/`，把绝对路径写进信件正文与 `files` 元数据；MCP 的 `yoai_mailbox_pull` 会列出这些本地路径，外部智能体可直接读取。
- **回传产物**：`yoai_mailbox_reply` 新增可选 `files` 参数（本机绝对路径字符串或 `{path, name}`，最多 10 个）。YoAi 收到回信后把文件复制到 `<data_dir>/comms_tasks/<task_id>/artifacts/`，任务卡上可直接点击打开。
- **取消与截止**：取消或超过截止时间的任务会同步取消信箱中尚未取走的信件，后续迟到回信不会覆盖任务的取消/超时终态。

## 在 YoAi 里接入

1. 通讯页 → 外部智能体 → 「＋ 新建」→ 接入方式选 **信箱桥（MCP）**，填显示名称（例如 `Trae CN`）和等回信超时，保存。
2. 点开刚才建的智能体 → 编辑 → 复制 **MCP 配置**（形如）：

```json
{
  "mcpServers": {
    "yoai-mailbox": {
      "command": "<YoAi 运行用的 python.exe 绝对路径>",
      "args": [
        "-m", "yoai.mcp.mailbox_server",
        "--root", "<YoAi 数据目录>/bridge",
        "--mailbox", "c_xxxxxxxx"
      ],
      "env": { "PYTHONPATH": "<yoai 包所在目录>" }
    }
  }
}
```

3. 把这段配置合并进目标应用的 MCP 配置（Trae CN、Qoder 等应用一般有「MCP / 设置 → MCP」入口，粘贴对应 `mcpServers` 条目后重启或刷新 MCP）。配置里的 python 与路径由 YoAi 自动生成，**不需要额外安装任何依赖**。
4. 回到 YoAi 通讯页，点该智能体开始单聊发消息。
5. 在目标应用里对它的 Agent 说一句：`调用 yoai_mailbox_pull 查看 YoAi 来信，读完后用 yoai_mailbox_reply 回复`。之后每次收到信，它都能自行取信、回信。

> 外部应用的 Agent 只有在被用户触发（或它自己有轮询习惯）时才会去取信——这是纯 GUI 客户端 + 拉取式信箱的诚实边界：**回信的延迟取决于对方什么时候想起来取信**，不是实时流式对话。

## 状态与排障

| 现象 | 含义 | 处理 |
| --- | --- | --- |
| 测试按钮显示「信箱已就绪」 | 信箱目录可写，配置可用 | 去目标应用里配 MCP |
| 会话出现 `[已投递] 信件已投递…超时` | 信已进信箱，对方还没取信/回信 | 去目标应用里让它的 Agent 调 `yoai_mailbox_pull`；之后回信会自动回到会话 |
| 一直没收到回信 | 目标应用没配 MCP、Agent 没调工具、或把 MCP 工具禁用了 | 检查目标应用 MCP 列表里 `yoai-mailbox` 是否已连接，手动让它调用 `yoai_mailbox_pull` |
| MCP 启动失败 | python 路径或 PYTHONPATH 失效（例如升级换了安装位置） | 在 YoAi 编辑该智能体，重新复制配置覆盖 |

## 边界（不假装做到的事）

- 不接管对方应用的 GUI、不碰 CDP、不注入对话框；只靠对方 Agent 主动调用 MCP 工具。
- 不推送：对方不取信就不会看到信；YoAi 侧不假装「对方已读」。
- 不支持流式/中途事件（当前只有信件与最终回信）；每条回信作为一条独立消息进入会话。
- 信箱保留每个智能体最近 200 封信，超出时优先清理已回且已送回会话的旧信；删除该外部智能体时其信箱目录一并删除。
- 适用于支持 **MCP 工具调用** 的客户端/Agent；如果目标客户端不支持 MCP，后续可扩展「无障碍窗口桥」（复用 YoAi computer_tools / UIA，目前未实现）。

## 代码位置

- `src/yoai/bridge.py`：文件信箱（发信 / 取信 / 回信 / 等回信 / 领取迟到回信）
- `src/yoai/adapters/mailbox.py`：`MailboxBridgeAdapter`（L2 拉取式桥适配器）
- `src/yoai/mcp/mailbox_server.py`：stdio MCP 服务（JSON-RPC 2.0，仅暴露 `yoai_mailbox_pull` / `yoai_mailbox_reply`）
- `src/yoai/adapters/{store,hub}.py`：自定义智能体第三种 kind `bridge`、MCP 配置生成、删除清理、测试
- `apps/desktop-tauri/runtime/yoai_runtime.py`：迟到回信轮询（1.5s）与回信落回会话
- `apps/desktop-tauri/src/components/CommsPage.tsx`：信箱桥表单项与 MCP 配置复制
- `tests/test_bridge_mailbox.py`：信箱 / 适配器 / MCP stdio / Hub / runtime 全链路测试