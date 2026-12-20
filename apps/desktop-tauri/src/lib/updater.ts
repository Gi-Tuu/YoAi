/** 应用内自动更新（Tauri updater）：检查 GitHub Release、双链路回退、签名校验、下载安装并重启。 */
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { relaunch } from "@tauri-apps/plugin-process";

export type UpdateInfo = {
  currentVersion: string;
  version: string;
  date?: string;
  body?: string;
};

export type UpdatePhase = "idle" | "checking" | "available" | "latest" | "downloading" | "installing" | "error";

export type UpdateState = {
  arrival?: string;
  phase: UpdatePhase;
  info?: UpdateInfo;
  percent?: number;
  ticket?: number;
  received?: number;
  error?: string;
};

export type UpdateProgress = {
  phase: "downloading" | "installing";
  percent?: number;
  ticket?: number;
  received?: number;
};

type UpdateMetadata = {
  currentVersion: string;
  version: string;
  dateUnix?: number | null;
  body?: string | null;
};

const AUTO_CHECK_KEY = "yoai-update-auto-check";
const SKIP_VERSION_KEY = "yoai-update-skip-version";
const CHECK_TIMEOUT_MS = 8000;

/** 把 GitHub/代理链路错误转成用户能看懂的提示，同时保留原始错误便于排查。 */
export function formatUpdateError(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  if (/error sending request|timed out|timeout|connect|dns|tls|network|failed to fetch|连接失败|更新下载失败/i.test(raw)) {
    return `无法连接 GitHub 更新服务器，请检查网络或代理后重试（${raw}）`;
  }
  return raw;
}

/** 是否在启动后自动静默检查更新（默认开）。 */
export function readAutoCheckUpdate(): boolean {
  try {
    return localStorage.getItem(AUTO_CHECK_KEY) !== "0";
  } catch {
    return true;
  }
}

export function writeAutoCheckUpdate(enabled: boolean): void {
  try {
    localStorage.setItem(AUTO_CHECK_KEY, enabled ? "1" : "0");
  } catch { /* 忽略存储失败 */ }
}

export function readSkippedUpdateVersion(): string {
  try {
    return localStorage.getItem(SKIP_VERSION_KEY) ?? "";
  } catch {
    return "";
  }
}

export function writeSkippedUpdateVersion(version: string): void {
  try {
    if (version) localStorage.setItem(SKIP_VERSION_KEY, version);
    else localStorage.removeItem(SKIP_VERSION_KEY);
  } catch { /* 忽略存储失败 */ }
}

/**
 * 检查更新；没有新版本返回 null。
 * Rust 侧 updater_check 会在系统代理与直连间自动回退，并保留一次命中的 Update 会话供安装复用。
 */
export async function checkForUpdate(): Promise<UpdateInfo | null> {
  let meta: UpdateMetadata | null;
  try {
    meta = await invoke<UpdateMetadata | null>("updater_check", { timeoutMs: CHECK_TIMEOUT_MS });
  } catch (error) {
    throw new Error(formatUpdateError(error));
  }
  if (!meta) return null;
  return {
    currentVersion: meta.currentVersion,
    version: meta.version,
    date: typeof meta.dateUnix === "number" ? new Date(meta.dateUnix * 1000).toISOString() : undefined,
    body: meta.body ?? undefined,
  };
}

/** 下载并安装已确认的更新，完成后重启应用。 */
export async function downloadAndInstallUpdate(
  onProgress?: (progress: UpdateProgress) => void,
): Promise<void> {
  const info = await checkForUpdate();
  if (!info) throw new Error("当前已经是最新版本");

  let unlisten: (() => void) | undefined;
  try {
    // 更新守卫（update_guard.rs）：安装前登记 pending；新版本启动后要等 runtime ready
    // 才确认健康，超时或连续启动失败会自动下载并验签回滚到当前版本。
    await invoke("update_guard_prepare", {
      fromVersion: info.currentVersion,
      toVersion: info.version,
    }).catch(() => {});
    onProgress?.({ phase: "downloading", percent: 0 });
    unlisten = await listen<UpdateProgress>("updater://progress", (event) => {
      onProgress?.({...event.payload,percent:event.payload.percent??undefined});
    });
    // Rust 侧完成下载、验签与安装；若当前链路下载失败会自动重新检查并切换系统代理/直连重试。
    await invoke("updater_download_and_install");
  } catch (error) {
    // 下载/安装失败或被取消：撤销 pending，避免下次正常启动被误判为「更新启动失败」。
    await invoke("update_guard_cancel").catch(() => {});
    throw new Error(formatUpdateError(error));
  } finally {
    unlisten?.();
  }
  onProgress?.({ phase: "installing", percent: 100 });
  // Windows 上 Rust 会启动安装器并退出当前进程；非 Windows 或安装器已返回时再兜底重启。
  await relaunch();
}