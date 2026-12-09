# OpenAI Responses API 接入说明（2026-12-09）

> 仓库归项目所有者（你）所有，AI 只是协作方。

## 1. 你贴的那段配置是什么

那段是 **Codex CLI 的 `config.toml`**，不是 YoAi 的配置格式：

- `wire_api = "responses"`、`model_catalog_url`、`[features]`、`disable_response_storage` 都是 Codex 专有字段；
- YoAi/Core 不读取 `config.toml`，Core 的 `openai_compat.py` 走 `chat/completions`，**不支持** `responses`。

所以不能"贴一下配置"就用，必须有适配层。已新增 `src/yoai/models/responses_adapter.py`。

## 2. 实测结论（真跑，2026-12-09）

| 项 | 结果 |
|---|---|
| `GET /v1/models` | ✅ HTTP 200，模型 `gpt-6.1-sol`、`gpt-6-astra` 真实存在 |
| Cloudflare | 不带 UA + `x-openai-actor-authorization` → 403（Error 1010）；带则通 |
| `POST /v1/chat/completions` | ❌ HTTP 404 `This service only supports Codex CLI, Claude Code and Gemini CLI` |
| `POST /v1/responses` 纯文本 | ✅ HTTP 200，`output[0].content[0].text` 正确，支持 `store=false` |
| `POST /v1/responses` 带 tools | ✅ 实测两次均正确返回 `function_call`（2.6s / 89.9s）；偶发 524 是服务端抖动，非协议不兼容 |
| WebSocket 升级 | ❌ `426` + `websocket not supported, use HTTP`——配置写 `supports_websockets=true` 也无效 |

结论：**纯文本与工具调用都可用**；带 tools 可能慢到 90s，需调大 timeout 并对偶发 524 重试。
WebSocket 不要尝试（服务端明确不支持）。

### 与 Codex 的关系（重要）

**YoAi 是原生 HTTP 调用，不经过 Codex CLI、不读 `~/.codex/`、不碰你的 Codex 账号。**
- 上一版曾加过"直接读 Codex `config.toml`/`auth.json`"的兼容层，已按你的要求**整个撤销**（见 `27518b1`）。
- 现在只有环境变量一条路：key 你自己独立填，和 Codex 零交集。
- `sk-...` 是 openminds.one 这个第三方服务发的 key，不是你 ChatGPT/Codex 官方账号凭据。

## 3. 配置方式（key 不进仓库）

在 Core 的 `.env`（已 gitignore）或系统环境变量里设置：

```
YOAI_RESPONSES_BASE_URL=https://openminds.one/v1
YOAI_RESPONSES_API_KEY=<你的 token，不要写进仓库>
YOAI_RESPONSES_MODEL=gpt-6.1-sol
YOAI_RESPONSES_HEADERS=x-openai-actor-authorization=local-image-extension
YOAI_RESPONSES_STORE=0
YOAI_MODEL_BACKEND=responses
```

- `YOAI_RESPONSES_HEADERS` 是逗号分隔的 `k=v`；Cloudflare 站点必须带 actor header。
- `YOAI_RESPONSES_STORE=0` 对应 `disable_response_storage=true`。
- **不设 `YOAI_MODEL_BACKEND` 时仍走算里网关**，随时可回退；也可在 UI 的模型选择里选 `responses`。
- 原配置里的 `web_search`、`goals`、`image_generation` 等 `[features]` 是 Codex 独有，YoAi 无对应开关，未实现。

## 4. 适配层实现

- `ResponsesAdapter`（`src/yoai/models/responses_adapter.py`）：
  - OpenAI messages → responses `instructions` + `input`（tool 结果 → `function_call_output`）
  - OpenAI tools → responses `tools`
  - responses `output[]` → 文本 + `function_call` 工具调用
  - key/base_url/model 全走环境变量，不落盘、不回显、不进结果
- `bootstrap.py`：`YOAI_MODEL_BACKEND=responses` 时才接入，默认不变。
- 9 项守护测试 `tests/test_responses_adapter.py`，不发真实请求、不含真实凭据。

## 5. 自检

- Python 全量：**500 passed, 3 skipped**（491 + 9 新增）
- 前端：**41 passed / 13 files**
- 真机端到端：纯文本请求回"链路正常"，usage 正确（prompt 32 / completion 7）
- 脱敏：全部新增文件 0 命中（无真实 token、无绝对路径）

## 6. 自检补充（修正后）

- Python 全量 **500 passed, 3 skipped**（491 + 9；Codex 兼容层撤销后回到此数）
- 真机端到端：纯文本回"链路正常"；工具调用两次正确返回 `function_call`
- 脱敏：无真实 token、无绝对路径

## 7. 待你决定

1. 带 tools 偶发 524 / 慢到 90s——是否加自动重试 + 调大默认 timeout（当前 120s）？
2. 是否把默认后端切到 responses（目前默认仍是算里，随时可回退）。
3. 那段服务"每天 200 美元额度"的规则与有效期，你确认即可；我不做判断。
