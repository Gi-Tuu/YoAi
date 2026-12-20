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

export interface HistoryEntry {
  role: string;
  text: string;
  at?: string;
  idx?: number;                 // 原始 Core 历史序号（撤回/编辑定位用）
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

/** 会话全景（旧端主窗口侧栏数据源的等价物）。 */
export interface SnapshotMsg extends BaseMsg {
  type: "snapshot";
  sessions: SessionInfo[];
  current_id: string;
  history: HistoryEntry[];
  model: string;
  model_id?: string;
  model_options?: { id: string; label: string }[];
  context_usage?: { used: number; limit: number };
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

export interface ChatFileInfo {
  id: string;
  name: string;
  size: number;
  path: string;
}

export type ChatTaskStatus =
  | "queued" | "running" | "waiting" | "done" | "failed" | "cancelled" | "timeout";

export interface ChatTaskInfo {
  id: string;
  title: string;
  status: ChatTaskStatus;
  deadline?: string;
  created_at?: string;
  updated_at?: string;
  files?: ChatFileInfo[];
  artifacts?: ChatFileInfo[];
  warnings?: string[];
  letter_id?: string;
  error?: string;
  result?: string;
  retry_of?: string;
}

export interface ChatEntry {
  id?: string;
  sender: string;
  name: string;
  content: string;
  own: boolean;
  at?: string;
  kind?: string;
  task?: ChatTaskInfo;
  files?: ChatFileInfo[];
}

export interface ConversationInfo {
  id: string;
  name: string;
  kind: "peer" | "group";
  members: number;
  external?: boolean;
  member_ids?: string[];
}

export interface ExternalAgentMcpConfig {
  command?: string;
  args?: string[];
  env?: Record<string, string>;
}

export interface ExternalAgentConfig {
  command?: string[];
  cwd?: string;
  json_output?: boolean;
  base_url?: string;
  model?: string;
  system_prompt?: string;
  max_tokens?: number;
  api_key_set?: boolean;
  bridge_type?: string;
  mcp?: { mcpServers?: Record<string, ExternalAgentMcpConfig> };
}

export interface ExternalAgentInfo {
  id: string;
  name: string;
  kind: "builtin" | "custom";
  level: string;
  enabled: boolean;
  available: boolean;
  hidden?: boolean;
  capabilities?: string[];
  timeout_s?: number;
  custom_kind?: string;
  config?: ExternalAgentConfig;
}

export interface ChatAgentOpenAI {
  base_url: string;
  api_key: string;
  model: string;
  system_prompt: string;
  max_tokens: number;
}

export interface ChatAgentCli {
  command: string[];
  cwd: string;
  json_output: boolean;
}

export interface ChatAgentBridge {
  type: "mcp_mailbox";
}

export interface ChatAgentPayload {
  id?: string;
  name: string;
  kind: "cli" | "openai" | "bridge";
  timeout_s?: number;
  enabled?: boolean;
  cli?: ChatAgentCli;
  openai?: ChatAgentOpenAI;
  bridge?: ChatAgentBridge;
}

export interface ChatStateMsg extends BaseMsg {
  type: "chat.state";
  conversations: ConversationInfo[];
  external: ExternalAgentInfo[];
  hidden_builtin?: number;
  opened_target?: string;
  history_target?: string;
  history?: ChatEntry[];
}

export interface ChatAckMsg extends BaseMsg {
  type: "chat.ack";
  command: string;
  ok: boolean;
  message: string;
  target?: string;
}

export interface ChatMsgMsg extends BaseMsg {
  type: "chat.msg";
  target: string;
  sender: string;
  name: string;
  content: string;
  own: boolean;
  at?: string;
  id?: string;
  kind?: string;
  task?: ChatTaskInfo;
  files?: ChatFileInfo[];
}

export interface ChatMsgUpdatedMsg extends BaseMsg {
  type: "chat.msg.updated";
  target: string;
  id: string;
  task: ChatTaskInfo;
  at?: string;
}

export interface ChatTaskFilePayload {
  name: string;
  payload: string; // base64（不含 data: 前缀）
}

export interface ChatTaskCreatePayload {
  target: string;
  title: string;
  text: string;
  deadline?: string;
  files?: ChatTaskFilePayload[];
}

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
  stage: "startup" | "runtime" | "protocol" | "file" | "browser" | "message" | "share" | "mcp" | "skill" | "model" | "knowledge";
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

export interface SkillMarketStateMsg extends BaseMsg {
  type: "skill.market.state";
  status: {
    catalog: string;
    sources: string[];
    packages_dir: string;
    transparency?: { path: string; entries: number; valid: boolean };
    items: Array<{ name: string; version: string; description: string; source: string;
      source_type?: string; installed?: boolean; lock_exists?: boolean;
      requirements_exists?: boolean; package_sha256?: string; ct_url?: string;
      ct_receipt_hash?: string; rsi_node_id?: string }>;
  };
}

export interface SkillStateMsg extends BaseMsg {
  type: "skill.state";
  status: {
    config: string;
    skills: Array<{ name: string; description: string; prompt: string; tools: string[];
      enforce_tools: boolean; scripts: Array<{ name: string; path: string; description: string; timeout: number }>;
      resources: string[] }>;
    dependencies: Record<string, { requirements: string; requirements_exists: boolean;
      lock: string; lock_exists: boolean; venv: string; venv_exists: boolean; inline: string[] }>;
    tools: string[];
  };
}

export interface SkillConfigMsg extends BaseMsg {
  type: "skill.config";
  text: string;
}

export interface SkillAckMsg extends BaseMsg {
  type: "skill.ack";
  message: string;
}

export interface SkillCtResultMsg extends BaseMsg {
  type: "skill.ct.result";
  result: {
    ok: boolean; reason: string; action?: "verify" | "anchor"; name?: string;
    sha256?: string; ct_url?: string; receipt_hash?: string;
    receipt?: Record<string, unknown>;
  };
}

export interface McpStateMsg extends BaseMsg {
  type: "mcp.state";
  status: {
    config: string;
    servers: Record<string, { running: boolean; server_info: Record<string, unknown>; stderr_tail: string[] }>;
    tools: string[];
  };
}

export interface McpConfigMsg extends BaseMsg {
  type: "mcp.config";
  text: string;
}

export interface McpAckMsg extends BaseMsg {
  type: "mcp.ack";
  message: string;
}

// ---- 消息通道（Telegram 收发 + 群机器人推送）----
export interface ChannelPlatformPub {
  enabled: boolean;
  configured: boolean;
  interactive: boolean;
  label: string;
  bot_token_set?: boolean;
  webhook_url_set?: boolean;
  secret_set?: boolean;
  allowed_users?: string[];
  notify_chat_id?: string;
}

export interface ChannelBinding {
  key: string;
  platform: string;
  chat_id: string;
  session_id: string;
  title: string;
  user_name: string;
  created_at: string;
}

export interface ChannelConfigView {
  v: number;
  enabled: boolean;
  notify: { done: boolean; failed: boolean; approval: boolean };
  platforms: Record<string, ChannelPlatformPub>;
  bindings: ChannelBinding[];
}

export interface ChannelPlatformStatus {
  platform: string;
  label: string;
  interactive: boolean;
  enabled: boolean;
  configured: boolean;
  running: boolean;
  ok: boolean;
  error: string;
  detail: string;
  username: string;
  bound_chats: number;
}

export interface ChannelStateMsg extends BaseMsg {
  type: "channel.state";
  enabled: boolean;
  started: boolean;
  notify: { done: boolean; failed: boolean; approval: boolean };
  platforms: Record<string, ChannelPlatformStatus>;
  bindings: ChannelBinding[];
  running_chats: number;
  pending_approvals: number;
}

export interface ChannelConfigMsg extends BaseMsg {
  type: "channel.config";
  config: ChannelConfigView;
}

export interface ChannelAckMsg extends BaseMsg {
  type: "channel.ack";
  command: string;
  ok: boolean;
  message: string;
}

export type ChannelConfigPatch = {
  enabled?: boolean;
  notify?: Partial<{ done: boolean; failed: boolean; approval: boolean }>;
  platforms?: Record<string, Record<string, unknown>>;
};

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
  state?: {moves?: Record<string,string>};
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
  | "notify_targets" | "notify_on" | "notify_files">>;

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

// ---- 项目记忆 / 个人知识库 ----
export type KnowledgeKind = "note" | "fact" | "decision" | "convention" | "goal" | "file" | "insight";

export interface FactPreview {key:string; value:string; stamp:string}
export interface KnowledgeVersion {
  fact_restore?:Record<string,string>;
  id:string;reason:string;at:string;ids:string[];items:KnowledgeEntry[];
}
export interface KnowledgeEntry {
  fact_keys?:string[];
  stamp?:string; paused?:boolean; origins?:string[]; distinct?:string[];
  id: string;
  title: string;
  content: string;
  kind: KnowledgeKind;
  tags: string[];
  scope: string;          // "global" 或个人知识库；否则为项目 id
  source: string;
  importance: number;     // 1..5
  pinned: boolean;
  created_at: string;
  updated_at: string;
}

export interface KnowledgeEdge {
  id: string;
  source: string;
  target: string;
  relation: string;
  weight: number;
  created_at?: string;
}

export interface KnowledgeGraphNode {
  linked?:boolean; uses?:number;
  id: string;
  label: string;
  kind: "entry" | "tag";
  entry_kind: KnowledgeKind | "tag";
  scope: string;
  tags: string[];
  importance: number;
  pinned: boolean;
  degree: number;
  size: number;
}

export interface KnowledgeGraphEdge {
  id: string;
  source: string;
  target: string;
  relation: string;
  weight: number;
}

export interface KnowledgeGraph {
  nodes: KnowledgeGraphNode[];
  edges: KnowledgeGraphEdge[];
  truncated?: boolean;
}

export interface KnowledgeCandidate {
  id: string;
  title: string;
  content: string;
  kind: KnowledgeKind;
  tags: string[];
  scope: string;
  source: string;
  reason: string;
  confidence: number;
  created_at: string;
}

export interface KnowledgeStateMsg extends BaseMsg {
  personal?:FactPreview[];
  type: "knowledge.state";
  scope: string;
  projects: { id: string; name: string }[];
  entries: KnowledgeEntry[];
  versions?:KnowledgeVersion[];
  edges: KnowledgeEdge[];
  candidates?: KnowledgeCandidate[];
  graph: KnowledgeGraph;
  stats: { entries: number; shown: number; edges: number; tags: number; candidates?: number };
  imported?: number;
  error?: string;
}

export interface KnowledgeChangedMsg extends BaseMsg {
  type: "knowledge.changed";
  entry_ids?: string[];
  session_id?: string;
  run_id?: string;
  scope?: string;
  saved?: string[];
  pending?: string[];
  message?: string;
}

export interface KnowledgeAckMsg extends BaseMsg {
  type: "knowledge.ack";
  ok: boolean;
  command: string;
  id?: string;
  edge_id?: string;
  imported?: number;
  skipped?: number;
  accepted?: number;
  created?: boolean | number;
  merged?: number;
  message?: string;
}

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

/** 右侧工具面板：系统浏览器兜底已触发。 */
export interface BrowserOpenedMsg extends BaseMsg {
  type: "browser.opened";
  url: string;
}

export interface FileEntry {
  name: string;
  path: string;       // 相对根目录
  is_dir: boolean;
}

export interface FileTreeMsg extends BaseMsg {
  type: "file.tree";
  root: string;
  label: string;
  path: string;
  entries: FileEntry[];
}

export interface FileContentMsg extends BaseMsg {
  type: "file.content";
  root: string;
  path: string;
  content: string;
  size: number;
  truncated: boolean;
}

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

export interface SearchProviderInfo {
  id: string;
  label: string;
  configured: boolean;
  priority?: number;
  note?: string;
}

export interface SearchConfigInfo {
  tavily_enabled: boolean;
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
  providers?: SearchProviderInfo[];
}

export type SearchConfigPatch = Partial<Pick<SearchConfigInfo,
  "tavily_enabled" | "tavily_api_key" | "searxng_url" | "serper_api_key" |
  "brave_api_key" | "exa_api_key" | "jina_mode" | "jina_api_key" | "language">>;

export interface SearchTestResult {
  ok: boolean;
  query: string;
  queries_tried: string[];
  count: number;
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

export type RuntimeMsg =
  | SearchResults
  | ReadyMsg | StatusMsg | EventMsg | FinalMsg | EvidenceRecordedMsg | ApprovalRequestMsg | ErrorMsg
  | SnapshotMsg | ChatStateMsg | ChatMsgMsg | ChatMsgUpdatedMsg | ChatAckMsg | ArchiveStateMsg | PermissionStateMsg
  | (BaseMsg & {type:"goal.proposals";ticket:string;options?:RouteChoice[];error?:string})
  | (BaseMsg & {type:"goal.saved";ticket:string;id?:string;error?:string})
  | (BaseMsg & { type:"project.file";project_id:string;ticket:string;result:FileTreeMsg|FileContentMsg|ErrorMsg })
  | FileChangedMsg | BrowserOpenedMsg | FileTreeMsg | FileContentMsg
  | AttachmentReadyMsg | MessageUpdatedMsg | ShareExportedMsg | FeedbackRecordedMsg
  | BoundaryStateMsg | RsiTriggeredMsg | RsiValidatedMsg | RsiPromotedMsg
  | UsageStateMsg
  | TrialStateMsg | TrialReportMsg | ApprovalRecordedMsg | RsiRolledBackMsg
  | McpStateMsg | McpConfigMsg | McpAckMsg | ModelConfigMsg | ModelConfigAckMsg | ModelFingerprintEventMsg
  | SearchConfigMsg | SearchConfigAckMsg
  | ChannelStateMsg | ChannelConfigMsg | ChannelAckMsg
  | SkillStateMsg | SkillConfigMsg
  | SkillAckMsg | SkillCtResultMsg | SkillMarketStateMsg
  | RsiMetaStateMsg | RsiMetaAckMsg
  | ScheduleStateMsg | ScheduleAckMsg | ScheduleRunEventMsg | ScheduleJobDisabledMsg | ScheduleRunsMsg
  | BusinessStateMsg | BusinessTaskMsg | BusinessAckMsg | BusinessLogMsg
  | KnowledgeStateMsg | KnowledgeAckMsg | KnowledgeChangedMsg
  | TaskInterruptedMsg
  | TaskCheckpointsMsg;

// ---- 命令（前端 → Python）----
export type Command =
  | {v:1;type:"search.local";query:string;ticket:string;scope:string}
  | { v: 1; type: "hello"; client: string; protocol: number }
  | { v: 1; type: "task.start"; task_id: string; run_id: string; input: string }
  | { v: 1; type: "task.cancel"; task_id: string; run_id: string }
  | { v: 1; type: "session.state" }
  | { v: 1; type: "session.create"; name: string }
  | { v: 1; type: "model.select"; model_id: string }
  | { v: 1; type: "session.switch"; session_id: string }
  | { v: 1; type: "session.rename"; session_id: string; name: string }
  | {v:1;type:"goal.propose";ticket:string;id:string;updated_at?:string;prompt:string;drafts:RouteChoice[]}
  | {v:1;type:"goal.save";ticket:string;plan:GoalInfo}
  | { v: 1; type: "session.set_mode"; mode: AgentMode }
  | { v: 1; type: "session.delete"; session_id: string }
  | { v: 1; type: "chat.state" }
  | { v: 1; type: "chat.history"; target: string }
  | { v: 1; type: "chat.send"; target: string; text: string }
  | ({ v: 1; type: "chat.task.create" } & ChatTaskCreatePayload)
  | { v: 1; type: "chat.task.cancel"; target: string; task_id: string }
  | { v: 1; type: "chat.task.retry"; target: string; task_id: string }
  | { v: 1; type: "chat.file.open"; path: string }
  | { v: 1; type: "chat.new_group"; name: string; members?: string[] }
  | { v: 1; type: "chat.add_member"; target: string; peer_id: string }
  | { v: 1; type: "chat.add_external"; target: string; name?: string; id?: string }
  | { v: 1; type: "chat.open_external"; id: string }
  | { v: 1; type: "chat.group_remove"; target: string; peer_id: string }
  | { v: 1; type: "chat.rename"; target: string; name: string }
  | { v: 1; type: "chat.delete"; target: string }
  | { v: 1; type: "chat.clear_history"; target: string }
  | ({ v: 1; type: "chat.agent_save" } & ChatAgentPayload)
  | { v: 1; type: "chat.agent_delete"; id: string }
  | { v: 1; type: "chat.agent_test"; id: string }
  | { v: 1; type: "chat.agent_toggle"; id: string; enabled: boolean }
  | { v: 1; type: "chat.agent_rename"; id: string; name: string }
  | { v: 1; type: "chat.builtins_restore" }
  | { v: 1; type: "archive.get" }
  | { v: 1; type: "permission.get" }
  | { v: 1; type: "permission.set"; level: PermissionLevel }
  | { v: 1; type: "permission.set_default"; level: PermissionLevel }
  | { v: 1; type: "project.create"; name: string; path: string; session_name?: string }
  | { v: 1; type: "project.list" }
  | { v: 1; type: "project.delete"; project_id: string }
  | { v: 1; type: "session.move"; session_id:string; project_id:string }
  | { v: 1; type: "session.new_in_project"; project_id: string; name?: string }
  | { v: 1; type: "browser.open"; url: string }
  | { v: 1; type: "file.revert"; session_id: string; change_id: string }
  | { v:1; type:"fs.list"|"fs.read"; project_id:string; ticket:string; path:string }
  | { v: 1; type: "fs.list"; path: string }
  | { v: 1; type: "fs.read"; path: string }
  | { v: 1; type: "attachment.prepare"; name:string; payload:string; ticket:string }
  | { v: 1; type: "attachment.prepare"; path: string; ticket?:string }
  | { v: 1; type: "attachment.remove"; id: string }
  | { v: 1; type: "message.retract"; index: number }
  | { v: 1; type: "message.edit"; index: number; input: string; task_id: string; run_id: string }
  | { v: 1; type: "task.regenerate"; index: number; input: string; task_id: string; run_id: string }
  | { v: 1; type: "share.export"; path: string; content: string; count: number }
  | { v: 1; type: "feedback.record"; kind: string; task: string; run_id: string; note?: string }
  | { v: 1; type: "boundary.get" }
  | { v: 1; type: "usage.get" }
  | { v: 1; type: "usage.set_budget"; daily_token_limit: number }
  | { v: 1; type: "rsi.trigger"; tags?: string[] }
  | { v: 1; type: "rsi.validate"; node_id: string }
  | { v: 1; type: "rsi.trial_start"; node_id: string; scope: string; max_n?: number }
  | { v: 1; type: "rsi.trial_stop"; trial_id: string; reason?: string }
  | { v: 1; type: "rsi.trial_report"; trial_id: string }
  | { v: 1; type: "rsi.promote_active"; trial_id: string; approved_by: string; reason?: string }
  | { v: 1; type: "rsi.reject"; trial_id: string; reason?: string }
  | { v: 1; type: "rsi.rollback"; node_id: string }
  | { v: 1; type: "rsi.meta_status" }
  | { v: 1; type: "rsi.meta_propose" }
  | { v: 1; type: "rsi.meta_approve"; version: number; approved_by: string }
  | { v: 1; type: "channel.state" }
  | { v: 1; type: "search.config_get" }
  | { v: 1; type: "search.config_set"; patch: SearchConfigPatch }
  | { v: 1; type: "search.config_test"; patch: SearchConfigPatch; query?: string }
  | { v: 1; type: "channel.config_get" }
  | { v: 1; type: "channel.config_set"; patch: ChannelConfigPatch }
  | { v: 1; type: "channel.test"; platform: string }
  | { v: 1; type: "channel.reload" }
  | { v: 1; type: "mcp.status" }
  | { v: 1; type: "mcp.config_get" }
  | { v: 1; type: "mcp.config_set"; text: string }
  | { v: 1; type: "mcp.reload" }
  | { v: 1; type: "skill.status" }
  | { v: 1; type: "skill.config_get" }
  | { v: 1; type: "skill.config_set"; text: string }
  | { v: 1; type: "skill.reload" }
  | { v: 1; type: "skill.requirements_generate"; name: string }
  | { v: 1; type: "skill.lock_generate"; name: string }
  | { v: 1; type: "skill.market_list" }
  | { v: 1; type: "skill.market_add_remote"; url: string }
  | { v: 1; type: "skill.market_refresh_remote" }
  | { v: 1; type: "skill.market_add"; source: string }
  | { v: 1; type: "skill.market_install"; name: string }
  | { v: 1; type: "skill.market_publish"; name: string }
  | { v: 1; type: "skill.market_remove"; name: string }
  | { v: 1; type: "skill.ct_verify"; name: string }
  | { v: 1; type: "skill.ct_anchor"; name: string }
  | { v: 1; type: "task.interrupted_list" }
  | { v: 1; type: "task.interrupted_dismiss"; run_id: string }
  | { v: 1; type: "task.checkpoints_list" }
  | { v: 1; type: "task.checkpoints_dismiss"; checkpoint_id: string }
  | { v: 1; type: "task.checkpoints_resume"; checkpoint_id: string; task_id: string; run_id: string }
  | { v: 1; type: "schedule.list" }
  | { v: 1; type: "schedule.move_once"; job_id: string; source: string; target: string }
  | { v: 1; type: "schedule.save"; job: ScheduleJobDraft }
  | { v: 1; type: "schedule.delete"; job_id: string }
  | { v: 1; type: "schedule.toggle"; job_id: string; enabled: boolean }
  | { v: 1; type: "schedule.run_now"; job_id: string }
  | { v: 1; type: "schedule.cancel"; job_id: string }
  | { v: 1; type: "schedule.runs"; job_id?: string; limit?: number }
  | { v: 1; type: "business.list" }
  | { v: 1; type: "business.get"; task_id: string }
  | { v: 1; type: "business.save"; task: BusinessTaskDraft }
  | { v: 1; type: "business.delete"; task_id: string }
  | { v: 1; type: "business.run"; task_id: string; resume?: boolean }
  | { v: 1; type: "business.retry"; task_id: string }
  | { v: 1; type: "business.cancel"; task_id: string }
  | { v: 1; type: "business.approve"; task_id: string; step_id?: string; approved: boolean; note?: string }
  | { v: 1; type: "business.push"; task_id: string; targets?: string[] }
  | { v: 1; type: "business.open_artifact"; task_id: string; path: string }
  | { v: 1; type: "business.trigger_toggle"; task_id: string; enabled: boolean }
  | { v: 1; type: "business.trigger_preview"; trigger: BusinessTrigger }
  | { v: 1; type: "business.trigger_test"; task_id: string }
  | { v: 1; type: "business.template_save"; template: Partial<BusinessTemplate> }
  | { v: 1; type: "business.template_delete"; template_id: string }
  | {v:1;type:"knowledge.revise";scope:string;ids:string[];stamps:Record<string,string>;action:string;
      facts?:Record<string,string>;reason?:string;version?:string;content?:string;title?:string;conditions?:Record<string,string>}
  | { v: 1; type: "knowledge.state"; scope?: string }
  | { v: 1; type: "knowledge.add"; title: string; content: string; kind?: string; tags?: string;
      scope?: string; importance?: number; pinned?: boolean; links?: string[] }
  | { v: 1; type: "knowledge.update"; id: string; title?: string; content?: string; kind?: string;
      tags?: string; importance?: number; pinned?: boolean; scope?: string }
  | { v: 1; type: "knowledge.delete"; id: string; scope?: string }
  | { v: 1; type: "knowledge.link"; source: string; target: string; relation?: string; scope?: string }
  | { v: 1; type: "knowledge.unlink"; edge_id?: string; source?: string; target?: string; scope?: string }
  | { v: 1; type: "knowledge.import"; text: string; scope?: string; tags?: string; kind?: string }
  | { v: 1; type: "knowledge.inbox_accept"; id: string; scope?: string }
  | { v: 1; type: "knowledge.inbox_dismiss"; id: string; scope?: string }
  | { v: 1; type: "knowledge.inbox_accept_all"; scope?: string }
  | { v: 1; type: "knowledge.backfill_facts"; scope?: string }
  | { v: 1; type: "model.config_get" }
  | { v: 1; type: "model.config_set"; backend: string; base_url: string; api_key: string;
      model: string; headers: Record<string, string>; context_window?: number | string;
      provider_id?: string; provider_name?: string }
  | { v: 1; type: "model.config_test"; backend: string; base_url: string; api_key: string;
      model: string; headers: Record<string, string>; context_window?: number | string;
      provider_id?: string }
  | { v: 1; type: "model.provider_switch"; provider_id: string }
  | { v: 1; type: "model.provider_delete"; provider_id: string }
  | { v: 1; type: "model.routing_set"; roles: Record<string, string>; fallback_ids: string[] }
  | { v: 1; type: "model.drill_failover"; role?: string }
  | { v: 1; type: "model.fingerprint_run"; backend: string; base_url: string; api_key: string;
      model: string; headers: Record<string, string>; context_window?: number | string;
      provider_id?: string; provider_name?: string; samples?: number }
  | { v: 1; type: "model.fingerprint_baseline"; key: string; snapshot_id: string }
  | { v: 1; type: "model.fingerprint_schedule_set"; enabled: boolean;
      interval_minutes: number; samples?: number }
  | { v: 1; type: "config.get" }
  | { v: 1; type: "config.set"; patch: Record<string, unknown> }
  | { v: 1; type: "approval.reply"; request_seq:number; task_id: string; run_id: string; allow: boolean }
  | { v: 1; type: "clarify.reply"; task_id: string; run_id: string; answer: string }
  | { v: 1; type: "shutdown" };
