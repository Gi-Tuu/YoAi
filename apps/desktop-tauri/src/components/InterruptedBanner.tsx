/** 上次被打断 / 失败超时的对话轮次。
 *
 *  - 进程意外退出：记住输入，提供「重新发送」；
 *  - 失败/超时断点：runtime 保存进度，提供「继续执行」（带原请求与已完成工具提示）。
 */

import { useState } from "react";
import "./states.css";
import type { CheckpointItem, InterruptedTurn } from "../types/ipc";

const pad = (n: number) => String(n).padStart(2, "0");

function when(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function preview(text: string): string {
  const one = text.replace(/\s+/g, " ").trim();
  return one.length > 60 ? `${one.slice(0, 60)}…` : one;
}

const phases = {waiting:"正在请求恢复…", queued:"已排队，等待执行", joined:"已开始执行", failed:"未能启动任务"};

function Trace({phase}: {phase?: keyof typeof phases | null}) {
  return <svg className="recovery-trace" data-phase={phase} viewBox="0 0 108 52" aria-hidden="true">
    <g className="brush">
      <path d="M3 39Q18 34 29 22T46 17L40 21L46 20Q27 39 3 39M62 31L66 24Q82 30 105 8Q89 33 62 31"/>
      <path d="M11 41Q26 38 40 24M69 33Q86 30 98 19" fill="none" stroke="currentColor"/>
      <path className="recovery-stroke" pathLength="1" d="M39 20Q46 15 54 23T70 28" fill="none" stroke="currentColor" strokeWidth="6"/>
      <circle cx="51" cy="18" r="1.7"/><circle cx="56" cy="29" r="1"/>
    </g>
    <g className="orbit">
      <path d="M4 39Q25 40 43 27M66 17Q98 2 103 12C111 30 20 58 5 39" fill="none" stroke="currentColor"/>
      <path className="recovery-stroke" pathLength="1" d="M43 27Q54 21 66 17" fill="none" stroke="currentColor" strokeWidth="2"/>
      <circle cx="43" cy="27" r="3"/><circle cx="66" cy="17" r="2"/><circle cx="79" cy="32" r="2"/>
      <path d="M26 6l1 5 5 1-5 1-1 5-1-5-5-1 5-1z"/>
    </g>
    <circle className="trace-tip" cx="54" cy="22" r="3"/>
  </svg>
}

export function InterruptedBanner({ link, motion=true, items, checkpoints, currentSessionId, busy, onResend, onResume, onSwitch, onDismiss, onDismissCheckpoint }: {
  link?: keyof typeof phases | null;
  motion?: boolean;
  items: InterruptedTurn[];
  checkpoints: CheckpointItem[];
  currentSessionId: string;
  busy: boolean;
  onResend: (item: InterruptedTurn) => void;
  onResume: (item: CheckpointItem) => void;
  onSwitch: (sessionId: string) => void;
  onDismiss: (runId: string) => void;
  onDismissCheckpoint: (runId: string) => void;
}) {
  const [all, expand] = useState(false);
  const pending = link === "waiting" || link === "queued";
  if (!link && items.length === 0 && checkpoints.length === 0) return null;
  return (
    <div className="interrupted-banner" data-motion={motion} role="status" aria-label="上次被中断的对话">
      {link && <div className="recovery-note"><Trace phase={link}/>{phases[link]}</div>}
      {checkpoints.slice(0, all ? undefined : 3).map((cp) => {
        const here = cp.session_id === currentSessionId;
        const label = cp.reason === "timeout" ? "任务超时已保存断点" : "任务中断已保存断点";
        return (
          <div key={`cp-${cp.run_id}`} className="interrupted-item">
            <Trace/><div className="interrupted-text">
              <b>{label}</b>
              <span className="interrupted-dim">
                {when(cp.created_at)}{!here && cp.session_name ? ` · 「${cp.session_name}」` : ""}
                {cp.tools.length > 0 ? ` · 已调用 ${cp.tools.length} 次工具` : ""}
              </span>
              <span className="interrupted-input">「{preview(cp.input_preview)}」</span>
              <details><summary>查看断点</summary>
                {cp.error && <div>{cp.error}</div>}
                {cp.tools.length > 0 && <div>{cp.tools.join(" → ")}</div>}
                将带上原请求和工具调用记录重新执行，部分操作可能重复。
              </details>
            </div>
            <div className="interrupted-actions">
              {here && (
                <button type="button" disabled={busy || pending} onClick={() => onResume(cp)}>继续执行</button>
              )}
              {!here && (
                <button type="button" disabled={pending} onClick={() => onSwitch(cp.session_id)}>
                  切到「{cp.session_name || "原会话"}」
                </button>
              )}
              <button type="button" disabled={pending} onClick={() => onDismissCheckpoint(cp.run_id)}>忽略</button>
            </div>
          </div>
        );
      })}
      {items.slice(0, all ? undefined : 3).map((item) => {
        const here = item.session_id === currentSessionId;
        return (
          <div key={item.run_id} className="interrupted-item">
            <Trace/><div className="interrupted-text">
              <b>上次被中断</b>
              <span className="interrupted-dim">
                {when(item.started_at)}{!here && item.session_name ? ` · 「${item.session_name}」` : ""}
              </span>
              <span className="interrupted-input">「{preview(item.input)}」</span>
              {!item.truncated && <small>仅保留原输入，重新发送会从头开始。</small>}
              {item.truncated && <span className="interrupted-dim">内容太长，请手动重新发送</span>}
            </div>
            <div className="interrupted-actions">
              {!item.truncated && here && (
                <button type="button" disabled={busy || pending} onClick={() => onResend(item)}>重新发送</button>
              )}
              {!item.truncated && !here && (
                <button type="button" disabled={pending} onClick={() => onSwitch(item.session_id)}>
                  切到「{item.session_name || "原会话"}」
                </button>
              )}
              <button type="button" disabled={pending} onClick={() => onDismiss(item.run_id)}>忽略</button>
            </div>
          </div>
        );
      })}
      {Math.max(items.length, checkpoints.length)>3 && <button aria-expanded={all} onClick={()=>expand(!all)}>
        {all?"收起":"查看全部中断任务"}
      </button>}
    </div>
  );
}