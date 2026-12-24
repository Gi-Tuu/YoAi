import { edgeShapes, controlShapes, outlinePoints, drawControls } from "../src/lib/settingsControls";
import { sparkAt, textBlend, settingsDuration } from "../src/lib/settingsParticles";
import { afterEach, expect, it, vi } from "vitest";
import { settingsMotion } from "../src/hooks/useSettingsOverlay";

afterEach(()=>{vi.unstubAllGlobals();vi.restoreAllMocks()});

function setup(shell?:HTMLElement){
  let next:FrameRequestCallback | undefined;
  vi.stubGlobal("requestAnimationFrame",(cb:FrameRequestCallback)=>{next=cb;return 1});
  vi.stubGlobal("cancelAnimationFrame",()=>{next=undefined});
  vi.spyOn(performance,"now").mockReturnValue(0);
  const layer=document.createElement("div");
  layer.textContent="设置";
  shell?.append(layer);
  const anim={currentTime:0,pause:vi.fn(),cancel:vi.fn()};
  layer.animate=vi.fn(()=>anim) as unknown as HTMLElement["animate"];
  const turn=settingsMotion(layer);
  return {turn,anim,step:(now:number)=>{const cb=next;next=undefined;cb?.(now)}};
}

it("starts immediately and keeps a long cold frame from skipping the reveal",()=>{
  const {turn,anim,step}=setup();
  turn.enter();
  expect(anim.currentTime).toBeGreaterThan(0);
  const start=anim.currentTime;
  step(900);
  expect(anim.currentTime-start).toBeLessThanOrEqual(32);
  expect(anim.cancel).not.toHaveBeenCalled();
  for(let t=916;t<2200;t+=16)step(t);
  expect(anim.cancel).toHaveBeenCalledOnce();
  const close=vi.fn();
  turn.exit(close);
  for(let t=0;t<1300;t+=16)step(t);
  expect(close).toHaveBeenCalledOnce();
  turn.dispose();
});

it("reverses at the displayed position and discards obsolete close callbacks",()=>{
  const {turn,anim,step}=setup();
  const close=vi.fn();
  turn.enter();
  step(30);step(60);
  const old=anim.currentTime;
  turn.exit(close);
  expect(anim.currentTime).toBe(old);
  step(76);
  expect(anim.currentTime).toBeLessThan(old);
  turn.enter();
  for(let t=92;t<1400;t+=16)step(t);
  expect(close).not.toHaveBeenCalled();
  turn.exit(close);
  turn.dispose();step(600);
  expect(close).not.toHaveBeenCalled();
});

it("keeps the dock outside the particle layer and clears particles on interruption",()=>{
  const shell=document.createElement("div");
  shell.className="app-shell";
  shell.innerHTML='<nav class="toc">对话</nav><div id="rail-dock"></div><main class="main-col"></main>';
  document.body.append(shell);
  const home=shell.querySelector<HTMLElement>(".toc")!;
  const dock=shell.querySelector<HTMLElement>("#rail-dock")!;
  vi.spyOn(dock,"getBoundingClientRect").mockReturnValue(new DOMRect(0,600,212,168));
  const fill=vi.fn(),arc=vi.fn();
  const data=new Uint8ClampedArray([0,0,0,255,0,0,0,255]);
  const ctx=new Proxy({},{get:(_,k)=>k==="arc"?arc:k==="fillRect"?fill:k==="getImageData"?()=>({data}):()=>{}});
  vi.spyOn(document,"createRange").mockReturnValue({
    selectNodeContents:vi.fn(),getClientRects:()=>[new DOMRect(20,10,40,22)]
  } as unknown as Range);
  vi.spyOn(HTMLCanvasElement.prototype,"getContext").mockReturnValue(ctx as CanvasRenderingContext2D);
  try{
    const {turn,step}=setup(shell);
    turn.enter();step(30);
    expect(fill).toHaveBeenCalledTimes(1);
    expect(fill).toHaveBeenCalledWith(212,0,innerWidth-212,innerHeight);
    expect(Number(home.style.opacity)).toBeGreaterThan(0);
    expect(dock.style.opacity).toBe("");
    expect(arc).toHaveBeenCalledTimes(2);
    expect(shell.querySelector("#rail-dock canvas")).toBeNull();
    expect(shell.querySelector("canvas")).toBeTruthy();
    step(60);step(90);step(120);step(150);step(180);
    expect(home.style.opacity).toBe("0");
    turn.exit(vi.fn());step(195);turn.dispose();
    expect(home.style.opacity).toBe("");
    expect(shell.querySelector("canvas,.particle-page")).toBeNull();
  }finally{shell.remove()}
});

