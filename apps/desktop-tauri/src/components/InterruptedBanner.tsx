/** 上次被打断 / 失败超时的对话轮次。
 *
 *  - 进程意外退出：记住输入，提供「重新发送」；
 *  - 失败/超时断点：runtime 保存进度，提供「继续执行」（带原请求与已完成工具提示）。
 */

import type { CheckpointItem, InterruptedTurn } from "../types/ipc";

const pad = (n: number) => String(n).padStart(2, "0");

function when(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function preview(text: string): string {
  const one = text.replace(/\s+/g, " ").trim();
  return one.length > 60 ? `${one.slice(0, 60)}…` : one;
}

export function InterruptedBanner({ items, checkpoints, currentSessionId, busy, onResend, onResume, onSwitch, onDismiss, onDismissCheckpoint }: {
  items: InterruptedTurn[];
  checkpoints: CheckpointItem[];
  currentSessionId: string;
  busy: boolean;
  onResend: (item: InterruptedTurn) => void;
  onResume: (item: CheckpointItem) => void;
  onSwitch: (sessionId: string) => void;
  onDismiss: (runId: string) => void;
  onDismissCheckpoint: (runId: string) => void;
}) {
  if (items.length === 0 && checkpoints.length === 0) return null;
  return (
    <div className="interrupted-banner" role="status" aria-label="上次被中断的对话">
      {checkpoints.slice(0, 3).map((cp) => {
        const here = cp.session_id === currentSessionId;
        const label = cp.reason === "timeout" ? "任务超时已保存断点" : "任务中断已保存断点";
        return (
          <div key={`cp-${cp.run_id}`} className="interrupted-item">
            <div className="interrupted-text">
              <b>{label}</b>
              <span className="interrupted-dim">
                {when(cp.created_at)}{!here && cp.session_name ? ` · 「${cp.session_name}」` : ""}
                {cp.tools.length > 0 ? ` · 已调用 ${cp.tools.length} 次工具` : ""}
              </span>
              <span className="interrupted-input">「{preview(cp.input_preview)}」</span>
            </div>
            <div className="interrupted-actions">
              {here && (
                <button type="button" disabled={busy} onClick={() => onResume(cp)}>继续执行</button>
              )}
              {!here && (
                <button type="button" onClick={() => onSwitch(cp.session_id)}>
                  切到「{cp.session_name || "原会话"}」
                </button>
              )}
              <button type="button" onClick={() => onDismissCheckpoint(cp.run_id)}>忽略</button>
            </div>
          </div>
        );
      })}
      {items.slice(0, 3).map((item) => {
        const here = item.session_id === currentSessionId;
        return (
          <div key={item.run_id} className="interrupted-item">
            <div className="interrupted-text">
              <b>上次被中断</b>
              <span className="interrupted-dim">
                {when(item.started_at)}{!here && item.session_name ? ` · 「${item.session_name}」` : ""}
              </span>
              <span className="interrupted-input">「{preview(item.input)}」</span>
              {item.truncated && <span className="interrupted-dim">内容太长，请手动重新发送</span>}
            </div>
            <div className="interrupted-actions">
              {!item.truncated && here && (
                <button type="button" disabled={busy} onClick={() => onResend(item)}>重新发送</button>
              )}
              {!item.truncated && !here && (
                <button type="button" onClick={() => onSwitch(item.session_id)}>
                  切到「{item.session_name || "原会话"}」
                </button>
              )}
              <button type="button" onClick={() => onDismiss(item.run_id)}>忽略</button>
            </div>
          </div>
        );
      })}
    </div>
  );
}