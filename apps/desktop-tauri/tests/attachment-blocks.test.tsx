/** 附件上下文拼接与用户气泡解析：模型拿到本地路径可读图，气泡不显示内部拼串。 */
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup, waitFor } from "@testing-library/react";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn(async () => () => {}) }));

import { buildMessagePayload, formatAttachmentBlock, parseAttachmentBlocks } from "../src/lib/attachmentBlocks";
import { UserMessage } from "../src/app/chatRuns";
import { ipc } from "../src/lib/ipc";
import type { AttachmentInfo } from "../src/types/ipc";

const imgAtt: AttachmentInfo = {
  id: "a1", name: "image.png", size: 2048, path: "C:\\data\\attachments\\s1\\abc_image.png",
  content: "", truncated: false,
};
const txtAtt: AttachmentInfo = {
  id: "a2", name: "note.txt", size: 12, path: "C:\\data\\attachments\\s1\\def_note.txt",
  content: "你好世界", truncated: false,
};

describe("attachmentBlocks", () => {
  afterEach(() => cleanup());

  it("图片附件上下文包含本地路径与 preview_file 提示，文本附件包含内容", () => {
    const b = formatAttachmentBlock(imgAtt);
    expect(b).toContain("C:\\data\\attachments\\s1\\abc_image.png");
    expect(b).toContain("preview_file");
    const t = formatAttachmentBlock(txtAtt);
    expect(t).toContain("你好世界");
    expect(t).toContain("本地路径：C:\\data\\attachments\\s1\\def_note.txt");
  });

  it("新旧格式附件块均可从气泡正文中剥离，且正文里提到 [附件：] 不误判", () => {
    const raw = buildMessagePayload("帮我看看这两张图有什么区别", [imgAtt, { ...imgAtt, id: "a3", name: "image2.png" }]);
    const parsed = parseAttachmentBlocks(raw);
    expect(parsed.body).toBe("帮我看看这两张图有什么区别");
    expect(parsed.items.length).toBe(2);
    expect(parsed.items[0]?.path).toBe(imgAtt.path);
    expect(parsed.items[0]?.kind).toBe("image");

    const legacy = "看看这个\n\n[附件：image.png]\n(二进制附件，已登记到本地，内容未抽取)\n\n[附件：image.png]\n(二进制附件，已登记到本地，内容未抽取)";
    const p2 = parseAttachmentBlocks(legacy);
    expect(p2.body).toBe("看看这个");
    expect(p2.items.length).toBe(2);

    const mention = "请帮我解析格式：[附件：foo] 的含义";
    expect(parseAttachmentBlocks(mention).items.length).toBe(0);

    // 用户真机落盘格式：首块是输入框 chip 占位行，第二块是完整附件块 → 合并为 1 张图，正文为空
    const realOld = "[附件：image.png]\n\n[附件：image.png]\n(二进制附件，已登记到本地，内容未抽取)";
    const p3 = parseAttachmentBlocks(realOld);
    expect(p3.body).toBe("");
    expect(p3.items.length).toBe(1);
    expect(p3.items[0]?.name).toBe("image.png");

    // 正文末尾单独一行 [附件：备注] 没有同名附件块时不误剥
    const lone = "正文后面我手打一行\n\n[附件：备注]";
    expect(parseAttachmentBlocks(lone).items.length).toBe(0);
  });

  it("buildMessagePayload 自动剥离输入框附件占位标签，一张图只拼一次附件块", () => {
    const payload = buildMessagePayload("[附件：image.png] 看看这个", [imgAtt]);
    const matches = payload.match(/image\.png/g) || [];
    // 块标题里 1 次 + 本地路径里 1 次，不会再有第二个块标题
    expect(payload.match(/\[图片附件：/g)?.length).toBe(1);
    expect(payload).not.toContain("[附件：image.png]");
    expect(payload.startsWith("看看这个\n\n[图片附件：")).toBe(true);
    expect(matches.length).toBe(2);
    const pureImg = buildMessagePayload("[附件：image.png] ", [imgAtt]);
    expect(pureImg.startsWith("[图片附件：image.png]")).toBe(true);
  });

  it("UserMessage 渲染干净正文与真实图片缩略图，复制回调只带干净正文", async () => {
    const listeners = new Set<(m: Parameters<Parameters<typeof ipc.onMessage>[0]>[0]) => void>();
    const offSpy = vi.spyOn(ipc, "onMessage").mockImplementation((fn) => {
      listeners.add(fn);
      return () => { listeners.delete(fn); };
    });
    const sendSpy = vi.spyOn(ipc, "send").mockImplementation(async (cmd) => {
      const c = cmd as unknown as { type?: string; ticket?: string };
      if (c.type === "file.preview_data") {
        setTimeout(() => {
          for (const l of listeners) l({ type: "file.preview_data", ticket: c.ticket, ok: true, data_url: "data:image/png;base64,iVBORw0KGgo=" } as Parameters<typeof l>[0]);
        }, 10);
      }
    });
    const onCopy = vi.fn();
    const payload = buildMessagePayload("这是什么情况", [imgAtt, { ...imgAtt, id: "b2" }]);
    render(<UserMessage text={payload} onCopy={onCopy} onShare={vi.fn()} onFeedback={vi.fn()} />);
    expect(screen.getByText("这是什么情况")).not.toBeNull();
    expect(screen.queryByText(/内容未抽取/)).toBeNull();
    await waitFor(() => {
      fireEvent.mouseEnter(document.querySelectorAll(".user-att-pill")[0] as HTMLElement);
      expect(screen.getAllByAltText("preview-image.png").length).toBeGreaterThan(0);
    });
    fireEvent.click(screen.getByTitle("复制这条消息"));
    await waitFor(() => expect(onCopy).toHaveBeenCalledWith("这是什么情况"));
    offSpy.mockRestore();
    sendSpy.mockRestore();
  });

  it("历史老消息没有 path 时按文件名找回本地图片并渲染缩略图", async () => {
    const listeners = new Set<(m: Parameters<Parameters<typeof ipc.onMessage>[0]>[0]) => void>();
    const offSpy = vi.spyOn(ipc, "onMessage").mockImplementation((fn) => {
      listeners.add(fn);
      return () => { listeners.delete(fn); };
    });
    const sendSpy = vi.spyOn(ipc, "send").mockImplementation(async (cmd) => {
      const c = cmd as unknown as { type?: string; ticket?: string };
      setTimeout(() => {
        for (const l of listeners) {
          if (c.type === "attachment.resolve") l({ v: 1, type: "attachment.resolved", ticket: c.ticket, ok: true, paths: ["C:\\data\\attachments\\s1\\abcd_image.png"] } as unknown as Parameters<typeof l>[0]);
          else if (c.type === "file.preview_data") l({ v: 1, type: "file.preview_data", ticket: c.ticket, ok: true, data_url: "data:image/png;base64,iVBORw0KGgo=" } as unknown as Parameters<typeof l>[0]);
        }
      }, 5);
    });
    const legacyText = "[附件：image.png]\n\n[附件：image.png]\n(二进制附件，已登记到本地，内容未抽取)";
    const { container } = render(<UserMessage text={legacyText} onCopy={vi.fn()} onShare={vi.fn()} onFeedback={vi.fn()} />);
    expect(screen.queryByText(/\[附件：/)).toBeNull();
    expect(container.querySelectorAll(".user-att-pill").length).toBe(1);
    const pill = container.querySelector(".user-att-pill") as HTMLElement;
    await waitFor(() => {
      fireEvent.mouseEnter(pill);
      expect(screen.queryByTestId("att-hover-preview")).not.toBeNull();
    });
    const tip = screen.getByTestId("att-hover-preview");
    expect(document.body.contains(tip)).toBe(true);
    expect(tip.style.position).toBe("fixed");
    expect(screen.getByAltText("preview-image.png")).not.toBeNull();
    fireEvent.mouseLeave(pill);
    expect(screen.queryByTestId("att-hover-preview")).toBeNull();
    offSpy.mockRestore();
    sendSpy.mockRestore();
  });
});
