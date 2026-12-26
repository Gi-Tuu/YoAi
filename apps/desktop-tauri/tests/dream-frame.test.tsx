import {render} from "@testing-library/react";
import {expect,it} from "vitest";
import {DreamFrame,DreamLayer} from "../src/components/DreamFrame";
import {freezePage} from "../src/components/PagePulse";

it("切页副本使用独立的三层梦境遮罩，按钮和轨迹不被剪裁",()=>{
  const view=render(<main>
    <DreamFrame className="today-art"><span/></DreamFrame>
    <svg><DreamLayer width={900} height={222}><circle/></DreamLayer><polyline/></svg>
    <button>打开</button>
  </main>);
  const {copy}=freezePage(view.container);
  const ids=new Set<string>();
  for(const root of [view.container,copy]){
    expect(root.querySelectorAll("[data-dream]")).toHaveLength(2);
    for(const art of root.querySelectorAll<HTMLElement>("[data-dream]")){
      const id=art.dataset.dream!;
      ids.add(id);
      expect(root.querySelectorAll("#"+id+" .dream-rim")).toHaveLength(3);
      expect(art.getAttribute("mask") || art.style.maskImage).toContain("#"+id);
    }
    expect(root.querySelector("[data-dream] button,[data-dream] polyline")).toBeNull();
  }
  expect(ids.size).toBe(4);
});
