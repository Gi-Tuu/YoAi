import {afterEach,expect,it,vi} from "vitest";
import {cleanup,fireEvent,render,screen} from "@testing-library/react";
import {FloatingControls} from "../src/components/FloatingControls";
import {Notice} from "../src/components/Notice";

afterEach(cleanup);

it("filters a long picker and commits only one change",()=>{
  const change=vi.fn();
  render(<><FloatingControls/><select onChange={change}>{Array.from({length:14},(_,i)=><option key={i}>候选{i}</option>)}</select></>);
  const select=screen.getByRole("combobox") as HTMLSelectElement;
  fireEvent.mouseDown(select);
  const input=screen.getByLabelText("搜索选项");
  fireEvent.change(input,{target:{value:"候选12"}});
  fireEvent.keyDown(input,{key:"Enter"});
  expect(select.selectedIndex).toBe(12);
  fireEvent.mouseDown(select);
  fireEvent.keyDown(screen.getByLabelText("搜索选项"),{key:"Escape"});
  expect(change).toHaveBeenCalledTimes(1);
  expect(document.querySelector(".fc-panel")).toBeNull();
});

it("updates a notification in place and allows a new result after dismissal",()=>{
  const {rerender}=render(<Notice>正在连接</Notice>);
  const card=screen.getByRole("status");
  rerender(<Notice>连接成功</Notice>);
  expect(screen.getByRole("status")).toBe(card);
  expect(card.classList.contains("ok")).toBe(true);
  fireEvent.click(screen.getByLabelText("关闭提示"));
  rerender(<Notice>连接失败</Notice>);
  expect(screen.getByRole("alert").textContent).toContain("连接失败");
});
