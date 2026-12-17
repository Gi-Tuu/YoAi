/** 自动更新：Tauri updater 封装与更新横幅。 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup } from "@testing-library/react";
import { check } from "@tauri-apps/plugin-updater";
import { relaunch } from "@tauri-apps/plugin-process";
import { checkForUpdate, downloadAndInstallUpdate } from "../src/lib/updater";
import { UpdateBanner } from "../src/components/UpdateBanner";

vi.mock("@tauri-apps/plugin-updater", () => ({ check: vi.fn() }));
vi.mock("@tauri-apps/plugin-process", () => ({ relaunch: vi.fn() }));

const mockedCheck = vi.mocked(check);
const mockedRelaunch = vi.mocked(relaunch);

beforeEach(() => { vi.clearAllMocks(); });
afterEach(() => cleanup());

describe("自动更新封装", () => {
  it("发现新版返回版本信息并释放资源", async () => {
    const close = vi.fn(async () => {});
    mockedCheck.mockResolvedValue({
      currentVersion: "0.1.0", version: "0.1.1", date: "2026-12-17T00:00:00Z",
      body: "修复与改进", close,
    } as never);
    const info = await checkForUpdate();
    expect(info).toMatchObject({ currentVersion: "0.1.0", version: "0.1.1", body: "修复与改进" });
    expect(close).toHaveBeenCalled();
  });

  it("没有新版本返回 null", async () => {
    mockedCheck.mockResolvedValue(null);
    expect(await checkForUpdate()).toBeNull();
  });

  it("下载安装时汇报进度并重启应用", async () => {
    const close = vi.fn(async () => {});
    const downloadAndInstall = vi.fn(async (onEvent?: (ev: unknown) => void) => {
      onEvent?.({ event: "Started", data: { contentLength: 100 } });
      onEvent?.({ event: "Progress", data: { chunkLength: 40 } });
      onEvent?.({ event: "Progress", data: { chunkLength: 60 } });
      onEvent?.({ event: "Finished" });
    });
    mockedCheck.mockResolvedValue({ currentVersion: "0.1.0", version: "0.1.1", close, downloadAndInstall } as never);
    const progress: unknown[] = [];
    await downloadAndInstallUpdate((p) => progress.push(p));
    expect(downloadAndInstall).toHaveBeenCalled();
    expect(progress).toContainEqual({ phase: "downloading", percent: 40 });
    expect(progress).toContainEqual({ phase: "downloading", percent: 99 });
    expect(progress).toContainEqual({ phase: "installing", percent: 100 });
    expect(close).toHaveBeenCalled();
    expect(mockedRelaunch).toHaveBeenCalled();
  });

  it("没有可用更新时拒绝安装", async () => {
    mockedCheck.mockResolvedValue(null);
    await expect(downloadAndInstallUpdate()).rejects.toThrow("最新版本");
    expect(mockedRelaunch).not.toHaveBeenCalled();
  });
});

describe("更新横幅", () => {
  it("发现新版时展示版本并提供立即更新/稍后", () => {
    const onInstall = vi.fn(); const onDismiss = vi.fn();
    render(<UpdateBanner state={{ phase: "available",
      info: { currentVersion: "0.1.0", version: "0.1.1", body: "修复问题" } }}
      onInstall={onInstall} onDismiss={onDismiss} />);
    expect(screen.getByText("发现新版本 v0.1.1")).toBeTruthy();
    expect(screen.getByText(/修复问题/)).toBeTruthy();
    fireEvent.click(screen.getByText("立即更新"));
    expect(onInstall).toHaveBeenCalled();
    fireEvent.click(screen.getByText("稍后"));
    expect(onDismiss).toHaveBeenCalled();
  });

  it("下载中显示百分比，不显示稍后按钮", () => {
    render(<UpdateBanner state={{ phase: "downloading", percent: 37,
      info: { currentVersion: "0.1.0", version: "0.1.1" } }}
      onInstall={() => {}} onDismiss={() => {}} />);
    expect(screen.getByText(/正在下载 v0.1.1 · 37%/)).toBeTruthy();
    expect(screen.queryByText("立即更新")).toBeNull();
  });

  it("空闲/最新/静默检查无信息时不渲染", () => {
    for (const phase of ["idle", "checking", "latest", "error"] as const) {
      const { container } = render(<UpdateBanner state={{ phase, error: "网络错误" }}
        onInstall={() => {}} onDismiss={() => {}} />);
      expect(container.innerHTML).toBe("");
      cleanup();
    }
  });
});