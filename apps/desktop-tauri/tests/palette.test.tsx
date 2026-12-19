import {afterEach,it,expect,vi} from "vitest";
import {cleanup,fireEvent,render,screen,act} from "@testing-library/react";
import {Palette} from "../src/components/Palette";
import {ipc} from "../src/lib/ipc";
import type {SnapshotMsg} from "../src/types/ipc";

afterEach(()=>{cleanup();vi.restoreAllMocks();vi.useRealTimers()});
function mount(busy=false,compact=false){
  const snap:SnapshotMsg={current_id:"a",sessions:[{id:"a",name:"今天"},{id:"b",name:"昨天",project_id:"p"}],
    projects:[{id:"p",name:"示例项目",path:"/demo",created_at:""}],history:[{idx:17,role:"user",text:"春天的月亮"}],
    facts:{主题:"水墨"},goals:[],tools:[],model:"mock",type:"snapshot",v:1,write_stats:{},thinking_log:[]};
  const choose=vi.fn(),close=vi.fn();
  const result=render(<Palette snap={snap} busy={busy} compact={compact} motion={false} choose={choose} close={close}/>);
  const input=screen.getByRole("combobox");
  return {choose,close,input,unmount:result.unmount,query:(value:string)=>fireEvent.change(input,{target:{value}})};
}

it("uses the original history index, supports commands and restores focus",()=>{
  const old=document.createElement("button");
  document.body.append(old);old.focus();
  const {choose,input,query,unmount}=mount();
  query("月亮");
  fireEvent.keyDown(input,{key:"Enter"});
  expect(choose).toHaveBeenCalledWith({kind:"chat",sid:"a",idx:17,query:"月亮"});
  query(">打开终端");
  fireEvent.keyDown(input,{key:"Enter"});
  expect(choose).toHaveBeenCalledWith({kind:"tool",id:"terminal"});
  unmount();expect(document.activeElement).toBe(old);old.remove();
});

it("blocks switching projects while busy and previews memory inside capsule",()=>{
  const {choose,input,query}=mount(true,true);
  query("昨天");fireEvent.keyDown(input,{key:"Enter"});
  expect(choose).not.toHaveBeenCalled();
  query("水墨");fireEvent.keyDown(input,{key:"Enter"});
  expect(screen.getByText("在主窗口打开 ↗")).toBeTruthy();
  expect(choose).not.toHaveBeenCalled();
});

it("cancels outstanding lookups and ignores late replies",async()=>{
  vi.useFakeTimers();
  const send=vi.spyOn(ipc,"send").mockResolvedValue();
  const {query}=mount();
  query("第一");await act(async()=>vi.advanceTimersByTimeAsync(210));
  const request=send.mock.calls[0]?.[0];
  if(request?.type!=="search.local")throw Error("missing lookup");
  query("第二");
  expect(send.mock.calls[1]?.[0]).toMatchObject({query:""});
  await act(async()=>{
    ipc.inject({v:1,type:"search.results",ticket:request.ticket,hits:[],files:["旧文件"],partial:false});
    await vi.advanceTimersByTimeAsync(60);
  });
  expect(screen.queryByText("旧文件")).toBeNull();
});
