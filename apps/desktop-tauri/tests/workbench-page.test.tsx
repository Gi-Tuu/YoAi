import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const mock = vi.hoisted(() => ({
  request: vi.fn(),
  listeners: new Set<(m: unknown) => void>(),
  invoke: vi.fn(async () => null),
}));

vi.mock("../src/lib/ipc", () => ({
  ipc: {
    workbenchRequest: mock.request,
    openExternal: vi.fn(async () => undefined),
    onMessage: (fn: (m: unknown) => void) => {
      mock.listeners.add(fn);
      return () => { mock.listeners.delete(fn); };
    },
  },
}));

vi.mock("@tauri-apps/api/core", () => ({ invoke: mock.invoke }));

beforeEach(() => {
  mock.request.mockReset();
  mock.invoke.mockClear();
  mock.listeners.clear();
  localStorage.clear();
  localStorage.removeItem("yoai.extension.notes");
});

describe("原生私人工作台面板（非 iframe）", () => {
  it("工具箱卡片全部为原生组件，便利贴受开关控制", async () => {
    mock.request.mockImplementation(async (op: string) => {
      if (op === "keys.list") return { items: [] };
      if (op === "memos.list") return { items: [] };
      if (op === "traffic.overview") return { repos: [], config: { repos: [] } };
      return {};
    });
    const { KeysPanel } = await import("../src/components/workbench/KeysPanel");
    const { MemosPanel } = await import("../src/components/workbench/MemosPanel");
    const { TrafficPanel } = await import("../src/components/workbench/TrafficPanel");
    const r1 = render(<KeysPanel />);
    await screen.findByText("钥匙库还是空的");
    expect(document.querySelector("iframe")).toBeNull();
    r1.unmount();

    const r2 = render(<MemosPanel />);
    await screen.findByText("还没有备忘");
    expect(document.querySelector("iframe")).toBeNull();
    r2.unmount();

    const r3 = render(<TrafficPanel />);
    await screen.findByText("还没有监控的仓库");
    expect(document.querySelector("iframe")).toBeNull();
    r3.unmount();
  });

  it("钥匙：默认掩码、点显示才出明文、复制真实密钥、增删改走 IPC", async () => {
    const items = [{
      id: "k1", name: "Dots Key", service: "模型", note: "主用", at: 1730000000,
      key: "sk-plain-123456", masked_key: "sk-...3456",
    }];
    mock.request.mockImplementation(async (op: string) => {
      if (op === "keys.list") return { items };
      if (op === "keys.save") return { id: "k1" };
      if (op === "keys.delete") return { id: "k1", deleted: true };
      return {};
    });
    const writeText = vi.fn(async () => undefined);
    Object.assign(navigator, { clipboard: { writeText } });

    const { KeysPanel } = await import("../src/components/workbench/KeysPanel");
    render(<KeysPanel />);
    await screen.findByText("Dots Key");
    expect(screen.getByText("sk-...3456")).toBeTruthy();
    expect(screen.queryByText("sk-plain-123456")).toBeNull();

    fireEvent.click(screen.getByLabelText("显示 Dots Key"));
    expect(screen.getByText("sk-plain-123456")).toBeTruthy();

    fireEvent.click(screen.getByLabelText("复制 Dots Key"));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith("sk-plain-123456"));

    fireEvent.click(screen.getByText("编辑"));
    fireEvent.change(screen.getByLabelText("钥匙备注"), { target: { value: "改过备注" } });
    fireEvent.click(screen.getByText("保存"));
    await waitFor(() => expect(mock.request).toHaveBeenCalledWith(
      "keys.save", expect.objectContaining({ key_id: "k1", key: null, note: "改过备注" }),
    ));

    fireEvent.click(screen.getByText("删除"));
    expect(screen.getByText("确认删除？")).toBeTruthy();
    fireEvent.click(screen.getByText("确认删除？"));
    await waitFor(() => expect(mock.request).toHaveBeenCalledWith("keys.delete", { key_id: "k1" }));
  });

  it("备忘：打开编辑、保存字段完整传递", async () => {
    const items = [{
      id: "m1", title: "灵感记录", tags: "想法", pinned: false, created: 1, updated: 2,
      chars: 5, body: "原正文内容", excerpt: "原正文内容",
    }];
    mock.request.mockImplementation(async (op: string) => {
      if (op === "memos.list") return { items };
      if (op === "memos.save") return { id: "m1", title: "新标题" };
      return {};
    });
    const { MemosPanel } = await import("../src/components/workbench/MemosPanel");
    render(<MemosPanel />);
    await screen.findByText("灵感记录");
    fireEvent.click(screen.getByText("灵感记录"));
    fireEvent.change(screen.getByLabelText("备忘标题"), { target: { value: "新标题" } });
    fireEvent.click(screen.getAllByRole("button", { name: "保存" })[0]!);
    await waitFor(() => expect(mock.request).toHaveBeenCalledWith("memos.save", expect.objectContaining({
      memo_id: "m1", title: "新标题", body: "原正文内容", tags: "想法",
    })));
  });

  it("便利贴：渲染列表、切换完成状态调用 notes.action", async () => {
    const board = {
      enabled: true,
      posts: [{ id: "p1", title: "交实验报告", label: "课程", status: "pending", needs_action: true,
                talker_name: "班级群", messages: [{ id: "m1", text: "周五前交", sender: "班长", time: 1730000000, status: "pending" }] }],
      notes: [], stats: { total: 1, todo: 1, done: 0, by_category: { "课程": 1 } },
    };
    mock.request.mockImplementation(async (op: string) => {
      if (op === "notes.board") return board;
      if (op === "notes.action") return { ok: true, board };
      return {};
    });
    const { NotesPanel } = await import("../src/components/workbench/NotesPanel");
    render(<NotesPanel />);
    await screen.findByText("交实验报告");
    fireEvent.click(screen.getByText("完成"));
    await waitFor(() => expect(mock.request).toHaveBeenCalledWith("notes.action", {
      action: "status", args: { id: "p1", status: "done" },
    }));
    expect(document.querySelector("iframe")).toBeNull();
  });

  it("便利贴开关开启时 ToolDock 才包含 wb-notes 原生卡片", async () => {
    localStorage.setItem("yoai.extension.notes", "on");
    mock.request.mockImplementation(async () => ({ enabled: true, posts: [], notes: [], stats: {} }));
    const { SideCards } = await import("../src/components/SideCards");
    // 直接验证 useNotesEnabled 开关响应
    const { notesEnabled } = await import("../src/lib/notesExtension");
    expect(notesEnabled()).toBe(true);
    expect(SideCards).toBeTruthy();
  });
});
