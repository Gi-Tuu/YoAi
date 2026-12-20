import {it,expect,vi,afterEach} from "vitest";
import {render,screen,fireEvent,act,cleanup} from "@testing-library/react";
import {route,Blueprint,Workshop} from "../src/components/Workshop";
const nodes=[
  {id:"end",title:"交付",depends_on:["a","b"]},
  {id:"a",title:"校验",depends_on:[],requires_approval:true},
  {id:"b",title:"整理",depends_on:[]},
];
afterEach(()=>{cleanup();vi.useRealTimers()});
it("依赖优先，检测环和缺失",()=>{
  expect(route(nodes)?.order.map(n=>n.id)).toEqual(["a","b","end"]);
  expect(route(nodes.slice(0,1))).toBeNull();
  expect(route([...nodes.slice(0,2),{id:"b",title:"",depends_on:["end"]}])).toBeNull();
});
it("预演停在审批，继续后完成",()=>{
  vi.useFakeTimers();
  render(<Blueprint nodes={nodes} select={vi.fn()} move={vi.fn()}/>);
  fireEvent.click(screen.getByText("模拟运行"));
  act(()=>vi.advanceTimersByTime(3000));
  fireEvent.click(screen.getByText("模拟批准并继续"));
  expect(screen.getByRole("status").textContent).toContain("整理");
  act(()=>vi.advanceTimersByTime(1100));
  expect(screen.getByRole("status").textContent).toContain("交付");
  act(()=>vi.advanceTimersByTime(1100));
  expect(screen.getByRole("status").textContent).toContain("预演完成");
});
it("拖动交换位置，点击定位",()=>{
  const move=vi.fn(), select=vi.fn();
  render(<Blueprint nodes={nodes} select={select} move={move}/>);
  const a=screen.getByText("校验"),b=screen.getByText("整理");
  const dataTransfer={getData:()=>"1",types:["application/x-yoai-step"]};
  fireEvent.dragOver(b,{dataTransfer});fireEvent.drop(b,{dataTransfer});
  expect(move).toHaveBeenCalledWith(1,2);
  fireEvent.click(a);expect(select).toHaveBeenCalledWith(1);
});
it("信鸽和通讯艇只在待确认时出现",()=>{
  const view=render(<Workshop status="waiting_approval"/>);
  expect(view.container.querySelectorAll(".arrival")).toHaveLength(2);
  view.rerender(<Workshop status="running"/>);
  expect(view.container.querySelector(".arrival")).toBeNull();
  expect(view.container.querySelector(".turn")).toBeTruthy();
});
