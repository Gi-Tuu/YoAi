import { birdPose, inkProgress, waveBird } from "../src/lib/inkPool";
import { expect,it } from "vitest";
import { createScene, flight, impactLight, nucleus } from "../src/lib/windowScene";

it("球体先大后小，落地最大，回落到按钮大小",()=>{
  expect(flight(0).rise).toBe(0);
  expect(flight(0).scale).toBe(flight(325).scale);
  expect(flight(325).scale).toBeGreaterThan(flight(812).scale);
  expect(flight(1190).scale).toBeGreaterThan(flight(325).scale);
  for(let ms=0;ms<=1960;ms+=5)expect(flight(ms).scale).toBeLessThanOrEqual(flight(1190).scale);
  expect(flight(1800).scale).toBeCloseTo(1,2);
  expect(flight(1190).travel).toBe(1);
  expect(flight(1190).travel-flight(1140).travel).toBeGreaterThan(flight(850).travel-flight(800).travel);
});

it("触地停顿后反弹，振幅逐步收敛",()=>{
  expect(flight(1189).hit).toBe(0);
  expect(flight(1190).hit).toBe(1);
  expect(flight(1235).hit).toBe(1);
  expect(flight(1236).kick).toBe(1);
  expect(flight(1238,true).hit).toBe(1);
  expect(flight(1239,true).kick).toBe(1);
  expect(flight(1310).hit).toBeLessThan(0);
  expect(Math.abs(flight(1800).hit)).toBeLessThan(.01);
});

it("近雁先受惊，远雁在退墨时掠过，最后完全散去",()=>{
  expect(birdPose(0,220).alpha).toBe(1);
  expect(birdPose(4,220).alpha).toBe(0);
  expect(birdPose(10,620).alpha).toBe(1);
  expect(birdPose(0,620).size).toBeGreaterThan(birdPose(10,620).size);
  for(let i=0;i<11;i++){
    expect(birdPose(i,0).alpha).toBe(0);
    expect(birdPose(i,1260).alpha).toBe(0);
  }
});

it("弧顶保持横向速度，整段没有折返或尖角",()=>{
  let prior=0;
  for(let ms=500;ms<1010;ms+=10){
    const a=flight(ms),b=flight(ms+10);
    const dx=b.travel-a.travel;
    expect(dx).toBeGreaterThan(.009);
    expect(Math.abs(dx-prior)).toBeLessThan(ms===500?.02:.001);
    prior=dx;
    expect(a.depth).toBeCloseTo(4*a.travel*(1-a.travel),6);
  }
});

it("暗色仅在最后180ms重排速度，保持弧线与落点",()=>{
  expect(flight(1010,true)).toEqual(flight(1010));
  expect(flight(1190,true)).toEqual(flight(1190));
  for(let ms=1011;ms<=1190;ms++){
    const {travel,depth}=flight(ms,true);
    expect(travel).toBeGreaterThan(flight(ms-1,true).travel);
    expect(depth).toBeCloseTo(4*travel*(1-travel),6);
  }
  const base=820/840;
  expect(flight(1170,true).travel).toBeCloseTo(.951,2);
  expect(1-flight(1170).travel).toBeGreaterThan(1.5*(1-base*base/(.12+.88*base)));
  for(let ms=1011;ms<=1190;ms++)expect(flight(ms).travel).toBeGreaterThan(flight(ms-1).travel);
});

it("暗色背光收缩，停顿结束才闪光",()=>{
  expect(impactLight(1130).halo).toBe(1);
  expect(impactLight(1190).halo).toBeLessThan(.2);
  expect(impactLight(1238).flash).toBe(0);
  expect(impactLight(1260).flash).toBe(1);
  expect(impactLight(1600).flash).toBe(0);
});

it("聚散两端分别全空与完整球体，蓄势后回到飞行尺寸",()=>{
  expect(nucleus(0)).toEqual({radius:0,alpha:0});
  expect(nucleus(.5).radius).toBeGreaterThan(0);
  expect(nucleus(.5).radius).toBeLessThan(1);
  expect(nucleus(.89).radius).toBeGreaterThan(1);
  expect(nucleus(1)).toEqual({radius:1,alpha:1});
  for(let i=100;i>0;i--){
    expect(Math.abs(nucleus(i/100).radius-nucleus((i-1)/100).radius)).toBeLessThan(.025);
  }
});

it.each([false,true])("仅开屏绘制聚合，关闭保留原来的收束 dark=%s",dark=>{
  let links=0,strokes=0,fills=0;
  const ctx=new Proxy({
    clearRect(){links=strokes=fills=0},
    bezierCurveTo(){links++},stroke(){strokes++},fill(){fills++},
    createRadialGradient(){return {addColorStop(){}}},
    createLinearGradient(){return {addColorStop(){}}},
  },{get:(obj,key)=>Reflect.get(obj,key)??(()=>{})});
  const root=document.createElement("div");
  root.innerHTML='<div class="horizon-disc"></div>';
  root.firstElementChild!.getBoundingClientRect=()=>new DOMRect(20,640,180,180);
  const draw=createScene({getContext:()=>ctx} as unknown as HTMLCanvasElement,root,dark);
  let detail=0;
  for(let t=0;t<350;t+=5){
    expect(draw(t,false)).toBe(true);
    detail=Math.max(detail,dark?strokes:links);
  }
  expect(detail).toBeGreaterThan(dark?10:0);
  for(let t=490;t<=720;t+=10){
    expect(draw(t,true)).toBe(true);
    expect(links).toBe(0);
    if(dark)expect(strokes).toBeLessThanOrEqual(1);
  }
});

it("墨浪先冲出，雁群受惊后落在波前后方",()=>{
  expect(inkProgress(0)).toBe(0);
  expect(inkProgress(180)).toBeCloseTo(.70,2);
  expect(inkProgress(600)).toBe(1);
  expect(inkProgress(80)).toBeGreaterThan(.35);
  for(let i=0;i<11;i++){
    expect(birdPose(i,80).alpha).toBe(0);
    expect(waveBird(i,80,1600,1280,810).alpha).toBe(0);
    for(let t=100;t<600;t+=20){
      const b=waveBird(i,t,1600,1280,810);
      if(b.alpha>0)expect(Math.hypot(b.x,b.y)).toBeLessThan(1600*inkProgress(t));
    }
  }
  expect(waveBird(7,340,1600,1280,810).alpha).toBe(1);
  expect(birdPose(10,620).alpha).toBe(1);
});
