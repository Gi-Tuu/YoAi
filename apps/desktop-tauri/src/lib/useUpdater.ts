/** 自动更新状态机：启动静默检查 + 设置页/横幅共用。 */
import { useCallback, useRef, useState } from "react";
import {
  checkForUpdate, downloadAndInstallUpdate, readSkippedUpdateVersion,
  writeSkippedUpdateVersion, type UpdateState,
} from "./updater";

const INITIAL: UpdateState = { phase: "idle" };

export function useUpdater() {
  const [state, setState] = useState<UpdateState>(INITIAL);
  const stateRef = useRef<UpdateState>(INITIAL);
  stateRef.current = state;
  const installingRef = useRef(false);
  const checkSeq = useRef(0);

  const checkForUpdates = useCallback(async (options?: { silent?: boolean }) => {
    if (installingRef.current) return;
    const seq = ++checkSeq.current;
    if (!options?.silent) setState({ phase: "checking" });
    try {
      const info = await checkForUpdate();
      if (seq !== checkSeq.current) return;   // 被更新的检查请求覆盖
      if (info && options?.silent && readSkippedUpdateVersion() === info.version) {
        // 用户主动跳过这个版本：启动静默检查不再弹横幅；手动检查仍会显示
        setState({ phase: "idle" });
        return;
      }
      if (info && !options?.silent) writeSkippedUpdateVersion("");
      setState(info ? { phase: "available", info } : { phase: "latest" });
    } catch (err) {
      if (seq !== checkSeq.current) return;
      if (!options?.silent) {
        setState({ phase: "error", error: err instanceof Error ? err.message : String(err) });
      } else {
        // 启动静默检查失败不打扰用户，也不能盖掉已发现的新版本
        setState((prev) => (prev.phase === "available" ? prev : { phase: "idle" }));
      }
    }
  }, []);

  const installUpdate = useCallback(async () => {
    if (installingRef.current) return;
    installingRef.current = true;
    ++checkSeq.current;   // 让正在进行的检查结果失效
    let info = stateRef.current.info;
    setState((prev) => ({ ...prev, phase: "downloading", percent: 0, error: undefined }));
    try {
      if (!info) {
        info = (await checkForUpdate()) ?? undefined;
        if (!info) {
          installingRef.current = false;
          setState({ phase: "latest" });
          return;
        }
      }
      await downloadAndInstallUpdate((progress) => {
        setState((prev) => ({
          ...prev,
          phase: progress.phase,
          percent: progress.percent,
          ticket:progress.ticket,received:progress.received,
          info: prev.info ?? info,
          error: undefined,
        }));
      });
      setState((prev) => ({ ...prev, phase: "installing", percent: 100 }));
    } catch (err) {
      installingRef.current = false;
      setState((prev) => ({
        ...prev,
        phase: "error",
        error: err instanceof Error ? err.message : String(err),
      }));
    }
  }, []);

  const dismissUpdate = useCallback(() => {
    setState((prev) => (prev.phase === "available" ? { phase: "idle" } : prev));
  }, []);

  const skipVersion = useCallback(() => {
    const version = stateRef.current.info?.version;
    if (version) writeSkippedUpdateVersion(version);
    setState((prev) => (prev.phase === "available" ? { phase: "idle" } : prev));
  }, []);

  return { state, checkForUpdates, installUpdate, dismissUpdate, skipVersion };
}