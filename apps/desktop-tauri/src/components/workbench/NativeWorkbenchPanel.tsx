import { useEffect, useMemo, useRef } from "react";
import { ipc } from "../../lib/ipc";
import type { RuntimeMsg } from "../../types/ipc";

export type NativeWorkbenchView = "traffic" | "notes" | "keys" | "memos";

interface ApiBridgeReq {
  source?: string;
  kind?: string;
  reqId?: string;
  method?: string;
  path?: string;
  body?: string | null;
}

interface ApiBridgeRes {
  status?: number;
  data?: unknown;
  ctype?: string;
  b64?: string;
}

function currentTheme(): "dark" | "light" {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

/**
 * 原版工作台界面容器：
 * - 直接加载 Vite 打包进应用的本地同源静态页 `/workbench/...`（无 HTTP 端口、无桥进程）；
 * - 拦截 iframe 内原版 fetch('/api/...') 发来的 postMessage，转交主 runtime 的
 *   `workbench.request` (op="api") 与智能体工具共用同一 WorkbenchStore；
 * - 同步主界面亮暗主题，并转发 `workbench.changed` 让智能体的修改实时反映到界面。
 */
export function NativeWorkbenchPanel({ view }: { view: NativeWorkbenchView }) {
  const frameRef = useRef<HTMLIFrameElement | null>(null);

  const src = useMemo(() => {
    const t = currentTheme();
    if (view === "notes") return `/workbench/notes.html?theme=${t}`;
    return `/workbench/index.html?view=${view}&theme=${t}#/${view}`;
  }, [view]);

  useEffect(() => {
    const postToFrame = (msg: Record<string, unknown>) => {
      const win = frameRef.current?.contentWindow;
      if (win) win.postMessage(msg, window.location.origin);
    };

    const onMessage = (ev: MessageEvent) => {
      const frameWin = frameRef.current?.contentWindow;
      if (!frameWin || ev.source !== frameWin) return;
      if (ev.origin && window.location.origin && ev.origin !== window.location.origin) return;
      const d = ev.data as ApiBridgeReq | null;
      if (!d || d.source !== "yoai-native-wb" || d.kind !== "api" || !d.reqId) return;
      const reqId = d.reqId;
      const method = String(d.method || "GET");
      const path = String(d.path || "/");
      const body = d.body ?? null;
      void ipc
        .workbenchRequest<ApiBridgeRes>("api", { method, path, body }, 300000)
        .then((res) => {
          postToFrame({ source: "yoai-native-wb", kind: "api-res", reqId, result: res });
        })
        .catch((err: unknown) => {
          const message = err instanceof Error ? err.message : String(err);
          postToFrame({
            source: "yoai-native-wb",
            kind: "api-res",
            reqId,
            result: { status: 502, data: { error: message } },
          });
        });
    };

    window.addEventListener("message", onMessage);

    const offIpc = ipc.onMessage((m: RuntimeMsg) => {
      if (m.type === "workbench.changed") {
        const scope = String((m as { scope?: unknown }).scope || "");
        if (scope === view) {
          postToFrame({ type: "yoai-wb-changed", scope });
        }
      }
    });

    const mo = new MutationObserver(() => {
      postToFrame({ type: "yoai-theme", theme: currentTheme() });
    });
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });

    return () => {
      window.removeEventListener("message", onMessage);
      offIpc();
      mo.disconnect();
    };
  }, [view]);

  const titles: Record<NativeWorkbenchView, string> = {
    traffic: "流量",
    notes: "便利贴",
    keys: "钥匙",
    memos: "备忘",
  };

  return (
    <div
      className="workbench-embed wb-native-host"
      data-view={view}
      style={{
        flex: "1 1 auto",
        width: "100%",
        height: "100%",
        minHeight: 0,
        minWidth: 0,
        display: "flex",
        flexDirection: "column",
        overflow: "hidden",
      }}
    >
      <iframe
        ref={frameRef}
        className="workbench-frame wb-native-frame"
        title={titles[view]}
        src={src}
        onLoad={() => {
          frameRef.current?.contentWindow?.postMessage(
            { type: "yoai-theme", theme: currentTheme() },
            window.location.origin,
          );
        }}
        style={{
          flex: "1 1 auto",
          width: "100%",
          height: "100%",
          minHeight: 0,
          minWidth: 0,
          border: 0,
          display: "block",
          background: "transparent",
        }}
      />
    </div>
  );
}
