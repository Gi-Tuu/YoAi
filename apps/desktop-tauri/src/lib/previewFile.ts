import { ipc } from "./ipc";

export type PreviewKind = "html" | "svg" | "image" | "markdown" | "none";

export function previewKindOf(path: string): PreviewKind {
  const clean = (path || "").toLowerCase().replace(/\?.*$/, "");
  if (clean.endsWith(".html") || clean.endsWith(".htm")) return "html";
  if (clean.endsWith(".svg")) return "svg";
  if (/\.(png|jpe?g|webp|gif)$/.test(clean)) return "image";
  if (clean.endsWith(".md") || clean.endsWith(".markdown")) return "markdown";
  return "none";
}

export function langPreviewKind(lang: string, code: string): PreviewKind {
  const l = (lang || "").toLowerCase();
  if (l === "html" || l === "htm") return "html";
  if (l === "svg") return "svg";
  if (l === "xml" && /<svg[\s>]/i.test(code)) return "svg";
  if ((l === "markdown" || l === "md") && code.trim().length > 0) return "markdown";
  if (l === "" || l === "text") {
    if (/^\s*<svg[\s>]/i.test(code)) return "svg";
  }
  return "none";
}

/** 通过后端只读接口读取磁盘最新文件内容（文本或图片 data URL），带超时保护。 */
export function readPreviewFile(path: string): Promise<{ content?: string; dataUrl?: string; mtime?: number }> {
  return new Promise((resolve, reject) => {
    const ticket = (crypto.randomUUID ? crypto.randomUUID() : `pv_${Date.now()}_${Math.random().toString(36).slice(2)}`);
    const timer = setTimeout(() => {
      off();
      reject(new Error("预览读取超时"));
    }, 12000);
    const off = ipc.onMessage((m) => {
      if (m.type !== "file.preview_data" || m.ticket !== ticket) return;
      clearTimeout(timer);
      off();
      if (!m.ok) {
        reject(new Error(m.error || "读取文件失败"));
      } else {
        resolve({ content: m.content, dataUrl: m.data_url, mtime: m.mtime });
      }
    });
    void ipc.send({ v: 1, type: "file.preview_data", path, ticket }).catch((e) => {
      clearTimeout(timer);
      off();
      reject(e instanceof Error ? e : new Error(String(e)));
    });
  });
}

/** 历史附件块没有记录本地路径时，按文件名向本地附件库查询已落盘的绝对路径。 */
export function resolveAttachmentPaths(names: string[]): Promise<(string | null)[]> {
  return new Promise((resolve) => {
    const ticket = `ar_${Date.now()}_${Math.random().toString(36).slice(2)}`;
    const timer = setTimeout(() => { off(); resolve(names.map(() => null)); }, 6000);
    const off = ipc.onMessage((m) => {
      const msg = m as unknown as Record<string, unknown>;
      if (msg.type !== "attachment.resolved" || msg.ticket !== ticket) return;
      clearTimeout(timer);
      off();
      const paths = Array.isArray(msg.paths) ? (msg.paths as (string | null)[]) : [];
      resolve(names.map((_, i) => paths[i] || null));
    });
    void ipc.send({ v: 1, type: "attachment.resolve", names, ticket } as never).catch(() => {
      clearTimeout(timer);
      off();
      resolve(names.map(() => null));
    });
  });
}

/** 在系统默认浏览器/查看器中打开本地预览文件。 */
export function openPreviewInBrowser(path: string): Promise<boolean> {
  return new Promise((resolve) => {
    const ticket = `op_${Date.now()}_${Math.random().toString(36).slice(2)}`;
    const timer = setTimeout(() => { off(); resolve(false); }, 8000);
    const off = ipc.onMessage((m) => {
      if (m.type !== "file.open_preview" || m.ticket !== ticket) return;
      clearTimeout(timer);
      off();
      resolve(Boolean(m.ok));
    });
    void ipc.send({ v: 1, type: "file.open_preview", path, ticket }).catch(() => {
      clearTimeout(timer);
      off();
      resolve(false);
    });
  });
}
