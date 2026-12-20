import {it,expect} from "vitest";
import {MemoryDynamics} from "../src/components/memoryDynamics";
import {arrange} from "../src/components/MemoryScene";

function world(dark:boolean){
  const leaves=arrange(["a","b","c"].map(id=>({id,label:id,kind:"entry",entry_kind:"note",scope:"global",
    importance:3,pinned:false,degree:1,size:6,tags:[]})),dark);
  return new MemoryDynamics(leaves,[{id:"e",source:"a",target:"b",weight:1,relation:"related"}],dark);
}
for(const dark of [false,true]){
  it("牵引相邻节点，松手衰减回到局部构图 "+dark,()=>{
    const w=world(dark),a=w.bodies.get("a")!,b=w.bodies.get("b")!;
    w.grab("a",0);
    for(let n=1;n<=30;n++){
      w.drag(a.home.x+n*4,a.home.y,n*16);
      w.advance(.016,n*.016);
    }
    expect(b.node.x-b.home.x).toBeGreaterThan(12);
    w.release(480);
    expect(a.v.x).toBeGreaterThan(60);
    let min=120;
    for(let n=31;n<=240;n++){
      w.advance(.016,n*.016);
      min=Math.min(min,a.node.x-a.home.x);
    }
    expect(min).toBeLessThan(0);
    expect(Math.abs(a.node.x-a.home.x)).toBeLessThan(20);
    expect(w.drops).toHaveLength(0);
  });
}
it("停住后释放不沿用先前甩动速度",()=>{
  const w=world(false);
  w.grab("a",0);w.drag(250,0,20);w.release(600);
  expect(Math.abs(w.bodies.get("a")!.v.x)).toBeLessThan(1);
});
