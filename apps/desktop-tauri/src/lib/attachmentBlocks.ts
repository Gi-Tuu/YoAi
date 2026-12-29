import type { AttachmentInfo } from "../types/ipc";

export interface ParsedAttachment {
  name: string;
  path: string;
  kind: "image" | "text" | "file";
  note: string;
}

const IMAGE_EXTS = /\.(png|jpe?g|webp)$/i;
const BROWSER_IMG_EXTS = /\.(png|jpe?g|webp|gif)$/i;

/** 生成给模型的附件上下文块：必须带本地绝对路径，图片提示调用 preview_file 查看。 */
export function formatAttachmentBlock(a: AttachmentInfo): string {
  const name = a.name || "file";
  const path = a.path || "";
  const isImg = IMAGE_EXTS.test(name);
  if (isImg) {
    return `[图片附件：${name}]\n本地路径：${path}\n说明：这是用户刚发来的图片。请先用 preview_file 工具（传入上面的本地路径）查看图片实际画面，再结合作答，不要凭文件名猜测。`;
  }
  if (a.content && a.content.trim()) {
    const tail = a.truncated ? `\n（内容较长已截断前部，完整文件见上方本地路径）` : "";
    return `[附件：${name}]\n本地路径：${path}\n文件内容：\n${a.content.trim()}${tail}`;
  }
  return `[文件附件：${name}]\n本地路径：${path}\n说明：该文件为二进制或特殊格式未直接抽取文本，本地路径如上，可按需用工具读取。`;
}

export function buildMessagePayload(text: string, attachments: AttachmentInfo[]): string {
  if (!attachments.length) return text;
  const blocks = attachments.map(formatAttachmentBlock).join("\n\n");
  return `${text}\n\n${blocks}`;
}

function parseBlock(rest: string): ParsedAttachment | null {
  const m = rest.match(/^\[((?:图片|文件)?附件)：([^\]\n]+)\]\n([\s\S]*)$/);
  if (!m) return null;
  const tag = m[1] ?? "";
  const name = (m[2] ?? "").trim();
  const body = m[3] ?? "";
  const pm = body.match(/(?:^|\n)本地路径：([^\r\n]+)/);
  const path = pm ? (pm[1] ?? "").trim() : "";
  const isImg = IMAGE_EXTS.test(name) || (tag === "图片附件");
  const isText = body.startsWith("文件内容：\n");
  const kind = isImg ? "image" : (isText ? "text" : "file");
  let note = "附件";
  if (kind === "image") note = "图片";
  else if (kind === "text") note = "文本附件";
  else if (BROWSER_IMG_EXTS.test(name)) note = "图片";
  return { name, path, kind, note };
}

/** 从用户消息文本中剥离末尾由前端拼接的连续附件块，兼容新旧格式；正文里偶然提到 [附件：] 不误判。 */
export function parseAttachmentBlocks(raw: string): { body: string; items: ParsedAttachment[] } {
  const text = String(raw ?? "");
  const parts = text.split(/\n\n(?=\[(?:图片|文件)?附件：[^\]\n]+\]\n)/);
  if (parts.length < 2) return { body: text, items: [] };
  const items: ParsedAttachment[] = [];
  for (const seg of parts.slice(1)) {
    const p = parseBlock(seg);
    if (!p) return { body: text, items: [] };
    items.push(p);
  }
  return { body: parts[0] ?? "", items };
}
