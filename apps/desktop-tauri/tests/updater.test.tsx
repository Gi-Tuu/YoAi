/** 自动更新：Tauri updater 封装与更新横幅。 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, render, renderHook, screen, fireEvent, cleanup } from "@testing-library/react";
import { check } from "@tauri-apps/plugin-updater";
import { relaunch } from "@tauri-apps/plugin-process";
import { invoke } from "@tauri-apps/api/core";
import {
  checkForUpdate, downloadAndInstallUpdate, formatUpdateError, readSkippedUpdateVersion,
  writeSkippedUpdateVersion,
} from "../src/lib/updater";
import { useUpdater } from "../src/lib/useUpdater";
import { UpdateBanner } from "../src/components/UpdateBanner";

vi.mock("@tauri-apps/plugin-updater", () => ({ check: vi.fn() }));
vi.mock("@tauri-apps/plugin-process", () => ({ relaunch: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => undefined) }));

const mockedCheck = vi.mocked(check);
const mockedRelaunch = vi.mocked(relaunch);

beforeEach(() => { vi.clearAllMocks(); localStorage.clear(); });
afterEach(() => { cleanup(); localStorage.clear(); });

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

  it("检查更新遇到瞬时网络错误会自动重试并返回结果", async () => {
    vi.useFakeTimers();
    try {
      const close = vi.fn(async () => {});
      mockedCheck
        .mockRejectedValueOnce(new Error("error sending request for url (https://example.invalid)"))
        .mockRejectedValueOnce(new Error("error sending request for url (https://example.invalid)"))
        .mockResolvedValue({ currentVersion: "0.2.9", version: "0.2.10", close } as never);
      const promise = checkForUpdate();
      await vi.advanceTimersByTimeAsync(700);
      await vi.advanceTimersByTimeAsync(1400);
      const info = await promise;
      expect(info?.version).toBe("0.2.10");
      expect(mockedCheck).toHaveBeenCalledTimes(3);
      expect(close).toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("连续失败后提示检查网络或代理并保留原始错误", async () => {
    vi.useFakeTimers();
    try {
      mockedCheck.mockRejectedValue(new Error("error sending request for url (https://example.invalid)"));
      const promise = checkForUpdate();
      promise.catch(() => {});
      await vi.advanceTimersByTimeAsync(700);
      await vi.advanceTimersByTimeAsync(1400);
      await expect(promise).rejects.toThrow("无法连接 GitHub 更新服务器");
      expect(mockedCheck).toHaveBeenCalledTimes(3);
      expect(formatUpdateError(new Error("permission denied"))).toBe("permission denied");
    } finally {
      vi.useRealTimers();
    }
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

  it("更新前登记回滚守卫 pending，失败时撤销 pending 并抛出原因", async () => {
    const close = vi.fn(async () => {});
    mockedCheck.mockResolvedValue({
      currentVersion: "0.2.3", version: "0.2.4", close,
      downloadAndInstall: vi.fn(async () => {}),
    } as never);
    await downloadAndInstallUpdate();
    expect(vi.mocked(invoke)).toHaveBeenCalledWith("update_guard_prepare", {
      fromVersion: "0.2.3", toVersion: "0.2.4",
    });

    vi.mocked(invoke).mockClear();
    mockedCheck.mockResolvedValue({
      currentVersion: "0.2.3", version: "0.2.4", close: vi.fn(async () => {}),
      downloadAndInstall: vi.fn(async () => { throw new Error("network down"); }),
    } as never);
    await expect(downloadAndInstallUpdate()).rejects.toThrow("network down");
    expect(vi.mocked(invoke)).toHaveBeenCalledWith("update_guard_cancel");
  });

  it("没有可用更新时拒绝安装", async () => {
    mockedCheck.mockResolvedValue(null);
    await expect(downloadAndInstallUpdate()).rejects.toThrow("最新版本");
    expect(mockedRelaunch).not.toHaveBeenCalled();
  });

  it("跳过版本后静默检查不弹横幅，手动检查仍能发现并清除跳过记录", async () => {
    writeSkippedUpdateVersion("0.1.2");
    expect(readSkippedUpdateVersion()).toBe("0.1.2");
    mockedCheck.mockResolvedValue({
      currentVersion: "0.1.1", version: "0.1.2", body: "更新说明", close: vi.fn(async () => {}),
    } as never);
    const { result } = renderHook(() => useUpdater());
    await act(async () => { await result.current.checkForUpdates({ silent: true }); });
    expect(result.current.state.phase).toBe("idle");
    await act(async () => { await result.current.checkForUpdates(); });
    expect(result.current.state.phase).toBe("available");
    expect(result.current.state.info?.version).toBe("0.1.2");
    expect(readSkippedUpdateVersion()).toBe("");
  });
});

describe("更新横幅", () => {
  it("发现新版时展示版本并提供立即更新/稍后/跳过此版本", () => {
    const onInstall = vi.fn(); const onDismiss = vi.fn(); const onSkip = vi.fn();
    render(<UpdateBanner state={{ phase: "available",
      info: { currentVersion: "0.1.0", version: "0.1.1", body: "修复问题" } }}
      onInstall={onInstall} onDismiss={onDismiss} onSkip={onSkip} />);
    expect(screen.getByText("发现新版本 v0.1.1")).toBeTruthy();
    expect(screen.getByText(/修复问题/)).toBeTruthy();
    fireEvent.click(screen.getByText("立即更新"));
    expect(onInstall).toHaveBeenCalled();
    fireEvent.click(screen.getByText("稍后"));
    expect(onDismiss).toHaveBeenCalled();
    fireEvent.click(screen.getByText("跳过此版本"));
    expect(onSkip).toHaveBeenCalled();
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