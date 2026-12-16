/** 模型配置页守护：协议消息 → UI 状态 → 命令发送全链路。
 *  2026-12-09：用户自填 URL/Key/模型，key 脱敏不回显。 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, act, fireEvent } from "@testing-library/react";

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
});

