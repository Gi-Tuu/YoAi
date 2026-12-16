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

describe("右上角竖向胶囊窗口控制", () => {
  beforeEach(() => {
    native.state.maximized = false;
    Object.values(native.api).forEach((fn) => (fn as ReturnType<typeof vi.fn>).mockClear());
  });

  it("顶部红球点击进入悬浮窗，不隐藏也不关闭窗口", () => {
    const onFloat = vi.fn();
    render(<WindowControls onError={vi.fn()} onFloat={onFloat} />);
    fireEvent.click(screen.getByRole("button", { name: "进入悬浮窗" }));
    expect(onFloat).toHaveBeenCalledTimes(1);
    expect(native.api.hide).not.toHaveBeenCalled();
    expect(native.api.close).not.toHaveBeenCalled();
  });

  it("默认只露圆球，悬停展开的胶囊内含 × □ - 图标", () => {
    const { container } = render(<WindowControls onError={vi.fn()} onFloat={vi.fn()} />);
    const box = container.querySelector(".window-controls")!;
    expect(box).toBeTruthy();
    expect([...box.querySelectorAll(".orb-action")].map((el) => el.textContent))
      .toEqual(["×", "□", "-"]);
    expect(screen.getByRole("button", { name: "最小化" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "关闭到后台" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "最大化" })).toBeTruthy();
  });

  it("三个图标执行关闭到后台 / 最大化 / 最小化", async () => {
    render(<WindowControls onError={vi.fn()} onFloat={vi.fn()} />);

    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "最小化" })); });
    expect(native.api.minimize).toHaveBeenCalledTimes(1);

    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "最大化" })); });
    expect(native.api.toggleMaximize).toHaveBeenCalledTimes(1);

    await act(async () => { fireEvent.click(screen.getByRole("button", { name: "关闭到后台" })); });
    expect(native.api.hide).toHaveBeenCalledTimes(1);
  });
});