it("moves each spark between its two sampled positions on an independent arc",()=>{
  const from={x:120,y:230},to={x:840,y:680};
  for(const seed of [.1,.5,.97]){
    expect(sparkAt(from,to,0,seed)).toEqual(from);
    for(const edge of [0,1]){
      const at=(ms:number)=>sparkAt(from,to,Math.abs(edge-ms/settingsDuration),seed);
      const gap=(a:number,b:number)=>Math.hypot(at(a).x-at(b).x,at(a).y-at(b).y);
      expect(gap(64,88)).toBeGreaterThan(.05);
      expect(gap(88,112)).toBeGreaterThan(.05);
      expect(gap(0,16)).toBeLessThan(.5);
    }
    expect(sparkAt(from,to,1,seed).x).toBeCloseTo(to.x);
    expect(sparkAt(from,to,1,seed).y).toBeCloseTo(to.y);
  }
  expect(sparkAt(from,to,.5,.1)).not.toEqual(sparkAt(from,to,.5,.5));
});

it("gives both directions the same time and holds the last text handoff",()=>{
  const {turn,anim,step}=setup();
  turn.enter();
  for(let t=16;t<=1024;t+=16)step(t);
  expect(anim.cancel).not.toHaveBeenCalled();
  for(let t=1040;t<=1184;t+=16)step(t);
  const close=vi.fn();
  turn.exit(close);
  for(let t=16;t<=1024;t+=16)step(t);
  expect(anim.currentTime).toBe(160);
  expect(close).not.toHaveBeenCalled();
  for(let t=1040;t<=1184;t+=16)step(t);
  expect(close).toHaveBeenCalledOnce();
  turn.dispose();
});

it("keeps text handoffs short while particles travel for a full second",()=>{
  expect(textBlend(44/settingsDuration)).toBeCloseTo(.5);
  expect(textBlend(88/settingsDuration)).toBe(1);
  expect(textBlend(1-44/settingsDuration)).toBeCloseTo(.5);
  expect(settingsDuration-176).toBe(1008);
});

it("samples switch tracks, knobs and cards independently of text and fades their fills",()=>{
  const root=document.createElement("div");
  root.innerHTML='<button class="settings-switch"><span></span></button><div class="composer"></div>';
  document.body.append(root);
  try{
    root.querySelectorAll<HTMLElement>("*").forEach((el,i)=>{
      el.style.cssText="background: red; border-radius: 12px; visibility:visible";
      vi.spyOn(el,"getBoundingClientRect").mockReturnValue(new DOMRect(12,20+i*60,i===2?400:42,24));
    });
    const shapes=controlShapes([root]);
    expect(shapes).toHaveLength(3);
    const points=outlinePoints(shapes,180);
    expect(points).toHaveLength(180);
    for(const y of [20,80,140])expect(points.some(p=>p.y===y)).toBe(true);
    const c={globalAlpha:0,lineWidth:1,strokeStyle:"",fillStyle:"",save(){},restore(){},beginPath(){},roundRect(){},fill(){},stroke(){}};
    drawControls(c,shapes,150,1);
    expect(c.globalAlpha).toBeGreaterThan(0);
    expect(c.globalAlpha).toBeLessThan(1);
  }finally{root.remove()}
});

it("uses the painted marks rather than the full grip and ruler hit areas",()=>{
  const root=document.createElement("div");
  root.innerHTML='<button class="edge-grip"></button><div class="atlas-ruler"><button></button><button></button></div>';
  const boxes=[[900,100,22,500],[850,30,26,80],[850,40,26,14],[850,120,26,14]];
  root.querySelectorAll("*").forEach((el,i)=>vi.spyOn(el,"getBoundingClientRect").mockReturnValue(new DOMRect(...boxes[i]!)));
  vi.stubGlobal("getComputedStyle",(el:Element)=>el.matches(".edge-grip")?
    {width:"4px",height:"38px",borderRadius:"9px",opacity:"1"}:{width:"8px",height:"2px",opacity:".27"});
  const marks=edgeShapes(root);
  expect(marks).toHaveLength(2);
  expect(marks[0]).toMatchObject({x:909,y:331,w:4,h:38});
  expect(marks[1]).toMatchObject({x:859,y:46,w:8,h:2,opacity:.27});
});
