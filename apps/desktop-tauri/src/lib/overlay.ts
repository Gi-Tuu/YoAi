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
  started_at?: number;
  elapsed_s?: number;
  model_calls?: number;
  steer_last?: string;
  steer_pending?: string[];
  steer_count?: number;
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
export const OVERLAY_ACTION_LABELS: Record<string, string> = {
  click: '点击', double_click: '双击', right_click: '右键', move: '移动光标', drag: '拖拽',
  scroll: '滚动页面', type: '输入文字', press: '按键', wait: '等待', wait_until: '等待条件',
  activate_window: '切换窗口', close_window: '关闭窗口', zoom: '局部放大', zoom_out: '恢复全屏',
};

export function overlayActionLabel(action: string | undefined): string {
  if (!action) return '';
  const first = (String(action).split(',')[0] || '').trim();
  return OVERLAY_ACTION_LABELS[first] ?? OVERLAY_ACTION_LABELS[action] ?? action;
}

export function formatOverlayElapsed(sec: number | undefined): string {
  const s = Math.max(0, Math.floor(sec ?? 0));
  if (s >= 60) return `${Math.floor(s / 60)}分${String(s % 60).padStart(2, '0')}秒`;
  return `${s}s`;
}

export async function sendOverlaySteer(text: string): Promise<boolean> {
  const trimmed = (text || '').trim();
  if (!trimmed) return false;
  try { await invoke('overlay_steer', { text: trimmed }); return true; } catch { return false; }
}

export function appendToTextControl(el: HTMLInputElement | HTMLTextAreaElement | null, text: string): void {
  if (!el || !text) return;
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
  const next = el.value ? `${el.value}${el.value.endsWith(' ') ? '' : ' '}${text}` : text;
  if (setter) setter.call(el, next); else el.value = next;
  el.dispatchEvent(new Event('input', { bubbles: true }));
}
