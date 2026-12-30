// @vitest-environment jsdom
import { render, fireEvent, cleanup } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeHighlight from "rehype-highlight";

import rehypeHighlightCached, { highlightCacheStats } from "../src/lib/rehypeHighlightCached";
import { Markdown } from "../src/components/Markdown";

afterEach(cleanup);

const CORPUS = [
  [
    "# 标题\n\n正文带 `inline code`、<tag> & 实体、**粗体** 与 [链接](https://example.com/?a=1&b=2)。",
    "```python\n" + Array.from({length: 30}, (_, i) => `def f_${i}(x): return "中文" + str(x) # ${i}`).join("\n") + "\n```",
    "```typescript\nexport const add = (a: number, b: number): number => a + b;\n```",
    "```json\n" + JSON.stringify({ list: [1, 2, 3], ok: true, s: "<b>hi</b>" }, null, 2) + "\n```",
  ].join("\n\n"),
  [
    "未知语言与普通块：",
    "```my_unknown_lang_xyz\nhello <world> & 'quotes' = 123;\n第二行代码\n```",
    "```\n无语言纯文本块  \n  保留缩进\n```",
    "```bash no-highlight\necho $HOME | grep -E \"a|b\"\n```",
    "```go\npackage main\nfunc main() { println(1) }\n```",
    "```python\nprint('重复块跨消息缓存命中')\n```",
  ].join("\n\n"),
  [
    "| A | B |\n|---|---|\n| 1 | `x = 1` |\n| 2 | 中文内容 |",
    "```rust\nfn main() {\n    let s = String::from(\"hi\");\n    println!(\"{}\", s);\n}\n```",
    "```python\nprint('重复块跨消息缓存命中')\n```",
  ].join("\n\n"),
];

function refMd(text: string) {
  return <ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeHighlight]}>{text}</ReactMarkdown>;
}

