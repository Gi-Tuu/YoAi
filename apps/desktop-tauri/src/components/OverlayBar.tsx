import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import {
  OVERLAY_POLL_MS,
  OverlayAction,
  OverlayState,
  OverlayTarget,
  appendToTextControl,
  controlOverlay,
  formatOverlayElapsed,
  overlayActionLabel,
  overlayStatusLabel,
  readOverlayState,
  sendOverlaySteer,
  toCssPoint,
} from "../lib/overlay";
import { startVoiceInput } from "../lib/voice";

/** 纯展示：目标高亮环（物理像素坐标 → 当前屏 CSS 坐标）。 */
export function OverlayHighlight({
  target,
  dpr = typeof window !== "undefined" ? window.devicePixelRatio || 1 : 1,
}: {
  target: OverlayTarget | null | undefined;
  dpr?: number;
}) {
  if (!target) return null;
  const point = toCssPoint(target, dpr);
  return (
    <div
      className="overlay-ring"
      data-testid="overlay-ring"
      style={{ left: point.x, top: point.y }}
    >
      <span className="overlay-ring-label">
        {Math.round(target.x)}, {Math.round(target.y)}
      </span>
    </div>
  );
}

/** 纯展示：底部任务状态条（含进度/耗时/动作名、插话指挥输入与接管急停）。 */
export function OverlayBarView({
  state,
  onControl,
  onSteer,
  onVoiceStatus,
}: {
  state: OverlayState | null;
  onControl: (action: OverlayAction) => void;
  onSteer?: (text: string) => Promise<boolean>;
  onVoiceStatus?: (msg: string) => void;
}) {
  const [draft, setDraft] = useState("");
  const [hint, setHint] = useState("");
  const inputRef = useRef<HTMLInputElement | null>(null);
  if (!state) return null;
  const status = state.status || "running";
  const paused = status === "paused";
  const active = state.active;
  const step = state.step ?? 0;
  const max = state.max_steps ?? 0;
  const actionLabel = overlayActionLabel(state.action);
  const pct = active && max > 0 ? Math.min(100, Math.round((step / max) * 100)) : 0;
  const detail = state.status === "running"
    ? (state.message || state.thought || state.goal || "")
    : (state.summary || state.message || state.goal || "");

  const submitSteer = async () => {
    const text = draft.trim();
    if (!text) return;
    const sender = onSteer || sendOverlaySteer;
    const ok = await sender(text);
    if (ok) {
      setDraft("");
      setHint(`已发送插话：${text.slice(0, 30)}`);
      if (paused) onControl("resume");
    } else {
      setHint("插话发送失败，请重试");
    }
  };

  const triggerVoice = () => {
    inputRef.current?.focus();
    startVoiceInput({
      onText: (text) => {
        setDraft((prev) => (prev ? `${prev} ${text}` : text));
        onVoiceStatus?.("语音已填入插话框");
      },
      onStatus: (msg) => { setHint(msg); onVoiceStatus?.(msg); },
    });
  };

  return (
    <div className={`overlay-bar overlay-bar--${status}`} data-testid="overlay-bar">
      <div className="overlay-bar-head">
        <span className="overlay-bar-dot" />
        <span className="overlay-bar-status">{overlayStatusLabel(state)}</span>
        {active && max > 0 && (
          <span className="overlay-bar-step">第 {step}/{max} 步</span>
        )}
        {active && actionLabel && <span className="overlay-bar-action" data-testid="overlay-action">{actionLabel}</span>}
        {active && <span className="overlay-bar-elapsed" data-testid="overlay-elapsed">{formatOverlayElapsed(state.elapsed_s)}</span>}
        <span className="overlay-bar-goal" title={state.goal}>{state.goal}</span>
        <div className="overlay-bar-actions">
          {active && (
            <button
              type="button"
              onClick={() => onControl(paused ? "resume" : "pause")}
            >
              {paused ? "继续" : "暂停"}
            </button>
          )}
          {active && (
            <button type="button" className="overlay-bar-stop" onClick={() => onControl("stop")}>
              停止
            </button>
          )}
        </div>
      </div>
      {active && max > 0 && (
        <div className="overlay-bar-progress" data-testid="overlay-progress"><i style={{ width: `${pct}%` }} /></div>
      )}
      {detail && <div className="overlay-bar-detail">{String(detail).slice(0, 80)}</div>}
      {active && (
        <div className="overlay-bar-steer">
          <input
            ref={inputRef}
            className="overlay-bar-steer-input"
            data-testid="overlay-steer-input"
            value={draft}
            placeholder={paused ? "暂停中：输入插话后回车自动继续… (Alt+V 语音)" : "插话指挥… (回车发送 / Alt+V 语音)"}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") { e.preventDefault(); void submitSteer(); }
            }}
          />
          <button type="button" className="overlay-bar-steer-send" onClick={() => { void submitSteer(); }}>
            {paused ? "发送并继续" : "发送"}
          </button>
          <button type="button" className="overlay-bar-steer-voice" title="语音输入插话 (Alt+V)" aria-label="语音输入插话" onClick={triggerVoice}>
            🎙
          </button>
        </div>
      )}
      {(hint || state.steer_last) && (
        <div className="overlay-bar-steer-hint">
          {hint || (state.steer_last ? `插话记录：${String(state.steer_last).slice(0, 36)}` : "")}
        </div>
      )}
    </div>
  );
}

function isTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

/** 轮询 overlay_state.json 的窗口壳：任务结束后的终态保留 lingerMs 再清空。 */
export function useOverlayState(lingerMs = 2500): OverlayState | null {
  const [state, setState] = useState<OverlayState | null>(null);
  const wasActive = useRef(false);
  const clearTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    let cancelled = false;
    const tick = async () => {
      const next = await readOverlayState();
      if (cancelled || !next) return;
      if (next.active) {
        wasActive.current = true;
        if (clearTimer.current) { clearTimeout(clearTimer.current); clearTimer.current = null; }
        setState(next);
      } else if (wasActive.current) {
        wasActive.current = false;
        setState(next);
        if (clearTimer.current) clearTimeout(clearTimer.current);
        clearTimer.current = setTimeout(() => {
          if (!cancelled) setState(null);
        }, lingerMs);
      }
    };
    void tick();
    const timer = setInterval(() => { void tick(); }, OVERLAY_POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
      if (clearTimer.current) clearTimeout(clearTimer.current);
    };
  }, [lingerMs]);

  return state;
}

/** 状态条窗口壳：不做 show/hide（避免抢焦点），只按 active 切换是否接收鼠标。 */
export function OverlayBar() {
  const state = useOverlayState();
  const active = !!state?.active;
  useEffect(() => {
    if (!isTauri()) return;
    void invoke("overlay_set_interactive", { interactive: active }).catch(() => {});
  }, [active]);

  // 悬浮条快捷键：Alt+V 聚焦插话框并启动语音输入
  useEffect(() => {
    if (!active) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.altKey && !e.ctrlKey && !e.metaKey && e.key.toLowerCase() === "v") {
        e.preventDefault();
        const el = document.querySelector<HTMLInputElement>("[data-testid='overlay-steer-input']");
        el?.focus();
        startVoiceInput({
          onText: (text) => {
            appendToTextControl(el, text);
          },
        });
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active]);

  return (
    <OverlayBarView
      state={state}
      onControl={(action) => { void controlOverlay(action); }}
    />
  );
}

/** 高亮层窗口壳：目标消失后清空，避免残留。 */
export function OverlayHighlightWindow() {
  const state = useOverlayState();
  const target = state?.active ? state.target : null;
  return <OverlayHighlight target={target} />;
}
