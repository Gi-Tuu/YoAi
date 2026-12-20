/** 自动更新：Rust 双链路 updater 封装与更新横幅。 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, render, renderHook, screen, fireEvent, cleanup } from "@testing-library/react";
import { relaunch } from "@tauri-apps/plugin-process";
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import {
  checkForUpdate, downloadAndInstallUpdate, formatUpdateError, readSkippedUpdateVersion,
  writeSkippedUpdateVersion, type UpdateProgress,
} from "../src/lib/updater";
import { useUpdater } from "../src/lib/useUpdater";
import { UpdateBanner } from "../src/components/UpdateBanner";

vi.mock("@tauri-apps/plugin-process", () => ({ relaunch: vi.fn() }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => undefined) }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn() }));

const mockedInvoke = vi.mocked(invoke);
const mockedListen = vi.mocked(listen);
const mockedRelaunch = vi.mocked(relaunch);

const updateMeta = {
  currentVersion: "0.1.0", version: "0.1.1", dateUnix: 1797465600, body: "修复与改进",
};

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  mockedListen.mockResolvedValue(vi.fn() as never);
});
afterEach(() => { cleanup(); localStorage.clear(); });

describe("自动更新封装", () => {
  it("发现新版返回版本信息", async () => {
    mockedInvoke.mockResolvedValueOnce(updateMeta);
    const info = await checkForUpdate();
    expect(info).toMatchObject({
      currentVersion: "0.1.0", version: "0.1.1", body: "修复与改进",
      date: new Date(1797465600 * 1000).toISOString(),
    });
    expect(mockedInvoke).toHaveBeenCalledWith("updater_check", { timeoutMs: 8000 });
  });

  it("没有新版本返回 null", async () => {
    mockedInvoke.mockResolvedValueOnce(null);
    expect(await checkForUpdate()).toBeNull();
  });

  it("网络错误转成可读提示并保留原始错误，由 Rust 侧完成双链路回退", async () => {
    mockedInvoke.mockRejectedValueOnce(new Error(
      "更新服务器连接失败（已自动尝试系统代理与直连）：第 1 轮 系统代理：error sending request；第 1 轮 直连：timed out",
    ));
    const promise = checkForUpdate();
    await expect(promise).rejects.toThrow("无法连接 GitHub 更新服务器");
    await expect(promise).rejects.toThrow("第 1 轮 直连：timed out");
    expect(mockedInvoke).toHaveBeenCalledWith("updater_check", { timeoutMs: 8000 });
    expect(formatUpdateError(new Error("permission denied"))).toBe("permission denied");
  });

  it("下载安装时监听 Rust 进度事件并重启应用", async () => {
    let progressHandler: ((event: { payload: UpdateProgress }) => void) | undefined;
    const unlisten = vi.fn();
    mockedListen.mockImplementation(async (_event, handler) => {
      progressHandler = handler as (event: { payload: UpdateProgress }) => void;
      return unlisten as never;
    });
    mockedInvoke.mockImplementation(async (cmd: string) => {
      if (cmd === "updater_check") return updateMeta;
      if (cmd === "updater_download_and_install") {
        progressHandler?.({ payload: { phase: "downloading", percent: 40 } });
        progressHandler?.({ payload: { phase: "downloading", percent: 99 } });
        progressHandler?.({ payload: { phase: "installing", percent: 100 } });
        return undefined;
      }
      return undefined;
    });

    const progress: UpdateProgress[] = [];
    await downloadAndInstallUpdate((p) => progress.push(p));
    expect(mockedListen).toHaveBeenCalledWith("updater://progress", expect.any(Function));
    expect(mockedInvoke).toHaveBeenCalledWith("updater_download_and_install");
    expect(progress).toContainEqual({ phase: "downloading", percent: 40 });
    expect(progress).toContainEqual({ phase: "downloading", percent: 99 });
    expect(progress).toContainEqual({ phase: "installing", percent: 100 });
    expect(unlisten).toHaveBeenCalled();
    expect(mockedRelaunch).toHaveBeenCalled();
  });

  it("更新前登记回滚守卫 pending，失败时撤销 pending 并抛出原因", async () => {
    mockedInvoke.mockImplementation(async (cmd: string) => {
      if (cmd === "updater_check") return { ...updateMeta, currentVersion: "0.2.3", version: "0.2.4" };
      if (cmd === "updater_download_and_install") throw new Error("更新下载失败：network down");
      return undefined;
    });
    await expect(downloadAndInstallUpdate()).rejects.toThrow("更新下载失败");
    expect(mockedInvoke).toHaveBeenCalledWith("update_guard_prepare", {
      fromVersion: "0.2.3", toVersion: "0.2.4",
    });
    expect(mockedInvoke).toHaveBeenCalledWith("update_guard_cancel");
    expect(mockedRelaunch).not.toHaveBeenCalled();
  });

  it("没有可用更新时拒绝安装", async () => {
    mockedInvoke.mockResolvedValueOnce(null);
    await expect(downloadAndInstallUpdate()).rejects.toThrow("最新版本");
    expect(mockedRelaunch).not.toHaveBeenCalled();
  });

  it("跳过版本后静默检查不弹横幅，手动检查仍能发现并清除跳过记录", async () => {
    writeSkippedUpdateVersion("0.1.2");
    expect(readSkippedUpdateVersion()).toBe("0.1.2");
    mockedInvoke.mockResolvedValue({
      currentVersion: "0.1.1", version: "0.1.2", body: "更新说明",
    });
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

describe("更新旅程",()=>{
  const props={onInstall:vi.fn(),onDismiss:vi.fn()};
  it("总大小未知时待命，验签前不点火",()=>{
    const {container,rerender}=render(<UpdateBanner {...props} dark state={{phase:"downloading"}}/>);
    expect(screen.getByRole("progressbar").hasAttribute("aria-valuenow")).toBe(false);
    expect(container.querySelector(".update-scene")?.getAttribute("data-stage")).toBe("rest");
    rerender(<UpdateBanner {...props} dark state={{phase:"downloading",percent:99}}/>);
    expect(container.querySelector(".us-core")).toBeNull();
    expect(container.querySelectorAll(".us-drone")).toHaveLength(3);
  });
  it("只在验签通过后落锤，关闭动画时直接确认",()=>{
    const {container}=render(<UpdateBanner {...props} motion={false} state={{phase:"installing",ticket:42}}/>);
    expect(container.querySelector(".us-seal")).toBeTruthy();
    expect(mockedInvoke).toHaveBeenCalledWith("updater_scene_done",{ticket:42});
    expect(screen.queryByText(/更新成功/)).toBeNull();
  });
  it("健康启动后展示抵达画面，安装错误不显示成功",()=>{
    const {container,rerender}=render(<UpdateBanner {...props} dark state={{phase:"latest",arrival:"0.2.15"}}/>);
    expect(screen.getByText("已抵达新星域")).toBeTruthy();
    expect(container.querySelector(".us-drone")).toBeNull();
    rerender(<UpdateBanner {...props} state={{phase:"error",percent:42,info:updateMeta}}/>);
    expect(screen.getByText("工程暂停")).toBeTruthy();
    expect(screen.getByText("重试")).toBeTruthy();
  });
});
