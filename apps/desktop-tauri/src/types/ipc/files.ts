/** 文件面板与浏览器打开回执。与 docs/IPC-PROTOCOL.md / runtime/protocol.py 对应，改协议需同步。 */

import type { BaseMsg } from "./core";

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

export interface FilePreviewDataMsg extends BaseMsg {
  type: "file.preview_data" | "file.open_preview";
  ticket: string;
  path: string;
  ok: boolean;
  content?: string;
  data_url?: string;
  mtime?: number;
  error?: string;
}

