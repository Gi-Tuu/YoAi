import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CommsPage } from "../src/components/CommsPage";
import { ipc } from "../src/lib/ipc";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(async () => () => {}),
}));

describe("通讯页", () => {
  it("头部常驻「不落证据」说明，让人一眼知道通讯不进 RSI", () => {
    render(<CommsPage />);
    expect(screen.getByText(/通讯消息不落证据、不进能力评估/)).toBeTruthy();
    expect(screen.getByText(/对话.*页发送/)).toBeTruthy();
  });

  it("外部智能体点击即单聊，并可管理（编辑/测试/停用/删除）与重命名会话", async () => {
    let listener: ((m: unknown) => void) | null = null;
    const onSpy = vi.spyOn(ipc, "onMessage").mockImplementation((cb) => {
      listener = cb as (m: unknown) => void;
      return () => {};
    });
    const stateSpy = vi.spyOn(ipc, "chatState").mockResolvedValue(undefined);
    const openSpy = vi.spyOn(ipc, "chatOpenExternal").mockResolvedValue(undefined);
    const histSpy = vi.spyOn(ipc, "chatHistory").mockResolvedValue(undefined);

    render(<CommsPage />);
    act(() => {
      listener?.({
        v: 1, type: "chat.state", conversations: [], hidden_builtin: 0,
        external: [
          { id: "Claude Code", name: "Claude Code", kind: "builtin", level: "L2",
            enabled: true, available: true },
          { id: "c_1", name: "回声助手", kind: "custom", level: "L2", enabled: true,
            available: true, custom_kind: "cli", config: { command: ["echo", "{message}"] } },
        ],
      });
    });
    await waitFor(() => expect(screen.getByText(/回声助手/)).toBeTruthy());

    fireEvent.click(screen.getByTitle(/回声助手 · L2/));
    expect(openSpy).toHaveBeenCalledWith("c_1");

    fireEvent.click(screen.getByLabelText("管理 回声助手"));
    expect(screen.getByText("编辑")).toBeTruthy();
    expect(screen.getByText("测试")).toBeTruthy();
    expect(screen.getByText("停用")).toBeTruthy();
    expect(screen.getByText("删除")).toBeTruthy();

    // 新建外部智能体对话框（CLI / OpenAI 兼容两种接入）
    fireEvent.click(screen.getByText("＋ 新建"));
    expect(screen.getByText("新建外部智能体")).toBeTruthy();
    expect(screen.getByRole("radio", { name: /OpenAI 兼容 API/ })).toBeTruthy();
    fireEvent.click(screen.getByRole("radio", { name: /命令行/ }));
    expect(screen.getByPlaceholderText(/codex/)).toBeTruthy();
    fireEvent.click(screen.getByText("取消"));

    // 后端返回 opened_target → 自动选中并加载历史
    act(() => {
      listener?.({
        v: 1, type: "chat.state", hidden_builtin: 0, opened_target: "ext-c_1",
        conversations: [{ id: "ext-c_1", name: "回声助手", kind: "peer", members: 1, external: true }],
        external: [],
      });
    });
    expect(histSpy).toHaveBeenCalledWith("ext-c_1");
    await waitFor(() => expect(screen.getByText("重命名")).toBeTruthy());
    fireEvent.click(screen.getByText("重命名"));
    expect(screen.getByText("重命名会话")).toBeTruthy();

    onSpy.mockRestore();
    stateSpy.mockRestore();
    openSpy.mockRestore();
    histSpy.mockRestore();
  });
});