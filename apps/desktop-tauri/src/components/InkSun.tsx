/** 左下角的墨水红日：多层干刷弧线 + 粗糙边缘，叠在目录页脚后面。 */
export function InkSun() {
  return (
    <svg className="ink-sun" viewBox="0 0 180 100" aria-hidden="true" focusable="false">
      <defs>
        <filter id="ink-sun-rough" x="-12%" y="-12%" width="124%" height="124%">
          <feTurbulence type="fractalNoise" baseFrequency="0.035 0.07" numOctaves="2" seed="7" result="noise" />
          <feDisplacementMap in="SourceGraphic" in2="noise" scale="3.6" xChannelSelector="R" yChannelSelector="G" />
        </filter>
        <filter id="ink-sun-brush" x="-12%" y="-12%" width="124%" height="124%">
          <feTurbulence type="fractalNoise" baseFrequency="0.085" numOctaves="2" seed="11" result="noise" />
          <feDisplacementMap in="SourceGraphic" in2="noise" scale="2.4" xChannelSelector="R" yChannelSelector="G" />
          <feGaussianBlur stdDeviation="0.35" />
        </filter>
        <linearGradient id="ink-sun-fill" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#f07a4a" stopOpacity="0.84" />
          <stop offset="0.62" stopColor="#e8532e" stopOpacity="0.92" />
          <stop offset="1" stopColor="#dc3e20" stopOpacity="0.96" />
        </linearGradient>
      </defs>
      <g filter="url(#ink-sun-rough)">
        <path d="M10 98 C8 55 38 20 82 18 C125 16 158 49 160 98 Z" fill="url(#ink-sun-fill)" />
      </g>
      <g fill="none" strokeLinecap="round" filter="url(#ink-sun-brush)">
        <path d="M18 94 C20 56 44 28 80 25 C114 22 144 48 151 94" stroke="#ef7f52" strokeWidth="7" opacity="0.35" />
        <path d="M29 96 C32 63 50 39 80 35 C110 32 133 53 141 96" stroke="#f39a6d" strokeWidth="5" opacity="0.45" />
        <path d="M42 97 C45 69 58 48 81 45 C103 42 122 60 129 97" stroke="#e14624" strokeWidth="8" opacity="0.28" />
        <path d="M55 98 C58 76 67 60 82 57 C98 55 112 67 117 98" stroke="#f08255" strokeWidth="5" opacity="0.4" />
        <path d="M70 98 C72 82 76 73 83 71 C91 69 99 78 102 98" stroke="#e04a27" strokeWidth="6" opacity="0.32" />
      </g>
      <g fill="none" stroke="#e0502c" strokeLinecap="round" opacity="0.5" filter="url(#ink-sun-brush)">
        <path d="M6 87 C20 74 33 64 48 58" strokeWidth="2.4" opacity="0.28" />
        <path d="M148 84 C138 70 128 62 117 57" strokeWidth="2.2" opacity="0.25" />
        <path d="M36 19 C32 15 29 12 25 10" strokeWidth="1.8" opacity="0.35" />
      </g>
    </svg>
  );
}