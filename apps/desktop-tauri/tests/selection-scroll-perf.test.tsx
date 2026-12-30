/** 回归：选区胶囊滚动零几何测量跟随、吸顶裁切按容器分组+视口附近测量、orbitRails 样式缓存、ThoughtCore 指针测量合并。 */
import { describe, it, vi, expect, afterEach } from "vitest";
import React from "react";
import { render, act, fireEvent, cleanup } from "@testing-library/react";

const tauriListeners: Array<(m: unknown) => void> = [];
vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => ({})) }));
vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(async (_ev: string, cb: (e: { payload: unknown }) => void) => {
    const fn = (m: unknown) => cb({ payload: m });
    tauriListeners.push(fn);
    return () => {};
  }),
}));

const appRenderStat = { count: 0 };
vi.mock("../src/lib/panels", async (importOriginal) => {
  const mod = await importOriginal<Record<string, unknown>>();
  return {
    ...mod,
    usePanelHost: (h: unknown) => {
      appRenderStat.count += 1;
      return (mod.usePanelHost as (x: unknown) => unknown)(h);
    },
  };
});

import App from "../src/App";
import { useStickyHeaderClip } from "../src/lib/useStickyHeaderClip";
import { installOrbitRails } from "../src/lib/orbitRails";
import { ThoughtCore } from "../src/components/ThoughtCore";

function emit(m: unknown) {
  for (const l of [...tauriListeners]) l(m);
}
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

type IOCallback = IntersectionObserverCallback;
class MockIO {
  static instances: MockIO[] = [];
  cb: IOCallback;
  targets: Element[] = [];
  constructor(cb: IOCallback) {
    this.cb = cb;
    MockIO.instances.push(this);
  }
  observe(el: Element) { this.targets.push(el); }
  unobserve(el: Element) { this.targets = this.targets.filter((t) => t !== el); }
  disconnect() { this.targets = []; }
  trigger(isIntersecting: boolean) {
    const entries = this.targets.map((t) => ({ target: t, isIntersecting }) as unknown as IntersectionObserverEntry);
    this.cb(entries, this as unknown as IntersectionObserver);
  }
}

afterEach(() => {
  cleanup();
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  MockIO.instances = [];
});

