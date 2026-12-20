/** 用量、预算与审计报表。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { BaseMsg } from "./core";

// ---- 运行观察与成本中心 ----
export interface UsageSummary {
  runs: number;
  done: number;
  failed: number;
  timeout: number;
  cancelled: number;
  decided: number;
  success_rate: number;
  failure_rate: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  avg_tokens: number;
  total_duration_ms: number;
  avg_duration_ms: number;
  model_calls: number;
  tool_calls: number;
  tool_duration_ms: number;
  avg_tool_duration_ms: number;
  tool_failures: number;
  sessions: number;
  models: number;
}

export interface UsageDailyPoint {
  date: string;
  runs: number;
  failed: number;
  tokens: number;
  prompt_tokens: number;
  completion_tokens: number;
  tool_calls: number;
  tool_duration_ms: number;
  duration_ms: number;
  model_calls: number;
}

export interface UsageModelRow {
  model_id: string;
  runs: number;
  done: number;
  failed: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  avg_duration_ms: number;
  tool_calls: number;
  last_at: string;
}

export interface UsageSessionRow {
  session_id: string;
  session_name: string;
  runs: number;
  done: number;
  failed: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  total_duration_ms: number;
  avg_duration_ms: number;
  tool_calls: number;
  last_at: string;
}

export interface UsageRecentRow {
  run_id: string;
  session_id: string;
  session_name: string;
  model_id: string;
  status: string;
  bucket: "done" | "failed" | "cancelled";
  ts: string;
  duration_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  model_calls: number;
  tool_calls: number;
  tool_duration_ms: number;
  tool_failures: number;
}

export interface UsageAuditInfo {
  window_days: number;
  events: Record<string, number>;
  tool_call: number;
  tool_result: number;
  approval: number;
  denied: number;
  top_tools: { tool: string; calls: number }[];
}

export interface UsageBudgetInfo {
  daily_token_limit: number;
  used_today: number;
  remaining: number | null;
  ratio: number;
  state: "off" | "ok" | "warn" | "over";
}

export interface UsageReport {
  generated_at: string;
  windows: {
    today: UsageSummary;
    "7d": UsageSummary;
    "30d": UsageSummary;
    all: UsageSummary;
  };
  daily: UsageDailyPoint[];
  calendar?: (Pick<UsageDailyPoint,"date"|"tokens"|"runs"|"tool_calls"> & {
    models?: {label:string;tokens:number}[];
    sessions?: {label:string;tokens:number}[];
  })[];
  models: UsageModelRow[];
  sessions: UsageSessionRow[];
  recent: UsageRecentRow[];
  audit: UsageAuditInfo;
  budget: UsageBudgetInfo;
  data_files: { usage_exists: boolean; audit_exists: boolean };
}

export interface UsageStateMsg extends BaseMsg {
  type: "usage.state";
  report: UsageReport;
}

