import { createPortal } from "react-dom";
/** 定稿和历史共用的 Markdown 排版。保留高亮节点，只在复制时提取纯文本。 */
import { memo, useLayoutEffect, useMemo, useRef, useState, type ComponentProps, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlightCached from "../lib/rehypeHighlightCached";

import { langPreviewKind } from "../lib/previewFile";
import { cleanProtocolMarkup } from "../lib/cleanToolMarkup";
import { useStickyHeaderClip } from "../lib/useStickyHeaderClip";
import { RenderSurface } from "./FileRenderPreview";
import { fileType } from "./diffLines";

function extractText(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractText).join("");
  if (node && typeof node === "object" && "props" in node) {
    const ch = (node as { props?: { children?: ReactNode } }).props?.children;
    return extractText(ch);
  }
  return "";
}

function CodeBlock({ lang, children }: { lang: string; children: ReactNode }) {
  const block = useRef<HTMLPreElement>(null);
  const headRef = useRef<HTMLDivElement>(null);
  const [copied, setCopied] = useState(false);
  const [wrap,setWrap]=useState(false);
  const [fold,setFold]=useState(false);
  const [fullH,setFullH]=useState(false);
  // children 引用在组件内部状态（折叠/换行/全高/复制）切换时保持不变，memo 避免重扫高亮节点树
  const { raw, firstLine, isLong } = useMemo(() => {
    const text = extractText(children).replace(/\n$/, "");
    const nl = text.indexOf("\n");
    const head = nl < 0 ? text : text.slice(0, nl);
    let breaks = 0;
    for (let i = 0; i < text.length; i++) if (text.charCodeAt(i) === 10) breaks++;
    return { raw: text, firstLine: head, isLong: breaks > 12 };
  }, [children]);
  const kind = langPreviewKind(lang, raw);
  const [mode, setMode] = useState<"code" | "preview">("code");
  useStickyHeaderClip(headRef, block, mode === "code" && !fold);
  const ft = fileType(lang ? `x.${lang}` : "x.txt");
  const nameMatch = /^(?:\s*(?:#|\/\/|<!--|--)\s*)([\w./\\-]+\.[A-Za-z]{1,6})\s*(?:-->)?$/.exec(firstLine);
  const label = nameMatch?.[1] || (kind === "svg" ? "SVG 矢量图" : kind === "html" ? "HTML 页面" : lang || "code");
  const copy = async () => {
    try { await navigator.clipboard.writeText(raw || (block.current?.textContent ?? "").replace(/\n$/, "")); setCopied(true); setTimeout(() => setCopied(false), 1200); }
    catch { /* 剪贴板不可用时静默 */ }
  };
  return (
    <div className="code-block" data-mode={mode}>
      <div className="code-head" ref={headRef}>
        <span className="code-title" title={nameMatch?.[1] || label}>
          <i className="code-badge" style={ft.color ? { background: `${ft.color}26`, color: ft.color, borderColor: `${ft.color}55` } : undefined}>{kind === "html" ? "HTML" : kind === "svg" ? "SVG" : ft.badge}</i>
          <b>{label}</b>
        </span>
        <span className="code-actions">
          {kind !== "none" && (
            <button className="code-preview-btn" aria-pressed={mode === "preview"} title={mode === "preview" ? "返回源代码" : "查看实际渲染效果"} onClick={() => { setFold(false); setMode(mode === "preview" ? "code" : "preview"); }}>
              {mode === "preview" ? "源码" : "预览"}
            </button>
          )}
          {isLong && mode === "code" && !fold && (
            <button className="code-icon-btn" aria-label={fullH ? "限高" : "全高"} title={fullH ? "恢复限高滚动" : "展开完整代码高度"} aria-pressed={fullH} onClick={() => setFullH(!fullH)}>
              <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2v12M4.5 5.5 8 2l3.5 3.5M4.5 10.5 8 14l3.5-3.5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/></svg>
            </button>
          )}
          {mode === "code" && <button className="code-icon-btn" aria-label="换行" title="自动换行" aria-pressed={wrap} onClick={()=>setWrap(!wrap)}>
            <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 4h8.5a2.5 2.5 0 010 5H5m0 0 2.2-2.2M5 9l2.2 2.2" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/></svg>
          </button>}
          {mode === "code" && <button className="code-icon-btn" aria-label={fold ? "展开" : "折叠"} title={fold ? "展开代码" : "折叠代码"} aria-expanded={!fold} onClick={()=>setFold(!fold)}>
            <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" style={{transform: fold ? "rotate(180deg)" : undefined}}><path d="m4 10 4-4 4 4" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/></svg>
          </button>}
          <button className="code-icon-btn" aria-label={copied ? "已复制" : "复制"} title={copied ? "已复制" : "复制代码"} data-copied={copied} onClick={copy}>
            {copied
              ? <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="m3.5 8.5 3 3 6-6.5" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"/></svg>
              : <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><rect x="5.5" y="5.5" width="7.5" height="8" rx="1.5" fill="none" stroke="currentColor" strokeWidth="1.4"/><path d="M10.5 5.5V4a1.5 1.5 0 00-1.5-1.5H4A1.5 1.5 0 002.5 4v5A1.5 1.5 0 004 10.5h1.5" fill="none" stroke="currentColor" strokeWidth="1.4"/></svg>}
          </button>
        </span>
      </div>
      {mode === "preview" && kind !== "none" ? (
        <RenderSurface kind={kind} content={raw} path={label} />
      ) : (
        <pre ref={block} hidden={fold} data-wrap={wrap} data-fullh={fullH}>{children}</pre>
      )}
    </div>
  );
}

function LinkPreview({href,title,children}:{href?:string;title?:string;children?:ReactNode}){
  const [at,place]=useState<DOMRect|null>(null);
  useLayoutEffect(()=>{
    if(!at)return;
    const hide=()=>place(null);
    window.addEventListener("scroll",hide,true);
    window.addEventListener("resize",hide);
    return ()=>{window.removeEventListener("scroll",hide,true);window.removeEventListener("resize",hide)};
  },[at]);
  return <a href={href} onPointerEnter={e=>place(e.currentTarget.getBoundingClientRect())}
    onFocus={e=>place(e.currentTarget.getBoundingClientRect())} onBlur={()=>place(null)}
    onKeyDown={e=>{if(e.key==="Escape")place(null)}} onPointerLeave={()=>place(null)}>
    {children}
    {at&&href&&createPortal(<span className="read-url" role="tooltip"
      style={{left:Math.max(8,Math.min(at.left,innerWidth-328)),...(at.top>110?{bottom:innerHeight-at.top+6}:{top:at.bottom+6})}}>
      {title&&<strong>{title}<br/></strong>}{href}</span>,document.body)}
  </a>;
}

type MdComponents = NonNullable<ComponentProps<typeof ReactMarkdown>["components"]>;

// 插件与渲染组件引用保持模块级恒定：避免每次渲染重建 img/a/table/pre 函数类型，
// 否则 React 会把代码块、表格、链接整棵 DOM 拆毁重挂载（内部状态也会丢）。
const MD_REMARK_PLUGINS = [remarkGfm];
const MD_REHYPE_PLUGINS = [rehypeHighlightCached];

function buildMdComponents(local: boolean): MdComponents {
  return {
    img({src,alt,title}){
      return local?<span>{alt||"图片"}</span>:<img src={src} alt={alt} title={title}/>;
    },
    a({href,children,title}){
      if(local)return <span title={href}>{children}</span>;
      return <LinkPreview href={href} title={title}>{children}</LinkPreview>;
    },
    table({children}){
      return <div className="read-table"><table onPointerOver={e=>{
        const cell=(e.target as HTMLElement).closest("td,th");
        if(!(cell instanceof HTMLTableCellElement))return;
        const table=e.currentTarget;
        if(table.dataset.col===String(cell.cellIndex))return;
        table.dataset.col=String(cell.cellIndex);
        for(const row of Array.from(table.rows)){
          row.querySelector(".column-lit")?.classList.remove("column-lit");
          row.cells[cell.cellIndex]?.classList.add("column-lit");
        }
      }}>{children}</table></div>;
    },
    pre({ node, children }) {
      const code = node?.children[0];
      const classes = code?.type === "element" ? code.properties.className : [];
      const lang = /language-([\w+-]+)/.exec(String(classes))?.[1] ?? "";
      return <CodeBlock lang={lang}>{children}</CodeBlock>;
    },
  };
}

const MD_COMPONENTS_NORMAL = buildMdComponents(false);
const MD_COMPONENTS_LOCAL = buildMdComponents(true);

export const Markdown = memo(function Markdown({ text,local=false }: { text: string;local?:boolean }) {
  return (
    <div className="reading">
      <div className="md-body">
      <ReactMarkdown remarkPlugins={MD_REMARK_PLUGINS} rehypePlugins={MD_REHYPE_PLUGINS}
        components={local ? MD_COMPONENTS_LOCAL : MD_COMPONENTS_NORMAL}
      >{cleanProtocolMarkup(text)}</ReactMarkdown>
      </div>
    </div>
  );
});
