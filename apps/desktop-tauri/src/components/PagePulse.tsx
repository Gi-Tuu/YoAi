import { useCallback, useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from "react";
import { ipc } from "../lib/ipc";
import type { RuntimeMsg } from "../types/ipc";

const signals = {
  workHome: ["schedule.state","business.state"], goals: [], project: [], chat: [], comms: ["chat.state"], galaxy: ["archive.state"], boundary: ["boundary.state"],
  usage: ["usage.state"],
  mcp: ["mcp.state", "mcp.config"], skill: ["skill.state", "skill.config", "skill.market.state"],
  meta: ["rsi.meta.state"], schedule: ["schedule.state"], business: ["business.state"], model: ["model.config"],
  knowledge: ["knowledge.state"],
  traffic: [], notes: [], keys: [], memos: [],
  canvas: ["canvas.changed"],
};
export type PageId = keyof typeof signals;

let frozenScene = 0;

// 在 React 切换页面前保留原有排版。cloneNode 不复制滚动位置或事件监听器。
export function freezePage(area: HTMLElement) {
  const copy = area.cloneNode(false) as HTMLElement;
  const offsets: Array<[Element, number, number]> = [];
  for (const child of area.children) {
    if (child.matches(".page-pulse, .window-controls, .window-drag-strip")) continue;
    const clone = child.cloneNode(true) as HTMLElement;
    copy.append(clone);
    const originals = [child, ...Array.from(child.querySelectorAll("*"))];
    const clones = [clone, ...Array.from(clone.querySelectorAll("*"))];
    originals.forEach((node, index) => {
      const dest = clones[index]!;
      if (node.scrollTop || node.scrollLeft) offsets.push([dest, node.scrollTop, node.scrollLeft]);
      if (node instanceof HTMLSelectElement) (dest as HTMLSelectElement).selectedIndex = node.selectedIndex;
      dest.removeAttribute("id");
      // Keep each frozen illustration independent of the incoming page's mask.
      if ((node instanceof HTMLElement || node instanceof SVGElement) && node.dataset.dream) {
        const mask = dest.previousElementSibling?.querySelector("mask");
        if (mask) {
          mask.id = "frozen-dream-" + ++frozenScene;
          const art = dest as HTMLElement | SVGElement;
          if (node instanceof SVGElement) art.setAttribute("mask","url(#"+mask.id+")");
          else art.style.maskImage = node.style.maskImage.replace(node.dataset.dream,mask.id);
          art.dataset.dream = mask.id;
        }
      }
      dest.removeAttribute("autofocus");
    });
  }
  copy.inert = true;
  return { copy, offsets };
}

interface Pulse { reverse:boolean; id: number; y: number; waiting: boolean; frozen: ReturnType<typeof freezePage> }

export function PreviousPage({ frozen }: Pick<Pulse, "frozen">) {
  const host = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    host.current!.replaceChildren(frozen.copy);
    for (const [node, top, left] of frozen.offsets) {
      node.scrollTop = top;
      node.scrollLeft = left;
    }
    return () => frozen.copy.remove();
  }, [frozen]);
  return <div className="pulse-previous" ref={host} />;
}

export function usePagePulse() {
  const [pulse, setPulse] = useState<Pulse | null>(null);
  const serial = useRef(0);
  const pending = useRef<((msg: RuntimeMsg) => void) | null>(null);
  useEffect(() => ipc.onMessage(msg => pending.current?.(msg)), []);
  const begin = useCallback((page: PageId, source?: HTMLElement, session?: string, previous?: string, reverse=false) => {
    const id = ++serial.current;
    const rect = (source ?? document.querySelector(`[data-page="${page}"]`))?.getBoundingClientRect();
    const main = document.querySelector<HTMLElement>(".app-shell > .main-col");
    if (!main?.clientWidth || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      pending.current = null;
      setPulse(null);
      return () => {};
    }
    const area = main.getBoundingClientRect();
    // 连续切换时，未就绪的中间页尚未展示，继续保留用户实际看到的旧页。
    const visible = main.querySelector<HTMLElement>('.page-pulse[data-waiting="true"] .pulse-previous > .main-col');
    const frozen = freezePage(visible ?? main);
    const y = rect ? Math.max(0, Math.min(100,
      (rect.top + rect.height / 2 - area.top) / area.height * 100)) : 50;
    const needs = new Set<string>(signals[page]);
    const waiting = !!session || needs.size > 0;
    const close = () => {
      if (serial.current !== id) return;
      pending.current = null;
      setPulse(null);
    };
    pending.current = waiting ? msg => {
      if (msg.type === "error" && !msg.run_id) { close(); return; }
      if (session) {
        if (msg.type !== "snapshot" || (session === "new" ? msg.current_id === previous : msg.current_id !== session)) return;
      } else if (!needs.delete(msg.type) || needs.size) return;
      pending.current = null;
      setPulse({ reverse,id, y, frozen, waiting: false });
    } : null;
    setPulse({ reverse,id, y, frozen, waiting });
    return close;
  }, []);
  useEffect(() => {
    if (!pulse) return;
    const fallback=window.setTimeout(()=>{pending.current=null;setPulse(null)},pulse.waiting?5000:1400);
    const cancel = (e: KeyboardEvent) => {
      if (e.key === "Escape") { pending.current = null; setPulse(null); }
    };
    window.addEventListener("keydown", cancel);
    return () => {clearTimeout(fallback);window.removeEventListener("keydown", cancel)};
  }, [pulse]);
  const layer = pulse && (
    <div key={pulse.id} className="page-pulse" data-reverse={pulse.reverse}
         style={{ "--wave-y": pulse.y + "%" } as CSSProperties } data-waiting={pulse.waiting} aria-hidden="true"
         onAnimationEnd={e => {
           if (!pulse.waiting && e.target === e.currentTarget && pulse.id === serial.current) setPulse(null);
         }}>
      <PreviousPage frozen={pulse.frozen} />
      <i />
    </div>
  );
  return { begin, layer };
}
