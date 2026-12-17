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
    expect(native.invoke).toHaveBeenCalledWith("panel_open",expect.objectContaining({id:"facts"}));
    expect(JSON.parse(localStorage.getItem("yoai.workspace.v1")!)[0].id).toBe("facts");
    expect(screen.queryByRole("region",{name:"事实"})).toBeNull();
    fireEvent.click(tile);
    expect(native.invoke).toHaveBeenCalledTimes(2);
    unmount();
  } finally { vi.unstubAllGlobals();localStorage.clear(); }
});
