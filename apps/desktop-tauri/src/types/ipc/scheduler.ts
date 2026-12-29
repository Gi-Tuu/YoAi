/** 定时任务与触发配置。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { BaseMsg } from "./core";

// ---- 定时任务（S2 协议，S4 界面）----
export type ScheduleTriggerKind = "once" | "interval" | "daily" | "weekly" | "cron" | "event";
export type ScheduleRunState = "running" | "ok" | "failed" | "timeout" | "interrupted" | "skipped";

export interface ScheduleTrigger {
  kind: ScheduleTriggerKind;
  at?: string;           // once：ISO（带时区）
  every_s?: number;      // interval：秒（≥300）
  time?: string;         // daily / weekly："HH:MM"
  weekdays?: number[];   // weekly：0=周一 … 6=周日
  expr?: string;         // cron
  event?: string;        // event：app_started / goal_created / goal_status_changed / goal_stale
  params?: Record<string, unknown>;
  tz?: string;
}

export interface ScheduleJob {
  state?: {moves?: Record<string,string>; probe_last?: {ts?: number; summary?: string; triggered?: boolean}};
  id: string;
  name: string;
  trigger: ScheduleTrigger;
  prompt: string;
  enabled: boolean;
  allowed_tools: string[];
  misfire: "run_once" | "skip";
  on_interrupt: "notify" | "retry_once";
  timeout_s: number;
  active_hours: string;
  idle_only: boolean;
  scratch: string | null;
  skip_if_scratch_empty: boolean;
  notify_targets?: string[];
  notify_on?: ("ok" | "failed")[];
  notify_files?: boolean;
  watch_mode?: boolean;
  watch_cooldown_s?: number;
  probe?: { urls?: string[]; timeout_s?: number; max_latency_ms?: number; expect_contains?: string; watch_change?: boolean; [k: string]: unknown };
  next_fire_at: string;
  last_run_id: string;
  last_state: ScheduleRunState | "";
  consecutive_failures: number;
  disabled_reason: string;
  created_by: string;
  created_at: string;
  updated_at: string;
  schedule_text: string;
  running: boolean;
  waiting: boolean;
}

/** 新建 / 编辑时发给 runtime 的字段（runtime 只合并可编辑字段）。 */
export type ScheduleJobDraft = Partial<Pick<ScheduleJob,
  "id" | "name" | "trigger" | "prompt" | "enabled" | "allowed_tools" | "misfire" | "on_interrupt"
  | "timeout_s" | "active_hours" | "idle_only" | "scratch" | "skip_if_scratch_empty"
  | "notify_targets" | "notify_on" | "notify_files" | "watch_mode" | "watch_cooldown_s" | "probe">>;

export interface ScheduleNotifyTarget {
  id: string;
  label: string;
  platform: string;
  ready: boolean;
}

export interface ScheduleArtifact {
  name: string;
  path: string;
  action?: string;
  size?: number;
}

export interface ScheduleRun {
  run_id: string;
  job_id: string;
  job_name: string;
  reason: string;
  state: ScheduleRunState;
  started_at: string;
  finished_at: string;
  summary: string;
  quiet: boolean;
  denied_tools: string[];
  evidence_id: string;
  artifacts?: ScheduleArtifact[];
}

export interface ScheduleStateMsg extends BaseMsg {
  type: "schedule.state";
  enabled: boolean;
  jobs: ScheduleJob[];
  session_id: string;
  session_name: string;
  notify_targets?: ScheduleNotifyTarget[];
}

export interface ScheduleAckMsg extends BaseMsg {
  type: "schedule.ack";
  command: string;
  ok: boolean;
  message: string;
}

export interface ScheduleRunEventMsg extends BaseMsg {
  type: "schedule.run_started" | "schedule.run_finished" | "schedule.run_interrupted";
  run: ScheduleRun;
}

export interface ScheduleJobDisabledMsg extends BaseMsg {
  type: "schedule.job_disabled";
  job: ScheduleJob;
}

export interface ScheduleRunsMsg extends BaseMsg {
  type: "schedule.runs";
  job_id: string;
  runs: ScheduleRun[];
}

