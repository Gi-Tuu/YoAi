import { useState } from "react";
import { Approval } from "../components/Approval";
import { FileGroup } from "../components/FileChanges";
import { FinalAnswer } from "../components/FinalAnswer";
import { Markdown } from "../components/Markdown";
import { MessageActions } from "../components/MessageActions";
import { ProcessPanel, formatDuration } from "../components/ProcessPanel";
import type { RunState } from "../hooks/useTaskStream";
import type { ThinkingRecord } from "../types/ipc";

const messageClock = new Intl.DateTimeFormat("zh-CN", {
  month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

export function MessageTime({ at }: { at?: string | number }) {
  if (at === undefined) return null;
  const date = new Date(at);
  if (!Number.isFinite(date.getTime())) return null;
  return <time className="run-time" dateTime={date.toISOString()}
               title={date.toLocaleString("zh-CN")}>{messageClock.format(date)}</time>;
}

export function UserMessage({ text, at, idx, onCopy, onShare, onEdit, onRetract, onFeedback }: {
  text: string; at?: string | number; idx?: number;
  onCopy: (text: string) => void; onShare: (text: string) => void;
  onEdit?: (index: number, text: string) => void;
  onRetract?: (index: number) => void;
  onFeedback: (kind: string, text: string) => void;
}) {
  return <div className="user-turn" data-history={idx}>
    <MessageTime at={at} />
    <div className="user-msg">{text}</div>
    <MessageActions idx={idx} role="user" onCopy={() => onCopy(text)} onShare={() => onShare(text)}
      onEdit={onEdit ? () => onEdit(idx ?? -1, text) : undefined}
      onRetract={onRetract && idx !== undefined ? () => onRetract(idx) : undefined}
      onFeedback={(kind) => onFeedback(kind, text)} />
  </div>;
}

/** 从持久化记录里匹配本轮：优先按提问文本，再按完成时间取最接近的一条。 */
export function findThinkingRecord(log: ThinkingRecord[] | undefined, input?: string, at?: string) {
  const needle = input?.trim();
  if (!needle || !log?.length) return undefined;
  const matches = log.filter(t => t.input && t.input.trim() === needle);
  if (!matches.length) return undefined;
  const target = at ? Date.parse(at) : NaN;
  if (Number.isFinite(target)) {
    let best = matches[matches.length - 1];
    let diff = Infinity;
    for (const row of matches) {
      const ts = Date.parse(row.at);
      if (!Number.isFinite(ts)) continue;
      const gap = Math.abs(ts - target);
      if (gap < diff) { diff = gap; best = row; }
    }
    return best;
  }
  return matches[matches.length - 1];
}

/** 历史消息：带可展开的 thinking 和用时（从 YoAi 侧持久化记录取回）。 */
export function HistoryRun({ text, thinking, durationMs, at, idx, canRegenerate, onCopy, onShare, onRegenerate, onFeedback }: {
  text: string; thinking?: ThinkingRecord; durationMs?: number; at?: string; idx?: number; canRegenerate?: boolean;
  onCopy: (text: string) => void; onShare: (text: string) => void;
  onRegenerate: (index: number, text: string) => void;
  onFeedback: (kind: string, text: string) => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <article className="chat-run history-run" data-history={idx}>
      <header className="run-head"><span className="who">YoAi</span><MessageTime at={at} /></header>
      {(durationMs != null || thinking?.text?.trim()) && (
        <div className="history-think">
          <div className="process-head">
            {durationMs != null && (
              <span className="process-toggle">用时 {formatDuration(durationMs)} ›</span>
            )}
            {thinking?.text?.trim() && (
              <button type="button" className="think-link" onClick={() => setOpen((v) => !v)}>
                {open ? "▾ 收起思考过程" : `▸ 查看思考过程（${thinking.text.length} 字）`}
              </button>
            )}
          </div>
          {open && thinking?.text?.trim() && <div className="think-block">[思考] {thinking.text}</div>}
        </div>
      )}
      <div className="final-answer"><Markdown text={text} /></div>
      <MessageActions idx={idx} role="assistant" onCopy={() => onCopy(text)} onShare={() => onShare(text)}
        onRegenerate={idx === undefined || !canRegenerate ? undefined : () => onRegenerate(idx, text)}
        onFeedback={(kind) => onFeedback(kind, text)} />
    </article>
  );
}

export function ChatRun({ assistantIndex, run, revealing, finish, follow, canRegenerate, onApproval, onCopy, onShare, onRegenerate, onFeedback }: {
  assistantIndex?: number; run: RunState; revealing: boolean; finish: () => void; follow: () => void; canRegenerate?: boolean;
  onApproval: (runId: string, allow: boolean, seq: number) => void;
  onCopy: (text: string) => void; onShare: (text: string) => void;
  onRegenerate: (index: number, text: string) => void;
  onFeedback: (kind: string, text: string) => void;
}) {
  // 静默失败修复（对齐旧端 _task_had_error）：报错后的"完成"必须标出来
  const hadError = run.events.some((e) =>
    e.name === "error" || e.name === "permission_denied" || e.name === "budget_exceeded");
  const stateText = run.state === "done" && hadError ? "部分失败"
    : run.state === "queued" ? "排队中" : run.state;

  return (
    <article data-memory-run={run.runId} className="chat-run" data-history={run.historyIndex == null ? undefined : assistantIndex}>
      <header className="run-head">
        <span className="who">YoAi</span>
        <span className="state" data-state={hadError && run.state === "done" ? "failed" : run.state}>
          {stateText}
        </span>
        <MessageTime at={run.endedAt ?? run.startedAt} />
        {run.evidenceRecorded && (
          <span className="evidence-mark" title={`本轮已计入证据（${run.evidenceId}）`}>证据✓</span>
        )}
      </header>

      {run.state === "queued"
        ? <div className="queued-wait">排队中，等上一条完成后自动发送</div>
        : <ProcessPanel key={run.runId} events={run.events} thinking={run.thinking} awaiting={!!run.approval}
                        live={run.endedAt == null && !run.finalText}
                        elapsed={run.endedAt == null ? undefined : run.endedAt - run.startedAt} />}

      {/* 产物（新建文件）与文件改动（+X/-Y，可开展行级 diff）*/}
      <FileGroup records={run.fileChanges} />

      {/* 错误必须进正文（旧端静默失败修复语义） */}
      {run.events.filter((e) => e.name === "error" || e.name === "permission_denied" || e.name === "budget_exceeded")
        .map((e) => (
          <div key={`err-${e.seq}`} className="run-error">
            ⚠️ {String(e.data.error ?? e.data.reason ?? e.data.message ?? "执行出错")}
          </div>
        ))}

      {/* 多模型编排：自动故障转移时在对话里直接给出提示 */}
      {run.events.filter((e) => e.name === "model_failover").map((e) => {
        const d = e.data;
        const role = String(d.role_label ?? "主对话");
        const from = String(d.from_name ?? d.from_id ?? "主供应商");
        const to = String(d.to_name ?? d.to_id ?? "备用供应商");
        const reason = String(d.reason ?? d.status ?? "");
        return (
          <div key={`failover-${e.seq}`} className="run-failover" role="status">
            ↪ {role}：{from} 调用失败，已自动切到 {to}{reason ? `（${reason}）` : ""}
          </div>
        );
      })}

      {run.finalText && <FinalAnswer text={run.finalText} revealing={revealing} finish={finish} follow={follow} />}
      {!revealing && run.finalText && (
        <MessageActions idx={assistantIndex} role="assistant" onCopy={() => onCopy(run.finalText)}
          onShare={() => onShare(run.finalText)}
          onRegenerate={canRegenerate ? () => onRegenerate(-1, run.input) : undefined}
          onFeedback={(kind) => onFeedback(kind, run.input)} />
      )}

      <Approval item={run.approval} receipt={run.receipt}
                answer={allow => run.approval && onApproval(run.runId, allow, run.approval.seq)} />
    </article>
  );
}