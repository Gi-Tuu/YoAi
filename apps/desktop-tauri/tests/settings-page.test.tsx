/** 设置中心：分类切换、搜索与返回。 */
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { SettingsPage } from "../src/components/SettingsPage";

function setup(extra: Partial<Parameters<typeof SettingsPage>[0]> = {}) {
  const onClose = vi.fn();
  const onTogglePin = vi.fn();
  const onPermissionChange = vi.fn();
  const onPermissionDefaultChange = vi.fn();
  render(<SettingsPage onClose={onClose} onTogglePin={onTogglePin} pins={[]} theme="light" onTheme={vi.fn()} motion onMotion={vi.fn()} onSession={vi.fn()} modelLabel="demo" modelCount={1}
                      offlineDemo={false} schedulerOff={false} permissionLevel="smart"
                      permissionDesc="智能确认" permissionDefault="smart"
                      onPermissionChange={onPermissionChange} onPermissionDefaultChange={onPermissionDefaultChange}
                      {...extra} />);
  return { onClose, onTogglePin, onPermissionChange, onPermissionDefaultChange };
}

afterEach(() => cleanup());

describe("设置中心", () => {
  it("默认显示通用，并能切换到模型页", () => {
    setup();
    expect(screen.getByText("开机自启（托盘后台）")).toBeTruthy();
    fireEvent.click(screen.getByText("模型与用量"));
    expect(screen.getByText("当前模型")).toBeTruthy();
  });

  it("搜索跨分类过滤设置项", () => {
    setup();
    const input = screen.getByLabelText("搜索设置") as HTMLInputElement;
    fireEvent.change(input, { target: { value: "MCP" } });
    expect(screen.getByText("MCP 扩展")).toBeTruthy();
    expect(screen.queryByText("开机自启（托盘后台）")).toBeNull();
  });

  it("点击返回与按 Esc 都会关闭设置", () => {
    const { onClose } = setup();
    fireEvent.click(screen.getByText("← 返回应用"));
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("星球和模型均可自定义固定",()=>{
    const {onTogglePin}=setup({pins:["model"]});
    const pin=screen.getByRole("button",{name:"固定模型"});
    expect(pin.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(pin);
    expect(onTogglePin).toHaveBeenCalledWith("model");
    fireEvent.click(screen.getByLabelText("固定星球"));
    expect(onTogglePin).toHaveBeenCalledWith("galaxy");
    expect(screen.queryByRole("button",{name:"固定对话"})).toBeNull();
  });

  it("外观设置独立控制主题与对话动效",()=>{
    const onTheme=vi.fn(),onMotion=vi.fn();
    setup({onTheme,onMotion});
    fireEvent.click(screen.getByRole("button",{name:"外观与动效"}));
    fireEvent.click(screen.getByText("星夜"));
    fireEvent.click(screen.getByRole("switch",{name:"对话动效"}));
    expect(onTheme).toHaveBeenCalledWith("dark");
    expect(onMotion).toHaveBeenCalledWith(false);
  });

  it("权限与安全：切换当前会话权限档位", () => {
    const { onPermissionChange } = setup();
    fireEvent.click(screen.getByRole("button",{name:"权限与安全"}));
    const select = screen.getByLabelText("当前会话权限档位") as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "manual" } });
    expect(onPermissionChange).toHaveBeenCalledWith("manual");
  });

  it("权限与安全：切换新会话默认档位", () => {
    const { onPermissionDefaultChange } = setup();
    fireEvent.click(screen.getByRole("button",{name:"权限与安全"}));
    const select = screen.getByLabelText("新会话默认权限档位") as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "readonly" } });
    expect(onPermissionDefaultChange).toHaveBeenCalledWith("readonly");
  });

  it("关于页：手动检查更新与一键更新", () => {
    const onCheckUpdate = vi.fn();
    setup({ onCheckUpdate });
    fireEvent.click(screen.getByRole("button",{name:"关于"}));
    fireEvent.click(screen.getByText("检查更新"));
    expect(onCheckUpdate).toHaveBeenCalledTimes(1);
    cleanup();

    const install = vi.fn();
    setup({
      onInstallUpdate: install,
      updateState: { phase: "available", info: { currentVersion: "0.1.0", version: "0.1.1", body: "新功能" } },
    });
    fireEvent.click(screen.getByRole("button",{name:"关于"}));
    expect(screen.getByText(/发现新版本 v0.1.1/)).toBeTruthy();
    fireEvent.click(screen.getByText("更新到 v0.1.1"));
    expect(install).toHaveBeenCalledTimes(1);
  });

  it("关于页：可关闭启动时自动检查更新", () => {
    const onToggleAutoCheckUpdate = vi.fn();
    setup({ autoCheckUpdate: true, onToggleAutoCheckUpdate });
    fireEvent.click(screen.getByRole("button",{name:"关于"}));
    const sw = screen.getByRole("switch", { name: "启动时自动检查更新" });
    expect(sw.getAttribute("aria-checked")).toBe("true");
    fireEvent.click(sw);
    expect(onToggleAutoCheckUpdate).toHaveBeenCalledWith(false);
  });

  it("关于页：显示更新失败原因并可重新检查", () => {
    const onCheckUpdate = vi.fn();
    setup({ onCheckUpdate, updateState: { phase: "error", error: "network down" } });
    fireEvent.click(screen.getByRole("button",{name:"关于"}));
    expect(screen.getByText(/更新失败：network down/)).toBeTruthy();
    fireEvent.click(screen.getByText("重新检查"));
    expect(onCheckUpdate).toHaveBeenCalledTimes(1);
  });
});