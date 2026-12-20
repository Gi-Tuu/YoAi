export interface QueuedMessage {
  id: string;
  text: string;
  payload: string;
}

// 待发送队列（“排队中”气泡）落盘：崩溃/更新重启后还能接着发；最多恢复 20 条。
const QUEUE_STORE_KEY = "yoai-pending-queue";
const QUEUE_STORE_MAX = 20;

export function loadPendingQueue(): QueuedMessage[] {
  try {
    const raw = JSON.parse(localStorage.getItem(QUEUE_STORE_KEY) || "[]");
    if (!Array.isArray(raw)) return [];
    const items: QueuedMessage[] = [];
    for (const row of raw) {
      if (!row || typeof row !== "object") continue;
      const rec = row as Partial<QueuedMessage>;
      const id = String(rec.id || "");
      const text = String(rec.text || "");
      if (!id || !text) continue;
      items.push({ id, text, payload: String(rec.payload || text) });
    }
    return items.slice(0, QUEUE_STORE_MAX);
  } catch {
    return [];
  }
}

export function savePendingQueue(items: QueuedMessage[]): void {
  try {
    if (items.length) localStorage.setItem(QUEUE_STORE_KEY, JSON.stringify(items.slice(0, QUEUE_STORE_MAX)));
    else localStorage.removeItem(QUEUE_STORE_KEY);
  } catch { /* 忽略存储失败 */ }
}