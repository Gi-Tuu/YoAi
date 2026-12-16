import { useEffect, useState } from "react";
import type { MouseEvent } from "react";

/** 左下角的墨水星球：完整圆形以页脚底边为直径只露出上半球，内部干刷纹理缓慢自转。
 *  浅色是手绘红日，深色是纯黑暗星球；都使用平涂色块，不做三维高光。 */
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
      <svg className="ink-sun-art" viewBox="0 0 180 180" aria-hidden="true" focusable="false">
        <defs>
          <filter id="ink-sun-rough" x="-12%" y="-12%" width="124%" height="124%">
            <feTurbulence type="fractalNoise" baseFrequency="0.035 0.07" numOctaves="2" seed="7" result="noise" />
            <feDisplacementMap in="SourceGraphic" in2="noise" scale="3.4" xChannelSelector="R" yChannelSelector="G" />
          </filter>
          <filter id="ink-sun-brush" x="-12%" y="-12%" width="124%" height="124%">
            <feTurbulence type="fractalNoise" baseFrequency="0.08" numOctaves="2" seed="11" result="noise" />
            <feDisplacementMap in="SourceGraphic" in2="noise" scale="2.2" xChannelSelector="R" yChannelSelector="G" />
            <feGaussianBlur stdDeviation="0.25" />
          </filter>
          <clipPath id="ink-sun-clip">
            <circle cx="90" cy="90" r="88" />
          </clipPath>
        </defs>

        {/* 深色档：球外的几粒星子，平涂小点 */}
        <g className="ink-sun-stars">
          <circle cx="24" cy="15" r="1.5" />
          <circle cx="152" cy="11" r="1.3" />
          <circle cx="118" cy="5" r="1" />
          <circle cx="62" cy="7" r="0.9" />
          <circle cx="168" cy="42" r="1.1" />
        </g>

        {/* 完整球体：圆心 (90,90) 落在窗口底边；上下两半被窗口裁掉下半 */}
        <circle className="ink-sun-light-body" cx="90" cy="90" r="86" fill="#e6532b" filter="url(#ink-sun-rough)" />
        <circle className="ink-sun-dark-body" cx="90" cy="90" r="86" fill="#070605" filter="url(#ink-sun-rough)" />

        <g clipPath="url(#ink-sun-clip)">
          {/* 红日：平涂的多层干刷弧带，无高光渐变 */}
          <g className="ink-sun-spin ink-sun-light-texture" fill="none" strokeLinecap="round" filter="url(#ink-sun-brush)">
            <circle cx="90" cy="90" r="76" stroke="#f0885b" strokeWidth="11" strokeDasharray="330 148" opacity="0.82" />
            <circle cx="90" cy="90" r="62" stroke="#e24620" strokeWidth="10" strokeDasharray="240 150" strokeDashoffset="90" opacity="0.78" />
            <circle cx="90" cy="90" r="48" stroke="#f09a6e" strokeWidth="9" strokeDasharray="190 112" strokeDashoffset="170" opacity="0.8" />
            <circle cx="90" cy="90" r="35" stroke="#df431f" strokeWidth="9" strokeDasharray="150 70" strokeDashoffset="40" opacity="0.75" />
            <circle cx="90" cy="90" r="22" stroke="#f2a37a" strokeWidth="8" strokeDasharray="96 42" strokeDashoffset="130" opacity="0.8" />
            <circle cx="90" cy="90" r="10" stroke="#e4532c" strokeWidth="8" strokeDasharray="48 15" strokeDashoffset="10" opacity="0.85" />
            <path d="M52 74 C64 58 80 49 99 46" stroke="#f28e61" strokeWidth="7" opacity="0.55" />
            <path d="M116 59 C127 67 136 78 141 91" stroke="#df4520" strokeWidth="6" opacity="0.45" />
          </g>
          {/* 暗星球：纯平涂黑，仅保留极淡的深色笔触体现转动 */}
          <g className="ink-sun-spin ink-sun-dark-texture" fill="none" strokeLinecap="round" filter="url(#ink-sun-brush)">
            <circle cx="90" cy="90" r="74" stroke="#0d0c0a" strokeWidth="11" strokeDasharray="310 155" opacity="0.8" />
            <circle cx="90" cy="90" r="56" stroke="#0a0908" strokeWidth="10" strokeDasharray="230 122" strokeDashoffset="110" opacity="0.9" />
            <circle cx="90" cy="90" r="38" stroke="#0f0e0b" strokeWidth="9" strokeDasharray="150 89" strokeDashoffset="30" opacity="0.65" />
            <circle cx="90" cy="90" r="20" stroke="#0b0a08" strokeWidth="8" strokeDasharray="86 40" strokeDashoffset="140" opacity="0.75" />
          </g>
        </g>
      </svg>
    </button>
  );
}