import { useEffect, useState } from "react";
import type { MouseEvent } from "react";

/** 左下角的墨水星球：完整圆形以页脚底边为直径只露出上半球，内部干刷纹理缓慢自转。
 *  浅色是红日，深色是暗星球；点击整颗球切换主题并回弹。 */
export function InkSun({ dark, onToggle }: {
  dark: boolean;
  onToggle: (origin: { x: number; y: number }) => void;
}) {
  const [bouncing, setBouncing] = useState(false);

  useEffect(() => {
    if (!bouncing) return;
    const timer = setTimeout(() => setBouncing(false), 720);
    return () => clearTimeout(timer);
  }, [bouncing]);

  const handleClick = (event: MouseEvent<HTMLButtonElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    onToggle({ x: rect.left + rect.width / 2, y: rect.bottom });
    setBouncing(false);
    requestAnimationFrame(() => setBouncing(true));
  };

  return (
    <button
      type="button"
      className={`ink-sun${bouncing ? " is-bouncing" : ""}`}
      aria-label={dark ? "切换到浅色主题" : "切换到深色主题"}
      title={dark ? "切到浅色" : "切到深色"}
      onClick={handleClick}
      onAnimationEnd={() => setBouncing(false)}
    >
      <svg className="ink-sun-art" viewBox="0 0 160 160" aria-hidden="true" focusable="false">
        <defs>
          <radialGradient id="ink-sun-light-grad" cx="38%" cy="24%" r="84%">
            <stop offset="0" stopColor="#f6a273" />
            <stop offset="0.4" stopColor="#ed6a3e" />
            <stop offset="0.78" stopColor="#df4a25" />
            <stop offset="1" stopColor="#c63618" />
          </radialGradient>
          <radialGradient id="ink-sun-dark-grad" cx="42%" cy="20%" r="88%">
            <stop offset="0" stopColor="#1b1611" />
            <stop offset="0.55" stopColor="#0b0907" />
            <stop offset="1" stopColor="#030302" />
          </radialGradient>
          <filter id="ink-sun-rough" x="-12%" y="-12%" width="124%" height="124%">
            <feTurbulence type="fractalNoise" baseFrequency="0.04 0.075" numOctaves="2" seed="7" result="noise" />
            <feDisplacementMap in="SourceGraphic" in2="noise" scale="3.2" xChannelSelector="R" yChannelSelector="G" />
          </filter>
          <filter id="ink-sun-brush" x="-12%" y="-12%" width="124%" height="124%">
            <feTurbulence type="fractalNoise" baseFrequency="0.09" numOctaves="2" seed="11" result="noise" />
            <feDisplacementMap in="SourceGraphic" in2="noise" scale="2" xChannelSelector="R" yChannelSelector="G" />
            <feGaussianBlur stdDeviation="0.45" />
          </filter>
          <clipPath id="ink-sun-clip">
            <circle cx="80" cy="80" r="73" />
          </clipPath>
        </defs>

        {/* 深色档：星球外的几点星子 */}
        <g className="ink-sun-stars">
          <circle cx="18" cy="16" r="1.3" />
          <circle cx="136" cy="22" r="1.1" />
          <circle cx="108" cy="4" r="0.9" />
          <circle cx="48" cy="6" r="0.75" />
        </g>

        {/* 完整球体：圆心 (80,80) 正好落在球体可见部分的底边上 */}
        <circle className="ink-sun-light-body" cx="80" cy="80" r="72" fill="url(#ink-sun-light-grad)" filter="url(#ink-sun-rough)" />
        <circle className="ink-sun-dark-body" cx="80" cy="80" r="72" fill="url(#ink-sun-dark-grad)" filter="url(#ink-sun-rough)" />

        <g clipPath="url(#ink-sun-clip)">
          <g className="ink-sun-spin ink-sun-light-texture" fill="none" strokeLinecap="round" filter="url(#ink-sun-brush)">
            <circle cx="80" cy="80" r="61" stroke="#f8b892" strokeWidth="9" strokeDasharray="84 300" opacity="0.32" />
            <circle cx="80" cy="80" r="48" stroke="#f28b5c" strokeWidth="7" strokeDasharray="66 236" strokeDashoffset="120" opacity="0.38" />
            <circle cx="80" cy="80" r="36" stroke="#c93b1b" strokeWidth="8" strokeDasharray="48 178" strokeDashoffset="40" opacity="0.28" />
            <circle cx="80" cy="80" r="24" stroke="#f6a57b" strokeWidth="6" strokeDasharray="42 109" strokeDashoffset="190" opacity="0.36" />
            <circle cx="80" cy="80" r="12" stroke="#e85c33" strokeWidth="6" strokeDasharray="30 45" strokeDashoffset="10" opacity="0.42" />
            <circle cx="80" cy="80" r="67" stroke="#d43f1e" strokeWidth="2" strokeDasharray="34 387" opacity="0.35" />
            <circle cx="80" cy="80" r="54" stroke="#fbd0b4" strokeWidth="2.4" strokeDasharray="22 317" strokeDashoffset="70" opacity="0.28" />
          </g>
          <g className="ink-sun-spin ink-sun-dark-texture" fill="none" strokeLinecap="round" filter="url(#ink-sun-brush)">
            <circle cx="80" cy="80" r="61" stroke="#2b241b" strokeWidth="8" strokeDasharray="72 312" opacity="0.55" />
            <circle cx="80" cy="80" r="46" stroke="#211b14" strokeWidth="6" strokeDasharray="58 231" strokeDashoffset="110" opacity="0.6" />
            <circle cx="80" cy="80" r="30" stroke="#332a1f" strokeWidth="5" strokeDasharray="38 151" strokeDashoffset="30" opacity="0.42" />
            <circle cx="80" cy="80" r="15" stroke="#1a1510" strokeWidth="5" strokeDasharray="24 70" opacity="0.5" />
          </g>
        </g>
        <path className="ink-sun-rim" d="M 9 80 A 71 71 0 0 1 151 80" fill="none" stroke="rgba(236,232,220,0.12)" strokeWidth="1.2" />
      </svg>
    </button>
  );
}