describe("选中态与滚动性能机制回归", () => {
  it("聊天容器自身滚动时胶囊按内容锚点纯算术跟随：0 次 Range 矩形读取、0 次额外 App 渲染，出界隐藏回界恢复", async () => {
    const origRangeRect = Range.prototype.getBoundingClientRect;
    let rangeRectCalls = 0;
    Range.prototype.getBoundingClientRect = () => {
      rangeRectCalls += 1;
      return new DOMRect(100, 200, 160, 30); // bottom=230, centerX=180（固定内容位置，不随滚动变化模拟值）
    };
    try {
      render(<App />);
      await act(async () => {
        emit({
          v: 1, type: "snapshot",
          sessions: [{ id: "s1", name: "测试会话" }], current_id: "s1",
          history: [{ role: "assistant", text: "这是一段用来测试纯算术滚动跟随的回复内容", idx: 1, at: "2026-12-30T10:00:00Z" }],
          model: "test-model", facts: {}, goals: [], write_stats: {}, tools: [], thinking_log: [],
        });
        await sleep(50);
      });

      const scroller = document.querySelector<HTMLElement>(".chat-scroll")!;
      scroller.getBoundingClientRect = () => new DOMRect(0, 100, 800, 500); // top=100, bottom=600
      Object.defineProperty(scroller, "scrollTop", { value: 0, writable: true, configurable: true });

      const p = document.querySelector(".chat-scroll p") || scroller;
      const range = document.createRange();
      range.selectNodeContents(p);
      const sel = window.getSelection()!;
      sel.removeAllRanges(); sel.addRange(range);

      await act(async () => {
        fireEvent.mouseUp(document);
        await sleep(40);
      });
      const tip = document.querySelector<HTMLButtonElement>(".sidechat-selection-tip")!;
      expect(tip).toBeTruthy();
      expect(tip.style.top).toBe("238px"); // 230 + 8

      // 稳态滚动基线重渲染次数
      await act(async () => { scroller.dispatchEvent(new Event("scroll")); await sleep(30); });
      appRenderStat.count = 0;
      const baseRangeCalls = rangeRectCalls;

      // 真实容器滚动：只改变 scrollTop，Range 矩形在真实浏览器中随之上移，无需再测
      await act(async () => {
        scroller.scrollTop = 50;
        scroller.dispatchEvent(new Event("scroll"));
        await sleep(40);
      });
      expect(rangeRectCalls - baseRangeCalls).toBe(0); // 零 Range 矩形读取
      expect(tip.style.top).toBe("188px"); // 238 - 50
      expect(tip.style.left).toBe("180px");
      expect(tip.style.display).not.toBe("none");
      expect(appRenderStat.count).toBe(0);

      // 继续上滚使选区完全滚出容器顶部（可视顶 100）：自动隐藏
      await act(async () => {
        scroller.scrollTop = 150; // curBottom = 230 - 150 = 80 < 100
        scroller.dispatchEvent(new Event("scroll"));
        await sleep(40);
      });
      expect(tip.style.display).toBe("none");
      expect(rangeRectCalls - baseRangeCalls).toBe(0);

      // 滚回可视区：自动恢复显示
      await act(async () => {
        scroller.scrollTop = 20; // curBottom = 230 - 20 = 210 → y=218
        scroller.dispatchEvent(new Event("scroll"));
        await sleep(40);
      });
      expect(tip.style.display).toBe("");
      expect(tip.style.top).toBe("218px");
      expect(rangeRectCalls - baseRangeCalls).toBe(0);
      expect(appRenderStat.count).toBe(0);
    } finally {
      Range.prototype.getBoundingClientRect = origRangeRect;
    }
  }, 20000);

  it("useStickyHeaderClip 按滚动容器隔离并跳过离屏代码块，裁切公式逐像素一致", () => {
    vi.stubGlobal("IntersectionObserver", MockIO);
    function Block({ tag }: { tag: string }) {
      const headRef = React.useRef<HTMLDivElement>(null);
      const bodyRef = React.useRef<HTMLPreElement>(null);
      useStickyHeaderClip(headRef, bodyRef, true);
      return (
        <div data-b={tag}>
          <div ref={headRef} className="code-head" />
          <pre ref={bodyRef} className="code-body">code</pre>
        </div>
      );
    }
    function makeRect(el: Element, rect: DOMRect, counter: { n: number }) {
      (el as HTMLElement).getBoundingClientRect = () => { counter.n += 1; return rect; };
    }
    const sA = document.createElement("div");
    sA.className = "chat-scroll";
    const sB = document.createElement("div");
    sB.className = "chat-scroll";
    document.body.append(sA, sB);

    const viewA = render(<Block tag="a" />, { container: sA });
    const viewB = render(<Block tag="b" />, { container: sB });
    const headA = sA.querySelector(".code-head")!, bodyA = sA.querySelector(".code-body")!;
    const headB = sB.querySelector(".code-head")!, bodyB = sB.querySelector(".code-body")!;
    const cntHeadA = { n: 0 }, cntBodyA = { n: 0 }, cntHeadB = { n: 0 }, cntBodyB = { n: 0 };
    makeRect(headA, new DOMRect(0, 76, 300, 24), cntHeadA); // head.bottom=100
    makeRect(bodyA, new DOMRect(0, 90.2, 300, 310), cntBodyA); // body.top=90.2 → over=9.8
    makeRect(headB, new DOMRect(0, 76, 300, 24), cntHeadB);
    makeRect(bodyB, new DOMRect(0, 200, 300, 310), cntBodyB); // body.top=200 → over<0.5 无裁切

    // 同步 IO 把 A 标为视口附近（触发一次精确 update）
    MockIO.instances.forEach((io) => { if (io.targets.some((t) => t === bodyA)) io.trigger(true); });
    expect((bodyA as HTMLElement).style.clipPath.replace(/\s+/g, " ")).toBe("inset(10px 0px 0px 0px)");
    expect((bodyB as HTMLElement).style.clipPath).toBe("");

    // 滚动 B：A 完全不测矩形
    cntHeadA.n = 0; cntBodyA.n = 0;
    sB.dispatchEvent(new Event("scroll"));
    expect(cntHeadA.n).toBe(0);
    expect(cntBodyA.n).toBe(0);

    // 把 A 标记为远离视口（IO isIntersecting=false）：滚动 A 也不测 A 的矩形
    MockIO.instances.forEach((io) => { if (io.targets.some((t) => t === bodyA)) io.trigger(false); });
    cntHeadA.n = 0; cntBodyA.n = 0;
    sA.dispatchEvent(new Event("scroll"));
    return new Promise<void>((resolve) => {
      setTimeout(() => {
        expect(cntHeadA.n).toBe(0);
        expect(cntBodyA.n).toBe(0);

        // 滚回视口附近：立即恢复精确测量与裁切
        MockIO.instances.forEach((io) => { if (io.targets.some((t) => t === bodyA)) io.trigger(true); });
        expect(cntBodyA.n).toBeGreaterThan(0);
        expect((bodyA as HTMLElement).style.clipPath.replace(/\s+/g, " ")).toBe("inset(10px 0px 0px 0px)");

        viewA.unmount();
        expect((sA.querySelector(".code-body") as HTMLElement | null) === null).toBe(true);
        viewB.unmount();
        resolve();
      }, 40);
    });
  });

  it("orbitRails 滚动帧命中样式缓存：getComputedStyle 零重复读取，style 属性变化后再失效重读", async () => {
    (globalThis as unknown as Record<string, unknown>).ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
    (document as unknown as Record<string, unknown>).elementsFromPoint = () => [document.body];
    const sc = document.createElement("div");
    sc.className = "nested-scroll";
    sc.style.overflowY = "auto";
    sc.setAttribute("aria-label", "测试面板");
    document.body.appendChild(sc);

    const csSpy = vi.spyOn(window, "getComputedStyle");
    const dispose = installOrbitRails();
    try {
      await sleep(50);
      Object.defineProperty(sc, "clientHeight", { value: 200, configurable: true });
      Object.defineProperty(sc, "scrollHeight", { value: 600, configurable: true });
      Object.defineProperty(sc, "clientWidth", { value: 300, configurable: true });
      Object.defineProperty(sc, "scrollWidth", { value: 300, configurable: true });
      sc.getBoundingClientRect = () => new DOMRect(100, 100, 300, 200);
      sc.dispatchEvent(new Event("scroll"));
      await sleep(40); // 预热一次让 metas 缓存完成首次填充
      csSpy.mockClear();

      for (let i = 0; i < 5; i++) {
        sc.dispatchEvent(new Event("scroll"));
        await sleep(30);
      }
      const callsForSc = csSpy.mock.calls.filter(([arg]) => arg === sc).length;
      expect(callsForSc).toBe(0);

      // style 属性变更后缓存失效，下一帧重新读取计算样式
      sc.style.color = "rgb(1, 2, 3)";
      await sleep(50);
      const afterMutCalls = csSpy.mock.calls.filter(([arg]) => arg === sc).length;
      expect(afterMutCalls).toBeGreaterThanOrEqual(1);
    } finally {
      dispose();
    }
  });

  it("ThoughtCore 高频 pointermove 不再同步读布局，矩形读取合并进绘制帧", async () => {
    vi.stubGlobal("IntersectionObserver", MockIO);
    const canvasStub = {
      setTransform() {}, clearRect() {}, fillRect() {}, save() {}, restore() {},
      translate() {}, rotate() {}, beginPath() {}, ellipse() {}, stroke() {}, arc() {}, fill() {},
      putImageData() {},
      createRadialGradient() { return { addColorStop() {} }; },
      createImageData() { return { data: new Uint8ClampedArray(64 * 64 * 4) }; },
    };
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(canvasStub as unknown as CanvasRenderingContext2D);
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { value: 32, configurable: true });

    render(<ThoughtCore label="思考中" motion={true} />);
    const canvas = document.querySelector("canvas")!;
    let rectReads = 0;
    canvas.getBoundingClientRect = () => { rectReads += 1; return new DOMRect(100, 100, 32, 32); };

    await act(async () => { await sleep(40); });
    // 清空 IO resume 排队的初始绘制
    MockIO.instances.forEach((io) => io.trigger(true));
    await act(async () => { await sleep(60); });
    rectReads = 0;

    // 同步连续派发 20 次 pointermove：不能立刻触发任何布局读取
    for (let i = 0; i < 20; i++) {
      window.dispatchEvent(new MouseEvent("pointermove", { bubbles: true, clientX: 120 + i, clientY: 120 + i }));
    }
    expect(rectReads).toBe(0);

    // 等待若干绘制帧：20 次移动合并成极少量 rect 读取（远小于 20）
    await act(async () => { await sleep(120); });
    expect(rectReads).toBeGreaterThanOrEqual(1);
    expect(rectReads).toBeLessThan(10);
  });
});
