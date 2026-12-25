import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CommsPage } from "../src/components/CommsPage";
import { ipc } from "../src/lib/ipc";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(async () => () => {}),
}));

describe("通讯页", () => {
  it("空状态只保留可操作入口和可收起的首次说明", () => {
    render(<CommsPage />);
    expect(screen.getByText(/通讯消息不落证据、不进能力评估/)).toBeTruthy();
    expect(screen.getByText(/对话.*页发送/)).toBeTruthy();
    expect(screen.queryByLabelText("输入消息")).toBeNull();
    expect(screen.getByLabelText("我的手机")).toBeTruthy();
    fireEvent.click(screen.getByText("知道了"));
    expect(screen.queryByText(/不落证据/)).toBeNull();
    fireEvent.click(screen.getByLabelText("通讯说明"));
    expect(screen.getByText(/不落证据/)).toBeTruthy();
    fireEvent.click(screen.getByText("选择智能体"));
    expect(screen.getByLabelText("搜索智能体")).toBeTruthy();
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
    expect(screen.getByRole("searchbox",{name:"搜索会话"})).toBeTruthy();
    fireEvent.click(screen.getByRole("button",{name:"智能体"}));
    expect(screen.getAllByRole("searchbox")).toHaveLength(2);
    fireEvent.change(screen.getByLabelText("搜索会话"),{target:{value:"另一个会话"}});
    expect(screen.getByLabelText("搜索智能体").getAttribute("value")).toBe("");
    expect(document.querySelector('[data-window-id="comm-rooms"]')?.getAttribute("data-split")).toBe("true");
    expect(document.querySelector('[data-window-id="comm-agents"]')?.getAttribute("data-split")).toBe("false");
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
    expect(screen.queryByText(/邀请成员/)).toBeNull();
    const msg={v:1,type:"chat.msg",target:"ext-c_1",name:"助手",content:"消息"};
    act(()=>listener?.({...msg,own:true}));
    expect(document.querySelector(".comm-flight")).toBeNull();
    act(()=>listener?.({...msg,own:false}));
    expect(document.querySelector(".comm-arrival .comm-flight")).toBeTruthy();
    fireEvent.click(screen.getByText("回声助手 · 新消息"));
    expect((screen.getByLabelText("搜索会话") as HTMLInputElement).value).toBe("");
    await waitFor(() => expect(screen.getByText("重命名")).toBeTruthy());
    fireEvent.click(screen.getByText("重命名"));
    expect(screen.getByText("重命名会话")).toBeTruthy();

    onSpy.mockRestore();
    stateSpy.mockRestore();
    openSpy.mockRestore();
    histSpy.mockRestore();
  });

  it("外部智能体单聊可发任务、展示任务卡并可取消/重试", async () => {
    let listener: ((m: unknown) => void) | null = null;
    const onSpy = vi.spyOn(ipc, "onMessage").mockImplementation((cb) => {
      listener = cb as (m: unknown) => void;
      return () => {};
    });
    const stateSpy = vi.spyOn(ipc, "chatState").mockResolvedValue(undefined);
    const histSpy = vi.spyOn(ipc, "chatHistory").mockResolvedValue(undefined);
    const sendTaskSpy = vi.spyOn(ipc, "chatSendTask").mockResolvedValue(undefined);
    const cancelSpy = vi.spyOn(ipc, "chatTaskCancel").mockResolvedValue(undefined);
    const retrySpy = vi.spyOn(ipc, "chatTaskRetry").mockResolvedValue(undefined);

    render(<CommsPage />);
    act(() => {
      listener?.({
        v: 1, type: "chat.state", hidden_builtin: 0,
        conversations: [{ id: "ext-c_1", name: "回声助手", kind: "peer", members: 1, external: true }],
        external: [{ id: "c_1", name: "回声助手", kind: "custom", level: "L2", enabled: true, available: true }],
      });
    });
    await waitFor(() => expect(screen.getByTitle(/单聊 · ext-c_1/)).toBeTruthy());
    fireEvent.click(screen.getByTitle(/单聊 · ext-c_1/));
    fireEvent.click(await screen.findByText("发任务"));
    expect(screen.getByText(/发给 回声助手 的任务/)).toBeTruthy();

    fireEvent.change(screen.getByPlaceholderText(/整理周报摘要/), { target: { value: "周报整理" } });
    fireEvent.change(screen.getByPlaceholderText(/描述要外部智能体完成的事情/), { target: { value: "输出摘要" } });
    fireEvent.change(document.querySelector('input[type="datetime-local"]')!, { target: { value: "2099-01-01T10:00" } });
    fireEvent.click(screen.getByText("发送任务"));
    await waitFor(() => expect(sendTaskSpy).toHaveBeenCalledWith(expect.objectContaining({
      target: "ext-c_1", title: "周报整理", text: "输出摘要",
    })));
    expect(sendTaskSpy.mock.calls[0]?.[0]?.deadline).toContain("2099-01-01");

    act(() => {
      listener?.({
        v: 1, type: "chat.msg", target: "ext-c_1", sender: "user", name: "我",
        content: "输出摘要", own: true, id: "m_task1", kind: "task",
        task: {
          id: "t_1", title: "周报整理", status: "waiting", deadline: "2099-01-01T02:00:00.000Z",
          files: [{ id: "f1", name: "brief.txt", size: 12, path: "/tmp/brief.txt" }],
          artifacts: [], warnings: [], error: "",
        },
        files: [{ id: "f1", name: "brief.txt", size: 12, path: "/tmp/brief.txt" }],
      });
    });
    await waitFor(() => expect(screen.getByText("等待回信")).toBeTruthy());
    expect(screen.getByText("brief.txt")).toBeTruthy();
    fireEvent.click(screen.getByText("取消任务"));
    expect(cancelSpy).toHaveBeenCalledWith("ext-c_1", "t_1");

    act(() => {
      listener?.({
        v: 1, type: "chat.msg.updated", target: "ext-c_1", id: "m_task1",
        task: { id: "t_1", title: "周报整理", status: "failed", error: "调用失败", files: [], artifacts: [] },
      });
    });
    await waitFor(() => expect(screen.getByText("失败")).toBeTruthy());
    expect(screen.getByText("调用失败")).toBeTruthy();
    fireEvent.click(screen.getByText("重试"));
    expect(retrySpy).toHaveBeenCalledWith("ext-c_1", "t_1");

    onSpy.mockRestore(); stateSpy.mockRestore(); histSpy.mockRestore();
    sendTaskSpy.mockRestore(); cancelSpy.mockRestore(); retrySpy.mockRestore();
  });

  it("外部智能体可用「信箱桥（MCP）」接入，编辑时展示可复制的 MCP 配置", async () => {
    let listener: ((m: unknown) => void) | null = null;
    const onSpy = vi.spyOn(ipc, "onMessage").mockImplementation((cb) => {
      listener = cb as (m: unknown) => void;
      return () => {};
    });
    const stateSpy = vi.spyOn(ipc, "chatState").mockResolvedValue(undefined);
    const saveSpy = vi.spyOn(ipc, "chatAgentSave").mockResolvedValue(undefined);

    render(<CommsPage />);
    act(() => {
      listener?.({
        v: 1, type: "chat.state", conversations: [], hidden_builtin: 0,
        external: [
          { id: "c_bridge", name: "Trae 信箱", kind: "custom", level: "L2", enabled: true,
            available: true, custom_kind: "bridge", timeout_s: 120,
            config: {
              bridge_type: "mcp_mailbox",
              mcp: { mcpServers: { "yoai-mailbox": { command: "python", args: ["-m", "yoai.mcp.mailbox_server"] } } },
            } },
        ],
      });
    });
    fireEvent.click(screen.getByRole("button",{name:"智能体"}));
    await waitFor(() => expect(screen.getByText(/Trae 信箱/)).toBeTruthy());

    // 编辑已有信箱桥：显示 MCP 配置
    fireEvent.click(screen.getByLabelText("管理 Trae 信箱"));
    fireEvent.click(screen.getByText("编辑"));
    const mcpBox = screen.getByLabelText("MCP 配置") as HTMLTextAreaElement;
    expect(mcpBox.value).toContain("yoai.mcp.mailbox_server");
    expect(screen.getByText("复制配置")).toBeTruthy();
    fireEvent.click(screen.getByText("取消"));

    // 新建信箱桥：切到第三个接入方式并保存
    fireEvent.click(screen.getByText("＋ 新建"));
    fireEvent.click(screen.getByRole("radio", { name: /信箱桥（MCP）/ }));
    fireEvent.change(screen.getByPlaceholderText(/本地 Codex/), { target: { value: "Qoder 信箱" } });
    fireEvent.click(screen.getByText("保存"));
    expect(saveSpy).toHaveBeenCalledWith(expect.objectContaining({
      name: "Qoder 信箱", kind: "bridge", bridge: { type: "mcp_mailbox" },
    }));

    onSpy.mockRestore();
    stateSpy.mockRestore();
    saveSpy.mockRestore();
  });
});