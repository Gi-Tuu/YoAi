import {useGlyphFlow} from "../components/glyphFlow";
import { memo, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Approval } from "../components/Approval";
import { parseAttachmentBlocks, type ParsedAttachment } from "../lib/attachmentBlocks";
import { openPreviewInBrowser, readPreviewFile, resolveAttachmentPaths } from "../lib/previewFile";
import { FileGroup } from "../components/FileChanges";
import { FinalAnswer } from "../components/FinalAnswer";
import { Markdown } from "../components/Markdown";
import { MessageActions } from "../components/MessageActions";
import { ProcessPanel, formatDuration } from "../components/ProcessPanel";
import type { RunState, ProcEvent } from "../hooks/useTaskStream";
import type { HistoryEntry, ThinkingRecord } from "../types/ipc";

const clock = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const shortDate = new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit" });
const fullDate = new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "medium", hourCycle: "h23" });

export function MessageTime({ at }: { at?: string | number }) {
  if (at === undefined) return null;
  const date = new Date(at);
  if (!Number.isFinite(date.getTime())) return null;
  const today = new Date();
  const year = date.getFullYear() !== today.getFullYear() ? date.getFullYear() + "/" : "";
  const prefix = date.toDateString() === today.toDateString() ? "" : year + shortDate.format(date) + " ";
  const exact = fullDate.format(date);
  return <time className="run-time" dateTime={date.toISOString()} aria-label={exact}
               title={exact}>{prefix}{clock.format(date)}</time>;
}

function AttachmentThumb({ item }: { item: ParsedAttachment }) {
  const [src, setSrc] = useState("");
  const [resolvedPath, setResolvedPath] = useState(item.path || "");
  const [failed, setFailed] = useState(false);
  const pillRef = useRef<HTMLDivElement | null>(null);
  const imgRatioRef = useRef<number>(4 / 3);
  const [previewBox, setPreviewBox] = useState<{ top: number; left: number; w: number } | null>(null);

  useEffect(() => {
    let alive = true;
    setSrc("");
    setFailed(false);
    setPreviewBox(null);
    setResolvedPath(item.path || "");
    const load = (p: string) => readPreviewFile(p)
      .then((r) => { if (alive) { if (r.dataUrl) setSrc(r.dataUrl); else setFailed(true); } })
      .catch(() => { if (alive) setFailed(true); });
    if (item.path) { void load(item.path); return () => { alive = false; }; }
    if (item.kind !== "image") { setFailed(true); return () => { alive = false; }; }
    void resolveAttachmentPaths([item.name]).then((paths) => {
      if (!alive) return;
      const found = paths[0] || "";
      if (found) { setResolvedPath(found); void load(found); }
      else setFailed(true);
    });
    return () => { alive = false; };
  }, [item.path, item.name, item.kind]);

  if (item.kind === "image") {
    const targetPath = item.path || resolvedPath;
    const openHoverPreview = () => {
      const el = pillRef.current;
      if (!el || !src || failed) return;
      const rect = el.getBoundingClientRect();
      const maxW = 360, maxH = 320;
      const ratio = imgRatioRef.current > 0 ? imgRatioRef.current : 4 / 3;
      let w = maxW;
      let h = w / ratio;
      if (h > maxH) { h = maxH; w = h * ratio; }
      w = Math.round(w);
      const outerH = h + 12;
      const topAbove = rect.top - outerH - 10;
      const top = topAbove >= 12 ? topAbove : Math.min(window.innerHeight - outerH - 12, rect.bottom + 10);
      let left = rect.right - (w + 12);
      left = Math.max(12, Math.min(left, window.innerWidth - w - 24));
      setPreviewBox({ top: Math.round(Math.max(12, top)), left: Math.round(left), w });
    };
    return (
      <div ref={pillRef} className={`user-att-pill${targetPath ? " clickable" : ""}`} role="button" tabIndex={0}
           title={targetPath ? "悬停预览图片，点击原尺寸查看" : item.name}
           onMouseEnter={openHoverPreview}
           onMouseLeave={() => setPreviewBox(null)}
           onClick={() => { if (targetPath) void openPreviewInBrowser(targetPath); }}
           onKeyDown={(e) => { if (e.key === "Enter" && targetPath) void openPreviewInBrowser(targetPath); }}>
        <span className="user-att-badge">图</span>
        <span className="user-att-fname">{item.name}</span>
        {previewBox && src && targetPath && !failed && typeof document !== "undefined" && createPortal(
          <div className="user-att-hover-preview" role="tooltip" data-testid="att-hover-preview"
               style={{ position: "fixed", top: previewBox.top, left: previewBox.left, width: previewBox.w }}>
            <img src={src} alt={`preview-${item.name}`}
                 onLoad={(e) => {
                   const img = e.currentTarget;
                   if (img.naturalWidth > 0 && img.naturalHeight > 0) {
                     imgRatioRef.current = img.naturalWidth / img.naturalHeight;
                     if (pillRef.current && imgRatioRef.current > 0) {
                       const r = pillRef.current.getBoundingClientRect();
                       const maxW = 360, maxH = 320;
                       let w = maxW, h = w / imgRatioRef.current;
                       if (h > maxH) { h = maxH; w = h * imgRatioRef.current; }
                       w = Math.round(w);
                       const outerH = h + 12;
                       const topAbove = r.top - outerH - 10;
                       const top = topAbove >= 12 ? topAbove : Math.min(window.innerHeight - outerH - 12, r.bottom + 10);
                       setPreviewBox({ top: Math.round(Math.max(12, top)), left: Math.round(Math.max(12, Math.min(r.right - (w + 12), window.innerWidth - w - 24))), w });
                     }
                   }
                 }} />
          </div>,
          document.body
        )}
      </div>
    );
  }
  return (
    <div className="user-att-file" title={item.path || item.name}>
      <span className="user-att-badge">{item.kind === "text" ? "文" : "件"}</span>
      <span className="user-att-fname">{item.name}</span>
      <span className="user-att-fmeta">{item.note}</span>
    </div>
  );
}

