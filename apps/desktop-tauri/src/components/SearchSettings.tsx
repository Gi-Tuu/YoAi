import { useEffect, useState } from "react";
import { ipc } from "../lib/ipc";
import type { CustomSearchProvider, McpSearchSourceInfo, SearchConfigInfo, SearchTestResult } from "../types/ipc";
import "./SearchSettings.css";

type Draft = {
  tavily_enabled: boolean;
  duckduckgo_enabled: boolean;
  tavily_api_key: string;
  searxng_url: string;
  serper_api_key: string;
  brave_api_key: string;
  exa_api_key: string;
  jina_mode: "off" | "fallback" | "always";
  jina_api_key: string;
  language: "auto" | "zh-CN" | "en";
  custom_providers_text: string;
  mcp_search_sources_text: string;
};

const CUSTOM_PLACEHOLDER = `[
  {
    "id": "my_search",
    "name": "我的搜索",
    "url": "https://api.example.com/search",
    "method": "POST",
    "headers": {"Authorization": "Bearer \${SEARCH_API_KEY}"},
    "body": {"query": "{query}", "count": "{size}"},
    "results_path": "data.results",
    "fields": {"title": "title", "url": "url", "snippet": "snippet"}
  }
]`;

function parseCustomProviders(text: string): CustomSearchProvider[] {
  const parsed: unknown = JSON.parse(text.trim() || "[]");
  if (!Array.isArray(parsed)) throw new Error("需要是 JSON 数组");
  return parsed as CustomSearchProvider[];
}

const MCP_PLACEHOLDER = `[
  {
    "id": "my_mcp_search",
    "name": "我的MCP搜索",
    "server": "已配置的MCP服务名（也可直接填url或command）",
    "tool_name": "search",
    "args_template": {"query": "{query}", "max_results": "{size}"},
    "results_path": "results",
    "fields": {"title": "title", "url": "url", "snippet": "snippet"}
  }
]`;

function parseMcpSources(text: string): McpSearchSourceInfo[] {
  const parsed: unknown = JSON.parse(text.trim() || "[]");
  if (!Array.isArray(parsed)) throw new Error("MCP 搜索源需要是 JSON 数组");
  return parsed as McpSearchSourceInfo[];
}

function draftFrom(cfg: SearchConfigInfo): Draft {
  return {
    tavily_enabled: !!cfg.tavily_enabled,
    duckduckgo_enabled: cfg.duckduckgo_enabled ?? true,
    tavily_api_key: cfg.tavily_api_key ?? "",
    searxng_url: cfg.searxng_url ?? "",
    serper_api_key: cfg.serper_api_key ?? "",
    brave_api_key: cfg.brave_api_key ?? "",
    exa_api_key: cfg.exa_api_key ?? "",
    jina_mode: cfg.jina_mode ?? "off",
    jina_api_key: cfg.jina_api_key ?? "",
    language: cfg.language ?? "auto",
    custom_providers_text: JSON.stringify(cfg.custom_providers ?? [], null, 2),
    mcp_search_sources_text: JSON.stringify(cfg.mcp_search_sources ?? [], null, 2),
  };
}

