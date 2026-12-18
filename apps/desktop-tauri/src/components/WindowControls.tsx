import { gatherWindow } from "../lib/windowMotion";
import { useEffect, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";

/** 右上角窗口控制：默认只露一颗红球，悬停/聚焦时平滑形变为竖向胶囊：
 *  - 顶部红色圆球：点击进入悬浮窗
 *  - 展开后竖排 ×（关闭到后台）/ □（放大·缩小）/ -（最小化）
 */
export function WindowControls({ onError, onFloat, disabled = false }: {
  onError: (message: string) => void;
  onFloat: () => void;
  disabled?: boolean;
}) {
  const [maximized, setMaximized] = useState(false);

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
        await gatherWindow(() => native.hide());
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
    <div className="window-controls" aria-label="窗口控制">
      <button type="button" className="window-orb-hit" disabled={disabled}
              title="进入悬浮窗" aria-label="进入悬浮窗"
              onClick={onFloat} />
      <div className="window-orb-actions">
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