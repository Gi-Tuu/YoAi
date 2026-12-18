import { expect, it } from "vitest";
import { scrollRatio } from "../src/lib/orbitRails";
import { orbitMotion } from "../src/components/OrbitScroll";

it("普通、倒序队列和越界回弹的位置都限制在轨道内",()=>{
  expect(scrollRatio(30,120,false)).toBe(.25);
  expect(scrollRatio(-30,120,true)).toBe(.75);
  expect(scrollRatio(0,120,true)).toBe(1);
  expect(scrollRatio(-160,120,true)).toBe(0);
  expect(scrollRatio(150,120,false)).toBe(1);
  expect(scrollRatio(0,0,false)).toBe(0);
});

it("共用轨道的两端完整保留小球宽度",()=>{
  const rail=document.createElement("div");
  rail.innerHTML='<span class="orbit-dot"><b></b><b></b><i></i></span>';
  const motion=orbitMotion(rail);
  motion.place(1,122,false);
  expect(rail.querySelector<HTMLElement>(".orbit-dot")!.style.transform).toBe("translateY(100px)");
  motion.place(.5,122,false);
  expect(rail.getAttribute("aria-valuenow")).toBe("50");
  motion.dispose();
});
