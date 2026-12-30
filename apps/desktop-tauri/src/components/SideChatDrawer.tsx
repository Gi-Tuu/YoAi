import { memo, useCallback, useEffect, useRef, useState } from "react";
import type { SideChatDeltaMsg, SideChatStateMsg } from "../types/ipc";
import { ipc } from "../lib/ipc";
import { Markdown } from "./Markdown";
import "./SideChatDrawer.css";

type Props = {
  open: boolean;
  state: SideChatStateMsg | null;
  draft: { text: string; nonce: number } | null;
  onClose: () => void;
  onSetError: (msg: string) => void;
};

export const SideChatDrawer = memo(function SideChatDrawer({ open, state, draft, onClose, onSetError }: Props) {
  const [text, setText] = useState("");
  const [sendError, setSendError] = useState("");
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLTextAreaElement | null>(null);
  const stickBottomRef = useRef(true);
  const tailTurnLen = state?.turns.at(-1)?.a.length ?? 0;

  useEffect(() => {
    if (!draft) return;
    setText(draft.text);
    stickBottomRef.current = true;
    setTimeout(() => {
      inputRef.current?.focus();
      const len = draft.text.length;
      inputRef.current?.setSelectionRange(len, len);
    }, 30);
  }, [draft]);

  useEffect(() => {
    if (open && stickBottomRef.current && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
    }
  }, [open, state?.turns.length, tailTurnLen]);

  if (!open) return null;

  const busy = !!state?.busy;
  const allowWrite = !!state?.allow_write;
  const approval = state?.approval ?? null;

  const send = () => {
    const q = text.trim();
    if (!q || busy) return;
    stickBottomRef.current = true;
    setSendError("");
    void ipc.sendSideChat(q).catch((e) => setSendError(String(e)));
    setText("");
  };

  const toggleWrite = () => {
    const next = !allowWrite;
    if (next && !window.confirm("开启后，临时对话里的文件修改/命令执行仍会逐个弹窗请你确认（拒绝则不执行）。确定开启临时写入权限吗？")) {
      return;
    }
    void ipc.setSideChatWrite(next).catch((e) => onSetError(String(e)));
  };

  return (
    <aside className="sidechat-drawer" role="complementary" aria-label="临时对话">
      <header className="sidechat-head">
        <div className="sidechat-head-main">
          <strong>临时对话</strong>
          <span className="sidechat-sub" title="以开启那一刻的主对话快照独立回答，不进任务栏，关闭即销毁">
            {state?.source_session_name ? `来自「${state.source_session_name}」` : "独立上下文"}
            {state?.context_chars ? ` · 快照 ${state.context_chars} 字` : ""}
          </span>
        </div>
        <button type="button" className="sidechat-close" onClick={() => { onClose(); void ipc.closeSideChat(); }}
                title="关闭并销毁本次临时对话（不影响主对话）" aria-label="关闭临时对话">×</button>
      </header>

      <div className="sidechat-bar">
        <span className={`sidechat-mode${allowWrite ? " is-write" : ""}`}>
          {allowWrite ? "写入需逐项确认" : "只读模式"}
        </span>
        <label className="sidechat-write-toggle">
          <input type="checkbox" checked={allowWrite} onChange={toggleWrite} />
          <span>允许写文件/执行命令</span>
        </label>
      </div>
      <p className="sidechat-note">不进任务栏、不插队主任务；上下文冻结在开启时刻，关闭后本次问答销毁。</p>

      <div className="sidechat-body" ref={bodyRef} onScroll={() => {
        const el = bodyRef.current;
        if (el) stickBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
      }}>
        {!state?.turns.length && (
          <div className="sidechat-empty">
            <p>这里是主对话的<strong>旁路小窗</strong>：想问个名词、确认个细节、划段话问清楚，都不会打断或混进主任务。</p>
            <p>默认只读，不会改动你的文件。关闭这扇小窗，这里的记录就清空。</p>
          </div>
        )}
        {state?.turns.map((t) => (
          <div key={t.id} className="sidechat-turn">
            <div className="sidechat-q">{t.q}</div>
            <div className="sidechat-a">
              {t.a ? <Markdown text={t.a} /> : t.state === "running" ? <span className="sidechat-thinking">思考中…</span> : null}
              {t.tools && t.tools.length > 0 && (
                <div className="sidechat-tools">调用工具：{t.tools.join("、")}</div>
              )}
              {t.error && <div className="sidechat-err">{t.error}</div>}
              {t.state === "error" && !t.error && <div className="sidechat-err">本轮未完成</div>}
            </div>
          </div>
        ))}
      </div>

      {approval && (
        <div className="sidechat-approval">
          <div className="sidechat-approval-title">临时对话请求执行：<strong>{approval.tool}</strong></div>
          {approval.detail && <div className="sidechat-approval-detail">{approval.detail}</div>}
          <div className="sidechat-approval-actions">
            <button type="button" className="btn btn-primary" onClick={() => void ipc.approveSideChat(approval.ticket, true)}>允许这一次</button>
            <button type="button" className="btn btn-secondary" onClick={() => void ipc.approveSideChat(approval.ticket, false)}>拒绝</button>
          </div>
        </div>
      )}

      <div className="sidechat-input">
        {sendError && <div className="sidechat-err">{sendError}</div>}
        <textarea
          ref={inputRef}
          rows={2}
          value={text}
          placeholder={busy ? "临时对话回复中…" : "随手问，Enter 发送 / Shift+Enter 换行"}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              send();
            }
          }}
        />
        <button type="button" className="btn btn-primary" disabled={!text.trim() || busy} onClick={send}>发送</button>
      </div>
    </aside>
  );
});

