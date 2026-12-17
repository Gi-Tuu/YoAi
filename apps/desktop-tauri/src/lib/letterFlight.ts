// Record the editor before it clears. Keep the actual message a single selectable text node.
function positions(root: HTMLElement, limit: number) {
  const range = document.createRange();
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const result: { char: string; rect: DOMRect }[] = [];
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node.parentElement?.closest(".inline-attachment")) continue;
    let offset = 0;
    for (const char of node.textContent ?? "") {
      range.setStart(node, offset);
      offset += char.length;
      if (!char.trim()) continue;
      range.setEnd(node, offset);
      result.push({ char, rect: range.getBoundingClientRect() });
      if (result.length >= limit) return result;
    }
  }
  return result;
}

export function prepareFlight() {
  const editor = document.querySelector<HTMLElement>(".composer-editor");
  if (!editor || !editor.animate || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
  const source = positions(editor, 160);
  const origin = editor.getBoundingClientRect();
  return (target: HTMLElement) => {
    if (!target.isConnected || !source.length) return;
    const destination = positions(target, source.length);
    const lift = parseFloat(getComputedStyle(target).translate.split(" ")[1] ?? "0") || 0;
    const layer = document.createElement("div");
    layer.setAttribute("aria-hidden", "true");
    layer.className = "letter-flight";
    layer.style.font = getComputedStyle(target).font;
    document.body.append(layer);
    const flights: Animation[] = [];
    destination.forEach(({ char, rect }, i) => {
      const from = source[i]!.rect;
      if (!rect.width || rect.bottom < 0 || rect.top > innerHeight) return;
      const glyph = document.createElement("span");
      glyph.textContent = char;
      glyph.style.left = rect.left + "px";
      glyph.style.top = (rect.top - lift) + "px";
      glyph.style.lineHeight = rect.height + "px";
      layer.append(glyph);
      const dx = from.left - rect.left;
      const dy = Math.max(origin.top, from.top) - rect.top + lift;
      flights.push(glyph.animate([
        { transform: `translate(${dx}px,${dy}px)`, opacity: .65 },
        { transform: `translate(${dx * .45}px,${dy * .42 - 12}px)`, opacity: 1 },
        { transform: "translate(0,0)" },
      ], { duration: 355, delay: i * Math.min(32, 540 / source.length), easing: "ease-out", fill: "both" }));
    });
    target.classList.add("in-flight");
    const scroll = target.closest(".chat-scroll");
    const landing = scroll?.scrollTop ?? 0;
    // 发送本身会触发滚底；只有实际位置变化时才修正飞行层。
    const follow = () => {
      if (!target.isConnected) return finish();
      layer.style.transform = `translateY(${landing - (scroll?.scrollTop ?? 0)}px)`;
    };
    const finish = () => {
      layer.remove();
      target.classList.remove("in-flight");
      scroll?.removeEventListener("scroll", follow);
      window.removeEventListener("resize", finish);
    };
    scroll?.addEventListener("scroll", follow);
    window.addEventListener("resize", finish);
    void Promise.allSettled(flights.map(f => f.finished)).then(finish);
  };
}
