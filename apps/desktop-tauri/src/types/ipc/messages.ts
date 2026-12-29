/** RuntimeMsg 联合类型与前端命令联合类型。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { ApprovalRecordedMsg, TrialReportMsg, TrialStateMsg } from "./boundary";
import type { BusinessAckMsg, BusinessLogMsg, BusinessStateMsg, BusinessTaskDraft, BusinessTaskMsg, BusinessTemplate, BusinessTrigger } from "./business";
import type { ChannelAckMsg, ChannelConfigMsg, ChannelConfigPatch, ChannelStateMsg } from "./channels";
import type { ChatAckMsg, ChatAgentPayload, ChatMsgMsg, ChatMsgUpdatedMsg, ChatStateMsg, ChatTaskCreatePayload } from "./chat";
import type { AgentMode, BaseMsg, FileChangedMsg, GoalInfo, ReadyMsg, RouteChoice } from "./core";
import type { ApprovalRequestMsg, ArchiveStateMsg, AttachmentReadyMsg, ErrorMsg, EventMsg, EvidenceRecordedMsg, FinalMsg, MessageUpdatedMsg, PermissionLevel, PermissionStateMsg, ShareExportedMsg, StatusMsg } from "./evolution";
import type { BrowserOpenedMsg, FileContentMsg, FilePreviewDataMsg, FileTreeMsg } from "./files";
import type { BoundaryStateMsg, FeedbackRecordedMsg, RsiMetaAckMsg, RsiMetaStateMsg, RsiPromotedMsg, RsiRolledBackMsg, RsiTriggeredMsg, RsiValidatedMsg, TaskCheckpointsMsg, TaskInterruptedMsg } from "./interrupted";
import type { InteropAckMsg, InteropStateMsg } from "./interop";
import type { KnowledgeAckMsg, KnowledgeChangedMsg, KnowledgeStateMsg } from "./knowledge";
import type { ModelConfigAckMsg, ModelConfigMsg, ModelFingerprintEventMsg } from "./model";
import type { ScheduleAckMsg, ScheduleJobDisabledMsg, ScheduleJobDraft, ScheduleRunEventMsg, ScheduleRunsMsg, ScheduleStateMsg } from "./scheduler";
import type { SearchConfigAckMsg, SearchConfigMsg, SearchConfigPatch, SearchResults } from "./search";
import type { McpAckMsg, McpConfigMsg, McpStateMsg, SkillAckMsg, SkillConfigMsg, SkillCtResultMsg, SkillMarketStateMsg, SkillStateMsg } from "./skills";
import type { SnapshotMsg } from "./snapshot";
import type { UsageStateMsg } from "./usage";

export type SideChatTurn = { id: string; q: string; a: string; state: "running" | "done" | "error"; tools?: string[]; error?: string };
export type SideChatApproval = { ticket: string; tool: string; reason?: string; detail?: string } | null;
export interface SideChatStateMsg extends BaseMsg {
  type: "sidechat.state"; open: boolean; busy: boolean; allow_write: boolean;
  source_session_id: string; source_session_name: string; context_chars: number;
  turns: SideChatTurn[]; approval: SideChatApproval;
}
export interface SideChatDeltaMsg extends BaseMsg { type: "sidechat.delta"; id: string; text: string }

export interface TaskBudgetPolicy {
  task_budget_unlimited: boolean;
  task_budget_soft_limit: number;
  task_loop_guard_enabled: boolean;
  task_loop_guard_max_repeat: number;
  task_hard_max_tokens: number;
  task_hard_max_tool_calls: number;
  task_hard_max_model_calls: number;
}

export type BudgetNoticeMsg = BaseMsg & {
  type: "budget.notice";
  task_id: string;
  run_id: string;
  used_tokens: number;
  soft_limit: number;
};

export type BudgetPolicyMsg = BaseMsg & {
  type: "budget.policy";
  policy: TaskBudgetPolicy;
};

export type ComputerFocusMode = "auto" | "strict" | "foreground";
export type ComputerVisionMode = "auto" | "fast" | "thinking";

export interface ComputerPolicy {
  computer_focus_mode: ComputerFocusMode;
  computer_vision_mode: ComputerVisionMode;
}

export type ComputerPolicyMsg = BaseMsg & {
  type: "computer.policy";
  policy: ComputerPolicy;
};

export type RuntimeMsg =
  | SearchResults
  | ReadyMsg | StatusMsg | EventMsg | FinalMsg | EvidenceRecordedMsg | ApprovalRequestMsg | ErrorMsg
  | SnapshotMsg | ChatStateMsg | ChatMsgMsg | ChatMsgUpdatedMsg | ChatAckMsg | ArchiveStateMsg | PermissionStateMsg
  | (BaseMsg & {type:"goal.proposals";ticket:string;options?:RouteChoice[];error?:string})
  | (BaseMsg & {type:"goal.saved";ticket:string;id?:string;error?:string})
  | (BaseMsg & { type:"project.file";project_id:string;ticket:string;result:FileTreeMsg|FileContentMsg|ErrorMsg })
  | FileChangedMsg | BrowserOpenedMsg | FileTreeMsg | FileContentMsg | FilePreviewDataMsg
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
  | TaskCheckpointsMsg | InteropStateMsg | InteropAckMsg
  | SideChatStateMsg | SideChatDeltaMsg
  | BudgetNoticeMsg | BudgetPolicyMsg | ComputerPolicyMsg
  | (BaseMsg & {type:"workbench.reply";ticket:string;op:string;ok:boolean;data?:unknown;error?:string})
  | (BaseMsg & {type:"connectors.reply";ticket:string;op:string;ok:boolean;data?:unknown;error?:string})
  | (BaseMsg & {type:"workbench.changed";scope:string})
  | (BaseMsg & {type:"canvas.reply";ticket:string;op:string;ok:boolean;data?:unknown;error?:string})
  | (BaseMsg & {type:"canvas.changed";board_id?:string});

// ---- 命令（前端 → Python）----
export type Command =
  | {v:1;type:"workbench.request";ticket:string;op:string;args?:Record<string, unknown>}
  | {v:1;type:"canvas.request";ticket:string;op:string;args?:Record<string, unknown>}
  | {v:1;type:"connectors.request";ticket:string;op:string;args?:Record<string, unknown>}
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
  | { v: 1; type: "file.preview_data" | "file.open_preview"; path: string; ticket: string }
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
  | { v: 1; type: "host_write.set"; enabled: boolean }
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
  | { v: 1; type: "message.edit"; index: number; input: string; task_id: string; run_id: string; branch?: boolean }
  | { v: 1; type: "task.regenerate"; index: number; input: string; task_id: string; run_id: string; branch?: boolean }
  | { v: 1; type: "session.fork"; index?: number; input?: string; task_id?: string; run_id?: string }
  | { v: 1; type: "sidechat.open" }
  | { v: 1; type: "sidechat.send"; input: string }
  | { v: 1; type: "sidechat.set_write"; allow: boolean }
  | { v: 1; type: "sidechat.approve"; ticket: string; allow: boolean }
  | { v: 1; type: "sidechat.close" }
  | { v: 1; type: "share.export"; path: string; content: string; count: number }
  | { v: 1; type: "feedback.record"; kind: string; task: string; run_id: string; note?: string }
  | { v: 1; type: "boundary.get" }
  | { v: 1; type: "usage.get" }
  | { v: 1; type: "usage.set_budget"; daily_token_limit: number }
  | { v: 1; type: "budget.policy_get" }
  | { v: 1; type: "budget.policy_set"; patch: Partial<TaskBudgetPolicy> }
  | { v: 1; type: "computer.policy_get" }
  | { v: 1; type: "computer.policy_set"; patch: Partial<ComputerPolicy> }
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
  | { v: 1; type: "interop.state" }
  | { v: 1; type: "interop.qr"; regenerate?: boolean; ws_url?: string }
  | { v: 1; type: "interop.relay_config"; ws_url: string }
  | { v: 1; type: "interop.unpair" }
  | { v: 1; type: "interop.task_accept"; task_id: string }
  | { v: 1; type: "interop.task_reject"; task_id: string; reason?: string }
  | { v: 1; type: "interop.task_send"; title: string; goal: string }
  | { v: 1; type: "interop.chat_send"; text: string }
  | { v: 1; type: "interop.task_cancel"; task_id: string }
  | { v: 1; type: "interop.mobile_push_config"; enabled: boolean }
  | { v: 1; type: "interop.test_notify" }
  | { v: 1; type: "interop.auto_accept_config"; enabled: boolean }
  | { v: 1; type: "shutdown" };
