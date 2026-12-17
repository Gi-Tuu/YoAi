/** 定稿和历史共用的 Markdown 排版。保留高亮节点，只在复制时提取纯文本。 */
import { memo, useRef, useState, type ReactNode } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";

function CodeBlock({ lang, children }: { lang: string; children: ReactNode }) {
  const block = useRef<HTMLPreElement>(null);
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText((block.current?.textContent ?? "").replace(/\n$/, "")); setCopied(true); setTimeout(() => setCopied(false), 1200); }
    catch { /* 剪贴板不可用时静默 */ }
  };
  return (
    <div className="code-block">
      <div className="code-head">
        <span>{lang || "code"}</span>
        <button onClick={copy}>{copied ? "已复制" : "复制"}</button>
      </div>
      <pre ref={block}>{children}</pre>
    </div>
  );
}

export const Markdown = memo(function Markdown({ text }: { text: string }) {
  return (
    <div className="md-body">
      <ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeHighlight]}
        components={{
          pre({ node, children }) {
            const code = node?.children[0];
            const classes = code?.type === "element" ? code.properties.className : [];
            const lang = /language-([\w+-]+)/.exec(String(classes))?.[1] ?? "";
            return <CodeBlock lang={lang}>{children}</CodeBlock>;
          },
        }}
      >{text}</ReactMarkdown>
    </div>
  );
});
