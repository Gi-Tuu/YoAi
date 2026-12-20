/** 业务任务中心与模板。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { BaseMsg } from "./core";
import type { ScheduleNotifyTarget, ScheduleTriggerKind } from "./scheduler";

// ---- 业务任务中心 ----
export type BusinessTriggerKind = "manual" | "schedule" | "event";
export type BusinessTriggerEvent =
  | "app_started" | "goal_created" | "goal_status_changed" | "goal_stale"
  | "business_task_completed" | "business_task_failed"
  | "business_task_waiting_approval" | "im_message";

export interface BusinessTrigger {
  kind: BusinessTriggerKind;
  enabled?: boolean;
  schedule?: {
    kind: Exclude<ScheduleTriggerKind, "event">;
    at?: string;
    every_s?: number;
    time?: string;
    weekdays?: number[];
    expr?: string;
    tz?: string;
  };
  misfire?: "run_once" | "skip";
  schedule_text?: string;
  event?: BusinessTriggerEvent;
  event_text?: string;
  params?: Record<string, string | number | boolean>;
  next_fire_at?: string;
  last_fired_at?: string;
  last_result?: string;
  last_error?: string;
  last_skip_at?: string;
  last_skip_reason?: string;
  last_source?: string;
}

export type BusinessTaskStatus =
  | "draft" | "queued" | "running" | "waiting_approval" | "completed" | "failed" | "cancelled";
export type BusinessStepStatus =
  | "pending" | "running" | "waiting_approval" | "completed" | "failed" | "skipped";
export type BusinessNotifyOn = "completed" | "waiting_approval" | "failed";

export interface BusinessStepLog { at: string; kind: string; text: string }

export interface BusinessStep {
  id: string;
  title: string;
  prompt: string;
  depends_on: string[];
  acceptance: string;
  requires_approval: boolean;
  allowed_tools: string[];
  status: BusinessStepStatus;
  output: string;
  error: string;
  reason_code: string;
  logs: BusinessStepLog[];
  started_at: string;
  finished_at: string;
  attempt: number;
  approved_at: string;
  approved_by: string;
  approval_note: string;
}

export interface BusinessArtifact {
  id?: string;
  run_id?: string;
  step_id?: string;
  name: string;
  path: string;
  action?: string;
  size?: number;
  created_at?: string;
}

export interface BusinessPendingApproval {
  step_id: string;
  title: string;
  summary: string;
  hint: string;
  created_at: string;
}

export interface BusinessApprovalRecord {
  step_id: string;
  title: string;
  approved: boolean;
  note: string;
  by: string;
  at: string;
}

export interface BusinessRun {
  run_id: string;
  trigger: string;
  trigger_label?: string;
  started_at: string;
  finished_at?: string;
  state: string;
  reason_code?: string;
  steps_done?: number;
  steps_total?: number;
}

export interface BusinessRetryState {
  attempt?: number;
  max?: number;
  next_retry_at?: string;
  delay_s?: number;
  reason_code?: string;
}

export interface BusinessTaskSummary {
  id: string;
  title: string;
  template_id: string;
  template_name: string;
  description: string;
  status: BusinessTaskStatus;
  project_id: string;
  steps_total: number;
  steps_done: number;
  current_step_id: string;
  pending_approval: BusinessPendingApproval | null;
  reason_code: string;
  last_error: string;
  artifact_count: number;
  notify_targets: string[];
  notify_on: BusinessNotifyOn[];
  trigger: BusinessTrigger;
  trigger_text?: string;
  retry_max?: number;
  retry_backoff_s?: number;
  retry_state?: BusinessRetryState;
  created_at: string;
  updated_at: string;
  started_at: string;
  finished_at: string;
  last_run_id: string;
  run_count: number;
  knowledge_id: string;
}

export interface BusinessTask extends BusinessTaskSummary {
  inputs: Record<string, unknown>;
  acceptance: string;
  steps: BusinessStep[];
  artifacts: BusinessArtifact[];
  approvals: BusinessApprovalRecord[];
  notify_files: boolean;
  runs: BusinessRun[];
  created_by: string;
}

export interface BusinessTemplateInput {
  key: string;
  label: string;
  type: "text" | "textarea" | "date";
  required?: boolean;
  placeholder?: string;
}

export interface BusinessTemplateStep {
  id: string;
  title: string;
  prompt: string;
  depends_on: string[];
  acceptance: string;
  requires_approval: boolean;
  allowed_tools: string[];
}

export interface BusinessTemplate {
  id: string;
  name: string;
  summary: string;
  description: string;
  builtin?: boolean;
  steps_count: number;
  approval_steps: number;
  inputs: BusinessTemplateInput[];
  steps: BusinessTemplateStep[];
  created_at?: string;
  updated_at?: string;
}

export interface BusinessTaskDraft {
  id?: string;
  title?: string;
  template_id?: string;
  description?: string;
  project_id?: string;
  inputs?: Record<string, unknown>;
  acceptance?: string;
  notify_targets?: string[];
  notify_on?: BusinessNotifyOn[];
  notify_files?: boolean;
  trigger?: BusinessTrigger;
  retry_max?: number;
  retry_backoff_s?: number;
}

export interface BusinessStateMsg extends BaseMsg {
  type: "business.state";
  enabled: boolean;
  tasks: BusinessTaskSummary[];
  templates: BusinessTemplate[];
  notify_targets?: ScheduleNotifyTarget[];
  session_id: string;
}

export interface BusinessTaskMsg extends BaseMsg {
  type: "business.task";
  task: BusinessTask | null;
  error?: string;
}

export interface BusinessAckMsg extends BaseMsg {
  type: "business.ack";
  command: string;
  ok: boolean;
  message: string;
  task_id?: string;
  template_id?: string;
  trigger_text?: string;
  next_fire_at?: string;
  trigger_kind?: string;
}

export interface BusinessLogMsg extends BaseMsg {
  type: "business.log";
  task_id: string;
  step_id: string;
  log: BusinessStepLog;
}

