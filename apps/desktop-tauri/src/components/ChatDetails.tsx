import { memo, useEffect, useState } from "react";

const random = (min: number, max: number) => min + Math.random() * (max - min);

function makeBamboo() {
  return {
    height: random(21, 45), tilt: random(-21, 21), offset: random(-12, 12),
    ink: random(.22, .52), width: random(1.2, 2.8),
    branches: Array.from({ length: Math.floor(random(3, 6)) }, (_, i) => ({
      y: 8 + i * 7, direction: (i % 2 ? 1 : -1) * random(.65, 1.15),
      angle: random(-28, 20), leaves: Math.floor(random(2, 5)),
    })),
  };
}

function Bamboo({ position }: { position: number }) {
  const [plant, renew] = useState(makeBamboo);
  const [timing] = useState(() => ({
    animationDuration: random(3.5, 6.8) + "s", animationDelay: random(-2.1, 1.6) + "s",
  }));
  return <i className="bamboo" style={{
    ...timing, left: position + "%", height: plant.height + "px",
    marginLeft: plant.offset - 22, color: `rgba(34,68,54,${plant.ink})`,
  }} onAnimationIteration={e => { if (e.target === e.currentTarget) renew(makeBamboo()); }}>
    <svg viewBox="0 0 44 46" style={{ transform: `rotate(${plant.tilt}deg)` }} fill="currentColor">
      <path d="M22 47V4" stroke="currentColor" strokeWidth={plant.width} strokeDasharray="11 1.1 9 1 8 1 7 1 5" />
      {plant.branches.map((b, i) =>
        <g key={i} transform={`translate(22 ${b.y}) scale(${b.direction} 1) rotate(${b.angle})`}>
          <path d="M0 1 Q5 -6 13 -5" fill="none" stroke="currentColor" strokeWidth=".8" />
          {Array.from({length: b.leaves}, (_, j) =>
            <path key={j} transform={`translate(${4 + j * 2.7} ${j ? -5 : -3}) rotate(${[68,-53,28,-9][j]})`}
              d="M0 0 Q5 -3 12 2 Q5 1 0 0Z" />)}
        </g>)}
    </svg>
    <b />
  </i>;
}

export const WorkScene = memo(function WorkScene({ dark, working }: { dark: boolean; working: boolean }) {
  const [visible, setVisible] = useState(working);
  useEffect(() => {
    if (working) { setVisible(true); return; }
    if (!visible) return;
    const timeout = window.setTimeout(() => setVisible(false), 720);
    return () => clearTimeout(timeout);
  }, [working, visible]);
  if (!visible && !working) return null;
  return <div className={`work-scene ${dark ? "night" : "grove"}`} data-ending={!working} aria-hidden="true">
    {dark ? Array.from({ length: 21 }, (_, i) =>
      <i key={i} style={{
        left: (i + .25) * 100 / 21 + "%",
        animationDelay: -(i * 1.73 % 5) + "s",
        animationDuration: (3.6 + i % 4 * .72) + "s",
      }} />) : Array.from({length: 24}, (_, i) => <Bamboo key={i} position={(i + .5) * 100 / 24} />)}
  </div>;
});

