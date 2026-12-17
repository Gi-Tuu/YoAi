import { memo, useId } from "react";

// Fixed coordinates keep the landscape still while streaming messages.
const noise = (n: number) => {
  const v = Math.sin(n * 78.233) * 43758.5453;
  return v - Math.floor(v);
};

function ridge(peaks: number[], seed: number) {
  const points = peaks.map<[number, number]>((y, i) => [i * 600 / (peaks.length - 1), y]);
  for (let pass = 0; pass < 5; pass++) {
    for (let i = points.length - 1; i > 0; i--) {
      const [x, y] = points[i]!, [a, b] = points[i - 1]!;
      points.splice(i, 0, [(x + a) / 2, (y + b) / 2 + (noise(seed++) - .5) * 14 * .6 ** pass]);
    }
  }
  return "M" + points.map(([x, y]) => x.toFixed(1) + "," + y.toFixed(1)).join(" ") + " V160H0Z";
}

const hills = [
  ridge([89,68,80,55,78,65,89,65,34,53,25,73,60], 3),
  ridge([68,41,65,52,93,77,105,86,82,57,81,65,91], 57),
  ridge([88,78,98,106,125,118,126,107,98,90,72,38,65], 96),
  ridge([90,68,84,115,122,141,144,133,117,128,104,96,78], 132),
];

export const Landscape = memo(function Landscape({ dark }: { dark: boolean }) {
  const id = useId();
  return (
    <svg className="landscape" aria-hidden="true" viewBox="0 0 600 160" preserveAspectRatio="xMidYMid slice">
      <defs>
        <linearGradient id={id} x2="0" y2="1">
          <stop stopColor="currentColor" />
          <stop offset="1" stopColor="currentColor" stopOpacity="0" />
        </linearGradient>
      </defs>
      {dark && Array.from({length: 180}, (_, i) => (
        <circle key={i} cx={noise(i + 1) * 600} cy={noise(i + 240) * 129}
          r={i % 17 ? .7 : 1.5} opacity={.2 + noise(i + 480) * .7} fill="currentColor" />
      ))}
      <g className="sky-disc">
        <circle cx="335" cy="54" r="24" fill={dark ? "#ead8b6" : "#bc4432"} />
        {dark && <circle cx="344" cy="47" r="21" fill="var(--bg)" />}
      </g>
      {hills.map((d, i) => <path key={i} d={d} fill={`url(#${id})`} opacity={(dark ? .045 : .13) * (i + 1)} />)}
      {!dark && <path d="M205 41q6 0 9 5q2-6 10-8 M234 29q5 0 7 3q2-5 8-6 M230 51q4 0 6 3q1-4 6-5"
        stroke="currentColor" strokeWidth="1.6" fill="none" />}
    </svg>
  );
});
