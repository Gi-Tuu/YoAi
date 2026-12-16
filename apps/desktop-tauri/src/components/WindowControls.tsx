import { useEffect, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";

/** 右上角单圆球窗口控制：
 *  - 左键点击：关闭前台窗口但保留后台进程（隐藏到托盘，运行时继续跑）
 *  - 指针悬停：圆球拉下一列操作：关闭（到后台）/ 放大·缩小 / 最小化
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
  const sizeText = maximized ? "缩小" : "放大";

  return (
    <div className={`window-controls${open ? " open" : ""}`}
         aria-label="窗口控制"
         onMouseEnter={() => setOpen(true)}
         onMouseLeave={() => setOpen(false)}>
      <button type="button" className="window-orb" title="关闭前台（后台继续运行）· 悬停展开窗口控制"
              aria-label="关闭前台并保留后台" aria-haspopup="true" aria-expanded={open}
              onClick={() => void run("hide")} />
      <div className="window-control-column" aria-label="窗口操作" aria-hidden={!open}>
        <button type="button" className="window-control close" title="关闭到后台（保留运行）"
                aria-label="关闭到后台" onClick={() => void run("hide")}>
          <span>关闭</span>
        </button>
        <button type="button" className="window-control maximize" title={sizeLabel}
                aria-label={sizeLabel} onClick={() => void run("toggleMaximize")}>
          <span>{sizeText}</span>
        </button>
        <button type="button" className="window-control minimize" title="最小化"
                aria-label="最小化" onClick={() => void run("minimize")}>
          <span>最小化</span>
        </button>
      </div>
    </div>
  );
}