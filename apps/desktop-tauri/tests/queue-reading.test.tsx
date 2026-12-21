import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { QueueContext, QueueList, type QueueState } from "../src/components/Queue";

function setup(stack:boolean, changes:Partial<QueueState>={}) {
  const act=vi.fn();
  const state:QueueState={act,items:[{id:"a",text:"先做\n这个"},{id:"b",text:"然后检查"}],
    paused:false,editing:null,draft:"",motion:false,...changes};
  render(<QueueContext.Provider value={state}><QueueList grab={stack?vi.fn():undefined}/></QueueContext.Provider>);
  return act;
}

it.each([true,false])("uses the same top to bottom order in every queue (stack %s)", stack=>{
  const act=setup(stack);
  if(stack) fireEvent.click(screen.getByRole("button",{name:/下一条，2 条/}));
  const first=screen.getByRole("button",{name:"下一条，拖动排序"});
  fireEvent.keyDown(first,{key:"ArrowUp"});
  expect(act).not.toHaveBeenCalled();
  fireEvent.keyDown(first,{key:"ArrowDown"});
  expect(act).toHaveBeenCalledWith({kind:"move",id:"a",to:1});
  const list=screen.getByRole("list");
  list.scrollTop=120;
  fireEvent.click(screen.getByTitle("移到下一条，不中断当前任务"));
  expect(act).toHaveBeenLastCalledWith({kind:"move",id:"b",to:0});
  expect(list.scrollTop).toBe(0);
});

it("returns focus to the queue after Escape",()=>{
  setup(true);
  const button=screen.getByRole("button",{name:/下一条，2 条，先做 这个/});
  fireEvent.click(button);
  fireEvent.keyDown(screen.getByTitle("移到下一条，不中断当前任务"),{key:"Escape"});
  expect(button.getAttribute("aria-expanded")).toBe("false");
  expect(document.activeElement).toBe(button);
});

it("shows why sending is suspended and respects IME composition",()=>{
  const act=setup(true,{editing:"b",draft:"编辑"});
  expect(screen.getByText("编辑中 · 暂停发送")).toBeTruthy();
  const field=screen.getByLabelText("编辑待发送消息");
  fireEvent.keyDown(field,{key:"Enter",isComposing:true});
  expect(act).not.toHaveBeenCalled();
  fireEvent.keyDown(field,{key:"Escape"});
  expect(act).toHaveBeenCalledWith({kind:"cancel",id:"b"});
});
