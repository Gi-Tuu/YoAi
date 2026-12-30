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

  it("「临时问这段」胶囊随页面滚动跟随选区、滚出可视区隐藏、滚回恢复且零重渲染", async () => {
    let currentRect = new DOMRect(100, 200, 160, 30);
    const origRangeRect = Range.prototype.getBoundingClientRect;
    Range.prototype.getBoundingClientRect = () => currentRect;

    const view = render(<App />);
    try {
      await act(async () => {
        emit({
          v: 1, type: "snapshot",
          sessions: [{ id: "s1", name: "测试会话" }], current_id: "s1",
          history: [{ role: "assistant", text: "这是一段用来测试滚动跟随的回复内容", idx: 1, at: "2026-12-30T10:00:00Z" }],
          model: "test-model", facts: {}, goals: [], write_stats: {}, tools: [], thinking_log: [],
        });
        await new Promise((r) => setTimeout(r, 50));
      });

      const scroller = document.querySelector<HTMLElement>(".chat-scroll")!;
      scroller.getBoundingClientRect = () => new DOMRect(0, 100, 800, 500); // top=100, bottom=600

      // 先测无胶囊时纯滚动自身引起的 App 重渲染基线（如回到底部悬浮按钮显隐）
      await act(async () => {
        scroller.dispatchEvent(new Event("scroll"));
        await new Promise((r) => setTimeout(r, 50));
      });
      appRenderStat.count = 0;
      await act(async () => {
        scroller.dispatchEvent(new Event("scroll"));
        await new Promise((r) => setTimeout(r, 50));
      });
      const baselineRenders = appRenderStat.count;

      const p = document.querySelector(".chat-scroll p") || scroller;
      const range = document.createRange();
      range.selectNodeContents(p);
      const sel = window.getSelection()!;
      sel.removeAllRanges();
      sel.addRange(range);

      await act(async () => {
        fireEvent.mouseUp(document);
        await new Promise((r) => setTimeout(r, 30));
      });
      const tip = document.querySelector<HTMLButtonElement>(".sidechat-selection-tip")!;
      expect(tip).toBeTruthy();
      expect(tip.style.top).toBe("238px"); // 初始 230 + 8

      appRenderStat.count = 0;
      // 模拟向上滚动：选区上移 50px
      currentRect = new DOMRect(120, 150, 160, 30); // bottom=180, left=120, center=200
      await act(async () => {
        scroller.dispatchEvent(new Event("scroll"));
        await new Promise((r) => setTimeout(r, 50));
      });
      expect(tip.style.top).toBe("188px");
      expect(tip.style.left).toBe("200px");
      expect(tip.style.display).not.toBe("none");
      // 复用原 DOM 节点就地更新位置，跟随逻辑没有引入额外 React 重渲染
      expect(document.querySelector(".sidechat-selection-tip")).toBe(tip);
      expect(appRenderStat.count).toBeLessThanOrEqual(baselineRenders);

      // 选区完全滚到聊天可视区上方：胶囊暂时隐藏但保留在 DOM
      currentRect = new DOMRect(120, 20, 160, 30); // bottom=50 < box.top=100
      await act(async () => {
        scroller.dispatchEvent(new Event("scroll"));
        await new Promise((r) => setTimeout(r, 50));
      });
      expect(tip.style.display).toBe("none");

      // 滚回可视区：自动恢复显示并跟随新位置
      currentRect = new DOMRect(140, 250, 160, 30); // bottom=280, center=220
      await act(async () => {
        scroller.dispatchEvent(new Event("scroll"));
        await new Promise((r) => setTimeout(r, 50));
      });
      expect(tip.style.display).toBe("");
      expect(tip.style.top).toBe("288px");
      expect(tip.style.left).toBe("220px");
      expect(appRenderStat.count).toBeLessThanOrEqual(baselineRenders + 1);
    } finally {
      Range.prototype.getBoundingClientRect = origRangeRect;
      view.unmount();
    }
  }, 20000);
});


