# 联网搜索增强（多源聚合 / 去重融合 / 正文提取）

2026-12-20 起，`web_search` 与 `web_fetch` 不再直连单一 freeserp，而是走可配置的多源搜索栈；模型看到的工具名和调用方式不变。

## 1. 配置入口

桌面端「设置 → 工具与扩展 → 联网搜索」卡片，或数据目录下的 `search_config.json`（与 `config.json` 同目录，API Key 不回显给前端）。

| 字段 | 说明 |
|---|---|
| `tavily_enabled` / `tavily_api_key` | 默认开启。不填 key 走 Tavily Keyless（`X-Tavily-Access-Mode: keyless`，限速）；填 key 自动升级为正式额度（免费 1000 credits/月） |
| `duckduckgo_enabled` | 默认开启的免 Key 公共源（走 `lite.duckduckgo.com` POST/GET，支持环境代理；国内需代理才能连通）。内置 Cookie 会话复用、默认 2s 最小请求间隔节流（`YOAI_DDG_MIN_INTERVAL_S` 可调）；遇 202 反爬页自动换 GET 重试一次，仍拦截则进入 120s 专属冷却（`YOAI_DDG_COOLDOWN_S` 可调）并自动换其他源，不拖慢聚合 |
| `searxng_url` | 可选，自建 SearXNG 地址，配置后优先级最高。需要实例 `settings.yml` 的 `search.formats` 包含 `json` |
| `serper_api_key` | 可选，Google 结果代理；仅填 key 才启用 |
| `brave_api_key` | 可选，Brave 独立索引 |
| `exa_api_key` | 可选，语义检索，适合「概念相似」类查询 |
| `custom_providers` | 通用 REST 搜索源数组，不限厂商；配置后优先于内置来源，见下方「自定义搜索源」 |
| `mcp_search_sources` | 通用 MCP 搜索源数组，不限厂商；可引用已配置的 MCP server 或直接给 url/command，见 4.2 节 |
| `jina_mode` / `jina_api_key` | `off`（默认）/ `fallback`（本地正文短于 500 字时补抓）/ `always`。Jina Reader 免 key 20 RPM，填免费 key 500 RPM |
| `language` | `auto` / `zh-CN` / `en`，影响 SearXNG 与 Serper 的语言/地区参数 |

留空或回传脱敏值（`***`）不会覆盖已保存的 key；把输入框清空再保存表示删除该 key。

## 2. 搜索流程

1. **并发请求**已启用的 provider（自定义源 → SearXNG → Serper → Brave → Exa → Querit → Tavily）；主源全部失败或零结果时，才用 freeserp 兜底。
2. **URL 归一化去重**：统一主机名大小写、去掉 `www.` 与 `utm_*`/`gclid` 等跟踪参数，同一链接合并来源列表。
3. **域名上限**：同一主机名最多保留 2 条，避免一个站点刷屏。
4. **RRF 融合 + 轻量重排**：多来源共同命中的结果按 RRF 累加排名分，再叠加少量查询词覆盖度。
5. **查询改写重试**：结果为空、相关度低或不足 2 条时，去掉「请问/帮我/是什么/吗」等口语填充后重试一次；`queries_tried` 会如实返回尝试过的查询。
6. **来源元信息**：每条结果带 `providers`、`rrf_score`、`relevance`；`published_at` 只在 provider 真实返回日期时出现，不编造。
7. 输出整体经过 `wrap_untrusted(..., source="web_search")` 边界包裹，网页内容按不可信数据处理。

## 3. web_fetch

- 仅允许公开 `https` 地址；解析 DNS 后拒绝 localhost、内网、链路本地、保留地址，重定向目标同样校验（防 SSRF）。
- 本地正文提取：去脚本/样式/导航/页脚/表单，保留段落换行，返回结构化 JSON（`title` / `final_url` / `extractor` / `chars` / `truncated` / `content`）。
- 启用 Jina Reader 时：`fallback` 只在本地提取失败或正文过短时调用；公开链接会发给第三方，结果里会带 `privacy_note` 提示。

## 4. 自定义搜索源（通用 REST 适配）

设置页「联网搜索 → 自定义搜索源」填写 JSON 数组，或在 `search_config.json` 中写 `custom_providers`。每个源只需声明请求方式和字段映射，不需要改代码：

```json
[
  {
    "id": "my_search",
    "name": "我的搜索",
    "url": "https://api.example.com/search",
    "method": "POST",
    "headers": {"Authorization": "Bearer ${SEARCH_API_KEY}"},
    "params": {"lang": "{language}"},
    "body": {"query": "{query}", "count": "{size}"},
    "results_path": "data.results",
    "fields": {
      "title": "title",
      "url": "url",
      "snippet": "snippet",
      "published_at": "date"
    }
  }
]
```

