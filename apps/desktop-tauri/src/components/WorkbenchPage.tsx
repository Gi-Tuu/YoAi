import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";

export type WorkbenchView = "traffic" | "notes" | "keys" | "memos";

let workbenchBasePromise: Promise<string> | null = null;
function loadWorkbenchBase(): Promise<string> {
  if (!workbenchBasePromise) {
    workbenchBasePromise = invoke<string>("workbench_url").catch((err) => {
      workbenchBasePromise = null;
      throw err;
    });
  }
  return workbenchBasePromise;
}

const LABELS: Record<WorkbenchView, string> = {
  traffic: "流量",
  notes: "便利贴",
  keys: "钥匙",
  memos: "备忘",
};

/** 私人工作台内嵌页主体，可放进全页或右侧小窗里。 */
export function WorkbenchEmbed({ view, dark }: { view: WorkbenchView; dark: boolean }) {
  const [base, setBase] = useState("");
  const [error, setError] = useState("");
  const frameRef = useRef<HTMLIFrameElement>(null);

  useEffect(() => {
    let alive = true;
    if (!("__TAURI_INTERNALS__" in window)) {
      setError("私人工作台需要在桌面端中打开");
      return;
    }
    loadWorkbenchBase()
      .then((url) => { if (alive) setBase(url); })
      .catch((err) => { if (alive) setError(String(err)); });
    return () => { alive = false; };
  }, []);

  const theme = dark ? "dark" : "light";
  // Keep the document and unsaved input alive across theme changes.
  const initialTheme = useRef(theme);
  const pushTheme = () => {
    frameRef.current?.contentWindow?.postMessage({ type: "yoai-theme", theme }, "*");
  };

  useEffect(() => {
    if (base) pushTheme();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base, dark]);
  const src = base ? `${base}/embed?theme=${initialTheme.current}&view=${view}#/${view}` : "";

  return (
    <div className="workbench-embed" aria-label={`私人工作台 · ${LABELS[view]}`}>
      {error ? (
        <div className="workbench-state error" role="alert">{error}</div>
      ) : !base ? (
        <div className="workbench-state">正在打开{LABELS[view]}…</div>
      ) : (
        <iframe key={view} ref={frameRef} className="workbench-frame"
                title={`私人工作台 · ${LABELS[view]}`} src={src} onLoad={pushTheme} />
      )}
    </div>
  );
}

/** 整页形态（保留给独立页面使用）。 */
export function WorkbenchPage({ view, dark }: { view: WorkbenchView; dark: boolean }) {
  return (
    <section className="workbench-page" aria-label={`私人工作台 · ${LABELS[view]}`}>
      <WorkbenchEmbed view={view} dark={dark} />
    </section>
  );
}