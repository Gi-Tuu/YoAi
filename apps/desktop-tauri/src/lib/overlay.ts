import { invoke } from "@tauri-apps/api/core";

/** 与 Python computer_agent._overlay_write 落盘的 overlay_state.json 字段一致。 */
export interface OverlayTarget {
  x: number;
  y: number;
}

export interface OverlayState {
  active: boolean;
  status: string;
  goal?: string;
  step?: number;
  max_steps?: number;
  thought?: string;
  action?: string;
  target?: OverlayTarget | null;
  message?: string;
  summary?: string;
  updated_at?: number;
}

export type OverlayAction = "pause" | "resume" | "stop";

export const OVERLAY_POLL_MS = 200;

export async function readOverlayState(): Promise<OverlayState | null> {
  try {
    return await invoke<OverlayState | null>("overlay_read_state");
  } catch {
    return null;
  }
}

export async function controlOverlay(action: OverlayAction): Promise<boolean> {
  try {
    await invoke("overlay_control", { action });
    return true;
  } catch {
    return false;
  }
}

/** 把物理像素目标换算成叠加层窗口内的 CSS 像素位置。 */
export function toCssPoint(target: OverlayTarget, dpr: number): OverlayTarget {
  const scale = dpr > 0 ? dpr : 1;
  return { x: target.x / scale, y: target.y / scale };
}

export function overlayStatusLabel(state: OverlayState | null): string {
  if (!state) return "";
  switch (state.status) {
    case "paused": return "已暂停";
    case "done": return "已完成";
    case "failed": return "未完成";
    case "stopped": return "已停止";
    case "error": return "出错";
    default: return "执行中";
  }
}