/** 中断轮次、断点续跑与元策略/边界/反馈消息。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { BoundaryRow, NodeProfile } from "./boundary";
import type { BaseMsg } from "./core";

// ---- 被打断的对话轮次（S5-2）----
export interface InterruptedTurn {
  run_id: string;
  task_id: string;
  session_id: string;
  session_name: string;
  input: string;
  truncated: boolean;
  started_at: string;
  interrupted_at?: string;
}

export interface TaskInterruptedMsg extends BaseMsg {
  type: "task.interrupted";
  items: InterruptedTurn[];
}

export interface CheckpointItem {
  run_id: string;
  task_id: string;
  session_id: string;
  session_name: string;
  reason: string;
  error: string;
  input_preview: string;
  input_truncated: boolean;
  tools: string[];
  created_at: string;
}

export interface TaskCheckpointsMsg extends BaseMsg {
  type: "task.checkpoints";
  items: CheckpointItem[];
}

export interface RsiRolledBackMsg extends BaseMsg {
  type: "rsi.rolled_back";
  decision: {
    node_id: string; rolled_back: boolean; reason: string; detail: Record<string, unknown>;
  };
}

export interface RsiMetaStateMsg extends BaseMsg {
  type: "rsi.meta.state";
  status: {
    active: Record<string, unknown> & { version: number };
    versions: Array<Record<string, unknown> & { version: number }>;
  };
}

export interface RsiMetaAckMsg extends BaseMsg {
  type: "rsi.meta.ack";
  message: string;
}

export interface RsiPromotedMsg extends BaseMsg {
  type: "rsi.promoted";
  decision: {
    node_id: string; from_state: string; to_state: string;
    changed: boolean; reason: string; verdict: string;
  };
}

export interface RsiValidatedMsg extends BaseMsg {
  type: "rsi.validated";
  validation: {
    node_id: string; parent_id: string; verdict: string; note: string;
    total_samples: number; child_validation: number; parent_validation: number;
    promoted: boolean;
    report: Record<string, unknown>;
  };
}

export interface RsiTriggeredMsg extends BaseMsg {
  type: "rsi.triggered";
  decisions: Array<{ tag: string; created: boolean; reason: string; node_id: string }>;
}

export interface BoundaryStateMsg extends BaseMsg {
  type: "boundary.state";
  report: {
    window_days: number;
    total: number;
    success: number;
    success_rate: number;
    rework: number;
    rework_rate: number;
    decided?: number;
    undecided?: number;
    excluded?: number;
    rows: BoundaryRow[];
    /** RSI R6.1；旧 runtime 不带 */
    profiles?: NodeProfile[];
  };
}

export interface FeedbackRecordedMsg extends BaseMsg {
  type: "feedback.recorded";
  signal: {
    id: string; evidence_id: string; run_id: string; session_id: string;
    kind: string; polarity: number; task_fingerprint: string;
    fingerprint_tags: string[]; note: string; created_at: string;
  };
}

