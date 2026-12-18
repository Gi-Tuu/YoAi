import {act,cleanup,fireEvent,render,screen,waitFor} from "@testing-library/react";
import {afterEach,expect,it,vi} from "vitest";
import {EvolutionJournal} from "../src/components/EvolutionJournal";
import {ipc} from "../src/lib/ipc";
import type {ArchiveNode} from "../src/types/ipc";

vi.mock("@tauri-apps/api/core",()=>({invoke:vi.fn()}));
vi.mock("@tauri-apps/api/event",()=>({listen:vi.fn(async()=>()=>{})}));
afterEach(()=>{cleanup();vi.restoreAllMocks()});
const root:ArchiveNode={id:"root",name:"初始",lifecycle:"active",version:1,parent_id:"",depth:0,
  capability_tags:["general"],tools:[],strategy_bias:"direct",model_tier:"standard",diff:"",evidence_count:0,
  created_at:"2026-01-01T00:00:00Z",prompt_suffix:""};
const child:ArchiveNode={...root,id:"branch1",name:"时序推理",parent_id:"root",lifecycle:"candidate",
  strategy_bias:"plan",reports:[{id:"r",evidence_id:"",triggered:true,cause:"rsi_shadow_trigger",
    new_node_id:"branch1",reason:"时序样本薄弱",created_at:root.created_at}]};
async function mount(nodes:ArchiveNode[]){
  const locate=vi.fn();
  vi.spyOn(ipc,"getArchive").mockResolvedValue();
  const validate=vi.spyOn(ipc,"validateCandidate").mockResolvedValue();
  render(<EvolutionJournal onLocate={locate} open={vi.fn()}/>);
  act(()=>ipc.inject({v:1,type:"archive.state",nodes}));
  await waitFor(()=>expect(screen.queryByText("正在读取进化档案…")).toBeNull());
  return {locate,validate};
}
it("对照父分支和验证分项，查看不改变候选状态",async()=>{
  const {locate,validate}=await mount([root,{...child,reports:[...child.reports!,{
    ...child.reports![0]!,cause:"rsi_isolation_validation",verdict:"improved",benchmark:{
      verdict:"improved",note:"",total_samples:16,boundaries:[{capability_tag:"时序",node_rate:.875,
      parent_rate:.25,node_ci:[],parent_ci:[],sample_enough:true}]
    }}]}]);
  fireEvent.click(screen.getByText("时序样本薄弱"));
  expect(screen.getByText("直接回答")).toBeTruthy();
  expect(screen.getByText("规划")).toBeTruthy();
  expect(screen.getByText("+62.5 个百分点")).toBeTruthy();
  fireEvent.click(screen.getByText(/在星球中查看/));
  expect(locate).toHaveBeenCalledWith("branch1");
  expect(validate).not.toHaveBeenCalled();
});
it("大量重名分支按日期分页，能按 ID 查找，缺失父节点不伪造差异",async()=>{
  await mount(Array.from({length:40},(_,i)=>({...child,id:"node-"+i,created_at:new Date(1700000000000+i*60000).toISOString()})));
  expect(screen.getAllByRole("article")).toHaveLength(24);
  expect(screen.getAllByRole("article")[0]!.textContent).toContain("ode-39");
  fireEvent.click(screen.getByText(/再看/));
  expect(screen.getAllByRole("article")).toHaveLength(40);
  fireEvent.change(screen.getByRole("searchbox"),{target:{value:"node-25"}});
  expect(screen.getAllByRole("article")).toHaveLength(1);
  fireEvent.click(screen.getByText("时序样本薄弱"));
  expect(screen.getByText(/缺少父节点/)).toBeTruthy();
});
