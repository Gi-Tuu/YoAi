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

/** 去掉富文本输入框内附件 chip 序列化出的 `[附件：name]` 占位标签（每个附件只移除一个，避免与附件块重复）。 */
export function stripAttachmentPlaceholders(text: string, attachments: AttachmentInfo[]): string {
  let out = String(text ?? "");
  for (const a of attachments) {
    const name = a.name || "";
    if (!name) continue;
    const tag = `[附件：${name}]`;
    const idx = out.indexOf(tag);
    if (idx >= 0) out = out.slice(0, idx) + " " + out.slice(idx + tag.length);
  }
  return out
    .replace(/[ \t]+\n/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .replace(/^\s+|\s+$/g, "");
}

export function buildMessagePayload(text: string, attachments: AttachmentInfo[]): string {
  if (!attachments.length) return text;
  const blocks = attachments.map(formatAttachmentBlock).join("\n\n");
  const clean = stripAttachmentPlaceholders(text, attachments);
  return clean ? `${clean}\n\n${blocks}` : blocks;
}

function parseBlock(seg: string): ParsedAttachment | null {
  const m = seg.match(/^\[((?:图片|文件)?附件)：([^\]\n]+)\](?:\r?\n([\s\S]*))?$/);
  if (!m) return null;
  const tag = m[1] ?? "";
  const name = (m[2] ?? "").trim();
  const body = m[3] ?? "";
  const pm = body.match(/(?:^|\n)本地路径：([^\r\n]+)/);
  const path = pm ? (pm[1] ?? "").trim() : "";
  const isImg = IMAGE_EXTS.test(name) || (tag === "图片附件");
  const isText = body.startsWith("文件内容：");
  const kind = isImg ? "image" : (isText ? "text" : "file");
  let note = "附件";
  if (kind === "image") note = "图片";
  else if (kind === "text") note = "文本附件";
  else if (BROWSER_IMG_EXTS.test(name)) note = "图片";
  return { name, path, kind, note };
}

/** 判断切分出的段是否是真实的附件上下文块（区别于用户在正文里手打的一行 [附件：xx]）。 */
function isAttachmentSegment(seg: string): boolean {
  const p = parseBlock(seg);
  if (!p) return false;
  const body = seg.slice(seg.indexOf("\n") + 1);
  if (!seg.includes("\n")) return false; // 纯单行 [附件：xx] 不单独判为附件块，需由邻近附件块连带吸收
  return body.includes("本地路径：") || body.includes("内容未抽取") || body.startsWith("文件内容：");
}

/** 从用户消息文本中剥离末尾由前端拼接的连续附件块（含消息开头就是附件块的情况），兼容新旧格式。 */
export function parseAttachmentBlocks(raw: string): { body: string; items: ParsedAttachment[] } {
  const text = String(raw ?? "").replace(/\r\n/g, "\n");
  const parts = text.split(/\n{2,}/);
  const tailParsed: Array<{ p: ParsedAttachment; bare: boolean }> = [];
  let i = parts.length - 1;
  for (; i >= 0; i--) {
    const seg = parts[i] ?? "";
    if (!isAttachmentSegment(seg)) break;
    const p = parseBlock(seg);
    if (p) tailParsed.push({ p, bare: false });
  }
  if (!tailParsed.length) return { body: text, items: [] };
  // 历史拼接会在真实附件块前多插一个同名裸占位行 `[附件：image.png]`：同名时连带剥掉但不计为第二张图
  while (i >= 0) {
    const seg = (parts[i] ?? "").trim();
    const m = seg.match(/^\[(?:图片|文件)?附件：([^\]\n]+)\]$/);
    if (!m) break;
    const p = parseBlock(seg);
    if (!p) break;
    if (!tailParsed.some((x) => x.p.name === p.name)) break;
    tailParsed.push({ p, bare: true });
    i--;
  }
  tailParsed.reverse();
  const body = parts.slice(0, i + 1).join("\n\n").trim();
  return { body, items: tailParsed.filter((x) => !x.bare).map((x) => x.p) };
}