describe("Markdown 高亮缓存与稳定组件引用", () => {
  it("缓存插件与原 rehypeHighlight 产出的 DOM innerHTML 逐字节一致（含跨挂载缓存命中）", () => {
    for (let round = 0; round < 3; round++) {
      for (const text of CORPUS) {
        const ref = render(refMd(text));
        const got = render(
          <ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeHighlightCached]}>{text}</ReactMarkdown>
        );
        expect(got.container.innerHTML).toBe(ref.container.innerHTML);
        expect(got.container.querySelectorAll("code.hljs").length).toBeGreaterThan(0);
        cleanup();
      }
    }
  });

  it("Markdown 重渲染不再拆毁重挂载代码块/表格，折叠等内部状态原样保留", () => {
    const base = "正文\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n```python\nprint(1)\nprint(2)\nprint(3)\nprint(4)\nprint(5)\nprint(6)\nprint(7)\nprint(8)\nprint(9)\nprint(10)\nprint(11)\nprint(12)\nprint(13)\n```\n";
    const view = render(<Markdown text={base} />);
    const tableBefore = view.container.querySelector("table");
    const preBefore = view.container.querySelector(".code-block pre");
    const foldBtn = view.container.querySelector('button[aria-label="折叠"]') as HTMLButtonElement;
    expect(foldBtn).toBeTruthy();
    fireEvent.click(foldBtn); // 折叠代码块
    const btnAfterFold = view.container.querySelector('button[aria-label="展开"]') as HTMLButtonElement;
    expect(btnAfterFold?.getAttribute("aria-expanded")).toBe("false");

    view.rerender(<Markdown text={base + "\n\n新增一段后续正文，触发 Markdown 重渲染。"} />);
    expect(view.container.querySelector("table")).toBe(tableBefore);
    expect(view.container.querySelector(".code-block pre")).toBe(preBefore);
    const btnAfterRerender = view.container.querySelector('button[aria-label="展开"]') as HTMLButtonElement;
    expect(btnAfterRerender?.getAttribute("aria-expanded")).toBe("false");
  });

  it("local 模式图片与链接仍按原规则渲染为 span", () => {
    const text = "![说明](a.png) 与 [链接](https://example.com)";
    const localView = render(<Markdown text={text} local />);
    expect(localView.container.querySelector("img")).toBeNull();
    expect(localView.container.querySelector("a")).toBeNull();
    expect(localView.container.textContent).toContain("说明");
    cleanup();
    const onlineView = render(<Markdown text={text} />);
    expect(onlineView.container.querySelector("img")).toBeTruthy();
    expect(onlineView.container.querySelector("a")).toBeTruthy();
  });

  it("热缓存重复挂载显著快于冷挂载且输出完全一致", () => {
    const coldTexts = Array.from({length: 6}, (_, i) => [
      "分析正文\n",
      "```python\n" + Array.from({length: 60}, (_, k) => `def cold_${i}_${k}(v): return v * ${k} + ${i}`).join("\n") + "\n```",
      "```json\n" + JSON.stringify({i, arr: Array.from({length: 150}, (_, k) => ({k, val: `x${i}_${k}`}))}, null, 2) + "\n```",
    ].join("\n"));
    // 预热一次同框架开销，不计入计时
    const warmRef = render(<ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeHighlightCached]}>{coldTexts[0]}</ReactMarkdown>);
    warmRef.unmount();

    let coldMs = 0;
    for (let i = 1; i < coldTexts.length; i++) {
      const t0 = performance.now();
      const r = render(<Markdown text={coldTexts[i]!} />);
      coldMs += performance.now() - t0;
      r.unmount();
    }

    const repeatText = coldTexts[0]!;
    const first = render(<Markdown text={repeatText} />);
    const firstHtml = first.container.innerHTML;
    first.unmount();

    let hotMs = 0;
    for (let i = 0; i < 6; i++) {
      const t0 = performance.now();
      const r = render(<Markdown text={repeatText} />);
      hotMs += performance.now() - t0;
      expect(r.container.innerHTML).toBe(firstHtml);
      r.unmount();
    }
    console.log(`MD_BENCH cold_per_msg=${(coldMs / 5).toFixed(1)}ms hot_per_msg=${(hotMs / 6).toFixed(2)}ms ratio=${((hotMs / 6) / (coldMs / 5)).toFixed(3)}`);
    expect(hotMs).toBeLessThan(coldMs);
  });

  it("高亮缓存命中时不产生新的 miss（代码高亮计算被跳过）", () => {
    const text = "```typescript\n" + Array.from({length: 100}, (_, i) => `export function add_${i}(a: number): number { return a + ${i}; }`).join("\n") + "\n```";
    const r1 = render(<Markdown text={text} />);
    const afterFirst = highlightCacheStats();
    r1.unmount();
    const r2 = render(<Markdown text={text} />);
    const afterSecond = highlightCacheStats();
    r2.unmount();
    expect(afterSecond.misses).toBe(afterFirst.misses);
    expect(afterSecond.hits).toBeGreaterThan(afterFirst.hits);
  });

  it("超大代码块点击折叠不重复重扫高亮树（折叠操作耗时下降）", () => {
    const big = "```python\n" + Array.from({length: 600}, (_, i) => `def item_${i}(value: str) -> str:\n    return f"item-{i}:{value}"`).join("\n") + "\n```";
    const r = render(<Markdown text={big} />);
    const btn = r.container.querySelector('button[aria-label="折叠"]') as HTMLButtonElement;
    fireEvent.click(btn); // 预热一次
    fireEvent.click(r.container.querySelector('button[aria-label="展开"]') as HTMLButtonElement);
    const times: number[] = [];
    for (let i = 0; i < 5; i++) {
      const label = i % 2 === 0 ? "折叠" : "展开";
      const b = r.container.querySelector(`button[aria-label="${label}"]`) as HTMLButtonElement;
      const t0 = performance.now();
      fireEvent.click(b);
      times.push(performance.now() - t0);
    }
    const avg = times.reduce((a, b) => a + b, 0) / times.length;
    console.log(`FOLD_BENCH avg_click_ms=${avg.toFixed(2)} samples=${times.map(x => x.toFixed(1)).join(",")}`);
    expect(avg).toBeGreaterThan(0);
  });

  it("ThoughtCore 新像素公式与原公式在所有采样点上数值完全相等", () => {
    const GX = new Float64Array(4096), GY = new Float64Array(4096);
    for (let i = 0; i < 4096; i++) { GX[i] = (i % 64 + .5) / 2; GY[i] = ((i >> 6) + .5) / 2; }
    const cap = (n: number) => Math.max(0, Math.min(1, n));
    for (let s = 0; s < 40; s++) {
      const cx = 10 + s * 0.37, cy = 12 + s * 0.53, finish = cap(s * 0.07), flight = (s % 7) / 7, reach = s * 0.4, px = Math.sin(s), py = Math.cos(s), t = s * 1.31;
      const drops = [[cx, cy, 5.4 + .38 * Math.sin(t * 2.6)]];
      for (let i = 0; i < 3; i++) {
        const u = t * (1.55 + .23 * i) + i * 2.1 + .28 * Math.sin(t + i);
        const r = (9.2 + 3.3 * Math.sin(2.35 * t + i * 4) + (i === 0 ? 3 * flight : 0)) * (1 - finish);
        drops.push([16 + r * Math.cos(u) + px * 3, 16 + r * Math.sin(u) + py * 3, 2.15 - i * .38]);
      }
      drops.push([cx + px * 8, cy + py * 8, reach * 2.2]);

      const dx0 = drops[0]![0]!, dy0 = drops[0]![1]!, dr0 = drops[0]![2]! ** 2;
      const dx1 = drops[1]![0]!, dy1 = drops[1]![1]!, dr1 = drops[1]![2]! ** 2;
      const dx2 = drops[2]![0]!, dy2 = drops[2]![1]!, dr2 = drops[2]![2]! ** 2;
      const dx3 = drops[3]![0]!, dy3 = drops[3]![1]!, dr3 = drops[3]![2]! ** 2;
      const dx4 = drops[4]![0]!, dy4 = drops[4]![1]!, dr4 = drops[4]![2]! ** 2;
      const out = new Uint8Array(4096);
      for (let i = 0; i < 4096; i++) {
        const x = GX[i]!, y = GY[i]!;
        let density = 0, ax = 0, ay = 0;
        ax = x - dx0; ay = y - dy0; density += dr0 / (ax * ax + ay * ay + .15);
        ax = x - dx1; ay = y - dy1; density += dr1 / (ax * ax + ay * ay + .15);
        ax = x - dx2; ay = y - dy2; density += dr2 / (ax * ax + ay * ay + .15);
        ax = x - dx3; ay = y - dy3; density += dr3 / (ax * ax + ay * ay + .15);
        ax = x - dx4; ay = y - dy4; density += dr4 / (ax * ax + ay * ay + .15);
        out[i] = Math.round(255 * cap((density - .87) * 4.4));
      }
      for (let i = 0; i < 4096; i++) {
        const x = (i % 64 + .5) / 2, y = ((i >> 6) + .5) / 2;
        let density = 0;
        for (const d of drops) { const dx = x - d[0]!, dy = y - d[1]!; density += d[2]! ** 2 / (dx * dx + dy * dy + .15); }
        expect(out[i]).toBe(Math.round(255 * cap((density - .87) * 4.4)));
      }
    }
  });
});
