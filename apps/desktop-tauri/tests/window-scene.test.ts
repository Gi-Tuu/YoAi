import { birdPose } from "../src/lib/inkPool";
import { expect,it } from "vitest";
import { flight, impactLight } from "../src/lib/windowScene";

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
  expect(flight(1238).hit).toBe(1);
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
  for(let ms=500;ms<1150;ms+=10){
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
  expect(1-flight(1170,true).travel).toBeGreaterThan(1.8*(1-flight(1170).travel));
});

it("暗色背光收缩，停顿结束才闪光",()=>{
  expect(impactLight(1130).halo).toBe(1);
  expect(impactLight(1190).halo).toBeLessThan(.2);
  expect(impactLight(1238).flash).toBe(0);
  expect(impactLight(1260).flash).toBe(1);
  expect(impactLight(1600).flash).toBe(0);
});