export const UserMessage = memo(function UserMessage({ latest, text, at, idx, onCopy, onShare, onEdit, onRetract, onFeedback }: {
  latest?: boolean; text: string; at?: string | number; idx?: number;
  onCopy: (text: string) => void | Promise<boolean>; onShare: (text: string) => void;
  onEdit?: (index: number, text: string) => void;
  onRetract?: (index: number) => void;
  onFeedback: (kind: string, text: string) => void;
}) {
  const { body, items } = useMemo(() => parseAttachmentBlocks(text), [text]);
  const cleanText = items.length ? body : text;
  return <div className="user-turn" data-latest={!!latest} data-history={idx}>
    <MessageTime at={at} />
    <div className="user-msg">
      {cleanText && <div className="user-msg-body">{cleanText}</div>}
      {items.length > 0 && (
        <div className="user-att-list">
          {items.map((it, i) => <AttachmentThumb key={`${it.name}_${i}`} item={it} />)}
        </div>
      )}
    </div>
    <MessageActions idx={idx} role="user" onCopy={() => onCopy(cleanText)} onShare={() => onShare(cleanText)}
      onEdit={onEdit ? () => onEdit(idx ?? -1, cleanText) : undefined}
      onRetract={onRetract && idx !== undefined ? () => onRetract(idx) : undefined}
      onFeedback={(kind) => onFeedback(kind, cleanText)} />
  </div>;
});

