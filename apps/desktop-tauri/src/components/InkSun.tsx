import { useEffect, useState } from "react";
import type { MouseEvent } from "react";
import sunLight from "../assets/ink-sun-light.png";
import sunDark from "../assets/ink-sun-dark.png";

/** 左下角的墨水星球：完整圆形以页脚底边为直径只露出上半球，内部干刷纹理缓慢自转。
 *  浅色是手绘红日，深色是纯黑暗星球；贴图由 scripts/gen-ink-sun.py 生成。 */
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
      <span className="ink-sun-layer ink-sun-spin ink-sun-light-art" aria-hidden="true">
        <img src={sunLight} alt="" draggable={false} />
      </span>
      <span className="ink-sun-layer ink-sun-spin ink-sun-dark-art" aria-hidden="true">
        <img src={sunDark} alt="" draggable={false} />
      </span>
      <svg className="ink-sun-stars" viewBox="0 0 180 180" aria-hidden="true" focusable="false">
        <circle cx="24" cy="15" r="1.5" />
        <circle cx="152" cy="11" r="1.3" />
        <circle cx="118" cy="5" r="1" />
        <circle cx="62" cy="7" r="0.9" />
        <circle cx="168" cy="42" r="1.1" />
      </svg>
    </button>
  );
}