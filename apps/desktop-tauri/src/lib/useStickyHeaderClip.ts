import { useLayoutEffect, type RefObject } from "react";

/**
 * 吸顶顶栏与主体内容保持同一「外框」边界：当外层聊天滚动导致顶栏 sticky 吸住、主体顶部越到顶栏下沿之上时，
 * 用 clip-path 把主体越界部分在顶栏下沿精确裁掉（不改变布局尺寸、不触发重排），保证代码不会钻到顶栏上方。
 */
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
    let raf = 0;
    const update = () => {
      raf = 0;
      const head = headRef.current, body = bodyRef.current;
      if (!head || !body) return;
      const hr = head.getBoundingClientRect(), br = body.getBoundingClientRect();
      const over = hr.bottom - br.top;
      const next = over > 0.5 ? `inset(${Math.ceil(over)}px 0px 0px 0px)` : "";
      if (body.style.clipPath !== next) body.style.clipPath = next;
    };
    const schedule = () => { if (!raf) raf = requestAnimationFrame(update); };
    const headEl = headRef.current;
    const scroller = headEl?.closest(".chat-scroll") || window;
    scroller.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule, { passive: true });
    update();
    return () => {
      scroller.removeEventListener("scroll", schedule);
      window.removeEventListener("resize", schedule);
      if (raf) cancelAnimationFrame(raf);
      if (bodyRef.current) bodyRef.current.style.clipPath = "";
    };
  }, [headRef, bodyRef, enabled]);
}
