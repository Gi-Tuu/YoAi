import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, waitFor } from "@testing-library/react";

const mock = vi.hoisted(() => ({
  request: vi.fn(),
  listeners: new Set<(m: unknown) => void>(),
}));

vi.mock("../src/lib/ipc", () => ({
  ipc: {
    workbenchRequest: mock.request,
    onMessage: (fn: (m: unknown) => void) => {
      mock.listeners.add(fn);
      return () => { mock.listeners.delete(fn); };
    },
  },
}));

beforeEach(() => {
  mock.request.mockReset();
  mock.listeners.clear();
  localStorage.clear();
  document.documentElement.dataset.theme = "light";
});

describe("原版私人工作台本地同源容器", () => {
  it("四个面板加载本地打包的原版静态页（无 HTTP 端口地址）", async () => {
    const { NativeWorkbenchPanel } = await import("../src/components/workbench/NativeWorkbenchPanel");
    const cases: Array<["traffic" | "notes" | "keys" | "memos", string]> = [
      ["traffic", "/workbench/index.html"],
      ["notes", "/workbench/notes.html"],
      ["keys", "/workbench/index.html"],
      ["memos", "/workbench/index.html"],
    ];
    for (const [view, prefix] of cases) {
      const r = render(<NativeWorkbenchPanel view={view} />);
      const iframe = document.querySelector("iframe") as HTMLIFrameElement | null;
      expect(iframe).not.toBeNull();
      expect(iframe!.getAttribute("src")).toContain(prefix);
      expect(iframe!.getAttribute("src")).not.toContain("127.0.0.1");
      expect(iframe!.getAttribute("src")).not.toContain("localhost:");
      r.unmount();
    }
  });

  it("拦截 iframe 的 API postMessage 并走主 runtime workbenchRequest('api') 回传", async () => {
    mock.request.mockResolvedValue({ status: 200, data: { ok: true, items: [] }, ctype: "application/json; charset=utf-8" });
    const { NativeWorkbenchPanel } = await import("../src/components/workbench/NativeWorkbenchPanel");
    render(<NativeWorkbenchPanel view="keys" />);
    const iframe = document.querySelector("iframe") as HTMLIFrameElement;
    const target = iframe.contentWindow!;
    const postSpy = vi.spyOn(target, "postMessage");

    // 模拟来自该 iframe 的 API 请求消息
    const evt = new MessageEvent("message", {
      data: { source: "yoai-native-wb", kind: "api", reqId: "req-1", method: "GET", path: "/api/keys", body: null },
      origin: window.location.origin,
    });
    Object.defineProperty(evt, "source", { value: target });
    window.dispatchEvent(evt);

    await waitFor(() => {
      expect(mock.request).toHaveBeenCalledWith(
        "api",
        { method: "GET", path: "/api/keys", body: null },
        expect.any(Number),
      );
    });
    await waitFor(() => {
      expect(postSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          source: "yoai-native-wb",
          kind: "api-res",
          reqId: "req-1",
          result: expect.objectContaining({ status: 200 }),
        }),
        window.location.origin,
      );
    });
    postSpy.mockRestore();
  });

  it("收到后端 workbench.changed 时转发给对应 view 的 iframe，其他视图不串扰", async () => {
    const { NativeWorkbenchPanel } = await import("../src/components/workbench/NativeWorkbenchPanel");
    render(<NativeWorkbenchPanel view="memos" />);
    const iframe = document.querySelector("iframe") as HTMLIFrameElement;
    const target = iframe.contentWindow!;
    const postSpy = vi.spyOn(target, "postMessage");
    postSpy.mockClear();

    mock.listeners.forEach(fn => fn({ type: "workbench.changed", scope: "keys" }));
    expect(postSpy).not.toHaveBeenCalled();

    mock.listeners.forEach(fn => fn({ type: "workbench.changed", scope: "memos" }));
    expect(postSpy).toHaveBeenCalledWith({ type: "yoai-wb-changed", scope: "memos" }, window.location.origin);
    postSpy.mockRestore();
  });

  it("静态产物保留原版视觉结构与覆写样式，且无旧桥/已删模块代码", () => {
    const pubDir = resolve(__dirname, "../public/workbench");
    const idx = readFileSync(resolve(pubDir, "index.html"), "utf8");
    const notes = readFileSync(resolve(pubDir, "notes.html"), "utf8");

    // 原版 EMBED_CSS 暖纸色、圆角按钮与圆形 tile 样式原样保留
    expect(idx).toContain('id="yoai-embed-style"');
    expect(idx).toContain("--paper:#f9f8f2");
    expect(idx).toContain(".appgrid .app .tile");
    expect(idx).toContain("border-radius:50%");
    // 原版 3 个 section 与设置抽屉完整存在
    for (const id of ["v-traffic", "v-keys", "v-memos", "keyApps", "keyForm", "memoForm", "memoRead", "setDrawer", "trafficKpis", "btnSnap", "starBox"]) {
      expect(idx).toContain(`id="${id}"`);
    }
    expect(idx).not.toContain('id="v-home"');
    expect(idx).not.toContain('id="v-legs"');
    expect(idx).not.toContain('id="v-agent"');
    for (const bad of ["/api/legs", "/api/cc/", "/api/agent", "/api/notes/start", "127.0.0.1", "workbench_bridge"]) {
      expect(idx).not.toContain(bad);
    }
    expect(idx).toContain('id="yoai-native-bridge"');
    expect(idx).toContain("./scroll-light.svg");

    // 便利贴为原版「通知板」页面 + 原版 notes_panel 覆写样式 + 本地桥
    expect(notes).toContain("通知板");
    expect(notes).toContain('id="btnScan"');
    expect(notes).toContain('id="snInput"');
    expect(notes).toContain("--sheet:#f0f0e8");
    expect(notes).toContain("__YOAI_NOTES_PAGE__");
    expect(notes).toContain('id="yoai-native-bridge"');
    expect(notes).not.toContain("notes_host.py");
  });

  it("便利贴开关开启时 notesEnabled 生效", async () => {
    localStorage.setItem("yoai.extension.notes", "on");
    const { notesEnabled } = await import("../src/lib/notesExtension");
    expect(notesEnabled()).toBe(true);
  });
});
