/** 能力边界画像与试用/审批记录。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { BaseMsg } from "./core";

export interface BoundaryRow {
  tag: string;
  total: number;
  success: number;
  success_rate: number;
  success_ci: number[];
  rework: number;
  rework_rate: number;
  avg_tokens: number;
  positive: number;
  baseline_gap: number;
  status: "insufficient" | "weak" | "watch" | "healthy";
  sample_enough: boolean;
  /** 可判定样本数（成功率分母）；旧 runtime 不带此字段 */
  decided?: number;
  /** 无法判定（纯聊天等），不算成功也不算失败 */
  undecided?: number;
  /** 早于该标签证据基线（修复前）而不计入的样本 */
  excluded?: number;
}

/** RSI R6.1 节点能力画像：某节点在某能力标签上的后验 Beta(alpha, beta) */
export interface TagProfile {
  tag: string;
  wins: number;
  losses: number;
  decided: number;
  undecided: number;
  excluded: number;
  alpha: number;
  beta: number;
  posterior_mean: number;
  interval: number[];
  positive: number;
  negative: number;
  median_tokens: number;
}

export interface NodeProfile {
  node_id: string;
  name: string;
  lifecycle: string;
  parent_id: string | null;
  declared_tags: string[];
  samples: number;
  tags: TagProfile[];
}

export interface TrialRecordMsgData {
  id: string; node_id: string; parent_id: string; primary_tag: string;
  scope: string; max_n: number; status: string; created_at: string;
  expires_at: string; decision: string; decided_by: string;
}

export interface TrialReportMsgData {
  trial_id: string; node_id: string; parent_id: string; passed: boolean;
  reason: string; child_samples: number; parent_samples: number;
  child_rate: number; parent_rate: number; child_ci: number[]; parent_ci: number[];
  child_rework: number; parent_rework: number; child_tokens: number;
  parent_tokens: number; verified_failures: number;
}

export interface TrialStateMsg extends BaseMsg {
  type: "trial.state";
  trial: TrialRecordMsgData;
}

export interface TrialReportMsg extends BaseMsg {
  type: "trial.report";
  report: TrialReportMsgData;
}

export interface ApprovalRecordedMsg extends BaseMsg {
  type: "approval.recorded";
  decision: {
    node_id: string; from_state: string; to_state: string;
    changed: boolean; reason: string; verdict: string;
  };
}

