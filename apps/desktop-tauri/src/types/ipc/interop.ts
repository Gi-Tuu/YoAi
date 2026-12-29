import type { BaseMsg } from "./core";

export interface InteropOfferItem {
  task_id: string;
  title: string;
  goal: string;
  context?: string;
  ts?: number;
}

export interface InteropTaskItem {
  task_id: string;
  title: string;
  state: string;
  summary?: string;
  ts?: number;
}

export interface InteropChatItem {
  id: string;
  sender: string;
  name: string;
  text: string;
  own: boolean;
  at: string;
  ts?: number;
}

export interface InteropStateMsg extends BaseMsg {
  type: "interop.state";
  paired: boolean;
  connection_state: string;
  peer_online: boolean;
  mobile_push?: boolean;
  auto_accept_mobile?: boolean;
  device_id: string;
  device_name: string;
  peer_device_id: string;
  peer_name: string;
  ws_url: string;
  pending_offers: InteropOfferItem[];
  accepted_tasks: InteropTaskItem[];
  sent_tasks: InteropTaskItem[];
  chat: InteropChatItem[];
}

export interface InteropAckMsg extends BaseMsg {
  type: "interop.ack";
  command: string;
  ok: boolean;
  message: string;
  qr_payload?: string;
}
