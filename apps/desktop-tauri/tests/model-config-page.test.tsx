/** 模型配置页守护：协议消息 → UI 状态 → 命令发送全链路。
 *  2026-12-09：用户自填 URL/Key/模型，key 脱敏不回显。 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, act, fireEvent, within } from "@testing-library/react";

const listeners: Set<(m: unknown) => void> = new Set();
const sent: Record<string, unknown>[] = [];
vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(async (_ev: string, cb: (e: { payload: unknown }) => void) => {
    listeners.add((m) => cb({ payload: m }));
    return () => {};
  }),
}));

import App from "../src/App";
import { ipc } from "../src/lib/ipc";

function emit(m: unknown) { for (const l of listeners) l(m); }

async function openModelPage() {
  render(<App />);
  await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
  await act(async () => {
    emit({ v: 1, type: "ready", protocol: 1, python: "3.13", tools: [], sessions: [], config: {} });
    emit({ v: 1, type: "snapshot", sessions: [], current_id: "", history: [],
           model: "demo", model_id: "demo", model_options: [{ id: "demo", label: "离线 Demo" }],
           facts: {}, goals: [], write_stats: {}, tools: [], thinking_log: [] });
    await new Promise((r) => setTimeout(r, 50));
  });
  fireEvent.click(screen.getByRole("button", { name: "模型" }));
}

describe("模型配置页", () => {
  beforeEach(() => { listeners.clear(); sent.length = 0; localStorage.clear(); });

  it("model.config 消息填充表单，key 显示脱敏串", async () => {
    await openModelPage();
    await act(async () => {
      emit({ v: 1, type: "model.config", config: {
        backend: "openai", base_url: "https://example.test/v1",
        api_key: "sk-***abcd", model: "test-model", configured: true,
      } });
      await new Promise((r) => setTimeout(r, 30));
    });
    expect((screen.getByPlaceholderText("https://your-provider.example.com/v1") as HTMLInputElement).value)
      .toBe("https://example.test/v1");
    expect((screen.getByPlaceholderText("your-model-name") as HTMLInputElement).value).toBe("test-model");
    expect((screen.getByPlaceholderText("sk-...") as HTMLInputElement).value).toBe("sk-***abcd");
    expect(screen.getByText(/当前已配置/).textContent).toContain("test-model");
  });

  it("测试连接与保存发出正确命令", async () => {
    const spy = vi.spyOn(ipc, "send").mockImplementation(async (m: unknown) => { sent.push(m as Record<string, unknown>); });
    await openModelPage();
    await act(async () => {
      emit({ v: 1, type: "model.config", config: {
        backend: "responses", base_url: "https://example.test/v1",
        api_key: "sk-***abcd", model: "test-model", configured: false,
      } });
      await new Promise((r) => setTimeout(r, 30));
    });
    fireEvent.change(screen.getByPlaceholderText("https://your-provider.example.com/v1"),
      { target: { value: "https://new.example.com/v1" } });
    fireEvent.click(screen.getByRole("button", { name: "测试连接" }));
    // 测试连接会让按钮进入 busy 态；等 ack 到达后再点保存（真实用户流程）
    await act(async () => {
      emit({ v: 1, type: "model.config_ack", message: "连接成功" });
      await new Promise((r) => setTimeout(r, 30));
    });
    fireEvent.click(screen.getByRole("button", { name: "保存并生效" }));
    const isAction = (s: Record<string, unknown>) =>
      s.type === "model.config_test" || s.type === "model.config_set";
    await waitFor(() => expect(sent.filter(isAction).length).toBe(2));
    const actions = sent.filter(isAction);
    expect(actions[0]).toMatchObject({ type: "model.config_test", backend: "responses",
      base_url: "https://new.example.com/v1", model: "test-model" });
    expect(actions[1]).toMatchObject({ type: "model.config_set", backend: "responses" });
    spy.mockRestore();
  });

  it("上下文窗口字段回填并随保存下发", async () => {
    const spy = vi.spyOn(ipc, "send").mockImplementation(async (m: unknown) => { sent.push(m as Record<string, unknown>); });
    await openModelPage();
    await act(async () => {
      emit({ v: 1, type: "model.config", config: {
        backend: "openai", base_url: "https://example.test/v1",
        api_key: "sk-***abcd", model: "test-model", context_window: 200000, configured: true,
      } });
      await new Promise((r) => setTimeout(r, 30));
    });
    const win = screen.getByPlaceholderText(/如 200000/) as HTMLInputElement;
    expect(win.value).toBe("200000");
    fireEvent.change(win, { target: { value: "32000" } });
    fireEvent.click(screen.getByRole("button", { name: "保存并生效" }));
    await waitFor(() => expect(sent.some((s) => s.type === "model.config_set")).toBe(true));
    expect(sent.find((s) => s.type === "model.config_set")?.context_window).toBe("32000");
    spy.mockRestore();
  });

  it("model.config_ack 的提示显示，且不回显完整 key", async () => {
    await openModelPage();
    await act(async () => {
      emit({ v: 1, type: "model.config_ack", message: "连接成功：模型响应正常",
             config: { backend: "openai", base_url: "https://example.test/v1",
                       api_key: "sk-***wxyz", model: "test-model", configured: true } });
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(screen.getByRole("status", { name: "配置提示" }).textContent).toContain("连接成功");
    expect(document.body.textContent).not.toContain("sk-synthetic-real-key");
  });

  it("多供应商列表：展示已保存供应商，一键切换当前供应商", async () => {
    const spy = vi.spyOn(ipc, "send").mockImplementation(async (m: unknown) => { sent.push(m as Record<string, unknown>); });
    const providers = [
      { id: "p-a", name: "供应商A", backend: "openai", base_url: "https://a.example.test/v1",
        api_key: "sk-***1111", model: "model-a", configured: true, active: true },
      { id: "p-b", name: "TokenRouter", backend: "openai", base_url: "https://api.tokenrouter.com/v1",
        api_key: "sk-***2222", model: "deepseek-free", configured: true, active: false },
    ];
    await openModelPage();
    await act(async () => {
      emit({ v: 1, type: "model.config", config: {
        backend: "openai", base_url: "https://a.example.test/v1", api_key: "sk-***1111",
        model: "model-a", configured: true, active_id: "p-a", providers,
      } });
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(screen.getByText("供应商A")).toBeTruthy();
    expect(screen.getByText("TokenRouter")).toBeTruthy();
    expect(screen.getByText(/当前已配置/).textContent).toContain("model-a");
    expect((screen.getByPlaceholderText("https://your-provider.example.com/v1") as HTMLInputElement).value)
      .toBe("https://a.example.test/v1");

    const rowB = screen.getByText("TokenRouter").closest(".provider-item") as HTMLElement;
    fireEvent.click(within(rowB).getByRole("button", { name: "切换" }));
    await waitFor(() => expect(sent.some((s) => s.type === "model.provider_switch")).toBe(true));
    expect(sent.find((s) => s.type === "model.provider_switch")).toMatchObject({ provider_id: "p-b" });

    await act(async () => {
      emit({ v: 1, type: "model.config_ack", message: "已切换到供应商：TokenRouter", config: {
        backend: "openai", base_url: "https://api.tokenrouter.com/v1", api_key: "sk-***2222",
        model: "deepseek-free", configured: true, active_id: "p-b",
        providers: [
          { ...providers[0], active: false },
          { ...providers[1], active: true },
        ],
      } });
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(screen.getByText(/当前已配置/).textContent).toContain("deepseek-free");
    expect((screen.getByPlaceholderText("your-model-name") as HTMLInputElement).value).toBe("deepseek-free");
    spy.mockRestore();
  });

  it("新增供应商发出 provider_id 为空，保存后自动成为当前", async () => {
    const spy = vi.spyOn(ipc, "send").mockImplementation(async (m: unknown) => { sent.push(m as Record<string, unknown>); });
    const existing = [{ id: "p-a", name: "供应商A", backend: "openai", base_url: "https://a.example.test/v1",
      api_key: "sk-***1111", model: "model-a", configured: true, active: true }];
    await openModelPage();
    await act(async () => {
      emit({ v: 1, type: "model.config", config: {
        backend: "openai", base_url: "https://a.example.test/v1", api_key: "sk-***1111",
        model: "model-a", configured: true, active_id: "p-a", providers: existing,
      } });
      await new Promise((r) => setTimeout(r, 20));
    });
    fireEvent.click(screen.getByRole("button", { name: "+ 新增" }));
    fireEvent.change(screen.getByPlaceholderText("如 TokenRouter"), { target: { value: "新网关" } });
    fireEvent.change(screen.getByPlaceholderText("https://your-provider.example.com/v1"),
      { target: { value: "https://new.example.test/v1" } });
    fireEvent.change(screen.getByPlaceholderText("sk-..."), { target: { value: "sk-new-real" } });
    fireEvent.change(screen.getByPlaceholderText("your-model-name"), { target: { value: "new-model" } });
    fireEvent.click(screen.getByRole("button", { name: "保存并生效" }));
    await waitFor(() => expect(sent.some((s) => s.type === "model.config_set")).toBe(true));
    expect(sent.find((s) => s.type === "model.config_set")).toMatchObject({
      type: "model.config_set", provider_id: "", provider_name: "新网关",
      base_url: "https://new.example.test/v1", api_key: "sk-new-real", model: "new-model",
    });

    await act(async () => {
      emit({ v: 1, type: "model.config_ack", message: "模型配置已保存并生效", config: {
        backend: "openai", base_url: "https://new.example.test/v1", api_key: "sk-***real",
        model: "new-model", configured: true, active_id: "p-new",
        providers: [
          { ...existing[0], active: false },
          { id: "p-new", name: "新网关", backend: "openai", base_url: "https://new.example.test/v1",
            api_key: "sk-***real", model: "new-model", configured: true, active: true },
        ],
      } });
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(screen.getByText("新网关")).toBeTruthy();
    expect(screen.getByText(/当前已配置/).textContent).toContain("new-model");
    spy.mockRestore();
  });

  it("删除供应商发出 model.provider_delete，测试连接不覆盖未保存编辑", async () => {
    const spy = vi.spyOn(ipc, "send").mockImplementation(async (m: unknown) => { sent.push(m as Record<string, unknown>); });
    const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
    const providers = [
      { id: "p-a", name: "供应商A", backend: "openai", base_url: "https://a.example.test/v1",
        api_key: "sk-***1111", model: "model-a", configured: true, active: true },
      { id: "p-b", name: "旧网关", backend: "openai", base_url: "https://b.example.test/v1",
        api_key: "sk-***2222", model: "model-b", configured: true, active: false },
    ];
    await openModelPage();
    await act(async () => {
      emit({ v: 1, type: "model.config", config: {
        backend: "openai", base_url: "https://a.example.test/v1", api_key: "sk-***1111",
        model: "model-a", configured: true, active_id: "p-a", providers,
      } });
      await new Promise((r) => setTimeout(r, 30));
    });
    const rowB = screen.getByText("旧网关").closest(".provider-item") as HTMLElement;
    fireEvent.click(within(rowB).getByRole("button", { name: "删除" }));
    await waitFor(() => expect(sent.some((s) => s.type === "model.provider_delete")).toBe(true));
    expect(sent.find((s) => s.type === "model.provider_delete")).toMatchObject({ provider_id: "p-b" });
    await act(async () => {
      emit({ v: 1, type: "model.config_ack", message: "供应商已删除", config: {
        backend: "openai", base_url: "https://a.example.test/v1", api_key: "sk-***1111",
        model: "model-a", configured: true, active_id: "p-a", providers: [providers[0]],
      } });
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(screen.queryByText("旧网关")).toBeNull();

    const urlInput = screen.getByPlaceholderText("https://your-provider.example.com/v1") as HTMLInputElement;
    fireEvent.change(urlInput, { target: { value: "https://unsaved.example.test/v1" } });
    fireEvent.click(screen.getByRole("button", { name: "测试连接" }));
    await act(async () => {
      emit({ v: 1, type: "model.config_ack", message: "连接成功：模型响应正常", config: {
        backend: "openai", base_url: "https://a.example.test/v1", api_key: "sk-***1111",
        model: "model-a", configured: true, active_id: "p-a", providers: [providers[0]],
      } });
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(urlInput.value).toBe("https://unsaved.example.test/v1");
    spy.mockRestore();
    confirmSpy.mockRestore();
  });
});

