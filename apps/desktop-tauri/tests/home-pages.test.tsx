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
afterEach(()=>{cleanup();vi.useRealTimers();vi.restoreAllMocks()});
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
  for(const name of ["确认材料","今天提醒","学画"]){
    fireEvent.click(screen.getByRole("button",{name:"打开详情 · "+name}));
  }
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

it.each([false,true])("完成后仅掠过一次，刷新与重进不重播，暗色 %s",async dark=>{
  const history=new Map<string,string>();
  const options={...props,dark,history,motion:true,go:vi.fn()};
  const view=render(<HomePages {...options}/>);
  const state=(status:string)=>({type:"business.state",tasks:[{id:"task",status}]});
  await feed(state("completed"));
  const effect=()=>document.querySelector(".today-flight");
  expect(effect()).toBeNull();
  await feed(state("failed"));
  expect(effect()).toBeNull();
  await feed(state("running"));
  await feed(state("completed"));
  const first=effect();
  expect(first?.getAttribute("data-kind")).toBe(dark?"meteor":"birds");
  await feed(state("completed"));
  expect(effect()).toBe(first);
  view.unmount();
  render(<HomePages {...options}/>);
  await feed(state("completed"));
  expect(effect()).toBeNull();
});
it("长期目标在其他页面完成后回到概览，尊重动效偏好",()=>{
  const history=new Map<string,string>();
  const options={...props,history,go:vi.fn()};
  render(<HomePages {...options}/>).unmount();
  const done={...snap,goals:[{...snap.goals[0]!,status:"done"}]} as SnapshotMsg;
  const page=render(<HomePages {...options} motion snap={done}/>);
  expect(document.querySelector(".today-bird")).toBeTruthy();
  page.rerender(<HomePages {...options} snap={done}/>);
  expect(document.querySelector(".today-bird")).toBeNull();
});
it("定时任务按运行标识区分连续成功，跳过不庆祝",async()=>{
  render(<HomePages {...props} motion go={vi.fn()}/>);
  const job=(last_state:string,last_run_id:string)=>({type:"schedule.state",jobs:[{id:"daily",last_state,last_run_id}]});
  await feed(job("ok","a"));
  await feed(job("ok","b"));
  expect(document.querySelector(".today-flight")).toBeTruthy();
  const first=document.querySelector(".today-bird");
  await feed(job("skipped","c"));
  expect(document.querySelector(".today-bird")).toBe(first);
});

it("概览审批携带当前步骤和意见，等待回执时不能连点",async()=>{
  const approve=vi.spyOn(ipc,"approveBusinessTask").mockResolvedValue();
  const go=vi.fn();
  render(<HomePages {...props} go={go}/>);
  await feed({type:"business.state",enabled:true,tasks:[{id:"t",title:"检查文稿",status:"waiting_approval",pending_approval:{step_id:"s",title:"校稿",summary:"请复核"}}]});
  fireEvent.click(screen.getByText("检查文稿"));
  fireEvent.change(screen.getByLabelText("审批意见"),{target:{value:"修正标题"}});
  const reject=screen.getByRole("button",{name:"驳回并停止"});
  fireEvent.click(reject);fireEvent.click(reject);
  expect(approve).toHaveBeenCalledTimes(1);
  expect(approve).toHaveBeenCalledWith("t","s",false,"修正标题");
  expect(go).not.toHaveBeenCalled();
  await feed({type:"business.ack",task_id:"t",command:"business.approve",ok:false,message:"已过期"});
  expect(screen.getByText("已过期")).toBeTruthy();
});
it("只改本次保留原周期，可从概览暂停、立即运行",async()=>{
  const once=vi.spyOn(ipc,"moveScheduleOnce").mockResolvedValue();
  const run=vi.spyOn(ipc,"runScheduleNow").mockResolvedValue();
  const toggle=vi.spyOn(ipc,"toggleScheduleJob").mockResolvedValue();
  vi.useFakeTimers({toFake:["Date"]});
  vi.setSystemTime(new Date(2026,5,2,12,0));
  const next=new Date(Date.now()+600000).toISOString();
  render(<HomePages {...props} go={vi.fn()}/>);
  await feed({type:"schedule.state",enabled:true,jobs:[{id:"z",name:"日报",enabled:true,next_fire_at:next,trigger:{kind:"daily"}}]});
  fireEvent.click(screen.getByText("日报"));
  fireEvent.click(screen.getByRole("button",{name:"改期"}));
  fireEvent.change(screen.getByLabelText("改到本地时间"),{target:{value:"2099-03-05T10:00"}});
  fireEvent.click(screen.getByText("确认仅改本次"));
  expect(once).toHaveBeenCalledWith("z",next,new Date("2099-03-05T10:00").toISOString());
  await feed({type:"schedule.ack",command:"schedule.move_once",ok:false,message:"时间冲突"});
  fireEvent.click(screen.getByText("立即运行"));
  expect(run).toHaveBeenCalledWith("z");
  await feed({type:"schedule.ack",command:"schedule.run_now",ok:true});
  fireEvent.click(screen.getByText("暂停"));
  expect(toggle).toHaveBeenCalledWith("z",false);
});
it("返回恢复展开项和滚动位置，勾选不会自动结束目标",async()=>{
  const view={top:0};
  const options={...props,view,go:vi.fn()};
  const data=[{type:"business.state",tasks:[]},{type:"schedule.state",jobs:[]}];
  const el=render(<HomePages {...options}/>);
  await feed(...data);
  fireEvent.click(screen.getByText("学画"));
  screen.getByRole("main").scrollTop=170;
  el.unmount();
  render(<HomePages {...options}/>);
  await feed(...data);
  expect(screen.getByRole("main").scrollTop).toBe(170);
  const send=vi.spyOn(ipc,"send").mockResolvedValue();
  fireEvent.click(screen.getByRole("checkbox",{name:"水彩"}));
  expect(send).toHaveBeenCalledWith(expect.objectContaining({type:"goal.save",plan:expect.objectContaining({id:"g",status:"active",checked:[true,true]})}));
});
it.each([false,true])("按本地日期累计，最后一项完成才播放收尾，暗色 %s",async dark=>{
  render(<HomePages {...props} dark={dark} motion go={vi.fn()}/>);
  const now=new Date().toISOString();
  const task=(status:string)=>({type:"business.state",tasks:[{id:"x",title:"整理笔记",status,finished_at:now}]});
  await feed({type:"schedule.state",jobs:[]},task("running"),
    {type:"schedule.runs",job_id:"",runs:[{state:"ok",finished_at:now,run_id:"today"},{state:"ok",finished_at:"2000-01-01",run_id:"old"}]});
  expect(document.querySelector(".today-keepsakes")?.getAttribute("data-count")).toBe("1");
  expect(document.querySelector(".today-flight")).toBeNull();
  await feed(task("completed"));
  expect(document.querySelector(".today-keepsakes")?.getAttribute("data-count")).toBe("2");
  expect(document.querySelector(".today-flight")?.getAttribute("data-finale")).toBe("true");
  expect(document.querySelectorAll(dark?".today-comet":".today-bird").length).toBeGreaterThan(10);
});
