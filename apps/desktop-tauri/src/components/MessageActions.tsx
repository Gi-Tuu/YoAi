import { useEffect, useRef, useState } from "react";
import { Bookmark } from "./ChatAtlas";
/** 消息动作条：按消息归属显示，不把智能体专属动作混给用户消息。 */

interface Props {
  role: "user" | "assistant";
  busy?: boolean;
  idx?:number;
  onCopy: () => void | Promise<boolean>;
  onShare: () => void;
  onEdit?: () => void;
  onRetract?: () => void;
  onRegenerate?: () => void;
  onFeedback?: (kind: string) => void;
}

const icons = {
  复制: "M7 7h10v10H7z M13 5V3H3v10h2",
  已复制: "M3 10l5 5L17 5",
  编辑: "M3 17l1-4L14 3l3 3L7 16z M11 6l3 3",
  撤回: "M7 4L2 9l5 5 M3 9h8q6 0 6 7",
  重新生成: "M17 8A7 7 0 1 0 17 13 M17 3v5h-5",
  分享: "M10 12V2 M6 6l4-4 4 4 M4 9H3v8h14V9h-1",
};

function Glyph({ name }: { name: keyof typeof icons }) {
  return <>
    <svg width="17" height="17" viewBox="0 0 20 20" aria-hidden="true" fill="none"
         stroke="currentColor" strokeWidth="1.55" strokeLinecap="round" strokeLinejoin="round">
      <path d={icons[name]} />
    </svg>
    <span className="action-caption">{name}</span>
  </>;
}

export function MessageActions({ role, idx, busy, onCopy, onShare,
  onEdit, onRetract, onRegenerate, onFeedback }: Props) {
  const [copied, setCopied] = useState(false);
  const seq = useRef(0);
  useEffect(() => () => { seq.current++; }, []);
  useEffect(() => {
    if (!copied) return;
    const id = window.setTimeout(() => setCopied(false), 1500);
    return () => window.clearTimeout(id);
  }, [copied]);
  async function copy() {
    const request = ++seq.current;
    onFeedback?.("copy");
    const ok = await onCopy();
    if (request === seq.current) setCopied(ok === true);
  }
  const act = (kind: string, fn: () => void) => () => {
    onFeedback?.(kind);
    fn();
  };
  return (
    <div className="message-actions" role="group" data-copied={copied} aria-label="消息操作">
      <button type="button" title={copied ? "已复制" : "复制这条消息"} aria-live="polite" onClick={copy}>
        <Glyph name={copied ? "已复制" : "复制"} />
      </button>
      {role === "user" && onEdit && (
        <button type="button" title="编辑这条提问并从这里重发" onClick={act("edit", onEdit)}><Glyph name="编辑" /></button>
      )}
      {role === "user" && onRetract && (
        <button type="button" title="撤回这条提问及其回答" onClick={act("retract", onRetract)}><Glyph name="撤回" /></button>
      )}
      {role === "assistant" && onRegenerate && (
        <button type="button" title="重新生成这条回答" disabled={busy}
                onClick={act("regenerate", onRegenerate)}><Glyph name="重新生成" /></button>
      )}
      <button type="button" title="导出这条消息" onClick={act("share", onShare)}><Glyph name="分享" /></button>
      <Bookmark idx={idx}/>
    </div>
  );
}
