import { createPortal } from "react-dom";
/** 定稿和历史共用的 Markdown 排版。保留高亮节点，只在复制时提取纯文本。 */
import { memo, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";

function CodeBlock({ lang, children }: { lang: string; children: ReactNode }) {
  const block = useRef<HTMLPreElement>(null);
  const [copied, setCopied] = useState(false);
  const [wrap,setWrap]=useState(false);
  const [fold,setFold]=useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText((block.current?.textContent ?? "").replace(/\n$/, "")); setCopied(true); setTimeout(() => setCopied(false), 1200); }
    catch { /* 剪贴板不可用时静默 */ }
  };
  return (
    <div className="code-block">
      <div className="code-head">
        <span>{lang || "code"}</span>
        <button aria-pressed={wrap} onClick={()=>setWrap(!wrap)}>换行</button>
        <button aria-expanded={!fold} onClick={()=>setFold(!fold)}>{fold?"展开":"折叠"}</button>
        <button data-copied={copied} onClick={copy}>{copied ? "已复制" : "复制"}</button>
      </div>
      <pre ref={block} hidden={fold} data-wrap={wrap}>{children}</pre>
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

export const Markdown = memo(function Markdown({ text,local=false }: { text: string;local?:boolean }) {
  return (
    <div className="reading">
      <div className="md-body">
      <ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeHighlight]}
        components={{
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
        }}
      >{text}</ReactMarkdown>
      </div>
    </div>
  );
});
