import {expect,it} from "vitest";
import {anchorFrame,frames} from "../src/lib/capsuleWindow";

it("keeps the capsule anchored on a scaled monitor left of the primary",()=>{
  const work={position:{x:-1920,y:40},size:{width:1920,height:1040}};
  for(const {width,height} of Object.values(frames)){
    const a=anchorFrame(-108,972,width,height,work,1.5);
    expect(a.x+width*1.5).toBe(0);
    expect(a.y+height*1.5).toBe(1080);
    expect(a.right&&a.bottom).toBe(true);
    expect(anchorFrame(-1920,40,width,height,work,1.5)).toEqual({x:-1920,y:40,right:false,bottom:false});
  }
});
it("clamps a displaced window to the available work area",()=>{
  expect(anchorFrame(2800,-40,366,232,{position:{x:0,y:0},size:{width:1600,height:900}},1))
    .toEqual({x:1234,y:0,right:true,bottom:false});
});
