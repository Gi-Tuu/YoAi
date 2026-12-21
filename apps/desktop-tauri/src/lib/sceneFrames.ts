// Only decorative loops use this scheduler. Preserve the next frame while hidden.
export function sceneFrames(element: Element) {
  const root = element.closest(".main-col,.toc");
  let visible = typeof IntersectionObserver === "undefined";
  let stopped = false;
  let frame: number | undefined, next: FrameRequestCallback | undefined;

  function schedule() {
    if (stopped) return;
    if (document.hidden || !visible || root?.hasAttribute("inert")) {
      if (frame !== undefined) cancelAnimationFrame(frame);
      frame = undefined;
      return;
    }
    if (next && frame === undefined) {
      frame = requestAnimationFrame(now => {
        frame = undefined;
        const cb = next;
        next = undefined;
        if (!stopped) cb?.(now);
      });
    }
  }
  const observer = visible ? null : new IntersectionObserver(entries => {
    visible = !!entries[entries.length - 1]?.isIntersecting;
    schedule();
  });
  observer?.observe(element);
  const cover = root ? new MutationObserver(schedule) : null;
  if (root) cover?.observe(root, { attributes: true, attributeFilter: ["inert"] });
  document.addEventListener("visibilitychange", schedule);
  return {
    request(cb: FrameRequestCallback) { next = cb; schedule(); },
    stop() {
      stopped = true;
      next = undefined;
      if (frame !== undefined) cancelAnimationFrame(frame);
      observer?.disconnect();
      cover?.disconnect();
      document.removeEventListener("visibilitychange", schedule);
    },
  };
}

// Lower the grain count only after sustained slow draws. Ignore resume gaps.
export function inkBudget() {
  let slow = 0, fast = 0, low = false;
  return (elapsed: number) => {
    if (elapsed > 160 || elapsed <= 0) return low;
    slow = elapsed > 48 ? Math.min(8, slow + 1) : Math.max(0, slow - 1);
    fast = elapsed < 39 ? fast + 1 : 0;
    if (slow >= 8) low = true;
    if (fast >= 90) low = false;
    return low;
  };
}
