import React from "react";
import { render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const coreCounter = vi.hoisted(() => ({ renders: 0 }));
vi.mock("../src/components/ThoughtCore", () => ({
  ThoughtCore: (props: { label?: string }) => { coreCounter.renders += 1; return <span className="tc">{props.label}</span>; },
}));

import { ProcessPanel } from "../src/components/ProcessPanel";
import { useStickyHeaderClip } from "../src/lib/useStickyHeaderClip";
import type { ProcEvent } from "../src/hooks/useTaskStream";

function ClipBlock({ idx }: { idx: number }) {
  const headRef = React.useRef<HTMLDivElement>(null);
  const bodyRef = React.useRef<HTMLPreElement>(null);
  useStickyHeaderClip(headRef, bodyRef, true);
  return (
    <div data-block={idx}>
      <div ref={headRef} className="code-head" />
      <pre ref={bodyRef} className="code-body" />
    </div>
  );
}

describe("前端滚动批处理与面板 memo", () => {
  beforeEach(() => { coreCounter.renders = 0; });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    document.body.innerHTML = "";
  });

  it("ProcessPanel 在父组件重渲染但入参不变时不重渲染内部子树", () => {
    const events: ProcEvent[] = [
      { seq: 1, name: "tool_call", data: { tool: "file_read", arguments: { path: "a.ts" } }, at: Date.now() },
      { seq: 2, name: "tool_result", data: { tool: "file_read", result: "ok" }, at: Date.now() + 10 },
    ];
    const Wrapper = ({ tick }: { tick: number }) => (
      <div data-tick={tick}><ProcessPanel events={events} thinking="思考内容" live motion={false} /></div>
    );
    const view = render(<Wrapper tick={0} />);
    const base = coreCounter.renders;
    expect(base).toBeGreaterThan(0);
    view.rerender(<Wrapper tick={1} />);
    view.rerender(<Wrapper tick={2} />);
    view.rerender(<Wrapper tick={3} />);
    const delta = coreCounter.renders - base;
    console.log("PERF_METRIC process_panel_parent_extra_core_renders=" + delta);
    expect(delta).toBe(0);
  });

  it("多个吸顶代码块共享同一个滚动监听与 rAF 批处理，clip 值公式不变", () => {
    const scroller = document.createElement("div");
    scroller.className = "chat-scroll";
    document.body.appendChild(scroller);

    const origAdd = scroller.addEventListener.bind(scroller);
    let scrollListeners = 0;
    vi.spyOn(scroller, "addEventListener").mockImplementation(((type: string, ...rest: unknown[]) => {
      if (type === "scroll") scrollListeners += 1;
      return (origAdd as (...args: unknown[]) => void)(type, ...rest);
    }) as never);

    const rafCallbacks: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => { rafCallbacks.push(cb); return rafCallbacks.length; });
    vi.stubGlobal("cancelAnimationFrame", () => {});

    const view = render(<div>{[0, 1, 2, 3, 4].map(i => <ClipBlock key={i} idx={i} />)}</div>, { container: scroller });
    const listenersAt5 = scrollListeners;

    // 模拟吸顶后顶栏 bottom=100、代码主体 top=90.2 → over=9.8 → ceil 10px
    scroller.querySelectorAll<HTMLElement>(".code-head").forEach(el => {
      el.getBoundingClientRect = () => ({ top: 76, bottom: 100, height: 24 } as DOMRect);
    });
    scroller.querySelectorAll<HTMLElement>(".code-body").forEach(el => {
      el.getBoundingClientRect = () => ({ top: 90.2, bottom: 400, height: 310 } as DOMRect);
    });

    view.rerender(<div>{Array.from({ length: 10 }, (_, i) => <ClipBlock key={i} idx={i} />)}</div>);
    scroller.querySelectorAll<HTMLElement>(".code-head").forEach(el => {
      el.getBoundingClientRect = () => ({ top: 76, bottom: 100, height: 24 } as DOMRect);
    });
    scroller.querySelectorAll<HTMLElement>(".code-body").forEach(el => {
      el.getBoundingClientRect = () => ({ top: 90.2, bottom: 400, height: 310 } as DOMRect);
    });
    rafCallbacks.length = 0;
    scroller.dispatchEvent(new Event("scroll"));
    const queuedAfterScroll = rafCallbacks.length;
    const extraListenersForMoreBlocks = scrollListeners - listenersAt5;
    console.log("PERF_METRIC sticky_clip_extra_listeners_and_rAF=" + JSON.stringify({ extraListenersForMoreBlocks, queuedAfterScroll }));
    expect(extraListenersForMoreBlocks).toBe(0);
    expect(queuedAfterScroll).toBe(1);
    while (rafCallbacks.length) {
      const batch = rafCallbacks.splice(0, rafCallbacks.length);
      batch.forEach(cb => cb(16));
    }
    for (const el of scroller.querySelectorAll<HTMLElement>(".code-body")) {
      expect(el.style.clipPath.replace(/\s+/g, " ")).toBe("inset(10px 0px 0px 0px)");
    }
    view.unmount();
  });
});
