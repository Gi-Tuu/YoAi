import {afterEach,beforeEach,expect,it,vi} from "vitest";
import {act,cleanup,fireEvent,render,screen,within,waitFor} from "@testing-library/react";
import {HomePages} from "../src/app/HomePages";
import {Workspace} from "../src/components/Workspace";
import {ipc} from "../src/lib/ipc";
import type {RuntimeMsg,SnapshotMsg} from "../src/types/ipc";
import {chooseSlot,readSubject,todayIds} from "../src/lib/todaySlots";

const native=vi.hoisted(()=>{
  Object.assign(window,{__TAURI_INTERNALS__:{},BroadcastChannel:class{postMessage(){}}});
  return vi.fn(async (_cmd:string,_params:unknown)=>true);
});
vi.mock("@tauri-apps/api/core",()=>({invoke:native}));
vi.mock("@tauri-apps/api/event",()=>({listen:vi.fn(async()=>()=>{})}));
const snap={goals:["画册","手帐"].map((title,i)=>({title,status:"active",id:"g"+i,steps:["试色"],checked:[false]})),facts:{偏好:"茶"}} as unknown as SnapshotMsg;
const options={ready:true,snap,dark:false,motion:true,go:vi.fn()};
beforeEach(()=>{vi.stubGlobal("PointerEvent",MouseEvent);localStorage.removeItem("yoai.workspace.v1");native.mockClear()});
afterEach(()=>{cleanup();vi.unstubAllGlobals();vi.restoreAllMocks()});
function drag(title:string,x:number,y:number){
  const button=screen.getByRole("button",{name:"打开小窗 · "+title});
  const space=screen.getByLabelText("今日概览小窗");
  fireEvent.pointerDown(button,{button:0,clientX:140,clientY:440});
  fireEvent.pointerMove(space,{clientX:x,clientY:y});
  fireEvent.pointerUp(space,{clientX:x,clientY:y});
}
it("从概览拖出同类任务，保留对话布局，可多窗分屏、收回、跨页恢复",()=>{
  localStorage.setItem("yoai.workspace.v1",JSON.stringify([{id:"browser",left:50,top:70,width:380,height:300}]));
  const page=render(<HomePages {...options}/>);
  drag("画册",490,250);
  const panel=screen.getByRole("region",{name:"长期目标"});
  expect(within(panel).getByText("画册")).toBeTruthy();
  expect(panel.dataset.split).toBe("false");
  fireEvent.click(within(panel).getByTitle("右侧分屏"));
  drag("手帐",910,540);
  expect(document.querySelectorAll(".ws-panel[data-split=true]")).toHaveLength(2);
  expect(document.querySelector(".ws-divider")).toBeTruthy();
  const layout=JSON.parse(localStorage.getItem("yoai.workspace.v1")!);
  expect(layout[0].id).toBe("browser");
  expect(layout).toHaveLength(3);
  page.unmount();
  render(<Workspace cards={[{id:"browser",title:"浏览器",body:"浏览器内容"}]} today={{snap,ready:true}}/>);
  expect(screen.getAllByRole("region",{name:"长期目标"})).toHaveLength(2);
  expect(screen.getByText("浏览器内容")).toBeTruthy();
  const goal=screen.getByText("手帐",{selector:"strong"}).closest("section")!;
  fireEvent.click(within(goal).getByTitle("收起"));
  expect(screen.queryByText("手帐",{selector:"strong"})).toBeNull();
  expect(screen.getByRole("button",{name:"手帐"})).toBeTruthy();
});
it("个人事实单击打开，拖出宿主创建独立窗口且不持久化正文",async()=>{
  render(<HomePages {...options}/>);
  fireEvent.click(screen.getByRole("button",{name:"打开小窗 · 个人事实"}));
  expect(screen.getByText("茶")).toBeTruthy();
  drag("个人事实",-60,340);
  await waitFor(()=>expect(native).toHaveBeenCalledWith("panel_open",expect.objectContaining({id:expect.stringMatching(/^today-/),grab:[183,18]})));
  const id=(native.mock.calls.find(c=>c[0]==="panel_open")![1] as {id:string}).id;
  expect(readSubject(id)).toEqual({kind:"knowledge",key:"facts"});
  expect(localStorage.getItem("yoai.subject."+id)).not.toContain("茶");
});
it("业务审批在小窗里只作用于所拖步骤",async()=>{
  const approve=vi.spyOn(ipc,"approveBusinessTask").mockResolvedValue();
  render(<HomePages {...options}/>);
  await act(async()=>{
    ipc.inject({v:1,type:"business.state",tasks:[{id:"b",title:"校稿",status:"waiting_approval",pending_approval:{step_id:"p",title:"确认"}}],enabled:true} as unknown as RuntimeMsg);
    await new Promise(r=>setTimeout(r,60));
  });
  drag("校稿",420,210);
  const panel=screen.getByRole("region",{name:"业务任务"});
  fireEvent.click(within(panel).getByRole("button",{name:"确认并继续"}));
  expect(approve).toHaveBeenCalledWith("b","p",true,"");
});
it("用满时不覆盖已打开的窗口",()=>{
  expect(chooseSlot({kind:"business",key:"never-before"},todayIds)).toBeUndefined();
});
