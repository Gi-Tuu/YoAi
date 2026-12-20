/** 通讯页聊天、外部智能体与任务消息。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { BaseMsg } from "./core";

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

