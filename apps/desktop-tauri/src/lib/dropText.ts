/** 对话文本拖拽入输入框：MIME 常量与纯文本插入计算（便于单测）。 */

export const CONVERSATION_DRAG_MIME = "application/x-yoai-conversation-text";

export interface DragDataTransferLike {
  types?: ArrayLike<string>;
  getData: (type: string) => string;
}

export function hasDroppableText(dt: DragDataTransferLike | null | undefined): boolean {
  if (!dt) return false;
  const types = Array.from(dt.types ?? []);
  return types.includes(CONVERSATION_DRAG_MIME) || types.includes("text/plain") || types.includes("Text");
}

export function readDroppedText(dt: DragDataTransferLike | null | undefined): string {
  if (!dt) return "";
  const raw = dt.getData(CONVERSATION_DRAG_MIME) || dt.getData("text/plain") || "";
  return raw.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
}

export function insertDroppedText(
  value: string,
  start: number,
  end: number,
  inserted: string,
): { text: string; cursor: number } {
  const s = Math.max(0, Math.min(value.length, Math.trunc(start)));
  const e = Math.max(s, Math.min(value.length, Math.trunc(Number.isFinite(end) ? end : s)));
  return {
    text: value.slice(0, s) + inserted + value.slice(e),
    cursor: s + inserted.length,
  };
}