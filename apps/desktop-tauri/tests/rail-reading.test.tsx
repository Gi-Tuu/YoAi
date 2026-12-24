import {ipc} from "../src/lib/ipc";
import {fireEvent, render, screen, within} from "@testing-library/react";
import {afterEach, expect, it, vi} from "vitest";
import {ProjectPanel} from "../src/components/ProjectPanel";

const sessions=Array.from({length:30},(_,i)=>({id:String(i),name:"对话 "+i}));
const props={projects:[{id:"p",name:"北山",path:"D:/p",created_at:""}],
  sessions:[...sessions,{id:"a",name:"预算",project_id:"p"},{id:"b",name:"预算"}],
  currentSessionId:"29",ready:true,busy:false,onError:vi.fn()};
afterEach(()=>localStorage.removeItem("yoai-conversation-favorites"));

it("keeps the current session in a limited list and preserves older sessions after reopening a group",()=>{
  render(<ProjectPanel {...props} onSearch={vi.fn()}/>);
  const recent=within(screen.getByRole("region",{name:"普通会话"}));
  expect(recent.getAllByRole("listitem")).toHaveLength(13);
  expect(recent.getByText("对话 29").closest("button")?.getAttribute("aria-current")).toBe("true");
  fireEvent.click(recent.getByText(/更早的对话/));
  expect(recent.getByText("对话 19")).toBeTruthy();
  fireEvent.click(recent.getByText("最近对话"));
  expect(recent.queryByText("对话 19")).toBeNull();
  fireEvent.click(recent.getByText("最近对话"));
  expect(recent.getByText("对话 19")).toBeTruthy();
});

it("shows pinned session ownership and only offers global search",()=>{
  localStorage.setItem("yoai-conversation-favorites",'["s:a"]');
  const onSearch=vi.fn(),onPick=vi.fn();
  render(<ProjectPanel {...props} onPick={onPick} onSearch={onSearch}/>);
  expect(within(screen.getByRole("region",{name:"置顶"})).getByText("北山")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("全局搜索"));
  expect(onSearch).toHaveBeenCalledOnce();
  expect(screen.queryByLabelText("筛选侧边栏")).toBeNull();
  expect(onPick).not.toHaveBeenCalled();
  expect(screen.queryByRole("searchbox")).toBeNull();
});

it("project removal is cancellable and names the affected folder",()=>{
  const remove=vi.spyOn(ipc,"deleteProject").mockResolvedValue();
  try {
    render(<ProjectPanel {...props}/>);
    const ask=()=>{
      fireEvent.click(screen.getByLabelText("项目操作 北山"));
      fireEvent.click(screen.getByText("移除项目，保留会话"));
    };
    ask();
    const dialog=screen.getByRole("dialog",{name:"移除项目"});
    expect(dialog.textContent).toContain("D:/p");
    expect(document.activeElement).toBe(within(dialog).getByText("取消"));
    fireEvent.keyDown(dialog,{key:"Escape"});
    expect(remove).not.toHaveBeenCalled();
    ask();
    fireEvent.click(screen.getByText("确认移除"));
    expect(remove).toHaveBeenCalledWith("p");
  } finally { remove.mockRestore(); }
});
