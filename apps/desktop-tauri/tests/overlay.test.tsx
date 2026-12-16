import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

const invokeMock = vi.fn();
vi.mock("@tauri-apps/api/core", () => ({ invoke: (...args: unknown[]) => invokeMock(...args) }));

import { OverlayBarView, OverlayHighlight } from "../src/components/OverlayBar";
import {
  controlOverlay,
  overlayStatusLabel,
  readOverlayState,
  toCssPoint,
  type OverlayState,
} from "../src/lib/overlay";

const RUNNING: OverlayState = {
  active: true, status: "running", goal: "在记事本写一句话", step: 2, max_steps: 12,
  thought: "点一下标题栏", action: "click", target: { x: 600, y: 300 },
  message: "click @ (600, 300)", summary: "",
};

beforeEach(() => invokeMock.mockReset());

describe("overlay 工具函数", () => {
  it("物理像素按 DPI 换算为窗口 CSS 坐标", () => {
    expect(toCssPoint({ x: 600, y: 300 }, 1.5)).toEqual({ x: 400, y: 200 });
    expect(toCssPoint({ x: 600, y: 300 }, 0)).toEqual({ x: 600, y: 300 });
  });

  it("状态文案：running/paused/done/failed/stopped/error", () => {
    expect(overlayStatusLabel(RUNNING)).toBe("执行中");
    expect(overlayStatusLabel({ ...RUNNING, status: "paused" })).toBe("已暂停");
    expect(overlayStatusLabel({ ...RUNNING, active: false, status: "done" })).toBe("已完成");
    expect(overlayStatusLabel({ ...RUNNING, active: false, status: "failed" })).toBe("未完成");
    expect(overlayStatusLabel({ ...RUNNING, active: false, status: "stopped" })).toBe("已停止");
    expect(overlayStatusLabel({ ...RUNNING, status: "error" })).toBe("出错");
    expect(overlayStatusLabel(null)).toBe("");
  });

  it("readOverlayState 透传 state；异常时返回 null；controlOverlay 调 overlay_control", async () => {
    invokeMock.mockResolvedValueOnce(RUNNING);
    await expect(readOverlayState()).resolves.toEqual(RUNNING);
    invokeMock.mockRejectedValueOnce(new Error("no window"));
    await expect(readOverlayState()).resolves.toBeNull();

    invokeMock.mockResolvedValueOnce(undefined);
    await expect(controlOverlay("pause")).resolves.toBe(true);
    expect(invokeMock).toHaveBeenLastCalledWith("overlay_control", { action: "pause" });
    invokeMock.mockRejectedValueOnce(new Error("x"));
    await expect(controlOverlay("stop")).resolves.toBe(false);
  });
});

describe("OverlayHighlight", () => {
  it("无目标不渲染；有目标按 DPI 定位圆环并显示物理坐标", () => {
    const { container, rerender } = render(<OverlayHighlight target={null} dpr={1.5} />);
    expect(container.firstChild).toBeNull();
    rerender(<OverlayHighlight target={{ x: 600, y: 300 }} dpr={1.5} />);
    const ring = screen.getByTestId("overlay-ring");
    expect(ring.style.left).toBe("400px");
    expect(ring.style.top).toBe("200px");
    expect(ring.textContent).toContain("600, 300");
  });
});

describe("OverlayBarView", () => {
  it("运行中显示步数、目标、暂停/停止按钮并触发控制", () => {
    const onControl = vi.fn();
    render(<OverlayBarView state={RUNNING} onControl={onControl} />);
    expect(screen.getByText("执行中")).toBeTruthy();
    expect(screen.getByText("第 2/12 步")).toBeTruthy();
    expect(screen.getByText("在记事本写一句话")).toBeTruthy();
    expect(screen.getByText("click @ (600, 300)")).toBeTruthy();
    fireEvent.click(screen.getByText("暂停"));
    expect(onControl).toHaveBeenLastCalledWith("pause");
    fireEvent.click(screen.getByText("停止"));
    expect(onControl).toHaveBeenLastCalledWith("stop");
  });

  it("暂停中按钮变为继续；已结束时隐藏按钮并展示摘要", () => {
    const onControl = vi.fn();
    const { rerender } = render(
      <OverlayBarView state={{ ...RUNNING, status: "paused" }} onControl={onControl} />,
    );
    expect(screen.getByText("已暂停")).toBeTruthy();
    fireEvent.click(screen.getByText("继续"));
    expect(onControl).toHaveBeenLastCalledWith("resume");

    rerender(<OverlayBarView
      state={{ ...RUNNING, active: false, status: "done", summary: "已写入并保存" }}
      onControl={onControl}
    />);
    expect(screen.getByText("已完成")).toBeTruthy();
    expect(screen.getByText("已写入并保存")).toBeTruthy();
    expect(screen.queryByText("暂停")).toBeNull();
    expect(screen.queryByText("停止")).toBeNull();
  });

  it("无状态不渲染", () => {
    const { container } = render(<OverlayBarView state={null} onControl={() => {}} />);
    expect(container.firstChild).toBeNull();
  });
});