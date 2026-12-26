import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { invoke } from "@tauri-apps/api/core";
import { OverlayBarView } from "../src/components/OverlayBar";
import { ComputerSteerCard } from "../src/components/ProcessPanel";
import { formatOverlayElapsed, overlayActionLabel, sendOverlaySteer } from "../src/lib/overlay";
import { startVoiceInput } from "../src/lib/voice";

vi.mock("@tauri-apps/api/core", () => ({
  invoke: vi.fn(async () => null),
}));

describe("第三批：插话 API 与展示辅助", () => {
  beforeEach(() => {
    vi.mocked(invoke).mockReset();
    vi.mocked(invoke).mockResolvedValue(null);
  });

  it("sendOverlaySteer 通过 overlay_steer 发送文本，空文本直接拒绝", async () => {
    expect(await sendOverlaySteer("   ")).toBe(false);
    expect(invoke).not.toHaveBeenCalled();
    expect(await sendOverlaySteer("先别点关闭按钮")).toBe(true);
    expect(invoke).toHaveBeenCalledWith("overlay_steer", { text: "先别点关闭按钮" });
  });

  it("动作中文名与耗时格式化", () => {
    expect(overlayActionLabel("click")).toBe("点击");
    expect(overlayActionLabel("type")).toBe("输入文字");
    expect(formatOverlayElapsed(75)).toBe("1分15秒");
    expect(formatOverlayElapsed(8)).toBe("8s");
  });

  it("OverlayBarView 显示动作名/耗时/进度条，暂停时发送插话自动触发 resume", async () => {
    const onControl = vi.fn();
    const onSteer = vi.fn(async () => true);
    render(
      <OverlayBarView
        state={{ active: true, status: "paused", step: 2, max_steps: 8, action: "type", elapsed_s: 15, goal: "输入资料" }}
        onControl={onControl}
        onSteer={onSteer}
      />
    );
    expect(screen.getByTestId("overlay-action").textContent).toBe("输入文字");
    expect(screen.getByTestId("overlay-elapsed").textContent).toBe("15s");
    expect(screen.getByTestId("overlay-progress")).toBeTruthy();
    fireEvent.change(screen.getByTestId("overlay-steer-input"), { target: { value: "改去保存文档" } });
    fireEvent.click(screen.getByRole("button", { name: "发送并继续" }));
    await waitFor(() => expect(onSteer).toHaveBeenCalledWith("改去保存文档"));
    expect(onControl).toHaveBeenCalledWith("resume");
  });

  it("ComputerSteerCard 在非电脑任务或 inactive 时不渲染，运行中可插话", async () => {
    const { container, rerender } = render(<ComputerSteerCard state={null} />);
    expect(container.firstChild).toBeNull();
    const onSteer = vi.fn(async () => true);
    rerender(
      <ComputerSteerCard
        state={{ active: true, status: "running", step: 1, max_steps: 5, thought: "寻找输入框", elapsed_s: 3 }}
        onSteer={onSteer}
      />
    );
    expect(screen.getByTestId("computer-steer-card")).toBeTruthy();
    fireEvent.change(screen.getByTestId("computer-steer-input"), { target: { value: "去右上角" } });
    fireEvent.click(screen.getByRole("button", { name: "发送插话" }));
    await waitFor(() => expect(onSteer).toHaveBeenCalledWith("去右上角"));
  });
});

describe("语音输入双路径", () => {
  beforeEach(() => {
    vi.mocked(invoke).mockReset();
    vi.mocked(invoke).mockResolvedValue(null);
  });

  it("无 Web Speech 时回退触发 Windows 系统语音听写命令", async () => {
    let statusMsg = "";
    startVoiceInput({ onText: () => {}, onStatus: (m) => { statusMsg = m; }, win: {} });
    await waitFor(() => expect(vi.mocked(invoke)).toHaveBeenCalledWith("trigger_system_dictation"));
    expect(statusMsg).toContain("Win+H");
  });

  it("有 Web Speech 时把识别文本回调给 onText，不触发系统听写", () => {
    class FakeRec {
      lang = "";
      interimResults = false;
      continuous = false;
      onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }>> }) => void) | null = null;
      onerror: ((e: { error?: string }) => void) | null = null;
      onend: (() => void) | null = null;
      start() { this.onresult?.({ results: [{ 0: { transcript: "点击保存按钮" }, length: 1 }] }); }
      stop() {}
    }
    const texts: string[] = [];
    startVoiceInput({ onText: (t) => texts.push(t), win: { SpeechRecognition: FakeRec as unknown } });
    expect(texts).toEqual(["点击保存按钮"]);
    expect(vi.mocked(invoke)).not.toHaveBeenCalledWith("trigger_system_dictation");
  });
});
