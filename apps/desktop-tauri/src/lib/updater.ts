/** 应用内自动更新（Tauri updater）：检查 GitHub Release、签名校验、下载安装并重启。 */
import { invoke } from "@tauri-apps/api/core";
import { check } from "@tauri-apps/plugin-updater";
import { relaunch } from "@tauri-apps/plugin-process";

export type UpdateInfo = {
  currentVersion: string;
  version: string;
  date?: string;
  body?: string;
};

export type UpdatePhase = "idle" | "checking" | "available" | "latest" | "downloading" | "installing" | "error";

export type UpdateState = {
  phase: UpdatePhase;
  info?: UpdateInfo;
  percent?: number;
  error?: string;
};

export type UpdateProgress = {
  phase: "downloading" | "installing";
  percent?: number;
};

const AUTO_CHECK_KEY = "yoai-update-auto-check";
const SKIP_VERSION_KEY = "yoai-update-skip-version";
const CHECK_TIMEOUT_MS = 15000;
const CHECK_ATTEMPTS = 3;
const RETRY_DELAY_MS = 700;

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** 把 GitHub/代理链路错误转成用户能看懂的提示，同时保留原始错误便于排查。 */
export function formatUpdateError(error: unknown): string {
  const raw = error instanceof Error ? error.message : String(error);
  if (/error sending request|timed out|timeout|connect|dns|tls|network|failed to fetch/i.test(raw)) {
    return `无法连接 GitHub 更新服务器，请检查网络或代理后重试（${raw}）`;
  }
  return raw;
}

/** 检查更新请求可能因代理抖动或 GitHub 慢响应失败，自动重试后再报错。 */
async function checkWithRetry() {
  let lastError: unknown;
  for (let attempt = 1; attempt <= CHECK_ATTEMPTS; attempt += 1) {
    try {
      return await check({ timeout: CHECK_TIMEOUT_MS });
    } catch (error) {
      lastError = error;
      if (attempt < CHECK_ATTEMPTS) await delay(RETRY_DELAY_MS * attempt);
    }
  }
  throw new Error(formatUpdateError(lastError));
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

/** 检查更新；没有新版本返回 null。 */
export async function checkForUpdate(): Promise<UpdateInfo | null> {
  const update = await checkWithRetry();
  if (!update) return null;
  const info: UpdateInfo = {
    currentVersion: update.currentVersion,
    version: update.version,
    date: update.date,
    body: update.body,
  };
  await update.close().catch(() => {});
  return info;
}

/** 下载并安装已确认的更新，完成后重启应用。 */
export async function downloadAndInstallUpdate(
  onProgress?: (progress: UpdateProgress) => void,
): Promise<void> {
  const update = await checkWithRetry();
  if (!update) throw new Error("当前已经是最新版本");
  let total = 0;
  let received = 0;
  try {
    // 更新守卫（update_guard.rs）：安装前登记 pending；新版本启动后要等 runtime ready
    // 才确认健康，超时或连续启动失败会自动下载并验签回滚到当前版本。
    await invoke("update_guard_prepare", {
      fromVersion: update.currentVersion,
      toVersion: update.version,
    }).catch(() => {});
    onProgress?.({ phase: "downloading", percent: 0 });
    await update.downloadAndInstall((event) => {
      if (event.event === "Started") {
        total = event.data.contentLength ?? 0;
        received = 0;
        onProgress?.({ phase: "downloading", percent: total > 0 ? 0 : undefined });
      } else if (event.event === "Progress") {
        received += event.data.chunkLength;
        onProgress?.({
          phase: "downloading",
          percent: total > 0 ? Math.min(99, Math.round((received / total) * 100)) : undefined,
        });
      } else if (event.event === "Finished") {
        onProgress?.({ phase: "installing", percent: 100 });
      }
    }, { timeout: 900000, restartAfterInstall: true }); // 15 分钟：GitHub 在部分网络下较慢
  } catch (error) {
    // 下载/安装失败或被取消：撤销 pending，避免下次正常启动被误判为「更新启动失败」。
    await invoke("update_guard_cancel").catch(() => {});
    throw new Error(formatUpdateError(error));
  } finally {
    await update.close().catch(() => {});
  }
  onProgress?.({ phase: "installing", percent: 100 });
  // Windows 上插件会启动安装器并退出当前进程；安装器按 /R 参数重启应用。
  await relaunch();
}