// ---- 侧聊独立宿主：自订阅消息与流式 delta，绝不触达 <App> 顶层状态 ----
let hostOpenFn: ((prefill?: string) => void) | null = null;

export function openSideChatDrawer(prefill?: string): void {
  hostOpenFn?.(prefill);
}

export function SideChatHost({ onSetError }: { onSetError: (msg: string) => void }) {
  const [open, setOpen] = useState(false);
  const [state, setState] = useState<SideChatStateMsg | null>(null);
  const [draft, setDraft] = useState<{ text: string; nonce: number } | null>(null);
  const deltaBuf = useRef(new Map<string, string>());
  const rafRef = useRef(0);
  const onSetErrorRef = useRef(onSetError);
  onSetErrorRef.current = onSetError;

  const flushDeltas = useCallback(() => {
    rafRef.current = 0;
    const buf = deltaBuf.current;
    if (!buf.size) return;
    const entries = Array.from(buf.entries());
    buf.clear();
    setState((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        turns: prev.turns.map((t) => {
          const add = entries.find(([id]) => id === t.id)?.[1];
          return add ? { ...t, a: t.a + add } : t;
        }),
      };
    });
  }, []);

  const openDrawer = useCallback((prefill?: string) => {
    setOpen(true);
    void ipc.openSideChat().catch((e) => onSetErrorRef.current(String(e)));
    if (prefill && prefill.trim()) setDraft({ text: prefill, nonce: Date.now() });
  }, []);

  useEffect(() => {
    hostOpenFn = openDrawer;
    return () => { if (hostOpenFn === openDrawer) hostOpenFn = null; };
  }, [openDrawer]);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type === "sidechat.state") {
        // sidechat.state 携带 Python 端完整 turns 快照，直接覆盖；未刷入的前端 delta 已包含在内
        if (rafRef.current) { cancelAnimationFrame(rafRef.current); rafRef.current = 0; }
        deltaBuf.current.clear();
        setState(m);
        setOpen(m.open);
      } else if (m.type === "sidechat.delta") {
        const d = m as SideChatDeltaMsg;
        const prevText = deltaBuf.current.get(d.id) ?? "";
        deltaBuf.current.set(d.id, prevText + d.text);
        if (!rafRef.current) rafRef.current = requestAnimationFrame(flushDeltas);
      } else if (m.type === "error" && m.stage === "sidechat") {
        onSetErrorRef.current(m.message);
      }
    });
    return () => {
      off();
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
    };
  }, [flushDeltas]);

  return <SideChatDrawer open={open} state={state} draft={draft}
    onClose={() => setOpen(false)} onSetError={onSetError} />;
}
