/** 会话全景快照消息。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { AgentMode, AgentModeOption, BaseMsg, ContextBudget, FileChangeRecord, GoalInfo, HistoryEntry, ProjectInfo, SessionInfo, ThinkingRecord } from "./core";

/** 会话全景（旧端主窗口侧栏数据源的等价物）。 */
export interface SnapshotMsg extends BaseMsg {
  type: "snapshot";
  sessions: SessionInfo[];
  current_id: string;
  history: HistoryEntry[];
  model: string;
  model_id?: string;
  model_options?: { id: string; label: string }[];
  context_usage?: { used: number; limit: number; unit?: "chars" | "tokens" };
  agent_mode?: AgentMode;
  agent_modes?: AgentModeOption[];
  context_budget?: ContextBudget;
  facts: Record<string, string>;
  goals: GoalInfo[];
  write_stats: Record<string, number>;
  tools: string[];
  thinking_log: ThinkingRecord[];   // 历史 thinking（YoAi 侧持久化）
  projects?: ProjectInfo[];          // 项目列表
  artifacts?: FileChangeRecord[];     // 新建文件（产物）
  changes?: FileChangeRecord[];       // 修改文件（改动）
}

