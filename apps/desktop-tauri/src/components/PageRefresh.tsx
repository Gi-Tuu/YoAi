import { useEffect, useRef, useState } from "react";
import { ipc } from "../lib/ipc";
import "./PageRefresh.css";

const sources = {
  skill: { replies: ["skill.state", "skill.config", "skill.market.state"],
    read: () => Promise.all([ipc.getSkillStatus(), ipc.getSkillConfig(), ipc.getSkillMarket()]) },
  mcp: { replies: ["mcp.state", "mcp.config"],
    read: () => Promise.all([ipc.getMcpStatus(), ipc.getMcpConfig()]) },
  schedule: { replies: ["schedule.state"], read: () => ipc.getScheduleState() },
  boundary: { replies: ["boundary.state"], read: () => ipc.getBoundary() },
  meta: { replies: ["rsi.meta.state"], read: () => ipc.getMetaPolicy() },
};
const labels = { idle: "刷新", busy: "刷新中", done: "已更新", retry: "重试" };

export function PageRefresh({ source }: { source: keyof typeof sources }) {
  const [phase, setPhase] = useState<keyof typeof labels>("idle");
  const cleanup = useRef<() => void>(() => {});
  useEffect(() => () => cleanup.current(), []);
  function start() {
    cleanup.current();
    setPhase("busy");
    const { replies, read } = sources[source];
    const waiting = new Set(replies);
    let active = true;
    const off = ipc.onMessage(m => {
      if (m.type === "error" && m.stage === source) finish(false);
      if (waiting.delete(m.type) && !waiting.size) finish(true);
    });
    const timer = window.setTimeout(() => finish(false), 10000);
    cleanup.current = () => {
      active = false;
      off();
      window.clearTimeout(timer);
    };
    function finish(ok: boolean) {
      if (!active) return;
      cleanup.current();
      setPhase(ok ? "done" : "retry");
      if (ok) {
        const reset = window.setTimeout(() => setPhase("idle"), 1500);
        cleanup.current = () => window.clearTimeout(reset);
      }
    }
    void read().catch(() => finish(false));
  }
  return <button type="button" className="page-refresh" data-phase={phase}
    aria-label={phase === "retry" ? "刷新未完成，点击重试" : "刷新"}
    disabled={phase === "busy"} aria-busy={phase === "busy"} onClick={start}>
    <svg aria-hidden="true" viewBox="0 0 20 20" width="16" height="16" fill="none"
      stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
      <path d={phase === "done" ? "M3 10l5 5 9-10" : "M17 8a7 7 0 1 0 0 5M17 3v5h-5"}/>
    </svg>
    <span aria-live="polite">{labels[phase]}</span>
  </button>;
}
