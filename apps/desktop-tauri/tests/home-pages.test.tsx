import {it,expect,vi,afterEach} from "vitest";
import {cleanup,render,screen,fireEvent,act} from "@testing-library/react";
import {HomePages} from "../src/app/HomePages";
import {BusinessPage} from "../src/components/BusinessPage";
import {ipc} from "../src/lib/ipc";
import type {SnapshotMsg,RuntimeMsg} from "../src/types/ipc";
vi.mock("@tauri-apps/api/core",()=>({invoke:vi.fn(async()=>{})}));
vi.mock("@tauri-apps/api/event",()=>({listen:vi.fn()}));
const snap={facts:{test:"test"},goals:[{id:"g",title:"学画",status:"active",steps:["速写","水彩"],checked:[true,false]}]} as unknown as SnapshotMsg;
const props={dark:false,motion:false,ready:true,snap};
afterEach(()=>{cleanup();vi.restoreAllMocks()});
async function feed(...data:unknown[]){
  await act(async()=>{data.forEach(m=>ipc.inject({v:1,...m as object} as RuntimeMsg));await new Promise(r=>setTimeout(r,40))});
}
it("今日安排、审批、目标直达详情，不展示明天和已完成项",async()=>{
  const go=vi.fn();
  render(<HomePages {...props} go={go}/>);
  expect(screen.getByRole("status").textContent).toContain("同步");
  await feed({type:"business.state",enabled:true,tasks:[{id:"t",title:"确认材料",status:"waiting_approval"}]},
    {type:"schedule.state",enabled:true,jobs:[{id:"j",enabled:true,name:"今天提醒",next_fire_at:new Date().toISOString()},
    {id:"later",enabled:true,name:"下次提醒",next_fire_at:new Date(Date.now()+172800000).toISOString()}]});
  expect(screen.queryByText("下次提醒")).toBeNull();
  for(const name of ["确认材料","今天提醒","水彩"])fireEvent.click(screen.getByText(name));
  expect(go.mock.calls).toEqual([["business","t"],["schedule","j"],["goals","g"]]);
  await feed({type:"business.state",enabled:true,tasks:[]});
  expect(screen.queryByText("等你确认")).toBeNull();
});
it("业务详情接收主页任务标识，不自动批准",()=>{
  vi.spyOn(ipc,"getBusinessState").mockResolvedValue();
  const get=vi.spyOn(ipc,"getBusinessTask").mockResolvedValue();
  const accept=vi.spyOn(ipc,"approveBusinessTask");
  render(<BusinessPage initialTask="t"/>);
  expect(get).toHaveBeenCalledWith("t");
  expect(accept).not.toHaveBeenCalled();
});
it.each([false,true])("分支与进化管理可定位，暗色 %s",async dark=>{
  const go=vi.fn();
  render(<HomePages {...props} dark={dark} go={go}/>);
  await feed({type:"archive.state",nodes:[{id:"n",name:"验证分支",created_at:"2026-01-01",parent_id:"base",lifecycle:"candidate"}]},
    {type:"boundary.state",report:{rows:[{status:"weak"}]}});
  expect(screen.queryByText("模型、扩展与设置")).toBeNull();
  for(const label of ["候选分支","薄弱项"]){
    expect(screen.getByText(label).closest("button")?.querySelector("b")?.textContent).toBe("1");
  }
  expect(screen.getByText("个人事实").closest(".home-scene")).toBeTruthy();
  fireEvent.click(screen.getByText("验证分支"));fireEvent.click(screen.getByText("进化管理"));
  expect(go.mock.calls).toEqual([["galaxy","n"],["experiments"]]);
  expect(screen.getByText("候选")).toBeTruthy();
});
