import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

const native = vi.hoisted(() => {
  const state = { maximized: false };
  return {
    state,
    api: {
      isMaximized: vi.fn(async () => state.maximized),
      onResized: vi.fn(async () => () => {}),
      hide: vi.fn(async () => {}),
      minimize: vi.fn(async () => {}),
      toggleMaximize: vi.fn(async () => { state.maximized = !state.maximized; }),
      close: vi.fn(async () => {}),
    },
  };
});

vi.mock("@tauri-apps/api/window", () => ({ getCurrentWindow: () => native.api }));

import { WindowControls } from "../src/components/WindowControls";

describe("右上角圆球窗口控制", () => {
  beforeEach(() => {
    native.state.maximized = false;
    Object.values(native.api).forEach((fn) => (fn as ReturnType<typeof vi.fn>).mockClear());
  });

  it("默认只显示圆球；悬停形变露出图标列：× □ -", () => {
    const { container } = render(<WindowControls onError={vi.fn()} />);
    expect(screen.getByRole("button", { name: "关闭前台并保留后台" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "最小化" })).toBeNull();
    const box = container.querySelector(".window-controls")!;
    fireEvent.mouseEnter(box);
    expect(box.classList.contains("open")).toBe(true);
    expect([...box.querySelectorAll(".orb-action")].map((el) => el.textContent))
      .toEqual(["×", "□", "-"]);
    expect(box.querySelector(".window-control-column")).toBeNull();
    fireEvent.mouseLeave(box);
    expect(box.classList.contains("open")).toBe(false);
    expect(screen.queryByRole("button", { name: "最小化" })).toBeNull();
  });

  it("左键圆球只隐藏前台保留后台，不调用 close", () => {
    render(<WindowControls onError={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "关闭前台并保留后台" }));
    expect(native.api.hide).toHaveBeenCalledTimes(1);
    expect(native.api.close).not.toHaveBeenCalled();
  });

  it("展开列按钮执行关闭到后台 / 放大缩小 / 最小化", async () => {
    const onError = vi.fn();
    const { container } = render(<WindowControls onError={onError} />);
    const box = container.querySelector(".window-controls")!;
    fireEvent.mouseEnter(box);

    fireEvent.click(screen.getByRole("button", { name: "最小化" }));
    expect(native.api.minimize).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "最大化" }));
    await waitFor(() => expect(native.api.toggleMaximize).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole("button", { name: "还原窗口" }).textContent).toBe("□"));

    fireEvent.click(screen.getByRole("button", { name: "关闭到后台" }));
    expect(native.api.hide).toHaveBeenCalledTimes(1);
    expect(native.api.close).not.toHaveBeenCalled();
    expect(onError).not.toHaveBeenCalled();
  });
});