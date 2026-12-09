# 模型配置指南（2026-12-09 整理）

> 仓库归项目所有者（你）所有，AI 只是协作方。
> 本文是当前模型接入的**唯一入口文档**：怎么配、有哪两条链路、实测结论、安全边界。

---

## 0. 快速开始（给别人安装用它）

别人安装 exe 后**不会自动配置**（包里没有 `.env`）。两条路：

1. **UI 配置（推荐）**：启动 exe → 左侧"模型"页 → 填 Base URL / API Key / 模型名 → 测试连接 → 保存并生效。配置存本地 `model_config.json`（gitignore），key 只显示脱敏串（后 4 位），**无需重启**。
2. **`.env` 配置**：参照仓库根 `.env.example`（纯占位符）填 Core 的 `.env`。

**没配任何网关会怎样**：静默降级到离线 DemoModel（假回答）。现在 UI 会显示"**离线演示模式**"横幅明确提示，不再误导。

---

## 1. 当前两条模型链路

| 链路 | 适配器 | 协议 | 启用方式 | 状态 |
|---|---|---|---|---|
| **通用 OpenAI 兼容网关（默认）** | `OpenAICompatAdapter`（旧名 SuanliAdapter） | `chat/completions` | Core `.env` 或 UI 配置页选"OpenAI 兼容" | ✅ 当前默认；你本机指向讯飞 MaaS `spark-x2.6`（10 亿词元/9 天） |
| **OpenAI Responses API** | `ResponsesAdapter` | `responses` | UI 配置页选"Responses API"，或 `YOAI_MODEL_BACKEND=responses` | ✅ 已实现、实测可用，默认关闭 |

- 算里免费活动已结束（12-09），类名已从主链路移除，旧名仅兼容别名。
- 两条链路都不经过 Codex CLI、不读 `~/.codex/`、不碰你的 Codex 账号（有守护测试锁死）。

## 2. 你贴的 Codex 配置是什么

那段 `model_provider = "OpenAI"` / `wire_api = "responses"` / `[features]` 是 **Codex CLI 的 `config.toml`**，YoAi/Core 不读它。所以做了原生适配层，不是"贴配置就能用"。

曾加过"直接读 Codex `config.toml`/`auth.json`"的兼容层，你担心影响 Codex 账号后**已整个撤销**（`27518b1`）。现在 key 只能你自己独立填，和 Codex 零交集。

## 3. Responses API 实测结论（真跑）

| 项 | 结果 |
|---|---|
| `GET /v1/models` | ✅ 200，模型 `gpt-6.1-sol`、`gpt-6-astra` 等 17 个真实存在 |
| 不带 UA + `x-openai-actor-authorization` | ❌ Cloudflare 403（Error 1010） |
| `POST /v1/chat/completions` | ❌ 404：`only supports Codex CLI, Claude Code and Gemini CLI` |
| `POST /v1/responses` 纯文本 | ✅ 200，`output[0].content[0].text` 正确，支持 `store=false` |
| `POST /v1/responses` 带 tools | ✅ 正确返回 `function_call`（2.6s / 89.9s）；偶发 524 是服务端抖动 |
| WebSocket 升级 | ❌ 426 `websocket not supported, use HTTP`——配置写 `supports_websockets=true` 也无效，**不要尝试** |

结论：**纯文本与工具调用都可用**；带 tools 慢到 90s，已内置超时 240s + 重试 2 次（仅 transport 与 524/502/503/504/408，401/403/402/429 不重试），结果带 `attempts` 可审计。

## 4. 配置方式

### UI（推荐，无需重启）

"模型"页填：后端协议 / Base URL / API Key / 模型名（Responses 还可填额外请求头）。
- **测试连接**：临时配置发最小请求，不落盘、不改当前生效配置，测完恢复环境。
- **保存并生效**：写本地 `model_config.json` + 注入环境变量（仅内存）+ 重建主对话模型。
- key 脱敏显示；留空表示保持旧 key 不变。

### 环境变量 / `.env`

`.env.example`（仓库根，纯占位符）列了三种方式。Responses 专用变量：
```
YOAI_RESPONSES_BASE_URL / YOAI_RESPONSES_API_KEY / YOAI_RESPONSES_MODEL
YOAI_RESPONSES_HEADERS=k=v,k2=v2    # Cloudflare 站点需带 actor header
YOAI_RESPONSES_STORE=0              # 对应 disable_response_storage
YOAI_RESPONSES_TIMEOUT=240          # 默认 240s
YOAI_RESPONSES_RETRIES=2            # 默认 2 次
YOAI_MODEL_BACKEND=responses        # 启用 Responses；不设则走通用网关
```

Codex 独有的 `[features]`（`web_search` / `goals` / `image_generation`）YoAi 无对应开关，未实现。

## 5. 安全边界

- key 只在内存/本地配置文件使用，**不回显、不写日志、不进仓库**。
- `model_config.json` 在 `dist/output/`，已 gitignore；GUI 显示脱敏串。
- 第三方 endpoint 的信誉与额度规则由项目所有者自行确认；AI 不做判断。
- 你的 Codex 账号与 openminds.one 的 key 是两套凭据，互不关联。

## 6. 自检（2026-12-09 最终）

- Python 全量 **521 passed, 3 skipped**；前端 **48 passed / 15 files**
- `npm run build` 通过；runtime 五副本一致
- 真机端到端：纯文本"链路正常"、工具调用正确返回 `function_call`、Codex config 直驱（已撤销前验证）、UI 配置页协议回环（get→set→ack 脱敏 key）
- 脱敏：所有改动文件 0 命中（无真实 token / 供应商域名 / 绝对路径）
- GUI：你启动 exe 目视验收通过（模型页 + 按钮配色修复后）

## 7. 相关文件

- `src/yoai/models/responses_adapter.py` / `openai_compat_adapter.py`：两个适配器
- `src/yoai/model_config.py`：配置数据层
- `apps/desktop-tauri/src/components/ModelConfigPage.tsx`：UI 配置页
- `tests/test_responses_adapter.py` / `test_model_config.py` / `test_openai_compat_rename.py`：守护测试
- `PROJECT-LEDGER-STATUS.md`：项目当前进度总表
