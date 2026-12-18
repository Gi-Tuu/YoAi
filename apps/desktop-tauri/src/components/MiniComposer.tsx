/** 右侧工作面板放大盖住对话时，贴在底部的精简悬浮输入条。 */
import { useLayoutEffect, useRef } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import { SendStopControls } from "./SendStopControls";
import "./MiniComposer.css";

interface Props {
  value: string;
  onChange: (value: string) => void;
  onSend: () => void;
  onStop: () => void;
  onAttach: () => void;
  busy: boolean;
  ready: boolean;
  motion: boolean;
  queueBurst: number;
}

export function MiniComposer({
  value, onChange, onSend, onStop, onAttach, busy, ready, motion, queueBurst,
}: Props) {
  const areaRef = useRef<HTMLTextAreaElement | null>(null);

  useLayoutEffect(() => {
    const el = areaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(76, Math.max(20, el.scrollHeight || 20)) + "px";
  }, [value]);

  const canSend = ready && !!value.trim();
  const onKeyDown = (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== "Enter" || event.shiftKey) return;
    if (event.nativeEvent.isComposing) return;
    event.preventDefault();
    if (canSend) onSend();
  };

  return (
    <div className="mini-composer" data-testid="mini-composer" role="form" aria-label="快速发布任务">
      <textarea
        ref={areaRef}
        className="mini-composer-input"
        aria-label="快速输入任务"
        placeholder="输入任务或/指令"
        rows={1}
        value={value}
        spellCheck={false}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={onKeyDown}
      />
      <div className="mini-composer-row">
        <button type="button" className="mini-composer-attach" title="添加附件" aria-label="添加附件"
                onClick={onAttach}>
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <path d="M8 3v10M3 8h10" fill="none" stroke="currentColor" strokeWidth="1.6"
                  strokeLinecap="round" />
          </svg>
        </button>
        <SendStopControls
          dark
          busy={busy}
          canSend={canSend}
          motion={motion}
          queueBurst={queueBurst}
          onSend={onSend}
          onStop={onStop}
        />
      </div>
    </div>
  );
}