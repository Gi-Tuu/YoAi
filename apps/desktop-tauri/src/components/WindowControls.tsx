import { useEffect, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";

/** 右上角单圆球窗口控制：
 *  - 左键点击圆球：隐藏前台窗口但保留后台进程（运行时继续跑）
 *  - 指针悬停：圆球顺滑形变为竖向椭圆胶囊，露出 ×（关闭到后台）/ □（放大·缩小）/ -（最小化）
 */
export function WindowControls({ onError }: { onError: (message: string) => void }) {
  const [maximized, setMaximized] = useState(false);
  const [open, setOpen] = useState(false);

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
         onMouseEnter={() => setOpen(true)}
         onMouseLeave={() => setOpen(false)}>
      <button type="button" className="window-orb-hit" tabIndex={open ? -1 : 0}
              aria-hidden={open}
              title="关闭前台（后台继续运行）· 悬停展开窗口控制"
              aria-label="关闭前台并保留后台" aria-haspopup="true" aria-expanded={open}
              onClick={() => void run("hide")} />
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