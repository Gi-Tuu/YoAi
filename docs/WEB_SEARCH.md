# 联网搜索增强（多源聚合 / 去重融合 / 正文提取）

2026-12-20 起，`web_search` 与 `web_fetch` 不再直连单一 freeserp，而是走可配置的多源搜索栈；模型看到的工具名和调用方式不变。

## 1. 配置入口

桌面端「设置 → 工具与扩展 → 联网搜索」卡片，或数据目录下的 `search_config.json`（与 `config.json` 同目录，API Key 不回显给前端）。

| 字段 | 说明 |
|---|---|
| `tavily_enabled` / `tavily_api_key` | 默认开启。不填 key 走 Tavily Keyless（`X-Tavily-Access-Mode: keyless`，限速）；填 key 自动升级为正式额度（免费 1000 credits/月） |
| `searxng_url` | 可选，自建 SearXNG 地址，配置后优先级最高。需要实例 `settings.yml` 的 `search.formats` 包含 `json` |
| `serper_api_key` | 可选，Google 结果代理；仅填 key 才启用 |
| `brave_api_key` | 可选，Brave 独立索引 |
| `exa_api_key` | 可选，语义检索，适合「概念相似」类查询 |
| `jina_mode` / `jina_api_key` | `off`（默认）/ `fallback`（本地正文短于 500 字时补抓）/ `always`。Jina Reader 免 key 20 RPM，填免费 key 500 RPM |
| `language` | `auto` / `zh-CN` / `en`，影响 SearXNG 与 Serper 的语言/地区参数 |

留空或回传脱敏值（`***`）不会覆盖已保存的 key；把输入框清空再保存表示删除该 key。

## 2. 搜索流程

1. **并发请求**已启用的 provider（SearXNG → Serper → Brave → Exa → Tavily）；主源全部失败或零结果时，才用 freeserp 兜底。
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

## 4. 自建 SearXNG 示例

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

## 5. 调试与测试

- 环境变量 `YOAI_SEARCH_TIMEOUT` 可调单 provider 超时（秒，默认 12）。
- 后端单测：`tests/test_web_search.py`（覆盖配置脱敏、RRF 去重、改写重试、兜底、SSRF 拦截、Jina fallback）。
- 前端设置页测试：`apps/desktop-tauri/tests/search-settings.test.tsx`。
- runtime IPC 测试：`apps/desktop-tauri/tests/test_runtime_protocol.py::test_runtime_search_config_roundtrip_and_test`。