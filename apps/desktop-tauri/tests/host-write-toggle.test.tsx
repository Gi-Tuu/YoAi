import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";

const setHostWrite = vi.fn(async (_enabled: boolean) => {});
vi.mock("../src/lib/ipc", () => ({
  ipc: { setHostWrite: (enabled: boolean) => setHostWrite(enabled) },
}));

import { ComposerPanel, type ComposerPanelProps } from "../src/app/ComposerPanel";

function props(overrides: Partial<ComposerPanelProps> = {}): ComposerPanelProps {
  const noop = (() => {}) as never;
  return {
    motion: false, working: false, revealId: "", theme: "light", busy: false, ready: true,
    fileTransfers: 0, input: "", dropActive: false, fileHover: false, readingFile: "",
    queueBurst: 0, percent: 0, contextLabel: "", contextBarRef: { current: null },
    modelMenuOpen: false, setModelMenuOpen: noop, modelOptions: [], snap: null,
    agentMode: "normal", agentModes: [{ id: "normal", label: "普通" }],
    permission: { level: "smart", description: "", hostWrite: false },
    composerRef: { current: null }, attachments: [], commandMatches: [],
    commandTabPulling: false, commandPulse: 0, setQueueSlot: noop,
    showJumpBottom: false, setErr: noop, onDragOver: noop, onDragLeave: noop,
    onDrop: noop, onPickAttachment: noop, onOpenCommandPalette: noop,
    onComposerChange: noop, onFiles: noop, onSend: noop, onCancel: noop,
    onScrollToBottom: noop,
    ...overrides,
  } as unknown as ComposerPanelProps;
}

describe("放开写入会话开关", () => {
  it("位于「指令 /」右侧，默认关闭，点击请求开启", () => {
    setHostWrite.mockClear();
    render(<ComposerPanel {...props()} />);
    const group = screen.getByRole("group", { name: "输入区工具" });
    const buttons = [...group.querySelectorAll("button")];
    expect(buttons[1]?.getAttribute("aria-label")).toBe("指令 /");
    expect(buttons[2]).toBe(screen.getByRole("button", { name: "放开写入（当前会话）" }));
    const btn = screen.getByRole("button", { name: "放开写入（当前会话）" });
    expect(btn.getAttribute("aria-pressed")).toBe("false");
    expect(btn.className).not.toContain("is-on");
    fireEvent.click(btn);
    expect(setHostWrite).toHaveBeenCalledWith(true);
  });

  it("开启态显示 is-on 且点击请求关闭", () => {
    setHostWrite.mockClear();
    render(<ComposerPanel {...props({ permission: { level: "full", description: "", hostWrite: true } })} />);
    const btn = screen.getByRole("button", { name: "放开写入（当前会话）" });
    expect(btn.getAttribute("aria-pressed")).toBe("true");
    expect(btn.className).toContain("is-on");
    fireEvent.click(btn);
    expect(setHostWrite).toHaveBeenCalledWith(false);
  });
});
