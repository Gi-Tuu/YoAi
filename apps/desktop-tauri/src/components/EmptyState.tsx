import { useEffect, useState } from "react";
import "./states.css";

const marks = {
  seed: "M32 43Q35 25 18 17Q15 30 31 32M32 34Q34 14 51 12Q50 27 34 29M12 46Q31 40 52 45",
  letter: "M10 17H54V45H10ZM10 17L32 34L54 17M11 44L25 29M39 29L53 44M25 10H39",
  dial: "M32 9A21 21 0 1 1 13 21M32 16V30L43 35M8 13H18M13 8V18",
  file: "M15 47V10H39L50 21V48H15M39 11V21H49M23 30H41M23 37H35",
  data: "M7 42L21 26L30 34L45 14L57 38M10 47H54M39 14H45V20",
  search: "M41 35L55 48M45 25A17 17 0 1 1 11 25A17 17 0 0 1 45 25M20 24Q21 18 27 17",
  error: "M10 42L29 10M36 12L55 43H13M32 22V30M32 36V37",
};

export function EmptyState({text,hint,kind="data",loading=false,retry}: {
  text:string; hint?:string; kind?:keyof typeof marks; loading?:boolean; retry?:()=>void;
}) {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    setSlow(false);
    if (!loading) return;
    const timer = window.setTimeout(() => setSlow(true), 8000);
    return () => clearTimeout(timer);
  }, [loading,text]);
  return <div className="empty-state scene-state" data-loading={loading} aria-live="polite" aria-busy={loading}>
    <svg viewBox="0 0 64 56" aria-hidden="true">
      <path pathLength="1" d={marks[kind]}/>
      <circle cx="50" cy="10" r="3"/>
      <circle cx="9" cy="35" r="1.4"/>
    </svg>
    <span>{text}</span>
    {hint && <small>{hint}</small>}
    {slow && loading && <small>等待时间较长，请检查后台连接。</small>}
    {retry && (!loading || slow) && <button type="button" onClick={retry}>重试</button>}
  </div>
}
