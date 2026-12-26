import {it,expect,vi} from "vitest";
import {render,fireEvent,screen,renderHook,waitFor} from "@testing-library/react";
import {Approval} from "../src/components/Approval";
import {ProcessPanel} from "../src/components/ProcessPanel";
import {useTaskStream} from "../src/hooks/useTaskStream";
import type {RuntimeMsg} from "../src/types/ipc";

it("审批只提交一次，旧回执不能覆盖新申请",async()=>{
  const request={v:1,type:"approval.request",task_id:"t",run_id:"r",seq:2,tool:"file_write",detail:'{"path":"demo"}',question:"写入？"} as const;
  const resultFor=(seq:number):RuntimeMsg=>({...request,seq:seq+3,type:"event",event:"approval_resolved",data:{request_seq:seq,allow:true}});
  const {result,rerender}=renderHook((msgs:RuntimeMsg[])=>useTaskStream(msgs),{initialProps:[request,resultFor(1)] as RuntimeMsg[]});
  await waitFor(()=>expect(result.current.runs.get("r")?.approval?.seq).toBe(2));
  const answer=vi.fn();
  const view=render(<Approval item={request} receipt={undefined} answer={answer}/>);
  const button=screen.getByText("允许执行");
  fireEvent.click(button);fireEvent.click(button);
  expect(answer).toHaveBeenCalledTimes(1);
  expect(screen.queryByText("已授权")).toBeNull();
  rerender([request,resultFor(1),resultFor(2)]);
  await waitFor(()=>expect(result.current.runs.get("r")?.receipt?.allow).toBe(true));
  const run=result.current.runs.get("r")!;
  view.rerender(<Approval item={run.approval} receipt={run.receipt} answer={answer}/>);
  expect(screen.getByText("已授权")).toBeTruthy();
  expect(screen.queryByText("允许执行")).toBeNull();
});

it("审批回执紧凑展示目标文件名，点击可回看授权参数",()=>{
  const receipt={seq:5,tool:"file_create",allow:true,at:Date.now(),question:"创建猫图标",detail:'{"path":"notes/cat_icon.svg","content":"<svg/>"}'};
  render(<Approval item={undefined} receipt={receipt} answer={vi.fn()}/>);
  expect(screen.getByText("cat_icon.svg")).toBeTruthy();
  expect(screen.getByText("已授权")).toBeTruthy();
  expect(document.querySelector(".receipt-detail")).toBeNull();
  fireEvent.click(screen.getByRole("status"));
  expect(document.querySelector(".receipt-detail")?.textContent).toContain("notes/cat_icon.svg");
});

it("计划按实际步骤显示，等待审批时保留折叠的思考",()=>{
  const events=[{name:"plan_created",seq:1,at:1,data:{steps:["查看目录",{title:"读取项目"}]}}];
  const view=render(<ProcessPanel events={events} live awaiting thinking="测试内容"/>);
  expect(screen.getByText(/查看目录/)).toBeTruthy();
  expect(screen.getByText(/等待你的授权/)).toBeTruthy();
  expect(screen.queryByText(/测试内容/)).toBeNull();
  view.rerender(<ProcessPanel events={events} elapsed={1000} thinking="测试内容"/>);
  expect(screen.queryByText(/查看目录/)).toBeNull();
});
