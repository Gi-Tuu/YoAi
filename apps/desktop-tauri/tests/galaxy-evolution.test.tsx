/** 星图进化审计链回归：节点详情要显示晋升结论、样本量与父子区间。 */
import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(async () => () => {}),
}));

import { lineage, layout } from "../src/lib/lineage";
import { GalaxyPage } from "../src/components/GalaxyPage";
import { ipc } from "../src/lib/ipc";
import type { ArchiveStateMsg } from "../src/types/ipc";

const state: ArchiveStateMsg = {
  v: 1, type: "archive.state",
  nodes: [{
    id: "n1", name: "memory_expert", lifecycle: "candidate", version: 2,
    parent_id: "p1", depth: 1, capability_tags: ["memory"], tools: ["events_between"],
    strategy_bias: "direct", model_tier: "standard", diff: "{}",
    evidence_count: 1, created_at: "2026-11-26T00:00:00Z", prompt_suffix: "擅长时间推理",
    evidence: [{ id: "e1", kind: "trial", task_fingerprint: "f1", outcome: "pass",
      detail: "", created_at: "2026-11-26T00:00:00Z" }],
    reports: [{
      id: "rep1", evidence_id: "e1", triggered: true, cause: "capability",
      new_node_id: "n1", reason: "候选已创建", created_at: "2026-11-26T00:00:00Z",
      promotion: { promoted: true, reason: "隔离评测 improved", report: {
        verdict: "improved", note: "优于父节点", total_samples: 5,
        boundaries: [{ capability_tag: "memory", node_rate: 0.8, parent_rate: 0.5,
          node_ci: [0.4, 0.95], parent_ci: [0.2, 0.8], sample_enough: true }],
      } },
    }],
  }, {
    id: "n2", name: "trial_node", lifecycle: "probation", version: 3,
    parent_id: "n1", depth: 2, capability_tags: ["temporal"], tools: ["events_between"],
    strategy_bias: "direct", model_tier: "standard", diff: "{\"tag\":\"temporal\"}",
    evidence_count: 8, created_at: "2026-11-26T00:00:00Z", prompt_suffix: "",
    evidence: [], reports: [],
  }, {
    id: "n3", name: "active_node", lifecycle: "active", version: 4,
    parent_id: "n1", depth: 2, capability_tags: ["temporal"], tools: ["events_between"],
    strategy_bias: "direct", model_tier: "standard", diff: "{\"tag\":\"temporal\"}",
    evidence_count: 8, created_at: "2026-11-26T00:00:00Z", prompt_suffix: "",
    evidence: [], reports: [],
  }],
};

describe("星图进化审计", () => {
  it("点击节点显示进化报告与父子区间，并可验证候选", async () => {
    const validate = vi.spyOn(ipc, "validateCandidate").mockResolvedValue();
    const startTrial = vi.spyOn(ipc, "startTrial").mockResolvedValue();
    const checkRollback = vi.spyOn(ipc, "checkRollback").mockResolvedValue();
    render(<GalaxyPage />);
    await act(async () => {
      ipc.inject(state);
      await new Promise((r) => setTimeout(r, 50));
    });
    fireEvent.click(screen.getByText("memory_expert"));
    await waitFor(() => expect(screen.getByText("进化审计")).toBeTruthy());
    expect(screen.getByText(/隔离评测 improved/)).toBeTruthy();
    expect(screen.getByText(/样本 5/)).toBeTruthy();
    expect(screen.getByText(/父 0.50/)).toBeTruthy();
    expect(screen.getByText(/证据索引/)).toBeTruthy();
    fireEvent.click(screen.getByText("验证候选"));
    expect(validate).toHaveBeenCalledWith("n1");

    await act(async () => {
      ipc.inject({ v: 1, type: "rsi.promoted", decision: {
        node_id: "n1", from_state: "candidate", to_state: "probation",
        changed: true, reason: "隔离验证 improved", verdict: "improved",
      } });
      await new Promise((r) => setTimeout(r, 50));
    });
    expect(screen.getByText(/candidate → probation/)).toBeTruthy();

    fireEvent.click(screen.getByText("trial_node"));
    await waitFor(() => expect(screen.getByText("开始试用")).toBeTruthy());
    fireEvent.click(screen.getByText("开始试用"));
    expect(startTrial).toHaveBeenCalledWith("n2", "tag:temporal", 20);

    fireEvent.click(screen.getByText("active_node"));
    await waitFor(() => expect(screen.getByText("检查回滚")).toBeTruthy());
    fireEvent.click(screen.getByText("检查回滚"));
    expect(checkRollback).toHaveBeenCalledWith("n3");
  });
});

const root={...state.nodes[2]!,id:"root",parent_id:"",name:"YoAi",depth:0};
const leaves=Array.from({length:160},(_,i)=>({...state.nodes[0]!,parent_id:"root",id:"draft-"+i,name:"记忆 "+i}));
const archive=[root,...leaves,{...state.nodes[1]!,parent_id:"root"},{...state.nodes[2]!,parent_id:"root"}];

it("聚合同父同能力的末端候选，祖先保留且恒星居中",()=>{
  const result=lineage(archive,"","","");
  expect(result.groups.map(g=>g.length)).toEqual([1,160,1,1]);
  const sky=layout(result.groups,true);
  expect(sky.lookup.get("root")).toMatchObject({x:0,y:0});
  for(const item of sky.points.slice(1))expect(Math.hypot(item.x,item.y)).toBeGreaterThan(100);
  const tree=layout(result.groups,false);
  for(const item of tree.points.slice(1))expect(item.y).toBeLessThan(0);
  const single=lineage(archive,"draft-127","candidate","");
  expect(single.matches.map(n=>n.id)).toEqual(["draft-127"]);
  expect(single.groups.flat().map(n=>n.id)).toEqual(["root","draft-127"]);
});

it("分支聚焦、候选组与列表切换保留正确的节点",async()=>{
  render(<GalaxyPage dark/>);
  await act(async()=>{ipc.inject({...state,nodes:archive});});
  fireEvent.click(await screen.findByRole("button",{name:"memory × 160 · 候选"}));
  fireEvent.click(screen.getByText("记忆 58"));
  expect(screen.getByText(/ID：draft-58/)).toBeTruthy();
  fireEvent.click(screen.getByText("聚焦这条谱系"));
  expect(document.querySelectorAll(".atlas-node")).toHaveLength(2);
  fireEvent.click(screen.getByText("列表"));
  expect(document.querySelectorAll("button.atlas-row")).toHaveLength(1);
  fireEvent.click(screen.getByText("返回全图 ×"));
  fireEvent.change(screen.getByRole("searchbox"),{target:{value:"draft-127"}});
  expect(screen.getByText("记忆 127")).toBeTruthy();
  fireEvent.click(screen.getByText("已退役"));
  expect(screen.getByText("没有匹配的节点")).toBeTruthy();
});

it("不会跨父节点聚合，谱系有环时可以返回",()=>{
  const a={...leaves[0]!,id:"a",parent_id:"b"};
  const b={...a,id:"b",parent_id:"a"};
  expect(layout(lineage([a,b],"","","a").groups,false).points).toHaveLength(2);
  expect(lineage([...leaves,{...a,parent_id:"other"}],"","","").groups).toHaveLength(2);
});
