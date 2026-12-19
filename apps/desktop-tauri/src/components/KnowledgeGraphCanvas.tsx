/** 关系图谱画布：力导向布局 + 拖拽节点 / 平移 / 滚轮缩放 / 标签避让。
 *  纯 Canvas 2D，无第三方依赖；视觉参考深色星图（黑底、白灰节点、细灰连线）。 */
import { useEffect, useRef, useState } from "react";
import type { KnowledgeGraph, KnowledgeGraphEdge, KnowledgeGraphNode } from "../types/ipc";

interface SimNode extends KnowledgeGraphNode {
  x: number;
  y: number;
  vx: number;
  vy: number;
}

interface Props {
  graph: KnowledgeGraph;
  selectedId: string | null;
  highlightIds?: Set<string> | null;
  /** 每次变化都把对应节点居中并选中（用于从列表跳转 / 新建后聚焦）。 */
  focusRequest?: { id: string; nonce: number } | null;
  onSelect: (id: string | null) => void;
}

const MIN_K = 0.28;
const MAX_K = 3.4;
const LABEL_FONT = '500 11px "Segoe UI", "Noto Sans SC", "Microsoft YaHei", system-ui, sans-serif';
const LABEL_FONT_STRONG = '600 12px "Segoe UI", "Noto Sans SC", "Microsoft YaHei", system-ui, sans-serif';

function hash01(text: string, salt: number): number {
  let h = 2166136261 ^ salt;
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return ((h >>> 0) % 100000) / 100000;
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v));
}

function truncate(text: string, max = 18): string {
  const chars = Array.from(text);
  return chars.length > max ? chars.slice(0, max).join("") + "…" : text;
}