/** 历史消息：优先按持久化 run_trace 回放完整执行过程与状态；老记录回退思考与用时。 */
export const HistoryRun = memo(function HistoryRun({ text, thinking, durationMs, at, idx, canRegenerate, onCopy, onShare, onRegenerate, onFork, onFeedback, runTrace, isError }: {
  text: string; thinking?: ThinkingRecord; durationMs?: number; at?: string; idx?: number; canRegenerate?: boolean;
  onCopy: (text: string) => void | Promise<boolean>; onShare: (text: string) => void;
  onRegenerate: (index: number, text: string) => void;
  onFork?: (index: number) => void;
  onFeedback: (kind: string, text: string) => void;
  runTrace?: HistoryEntry["run_trace"]; isError?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const events = useMemo<ProcEvent[]>(() => (runTrace?.events ?? []).map((e) => ({
    seq: e.seq, name: e.name, data: e.data ?? {}, at: e.at ?? 0,
  })), [runTrace]);
  const duration = durationMs != null ? "用时 " + formatDuration(durationMs) : "";
  if (runTrace) {
    const hadError = events.some((e) =>
      e.name === "error" || e.name === "permission_denied" || e.name === "budget_exceeded");
    const st = runTrace.state || "done";
    const badge = isError ? "失败" : (st === "done" && hadError ? "部分失败"
      : ({ failed: "失败", cancelled: "已取消", timeout: "超时" } as Record<string, string>)[st] ?? "");
    return (
      <article className="chat-run history-run" data-latest={!!canRegenerate} data-history={idx}>
        <header className="run-head">
          <span className="who">YoAi</span><MessageTime at={at} />
          {badge && <span className="state" data-state={badge === "失败" || badge === "部分失败" ? "failed" : st}>{badge}</span>}
        </header>
        <ProcessPanel events={events} thinking={thinking?.text ?? ""} live={false}
                      elapsed={runTrace.duration_ms != null ? runTrace.duration_ms : durationMs} />
        <div className="final-answer"><Markdown text={text} /></div>
        <MessageActions idx={idx} role="assistant" onCopy={() => onCopy(text)} onShare={() => onShare(text)}
          onRegenerate={idx === undefined || !canRegenerate ? undefined : () => onRegenerate(idx, text)}
          onFork={onFork && idx !== undefined ? () => onFork(idx) : undefined}
          onFeedback={(kind) => onFeedback(kind, text)} />
      </article>
    );
  }
  return (
    <article className="chat-run history-run" data-latest={!!canRegenerate} data-history={idx}>
      <header className="run-head"><span className="who">YoAi</span><MessageTime at={at} /></header>
      {(durationMs != null || thinking?.text?.trim()) && (
        <div className="history-think">
          <div className="process-head">
            {thinking?.text?.trim() ? (
              <button type="button" className="process-toggle think-link" aria-expanded={open}
                      title={thinking.text.length + " 字"} onClick={() => setOpen(v => !v)}>
                {duration && duration + " · "}{open ? "收起思考过程" : "查看思考过程"}
              </button>
            ) : <span className="process-duration">{duration}</span>}
          </div>
          {open && thinking?.text?.trim() && <div className="think-block">[思考] {thinking.text}</div>}
        </div>
      )}
      <div className="final-answer"><Markdown text={text} /></div>
      <MessageActions idx={idx} role="assistant" onCopy={() => onCopy(text)} onShare={() => onShare(text)}
        onRegenerate={idx === undefined || !canRegenerate ? undefined : () => onRegenerate(idx, text)}
        onFork={onFork && idx !== undefined ? () => onFork(idx) : undefined}
        onFeedback={(kind) => onFeedback(kind, text)} />
    </article>
  );
});

export const ChatRun = memo(function ChatRun({ assistantIndex, run, motion, revealing, finish, follow, canRegenerate, onApproval, onCopy, onShare, onRegenerate, onFork, onFeedback }: {
  assistantIndex?: number; run: RunState; motion?:boolean; revealing: boolean; finish: () => void; follow: () => void; canRegenerate?: boolean;
  onApproval: (runId: string, allow: boolean, seq: number) => void;
  onCopy: (text: string) => void | Promise<boolean>; onShare: (text: string) => void;
  onRegenerate: (index: number, text: string) => void;
  onFork?: (index: number) => void;
  onFeedback: (kind: string, text: string) => void;
}) {
  const [arriving]=useState(()=>run.endedAt==null || revealing);
  const ink=useGlyphFlow(motion!==false&&arriving);
  // 静默失败修复（对齐旧端 _task_had_error）：报错后的"完成"必须标出来
  const hadError = run.events.some((e) =>
    e.name === "error" || e.name === "permission_denied" || e.name === "budget_exceeded");
  const stateText = run.state === "done" && hadError ? "部分失败"
    : ({ queued: "排队中", running: "处理中", failed: "失败", cancelled: "已取消" } as Record<string, string>)[run.state] ?? run.state;

  return (
    <article ref={ink} data-inscribe={motion!==false&&arriving} data-latest={!!canRegenerate} data-memory-run={run.runId} className="chat-run" data-history={run.historyIndex == null ? undefined : assistantIndex}>
      <header className="run-head">
        <span className="who">YoAi</span>
        <MessageTime at={run.endedAt ?? run.startedAt} />
        {(run.state !== "running" && (run.state !== "done" || hadError)) && <span key={stateText} className="state" data-state={hadError && run.state === "done" ? "failed" : run.state}>
          {stateText}
        </span>}
        {run.evidenceRecorded && (
          <span className="evidence-mark" title={`本轮已计入证据（${run.evidenceId}）`}>证据✓</span>
        )}
      </header>

      {run.state === "queued"
        ? <div className="queued-wait">排队中，等上一条完成后自动发送</div>
        : <ProcessPanel key={run.runId} start={run.startedAt} motion={motion} completed={!!run.finalText} events={run.events} thinking={run.thinking} awaiting={!!run.approval}
                        live={run.endedAt == null && !run.finalText}
                        elapsed={run.endedAt == null ? undefined : run.endedAt - run.startedAt} />}

      {/* 产物（新建文件）与文件改动（+X/-Y，可开展行级 diff）*/}
      <FileGroup key={"changes-"+run.runId} records={run.fileChanges} inline live={run.state==="running"&&!run.finalText} motion={motion}/>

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
          onFork={onFork && assistantIndex !== undefined ? () => onFork(assistantIndex) : undefined}
          onFeedback={(kind) => onFeedback(kind, run.input)} />
      )}

      <Approval item={run.approval} receipt={run.receipt}
                answer={allow => run.approval && onApproval(run.runId, allow, run.approval.seq)} />
    </article>
  );
});
