import { expect, it, vi, afterEach } from "vitest";
import { sceneFrames, inkBudget } from "../src/lib/sceneFrames";
import { matchHistory } from "../src/lib/historyMatch";

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

it("suspends under settings, offscreen and when hidden without doubling callbacks", async () => {
  let observe!: (rows: {isIntersecting:boolean}[]) => void;
  vi.stubGlobal("IntersectionObserver", class {
    constructor(cb: typeof observe) { observe = cb; }
    observe() {}
    disconnect() {}
  });
  const pending = new Map<number, FrameRequestCallback>();
  let id = 0;
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => { pending.set(++id, cb); return id; });
  vi.stubGlobal("cancelAnimationFrame", (i: number) => pending.delete(i));
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  const root = document.createElement("main");
  root.className = "main-col";
  const frames = sceneFrames(root.appendChild(document.createElement("canvas")));
  try {
    const cb = vi.fn();
    frames.request(cb);
    expect(pending.size).toBe(0);
    observe([{isIntersecting:true}]);
    expect(pending.size).toBe(1);
    root.setAttribute("inert", "");
    await Promise.resolve();
    expect(pending.size).toBe(0);
    root.removeAttribute("inert");
    await Promise.resolve();
    expect(pending.size).toBe(1);
    hidden.mockReturnValue(true);
    document.dispatchEvent(new Event("visibilitychange"));
    expect(pending.size).toBe(0);
    observe([{isIntersecting:false}]);
    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event("visibilitychange"));
    expect(pending.size).toBe(0);
    observe([{isIntersecting:true}]);
    observe([{isIntersecting:true}]);
    expect(pending.size).toBe(1);
    const tick = pending.get(id)!;
    pending.clear();
    tick(100);
    expect(cb).toHaveBeenCalledOnce();
    frames.request(cb);
  } finally { frames.stop(); }
  expect(pending.size).toBe(0);
});

it("reduces grain density only for sustained load and recovers", () => {
  const low = inkBudget();
  expect(low(5000)).toBe(false);
  for(let i=0;i<7;i++) expect(low(55)).toBe(false);
  expect(low(55)).toBe(true);
  for(let i=0;i<89;i++) expect(low(33)).toBe(true);
  expect(low(33)).toBe(false);
});

it("keeps repeated questions aligned by timestamp and falls back to last match", () => {
  const log = ["2026-01-01","2026-01-10"].map(at => ({at, input:" 继续 ", text:at, session_id:"s", run_id:at}));
  const u = {role:"user",text:"继续"}, a = {role:"assistant",text:"好"};
  expect(matchHistory([a,u,{...a,at:"2026-01-02"},u,a,{...u,text:"其他"},a],log))
    .toEqual([undefined,undefined,log[0],undefined,log[1],undefined,undefined]);
});
