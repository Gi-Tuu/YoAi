/** 模型配置、健康度、故障演练与指纹监控。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { BaseMsg } from "./core";

export interface ModelHealthInfo {
  attempts: number;
  successes: number;
  failures: number;
  success_rate: number | null;
  avg_latency_ms: number | null;
  last_status: string;
  last_error: string;
  last_at?: number | null;
  last_latency_ms?: number | null;
  cooldown_remaining_s: number;
  consecutive_failures: number;
  state: "unknown" | "ok" | "degraded" | "cooldown";
}

export interface ModelProviderInfo {
  id: string;
  name: string;
  backend: string;        // openai | responses
  base_url: string;
  api_key: string;        // 脱敏视图：只留后 4 位
  model: string;
  context_window?: number | string;
  headers?: Record<string, string>;
  configured: boolean;
  active: boolean;
}

export interface ModelConfigInfo {
  backend: string;        // openai | responses
  base_url: string;
  api_key: string;        // 脱敏视图：只留后 4 位
  model: string;
  context_window?: number | string;
  headers?: Record<string, string>;
  configured: boolean;
  name?: string;
  active_id?: string;
  providers?: ModelProviderInfo[];
  /** 多模型编排：角色 -> 供应商 id（空串表示跟随主对话/不启用） */
  roles?: { main?: string; compaction?: string; subagent?: string; vision?: string };
  /** 主供应商失败后的回退顺序（provider id） */
  fallback_ids?: string[];
  /** 各供应商最近 7 天健康状态（key 为 provider id） */
  health?: Record<string, ModelHealthInfo>;
  /** 指纹定时监控设置（用户可设定间隔，默认关闭） */
  fingerprint_schedule?: ModelFingerprintSchedule;
  /** 当前模型最近的指纹趋势（最新在前） */
  fingerprint_trend?: ModelFingerprintTrend;
}

export interface ModelDrillStep {
  id: string;
  name: string;
  model: string;
  ok: boolean;
  status: string;
  detail: string;
  latency_ms: number;
  failover_from?: string;
  simulated?: boolean;
  mock?: boolean;
}

export interface ModelDrillResult {
  ok: boolean;
  mode: string;
  role: string;
  role_label: string;
  chain: { id: string; name: string; model: string }[];
  steps: ModelDrillStep[];
  primary_id?: string;
  primary_name?: string;
  winner_id?: string;
  winner_name?: string;
  winner_model?: string;
  status?: string;
  reason?: string;
  simulated_fallback?: boolean;
  reply?: string;
  message: string;
}

export interface ModelFingerprintProbe {
  id: string;
  label: string;
  passed: boolean;
  passed_count: number;
  samples: number;
  pass_rate: number;
  answer: string;
  expected: string | number | boolean | Record<string, unknown>;
  latency_ms: number;
  truncated: boolean;
  truncated_count?: number;
  refusal_count?: number;
  empty_count?: number;
  error_count?: number;
  error: string;
}

export interface ModelFingerprintSnapshot {
  id: string;
  version: number;
  protocol: {
    probe_version: number;
    mode: string;
    system_prompt: string;
    tools: string;
    temperature: number;
    samples_per_probe: number;
    max_tokens: number;
  };
  created_at: string;
  key: string;
  provider: { id: string; name: string; host: string; backend: string; model: string };
  ok: boolean;
  samples_per_probe?: number;
  probes_count?: number;
  passed: number;
  total: number;
  pass_rate: number;
  elapsed_ms: number;
  avg_latency_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  reasoning_tokens: number;
  reasoning_chars: number;
  avg_prompt_tokens?: number;
  avg_completion_tokens?: number;
  avg_reasoning_tokens?: number;
  avg_reasoning_chars?: number;
  avg_answer_chars: number;
  refusal_count: number;
  truncated_count: number;
  empty_count: number;
  error_count?: number;
  meta: {
    returned_models: string[];
    system_fingerprints: string[];
    headers: string[];
  };
  probes: ModelFingerprintProbe[];
}

export interface ModelFingerprintComparison {
  verdict: "baseline" | "stable" | "notice" | "suspicious";
  baseline_id: string;
  baseline_at: string;
  baseline_passed: number;
  baseline_total: number;
  baseline_pass_rate: number;
  passed_delta: number;
  pass_rate_delta: number;
  latency_delta_ms: number;
  reasoning_tokens_delta: number;
  reasoning_chars_delta: number;
  refusal_delta: number;
  truncated_delta: number;
  reasons: string[];
  baseline_created: boolean;
}

export interface ModelFingerprintResult {
  ok: boolean;
  key: string;
  provider: { id: string; name: string; host: string; backend: string; model: string };
  message: string;
  error: string;
  snapshot: ModelFingerprintSnapshot | null;
  comparison: ModelFingerprintComparison | null;
  history_count: number;
}

export interface ModelFingerprintSchedule {
  version?: number;
  enabled: boolean;
  interval_minutes: number;
  samples?: number;
  next_run_at: string;
  last_run_at: string;
  last_attempt_at: string;
  last_ok: boolean | null;
  last_verdict: string;
  last_message: string;
  last_key?: string;
  last_error?: string;
  updated_at?: string;
}

export interface ModelFingerprintTrendItem {
  id: string;
  created_at: string;
  passed: number;
  total: number;
  pass_rate: number;
  samples_per_probe: number;
  avg_latency_ms: number;
  avg_completion_tokens: number;
  avg_reasoning_tokens: number;
  returned_models: string[];
  verdict: string;
  reasons: string[];
}

export interface ModelFingerprintTrend {
  key: string;
  baseline_id: string;
  baseline_at: string;
  history_count: number;
  items: ModelFingerprintTrendItem[];
}

export interface ModelConfigMsg extends BaseMsg {
  type: "model.config";
  config: ModelConfigInfo;
}

export interface ModelConfigAckMsg extends BaseMsg {
  type: "model.config_ack";
  message: string;
  config?: ModelConfigInfo;
  drill?: ModelDrillResult;
  fingerprint?: ModelFingerprintResult;
  fingerprint_schedule?: ModelFingerprintSchedule;
}

export interface ModelFingerprintEventMsg extends BaseMsg {
  type: "model.fingerprint_event";
  fingerprint: ModelFingerprintResult;
  schedule: ModelFingerprintSchedule;
  alert: boolean;
  trend?: ModelFingerprintTrend;
}

