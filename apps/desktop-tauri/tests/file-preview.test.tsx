/** 代码块吸顶/预览切换、FilePreviewBox 渲染与 InlineChanges 预览按钮测试。 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";

vi.mock("../src/lib/previewFile", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../src/lib/previewFile")>();
  return {
    ...actual,
    readPreviewFile: vi.fn(async (path: string) => ({
      content: path.endsWith(".html") ? "<html><body><h1>预览正文</h1></body></html>" : "<svg><circle r='5'/></svg>",
      mtime: 1,
    })),
    openPreviewInBrowser: vi.fn(async () => true),
  };
});

import { Markdown } from "../src/components/Markdown";
import { FilePreviewBox } from "../src/components/FileRenderPreview";
import { FileGroup } from "../src/components/FileChanges";
import { openPreviewInBrowser } from "../src/lib/previewFile";

describe("代码块顶栏吸顶与预览切换", () => {
  beforeEach(() => cleanup());

  it("HTML 代码块提供预览按钮，点击渲染沙箱 iframe 且可切回源码", () => {
    const { container } = render(
      <Markdown text={"```html\n<div>你好</div>\n```"} />,
    );
    expect(container.querySelector(".code-head")).toBeTruthy();
    const btn = screen.getByRole("button", { name: "预览" });
    fireEvent.click(btn);
    const frame = container.querySelector("iframe.fp-frame") as HTMLIFrameElement;
    expect(frame).toBeTruthy();
    expect(frame.getAttribute("srcdoc")).toContain("你好");
    expect(frame.getAttribute("sandbox")).not.toContain("allow-same-origin");
    fireEvent.click(screen.getByRole("button", { name: "源码" }));
    expect(container.querySelector("pre")?.textContent).toContain("<div>你好</div>");
  });

  it("SVG 代码块预览走 img 直显，首行文件名注释显示在顶栏", () => {
    const { container } = render(
      <Markdown text={"```svg\n<!-- cat_icon.svg -->\n<svg viewBox='0 0 10 10'><circle cx='5' cy='5' r='4'/></svg>\n```"} />,
    );
    expect(container.querySelector(".code-title b")?.textContent).toBe("cat_icon.svg");
    fireEvent.click(screen.getByRole("button", { name: "预览" }));
    const img = container.querySelector(".fp-svg-wrap img, .fp-checker img") as HTMLImageElement;
    expect(img).toBeTruthy();
    expect(img.src.startsWith("data:image/svg+xml")).toBe(true);
  });

  it("长代码块支持限高/全高切换", () => {
    const longCode = Array.from({ length: 20 }, (_, i) => `const v${i} = ${i};`).join("\n");
    const { container } = render(<Markdown text={"```ts\n" + longCode + "\n```"} />);
    const fullBtn = screen.getByRole("button", { name: "全高" });
    const pre = container.querySelector("pre")!;
    expect(pre.getAttribute("data-fullh")).toBe("false");
    fireEvent.click(fullBtn);
    expect(pre.getAttribute("data-fullh")).toBe("true");
  });
});

describe("FilePreviewBox", () => {
  beforeEach(() => cleanup());

  it("读取磁盘文件渲染并支持源码切换与浏览器打开", async () => {
    const { container } = render(<FilePreviewBox path="E:/tmp/demo.html" />);
    await vi.waitFor(() => {
      const f = container.querySelector("iframe.fp-frame") as HTMLIFrameElement;
      expect(f?.getAttribute("srcdoc")).toContain("预览正文");
    });
    fireEvent.click(screen.getByRole("button", { name: "浏览器打开 ↗" }));
    await vi.waitFor(() => expect(openPreviewInBrowser).toHaveBeenCalledWith("E:/tmp/demo.html"));
    fireEvent.click(screen.getByRole("tab", { name: "源码" }));
    expect(container.querySelector(".fp-code")?.textContent).toContain("<h1>预览正文</h1>");
  });
});

describe("内嵌改动卡片预览入口", () => {
  beforeEach(() => cleanup());

  it("新建 SVG 文件自动预览渲染效果，顶栏可切回代码且点击预览不误折叠", async () => {
    const rec = {
      id: "r-svg", at: new Date().toISOString(), session_id: "s", project_id: "p", run_id: "run",
      path: "cat_icon.svg", action: "create" as const, added: 1, removed: 0,
      after: "<svg viewBox='0 0 10 10'></svg>",
      diff: [{ kind: "add" as const, text: "<svg viewBox='0 0 10 10'></svg>", new_line: 1 }],
    };
    const { container } = render(<FileGroup records={[rec]} inline live={false} />);
    // 默认展开 + 自动预览（FilePreviewBox 异步填充 srcDoc）
    const toggle = container.querySelector(".ink-toggle")!;
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    await vi.waitFor(() => expect(container.querySelector("img")).toBeTruthy());
    const topPreviewBtn = screen.getByRole("button", { name: "代码" });
    fireEvent.click(topPreviewBtn);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(container.querySelector(".ink-line")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "预览" }));
    await vi.waitFor(() => expect(container.querySelector("img")).toBeTruthy());
  });
});
