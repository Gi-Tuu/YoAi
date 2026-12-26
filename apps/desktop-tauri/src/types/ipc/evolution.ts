/** 进化档案、权限、运行事件与通用回执消息。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { AttachmentInfo, BaseMsg, TaskState } from "./core";

export interface ArchiveEvidence {
  id: string;
  kind: string;
  task_fingerprint: string;
  outcome: string;
  detail: string;
  created_at: string;
}

export interface EvolutionReportSummary {
  id: string;
  evidence_id: string;
  triggered: boolean;
  cause: string;
  new_node_id: string | null;
  reason: string;
  created_at: string;
  kind?: string;
  verdict?: string;
  benchmark?: EvolutionBenchmark;
  promotion?: { promoted: boolean; reason: string; report?: EvolutionBenchmark | null } | null;
}

export interface EvolutionBenchmark {
  verdict: string; note: string; total_samples: number;
  boundaries: Array<{ capability_tag: string; node_rate: number; parent_rate: number;
    node_ci: number[]; parent_ci: number[]; sample_enough: boolean;
    node_total?:number; parent_total?:number }>;
}

export interface ArchiveNode {
  traits?: {method?:string;tool_preference?:string;verify?:string;memory_policy?:string;budget?:Record<string,number>|null};
  id: string;
  name: string;
  lifecycle: string;
  version: number;
  parent_id: string;
  depth: number;
  capability_tags: string[];
  tools: string[];
  strategy_bias: string;
  model_tier: string;
  diff: string;
  evidence_count: number;
  evidence?: ArchiveEvidence[];
  reports?: EvolutionReportSummary[];
  created_at: string;
  prompt_suffix: string;
}

export interface ArchiveStateMsg extends BaseMsg {
  type: "archive.state";
  nodes: ArchiveNode[];
}

export type PermissionLevel = "full" | "smart" | "manual" | "readonly";

export interface PermissionStateMsg extends BaseMsg {
  type: "permission.state";
  level: PermissionLevel;
  description: string;
  /** 新会话默认档位（v1 追加） */
  default_level?: PermissionLevel;
  /** 当前会话「放开写入」开关：开启后 file_* 可直接读写宿主机盘符绝对路径 */
  host_write?: boolean;
}

export interface StatusMsg extends BaseMsg {
  type: "status";
  task_id: string;
  run_id: string;
  seq: number;
  state: TaskState;
  detail: string;
}

/** Core EventType 全表 + YoAi 自定义 thinking/delta。 */
export type EventName =
  | "strategy_selected" | "plan_created" | "model_message" | "tool_call"
  | "tool_result" | "permission_asked" | "permission_denied"
  | "clarify_requested" | "capability_missing" | "tool_discovered"
  | "tool_composed" | "code_tool_created" | "code_tool_retired"
  | "context_compacted" | "memories_recalled" | "host_state"
  | "plan_revised" | "tier_changed" | "budget_exceeded" | "error" | "done"
  | "approval_resolved" | "thinking" | "delta" | "model_failover";

export interface EventMsg extends BaseMsg {
  type: "event";
  task_id: string;
  run_id: string;
  seq: number;
  event: EventName;
  data: Record<string, unknown>;
}

export interface FinalMsg extends BaseMsg {
  type: "final";
  task_id: string;
  run_id: string;
  seq: number;
  text: string;
}

/** 证据落盘确认（v1 追加）：`final` 之后、证据写完 runtime 才推。 */
export interface EvidenceRecordedMsg extends BaseMsg {
  type: "evidence.recorded";
  task_id: string;
  run_id: string;
  seq: number;
  evidence_id: string;
  recorded: boolean;
  error: string;
}

export interface ApprovalRequestMsg extends BaseMsg {
  type: "approval.request";
  task_id: string;
  run_id: string;
  seq: number;
  tool: string;
  question: string;
  detail: string;
}

export interface ErrorMsg extends BaseMsg {
  ticket?:string;
  type: "error";
  stage: "startup" | "runtime" | "protocol" | "file" | "browser" | "message" | "share" | "mcp" | "skill" | "model" | "knowledge" | "sidechat";
  message: string;
}

export interface AttachmentReadyMsg extends BaseMsg {
  ticket?:string;
  type: "attachment.ready";
  attachment: AttachmentInfo;
}

export interface MessageUpdatedMsg extends BaseMsg {
  type: "message.updated";
  kind: "retract" | "edit" | "regenerate";
  index: number;
  detail: string;
}

export interface ShareExportedMsg extends BaseMsg {
  type: "share.exported";
  path: string;
  count: number;
}