- `url` 支持 `http(s)`；`method` 支持 `GET` / `POST`；
- `{query}`、`{size}`、`{language}` 可出现在 url、params、body 中（url 内自动 URL 编码；整个字段是 `{size}` 时保留数字类型）；
- `headers` 中用 `${ENV_VAR}` 引用环境变量；敏感 header 在界面回显时脱敏，原值不离开本机；
- `results_path` 指向结果数组，支持 `data.items`、`data.items[0].list`、`$`（顶层数组）；`fields` 支持 `title`、`url`、`snippet`、`published_at` 的嵌套路径；
- 多个自定义源可同时启用，与内置来源一起走 RRF 融合、去重、域名上限和相关度阈值。

## 4.1 自建 SearXNG 示例

```yaml
# settings.yml
search:
  formats:
    - html
    - json
```

```powershell
docker run -d --name searxng -p 8888:8080 `
  -v "${PWD}\searxng:/etc/searxng" `
  -e "BASE_URL=http://localhost:8888/" `
  -e "INSTANCE_NAME=yoai-search" `
  searxng/searxng
```

然后在设置页填 `http://127.0.0.1:8888`，点「测试当前草稿」确认能返回结果；公共实例通常关闭 JSON 输出，会返回 403。

## 4.2 通用 MCP 搜索源（2026-12-25）

设置页「联网搜索 → MCP 搜索源」或 `search_config.json` 的 `mcp_search_sources` 可直接把任何 MCP server 的搜索工具并入聚合与交叉验证，不做厂商专用适配：

```json
[
  {
    "id": "my_mcp_search",
    "name": "我的MCP搜索",
    "server": "在 MCP 服务里已配置的服务名（也可直接给 url 或 command+args）",
    "tool_name": "search",
    "args_template": {"query": "{query}", "max_results": "{size}"},
    "results_path": "results",
    "fields": {"title": "title", "url": "url", "snippet": "snippet", "published_at": "published_date"}
  }
]
```

- 连接方式三选一：`server`（引用 `<data_dir>/mcp/servers.json` 已配置 server）、`url`（HTTP transport，可带 `headers`）、`command`+`args`（stdio transport，可带 `env`）。
- `args_template` 默认 `{"query": "{query}"}`，支持 `{query}`、`{size}`、`{language}` 占位符与 `${ENV_VAR}` 环境变量展开；`headers` 在配置视图脱敏显示、请求时回填真实值。
- 复用长连接 MCP client（按配置指纹缓存，配置变更自动重连）；结果解析优先 `structuredContent`，否则解析文本 content 中的 JSON（兼容代码块与嵌套 `results_path`）。
- 前端 `SearchConfig` IPC（`search.config_set` / `search.config_test`）直接支持 `mcp_search_sources`。

## 4.3 限流冷却与交叉验证状态

- 某内置或自定义源返回 429 / `rate_limit` 时进入冷却（默认 300 秒，`YOAI_SEARCH_COOLDOWN_S` 可调），冷却期内跳过该源并直接走其余来源，避免每轮都拿超时/429 撞墙。
- `run_search` 返回新增交叉验证透明字段：
  - `source_count`：本轮非空结果来源数；`cross_validated`：`source_count >= 2`（真有 ≥2 个独立来源成功返回才算交叉验证成立，避免单源+内部伪 fallback 误导模型）；
  - `corroborated_count`：多源共同命中的结果条数；`degraded`：走了兜底或仅单源成功；
  - `notice`：程序自动生成一句中文结论（如「交叉验证成立：2 个来源均返回结果，5 条获多源共同命中」或「交叉验证未成立：仅 1 个来源返回结果……结论仅作单源参考」），模型可直接据此向用户如实说明。

## 5. 调试与测试

- 环境变量 `YOAI_SEARCH_TIMEOUT` 可调单 provider 超时（秒，默认 12）。
- 后端单测：`tests/test_web_search.py`（覆盖配置脱敏、RRF 去重、改写重试、兜底、SSRF 拦截、Jina fallback），`tests/test_search_mcp_and_cross.py`（覆盖 MCP 模板/解析/连接复用与冷却、交叉验证判定），以及 `tests/test_duckduckgo_source.py`（覆盖 lite/html 双结构解析、`uddg` 链接解码、反爬 202 冷却与跳过、节流）。
- 前端设置页测试：`apps/desktop-tauri/tests/search-settings.test.tsx`。
- runtime IPC 测试：`apps/desktop-tauri/tests/test_runtime_protocol.py::test_runtime_search_config_roundtrip_and_test`。