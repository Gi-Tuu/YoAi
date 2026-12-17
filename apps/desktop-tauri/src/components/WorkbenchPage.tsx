import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";

export type WorkbenchView = "traffic" | "notes" | "quota" | "keys" | "memos";

const LABELS: Record<WorkbenchView, string> = {
  traffic: "流量",
  notes: "便利贴",
  quota: "额度",
  keys: "钥匙",
  memos: "备忘",
};

/** 私人工作台内嵌页：复用工作台本地服务，只显示 流量/便利贴/额度/钥匙/备忘 五个模块。 */
export function WorkbenchPage({ view, dark }: { view: WorkbenchView; dark: boolean }) {
  const [base, setBase] = useState("");
  const [error, setError] = useState("");
  const frameRef = useRef<HTMLIFrameElement>(null);

  useEffect(() => {
    let alive = true;
    if (!("__TAURI_INTERNALS__" in window)) {
      setError("私人工作台需要在桌面端中打开");
      return;
    }
    invoke<string>("workbench_url")
      .then((url) => { if (alive) setBase(url); })
      .catch((err) => { if (alive) setError(String(err)); });
    return () => { alive = false; };
  }, []);

  const theme = dark ? "dark" : "light";
  const pushTheme = () => {
    frameRef.current?.contentWindow?.postMessage({ type: "yoai-theme", theme }, "*");
  };

  useEffect(() => {
    if (base) pushTheme();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base, dark]);
  const src = base ? `${base}/embed?theme=${theme}&view=${view}#/${view}` : "";

  return (
    <section className="workbench-page" aria-label={`私人工作台 · ${LABELS[view]}`}>
      {error ? (
        <div className="workbench-state error" role="alert">{error}</div>
      ) : !base ? (
        <div className="workbench-state">正在打开私人工作台…</div>
      ) : (
        <iframe key={view} ref={frameRef} className="workbench-frame"
                title={`私人工作台 · ${LABELS[view]}`} src={src} onLoad={pushTheme} />
      )}
    </section>
  );
}