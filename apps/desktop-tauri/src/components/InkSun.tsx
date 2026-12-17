import type { MouseEvent } from "react";

export function InkSun({ dark, onToggle }: {
  dark: boolean;
  onToggle: (origin: { x: number; y: number }) => void;
}) {
  const handleClick = (event: MouseEvent<HTMLButtonElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    if (!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      event.currentTarget.firstElementChild?.animate?.(
        [{ translate: "0 4px" }, { translate: "0 -2px", offset: .55 }, { translate: "0 0" }],
        { duration: 360, easing: "ease-out" },
      );
    }
    onToggle({ x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 });
  };

  const label = dark ? "切换到浅色主题" : "切换到深色主题";
  return (
    <button type="button" className="ink-sun" aria-label={label} title={label} onClick={handleClick}>
      <span className="horizon-disc" aria-hidden="true" />
      {!dark && (
        <svg aria-hidden="true" width="0" height="0" style={{ position: "absolute" }}>
          <defs>
            {/* 小图形仅轻微扰动轮廓，实色区保持原有透明度。 */}
            <filter id="ink-edge" colorInterpolationFilters="sRGB">
              <feTurbulence type="fractalNoise" baseFrequency=".35 .62" numOctaves="2" seed="17" result="grain" />
              <feDisplacementMap in="SourceGraphic" in2="grain" scale="2.4" xChannelSelector="R" yChannelSelector="G" />
            </filter>
          </defs>
        </svg>
      )}
    </button>
  );
}
