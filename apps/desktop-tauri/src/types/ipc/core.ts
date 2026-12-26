/** 协议常量、会话/项目/文件/目标等核心数据结构。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

/** Desktop IPC 协议 v1 的 TypeScript 类型。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 一一对应。
 *  改协议必须同步改这三处。
 *  v1 扩展（会话管理/通讯/星图）：追加消息类型，旧消息不变。
 */

export const PROTOCOL_VERSION = 1;

export type TaskState = "queued" | "running" | "done" | "failed" | "cancelled";

export interface BaseMsg {
  v: number;
  type: string;
  task_id?: string;
  run_id?: string;
  seq?: number;
}

export interface ReadyMsg extends BaseMsg {
  type: "ready";
  protocol: number;
  python: string;
  tools: string[];
  sessions: SessionInfo[];
  config: Record<string, unknown>;
}

export interface SessionInfo {
  id: string;
  name: string;
  created_at?: string;
  last_active?: string;
  mode?: "chat" | "project";   // 聊天模式(沙箱) | 项目模式(可写项目文件夹)
  project_id?: string;
  agent_mode?: AgentMode;      // 普通 | Plan 只读规划 | Goal 目标驱动执行
  parent_session_id?: string;
  fork_at_index?: number;
}

export type AgentMode = "normal" | "plan" | "goal";

export interface AgentModeOption {
  id: AgentMode;
  label: string;
  desc: string;
}

export interface ContextBudget {
  model?: string;
  window_tokens?: number;
  budget_tokens?: number;
  source?: string;
  hard_tokens?: number;
  keep_recent_rounds?: number;
}

export interface ProjectInfo {
  id: string;
  name: string;
  path: string;
  created_at: string;
}

export interface DiffOp { kind: "context" | "add" | "remove"; text: string; old_line?: number; new_line?: number; }
export interface FileChangeRecord {
  id: string; at: string; path: string; action: "create" | "patch" | "patch_text" | "revert";
  added: number; removed: number; diff: DiffOp[];
  session_id: string; project_id: string; run_id: string;
  reverts?: string;  // action="revert" 时指向被撤销的记录 id
  after?: string;  // 产物(create)带全文供下载；改动(patch)省略
}

export interface FileChangedMsg extends BaseMsg {
  type: "file.changed";
  task_id: string; run_id: string; seq: number;
  change: FileChangeRecord;
}

export interface AttachmentInfo {
  id: string;
  name: string;
  size: number;
  path: string;
  content: string;
  truncated: boolean;
}

export interface HistoryRunTrace {
  state?: string;               // done | failed | cancelled | timeout
  duration_ms?: number;
  events?: Array<{ seq: number; name: string; data: Record<string, unknown>; at?: number }>;
}

export interface HistoryEntry {
  role: string;
  text: string;
  at?: string;
  idx?: number;                 // 原始 Core 历史序号（撤回/编辑定位用）
  is_error?: boolean;
  run_trace?: HistoryRunTrace;
}

export interface JourneyEvent {
  kind:"arrive"|"undo"|"finish"|"note"|"pause"|"resume";at:string;label:string;station?:string;
  note?:string;session?:string;file?:string;run?:string;stages?:string[];
}
export interface RouteChoice { name:string; steps:string[]; risk:string; estimate:string }
export interface RouteVersion {
  name:string;steps:string[];ids:string[];checked:boolean[];due:string;reason:string;at:string;
  lane?:number;fork?:number;
}
export type TeamLane={name:string;tasks:string[];required:boolean;done:boolean[]};
export type Expedition={id:string;station:string;label:string;start:number;end:number;at:string;branches:TeamLane[];outcome?:"join"|"retire";ended?:string};
export type TeamAction={action:"start";branches:Omit<TeamLane,"done">[]}|{action:"join"|"retire";id:string}|{action:"toggle";id:string;lane:number;step:number};
export type JourneyFrame={at:string;caption:string;steps:string[];ids:string[];checked:boolean[];status:string;paused:boolean;marks:number[];version:number;team?:Expedition|null;groups:number};
export interface GoalInfo {
  team?:Expedition|null;expeditions?:Expedition[];reel?:JourneyFrame[];expedition?:TeamAction;
  routes?:RouteVersion[];route_marks?:number[];
  reroute?:{name:string;steps:string[];reason:string;lane:number;due:string};
  station_ids?:string[];paused?:boolean;reminder_days?:number;journey?:JourneyEvent[];
  evidence?:{station:string;note:string;session?:string;run?:string;file?:string};
  steps?:string[];checked?:boolean[];updated_at?:string;created_at?:string;
  due?:string;project_id?:string;session_id?:string;job_id?:string;artifact?:string;
  id: string;
  title: string;
  status: string;
}

export interface ThinkingRecord {
  run_id: string;
  session_id: string;
  at: string;
  text: string;
  input?: string;
  duration_ms?: number;
}

