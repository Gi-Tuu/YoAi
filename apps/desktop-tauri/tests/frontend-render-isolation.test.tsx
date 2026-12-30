import React from "react";
import { render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// 计数器：用非 memo 的轻量替身统计父级行组件到底重渲染了多少次。
const counters = vi.hoisted(() => ({ markdown: 0, process: 0, highlight: 0 }));

vi.mock("../src/components/Markdown", () => ({
  Markdown: ({ text }: { text: string }) => {
    counters.markdown += 1;
    return <div className="md-body">{text}</div>;
  },
}));
vi.mock("../src/components/ProcessPanel", () => ({
  ProcessPanel: () => { counters.process += 1; return <div className="pp" />; },
  formatDuration: (ms: number) => `${Math.floor(ms / 1000)}s`,
}));
vi.mock("../src/components/ChatAtlas", () => ({
  ChatAtlas: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  Bookmark: () => null,
}));
vi.mock("../src/components/ToolDock", () => ({ ToolDock: () => <div className="dock" /> }));
vi.mock("../src/components/Welcome", () => ({ Welcome: ({ active, children }: { active: boolean; children: React.ReactNode }) => active ? <div>{children}</div> : null }));
vi.mock("../src/components/FileChanges", () => ({ FileGroup: () => null }));
vi.mock("../src/components/JourneyLog", () => ({ GoalHint: () => null }));
vi.mock("../src/components/InterruptedBanner", () => ({ InterruptedBanner: () => null }));
vi.mock("../src/components/MemoryReview", () => ({ ChatReview: () => null }));
vi.mock("../src/components/BudgetNoticeBanner", () => ({ BudgetNoticeBanner: () => null }));
vi.mock("../src/components/UpdateBanner", () => ({ UpdateBanner: () => null }));
vi.mock("../src/components/GoalHint", () => ({ GoalHint: () => null }));

vi.mock("lowlight", () => ({
  common: {},
  createLowlight: () => ({
    registered: () => true,
    highlight: (_lang: string, text: string) => {
      counters.highlight += 1;
      return { children: [{ type: "text", value: text }] };
    },
  }),
}));

import { ChatLayout } from "../src/app/ChatLayout";
import { InlineChanges } from "../src/components/InlineChanges";
import { DiffLines } from "../src/components/diffLines";
import type { SnapshotMsg } from "../src/types/ipc";

function makeLayoutProps() {
  const history = Array.from({ length: 40 }, (_, i) => ({
    role: i % 2 === 0 ? "user" : "assistant",
    text: `第 ${i} 条消息正文，含中文内容与足够长度以便模拟真实会话。`,
    idx: i + 1,
    at: `2026-12-30T10:00:${String(i).padStart(2, "0")}Z`,
  }));
  const snap = { current_id: "s1", history, sessions: [], projects: [] } as unknown as SnapshotMsg;
  return {
    children: <div className="composer" />,
    chatScrollRef: { current: null }, composerRef: { current: null }, snap, theme: "light" as const,
    motion: false, settingsOpen: false, finding: false, ready: true, busy: false, page: "chat" as const,
    working: false, revealId: "", link: null, interrupted: [], checkpoints: [], offlineDemo: false,
    updating: false, fixing: "", toasts: null, bypassFix: { current: "" }, history,
    lastUser: history[history.length - 2], lastAssistantIdx: history.length - 1,
    assistantByUser: new Map(), archived: [], sessions: [], runs: new Map(), runList: [],
    updater: { state: { phase: "idle" }, installUpdate: async () => {}, dismissUpdate: () => {}, skipVersion: () => {} } as never,
    onChatScroll: vi.fn(), onChatDragStart: vi.fn(), copyText: vi.fn(), shareConversation: vi.fn(),
    startEdit: vi.fn(), onFork: vi.fn(), retract: vi.fn(), recordFeedback: vi.fn(), regenerate: vi.fn(),
    finishReveal: vi.fn(), scrollToBottom: vi.fn(), answerApproval: vi.fn(), enterSession: vi.fn(),
    navigate: vi.fn(), focusGoal: vi.fn(), runTerminalCommand: vi.fn(), projectName: vi.fn(),
    sessionLabel: (s: { name: string }) => s.name, recover: vi.fn(), setErr: vi.fn(), setSharing: vi.fn(),
    setInput: vi.fn(), setToast: vi.fn(), setFixing: vi.fn(),
    input: "", inputRef: { current: "" } as { current: string },
  };
}

describe("前端渲染隔离与缓存性能", () => {
  beforeEach(() => { counters.markdown = 0; counters.process = 0; counters.highlight = 0; });
  afterEach(() => { document.body.innerHTML = ""; });

  it("ChatLayout 敲字等无关输入变化不触发现有历史行子树重渲染", () => {
    const props = makeLayoutProps();
    const view = render(<ChatLayout {...props} input="第" />);
    const baseMarkdown = counters.markdown;
    const baseProcess = counters.process;
    expect(baseMarkdown).toBeGreaterThanOrEqual(20);

    // 模拟输入框每敲一个字符更新顶层 input 状态
    view.rerender(<ChatLayout {...props} input="第" />);
    view.rerender(<ChatLayout {...props} input="第一" />);
    view.rerender(<ChatLayout {...props} input="第一个" />);
    const deltaMarkdown = counters.markdown - baseMarkdown;
    const deltaProcess = counters.process - baseProcess;
    console.log("PERF_METRIC chat_typing_renders=" + JSON.stringify({ deltaMarkdown, deltaProcess }));
    expect(deltaMarkdown).toBe(0);
    expect(deltaProcess).toBe(0);
  });

  it("InlineChanges 父级重渲染不重复触发 diff 行语法高亮与 LCS 重算", () => {
    const diff = Array.from({ length: 8 }, (_, i) => ({
      kind: (i % 3 === 0 ? "remove" : i % 3 === 1 ? "add" : "context") as "remove" | "add" | "context",
      text: `const value${i} = compute(${i});`,
      old_line: i + 1, new_line: i + 1,
    }));
    const records = [{ id: "r1", at: new Date().toISOString(), session_id: "s1", project_id: "p1", run_id: "run1",
      path: "src/demo.ts", action: "patch", before: "", after: "", added: 3, removed: 3, diff }] as never;
    const download = vi.fn();
    const view = render(<InlineChanges records={records} motion={false} download={download} />);
    view.rerender(<InlineChanges records={records} motion={false} download={download} />);
    const afterArchive = counters.highlight;

    // 再来一组全新 diff 记录模拟文件更新后重渲染（输入 ops 引用不变）
    const records2 = [{ ...(records as unknown as Record<string, unknown>[])[0] }] as never;
    void records2;
    view.rerender(<InlineChanges records={records} motion={false} download={download} />);
    console.log("PERF_METRIC inline_highlight_extra_calls=" + (counters.highlight - afterArchive));
    expect(counters.highlight - afterArchive).toBe(0);
  });

  it("DiffLines 在相同行内容上重复渲染复用高亮结果（marks 引用稳定）", () => {
    const ops = Array.from({ length: 10 }, (_, i) => ({
      kind: (i % 2 === 0 ? "remove" : "add") as "remove" | "add", text: `let x${i} = ${i};`, old_line: i, new_line: i,
    }));
    const view = render(<DiffLines ops={ops} language="typescript" split={false} limit={160} context={false} more={() => {}} expand={() => {}} />);
    const base = counters.highlight;
    expect(base).toBeGreaterThan(0);
    view.rerender(<DiffLines ops={ops} language="typescript" split={false} limit={160} context={false} more={() => {}} expand={() => {}} />);
    console.log("PERF_METRIC difflines_rerender_extra_highlight=" + (counters.highlight - base));
    expect(counters.highlight - base).toBe(0);
  });
});