export function SearchSettings({ tauri = true }: { tauri?: boolean }) {
  const [cfg, setCfg] = useState<SearchConfigInfo | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [query, setQuery] = useState("Python 官方文档");
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [test, setTest] = useState<SearchTestResult | null>(null);

  useEffect(() => {
    if (!tauri) return;
    const off = ipc.onMessage((m) => {
      if (m.type === "search.config") {
        setCfg(m.config);
        setDraft(draftFrom(m.config));
      } else if (m.type === "search.config_ack") {
        if (m.config) {
          setCfg(m.config);
          setDraft(draftFrom(m.config));
        }
        setNotice(m.message);
        if (m.test) setTest(m.test);
        setBusy("");
      }
    });
    void ipc.getSearchConfig().catch((e) => setNotice(String(e)));
    return off;
  }, [tauri]);

  const update = <K extends keyof Draft>(key: K, value: Draft[K]) => {
    setDraft((prev) => (prev ? { ...prev, [key]: value } : prev));
  };

  const buildPatch = () => {
    if (!draft) return null;
    try {
      const { custom_providers_text, mcp_search_sources_text, ...rest } = draft;
      return {
        ...rest,
        custom_providers: parseCustomProviders(custom_providers_text),
        mcp_search_sources: parseMcpSources(mcp_search_sources_text),
      };
    } catch (e) {
      setNotice(`自定义搜索源 JSON 解析失败：${e instanceof Error ? e.message : String(e)}`);
      return null;
    }
  };

  const save = () => {
    if (!draft || busy) return;
    const patch = buildPatch();
    if (!patch) return;
    setBusy("save");
    setNotice("");
    void ipc.setSearchConfig(patch).catch((e) => {
      setNotice(String(e));
      setBusy("");
    });
  };

  const runTest = () => {
    if (!draft || busy) return;
    const patch = buildPatch();
    if (!patch) return;
    setBusy("test");
    setNotice("");
    setTest(null);
    void ipc.testSearchConfig(patch, query.trim() || undefined).catch((e) => {
      setNotice(String(e));
      setBusy("");
    });
  };

  if (!tauri) {
    return <div className="search-settings search-settings-empty">搜索设置仅在桌面端可用。</div>;
  }

  return (
    <section data-settings-dirty={!!cfg&&!!draft&&JSON.stringify(draft)!==JSON.stringify(draftFrom(cfg))} className="search-settings" aria-label="联网搜索配置">
      <header className="search-settings-head">
        <div>
          <h2>联网搜索来源</h2>
          <p>默认使用 Tavily Keyless。填入密钥即可启用对应来源，多个来源的结果会自动合并、去重和排序。</p>
        </div>
      </header>

      {!draft ? (
        <div className="search-settings-loading">读取搜索配置中…</div>
      ) : (
        <>
          <div className="search-settings-grid">
            <label className="search-field search-field-wide">
              <span>SearXNG 实例地址 <em>可选 · 配置后优先</em></span>
              <input value={draft.searxng_url} onChange={(e) => update("searxng_url", e.target.value)}
                     placeholder="http://127.0.0.1:8888（需在 settings.yml 开启 format: json）" />
            </label>

            <label className="search-field">
              <span>Tavily API Key <em>留空走 Keyless</em></span>
              <input value={draft.tavily_api_key} onChange={(e) => update("tavily_api_key", e.target.value)}
                     placeholder={cfg?.tavily_api_key_set ? "已保存，保持脱敏值不变" : "tvly-…（免费 1000 credits/月）"} />
            </label>
            <label className="search-field search-field-inline">
              <span>启用 Tavily</span>
              <button type="button" role="switch" aria-checked={draft.tavily_enabled}
                      className={`settings-switch${draft.tavily_enabled ? " is-on" : ""}`}
                      onClick={() => update("tavily_enabled", !draft.tavily_enabled)}>
                <span aria-hidden="true" />
              </button>
            </label>
            <label className="search-field search-field-inline">
              <span>启用 DuckDuckGo（免Key）</span>
              <button type="button" role="switch" aria-checked={draft.duckduckgo_enabled} aria-label="启用 DuckDuckGo"
                      className={`settings-switch${draft.duckduckgo_enabled ? " is-on" : ""}`}
                      onClick={() => update("duckduckgo_enabled", !draft.duckduckgo_enabled)}>
                <span aria-hidden="true" />
              </button>
            </label>

            <label className="search-field">
              <span>Serper.dev API Key <em>可选 · Google 结果</em></span>
              <input value={draft.serper_api_key} onChange={(e) => update("serper_api_key", e.target.value)}
                     placeholder={cfg?.serper_api_key_set ? "已保存，保持脱敏值不变" : "注册一次性 2500 次免费"} />
            </label>
            <label className="search-field">
              <span>Brave Search API Key <em>可选 · 独立索引</em></span>
              <input value={draft.brave_api_key} onChange={(e) => update("brave_api_key", e.target.value)}
                     placeholder={cfg?.brave_api_key_set ? "已保存，保持脱敏值不变" : "每月 $5 免费额度"} />
            </label>
            <label className="search-field">
              <span>Exa API Key <em>可选 · 语义检索</em></span>
              <input value={draft.exa_api_key} onChange={(e) => update("exa_api_key", e.target.value)}
                     placeholder={cfg?.exa_api_key_set ? "已保存，保持脱敏值不变" : "适合概念相似查询"} />
            </label>
            <label className="search-field">
              <span>搜索语言</span>
              <select value={draft.language} onChange={(e) => update("language", e.target.value as Draft["language"])}>
                <option value="auto">自动（按查询判断）</option>
                <option value="zh-CN">中文优先</option>
                <option value="en">英文优先</option>
              </select>
            </label>

            <label className="search-field">
              <span>Jina Reader 正文补抓</span>
              <select value={draft.jina_mode} onChange={(e) => update("jina_mode", e.target.value as Draft["jina_mode"])}>
                <option value="off">关闭（只用本地提取）</option>
                <option value="fallback">本地正文过短时补抓</option>
                <option value="always">总是用 Jina 抓正文</option>
              </select>
            </label>
            <label className="search-field">
              <span>Jina API Key <em>可选 · 免 Key 20 RPM</em></span>
              <input value={draft.jina_api_key} onChange={(e) => update("jina_api_key", e.target.value)}
                     placeholder={cfg?.jina_api_key_set ? "已保存，保持脱敏值不变" : "不填也能用限速模式"} />
            </label>
            <label className="search-field search-field-wide">
              <span>自定义搜索源 <em>JSON 数组 · 任意 REST 搜索 API 接入即用</em></span>
              <textarea value={draft.custom_providers_text}
                        onChange={(e) => update("custom_providers_text", e.target.value)}
                        aria-label="自定义搜索源" spellCheck={false}
                        placeholder={CUSTOM_PLACEHOLDER} />
            </label>
            <label className="search-field search-field-wide">
              <span>MCP 搜索源 <em>JSON 数组 · 任意 MCP server 的搜索工具接入即用</em></span>
              <textarea value={draft.mcp_search_sources_text}
                        onChange={(e) => update("mcp_search_sources_text", e.target.value)}
                        aria-label="MCP 搜索源" spellCheck={false}
                        placeholder={MCP_PLACEHOLDER} />
            </label>
          </div>

          <p className="search-settings-warn">
            自定义源支持 GET / POST，请求字段可用 {"{query}"}、{"{size}"}、{"{language}"} 占位符；headers 中可用 ${"{ENV_VAR}"} 引用环境变量。results_path 指向结果数组，fields 指定标题、链接、摘要和日期字段路径。
          </p>
          <p className="search-settings-warn">
            MCP 搜索源可填 server（引用「MCP 服务」里已配好的名称）或直接填 url / command+args，指定 tool_name 即可并入多源聚合与交叉验证。某来源触发 429 限流会自动冷却换源；返回中的 cross_validated 标明是否真有 ≥2 个来源成功返回结果。
          </p>

          <p className="search-settings-warn">
            Jina Reader 会把要抓取的公开 https 链接发送给第三方；内网与 localhost 地址始终会被拦截。免 Key 限速 20 RPM，填免费 Key 可到 500 RPM。
          </p>

          <div className="search-settings-providers">
            {(cfg?.providers ?? []).map((p) => (
              <span key={p.id} className={`search-provider${p.configured ? " is-on" : ""}`} title={p.note || undefined}>
                {p.label}
              </span>
            ))}
          </div>

          <div className="search-settings-test">
            <input aria-label="测试搜索词" value={query} onChange={(e) => setQuery(e.target.value)}
                   placeholder="输入测试搜索词" />
            <button type="button" className="search-btn" disabled={!!busy} onClick={runTest}>
              {busy === "test" ? "测试中…" : "测试当前草稿"}
            </button>
            <button type="button" className="search-btn is-primary" disabled={!!busy} onClick={save}>
              {busy === "save" ? "保存中…" : "保存并生效"}
            </button>
          </div>

          {notice && <div className="search-settings-notice">{notice}</div>}

          {test && (
            <div className="search-settings-result" aria-live="polite">
              <div className="search-result-meta">
                <b>{test.ok ? `返回 ${test.count} 条 · ${test.elapsed_ms}ms` : "没有可用结果"}</b>
                {typeof test.cross_validated === "boolean" ? (
                  <span>{test.cross_validated ? "多源交叉验证成立" : "交叉验证未成立（单源）"}</span>
                ) : null}
                {test.providers?.succeeded?.length ? <span>成功：{test.providers.succeeded.join("、")}</span> : null}
                {test.queries_tried?.length > 1 ? <span>改写重试：{test.queries_tried.join(" → ")}</span> : null}
                {test.providers?.failed?.length ? (
                  <span className="is-bad">失败：{test.providers.failed.map((f) => `${f.provider}（${f.error}）`).join("；")}</span>
                ) : null}
              </div>
              <ol>
                {test.results.map((r, i) => (
                  <li key={`${r.url || i}`}>
                    <a href={r.url} target="_blank" rel="noreferrer">{r.title || r.url || "未命名结果"}</a>
                    <small>{r.url}{r.providers?.length ? ` · ${r.providers.join(" / ")}` : ""}</small>
                  </li>
                ))}
              </ol>
            </div>
          )}
        </>
      )}
    </section>
  );
}
