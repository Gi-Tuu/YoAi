import { useCallback, useEffect, useRef, useState } from "react";
import { ipc } from "../../lib/ipc";
import type { RuntimeMsg } from "../../types/ipc";

export function wbRequest<T = unknown>(op: string, args: Record<string, unknown> = {}, timeoutMs?: number): Promise<T> {
  return timeoutMs === undefined ? ipc.workbenchRequest<T>(op, args) : ipc.workbenchRequest<T>(op, args, timeoutMs);
}

/** 订阅后端 workbench.changed（含智能体工具修改触发的变更）与窗口重新聚焦，自动静默刷新。 */
export function useWorkbenchSync(scope: string, reload: () => void, enabled = true) {
  const cbRef = useRef(reload);
  cbRef.current = reload;
  useEffect(() => {
    if (!enabled) return;
    let timer: number | undefined;
    let lastFocus = 0;
    const schedule = (delay: number) => {
      if (timer !== undefined) window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        timer = undefined;
        cbRef.current();
      }, delay);
    };
    const off = ipc.onMessage((m: RuntimeMsg) => {
      if (m.type === "workbench.changed" && m.scope === scope) schedule(250);
    });
    const onFocus = () => {
      const now = Date.now();
      if (now - lastFocus < 2000) return;
      lastFocus = now;
      schedule(150);
    };
    window.addEventListener("focus", onFocus);
    return () => {
      off();
      window.removeEventListener("focus", onFocus);
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [scope, enabled]);
}

export function useNotice() {
  const [notice, setNoticeState] = useState("");
  const timerRef = useRef<number | undefined>(undefined);
  useEffect(() => () => {
    if (timerRef.current !== undefined) window.clearTimeout(timerRef.current);
  }, []);
  const show = useCallback((text: string) => {
    if (timerRef.current !== undefined) window.clearTimeout(timerRef.current);
    setNoticeState(text);
    timerRef.current = window.setTimeout(() => setNoticeState(""), 3500);
  }, []);
  return [notice, show] as const;
}

export function fmtNum(n: unknown): string {
  const v = Number(n);
  if (!Number.isFinite(v)) return "0";
  return v.toLocaleString("en-US");
}

export function fmtStamp(sec?: number | null, withYear = false): string {
  if (!sec) return "";
  const d = new Date(Number(sec) * 1000);
  if (Number.isNaN(d.getTime())) return "";
  const pad = (x: number) => String(x).padStart(2, "0");
  const ymd = withYear ? `${d.getFullYear()}-` : "";
  return `${ymd}${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function fmtIso(s?: string | null): string {
  if (!s) return "";
  return String(s).replace("T", " ").slice(5, 16);
}
