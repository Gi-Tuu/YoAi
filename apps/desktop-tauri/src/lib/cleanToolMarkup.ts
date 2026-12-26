/**
 * 清理模型正文里漏出的私有工具调用协议标记（如 dots_function_call 块）。
 * 只清理普通正文段落，不碰 ``` 代码围栏内的内容（这类东西顶多出现在代码块里）。
 */
const BLOCK_OPEN = "<dots_function_call>";
const BLOCK_CLOSE = "<" + "/" + "dots_function_call>";
const INVOKE_CLOSE = "<" + "/" + "invoke>";
const PARAM_CLOSE = "<" + "/" + "parameter>";

export function cleanProtocolMarkup(markdown: string): string {
  const text = String(markdown || "");
  if (!text.includes("dots_function_call")) return text;

  const fullBlockRe = new RegExp(
    BLOCK_OPEN.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") +
      "[\\s\\S]*?" +
      BLOCK_CLOSE.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"),
    "g",
  );
  const openTailRe = new RegExp(
    "<dots_function_call>[\\s\\S]*$",
  );

  const parts = text.split("```");
  for (let i = 0; i < parts.length; i += 2) {
    let seg = parts[i] ?? "";
    if (!seg.includes("dots_function_call")) continue;
    seg = seg.replace(fullBlockRe, " ");
    if (seg.includes(BLOCK_OPEN)) seg = seg.replace(openTailRe, "");
    seg = seg.split(INVOKE_CLOSE).join("");
    seg = seg.split(PARAM_CLOSE).join("");
    seg = seg.split(BLOCK_CLOSE).join("");
    seg = seg.replace(/\n{3,}/g, "\n\n");
    parts[i] = seg;
  }
  const joined = parts.join("```").trim();
  if (joined) return joined;
  return "（本轮工具调用格式异常，代码内容已省略；可回复「重试」让我继续完成）";
}
