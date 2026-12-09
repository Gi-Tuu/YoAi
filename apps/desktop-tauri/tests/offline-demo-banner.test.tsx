/** 回归：没配真实网关时，UI 必须明确提示"离线演示"，不能让人误以为是真 AI。
 *  2026-12-09：别人安装 exe 后没有 .env，会静默降级到 DemoModel。 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, act } from "@testing-library/react";

const listeners: Set<(m: unknown) => void> = new Set();
vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(async (_ev: string, cb: (e: { payload: unknown }) => void) => {
    listeners.add((m) => cb({ payload: m }));
    return () => {};
  }),
}));

import App from "../src/App";
import type { SnapshotMsg } from "../src/types/ipc";

function baseSnap(over: Partial<SnapshotMsg> = {}): SnapshotMsg {
  return {
    v: 1, type: "snapshot",
    sessions: [{ id: "s1", name: "测试会话" }],
    current_id: "s1",
    history: [],
    model: "demo",
    model_id: "demo",
    model_options: [{ id: "demo", label: "离线 Demo" }],
    facts: {}, goals: [], write_stats: {}, tools: [], thinking_log: [],
    ...over,
  };
}

function emit(m: unknown) { for (const l of listeners) l(m); }

async function renderWithSnap(s: SnapshotMsg) {
  render(<App />);
  await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
  await act(async () => {
    emit({ v: 1, type: "ready", protocol: 1, python: "3.13", tools: [], sessions: [], config: {} });
    emit(s);
    await new Promise((r) => setTimeout(r, 50));
  });
}

describe("离线演示提示", () => {
  beforeEach(() => { listeners.clear(); localStorage.clear(); });

  it("model_id=demo 时显示醒目的离线演示横幅", async () => {
    await renderWithSnap(baseSnap());
    const banner = await screen.findByRole("status", { name: "模型配置提示" });
    expect(banner.textContent).toContain("离线演示");
    expect(banner.textContent).toContain("配置");
  });

  it("配了真实网关（model_id=openai）时不显示横幅", async () => {
    await renderWithSnap(baseSnap({
      model: "spark-x2.6", model_id: "openai",
      model_options: [{ id: "openai", label: "spark-x2.6" }, { id: "demo", label: "离线 Demo" }],
    }));
    expect(screen.queryByRole("status", { name: "模型配置提示" })).toBeNull();
  });

  it("model_id 缺失但只有 demo 选项时也应提示", async () => {
    await renderWithSnap(baseSnap({
      model_id: undefined,
      model_options: [{ id: "demo", label: "离线 Demo" }],
    }));
    const banner = await screen.findByRole("status", { name: "模型配置提示" });
    expect(banner.textContent).toContain("离线演示");
  });
});
