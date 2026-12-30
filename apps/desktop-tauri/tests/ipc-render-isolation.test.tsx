/** 回归：非任务流消息（用量/权限/模型配置回包等）不再触发 <App> 顶层重渲染与 runs Map 重建。 */
import { describe, it, vi, expect, beforeEach, afterEach } from "vitest";
import { render, act, cleanup } from "@testing-library/react";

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

describe("IPC 消息分流与无效重渲染隔离", () => {
  beforeEach(() => {
    tauriListeners.length = 0;
    localStorage.clear();
    appRenderStat.count = 0;
  });
  afterEach(() => {
    cleanup();
    document.body.innerHTML = "";
  });

  it("大量非任务流回包与纯 delta 不触发 App 重渲染，真实任务事件仍正常驱动", async () => {
    const view = render(<App />);
    await act(async () => {
      emit({ v: 1, type: "ready", tools: [], sessions: [{ id: "s1", name: "测试会话" }], config: {} });
      emit({
        v: 1, type: "snapshot",
        sessions: [{ id: "s1", name: "测试会话" }], current_id: "s1",
        history: [], model: "test-model", facts: {}, goals: [], write_stats: {}, tools: [], thinking_log: [],
      });
      await new Promise((r) => setTimeout(r, 50));
    });

    const before = appRenderStat.count;
    await act(async () => {
      for (let i = 0; i < 20; i++) {
        emit({ v: 1, type: "usage.state", report: { runs: i } });
        emit({ v: 1, type: "model.config_ack", message: "ok", config: {} });
        emit({ v: 1, type: "event", task_id: "t1", run_id: "r1", seq: i + 1, event: "delta", data: { round: 0, text: "字" } });
      }
      await new Promise((r) => setTimeout(r, 60));
    });
    expect(appRenderStat.count - before).toBe(0);

    // 真实任务 running 状态与 final 依然要进入任务流（不因为过滤而丢失）
    await act(async () => {
      emit({ v: 1, type: "status", task_id: "t1", run_id: "r1", seq: 100, state: "running" });
      await new Promise((r) => setTimeout(r, 40));
    });
    expect(appRenderStat.count).toBeGreaterThan(before);
    expect(view.container).toBeTruthy();
  });
});
