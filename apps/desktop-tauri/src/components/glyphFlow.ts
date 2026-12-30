import {useLayoutEffect,useRef} from "react";

export const tipMs=82, traceMs=212;

// Use the laid-out Markdown as the source of truth, including wrapped lines and inline styles.
export function timeline(body: HTMLElement, inline=false) {
  const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  const stops: { node: Node; start: number; end: number; at: number }[] = [];
  const segmenter = new Intl.Segmenter("zh", { granularity: "grapheme" });
  let duration = 0;
  // Bound work for large pasted files. A stop can reveal multiple characters on a long reply.
  const stride = Math.max(1, Math.ceil((body.textContent?.length ?? 0) / 3000));
  let n = 0;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const value = node.textContent ?? "";
    if (!inline && node.parentElement?.closest("button, .code-head")) continue;
    for (const { index, segment } of segmenter.segment(value)) {
      if (!segment.trim()) continue;
      if (++n % stride === 0 || n === 1) stops.push({ node, start: index, end: index + segment.length, at: duration });
      duration += /[。！？!?；]/.test(segment) ? 142 : /[，、：,.:]/.test(segment) ? 76 : 27;
    }
  }
  const factor = Math.min(1.35, (inline ? 1150 : 5180) / Math.max(1, duration));
  for (const stop of stops) stop.at *= factor;
  return { stops, total: duration * factor };
}


// One range per phase per label. Keep the full layout and accessible text stable.
const selector=[
  ".run-head > *",".queued-wait",".run-error",".run-failover",
  ".process-toggle:not(:has(.thought-core))",".thought-caption > span",
  ".proc-row",".route-node > p",".progress-label",".progress-status",".think-block"
].join(",");
const names=["yoai-pending","yoai-ember","yoai-spark"] as const;

function startFlow(el:HTMLElement, delay:number){
  const text=el.textContent??"";
  if(!text.trim() || text.length>6000)return;
  const {stops,total}=timeline(el,true);
  if(!stops.length)return;
  const layers=names.map(name=>{
    const paint=CSS.highlights.get(name)??new Highlight();
    if(!CSS.highlights.has(name))CSS.highlights.set(name,paint);
    const range=document.createRange();
    paint.add(range);
    return {name,paint,range};
  });
  function band(i:number,from:number,to:number){
    const {range}=layers[i]!;
    if(from>=to){range.collapse();return}
    const first=stops[from]!,last=stops[to-1]!;
    range.setStart(first.node,first.start);
    range.setEnd(last.node,last.end);
  }
  function clear(){
    for(const {name,paint,range} of layers){
      paint.delete(range);
      if(!paint.size && CSS.highlights.get(name)===paint)CSS.highlights.delete(name);
    }
  }
  const start=performance.now()+delay;
  let cursor=0,hot=0,warm=0;
  band(0,0,stops.length);
  return {clear,tick(now:number){
    const elapsed=now-start;
    if(elapsed>=total+220||!el.isConnected||el.textContent!==text||!el.contains(stops[0]!.node))return false;
    const prev=cursor,tip=hot,tail=warm;
    while(cursor<stops.length&&stops[cursor]!.at<=elapsed)cursor++;
    while(hot<cursor&&elapsed-stops[hot]!.at>tipMs)hot++;
    while(warm<hot&&elapsed-stops[warm]!.at>traceMs)warm++;
    if(prev!==cursor)band(0,cursor,stops.length);
    if(tip!==hot||tail!==warm)band(1,warm,hot);
    if(tip!==hot||prev!==cursor)band(2,hot,cursor);
    return true;
  }};
}

export function useGlyphFlow(enabled:boolean){
  const root=useRef<HTMLElement>(null);
  useLayoutEffect(()=>{
    const host=root.current;
    if(!host||!enabled||!Intl.Segmenter||typeof Highlight==="undefined"||!window.CSS?.highlights||
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches)return;
    const active=new Map<HTMLElement,NonNullable<ReturnType<typeof startFlow>>>();
    const deferred=new Map<HTMLElement,boolean>();
    let pointerHeld=false,frame=0;
    // 用户按住鼠标拖拽划词期间暂停新起 CSS.highlights 流动，避免 Range 区间变动和原生选区重绘互相打断；
    // 松开后对仍挂载的元素照常补上，视觉表现不变。
    const onPointerDown=(e:PointerEvent)=>{if(e.button===0)pointerHeld=true};
    const onPointerUp=()=>{
      if(!pointerHeld)return;
      pointerHeld=false;
      const items=Array.from(deferred);deferred.clear();
      for(const [el,initial] of items)if(el.isConnected&&host.contains(el))add(el,initial);
    };
    function draw(now:number){
      frame=0;
      for(const [el,flow] of active){
        if(!flow.tick(now)){flow.clear();active.delete(el)}
      }
      if(active.size)frame=requestAnimationFrame(draw);
    }
    function add(el:HTMLElement,initial=false){
      if(active.has(el))return;
      if(pointerHeld){deferred.set(el,initial);return}
      const panel=el.closest(".process-panel");
      if(panel && panel.getAttribute("data-writing")!=="true")return;
      const flow=startFlow(el,el.matches(".who")?35:el.matches("time")?175:initial&&panel?230:0);
      if(flow)active.set(el,flow);
      if(active.size&&!frame)frame=requestAnimationFrame(draw);
    }
    host.querySelectorAll<HTMLElement>(selector).forEach(el=>add(el,true));
    const observer=new MutationObserver(records=>{
      for(const record of records)for(const node of record.addedNodes){
        if(!(node instanceof HTMLElement)||!host.contains(node))continue;
        if(node.matches(selector))add(node);
        node.querySelectorAll<HTMLElement>(selector).forEach(el=>add(el));
      }
    });
    observer.observe(host,{childList:true,subtree:true});
    window.addEventListener("pointerdown",onPointerDown,true);
    window.addEventListener("pointerup",onPointerUp,true);
    window.addEventListener("pointercancel",onPointerUp,true);
    window.addEventListener("blur",onPointerUp);
    return ()=>{
      observer.disconnect();cancelAnimationFrame(frame);
      window.removeEventListener("pointerdown",onPointerDown,true);
      window.removeEventListener("pointerup",onPointerUp,true);
      window.removeEventListener("pointercancel",onPointerUp,true);
      window.removeEventListener("blur",onPointerUp);
      deferred.clear();
      for(const flow of active.values())flow.clear();
    };
  },[enabled]);
  return root;
}
