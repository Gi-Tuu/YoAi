/** 长会话历史默认折叠早期消息、点击/滚动加载更早、切会话重置。 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";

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

function makeHistory(n: number, offset = 0) {
  return Array.from({ length: n }, (_, i) => ({
    idx: i + offset,
    role: i % 2 === 0 ? "user" : "assistant",
    text: `msg-${i + offset}`,
  }));
}

function emit(m: unknown) { for (const l of listeners) l(m); }

const base: SnapshotMsg = {
  v: 1, type: "snapshot",
  sessions: [{ id: "s1", name: "长会话" }, { id: "s2", name: "另一个会话" }],
  current_id: "s1",
  history: makeHistory(100),
  model: "spark-x2.6", facts: {}, goals: [], tools: [], thinking_log: [], write_stats: { events: 0 },
};

describe("历史消息窗口化", () => {
  beforeEach(() => { listeners.clear(); localStorage.clear(); });

  it("100 条默认只渲染最近 40 条，可逐页或全部展开，切会话重置", async () => {
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    emit({ v: 1, type: "ready", protocol: 1, python: "3.13", tools: [], sessions: base.sessions, config: {} });
    emit(base);

    await screen.findByText("msg-99");
    expect(screen.queryByText("msg-0")).toBeNull();
    expect(screen.queryByText("msg-59")).toBeNull();
    expect(screen.getByText("msg-60")).toBeTruthy();
    expect(document.querySelectorAll(".user-turn, .history-run")).toHaveLength(40);
    expect(screen.getByTestId("history-fold-bar").textContent).toContain("60");

    fireEvent.click(screen.getByRole("button", { name: "加载更早 30 条" }));
    await screen.findByText("msg-30");
    expect(screen.queryByText("msg-29")).toBeNull();
    expect(screen.getByTestId("history-fold-bar").textContent).toContain("30");

    fireEvent.click(screen.getByRole("button", { name: "全部展开" }));
    await screen.findByText("msg-0");
    expect(document.querySelectorAll(".user-turn, .history-run")).toHaveLength(100);
    expect(screen.queryByTestId("history-fold-bar")).toBeNull();

    // 切到另一个会话后回到 s1，窗口应重置为最近 40 条
    emit({ ...base, current_id: "s2", history: makeHistory(5, 1000) });
    await screen.findByText("msg-1004");
    emit(base);
    await screen.findByText("msg-99");
    expect(screen.queryByText("msg-0")).toBeNull();
    expect(document.querySelectorAll(".user-turn, .history-run")).toHaveLength(40);
  });
});
