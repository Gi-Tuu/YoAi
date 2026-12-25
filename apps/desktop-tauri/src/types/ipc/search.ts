/** 联网搜索配置与结果。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { BaseMsg } from "./core";

export interface SearchProviderInfo {
  id: string;
  label: string;
  configured: boolean;
  priority?: number;
  note?: string;
}

export interface CustomSearchProvider {
  id: string;
  name?: string;
  enabled?: boolean;
  url: string;
  method?: "GET" | "POST";
  headers?: Record<string, string>;
  params?: Record<string, unknown>;
  body?: unknown;
  results_path?: string;
  fields?: {
    title?: string;
    url?: string;
    snippet?: string;
    published_at?: string;
  };
}

export interface McpSearchSourceInfo {
  id: string;
  name?: string;
  enabled?: boolean;
  server?: string;
  transport?: "stdio" | "http";
  command?: string;
  args?: string[];
  url?: string;
  headers?: Record<string, string>;
  env?: Record<string, string>;
  tool_name: string;
  args_template?: Record<string, unknown>;
  results_path?: string;
  fields?: Record<string, string>;
}

export interface SearchConfigInfo {
  tavily_enabled: boolean;
  duckduckgo_enabled: boolean;
  tavily_api_key: string;
  tavily_api_key_set?: boolean;
  searxng_url: string;
  serper_api_key: string;
  serper_api_key_set?: boolean;
  brave_api_key: string;
  brave_api_key_set?: boolean;
  exa_api_key: string;
  exa_api_key_set?: boolean;
  jina_mode: "off" | "fallback" | "always";
  jina_api_key: string;
  jina_api_key_set?: boolean;
  language: "auto" | "zh-CN" | "en";
  custom_providers?: CustomSearchProvider[];
  mcp_search_sources?: McpSearchSourceInfo[];
  providers?: SearchProviderInfo[];
}

export type SearchConfigPatch = Partial<Pick<SearchConfigInfo,
  "tavily_enabled" | "duckduckgo_enabled" | "tavily_api_key" | "searxng_url" | "serper_api_key" |
  "brave_api_key" | "exa_api_key" | "jina_mode" | "jina_api_key" | "language" |
  "custom_providers" | "mcp_search_sources">>;

export interface SearchTestResult {
  ok: boolean;
  query: string;
  queries_tried: string[];
  count: number;
  cross_validated?: boolean;
  source_count?: number;
  providers: { succeeded: string[]; failed: { provider: string; error: string }[] };
  elapsed_ms: number;
  results: { title?: string; url?: string; providers?: string[]; relevance?: number }[];
  error?: string;
  notice?: string;
}

export interface SearchConfigMsg extends BaseMsg {
  type: "search.config";
  config: SearchConfigInfo;
}

export interface SearchConfigAckMsg extends BaseMsg {
  type: "search.config_ack";
  message: string;
  config?: SearchConfigInfo;
  test?: SearchTestResult;
}

export interface SearchResults extends BaseMsg {
  type:"search.results";ticket:string;partial:boolean;files:string[];
  hits:{sid:string;idx:number;role:string;text:string}[];
}

