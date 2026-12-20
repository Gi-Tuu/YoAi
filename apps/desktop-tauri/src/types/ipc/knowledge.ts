/** 知识库、图谱与待确认收件箱。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { BaseMsg } from "./core";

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

