/** 设置中心：分类切换、搜索与返回。 */
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { SettingsPage } from "../src/components/SettingsPage";

function setup() {
  const onClose = vi.fn();
  const onOpenPage = vi.fn();
  const onPermissionChange = vi.fn();
  const onPermissionDefaultChange = vi.fn();
  render(<SettingsPage onClose={onClose} onOpenPage={onOpenPage} modelLabel="demo" modelCount={1}
                      offlineDemo={false} schedulerOff={false} permissionLevel="smart"
                      permissionDesc="智能确认" permissionDefault="smart"
                      onPermissionChange={onPermissionChange} onPermissionDefaultChange={onPermissionDefaultChange} />);
  return { onClose, onOpenPage, onPermissionChange, onPermissionDefaultChange };
}

afterEach(() => cleanup());

describe("设置中心", () => {
  it("默认显示通用，并能切换到模型页", () => {
    setup();
    expect(screen.getByText("开机自启（托盘后台）")).toBeTruthy();
    fireEvent.click(screen.getByText("模型"));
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

  it("复杂管理页通过入口跳转", () => {
    const { onOpenPage } = setup();
    fireEvent.click(screen.getByText("自动化"));
    fireEvent.click(screen.getByText("打开定时任务 →"));
    expect(onOpenPage).toHaveBeenCalledWith("schedule");
  });

  it("权限与工具：切换当前会话权限档位", () => {
    const { onPermissionChange } = setup();
    fireEvent.click(screen.getByText("权限与工具"));
    const select = screen.getByLabelText("当前会话权限档位") as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "manual" } });
    expect(onPermissionChange).toHaveBeenCalledWith("manual");
  });

  it("权限与工具：切换新会话默认档位", () => {
    const { onPermissionDefaultChange } = setup();
    fireEvent.click(screen.getByText("权限与工具"));
    const select = screen.getByLabelText("新会话默认权限档位") as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "readonly" } });
    expect(onPermissionDefaultChange).toHaveBeenCalledWith("readonly");
  });
});