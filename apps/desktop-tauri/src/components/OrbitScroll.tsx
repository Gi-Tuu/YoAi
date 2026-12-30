import { useEffect, useRef } from "react";
import type { RefObject } from "react";

export function OrbitScroll({ viewport, label="对话滚动条", controls="chat-log", onDrag, onNear }: { onDrag?:(y:number|null)=>void; onNear?:(inside:boolean)=>void; viewport: RefObject<HTMLDivElement>; label?:string; controls?:string }) {
  const rail = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = viewport.current;
    const track = rail.current;
    if (!el || !track || typeof ResizeObserver === "undefined") return;
    const orbit=orbitMotion(track);
    const update = (moving = false) => {
      const max = el.scrollHeight - el.clientHeight;
      track.hidden = max < 1;
      const ratio = max > 0 ? Math.min(1, Math.max(0, el.scrollTop / max)) : 0;
      orbit.place(ratio,track.clientHeight,moving && max>0);
    };
    const scroll = () => update(true);
    const observer = new ResizeObserver(() => update());
    observer.observe(el);
    if(el.firstElementChild)observer.observe(el.firstElementChild);
    el.addEventListener("scroll", scroll);
    const wheel = (e: WheelEvent) => {
      if (e.ctrlKey) return;
      e.preventDefault();
      el.scrollTop += e.deltaY * (e.deltaMode === 1 ? 20 : e.deltaMode === 2 ? el.clientHeight : 1);
    };
    track.addEventListener("wheel", wheel, { passive: false });
    update();
    return () => {
      orbit.dispose();
      observer.disconnect();
      el.removeEventListener("scroll", scroll);
      track.removeEventListener("wheel", wheel);
    };
  }, [viewport]);

  const grip = useRef(11);
  function move(y: number) {
    const el = viewport.current!, track = rail.current!;
    const ratio = (y - track.getBoundingClientRect().top - grip.current) / Math.max(1, track.clientHeight - 22);
    el.scrollTop = ratio * (el.scrollHeight - el.clientHeight);
    onDrag?.(y);
  }
  return <div className="orbit-track" ref={rail} tabIndex={0} role="scrollbar" aria-label={label}
    aria-controls={controls} aria-valuemin={0} aria-valuemax={100} aria-valuenow={0}
    onPointerEnter={()=>onNear?.(true)} onPointerLeave={()=>onNear?.(false)}
    onLostPointerCapture={()=>onDrag?.(null)}
    onPointerDown={e => {
      if (e.button !== 0) return;
      const track = e.currentTarget;
      const offset = e.clientY - track.firstElementChild!.getBoundingClientRect().top;
      grip.current = offset >= 0 && offset <= 22 ? offset : 11;
      track.setPointerCapture(e.pointerId);
      move(e.clientY);
    }}
    onPointerMove={e => { if (e.currentTarget.hasPointerCapture(e.pointerId)) move(e.clientY); }}
    onKeyDown={e => {
      const el = viewport.current!;
      const steps: Record<string, number> = { ArrowDown: 42, ArrowUp: -42, PageDown: el.clientHeight,
        PageUp: -el.clientHeight, Home: -el.scrollHeight, End: el.scrollHeight };
      const step = steps[e.key];
      if (step !== undefined) { e.preventDefault(); el.scrollTop += step; }
    }}>
    <span className="orbit-dot" aria-hidden="true"><b /><b /><i /></span>
  </div>;
}

// Shared by the chat rails and the automatically discovered scroll surfaces.
export function orbitMotion(track:HTMLElement){
  const dot = track.querySelector<HTMLElement>(".orbit-dot")!;
  // 两侧单独跟随位移；反向时，上一段余迹仍会自然消退。
  const tails = Array.from(dot.querySelectorAll("b"), node => ({ node, distance: 0, length: 0 }));
  const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)");
  let previous = 0;
  let frame = 0;
  let last = 0;
  let lastAria = "", lastTransform = "";
  function settle(now: number) {
    const dt = Math.max(1, Math.min(50, now - last));
    last = now;
    let moving = false;
    for (const tail of tails) {
      // 按实际帧间隔积分，快速滑动时拖长，停止后渐细、渐短。
      tail.distance *= Math.exp(-dt / 105);
      const target = 58 * Math.tanh(tail.distance / 56);
      tail.length += (target - tail.length) * (1 - Math.exp(-dt / 44));
      if (tail.length < .25 && target < .25) tail.length = tail.distance = 0;
      else moving = true;
      const amount = tail.length / 58;
      tail.node.style.transform = `scale(${.46 + amount * .54}, ${amount})`;
      tail.node.style.opacity = String(.84 * (1 - Math.exp(-tail.length / 15)));
    }
    frame = moving ? requestAnimationFrame(settle) : 0;
  }
  const place = (ratio:number, travel:number, moving:boolean) => {
    const y = ratio * Math.max(0,travel-22);
    const transform = `translateY(${y}px)`;
    if(transform!==lastTransform){dot.style.transform = transform;lastTransform = transform;}
    const aria = String(Math.round(ratio * 100));
    if(aria!==lastAria){track.setAttribute("aria-valuenow", aria);lastAria = aria;}
    if (moving && y !== previous && !reduced?.matches) {
      const tail = tails[y > previous ? 0 : 1]!;
      tail.distance = Math.min(120, tail.distance + Math.abs(y - previous));
      if (!frame) {
        last = performance.now();
        frame = requestAnimationFrame(settle);
      }
    }
    previous = y;
  };
  return {place,dispose:()=>cancelAnimationFrame(frame)};

}
