import { expect, it } from "vitest";
import { leafPose, releaseAt, runoff } from "../src/lib/inkRain";

it("叶片先完整翻转，叶尖先于叶柄溶开",()=>{
  expect(leafPose(0,1)).toEqual({x:0,y:0,angle:0,roll:1});
  expect(leafPose(.34,1).roll).toBeLessThan(0);
  expect(releaseAt(1)).toBeGreaterThan(.34);
  expect(releaseAt(1)).toBeLessThan(releaseAt(0));
  expect(leafPose(.75,1).y).toBeGreaterThan(leafPose(.4,1).y);
});

it("墨点从原位斜向冲落，沿底部积聚并消散",()=>{
  expect(runoff(20,28,0,0,.3)).toEqual({x:20,y:28,pool:0,fade:1});
  const moving=runoff(20,28,.33,0,.3);
  expect(moving.x).toBeGreaterThan(20);
  expect(moving.y).toBeLessThan(runoff(20,28,.33,1,.3).y);
  expect(runoff(20,28,.59,0,.3).pool).toBeGreaterThan(0);
  expect(runoff(20,28,1.1,1,.3).fade).toBe(0);
});
