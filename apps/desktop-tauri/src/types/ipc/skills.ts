/** 技能包、技能市场与 MCP 消息。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { BaseMsg } from "./core";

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

