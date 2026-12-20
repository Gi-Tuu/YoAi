# 贡献指南（Contributing）

感谢你对 YoAi 的兴趣。在提交贡献前，请阅读以下内容。

## 1. 许可与版权

- 本项目当前采用 **PolyForm Noncommercial License 1.0.0**（见 `LICENSE`）：
  允许个人研究、学习、实验等非商业用途，禁止商业使用。
- **所有贡献必须同意 `CLA.md`（贡献者许可协议）**：你提交的代码版权将转让给项目权利人，
  使项目方能集中决定协议演进（包括未来可能放开商用）。这是项目控制权的基础。

## 2. 如何表示同意 CLA

提交 Pull Request 时，在 PR 描述中明确写一句：

```
我已阅读并同意 CLA.md，确认本次贡献的版权按 CLA 条款转让给项目权利人。
```

或在贡献文件头部加一行：

```
// SPDX-Contributor: 我已阅读并同意 CLA.md（<your-email>, <date>）
```

## 3. 贡献流程

1. Fork / 分支：`git checkout -b feature/your-change`（文档改动可用 `docs/...`）。
2. 改动前先跑一次基线测试，确认起点是绿的（环境准备见 `README.md`「快速开始」）：
   ```bash
   # Python（离线、不需要 API Key；Linux / macOS 的 PYTHONPATH 用冒号分隔）
   PYTHONPATH="src;$YAI_CORE_SRC" python -m pytest -q

   # 动了桌面前端时
   cd apps/desktop-tauri
   npm run typecheck && npm test && npm run build
   ```
3. 提交前再跑一遍全量测试，确保**没有新增失败**。测试数量随功能增长，以 CI 结果为准，不在文档里写死。
4. 提交信息用中文或英文均可，说明"改了什么 + 为什么"。
5. 提交 PR，在描述中按第 2 节同意 CLA，并说明：
   - 改动内容
   - 跑了哪些自检、最后一行结果
   - 是否引入新的第三方材料（若有，按 CLA 第 6 节标注来源与许可）
   - 有哪些**没有验证到**的地方（例如只跑了单测、没在真实模型或 GUI 上试过）

## 4. 代码约定

### 通用

- 文档与沟通用**简体中文**；含中文的文件一律 **UTF-8 无 BOM**。
- 评测代码放在独立的 `bench/`，不进桌面默认执行路径。
- 不要在源码中硬编码 API key / 凭据；配置从环境变量或 .env 读取。key 只进内存，不回显、不写日志、不进结果。
- 新功能先找一个成熟的同类实现对照（例如定时任务对照了 OpenClaw 的 cron），在设计文档里写清楚
  一致与不一致的地方，再动手。

### 与 Core 的边界

- **YAI Agent Core 是 YoAi 的产品内核，可以改，但改动必须能跟随 Core 自身更新。**
  优先在 YoAi 侧通过公开扩展点实现（继承公开类、SPI、电池注入、包装 Provider）；
  确实要改 Core 时，提交到 Core 仓库本身，不要在 YoAi 里放 Core 的私有补丁。

### 桌面 runtime 与协议

- 改了 `apps/desktop-tauri/runtime/` 下的文件后，运行 `python tools/sync_runtime_copies.py`
  同步其余副本；`tests/test_runtime_copies.py` 会检查它们是否一致。
- IPC 协议改动必须**三处同步**：`apps/desktop-tauri/docs/IPC-PROTOCOL.md`、
  `runtime/protocol.py`（或 runtime 内的消息构造）、`src/types/ipc/`（入口 `index.ts`）。
- 只**追加**消息类型和字段，不改已有消息的含义（协议版本仍为 v1）。

### 安全与权限

- 新工具默认**不进**自动放行白名单：凡是写文件、执行命令、删除数据、对外发送、
  持久化自主行为（如创建定时任务）的工具，都应走弹窗确认。
- 定时任务无人值守运行时只允许只读与记忆类工具。新增可能被无人值守调用的写类工具时，
  要同步加入 `src/yoai/scheduler/policy.py` 的永不放行名单，并补测试。
- 失败要如实可见：拿不到的数据留空，不伪造；做不到的事不假装做到
  （例如被打断的对话只能重新发送，不声称"从中间继续"）。

## 5. 已知限制（贡献前请知悉）

- **RSI 自我进化**：R0–R5 全链已接通，但产品收益仍在真实数据观察期；自动触发默认关闭，
  晋升到 active 必须人工批准。下一版"按能力偏好选节点"的设计见 `docs/RSI-TREE-V2-DESIGN.md`，尚未实现。
- **评测口径**：judge 使用 DeepSeek 而非官方 gpt-4o，LongMemEval 分数不可与官方榜单直接对比。
- **桌面分发**：正式安装包还没有内置 Python，未做代码签名；定时任务只在应用打开时运行。
- **长期记忆**：语义召回、时间版本、冲突解决尚未实现。

这些不是 bug 清单，而是当前研究状态——欢迎针对性贡献，但请先开 issue 讨论方向。
