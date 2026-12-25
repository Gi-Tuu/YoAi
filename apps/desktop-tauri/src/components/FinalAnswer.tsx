import { memo, useLayoutEffect, useRef } from "react";
import { Markdown } from "./Markdown";

interface Props {
  text: string;
  revealing: boolean;
  finish: () => void;
  follow: () => void;
}

// Use the laid-out Markdown as the source of truth, including wrapped lines and inline styles.
function timeline(body: HTMLElement) {
  const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  const stops: { node: Node; start: number; end: number; at: number }[] = [];
  const segmenter = new Intl.Segmenter("zh", { granularity: "grapheme" });
  let duration = 0;
  // Bound work for large pasted files. A stop can reveal multiple characters on a long reply.
  const stride = Math.max(1, Math.ceil((body.textContent?.length ?? 0) / 3000));
  let n = 0;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const value = node.textContent ?? "";
    if (node.parentElement?.closest("button, .code-head")) continue;
    for (const { index, segment } of segmenter.segment(value)) {
      if (!segment.trim()) continue;
      if (++n % stride === 0 || n === 1) stops.push({ node, start: index, end: index + segment.length, at: duration });
      duration += /[。！？!?；]/.test(segment) ? 142 : /[，、：,.:]/.test(segment) ? 76 : 27;
    }
  }
  const factor = Math.min(1.35, 5180 / Math.max(1, duration));
  for (const stop of stops) stop.at *= factor;
  return { stops, total: duration * factor };
}

export const FinalAnswer = memo(function FinalAnswer({ text, revealing, finish, follow }: Props) {
  const root = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const box = root.current;
    if (!box || !revealing) return;
    const body = box.querySelector<HTMLElement>(".md-body")!;
    if (!box.clientWidth || !Intl.Segmenter || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      finish();
      return;
    }
    const { stops, total } = timeline(body);
    if (!stops.length) { finish(); return; }
    const range = document.createRange();
    // Paint the moving front on the actual text, without wrapping or reflowing Markdown.
    const bands = typeof Highlight === "function" && window.CSS?.highlights
      ? ["yoai-trace", "yoai-tip"].map(name => {
          const span = document.createRange();
          const paint = new Highlight(span);
          CSS.highlights.set(name, paint);
          return { name, span, paint };
        }) : [];
    const start = performance.now();
    let frame = 0, cursor = 0, height = 0, warm = 0, hot = 0;
    let left = 0, width = 0, y = 0;
    const tick = () => {
      const elapsed = performance.now() - start;
      if (elapsed >= total + (bands.length ? 220 : 0)) { finish(); return; }
      if (cursor < stops.length && stops[cursor]!.at <= elapsed) {
        while (cursor + 1 < stops.length && stops[cursor + 1]!.at <= elapsed) cursor++;
        const stop = stops[cursor++]!;
        range.setStart(stop.node, stop.start);
        range.setEnd(stop.node, stop.end);
        const glyph = range.getBoundingClientRect();
        const bounds = box.getBoundingClientRect();
        left = glyph.left - bounds.left;
        width = glyph.width;
        y = Math.max(0, Math.floor(glyph.top - bounds.top) - 2);
        const bottom = Math.ceil(glyph.bottom - bounds.top) + 3;
        if (bottom > height) {
          height = bottom;
          box.style.height = height + "px";
          follow();
        }
      }
      const at = stops[cursor - 1]!.at;
      const travel = Math.min(46, (stops[cursor]?.at ?? total) - at);
      const x = left + (width + 4) * Math.min(1, (elapsed - at) / Math.max(1, travel));
      body.style.maskImage = `linear-gradient(#000 ${y}px, transparent ${y}px),linear-gradient(90deg,#000 ${x - 5}px,transparent ${x + 3}px)`;
      while (hot < cursor && elapsed - stops[hot]!.at > 82) hot++;
      while (warm < hot && elapsed - stops[warm]!.at > 212) warm++;
      bands.forEach(({ span }, i) => {
        const from = i ? hot : warm, to = i ? cursor : hot;
        if (from >= to) { span.collapse(); return; }
        const first = stops[from]!, last = stops[to - 1]!;
        span.setStart(first.node, first.start);
        span.setEnd(last.node, last.end);
      });
      frame = requestAnimationFrame(tick);
    };
    tick();
    window.addEventListener("resize", finish);
    return () => {
      cancelAnimationFrame(frame);
      for (const {name, paint} of bands) {
        if (CSS.highlights.get(name) === paint) CSS.highlights.delete(name);
      }
      window.removeEventListener("resize", finish);
      body.style.removeProperty("mask-image");
      box.style.removeProperty("height");
    };
  }, [text, revealing, finish, follow]);

  return <div ref={root} className="final-answer" data-revealing={revealing}
    title={revealing ? "点击显示全文" : undefined}
    tabIndex={revealing ? 0 : undefined}
    onKeyDown={e => {
      if (revealing && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); finish(); }
    }}
    onClickCapture={e => {
      if (revealing) { e.preventDefault(); e.stopPropagation(); finish(); }
    }}>
    <Markdown text={text} />
  </div>;
});
