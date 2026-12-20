import { useEffect, useState } from "react";

/** 左侧底栏的星点：分层抖动撒点，避免模运算排成一条斜线。 */
export const HORIZON_STARS = (() => {
  let seed = 0x5eed1234;
  const next = () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296);
  const cols = 5, rows = 5;
  const cells: [number, number][] = [];
  for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) cells.push([c, r]);
  for (let i = cells.length - 1; i > 0; i--) {
    const j = Math.floor(next() * (i + 1));
    [cells[i], cells[j]] = [cells[j]!, cells[i]!];
  }
  return cells.slice(0, 23).map(([c, r]) => ({
    left: `${((c + 0.08 + next() * 0.84) / cols * 100).toFixed(2)}%`,
    top: `${((0.03 + (r + 0.08 + next() * 0.84) / rows * 0.6) * 100).toFixed(2)}%`,
    animationDelay: `${(-next() * 42).toFixed(2)}s`,
  }));
})();

export function SidebarClock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const tick = () => setNow(new Date());
    const timer = window.setInterval(tick, 1000);
    document.addEventListener("visibilitychange", tick);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", tick);
    };
  }, []);
  const time = now.toTimeString().slice(0, 8);
  return <time className="sidebar-clock" dateTime={time} title={now.toLocaleDateString("zh-CN")}>
    {time.slice(0, 5)}<small>{time.slice(5)}</small>
  </time>;
}