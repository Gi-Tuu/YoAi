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
  fireEvent.click(screen.getByRole("button",{name:"设置"}));
  fireEvent.click(screen.getByText("模型与用量"));
  expect(screen.queryByText("打开模型配置 →")).toBeNull();
  fireEvent.click(screen.getByText("高级配置 · 调度与监测"));
}

describe("模型配置页", () => {
  beforeEach(() => { listeners.clear(); sent.length = 0; localStorage.clear(); });

  it("设置内可以直接固定模型，Esc 直接关闭设置",async()=>{
    await openModelPage();
    const pin=screen.getByRole("button",{name:"固定模型"});
    expect(pin.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(pin);
    expect(pin.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button",{name:"用量与成本"}));
    expect(screen.getByRole("button",{name:"固定用量"}).getAttribute("aria-pressed")).toBe("false");
    fireEvent.keyDown(window,{key:"Escape"});
    expect(screen.queryByRole("dialog",{name:"设置"})).toBeNull();
    expect(document.querySelector('.toc [data-page="model"]')).toBeTruthy();
  });

  it("修改未保存时先询问，取消离开保留模型草稿",async()=>{
    await openModelPage();
    const field=screen.getByPlaceholderText("your-model-name") as HTMLInputElement;
    fireEvent.change(field,{target:{value:"my-local-draft"}});
    fireEvent.click(screen.getByRole("button",{name:"用量与成本"}));
    fireEvent.click(screen.getByRole("button",{name:"模型配置"}));
    expect(screen.getByPlaceholderText("your-model-name")).toBe(field);
    fireEvent.click(screen.getByRole("button",{name:"返回应用"}));
    fireEvent.click(screen.getByText("继续编辑"));
    expect(field.value).toBe("my-local-draft");
    fireEvent.keyDown(window,{key:"Escape"});
    fireEvent.click(screen.getByText("放弃修改并离开"));
    expect(screen.queryByRole("dialog",{name:"设置"})).toBeNull();
  });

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
    expect(screen.queryByPlaceholderText("your-model-name")).toBeNull();
    fireEvent.click(screen.getByText("供应商A"));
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

    fireEvent.click(document.querySelector(".provider-main")!);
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

  it("模型编排：角色回填、回退链排序、健康状态与保存命令", async () => {
    const spy = vi.spyOn(ipc, "send").mockImplementation(async (m: unknown) => { sent.push(m as Record<string, unknown>); });
    const providers = [
      { id: "p-a", name: "供应商A", backend: "openai", base_url: "https://a.example.test/v1",
        api_key: "sk-***1111", model: "model-a", configured: true, active: true },
      { id: "p-b", name: "供应商B", backend: "openai", base_url: "https://b.example.test/v1",
        api_key: "sk-***2222", model: "model-b", configured: true, active: false },
      { id: "p-c", name: "供应商C", backend: "openai", base_url: "https://c.example.test/v1",
        api_key: "sk-***3333", model: "model-c", configured: true, active: false },
    ];
    await openModelPage();
    await act(async () => {
      emit({ v: 1, type: "model.config", config: {
        backend: "openai", base_url: "https://a.example.test/v1", api_key: "sk-***1111",
        model: "model-a", configured: true, active_id: "p-a", providers,
        roles: { main: "p-a", compaction: "p-b", subagent: "", vision: "" },
        fallback_ids: ["p-b", "p-c"],
        health: {
          "p-a": { attempts: 10, successes: 9, failures: 1, success_rate: 90,
            avg_latency_ms: 1234, last_status: "ok", last_error: "", cooldown_remaining_s: 0,
            consecutive_failures: 0, state: "ok" },
          "p-b": { attempts: 3, successes: 1, failures: 2, success_rate: 33.3,
            avg_latency_ms: 2345, last_status: "http_402", last_error: "余额不足",
            cooldown_remaining_s: 42, consecutive_failures: 1, state: "cooldown" },
        },
      } });
      await new Promise((r) => setTimeout(r, 30));
    });

    fireEvent.click(screen.getByRole("button",{name:"智能调度"}));
    expect((screen.getByLabelText("上下文压缩角色") as HTMLSelectElement).value).toBe("p-b");
    expect((screen.getByLabelText("子代理角色") as HTMLSelectElement).value).toBe("");
    expect((screen.getByLabelText("视觉角色") as HTMLSelectElement).value).toBe("");
    expect((screen.getByLabelText("回退 供应商B") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("回退 供应商C") as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByRole("button",{name:"健康监测"}));
    expect(screen.getByText(/90% · 1234ms/)).toBeTruthy();
    expect(screen.getAllByText(/冷却中 42s/).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button",{name:"智能调度"}));
    fireEvent.click(screen.getByRole("button", { name: "上移 供应商C" }));
    fireEvent.change(screen.getByLabelText("子代理角色"), { target: { value: "p-c" } });
    fireEvent.click(screen.getByRole("button", { name: "保存编排" }));
    await waitFor(() => expect(sent.some((s) => s.type === "model.routing_set")).toBe(true));
    expect(sent.find((s) => s.type === "model.routing_set")).toMatchObject({
      type: "model.routing_set",
      roles: { compaction: "p-b", subagent: "p-c", vision: "" },
      fallback_ids: ["p-c", "p-b"],
    });
    spy.mockRestore();
  });

  it("测指纹：发送 model.fingerprint_run，展示偏移证据，可设为基线且不覆盖未保存编辑", async () => {
    const spy = vi.spyOn(ipc, "send").mockImplementation(async (m: unknown) => { sent.push(m as Record<string, unknown>); });
    const providers = [
      { id: "p-a", name: "供应商A", backend: "openai", base_url: "https://a.example.test/v1",
        api_key: "sk-***1111", model: "model-a", configured: true, active: true },
    ];
    const config = { backend: "openai", base_url: "https://a.example.test/v1", api_key: "sk-***1111",
      model: "model-a", configured: true, active_id: "p-a", providers,
      roles: { main: "p-a", compaction: "", subagent: "", vision: "" }, fallback_ids: [], health: {} };
    await openModelPage();
    await act(async () => {
      emit({ v: 1, type: "model.config", config });
      await new Promise((r) => setTimeout(r, 30));
    });
    fireEvent.click(document.querySelector(".provider-main")!);
    const urlInput = screen.getByPlaceholderText("https://your-provider.example.com/v1") as HTMLInputElement;
    fireEvent.change(urlInput, { target: { value: "https://unsaved.example.test/v1" } });
    fireEvent.click(screen.getByRole("button",{name:"健康监测"}));
    fireEvent.click(screen.getByRole("button", { name: "测指纹" }));
    await waitFor(() => expect(sent.some((s) => s.type === "model.fingerprint_run")).toBe(true));
    expect(sent.find((s) => s.type === "model.fingerprint_run")).toMatchObject({
      type: "model.fingerprint_run", provider_id: "p-a", provider_name: "供应商A",
      base_url: "https://unsaved.example.test/v1", model: "model-a", samples: 3,
    });
    const fingerprint = {
      ok: true, key: "provider:p-a",
      provider: { id: "p-a", name: "供应商A", host: "a.example.test", backend: "openai", model: "model-a" },
      message: "指纹测量完成：6/8 通过，与基线相比出现明显偏移", error: "", history_count: 2,
      snapshot: {
        id: "fp_2", version: 1,
        protocol: { probe_version: 1, mode: "raw_api", system_prompt: "none", tools: "none",
          temperature: 0, samples_per_probe: 1, max_tokens: 160 },
        created_at: "2026-12-18T08:00:00Z", key: "provider:p-a",
        provider: { id: "p-a", name: "供应商A", host: "a.example.test", backend: "openai", model: "model-a" },
        ok: true, samples_per_probe: 3, probes_count: 8,
        passed: 18, total: 24, pass_rate: 75, elapsed_ms: 1800, avg_latency_ms: 210,
        prompt_tokens: 480, completion_tokens: 172, reasoning_tokens: 24, reasoning_chars: 36,
        avg_prompt_tokens: 20, avg_completion_tokens: 7.2, avg_reasoning_tokens: 1.0,
        avg_reasoning_chars: 1.5, avg_answer_chars: 6, refusal_count: 0, truncated_count: 0,
        empty_count: 0, error_count: 0,
        meta: { returned_models: ["model-b"], system_fingerprints: ["fp_new"], headers: [] },
        probes: [{ id: "json", label: "严格 JSON", passed: false, passed_count: 1, samples: 3,
          pass_rate: 33.3, answer: "not json",
          expected: { answer: 42, ok: true }, latency_ms: 200, truncated: false,
          truncated_count: 0, refusal_count: 0, empty_count: 0, error_count: 0, error: "" }],
      },
      comparison: {
        verdict: "suspicious", baseline_id: "fp_1", baseline_at: "2026-12-18T07:00:00Z",
        baseline_passed: 8, baseline_total: 8, baseline_pass_rate: 100, passed_delta: -2,
        pass_rate_delta: -25, latency_delta_ms: 10, reasoning_tokens_delta: -24,
        reasoning_chars_delta: -60, refusal_delta: 0, truncated_delta: 0,
        reasons: ["返回模型标识变化：model-a → model-b", "探针通过数下降：8/8 → 6/8"],
        baseline_created: false,
      },
    };
    await act(async () => {
      emit({ v: 1, type: "model.config_ack",
        message: "指纹测量完成：6/8 通过，与基线相比出现明显偏移", config, fingerprint });
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(urlInput.value).toBe("https://unsaved.example.test/v1");
    const card = screen.getByLabelText("模型指纹结果");
    expect(within(card).getByText("明显偏移")).toBeTruthy();
    expect(within(card).getAllByText(/每题 3 次/).length).toBeGreaterThan(0);
    expect(within(card).getByText(/返回模型标识变化：model-a → model-b/)).toBeTruthy();
    expect(within(card).getByText(/单轮结果仅作筛查/)).toBeTruthy();
    expect(within(card).getByText("1/3 通过")).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "设为基线" }));
    await waitFor(() => expect(sent.some((s) => s.type === "model.fingerprint_baseline")).toBe(true));
    expect(sent.find((s) => s.type === "model.fingerprint_baseline")).toMatchObject({
      type: "model.fingerprint_baseline", key: "provider:p-a", snapshot_id: "fp_2",
    });
    await act(async () => {
      emit({ v: 1, type: "model.config_ack", message: "已将本次指纹结果设为基线", config });
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(within(card).getByText("基线已建立")).toBeTruthy();
    expect(within(card).getByRole("button", { name: "已是基线" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button",{name:"我的模型"}));
    expect((screen.getByPlaceholderText("https://your-provider.example.com/v1") as HTMLInputElement).value).toBe("https://unsaved.example.test/v1");
    spy.mockRestore();
  });

  it("回退演练：发送 model.drill_failover 并展示逐步结果", async () => {
    const spy = vi.spyOn(ipc, "send").mockImplementation(async (m: unknown) => { sent.push(m as Record<string, unknown>); });
    const providers = [
      { id: "p-a", name: "供应商A", backend: "openai", base_url: "https://a.example.test/v1",
        api_key: "sk-***1111", model: "model-a", configured: true, active: true },
    ];
    await openModelPage();
    await act(async () => {
      emit({ v: 1, type: "model.config", config: {
        backend: "openai", base_url: "https://a.example.test/v1", api_key: "sk-***1111",
        model: "model-a", configured: true, active_id: "p-a", providers,
        roles: { main: "p-a", compaction: "", subagent: "", vision: "" },
        fallback_ids: [],
        health: {},
      } });
      await new Promise((r) => setTimeout(r, 30));
    });
    fireEvent.click(screen.getByRole("button",{name:"智能调度"}));
    fireEvent.click(screen.getByRole("button", { name: "演练回退链" }));
    await waitFor(() => expect(sent.some((s) => s.type === "model.drill_failover")).toBe(true));
    expect(sent.find((s) => s.type === "model.drill_failover")).toMatchObject({
      type: "model.drill_failover", role: "main",
    });

    await act(async () => {
      emit({ v: 1, type: "model.config_ack",
        message: "演练通过（内置模拟备用）：模拟「供应商A」HTTP 402 后自动切换并收到响应。",
        config: { backend: "openai", base_url: "https://a.example.test/v1", api_key: "sk-***1111",
          model: "model-a", configured: true, active_id: "p-a", providers,
          roles: { main: "p-a", compaction: "", subagent: "", vision: "" },
          fallback_ids: [], health: {} },
        drill: {
          ok: true, mode: "builtin_mock", role: "main", role_label: "主对话",
          chain: [{ id: "p-a", name: "供应商A", model: "model-a" }],
          steps: [
            { id: "p-a", name: "供应商A", model: "model-a", ok: false,
              status: "http_402", detail: "演练注入：模拟 HTTP 402", latency_ms: 0,
              failover_from: "", simulated: true, mock: false },
            { id: "__drill_mock__", name: "内置模拟备用（未联网）", model: "drill-ok",
              ok: true, status: "ok", detail: "", latency_ms: 0,
              failover_from: "p-a", simulated: false, mock: true },
          ],
          primary_id: "p-a", primary_name: "供应商A", winner_id: "__drill_mock__",
          winner_name: "内置模拟备用（未联网）", winner_model: "drill-ok",
          status: "http_402", reason: "演练注入：模拟 HTTP 402",
          simulated_fallback: true, reply: "OK",
          message: "演练通过（内置模拟备用）：模拟「供应商A」HTTP 402 后自动切换并收到响应。",
        },
      });
      await new Promise((r) => setTimeout(r, 30));
    });
    const result = screen.getByLabelText("回退演练结果");
    expect(within(result).getByText("演练通过")).toBeTruthy();
    expect(within(result).getAllByText("内置模拟备用（未联网）").length).toBeGreaterThan(0);
    expect(within(result).getByText("模拟故障")).toBeTruthy();
    expect(within(result).getByText(/失败 · http_402/)).toBeTruthy();
    expect(within(result).getByText(/成功 · 0ms/)).toBeTruthy();
    expect(within(result).getByText("备用回复：OK")).toBeTruthy();
    spy.mockRestore();
  });

  it("指纹定时监控：默认关闭、可自定义间隔并显示趋势", async () => {
    const spy = vi.spyOn(ipc, "send").mockImplementation(async (m: unknown) => { sent.push(m as Record<string, unknown>); });
    const providers = [
      { id: "p-a", name: "供应商A", backend: "openai", base_url: "https://a.example.test/v1",
        api_key: "sk-***1111", model: "model-a", configured: true, active: true },
    ];
    const schedule = {
      enabled: false, interval_minutes: 1440, samples: 1, next_run_at: "",
      last_run_at: "", last_attempt_at: "", last_ok: null, last_verdict: "", last_message: "",
    };
    const config = { backend: "openai", base_url: "https://a.example.test/v1", api_key: "sk-***1111",
      model: "model-a", configured: true, active_id: "p-a", providers,
      roles: { main: "p-a", compaction: "", subagent: "", vision: "" }, fallback_ids: [], health: {},
      fingerprint_schedule: schedule,
      fingerprint_trend: {
        key: "provider:p-a", baseline_id: "fp_1", baseline_at: "2026-12-17T08:00:00Z",
        history_count: 2,
        items: [
          { id: "fp_2", created_at: "2026-12-18T08:00:00Z", passed: 8, total: 8,
            pass_rate: 100, samples_per_probe: 1, avg_latency_ms: 420,
            avg_completion_tokens: 34.4, avg_reasoning_tokens: 29.5,
            returned_models: ["model-a"], verdict: "stable", reasons: [] },
          { id: "fp_1", created_at: "2026-12-17T08:00:00Z", passed: 8, total: 8,
            pass_rate: 100, samples_per_probe: 1, avg_latency_ms: 400,
            avg_completion_tokens: 33, avg_reasoning_tokens: 28,
            returned_models: ["model-a"], verdict: "baseline", reasons: [] },
        ],
      } };
    await openModelPage();
    await act(async () => {
      emit({ v: 1, type: "model.config", config });
      await new Promise((r) => setTimeout(r, 30));
    });
    fireEvent.click(screen.getByRole("button",{name:"健康监测"}));
    const section = screen.getByLabelText("指纹定时监控");
    expect(within(section).getByText("已关闭")).toBeTruthy();
    expect(within(section).getByText(/默认关闭/)).toBeTruthy();
    expect(within(section).getByText(/最近 2 次指纹趋势/)).toBeTruthy();
    expect(within(section).getByText("420ms")).toBeTruthy();

    const toggle = within(section).getByRole("checkbox");
    expect((toggle as HTMLInputElement).checked).toBe(false);
    fireEvent.click(toggle);
    const interval = screen.getByLabelText("指纹检测间隔") as HTMLInputElement;
    expect(interval.value).toBe("1");
    fireEvent.change(interval, { target: { value: "6" } });
    fireEvent.change(screen.getByLabelText("指纹检测间隔单位"), { target: { value: "hour" } });
    fireEvent.click(within(section).getByRole("button", { name: "保存定时" }));
    await waitFor(() => expect(sent.some((s) => s.type === "model.fingerprint_schedule_set")).toBe(true));
    expect(sent.find((s) => s.type === "model.fingerprint_schedule_set")).toMatchObject({
      type: "model.fingerprint_schedule_set", enabled: true, interval_minutes: 360, samples: 1,
    });

    await act(async () => {
      emit({ v: 1, type: "model.config_ack", message: "已开启定时指纹检测：每 6 小时一次",
        config: { ...config, fingerprint_schedule: { ...schedule, enabled: true,
          interval_minutes: 360, next_run_at: "2026-12-19T04:00:00Z" } },
        fingerprint_schedule: { ...schedule, enabled: true,
          interval_minutes: 360, next_run_at: "2026-12-19T04:00:00Z" } });
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(within(section).getByText("已开启")).toBeTruthy();
    expect(within(section).getByText(/下次检测/)).toBeTruthy();
    expect(interval.value).toBe("6");
    spy.mockRestore();
  });

  it("定时指纹漂移/失败事件：更新指纹结果并在页面顶部提醒", async () => {
    const providers = [
      { id: "p-a", name: "供应商A", backend: "openai", base_url: "https://a.example.test/v1",
        api_key: "sk-***1111", model: "model-a", configured: true, active: true },
    ];
    const config = { backend: "openai", base_url: "https://a.example.test/v1", api_key: "sk-***1111",
      model: "model-a", configured: true, active_id: "p-a", providers,
      roles: { main: "p-a", compaction: "", subagent: "", vision: "" }, fallback_ids: [], health: {} };
    const schedule = {
      enabled: true, interval_minutes: 360, samples: 1,
      next_run_at: "2026-12-18T16:00:00Z", last_run_at: "2026-12-18T10:00:00Z",
      last_attempt_at: "2026-12-18T10:00:00Z", last_ok: false, last_verdict: "error",
      last_message: "指纹测量失败：HTTP 502",
    };
    await openModelPage();
    await act(async () => {
      emit({ v: 1, type: "model.config", config });
      await new Promise((r) => setTimeout(r, 30));
    });
    await act(async () => {
      emit({ v: 1, type: "model.fingerprint_event", alert: true, schedule,
        fingerprint: {
          ok: false, key: "provider:p-a",
          provider: { id: "p-a", name: "供应商A", host: "a.example.test", backend: "openai", model: "model-a" },
          message: "指纹测量失败：HTTP 502", error: "HTTP 502",
          snapshot: null, comparison: null, history_count: 0,
        } });
      await new Promise((r) => setTimeout(r, 30));
    });
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toContain("定时指纹检测提醒：指纹测量失败：HTTP 502");
    expect(within(alert).getByRole("button", { name: "查看模型" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button",{name:"健康监测"}));
    const card = screen.getByLabelText("模型指纹结果");
    expect(within(card).getByText(/HTTP 502/)).toBeTruthy();
  });
});

