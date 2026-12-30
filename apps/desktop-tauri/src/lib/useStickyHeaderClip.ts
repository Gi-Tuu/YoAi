import { useLayoutEffect, type RefObject } from "react";

/**
 * 吸顶顶栏与主体内容保持同一「外框」边界：当外层聊天滚动导致顶栏 sticky 吸住、主体顶部越到顶栏下沿之上时，
 * 用 clip-path 把主体越界部分在顶栏下沿精确裁掉（不改变布局尺寸、不触发重排），保证代码不会钻到顶栏上方。
 *
 * 性能实现：
 * 1. 订阅按滚动容器分组——A 容器滚动只调度 A 组的代码块，不再跨容器触发全局测量；
 * 2. 每个代码块用 IntersectionObserver（含 600px 预取边距）标记是否在视口附近，远离视口的块跳过 getBoundingClientRect，
 *    因其原本就不可能碰到吸顶顶栏、clipPath 本来就是空，裁切结果逐像素不变。
 */
type Member = { near: boolean; update: () => void };
type SharedGroup = {
  count: number;
  members: Set<Member>;
  run: () => void;
  dispose: () => void;
};

const groups = new Map<EventTarget, SharedGroup>();
const pendingGroups = new Set<SharedGroup>();
let globalRaf = 0;

function runGlobalFrame() {
  globalRaf = 0;
  const batch = Array.from(pendingGroups);
  pendingGroups.clear();
  for (const group of batch) group.run();
}

function scheduleGroup(group: SharedGroup) {
  pendingGroups.add(group);
  if (!globalRaf) globalRaf = requestAnimationFrame(runGlobalFrame);
}

function acquireGroup(scroller: EventTarget): SharedGroup {
  let group = groups.get(scroller);
  if (group) return group;

  const onTrigger = () => scheduleGroup(group!);
  const useWindowResize = scroller !== window;
  scroller.addEventListener("scroll", onTrigger, { passive: true });
  if (useWindowResize) window.addEventListener("resize", onTrigger, { passive: true });
  group = {
    count: 0,
    members: new Set(),
    run: () => {
      for (const m of group!.members) {
        if (m.near) m.update();
      }
    },
    dispose: () => {
      scroller.removeEventListener("scroll", onTrigger);
      if (useWindowResize) window.removeEventListener("resize", onTrigger);
      pendingGroups.delete(group!);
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
    if (groups.size === 0 && globalRaf) {
      cancelAnimationFrame(globalRaf);
      globalRaf = 0;
      pendingGroups.clear();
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
    const member: Member = { near: true, update };
    const headEl = headRef.current;
    const scroller: EventTarget = headEl?.closest(".chat-scroll") || window;
    const group = acquireGroup(scroller);
    group.members.add(member);
    group.count += 1;
    update();

    const bodyEl = bodyRef.current;
    const observer = typeof IntersectionObserver !== "undefined" && bodyEl
      ? new IntersectionObserver(([entry]) => {
          member.near = !!entry?.isIntersecting;
          if (member.near) update();
        }, { rootMargin: "600px 0px 600px 0px" })
      : null;
    if (bodyEl) observer?.observe(bodyEl);

    return () => {
      observer?.disconnect();
      group.members.delete(member);
      releaseGroup(scroller, group);
      if (bodyRef.current) bodyRef.current.style.clipPath = "";
    };
  }, [headRef, bodyRef, enabled]);
}
