import { describe, expect, it, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen } from "@testing-library/react";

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

describe("右上角悬浮窗圆球", () => {
  beforeEach(() => {
    native.state.maximized = false;
    Object.values(native.api).forEach((fn) => (fn as ReturnType<typeof vi.fn>).mockClear());
  });

  it("点击小圆球进入悬浮窗，不隐藏也不关闭窗口", () => {
    const onFloat = vi.fn();
    const { container } = render(<WindowControls onError={vi.fn()} onFloat={onFloat} />);
    const box = container.querySelector(".window-controls")!;
    fireEvent.mouseEnter(box);
    fireEvent.click(screen.getByRole("button", { name: "进入悬浮窗" }));
    expect(onFloat).toHaveBeenCalledTimes(1);
    expect(native.api.hide).not.toHaveBeenCalled();
    expect(native.api.close).not.toHaveBeenCalled();
  });

  it("悬停片刻后圆球形变为椭圆，露出 × □ - 图标列", async () => {
    const { container } = render(<WindowControls onError={vi.fn()} onFloat={vi.fn()} />);
    const box = container.querySelector(".window-controls")!;
    fireEvent.mouseEnter(box);
    expect(screen.queryByRole("button", { name: "最小化" })).toBeNull();
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 320)); });
    expect(box.classList.contains("open")).toBe(true);
    expect([...box.querySelectorAll(".orb-action")].map((el) => el.textContent))
      .toEqual(["×", "□", "-"]);
    expect(box.querySelector(".window-control-column")).toBeNull();
    fireEvent.mouseLeave(box);
    expect(box.classList.contains("open")).toBe(false);
    expect(screen.queryByRole("button", { name: "最小化" })).toBeNull();
  });

  it("展开后的三个图标执行关闭到后台 / 最大化 / 最小化", async () => {
    const onError = vi.fn();
    const { container } = render(<WindowControls onError={onError} onFloat={vi.fn()} />);
    const box = container.querySelector(".window-controls")!;
    fireEvent.mouseEnter(box);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 320)); });

    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "最小化" })); });
    expect(native.api.minimize).toHaveBeenCalledTimes(1);

    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "最大化" })); });
    expect(native.api.toggleMaximize).toHaveBeenCalledTimes(1);

    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "关闭到后台" })); });
    expect(native.api.hide).toHaveBeenCalledTimes(1);
  });
});