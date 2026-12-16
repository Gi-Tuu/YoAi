import { useEffect, useRef, useState } from "react";
import {
  OVERLAY_POLL_MS,
  OverlayAction,
  OverlayState,
  OverlayTarget,
  controlOverlay,
  overlayStatusLabel,
  readOverlayState,
  toCssPoint,
} from "../lib/overlay";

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

/** 纯展示：底部任务状态条。 */
export function OverlayBarView({
  state,
  onControl,
}: {
  state: OverlayState | null;
  onControl: (action: OverlayAction) => void;
}) {
  if (!state) return null;
  const status = state.status || "running";
  const paused = status === "paused";
  const active = state.active;
  const step = state.step ?? 0;
  const max = state.max_steps ?? 0;
  const detail = state.status === "running"
    ? (state.message || state.thought || state.goal || "")
    : (state.summary || state.message || state.goal || "");
  return (
    <div className={`overlay-bar overlay-bar--${status}`} data-testid="overlay-bar">
      <div className="overlay-bar-head">
        <span className="overlay-bar-dot" />
        <span className="overlay-bar-status">{overlayStatusLabel(state)}</span>
        {active && max > 0 && (
          <span className="overlay-bar-step">第 {step}/{max} 步</span>
        )}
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
      {detail && <div className="overlay-bar-detail">{String(detail).slice(0, 80)}</div>}
    </div>
  );
}

function isTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

/** 轮询 overlay_state.json 的窗口壳：按 active 自动显隐窗口，失活后保留 2.5s 展示结果。 */
export function useOverlayState(lingerMs = 2500): OverlayState | null {
  const [state, setState] = useState<OverlayState | null>(null);
  const wasActive = useRef(false);
  const hideTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [shown, setShown] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const tick = async () => {
      const next = await readOverlayState();
      if (cancelled) return;
      setState(next);
      const active = !!next?.active;
      if (active) {
        wasActive.current = true;
        if (hideTimer.current) { clearTimeout(hideTimer.current); hideTimer.current = null; }
        setShown(true);
      } else if (wasActive.current) {
        wasActive.current = false;
        if (hideTimer.current) clearTimeout(hideTimer.current);
        hideTimer.current = setTimeout(() => {
          if (!cancelled) setShown(false);
        }, lingerMs);
      }
    };
    void tick();
    const timer = setInterval(() => { void tick(); }, OVERLAY_POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
      if (hideTimer.current) clearTimeout(hideTimer.current);
    };
  }, [lingerMs]);

  useEffect(() => {
    if (!isTauri()) return;
    void (async () => {
      try {
        const { getCurrentWindow } = await import("@tauri-apps/api/window");
        const win = getCurrentWindow();
        if (shown) await win.show();
        else await win.hide();
      } catch { /* 非 Tauri 或权限不足时忽略 */ }
    })();
  }, [shown]);

  return state;
}

/** 状态条窗口壳。 */
export function OverlayBar() {
  const state = useOverlayState();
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