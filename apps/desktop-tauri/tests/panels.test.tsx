import { expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

const native = vi.hoisted(()=>({invoke:vi.fn(async (_name:string,_args?:unknown)=>true)}));
vi.mock("@tauri-apps/api/core",()=>({invoke:native.invoke}));
vi.mock("@tauri-apps/api/event",()=>({listen:vi.fn(async()=>()=>{})}));

it("拖过主窗口边缘才创建独立窗口，保留内部布局，重复点击唤回",async()=>{
  vi.stubGlobal("__TAURI_INTERNALS__", {});
  vi.stubGlobal("BroadcastChannel",class { postMessage(){} });
  vi.stubGlobal("PointerEvent",MouseEvent);
  try {
    const { Workspace }=await import("../src/components/Workspace");
    const {unmount}=render(<Workspace cards={[{id:"facts",title:"事实",body:"内容"}]} />);
    const tile=screen.getByRole("button",{name:"事实"});
    tile.setPointerCapture=vi.fn();
    fireEvent.pointerDown(tile,{clientX:400,clientY:140,button:0});
    fireEvent.pointerMove(tile,{clientX:250,clientY:100});
    expect(native.invoke).not.toHaveBeenCalled();
    fireEvent.pointerMove(tile,{clientX:-30,clientY:100});
    expect(screen.getByText("松开独立到桌面")).toBeTruthy();
    fireEvent.pointerUp(tile,{clientX:-30,clientY:100});
    await waitFor(()=>expect(tile.getAttribute("data-external")).toBe("true"));
    expect(native.invoke).toHaveBeenCalledWith("panel_open",expect.objectContaining({id:"facts",grab:[159,18]}));
    expect(JSON.parse(localStorage.getItem("yoai.workspace.v1")!)[0].id).toBe("facts");
    expect(screen.queryByRole("region",{name:"事实"})).toBeNull();
    fireEvent.click(tile);
    expect(native.invoke).toHaveBeenCalledTimes(2);
    unmount();
  } finally { vi.unstubAllGlobals();localStorage.clear(); }
});

it("独立窗口按松手高度插入分屏，空间不足保留浮窗",async()=>{
  const {Workspace}=await import("../src/components/Workspace");
  const {dockOrigins}=await import("../src/lib/panels");
  const cards=["browser","terminal","tools","memory","goals"].map(id=>({id,title:id,body:id}));
  localStorage.setItem("yoai.workspace.v1",JSON.stringify([{id:"terminal",left:12,top:20,width:390,height:230,split:.45,slot:0}]));
  try{
    dockOrigins.set("browser",[150,12,350,240,44]);
    const {container,rerender,unmount}=render(<Workspace cards={cards}/>);
    const panel=(id:string)=>container.querySelector<HTMLElement>('[data-window-id="'+id+'"]')!;
    expect(panel("browser").dataset.split).toBe("true");
    expect(parseFloat(panel("browser").style.top)).toBeLessThan(parseFloat(panel("terminal").style.top));
    for(const id of ["tools","memory","goals"]){
      dockOrigins.set(id,[240,300,350,240,600]);
      rerender(<Workspace cards={cards}/>);
    }
    // 624 usable pixels fit three 150px windows plus two 10px gaps.
    expect(panel("memory").dataset.split).toBe("false");
    expect(panel("goals").dataset.split).toBe("false");
    expect(container.querySelectorAll(".ws-panel[data-split=true]")).toHaveLength(3);
    expect(dockOrigins.size).toBe(0);
    unmount();
  }finally{dockOrigins.clear();localStorage.clear()}
});
