/** 消息通道配置与状态。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { BaseMsg } from "./core";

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
  min_done_seconds?: number;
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

