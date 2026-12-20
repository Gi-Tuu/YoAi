import {MemoryDynamics} from "./memoryDynamics";
import {arrange,paint,type Leaf} from "./MemoryScene";
import { useEffect, useRef, useState } from "react";
import type { KnowledgeGraph, KnowledgeGraphEdge } from "../types/ipc";

interface Props {
  graph: KnowledgeGraph;
  dark:boolean; motion:boolean;
  selectedId: string | null;
  highlightIds?: Set<string> | null;
  /** 每次变化都把对应节点居中并选中（用于从列表跳转 / 新建后聚焦）。 */
  focusRequest?: { id: string; nonce: number } | null;
  onSelect: (id: string | null) => void;
}

const MIN_K = 0.28;
const MAX_K = 3.4;
function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v));
}

export function KnowledgeGraphCanvas({
  graph, dark, motion, selectedId, highlightIds = null, focusRequest = null, onSelect,
}: Props) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const simRef = useRef<Map<string, Leaf>>(new Map());
  const edgesRef = useRef<KnowledgeGraphEdge[]>([]);
  const night=useRef(dark);
  night.current=dark;
  const clock=useRef(0);
  const physics=useRef<MemoryDynamics|null>(null);
  const [paused,pause]=useState(false);
  const [reduce,reduceMotion]=useState(()=>window.matchMedia?.("(prefers-reduced-motion: reduce)").matches??false);
  const moving=motion&&!paused&&!reduce;
  useEffect(()=>{
    const media=window.matchMedia?.("(prefers-reduced-motion: reduce)");
    const update=()=>reduceMotion(!!media?.matches);
    media?.addEventListener?.("change",update);
    return ()=>media?.removeEventListener?.("change",update);
  },[]);
  const sizeRef = useRef({ w: 800, h: 600, dpr: 1 });
  const viewRef = useRef({ k: 1, x: 0, y: 0 });
  const selectedRef = useRef<string | null>(selectedId);
  const highlightRef = useRef<Set<string> | null>(highlightIds);
  const onSelectRef = useRef(onSelect);
  const dragRef = useRef<{
    mode: "node" | "pan"; id?: string; startX: number; startY: number;
    originX?: number; originY?: number; moved: boolean;
  } | null>(null);
  const autoFitRef = useRef(true);
  const [hover, setHover] = useState<{ id: string; x: number; y: number } | null>(null);
  const [empty, setEmpty] = useState(true);

  useEffect(() => { selectedRef.current = selectedId; drawNow(); }, [selectedId]);
  useEffect(() => { highlightRef.current = highlightIds; drawNow(); }, [highlightIds]);
  useEffect(() => { onSelectRef.current = onSelect; }, [onSelect]);

  function drawNow() {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext?.("2d");
    if (!canvas || !ctx) return;
    const { w, h, dpr } = sizeRef.current;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    drawScene(ctx, w, h);
  }

  function worldToScreen(x: number, y: number, w: number, h: number) {
    const view = viewRef.current;
    return { x: w / 2 + view.x + x * view.k, y: h / 2 + view.y + y * view.k };
  }

  function drawScene(ctx:CanvasRenderingContext2D,w:number,h:number){
    paint(ctx,w,h,viewRef.current,simRef.current,edgesRef.current,night.current,
      selectedRef.current,highlightRef.current,clock.current);
    for(const p of physics.current?.drops??[]){
      const at=worldToScreen(p.x,p.y,w,h);
      ctx.globalAlpha=.7*(1-p.age/.68);ctx.fillStyle="#30493e";ctx.beginPath();
      ctx.arc(at.x,at.y,1.7-p.age,0,Math.PI*2);ctx.fill();
    }
    ctx.globalAlpha=1;
  }

  function fitView(animate = false) {
    const { w, h } = sizeRef.current;
    const nodes = Array.from(simRef.current.values());
    if (!nodes.length || !w || !h) return;
    let minX = -215, maxX = 215, minY = -155, maxY = night.current?155:217;
    for (const n of nodes) {
      minX = Math.min(minX, n.x); maxX = Math.max(maxX, n.x);
      minY = Math.min(minY, n.y); maxY = Math.max(maxY, n.y);
    }
    const bw = Math.max(60, maxX - minX);
    const bh = Math.max(60, maxY - minY);
    const targetK = clamp(Math.min((w - 140) / bw, (h - 120) / bh), MIN_K, 1.35);
    const k = animate ? viewRef.current.k + (targetK - viewRef.current.k) * 0.8 : targetK;
    viewRef.current = {
      k,
      x: -((minX + maxX) / 2) * k,
      y: -((minY + maxY) / 2) * k,
    };
    drawNow();
  }

  useEffect(()=>{
    simRef.current=arrange(graph.nodes,dark);
    edgesRef.current=graph.edges;
    physics.current=new MemoryDynamics(simRef.current,graph.edges,dark);
    setEmpty(!graph.nodes.length);
    setHover(null);
    autoFitRef.current=true;
    if(graph.nodes.length)fitView();else drawNow();
  },[graph,dark]);

  useEffect(()=>{
    const scene=physics.current;
    if(!moving||empty||!scene)return;
    let frame=0,last=performance.now();
    const tick=(now:number)=>{
      frame=requestAnimationFrame(tick);
      const elapsed=now-last;
      if(document.hidden){last=now;return}
      const active=scene.held||now<scene.activeUntil;
      if(!active&&elapsed<(graph.nodes.length>100?62:40))return;
      last=now;
      if(!canvasRef.current?.getClientRects().length)return;
      const dt=Math.min(.08,elapsed/1000);
      clock.current+=dt;
      scene.advance(dt,clock.current,!!selectedRef.current||!!document.querySelector(".rev-shade,.kb-modal"));
      drawNow();
    };
    frame=requestAnimationFrame(tick);
    return ()=>cancelAnimationFrame(frame);
  },[moving,empty,graph,dark]);

  // 聚焦请求：选中并把节点移到视野中心
  useEffect(() => {
    if (!focusRequest||focusRequest.id!==selectedRef.current) return;
    const node = simRef.current.get(focusRequest.id);
    if (!node) return;
    autoFitRef.current=false;
    const k = Math.max(1.2, viewRef.current.k);
    viewRef.current = { k, x: -node.x * k, y: -node.y * k };
    drawNow();
  }, [focusRequest,graph]);

  // 尺寸自适应
  useEffect(() => {
    const wrap = wrapRef.current;
    if (!wrap) return;
    function resize() {
      const rect = wrap!.getBoundingClientRect();
      const w = Math.max(240, rect.width || 800);
      const h = Math.max(220, rect.height || 560);
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      sizeRef.current = { w, h, dpr };
      const canvas = canvasRef.current;
      if (canvas) {
        canvas.width = Math.round(w * dpr);
        canvas.height = Math.round(h * dpr);
      }
      if(autoFitRef.current)fitView();else drawNow();
    }
    resize();
    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      ro = new ResizeObserver(resize);
      ro.observe(wrap);
    }
    window.addEventListener("resize", resize);
    return () => {
      ro?.disconnect();
      window.removeEventListener("resize", resize);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 滚轮缩放（非 passive 才能 preventDefault）
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    function onWheel(ev: WheelEvent) {
      ev.preventDefault();
      const rect = canvas!.getBoundingClientRect();
      const mx = ev.clientX - rect.left;
      const my = ev.clientY - rect.top;
      const { w, h } = sizeRef.current;
      const view = viewRef.current;
      autoFitRef.current=false;
      const factor = Math.exp(-ev.deltaY * 0.0015);
      const nextK = clamp(view.k * factor, MIN_K, MAX_K);
      const wx = (mx - w / 2 - view.x) / view.k;
      const wy = (my - h / 2 - view.y) / view.k;
      viewRef.current = {
        k: nextK,
        x: mx - w / 2 - wx * nextK,
        y: my - h / 2 - wy * nextK,
      };
      drawNow();
    }
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  function zoomBy(factor: number) {
    autoFitRef.current=false;
    const { w, h } = sizeRef.current;
    const view = viewRef.current;
    const nextK = clamp(view.k * factor, MIN_K, MAX_K);
    const wx = -view.x / view.k;
    const wy = -view.y / view.k;
    viewRef.current = { k: nextK, x: -wx * nextK, y: -wy * nextK };
    void w; void h;
    drawNow();
  }

  function hitTest(sx: number, sy: number): Leaf | null {
    const { w, h } = sizeRef.current;
    const view = viewRef.current;
    let best: Leaf | null = null;
    let bestD = Infinity;
    for (const node of simRef.current.values()) {
      const p = worldToScreen(node.x, node.y, w, h);
      const r = Math.max(10, node.size * 0.62 * clamp(view.k, 0.5, 1.5) + 6);
      const d = Math.hypot(sx - p.x, sy - p.y);
      if (d <= r && d < bestD) { best = node; bestD = d; }
    }
    return best;
  }

  function localPoint(ev: React.PointerEvent<HTMLCanvasElement>) {
    const rect = ev.currentTarget.getBoundingClientRect();
    return { x: ev.clientX - rect.left, y: ev.clientY - rect.top };
  }

  function onPointerDown(ev: React.PointerEvent<HTMLCanvasElement>) {
    if (ev.button !== 0) return;
    const p = localPoint(ev);
    const view=viewRef.current;
    if(view.k<.65&&simRef.current.size>38&&!selectedRef.current&&!highlightRef.current){
      for(const item of simRef.current.values()){
        const {w,h}=sizeRef.current;
        const center=worldToScreen(item.fork.x,item.fork.y,w,h);
        if(Math.hypot(center.x-p.x,center.y-p.y)<=14){
          autoFitRef.current=false;
          viewRef.current={x:-item.fork.x*1.4,y:-item.fork.y*1.4,k:1.4};
          setHover(null);drawNow();return;
        }
      }
    }
    const node = viewRef.current.k<.65&&simRef.current.size>38&&!selectedRef.current&&!highlightRef.current?null:hitTest(p.x,p.y);
    ev.currentTarget.setPointerCapture?.(ev.pointerId);
    if (node) {
      if(moving)physics.current?.grab(node.id,performance.now());
      dragRef.current = {
        mode: "node", id: node.id, startX: p.x, startY: p.y,
        originX: node.x, originY: node.y, moved: false,
      };
    } else {
      dragRef.current = {
        mode: "pan", startX: p.x, startY: p.y,
        originX: viewRef.current.x, originY: viewRef.current.y, moved: false,
      };
    }
  }

  function onPointerMove(ev: React.PointerEvent<HTMLCanvasElement>) {
    const p = localPoint(ev);
    const drag = dragRef.current;
    if (drag) {
      const dx = p.x - drag.startX;
      const dy = p.y - drag.startY;
      autoFitRef.current=false;
      if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
      if (drag.mode === "pan") {
        viewRef.current.x = (drag.originX ?? 0) + dx;
        viewRef.current.y = (drag.originY ?? 0) + dy;
        drawNow();
      } else if (drag.id) {
        const node = simRef.current.get(drag.id);
        if (node) {
          const k = viewRef.current.k;
          const x=(drag.originX??node.x)+dx/k,y=(drag.originY??node.y)+dy/k;
          if(moving)physics.current?.drag(x,y,performance.now());
          else{node.x=x;node.y=y;drawNow()}
        }
      }
      return;
    }
    const node = viewRef.current.k<.65&&simRef.current.size>38&&!selectedRef.current&&!highlightRef.current?null:hitTest(p.x,p.y);
    const scene=physics.current;
    if(scene&&moving){
      const v=viewRef.current;
      scene.pointer={x:(p.x-sizeRef.current.w/2-v.x)/v.k,y:(p.y-sizeRef.current.h/2-v.y)/v.k};
      scene.hovered=node?.id;scene.activeUntil=performance.now()+220;
    }
    if (node) {
      if (!hover || hover.id !== node.id || Math.abs(hover.x - p.x) > 2 || Math.abs(hover.y - p.y) > 2) {
        setHover({ id: node.id, x: p.x, y: p.y });
      }
      if (canvasRef.current) canvasRef.current.style.cursor = "pointer";
    } else {
      if (hover) setHover(null);
      if (canvasRef.current) canvasRef.current.style.cursor = "grab";
    }
  }

  function onPointerUp(ev: React.PointerEvent<HTMLCanvasElement>) {
    const drag = dragRef.current;
    dragRef.current = null;
    physics.current?.release(performance.now(),!drag?.moved);
    try { ev.currentTarget.releasePointerCapture?.(ev.pointerId); } catch { /* noop */ }
    if (!drag) return;
    if (drag.mode === "node" && drag.id) {
      if (!drag.moved) {
        onSelectRef.current(drag.id);
      }
    } else if (drag.mode === "pan" && !drag.moved) {
      onSelectRef.current(null);
    }
  }

  const hoveredNode = hover ? simRef.current.get(hover.id) : null;
  const hoverEntry = hoveredNode && hoveredNode.kind === "entry"
    ? graph.nodes.find((n) => n.id === hoveredNode.id) : null;
  const width = sizeRef.current.w;
  const styleLeft = hover ? Math.min(hover.x + 14, Math.max(10, width - 190)) : 0;

  return (
    <div className="kb-graph-wrap" ref={wrapRef} data-empty={empty}>
      <canvas
        ref={canvasRef}
        className="kb-graph-canvas"
        role="img"
        aria-label={`知识关系图谱：${graph.nodes.length} 个节点，${graph.edges.length} 条连线`}
        onDoubleClick={()=>{autoFitRef.current=true;fitView()}}
        onPointerCancel={()=>{dragRef.current=null;physics.current?.release(performance.now(),true)}}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerLeave={() => { if (!dragRef.current) setHover(null);if(physics.current){physics.current.pointer=undefined;physics.current.hovered=undefined} }}
      />
      <div className="kb-graph-legend" aria-hidden="true">
        <span><i className="kb-dot solid" />知识条目</span>
        <span><i className="kb-dot hollow" />标签</span>
        <span><i className="kb-line" />关系 / 提及</span>
      </div>
      <div className="kb-graph-tools">
        {motion&&!reduce&&<button type="button" title={paused?"继续运动":"暂停运动"} aria-label={paused?"继续运动":"暂停运动"} aria-pressed={paused}
          onClick={()=>pause(!paused)}>{paused?"▷":"Ⅱ"}</button>}
        <button type="button" title="放大" aria-label="放大图谱" onClick={() => zoomBy(1.22)}>＋</button>
        <button type="button" title="缩小" aria-label="缩小图谱" onClick={() => zoomBy(0.82)}>－</button>
        <button type="button" title="适应画布" aria-label="适应画布" onClick={() => fitView(true)}>⤢</button>
      </div>
      {hover && hoveredNode && (
        <div className="kb-graph-tip" style={{ left: styleLeft, top: Math.max(8, hover.y - 14) }}>
          <strong>{hoveredNode.label}</strong>
          <small>{hoveredNode.kind === "tag" ? `标签 · ${hoveredNode.degree} 条知识`
            : `${hoverEntry?.entry_kind ?? hoveredNode.entry_kind} · ${hoveredNode.degree} 条关系`}</small>
          {hoveredNode.kind==="entry"&&<small>{hoveredNode.linked?"双库关联 · ":""}纳入上下文 {hoveredNode.uses??0} 次</small>}
        </div>
      )}
      {empty && (
        <div className="kb-graph-empty">
          <div className="kb-empty-orbit" aria-hidden="true"><i /><i /><i /><i /></div>
          <strong>关系图谱还是空的</strong>
          <span>记下第一条项目决策、约定或资料，关联会随着标签与提及自动长出来。</span>
        </div>
      )}
    </div>
  );
}
