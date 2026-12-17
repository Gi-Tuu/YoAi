/** 输入区右侧的发送 / 停止按钮。
 *
 *  暗色：柔光正三角 / 坍缩黑洞 → 完成时爆炸并重组成三角
 *  亮色：水墨正三角 / 水墨橘日与旋转祥云 → 完成时聚成墨点再展开成三角
 *
 *  排队点击（任务运行中再次点发送）不会打断当前动画，只会让黑洞 / 祥云
 *  平滑加速一小段时间再回到原速；任务完成时由按钮内部播放过渡动画。
 */
import { useEffect, useId, useRef, useState } from "react";
import type { CSSProperties, Ref, RefObject } from "react";

interface Props {
  dark: boolean;
  busy: boolean;
  canSend: boolean;
  queueBurst: number;
  onSend: () => void;
  onStop: () => void;
}

const ENTER_MS = 360;
const MORPH_MS = 920;
const BURST_MS = 720;

function tokenId(raw: string) {
  return "yoai" + raw.replace(/[^a-zA-Z0-9_-]/g, "");
}

/** 用 rAF 旋转 SVG 组，支持排队点击时平滑提速再自然回落。 */
function useSmoothSpin(
  ref: RefObject<SVGGElement | null>,
  periodMs: number,
  bursting: boolean,
  counterSelector = "",
) {
  const burstingRef = useRef(bursting);
  burstingRef.current = bursting;

  useEffect(() => {
    let raf = 0;
    let last = performance.now();
    let angle = 0;
    let rate = 1;

    const tick = (now: number) => {
      const dt = Math.min(48, Math.max(0, now - last));
      last = now;
      const target = burstingRef.current ? 6.2 : 1;
      const response = target > rate ? 0.075 : 0.0085;
      rate += (target - rate) * (1 - Math.exp(-dt * response));
      angle = (angle + (360 / periodMs) * rate * dt) % 360;

      const el = ref.current;
      if (el) {
        el.setAttribute("transform", `rotate(${angle.toFixed(2)} 22 22)`);
        if (counterSelector) {
          el.querySelectorAll<SVGGElement>(counterSelector).forEach((node) => {
            node.setAttribute("transform", `rotate(${(-angle).toFixed(2)})`);
          });
        }
      }
      raf = requestAnimationFrame(tick);
    };

    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [counterSelector, periodMs, ref]);
}

function DarkTriangleDefs({ uid }: { uid: string }) {
  return (
    <defs>
      <radialGradient id={`${uid}-fill`} cx="50%" cy="42%" r="66%">
        <stop offset="0%" stopColor="#fffaf0" />
        <stop offset="58%" stopColor="#f5e4c8" />
        <stop offset="100%" stopColor="#d8ad78" />
      </radialGradient>
      <filter id={`${uid}-glow`} x="-80%" y="-80%" width="260%" height="260%">
        <feGaussianBlur stdDeviation="2.6" />
      </filter>
      <filter id={`${uid}-bloom`} x="-80%" y="-80%" width="260%" height="260%">
        <feGaussianBlur stdDeviation="0.8" />
      </filter>
    </defs>
  );
}

function DarkStars() {
  return (
    <g className="send-dark-stars">
      <path className="twinkle s1" d="M10.8 20.8l.8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8z" />
      <path className="twinkle s2" d="M33.2 22.4l.7 1.9 1.9.7-1.9.7-.7 1.9-.7-1.9-1.9-.7 1.9-.7z" />
      <path className="twinkle s3" d="M17.8 10.2l.55 1.55 1.55.55-1.55.55-.55 1.55-.55-1.55-1.55-.55 1.55-.55z" />
      <path className="twinkle s4" d="M29.6 36.2l.65 1.85 1.85.65-1.85.65-.65 1.85-.65-1.85-1.85-.65 1.85-.65z" />
      <path className="twinkle s5" d="M10.6 31.6l.55 1.5 1.5.55-1.5.55-.55 1.5-.55-1.5-1.5-.55 1.5-.55z" />
      <circle className="star-dot d1" cx="35.2" cy="30.2" r=".85" />
      <circle className="star-dot d2" cx="15.4" cy="36.8" r=".6" />
      <circle className="star-dot d3" cx="26.8" cy="12.2" r=".55" />
    </g>
  );
}

function DarkTriangleShape({ uid }: { uid: string }) {
  const d = "M22 7.3 L38 35 H6 Z";
  return (
    <>
      <path className="send-dark-halo" d={d} fill={`url(#${uid}-fill)`} filter={`url(#${uid}-glow)`} opacity=".72" />
      <path className="send-dark-core" d={d} fill={`url(#${uid}-fill)`} stroke="#fff6e6"
            strokeWidth=".9" strokeLinejoin="round" filter={`url(#${uid}-bloom)`} />
      <DarkStars />
    </>
  );
}

function InkDefs({ uid }: { uid: string }) {
  return (
    <defs>
      <filter id={`${uid}-ink`} x="-25%" y="-25%" width="150%" height="150%">
        <feTurbulence type="fractalNoise" baseFrequency="0.72" numOctaves="2" seed="17" result="noise" />
        <feDisplacementMap in="SourceGraphic" in2="noise" scale="1.35" xChannelSelector="R" yChannelSelector="G" />
      </filter>
      <filter id={`${uid}-edge`} x="-25%" y="-25%" width="150%" height="150%">
        <feTurbulence type="fractalNoise" baseFrequency="1.1" numOctaves="1" seed="3" result="n" />
        <feDisplacementMap in="SourceGraphic" in2="n" scale="0.9" xChannelSelector="R" yChannelSelector="G" />
      </filter>
    </defs>
  );
}

function InkTriangleShape({ uid }: { uid: string }) {
  return (
    <>
      <g className="ink-tri-fill" filter={`url(#${uid}-ink)`}>
        <path d="M22 7.6 L37.7 35 H6.3 Z" fill="currentColor" />
      </g>
      <g className="ink-brush-strokes" filter={`url(#${uid}-edge)`} fill="none"
         stroke="currentColor" strokeLinecap="round">
        <path d="M22 7.1 L6.6 34.7" strokeWidth="2.4" strokeOpacity=".96" />
        <path d="M22.4 7.4 L37.4 34.8" strokeWidth="2.2" strokeOpacity=".92" />
        <path d="M6.8 34.6 C13.5 35.3 30.5 35.5 37.4 34.4" strokeWidth="2.1" strokeOpacity=".9" />
        <path d="M20.8 8.4 L11 25" strokeWidth="1" strokeOpacity=".45" />
        <path d="M24.1 8.5 L32.2 24.8" strokeWidth=".9" strokeOpacity=".4" />
        <path d="M10.2 33.2 C16.5 33.8 27.8 33.6 34.6 33.1" strokeWidth=".8" strokeOpacity=".38" />
        <path d="M20.4 6.1 L4.7 34.2" strokeWidth=".55" strokeOpacity=".24" />
        <path d="M23.6 6.3 L39.1 34.5" strokeWidth=".5" strokeOpacity=".2" />
        <path d="M5.3 35.9 C13.2 36.6 31 36.7 38.6 35.7" strokeWidth=".6" strokeOpacity=".25" />
      </g>
      <g className="ink-specks" fill="currentColor">
        <circle cx="21.8" cy="5.9" r=".85" opacity=".7" />
        <circle cx="39.2" cy="35.9" r=".65" opacity=".55" />
        <circle cx="4.9" cy="35.4" r=".5" opacity=".5" />
        <circle cx="35.8" cy="30.6" r=".45" opacity=".45" />
      </g>
    </>
  );
}

function SendArtwork({ dark }: { dark: boolean }) {
  const rawId = useId();
  const uid = tokenId(rawId);

  if (dark) {
    return (
      <svg className="action-svg send-art send-art-dark" viewBox="0 0 44 44" aria-hidden="true">
        <DarkTriangleDefs uid={uid} />
        <DarkTriangleShape uid={uid} />
      </svg>
    );
  }

  return (
    <svg className="action-svg send-art send-art-light" viewBox="0 0 44 44" aria-hidden="true">
      <InkDefs uid={uid} />
      <InkTriangleShape uid={uid} />
    </svg>
  );
}

const BLACK_HOLE_PARTICLES = [
  { angle: 4, delay: -0.1, size: 1.15, tone: "warm" },
  { angle: 33, delay: -1.8, size: 0.75, tone: "cool" },
  { angle: 61, delay: -2.8, size: 1.0, tone: "amber" },
  { angle: 94, delay: -0.9, size: 0.8, tone: "warm" },
  { angle: 127, delay: -2.1, size: 1.05, tone: "cool" },
  { angle: 156, delay: -3.2, size: 0.7, tone: "amber" },
  { angle: 190, delay: -0.5, size: 1.1, tone: "warm" },
  { angle: 222, delay: -1.3, size: 0.8, tone: "amber" },
  { angle: 253, delay: -2.5, size: 0.95, tone: "cool" },
  { angle: 287, delay: -1.0, size: 1.2, tone: "warm" },
  { angle: 318, delay: -3.0, size: 0.72, tone: "amber" },
  { angle: 344, delay: -1.7, size: 0.88, tone: "cool" },
];

const BLACK_HOLE_BURST_PARTICLES = [
  { angle: 20, delay: -0.04, size: 1.25 },
  { angle: 61, delay: -0.12, size: 0.95 },
  { angle: 107, delay: -0.09, size: 1.1 },
  { angle: 151, delay: -0.18, size: 0.9 },
  { angle: 197, delay: -0.02, size: 1.15 },
  { angle: 243, delay: -0.15, size: 1.0 },
  { angle: 286, delay: -0.07, size: 0.9 },
  { angle: 331, delay: -0.2, size: 1.2 },
];

function BlackHoleDefs({ uid }: { uid: string }) {
  return (
    <defs>
      <radialGradient id={`${uid}-halo`} cx="50%" cy="48%" r="52%">
        <stop offset="0%" stopColor="#ff9b5c" stopOpacity=".34" />
        <stop offset="42%" stopColor="#b8582f" stopOpacity=".14" />
        <stop offset="100%" stopColor="#000000" stopOpacity="0" />
      </radialGradient>
      <radialGradient id={`${uid}-disk`} cx="46%" cy="50%" r="52%">
        <stop offset="0%" stopColor="#000000" stopOpacity="0" />
        <stop offset="38%" stopColor="#000000" stopOpacity="0" />
        <stop offset="56%" stopColor="#ff8a4d" stopOpacity=".1" />
        <stop offset="70%" stopColor="#ffc28d" stopOpacity=".4" />
        <stop offset="82%" stopColor="#d86735" stopOpacity=".17" />
        <stop offset="93%" stopColor="#8a3a20" stopOpacity=".04" />
        <stop offset="100%" stopColor="#000000" stopOpacity="0" />
      </radialGradient>
      <linearGradient id={`${uid}-disk-side`} x1="0" y1="0" x2="1" y2="0">
        <stop offset="0%" stopColor="#ff6f2b" stopOpacity=".38" />
        <stop offset="46%" stopColor="#ffb074" stopOpacity=".14" />
        <stop offset="100%" stopColor="#fff5e9" stopOpacity="0" />
      </linearGradient>
      <radialGradient id={`${uid}-rim`} cx="46%" cy="48%" r="54%">
        <stop offset="0%" stopColor="#000000" stopOpacity="0" />
        <stop offset="52%" stopColor="#000000" stopOpacity="0" />
        <stop offset="64%" stopColor="#ffbf8d" stopOpacity=".15" />
        <stop offset="74%" stopColor="#ffb27d" stopOpacity=".3" />
        <stop offset="83%" stopColor="#c46a42" stopOpacity=".14" />
        <stop offset="92%" stopColor="#6b3322" stopOpacity=".04" />
        <stop offset="100%" stopColor="#000000" stopOpacity="0" />
      </radialGradient>
      <linearGradient id={`${uid}-arc`} x1="0" y1="0" x2="1" y2="1">
        <stop offset="0%" stopColor="#ffe0c2" stopOpacity=".85" />
        <stop offset="48%" stopColor="#ffa766" stopOpacity=".35" />
        <stop offset="100%" stopColor="#ff8d4a" stopOpacity="0" />
      </linearGradient>
      <radialGradient id={`${uid}-burst-aura`} cx="50%" cy="50%" r="50%">
        <stop offset="0%" stopColor="#000000" stopOpacity="0" />
        <stop offset="58%" stopColor="#ffb27d" stopOpacity=".06" />
        <stop offset="82%" stopColor="#ff9b60" stopOpacity=".24" />
        <stop offset="100%" stopColor="#ff8a4d" stopOpacity="0" />
      </radialGradient>
      <filter id={`${uid}-soft`} x="-35%" y="-35%" width="170%" height="170%">
        <feGaussianBlur stdDeviation="1.7" />
      </filter>
      <filter id={`${uid}-micro`} x="-30%" y="-30%" width="160%" height="160%">
        <feGaussianBlur stdDeviation=".55" />
      </filter>
      <filter id={`${uid}-star`} x="-120%" y="-120%" width="340%" height="340%">
        <feGaussianBlur stdDeviation=".85" />
      </filter>
    </defs>
  );
}

function BlackHoleBody({
  uid, orbitRef,
}: { uid: string; orbitRef?: Ref<SVGGElement> }) {
  return (
    <>
      <circle className="bh-halo" cx="22" cy="22" r="22" fill={`url(#${uid}-halo)`} />
      <g ref={orbitRef} className="bh-orbit">
        <g transform="rotate(-24 22 22)">
          <ellipse className="bh-disk-glow" cx="22" cy="22" rx="19.5" ry="7.4"
                   fill={`url(#${uid}-disk)`} filter={`url(#${uid}-soft)`} />
          <ellipse className="bh-disk-side" cx="22" cy="22" rx="18" ry="6.3"
                   fill={`url(#${uid}-disk-side)`} filter={`url(#${uid}-soft)`} />
          <ellipse cx="22" cy="22" rx="18.4" ry="6.6" fill="none"
                   stroke={`url(#${uid}-arc)`} strokeWidth=".75" strokeLinecap="round"
                   strokeDasharray="24 15 8 38" opacity=".52" />
        </g>
        <g transform="rotate(42 22 22)">
          <ellipse cx="22" cy="22" rx="15.2" ry="4.8" fill="none"
                   stroke={`url(#${uid}-arc)`} strokeWidth=".55" strokeLinecap="round"
                   strokeDasharray="10 18" opacity=".34" />
        </g>
        <path d="M5.2 25.8 C7.2 16 16 9 28 8.8" fill="none" stroke={`url(#${uid}-arc)`}
              strokeWidth="1" strokeLinecap="round" opacity=".32" filter={`url(#${uid}-micro)`} />
      </g>

      <g className="bh-particles">
        {BLACK_HOLE_PARTICLES.map((p, i) => (
          <g key={i} className={`bh-particle tone-${p.tone}`}
             style={{ "--angle": `${p.angle}deg`, "--delay": `${p.delay}s` } as CSSProperties}>
            <circle className="bh-particle-glow" cx="22" cy="2.5" r={p.size * 2.2}
                    fill="currentColor" filter={`url(#${uid}-star)`} />
            <circle className="bh-particle-core" cx="22" cy="2.5" r={p.size} fill="currentColor" />
          </g>
        ))}
      </g>

      <g className="bh-core">
        <circle className="bh-core-rim" cx="22" cy="22" r="14.2" fill={`url(#${uid}-rim)`} />
        <circle cx="22" cy="22" r="8.7" fill="#050303" />
        <circle className="bh-core-sheen" cx="22" cy="22" r="9.2" fill="none"
                stroke={`url(#${uid}-arc)`} strokeWidth=".65" strokeLinecap="round"
                strokeDasharray="22 42" opacity=".38" />
      </g>
    </>
  );
}

function BlackHoleBurstLayer({ uid }: { uid: string }) {
  return (
    <g className="bh-burst-layer">
      <circle className="bh-burst-aura" cx="22" cy="22" r="22" fill={`url(#${uid}-burst-aura)`} />
      <g className="bh-burst-particles">
        {BLACK_HOLE_BURST_PARTICLES.map((p, i) => (
          <g key={i} className="bh-burst-particle"
             style={{ "--angle": `${p.angle}deg`, "--delay": `${p.delay}s` } as CSSProperties}>
            <circle className="bh-burst-glow" cx="22" cy="2.4" r={p.size * 2}
                    fill="#ffd8ae" filter={`url(#${uid}-star)`} />
            <circle className="bh-burst-core" cx="22" cy="2.4" r={p.size} fill="#ffe3bf" />
          </g>
        ))}
      </g>
    </g>
  );
}

function BlackHoleGlyph({ bursting, burstKey }: { bursting: boolean; burstKey: number }) {
  const rawId = useId();
  const uid = tokenId(rawId);
  const orbitRef = useRef<SVGGElement | null>(null);
  useSmoothSpin(orbitRef, 9200, bursting);

  return (
    <svg className="action-svg stop-art blackhole-art" viewBox="0 0 44 44" aria-hidden="true">
      <BlackHoleDefs uid={uid} />
      <BlackHoleBody uid={uid} orbitRef={orbitRef} />
      {bursting && <BlackHoleBurstLayer uid={uid} key={burstKey} />}
    </svg>
  );
}

function CloudShape({ variant }: { variant: "a" | "b" }) {
  if (variant === "a") {
    return (
      <g className="ink-cloud">
        <path d="M-6.4 1.9c-1.5-.3-2.1-1.9-1.3-3 .7-1 2.2-.8 2.7.2.9-1.8 3.3-2.3 4.8-.9 1.3-.9 3.1-.4 3.7.9 1.2-.1 2.2.8 2.1 1.9-.1 1.2-1.4 1.8-2.5 1.2" />
        <path d="M-5.1 1.3c-.6-.7-.3-1.7.6-1.9.8-.2 1.5.5 1.2 1.2-.3.7-1.1.8-1.6.3" />
      </g>
    );
  }
  return (
    <g className="ink-cloud ink-cloud-b">
      <path d="M-5.6 1.5c-1.6-.2-2.3-1.9-1.3-3.1.8-.9 2.3-.7 2.8.4.7-1.4 2.6-1.9 3.9-.9 1.2-.7 2.9-.2 3.4 1 1-.1 1.8.7 1.7 1.6-.1 1.1-1.3 1.7-2.2 1.1" />
      <path d="M-.9-.9c.7-.8 2-.7 2.5.2.4.8-.3 1.7-1.2 1.5-.8-.1-1.2-.9-.8-1.5" />
    </g>
  );
}

function InkSunBurstLayer() {
  return (
    <g className="sun-burst-layer">
      <circle className="sun-burst-ring" cx="22" cy="22" r="15.5" fill="none"
              stroke="currentColor" strokeOpacity=".34" strokeWidth=".9" strokeDasharray="3 6" />
      <circle className="sun-burst-ring second" cx="22" cy="22" r="18.3" fill="none"
              stroke="#d96e37" strokeOpacity=".36" strokeWidth=".75" strokeDasharray="2 8" />
    </g>
  );
}

function InkSunGlyph({ bursting, burstKey }: { bursting: boolean; burstKey: number }) {
  const rawId = useId();
  const uid = tokenId(rawId);
  const orbitRef = useRef<SVGGElement | null>(null);
  useSmoothSpin(orbitRef, 11500, bursting, ".cloud-upright");

  return (
    <svg className="action-svg stop-art ink-sun-art" viewBox="0 0 44 44" aria-hidden="true">
      <defs>
        <radialGradient id={`${uid}-sunfill`} cx="46%" cy="42%" r="66%">
          <stop offset="0%" stopColor="#f29b58" />
          <stop offset="54%" stopColor="#e1793f" />
          <stop offset="100%" stopColor="#c6562a" />
        </radialGradient>
        <radialGradient id={`${uid}-sunaura`} cx="50%" cy="50%" r="50%">
          <stop offset="0%" stopColor="#e9854a" stopOpacity=".26" />
          <stop offset="62%" stopColor="#e9854a" stopOpacity=".08" />
          <stop offset="100%" stopColor="#e9854a" stopOpacity="0" />
        </radialGradient>
        <radialGradient id={`${uid}-sunwash`} cx="50%" cy="50%" r="50%">
          <stop offset="0%" stopColor="#df743c" stopOpacity=".38" />
          <stop offset="76%" stopColor="#df743c" stopOpacity=".12" />
          <stop offset="100%" stopColor="#df743c" stopOpacity="0" />
        </radialGradient>
        <filter id={`${uid}-sunink`} x="-30%" y="-30%" width="160%" height="160%">
          <feTurbulence type="fractalNoise" baseFrequency="0.8" numOctaves="2" seed="9" result="noise" />
          <feDisplacementMap in="SourceGraphic" in2="noise" scale="1.05" xChannelSelector="R" yChannelSelector="G" />
        </filter>
        <filter id={`${uid}-cloudink`} x="-30%" y="-30%" width="160%" height="160%">
          <feTurbulence type="fractalNoise" baseFrequency="1.15" numOctaves="1" seed="5" result="noise" />
          <feDisplacementMap in="SourceGraphic" in2="noise" scale=".55" xChannelSelector="R" yChannelSelector="G" />
        </filter>
      </defs>

      <g className="ink-sun-body">
        <circle className="sun-aura" cx="22" cy="22" r="15" fill={`url(#${uid}-sunaura)`} />
        <circle className="sun-wash" cx="22" cy="22" r="11.6" fill={`url(#${uid}-sunwash)`} />
        <g filter={`url(#${uid}-sunink)`}>
          <path className="sun-disc"
                d="M22 12.7c5.1-.2 9.5 3.8 9.5 9 0 5.3-4.1 9.7-9.4 9.7-5.4 0-9.7-4.1-9.7-9.5 0-5.2 4.1-9 9.6-9.2z"
                fill={`url(#${uid}-sunfill)`} />
          <path className="sun-rim"
                d="M22 12.4c5.4-.2 9.9 4 9.8 9.3-.1 5.4-4.3 9.9-9.6 9.9-5.5 0-10-4.2-10-9.7 0-5.3 4.2-9.3 9.8-9.5"
                fill="none" stroke="currentColor" strokeOpacity=".76" strokeWidth="1.15" strokeLinecap="round" />
          <path className="sun-rim" d="M13.6 26.8c1.8 3 5.1 4.8 8.6 4.7"
                fill="none" stroke="currentColor" strokeOpacity=".28" strokeWidth=".7" strokeLinecap="round" />
          <path className="sun-streak" d="M17.6 17c2.2-2.6 5.4-3.3 8.1-2.2"
                fill="none" stroke="#f8bc7c" strokeOpacity=".56" strokeWidth="1" strokeLinecap="round" />
          <path className="sun-streak" d="M25.8 27.4c2.1-.4 3.7-1.8 4.3-3.8"
                fill="none" stroke="#8f3b1f" strokeOpacity=".32" strokeWidth=".8" strokeLinecap="round" />
        </g>
      </g>

      <g ref={orbitRef} className="cloud-orbit" filter={`url(#${uid}-cloudink)`}>
        <g transform="translate(22 6.4)">
          <g className="cloud-upright"><CloudShape variant="a" /></g>
        </g>
        <g transform="translate(37.2 27.8)">
          <g className="cloud-upright"><CloudShape variant="b" /></g>
        </g>
        <g transform="translate(21.8 38.5)">
          <g className="cloud-upright"><CloudShape variant="a" /></g>
        </g>
        <g transform="translate(6.8 28.2)">
          <g className="cloud-upright"><CloudShape variant="b" /></g>
        </g>
      </g>

      {bursting && <InkSunBurstLayer key={burstKey} />}
    </svg>
  );
}

const MORPH_PARTICLES = [
  { tx: 0, ty: -14.7, ex: 0, ey: -22, size: 1.15, tone: "warm" },
  { tx: 15.8, ty: 13, ex: 21, ey: 17, size: 0.95, tone: "cool" },
  { tx: -15.8, ty: 13, ex: -21, ey: 17, size: 1.0, tone: "amber" },
  { tx: -7.5, ty: 1.5, ex: -15, ey: 5, size: 0.8, tone: "warm" },
  { tx: 7.5, ty: 1.5, ex: 15, ey: 5, size: 0.85, tone: "cool" },
  { tx: 0, ty: 13, ex: 0, ey: 20, size: 0.8, tone: "amber" },
  { tx: -11, ty: -6, ex: -17, ey: -11, size: 0.7, tone: "warm" },
  { tx: 11, ty: -6, ex: 17, ey: -11, size: 0.75, tone: "cool" },
  { tx: 0, ty: -4, ex: 4, ey: -25, size: 0.65, tone: "amber" },
  { tx: -5, ty: 16, ex: -8, ey: 24, size: 0.7, tone: "warm" },
  { tx: 5, ty: 16, ex: 8, ey: 24, size: 0.7, tone: "cool" },
  { tx: 12, ty: 5, ex: 19, ey: 9, size: 0.6, tone: "amber" },
];

function BlackHoleFinishGlyph() {
  const rawId = useId();
  const uid = tokenId(rawId);
  return (
    <svg className="action-svg finish-art finish-art-dark" viewBox="0 0 44 44" aria-hidden="true">
      <DarkTriangleDefs uid={uid} />
      <defs>
        <radialGradient id={`${uid}-finish-rim`} cx="46%" cy="48%" r="54%">
          <stop offset="0%" stopColor="#000000" stopOpacity="0" />
          <stop offset="54%" stopColor="#000000" stopOpacity="0" />
          <stop offset="74%" stopColor="#ffd2aa" stopOpacity=".45" />
          <stop offset="90%" stopColor="#b85a35" stopOpacity=".12" />
          <stop offset="100%" stopColor="#000000" stopOpacity="0" />
        </radialGradient>
      </defs>
      <circle className="finish-flash" cx="22" cy="22" r="1.5" />
      <g className="finish-collapse">
        <circle cx="22" cy="22" r="13.5" fill={`url(#${uid}-finish-rim)`} />
        <circle cx="22" cy="22" r="8.7" fill="#050303" />
      </g>
      <g className="finish-particles">
        {MORPH_PARTICLES.map((p, i) => (
          <circle key={i} className={`finish-particle tone-${p.tone}`}
                  style={{ "--tx": `${p.tx}px`, "--ty": `${p.ty}px`,
                           "--ex": `${p.ex}px`, "--ey": `${p.ey}px` } as CSSProperties}
                  cx="22" cy="22" r={p.size} />
        ))}
      </g>
      <g className="finish-triangle-wrap">
        <DarkTriangleShape uid={uid} />
      </g>
    </svg>
  );
}

function InkSunFinishGlyph() {
  const rawId = useId();
  const uid = tokenId(rawId);
  return (
    <svg className="action-svg finish-art finish-art-light" viewBox="0 0 44 44" aria-hidden="true">
      <InkDefs uid={uid} />
      <defs>
        <radialGradient id={`${uid}-sunfill`} cx="46%" cy="42%" r="66%">
          <stop offset="0%" stopColor="#f29b58" />
          <stop offset="54%" stopColor="#e1793f" />
          <stop offset="100%" stopColor="#c6562a" />
        </radialGradient>
        <filter id={`${uid}-sunink`} x="-30%" y="-30%" width="160%" height="160%">
          <feTurbulence type="fractalNoise" baseFrequency="0.8" numOctaves="2" seed="9" result="noise" />
          <feDisplacementMap in="SourceGraphic" in2="noise" scale="1.05" xChannelSelector="R" yChannelSelector="G" />
        </filter>
      </defs>
      <g className="finish-sun-shrink">
        <g filter={`url(#${uid}-sunink)`}>
          <circle cx="22" cy="22" r="8.8" fill={`url(#${uid}-sunfill)`} />
          <circle cx="22" cy="22" r="8.8" fill="none" stroke="currentColor"
                  strokeOpacity=".75" strokeWidth="1.1" />
        </g>
        <g transform="translate(22 7.6)"><CloudShape variant="a" /></g>
        <g transform="translate(35.6 27.2)"><CloudShape variant="b" /></g>
        <g transform="translate(8.4 27.6)"><CloudShape variant="a" /></g>
      </g>
      <circle className="finish-ink-dot" cx="22" cy="22" r="1.35" />
      <circle className="finish-ink-bloom b1" cx="22" cy="22" r="1.5" />
      <circle className="finish-ink-bloom b2" cx="22" cy="22" r="1.5" />
      <g className="finish-ink-triangle">
        <InkTriangleShape uid={uid} />
      </g>
    </svg>
  );
}

function EnterDarkGlyph() {
  const rawId = useId();
  const uid = tokenId(rawId);
  return (
    <svg className="action-svg enter-art enter-art-dark" viewBox="0 0 44 44" aria-hidden="true">
      <DarkTriangleDefs uid={uid} />
      <BlackHoleDefs uid={uid} />
      <g className="enter-triangle">
        <DarkTriangleShape uid={uid} />
      </g>
      <g className="enter-blackhole">
        <BlackHoleBody uid={uid} />
      </g>
    </svg>
  );
}

function EnterLightGlyph() {
  const rawId = useId();
  const uid = tokenId(rawId);
  return (
    <svg className="action-svg enter-art enter-art-light" viewBox="0 0 44 44" aria-hidden="true">
      <InkDefs uid={uid} />
      <defs>
        <radialGradient id={`${uid}-sunfill`} cx="46%" cy="42%" r="66%">
          <stop offset="0%" stopColor="#f29b58" />
          <stop offset="54%" stopColor="#e1793f" />
          <stop offset="100%" stopColor="#c6562a" />
        </radialGradient>
        <radialGradient id={`${uid}-sunaura`} cx="50%" cy="50%" r="50%">
          <stop offset="0%" stopColor="#e9854a" stopOpacity=".26" />
          <stop offset="62%" stopColor="#e9854a" stopOpacity=".08" />
          <stop offset="100%" stopColor="#e9854a" stopOpacity="0" />
        </radialGradient>
        <filter id={`${uid}-sunink`} x="-30%" y="-30%" width="160%" height="160%">
          <feTurbulence type="fractalNoise" baseFrequency="0.8" numOctaves="2" seed="9" result="noise" />
          <feDisplacementMap in="SourceGraphic" in2="noise" scale="1.05" xChannelSelector="R" yChannelSelector="G" />
        </filter>
        <filter id={`${uid}-cloudink`} x="-30%" y="-30%" width="160%" height="160%">
          <feTurbulence type="fractalNoise" baseFrequency="1.15" numOctaves="1" seed="5" result="noise" />
          <feDisplacementMap in="SourceGraphic" in2="noise" scale=".55" xChannelSelector="R" yChannelSelector="G" />
        </filter>
      </defs>
      <g className="enter-ink-triangle">
        <InkTriangleShape uid={uid} />
      </g>
      <circle className="enter-ink-dot" cx="22" cy="22" r="1.35" fill="currentColor" />
      <g className="enter-sun">
        <circle cx="22" cy="22" r="15" fill={`url(#${uid}-sunaura)`} />
        <g filter={`url(#${uid}-sunink)`}>
          <path className="sun-disc"
                d="M22 12.7c5.1-.2 9.5 3.8 9.5 9 0 5.3-4.1 9.7-9.4 9.7-5.4 0-9.7-4.1-9.7-9.5 0-5.2 4.1-9 9.6-9.2z"
                fill={`url(#${uid}-sunfill)`} />
          <path className="sun-rim"
                d="M22 12.4c5.4-.2 9.9 4 9.8 9.3-.1 5.4-4.3 9.9-9.6 9.9-5.5 0-10-4.2-10-9.7 0-5.3 4.2-9.3 9.8-9.5"
                fill="none" stroke="currentColor" strokeOpacity=".76" strokeWidth="1.15" strokeLinecap="round" />
        </g>
        <g className="enter-clouds" filter={`url(#${uid}-cloudink)`}>
          <g transform="translate(22 6.4)"><CloudShape variant="a" /></g>
          <g transform="translate(37.2 27.8)"><CloudShape variant="b" /></g>
          <g transform="translate(21.8 38.5)"><CloudShape variant="a" /></g>
          <g transform="translate(6.8 28.2)"><CloudShape variant="b" /></g>
        </g>
      </g>
    </svg>
  );
}

export function SendStopControls({
  dark, busy, canSend, queueBurst, onSend, onStop,
}: Props) {
  const [starting, setStarting] = useState(false);
  const [ending, setEnding] = useState(false);
  const wasBusy = useRef(busy);
  const [bursting, setBursting] = useState(false);
  const burstTimer = useRef<number | null>(null);

  // 发送 -> 停止：先播“三角吸入 / 墨迹化开成日”，再接上运行态；
  // 停止 -> 发送：任务结束时播放重组 / 聚点展开，再交回普通发送按钮。
  useEffect(() => {
    if (busy) {
      const firstStart = !wasBusy.current;
      wasBusy.current = true;
      setEnding(false);
      if (!firstStart) {
        setStarting(false);
        return;
      }
      setStarting(true);
      const timer = window.setTimeout(() => setStarting(false), ENTER_MS);
      return () => window.clearTimeout(timer);
    }
    setStarting(false);
    if (!wasBusy.current) return;
    wasBusy.current = false;
    setEnding(true);
    const timer = window.setTimeout(() => setEnding(false), MORPH_MS);
    return () => window.clearTimeout(timer);
  }, [busy]);

  // 排队点击（运行中按 Enter 提交）只负责短促加速；到点自动恢复原速。
  useEffect(() => {
    if (!queueBurst) return;
    setBursting(true);
    if (burstTimer.current) window.clearTimeout(burstTimer.current);
    burstTimer.current = window.setTimeout(() => setBursting(false), BURST_MS);
    return () => {
      if (burstTimer.current) window.clearTimeout(burstTimer.current);
    };
  }, [queueBurst]);

  const phase = busy ? (starting ? "starting" : "stop") : ending ? "ending" : "send";

  return (
    <div className={`composer-actions${dark ? " is-dark" : " is-light"}`}>
      {phase === "starting" && (
        <button type="button" className="action-square stop is-starting" onClick={onStop}
                aria-label="停止" title="停止当前任务">
          {dark ? <EnterDarkGlyph /> : <EnterLightGlyph />}
        </button>
      )}

      {phase === "stop" && (
        <button type="button" className={`action-square stop${bursting ? " is-burst" : ""}`}
                onClick={onStop} aria-label="停止" title="停止当前任务">
          {dark
            ? <BlackHoleGlyph bursting={bursting} burstKey={queueBurst} />
            : <InkSunGlyph bursting={bursting} burstKey={queueBurst} />}
        </button>
      )}

      {phase === "ending" && (
        <div className="action-square action-ending" aria-hidden="true">
          {dark ? <BlackHoleFinishGlyph /> : <InkSunFinishGlyph />}
        </div>
      )}

      {phase === "send" && (
        <button type="button" className="action-square send" onClick={onSend}
                disabled={!canSend} aria-label="发送" title="发送">
          <SendArtwork dark={dark} />
        </button>
      )}
    </div>
  );
}