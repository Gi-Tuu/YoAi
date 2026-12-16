import { useEffect, useRef, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";

const HOVER_OPEN_DELAY = 260;

/** 右上角单圆球窗口控制：
 *  - 左键点击圆球：进入悬浮窗（缩成小窗），不是关闭
 *  - 指针停留片刻：圆球顺滑形变为竖向椭圆胶囊，露出 ×（关闭到后台）/ □（放大·缩小）/ -（最小化）
 *  - 悬停展开留一小段延迟，避免指针一扫过来就挡住圆球的点击入口
 */
export function WindowControls({ onError, onFloat, disabled = false }: {
  onError: (message: string) => void;
  onFloat: () => void;
  disabled?: boolean;
}) {
  const [maximized, setMaximized] = useState(false);
  const [open, setOpen] = useState(false);
  const hoverTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!("__TAURI_INTERNALS__" in window)) return;
    const native = getCurrentWindow();
    let alive = true;
    const sync = async () => {
      const value = await native.isMaximized();
      if (alive) setMaximized(value);
    };
    const report = (error: unknown) => {
      if (alive) onError(String(error));
    };
    void sync().catch(report);
    const unlisten = native.onResized(() => { void sync().catch(report); });
    void unlisten.catch(report);
    return () => {
      alive = false;
      void unlisten.then((off) => off()).catch(() => {});
    };
  }, [onError]);

  const clearHoverTimer = () => {
    if (hoverTimerRef.current) {
      clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = null;
    }
  };
  useEffect(() => () => clearHoverTimer(), []);

  const run = async (action: "hide" | "minimize" | "toggleMaximize") => {
    try {
      const native = getCurrentWindow();
      if (action === "hide") {
        setOpen(false);
        await native.hide();
        return;
      }
      await native[action]();
      if (action === "toggleMaximize") setMaximized(await native.isMaximized());
    } catch (error) {
      onError(String(error));
    }
  };
  const sizeLabel = maximized ? "还原窗口" : "最大化";

  return (
    <div className={`window-controls${open ? " open" : ""}`}
         aria-label="窗口控制"
         onMouseEnter={() => {
           if (disabled || open) return;
           clearHoverTimer();
           hoverTimerRef.current = setTimeout(() => {
             hoverTimerRef.current = null;
             setOpen(true);
           }, HOVER_OPEN_DELAY);
         }}
         onMouseLeave={() => {
           clearHoverTimer();
           setOpen(false);
         }}>
      <button type="button" className="window-orb-hit" tabIndex={open ? -1 : 0}
              aria-hidden={open} disabled={disabled}
              title="进入悬浮窗（点击）· 悬停展开窗口控制"
              aria-label="进入悬浮窗" aria-haspopup="true" aria-expanded={open}
              onClick={() => {
                clearHoverTimer();
                setOpen(false);
                onFloat();
              }} />
      <div className="window-orb-actions" aria-hidden={!open}>
        <button type="button" className="orb-action close" title="关闭到后台（保留运行）"
                aria-label="关闭到后台" onClick={() => void run("hide")}>×</button>
        <button type="button" className="orb-action maximize" title={sizeLabel}
                aria-label={sizeLabel} onClick={() => void run("toggleMaximize")}>□</button>
        <button type="button" className="orb-action minimize" title="最小化"
                aria-label="最小化" onClick={() => void run("minimize")}>-</button>
      </div>
    </div>
  );
}