import { useCallback, useEffect, useState } from "react";
import { Markdown } from "./Markdown";
import { langPreviewKind, openPreviewInBrowser, previewKindOf, readPreviewFile, type PreviewKind } from "../lib/previewFile";
import "./filePreview.css";

/** 纯渲染视图：给定源码/图片数据直接渲染实际画面。 */
export function RenderSurface({ kind, content = "", dataUrl, path }: {
  kind: PreviewKind; content?: string; dataUrl?: string; path?: string;
}) {
  if (kind === "html") {
    return (
      <div className="fp-surface fp-html">
        <iframe
          title={path || "HTML 预览"}
          className="fp-frame"
          sandbox="allow-scripts allow-modals"
          referrerPolicy="no-referrer"
          srcDoc={content || "<!doctype html><html><body style='font:14px sans-serif;padding:20px;color:#666'>空 HTML 文件</body></html>"}
        />
      </div>
    );
  }
  if (kind === "svg") {
    const src = dataUrl || `data:image/svg+xml;charset=utf-8,${encodeURIComponent(content || "<svg xmlns='http://www.w3.org/2000/svg'/>")}`;
    return (
      <div className="fp-surface fp-checker">
        <img className="fp-svg-img" src={src} alt={path || "SVG 预览"} />
      </div>
    );
  }
  if (kind === "image") {
    return (
      <div className="fp-surface fp-checker">
        {dataUrl ? <img className="fp-raster-img" src={dataUrl} alt={path || "图片预览"} /> : <div className="fp-note">图片加载中…</div>}
      </div>
    );
  }
  if (kind === "markdown") {
    return <div className="fp-surface fp-markdown"><Markdown text={content || ""} /></div>;
  }
  return null;
}

/** 磁盘文件预览框：自动通过只读 IPC 拉取最新内容，支持预览/源码切换、手动刷新、浏览器打开。 */
export function FilePreviewBox({ path, fallbackAfter, defaultMode = "preview" }: {
  path: string;
  fallbackAfter?: string;
  defaultMode?: "preview" | "code";
}) {
  const kind = previewKindOf(path);
  const [content, setContent] = useState<string>(fallbackAfter ?? "");
  const [dataUrl, setDataUrl] = useState<string>("");
  const [mode, setMode] = useState<"preview" | "code">(defaultMode);
  const [loading, setLoading] = useState(kind !== "none");
  const [err, setErr] = useState("");
  const [note, setNote] = useState("");

  const load = useCallback(() => {
    if (kind === "none") { setLoading(false); return; }
    let live = true;
    setLoading(true);
    setErr("");
    readPreviewFile(path)
      .then((res) => {
        if (!live) return;
        if (res.content !== undefined) setContent(res.content);
        if (res.dataUrl !== undefined) setDataUrl(res.dataUrl);
        setLoading(false);
      })
      .catch((e: unknown) => {
        if (!live) return;
        setLoading(false);
        // 读取失败时若有新建产物的 after 快照则降级用它渲染
        if (fallbackAfter != null && kind !== "image") {
          setContent(fallbackAfter);
          setNote("磁盘读取受限，已使用本次改动快照");
        } else {
          setErr(e instanceof Error ? e.message : String(e));
        }
      });
    return () => { live = false; };
  }, [path, kind, fallbackAfter]);

  useEffect(() => load(), [load]);

  const openExternal = async () => {
    setNote("");
    const ok = await openPreviewInBrowser(path);
    if (!ok) setNote("浏览器打开失败（文件可能不在本机或已被移动）");
  };

  return (
    <div className="fp-box" onPointerDown={(e) => e.stopPropagation()} onClick={(e) => e.stopPropagation()}>
      <div className="fp-toolbar">
        <div className="fp-tabs" role="tablist">
          <button role="tab" aria-selected={mode === "preview"} data-active={mode === "preview"} onClick={() => setMode("preview")}>效果预览</button>
          {kind !== "image" && <button role="tab" aria-selected={mode === "code"} data-active={mode === "code"} onClick={() => setMode("code")}>源码</button>}
        </div>
        <div className="fp-tools">
          {note && <span className="fp-note-inline">{note}</span>}
          <button onClick={() => load()} title="重新读取磁盘最新文件">刷新</button>
          <button onClick={openExternal} title="在系统浏览器/默认程序中全屏打开">浏览器打开 ↗</button>
        </div>
      </div>
      <div className="fp-body">
        {err && !content && !dataUrl && <div className="fp-error">{err}</div>}
        {mode === "preview" && (kind !== "none" ? (
          loading && !content && !dataUrl ? <div className="fp-note">正在读取最新文件…</div>
            : <RenderSurface kind={kind} content={content} dataUrl={dataUrl} path={path} />
        ) : (
          <pre className="fp-code">{content || fallbackAfter || "（无源码文本）"}</pre>
        ))}
        {mode === "code" && <pre className="fp-code">{content || fallbackAfter || "（无源码文本）"}</pre>}
      </div>
    </div>
  );
}

export { langPreviewKind };
