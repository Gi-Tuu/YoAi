import { useLayoutEffect, type RefObject } from "react";

/**
 * 吸顶顶栏与主体内容保持同一「外框」边界：当外层聊天滚动导致顶栏 sticky 吸住、主体顶部越到顶栏下沿之上时，
 * 用 clip-path 把主体越界部分在顶栏下沿精确裁掉（不改变布局尺寸、不触发重排），保证代码不会钻到顶栏上方。
 *
 * 性能实现：同一滚动容器上的多个代码块/diff 卡片共享一个 scroll 监听和一个 rAF 批处理，
 * 滚动一帧只调度一次回调队列，避免每块各挂监听、各发一次 rAF。
 */
type SharedGroup = {
  count: number;
  flush: () => void;
  dispose: () => void;
};

const groups = new Map<EventTarget, SharedGroup>();
const subscribers = new Set<() => void>();
let globalRaf = 0;

function runGlobalFrame() {
  globalRaf = 0;
  for (const fn of Array.from(subscribers)) fn();
}

function scheduleAll() {
  if (!globalRaf && subscribers.size) globalRaf = requestAnimationFrame(runGlobalFrame);
}

function acquireGroup(scroller: EventTarget): SharedGroup {
  let group = groups.get(scroller);
  if (group) return group;

  const onTrigger = () => scheduleAll();
  const useWindowResize = scroller !== window;
  scroller.addEventListener("scroll", onTrigger, { passive: true });
  if (useWindowResize) window.addEventListener("resize", onTrigger, { passive: true });
  group = {
    count: 0,
    flush: scheduleAll,
    dispose: () => {
      scroller.removeEventListener("scroll", onTrigger);
      if (useWindowResize) window.removeEventListener("resize", onTrigger);
    },
  };
  groups.set(scroller, group);
  return group;
}

function releaseGroup(scroller: EventTarget, group: SharedGroup) {
  group.count -= 1;
  if (group.count <= 0) {
    group.dispose();
    groups.delete(scroller);
    if (!subscribers.size && globalRaf) {
      cancelAnimationFrame(globalRaf);
      globalRaf = 0;
    }
  }
}

export function useStickyHeaderClip(
  headRef: RefObject<HTMLElement | null>,
  bodyRef: RefObject<HTMLElement | null>,
  enabled: boolean,
) {
  useLayoutEffect(() => {
    if (!enabled) {
      if (bodyRef.current) bodyRef.current.style.clipPath = "";
      return;
    }
    const update = () => {
      const head = headRef.current, body = bodyRef.current;
      if (!head || !body || !body.isConnected) return;
      const hr = head.getBoundingClientRect(), br = body.getBoundingClientRect();
      const over = hr.bottom - br.top;
      const next = over > 0.5 ? `inset(${Math.ceil(over)}px 0px 0px 0px)` : "";
      if (body.style.clipPath !== next) body.style.clipPath = next;
    };
    subscribers.add(update);
    const headEl = headRef.current;
    const scroller: EventTarget = headEl?.closest(".chat-scroll") || window;
    const group = acquireGroup(scroller);
    group.count += 1;
    update();
    return () => {
      subscribers.delete(update);
      releaseGroup(scroller, group);
      if (bodyRef.current) bodyRef.current.style.clipPath = "";
    };
  }, [headRef, bodyRef, enabled]);
}
