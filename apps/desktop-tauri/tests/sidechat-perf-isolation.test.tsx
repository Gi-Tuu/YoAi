/** 回归：临时对话的开关、流式 delta 与关闭绝不触发 <App> 顶层重渲染，且最终文本不丢不重。 */
import { describe, it, vi, expect, beforeEach, afterEach } from "vitest";
import { render, act, fireEvent, cleanup } from "@testing-library/react";

const tauriListeners: Array<(m: unknown) => void> = [];
vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => ({})) }));
vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(async (_ev: string, cb: (e: { payload: unknown }) => void) => {
    const fn = (m: unknown) => cb({ payload: m });
    tauriListeners.push(fn);
    return () => {};
  }),
}));

const appRenderStat = { count: 0 };
vi.mock("../src/lib/panels", async (importOriginal) => {
  const mod = await importOriginal<Record<string, unknown>>();
  return {
    ...mod,
    usePanelHost: (h: unknown) => {
      appRenderStat.count += 1;
      return (mod.usePanelHost as (x: unknown) => unknown)(h);
    },
  };
});

import App from "../src/App";

function emit(m: unknown) {
  for (const l of [...tauriListeners]) l(m);
}

(Range.prototype as unknown as Record<string, unknown>).getBoundingClientRect = () => new DOMRect(100, 100, 200, 20);

describe("SideChat 渲染隔离与流式完整性", () => {
  beforeEach(() => {
    tauriListeners.length = 0;
    localStorage.clear();
    appRenderStat.count = 0;
  });
  afterEach(() => {
    cleanup();
    document.body.innerHTML = "";
  });

  it("临时对话开关、流式 delta 与关闭不触发 App 重渲染，最终文本完整不重复", async () => {
    const history = Array.from({ length: 40 }, (_, i) => ({
      role: i % 2 === 0 ? "user" : "assistant",
      text: `第 ${i} 条历史消息内容`,
      idx: i + 1,
      at: "2026-12-30T10:00:00Z",
    }));
    const snap = {
      v: 1, type: "snapshot",
      sessions: [{ id: "s1", name: "测试会话" }], current_id: "s1",
      history, model: "test-model", facts: {}, goals: [], write_stats: {}, tools: [], thinking_log: [],
    };

    // 用 usePanelHost 调用计数精确衡量 App 函数体执行次数
    const view = render(<App />);
    await act(async () => {
      emit({ v: 1, type: "ready", tools: [], sessions: [{ id: "s1", name: "测试会话" }], config: {} });
      emit(snap);
      await new Promise((r) => setTimeout(r, 30));
    });

    const target = document.querySelector(".chat-scroll p") || document.querySelector(".chat-scroll") || view.container.firstChild!;
    const range = document.createRange();
    range.selectNodeContents(target);
    const sel = window.getSelection()!;
    sel.removeAllRanges();
    sel.addRange(range);

    fireEvent.mouseUp(document);
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    const tipBtn = document.querySelector<HTMLButtonElement>(".sidechat-selection-tip");
    expect(tipBtn).toBeTruthy();
    expect(tipBtn!.textContent).toBe("临时问这段");

    // 点击胶囊：App 只清浮钮一次，抽屉由 SideChatHost 打开
    await act(async () => {
      tipBtn!.click();
      emit({
        v: 1, type: "sidechat.state", open: true, busy: true, allow_write: false,
        source_session_id: "s1", source_session_name: "测试会话", context_chars: 1000,
        turns: [{ id: "t1", q: "> 引文", a: "", state: "running", tools: [], error: "" }], approval: null,
      });
    });
    expect(document.querySelector(".sidechat-drawer")).toBeTruthy();

    appRenderStat.count = 0;
    // 连续注入多组流式 delta + 中途工具状态推送 + 最终权威 state
    await act(async () => {
      emit({ v: 1, type: "sidechat.delta", id: "t1", text: "你好" });
      emit({ v: 1, type: "sidechat.delta", id: "t1", text: "，世界" });
      await new Promise((r) => setTimeout(r, 60)); // 跨过 rAF 帧
    });
    expect(appRenderStat.count).toBe(0);

    await act(async () => {
      emit({ v: 1, type: "sidechat.delta", id: "t1", text: "！" });
      emit({
        v: 1, type: "sidechat.state", open: true, busy: false, allow_write: false,
        source_session_id: "s1", source_session_name: "测试会话", context_chars: 1000,
        turns: [{ id: "t1", q: "> 引文", a: "你好，世界！", state: "done", tools: [], error: "" }], approval: null,
      });
      await new Promise((r) => setTimeout(r, 60));
    });
    expect(appRenderStat.count).toBe(0);
    const answer = document.querySelector(".sidechat-a")?.textContent ?? "";
    expect(answer).toContain("你好，世界！");
    expect(answer.split("你好，世界！").length).toBe(2); // 只出现一次，无重复拼接

    // 关闭：不发新主聊天消息，仅由宿主本地关闭 + state 广播
    const closeBtn = document.querySelector<HTMLButtonElement>(".sidechat-close")!;
    await act(async () => {
      closeBtn.click();
      emit({
        v: 1, type: "sidechat.state", open: false, busy: false, allow_write: false,
        source_session_id: "", source_session_name: "", context_chars: 0, turns: [], approval: null,
      });
    });
    expect(appRenderStat.count).toBe(0);
    expect(document.querySelector(".sidechat-drawer")).toBeNull();
  }, 30000);
});


