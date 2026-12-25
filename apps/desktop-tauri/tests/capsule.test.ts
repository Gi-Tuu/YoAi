import {landing,dockPoint} from "../src/lib/capsuleMotion";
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

it("shares the physical landing position across the animation and native resize",()=>{
  expect(landing({position:{x:-1920,y:40},size:{width:1920}},1.5)).toEqual({x:-1014,y:58});
});

it("keeps the native ball at the animation endpoint in an offset window",()=>{
  expect(dockPoint({x:906,y:18},{x:160,y:235},900,620,1.5)).toEqual({x:906,y:235});
  expect(dockPoint({x:-100,y:12},{x:-1750,y:80},700,500,1.25)).toEqual({x:-965,y:80});
});