export function KnowledgeGraphCanvas({
  graph, selectedId, highlightIds = null, focusRequest = null, onSelect,
}: Props) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const simRef = useRef<Map<string, SimNode>>(new Map());
  const edgesRef = useRef<KnowledgeGraphEdge[]>([]);
  const alphaRef = useRef(0.9);
  const sizeRef = useRef({ w: 800, h: 600, dpr: 1 });
  const viewRef = useRef({ k: 1, x: 0, y: 0 });
  const selectedRef = useRef<string | null>(selectedId);
  const highlightRef = useRef<Set<string> | null>(highlightIds);
  const onSelectRef = useRef(onSelect);
  const runningRef = useRef(false);
  const rafRef = useRef<number | null>(null);
  const dragRef = useRef<{
    mode: "node" | "pan"; id?: string; startX: number; startY: number;
    originX?: number; originY?: number; moved: boolean;
  } | null>(null);
  const autoFitRef = useRef(true);
  const tickRef = useRef(0);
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

  function drawScene(ctx: CanvasRenderingContext2D, w: number, h: number) {
    const sim = simRef.current;
    const nodes = Array.from(sim.values());
    if (!nodes.length) return;
    const view = viewRef.current;
    const k = view.k;
    const selected = selectedRef.current;
    const highlighted = highlightRef.current;
    const neighbors = new Set<string>();
    if (selected) {
      for (const edge of edgesRef.current) {
        if (edge.source === selected) neighbors.add(edge.target);
        if (edge.target === selected) neighbors.add(edge.source);
      }
    }
    const edgeFade = (edge: KnowledgeGraphEdge): number => {
      const isSel = selected && (edge.source === selected || edge.target === selected);
      if (highlighted && highlighted.size) {
        const both = highlighted.has(edge.source) && highlighted.has(edge.target);
        if (!both && !isSel) return 0.035;
        return both ? 0.4 : 0.16;
      }
      if (selected) return isSel ? 0.52 : 0.045;
      const base = edge.relation === "tagged" ? 0.075 : edge.relation === "mentions" ? 0.11 : 0.15;
      return base;
    };

    // 连线
    for (const edge of edgesRef.current) {
      const a = sim.get(edge.source);
      const b = sim.get(edge.target);
      if (!a || !b) continue;
      const pa = worldToScreen(a.x, a.y, w, h);
      const pb = worldToScreen(b.x, b.y, w, h);
      const alpha = edgeFade(edge) * clamp(k, 0.55, 1.5);
      if (alpha <= 0.005) continue;
      // 标签枢纽的连线更细更淡，条目间关系稍实
      const lineW = edge.relation === "tagged"
        ? clamp(k * 0.55, 0.5, 1.1)
        : clamp((0.7 + Math.min(1.1, edge.weight) * 0.45) * k, 0.6, 1.8);
      ctx.beginPath();
      ctx.moveTo(pa.x, pa.y);
      ctx.lineTo(pb.x, pb.y);
      ctx.strokeStyle = edge.relation === "contradicts"
        ? `rgba(255, 190, 190, ${alpha})`
        : `rgba(222, 229, 244, ${alpha})`;
      ctx.lineWidth = lineW;
      ctx.stroke();
    }

    // 节点
    const labelRects: Array<[number, number, number, number]> = [];
    const ordered = [...nodes].sort((a, b) => {
      const aSel = a.id === selected ? 1 : 0;
      const bSel = b.id === selected ? 1 : 0;
      if (aSel !== bSel) return aSel - bSel;
      return a.size - b.size;
    });
    for (const node of ordered) {
      const p = worldToScreen(node.x, node.y, w, h);
      // 屏幕外剔除
      if (p.x < -80 || p.x > w + 80 || p.y < -60 || p.y > h + 60) continue;
      const isSelected = node.id === selected;
      const isNeighbor = neighbors.has(node.id);
      const isHighlighted = !highlighted || highlighted.size === 0 || highlighted.has(node.id);
      const isTag = node.kind === "tag";
      let alpha = 1;
      if (selected) alpha = isSelected || isNeighbor ? 1 : (isTag ? 0.32 : 0.42);
      if (highlighted && highlighted.size) alpha = Math.min(alpha, isHighlighted ? 1 : 0.16);
      const r = Math.max(2.2, node.size * 0.62 * clamp(k, 0.5, 1.5));

      if (!isTag && (isSelected || node.pinned || node.degree >= 4)) {
        const glowR = r * (isSelected ? 4.6 : 3.4);
        const grad = ctx.createRadialGradient(p.x, p.y, r * 0.4, p.x, p.y, glowR);
        const glow = isSelected ? 0.3 : node.pinned ? 0.18 : 0.1;
        grad.addColorStop(0, `rgba(196, 214, 255, ${glow * alpha})`);
        grad.addColorStop(0.55, `rgba(150, 176, 235, ${glow * 0.35 * alpha})`);
        grad.addColorStop(1, "rgba(120, 150, 220, 0)");
        ctx.fillStyle = grad;
        ctx.beginPath();
        ctx.arc(p.x, p.y, glowR, 0, Math.PI * 2);
        ctx.fill();
      }

      ctx.globalAlpha = alpha;
      if (isTag) {
        ctx.beginPath();
        ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(12, 15, 22, 0.92)";
        ctx.fill();
        ctx.strokeStyle = isSelected ? "rgba(198, 218, 255, 0.95)" : "rgba(204, 214, 235, 0.5)";
        ctx.lineWidth = clamp(k, 0.7, 1.3);
        ctx.stroke();
      } else {
        ctx.beginPath();
        ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
        if (isSelected) ctx.fillStyle = "rgb(207, 224, 255)";
        else if (node.pinned) ctx.fillStyle = "rgb(255, 249, 233)";
        else ctx.fillStyle = node.importance >= 4 ? "rgb(244, 247, 255)" : "rgb(218, 224, 238)";
        ctx.fill();
        if (isSelected) {
          ctx.beginPath();
          ctx.arc(p.x, p.y, r + 4.5, 0, Math.PI * 2);
          ctx.strokeStyle = "rgba(176, 204, 255, 0.75)";
          ctx.lineWidth = 1.2;
          ctx.stroke();
        }
      }
      ctx.globalAlpha = 1;

      // 标签：选中/邻居/置顶/高亮优先；缩放到 1.0 以上或节点较少时全显示；其余仅在空间允许时显示
      const showAll = (k >= 1.0 || nodes.length <= 26) && (!highlighted || !highlighted.size || isHighlighted);
      const wantLabel = isSelected || isNeighbor || node.pinned
        || (highlighted && highlighted.size > 0 && isHighlighted)
        || (isTag && k >= 0.62)
        || (showAll && (node.degree > 0 || node.importance >= 4 || k >= 1.25));
      if (!wantLabel) continue;
      const strong = isSelected || isNeighbor || node.pinned;
      ctx.font = strong ? LABEL_FONT_STRONG : LABEL_FONT;
      const text = truncate(node.label, strong ? 22 : 16);
      const tw = ctx.measureText(text).width;
      const lx = p.x + r + 7;
      const ly = p.y + 3.5;
      const rect: [number, number, number, number] = [lx - 3, ly - 11, lx + tw + 3, ly + 5];
      const overlaps = labelRects.some(([x1, y1, x2, y2]) =>
        !(rect[0] > x2 || rect[2] < x1 || rect[1] > y2 || rect[3] < y1));
      if (overlaps && !isSelected) continue;
      labelRects.push(rect);
      ctx.globalAlpha = (selected && !isSelected && !isNeighbor ? 0.45 : 1)
        * (highlighted && highlighted.size && !isHighlighted ? 0.3 : 1)
        * (isTag ? 0.72 : 1);
      ctx.lineJoin = "round";
      ctx.lineWidth = 3.2;
      ctx.strokeStyle = "rgba(3, 4, 7, 0.86)";
      ctx.strokeText(text, lx, ly);
      ctx.fillStyle = isSelected ? "rgb(233, 241, 255)"
        : strong ? "rgba(240, 244, 252, 0.95)"
          : isTag ? "rgba(188, 201, 224, 0.85)" : "rgba(226, 232, 244, 0.86)";
      ctx.fillText(text, lx, ly);
      ctx.globalAlpha = 1;
    }
  }

  function fitView(animate = false) {
    const { w, h } = sizeRef.current;
    const nodes = Array.from(simRef.current.values());
    if (!nodes.length || !w || !h) return;
    let minX = Infinity; let maxX = -Infinity; let minY = Infinity; let maxY = -Infinity;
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

  function step() {
    const alpha = alphaRef.current;
    const nodes = Array.from(simRef.current.values());
    const n = nodes.length;
    if (!n) return;
    const REPULSE = 1150;
    // 斥力
    for (let i = 0; i < n; i += 1) {
      const a = nodes[i]!;
      for (let j = i + 1; j < n; j += 1) {
        const b = nodes[j]!;
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let d2 = dx * dx + dy * dy;
        if (d2 < 0.01) {
          dx = (hash01(a.id + b.id, i + j) - 0.5) * 2;
          dy = (hash01(b.id + a.id, i * 3 + j) - 0.5) * 2;
          d2 = dx * dx + dy * dy + 0.01;
        }
        const d = Math.sqrt(d2);
        const force = (REPULSE * alpha) / Math.max(18, d2);
        const fx = (dx / d) * force;
        const fy = (dy / d) * force;
        a.vx -= fx; a.vy -= fy;
        b.vx += fx; b.vy += fy;
      }
    }
    // 弹簧
    for (const edge of edgesRef.current) {
      const a = simRef.current.get(edge.source);
      const b = simRef.current.get(edge.target);
      if (!a || !b) continue;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const d = Math.max(0.01, Math.sqrt(dx * dx + dy * dy));
      const rest = edge.relation === "tagged" ? 52 : 98 - Math.min(24, edge.weight * 18);
      const strength = (edge.relation === "tagged" ? 0.055 : 0.04) * Math.max(0.4, Math.min(1.4, edge.weight)) * alpha;
      const pull = (d - rest) * strength;
      const fx = (dx / d) * pull;
      const fy = (dy / d) * pull;
      a.vx += fx; a.vy += fy;
      b.vx -= fx; b.vy -= fy;
    }
    // 中心引力 + 阻尼 + 碰撞
    for (const node of nodes) {
      if (node.x === 0 && node.y === 0) continue;
      node.vx += -node.x * 0.0022 * alpha;
      node.vy += -node.y * 0.0022 * alpha;
      node.vx *= 0.84;
      node.vy *= 0.84;
      const speed = Math.sqrt(node.vx * node.vx + node.vy * node.vy);
      const cap = 26;
      if (speed > cap) { node.vx = (node.vx / speed) * cap; node.vy = (node.vy / speed) * cap; }
      node.x += node.vx;
      node.y += node.vy;
    }
    for (let i = 0; i < n; i += 1) {
      const a = nodes[i]!;
      for (let j = i + 1; j < n; j += 1) {
        const b = nodes[j]!;
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        const d2 = dx * dx + dy * dy;
        const minD = 16 + (a.size + b.size) * 0.55;
        if (d2 >= minD * minD || d2 < 0.0001) continue;
        const d = Math.sqrt(d2);
        const push = ((minD - d) / d) * 0.35 * alpha;
        dx *= push; dy *= push;
        a.x -= dx; a.y -= dy;
        b.x += dx; b.y += dy;
      }
    }
    alphaRef.current = Math.max(0.0025, alpha * 0.986);
  }

  function loop() {
    rafRef.current = null;
    tickRef.current += 1;
    if (alphaRef.current > 0.003 && !dragRef.current) {
      // 多步/帧加速收敛；大图降低每帧迭代保持流畅
      const sub = simRef.current.size > 120 ? 1 : 2;
      for (let i = 0; i < sub; i += 1) step();
    }
    if (autoFitRef.current && tickRef.current >= 34) {
      autoFitRef.current = false;
      fitView(false);
    }
    drawNow();
    if (alphaRef.current > 0.003) {
      runningRef.current = true;
      rafRef.current = requestAnimationFrame(loop);
    } else {
      runningRef.current = false;
      if (autoFitRef.current) { autoFitRef.current = false; fitView(false); }
    }
  }

  function kick(strength = 0.55) {
    alphaRef.current = Math.max(alphaRef.current, strength);
    if (!runningRef.current && typeof requestAnimationFrame === "function") {
      runningRef.current = true;
      rafRef.current = requestAnimationFrame(loop);
    }
  }

  // 图数据变化 → 增量更新模拟节点
  useEffect(() => {
    const sim = simRef.current;
    const incoming = new Map(graph.nodes.map((n) => [n.id, n]));
    let removed = 0;
    for (const id of Array.from(sim.keys())) {
      if (!incoming.has(id)) { sim.delete(id); removed += 1; }
    }
    let added = 0;
    const total = Math.max(1, graph.nodes.length);
    graph.nodes.forEach((node, index) => {
      const prev = sim.get(node.id);
      if (prev) {
        Object.assign(prev, node);
        return;
      }
      added += 1;
      const angle = (index / total) * Math.PI * 2 + hash01(node.id, 7) * 0.8;
      const isTag = node.kind === "tag";
      const radius = isTag ? 70 + hash01(node.id, 11) * 90 : 120 + hash01(node.id, 13) * 170;
      sim.set(node.id, {
        ...node,
        x: Math.cos(angle) * radius,
        y: Math.sin(angle) * radius,
        vx: 0, vy: 0,
      });
    });
    edgesRef.current = graph.edges;
    setEmpty(graph.nodes.length === 0);
    if (graph.nodes.length) {
      if (added > 0 || removed > 0) {
        // 节点集合变化才重新热启动；纯内容/关系更新保持布局稳定
        autoFitRef.current = true;
        tickRef.current = 0;
        alphaRef.current = 0.95;
        kick(0.95);
      } else {
        drawNow();
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [graph]);

  // 聚焦请求：选中并把节点移到视野中心
  useEffect(() => {
    if (!focusRequest) return;
    const node = simRef.current.get(focusRequest.id);
    if (!node) return;
    const { w, h } = sizeRef.current;
    const k = Math.max(1.2, viewRef.current.k);
    viewRef.current = { k, x: -node.x * k, y: -node.y * k };
    alphaRef.current = Math.max(alphaRef.current, 0.25);
    kick(0.25);
    drawNow();
    void w; void h;
  }, [focusRequest]);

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
      drawNow();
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

  // 卸载清理
  useEffect(() => () => {
    if (rafRef.current !== null && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(rafRef.current);
    }
  }, []);

  function zoomBy(factor: number) {
    const { w, h } = sizeRef.current;
    const view = viewRef.current;
    const nextK = clamp(view.k * factor, MIN_K, MAX_K);
    const wx = -view.x / view.k;
    const wy = -view.y / view.k;
    viewRef.current = { k: nextK, x: -wx * nextK, y: -wy * nextK };
    void w; void h;
    drawNow();
  }

  function hitTest(sx: number, sy: number): SimNode | null {
    const { w, h } = sizeRef.current;
    const view = viewRef.current;
    let best: SimNode | null = null;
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
    const node = hitTest(p.x, p.y);
    ev.currentTarget.setPointerCapture?.(ev.pointerId);
    if (node) {
      const view = viewRef.current;
      const world = worldToScreen(node.x, node.y, sizeRef.current.w, sizeRef.current.h);
      dragRef.current = {
        mode: "node", id: node.id, startX: p.x, startY: p.y,
        originX: node.x, originY: node.y, moved: false,
      };
      // 拖拽期间冻结该节点速度
      node.vx = 0; node.vy = 0;
      void world; void view;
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
      if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
      if (drag.mode === "pan") {
        viewRef.current.x = (drag.originX ?? 0) + dx;
        viewRef.current.y = (drag.originY ?? 0) + dy;
        drawNow();
      } else if (drag.id) {
        const node = simRef.current.get(drag.id);
        if (node) {
          const k = viewRef.current.k;
          node.x = (drag.originX ?? node.x) + dx / k;
          node.y = (drag.originY ?? node.y) + dy / k;
          node.vx = 0; node.vy = 0;
          alphaRef.current = Math.max(alphaRef.current, 0.22);
          drawNow();
        }
      }
      return;
    }
    const node = hitTest(p.x, p.y);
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
    try { ev.currentTarget.releasePointerCapture?.(ev.pointerId); } catch { /* noop */ }
    if (!drag) return;
    if (drag.mode === "node" && drag.id) {
      if (!drag.moved) {
        onSelectRef.current(drag.id);
      } else {
        kick(0.28); // 松手后让周围节点重新平衡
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
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerLeave={() => { if (!dragRef.current) setHover(null); }}
      />
      <div className="kb-graph-legend" aria-hidden="true">
        <span><i className="kb-dot solid" />知识条目</span>
        <span><i className="kb-dot hollow" />标签</span>
        <span><i className="kb-line" />关系 / 提及</span>
      </div>
      <div className="kb-graph-tools">
        <button type="button" title="放大" aria-label="放大图谱" onClick={() => zoomBy(1.22)}>＋</button>
        <button type="button" title="缩小" aria-label="缩小图谱" onClick={() => zoomBy(0.82)}>－</button>
        <button type="button" title="适应画布" aria-label="适应画布" onClick={() => fitView(true)}>⤢</button>
      </div>
      {hover && hoveredNode && (
        <div className="kb-graph-tip" style={{ left: styleLeft, top: Math.max(8, hover.y - 14) }}>
          <strong>{hoveredNode.label}</strong>
          <small>{hoveredNode.kind === "tag" ? `标签 · ${hoveredNode.degree} 条知识`
            : `${hoverEntry?.entry_kind ?? hoveredNode.entry_kind} · ${hoveredNode.degree} 条关系`}</small>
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