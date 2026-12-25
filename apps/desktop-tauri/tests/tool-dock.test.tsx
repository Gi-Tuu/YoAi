/** 右侧工具方格回归：浏览器 / 终端 / 查看文件三格都能点开并可用。 */
import { describe, it, expect, vi, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn(async () => () => {}) }));

import {setNotesEnabled, migrateNotes} from "../src/lib/notesExtension";
import { ToolDock } from "../src/components/ToolDock";
import { ipc } from "../src/lib/ipc";
import type { RunState } from "../src/hooks/useTaskStream";
import type { FileTreeMsg } from "../src/types/ipc";

afterEach(() => { vi.restoreAllMocks(); localStorage.removeItem("yoai.workspace.v1"); });

const doneRun: RunState = {
  taskId: "t1", runId: "r1", input: "test", state: "done", detail: "",
  events: [{ seq: 0, name: "tool_result", data: { tool: "shell_run", result: "命令输出 ok" }, at: 0 }],
  thinking: "", finalText: "", approval: null,
  evidenceId: "", evidenceRecorded: false,
  fileChanges: [], startedAt: 0,
};

function tile(name: string): HTMLElement {
  const el = screen.getByText(name).closest("button");
  if (!el) throw new Error(`找不到方格：${name}`);
  return el;
}

describe("右侧工具方格", () => {
  it("工具和资料共用一列，终端悬停、固定后可正常执行", async () => {
    const onRunCommand = vi.fn((_command: string) => "r1");
    render(<ToolDock runs={new Map([["r1", doneRun]])} ready onRunCommand={onRunCommand} />);
    expect(tile("浏览器")).toBeTruthy();
    expect(tile("终端")).toBeTruthy();
    expect(tile("文件")).toBeTruthy();

    const terminalTile = tile("终端");
    expect(terminalTile.parentElement).toBe(tile("记忆").parentElement);
    fireEvent.pointerEnter(terminalTile);
    const preview = await screen.findByRole("region", { name: "终端" });
    fireEvent.pointerLeave(preview);
    await waitFor(() => expect(screen.queryByRole("region", { name: "终端" })).toBeNull());
    fireEvent.pointerEnter(tile("终端"));
    const pinned = await screen.findByRole("region", { name: "终端" });
    fireEvent.click(pinned);
    fireEvent.pointerLeave(pinned);
    expect(screen.getByRole("button", { name: "收起终端" })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("命令"), { target: { value: "dir" } });
    fireEvent.click(screen.getByRole("button", { name: "执行" }));

    expect(onRunCommand).toHaveBeenCalledTimes(1);
    const submitted = String(onRunCommand.mock.calls[0]?.[0] ?? "");
    expect(submitted).toContain("shell_run");
    expect(submitted).toContain("dir");
    expect(screen.getByText("命令输出 ok")).toBeTruthy();
    const input=screen.getByLabelText("命令") as HTMLInputElement;
    fireEvent.change(input,{target:{value:"草稿"}});
    fireEvent.keyDown(input,{key:"ArrowUp"});
    expect(input.value).toBe("dir");
    fireEvent.keyDown(input,{key:"ArrowDown"});
    expect(input.value).toBe("草稿");
    fireEvent.click(screen.getByTitle("填入输入框，不执行"));
    expect(input.value).toBe("dir");
    expect(onRunCommand).toHaveBeenCalledTimes(1);
    fireEvent.change(screen.getByLabelText("筛选命令与输出"),{target:{value:"none"}});
    expect(screen.queryByText("命令输出 ok")).toBeNull();
    fireEvent.change(screen.getByLabelText("筛选命令与输出"),{target:{value:"输出"}});
    onRunCommand.mockReturnValue("r2");
    fireEvent.click(screen.getByText("重新执行"));
    expect(onRunCommand).toHaveBeenCalledTimes(2);
    expect(onRunCommand.mock.calls[1]?.[0]).toEqual(submitted);
  });

  it("查看文件拉目录树，点文件显示内容预览", async () => {
    const listSpy = vi.spyOn(ipc, "listFiles").mockResolvedValue();
    const readSpy = vi.spyOn(ipc, "readFile").mockResolvedValue();
    render(<ToolDock runs={new Map()} ready onRunCommand={() => "r1"} />);

    fireEvent.click(tile("文件"));
    await waitFor(() => expect(listSpy).toHaveBeenCalledWith(""));

    const tree: FileTreeMsg = {
      v: 1, type: "file.tree", root: "/work", label: "工作区", path: "",
      entries: [{ name: "a.txt", path: "a.txt", is_dir: false }],
    };
    await act(async () => {
      ipc.inject(tree);
      await new Promise((r) => setTimeout(r, 50));
    });
    fireEvent.click(screen.getByText("a.txt"));
    expect(readSpy).toHaveBeenCalledWith("a.txt");

    await act(async () => {
      ipc.inject({ v: 1, type: "file.content", root: "/work", path: "a.txt",
        content: "文件内容", size: 4, truncated: false });
      await new Promise((r) => setTimeout(r, 50));
    });
    expect(screen.getByText("文件内容")).toBeTruthy();
    fireEvent.click(screen.getByTitle("增大字号"));
    expect(document.querySelector<HTMLElement>(".file-page")?.style.fontSize).toBe("15px");
    fireEvent.click(screen.getByTitle("自动换行"));
    expect(document.querySelector(".file-page")?.getAttribute("data-wrap")).toBe("false");
    fireEvent.click(screen.getByText("专注"));
    expect(document.querySelector(".tool-files")?.getAttribute("data-focus")).toBe("true");
    fireEvent.click(screen.getByTitle("关闭预览"));
    expect(document.querySelector(".file-page")).toBeNull();
  });

  it("浏览器内嵌网址，系统打开交给 runtime 校验", () => {
    const openSpy = vi.spyOn(ipc, "openExternal").mockResolvedValue();
    render(<ToolDock runs={new Map()} ready onRunCommand={() => "r1"} />);
    fireEvent.click(tile("浏览器"));
    fireEvent.change(screen.getByLabelText("网址"), {
      target: { value: "https://example.com" },
    });
    fireEvent.click(screen.getByRole("button", { name: "打开" }));
    expect(screen.getByTitle("内置浏览器").getAttribute("src")).toBe("https://example.com/");

    fireEvent.click(screen.getByRole("button", { name: "系统打开" }));
    expect(openSpy).toHaveBeenCalledWith("https://example.com/");
    const previous=screen.getByTitle("内置浏览器");
    fireEvent.click(screen.getByTitle("刷新网页"));
    expect(screen.getByTitle("内置浏览器")).not.toBe(previous);
    fireEvent.click(screen.getByLabelText("关闭标签"));
    expect(screen.queryByTitle("内置浏览器")).toBeNull();
    fireEvent.click(screen.getByText("恢复标签"));
    expect(screen.getByTitle("内置浏览器").getAttribute("src")).toBe("https://example.com/");
  });
});

it("分屏恢复、临时清场不卸载浏览器、重置清除布局", () => {
  const dock = <ToolDock runs={new Map()} ready onRunCommand={() => ""} />;
  const mounted = render(dock);
  fireEvent.click(tile("浏览器"));
  fireEvent.change(screen.getByLabelText("网址"), {target:{value:"https://example.com"}});
  fireEvent.click(screen.getByRole("button",{name:"打开"}));
  const frame = screen.getByTitle("内置浏览器");
  fireEvent.click(screen.getByTitle("右侧分屏"));
  fireEvent.click(screen.getByLabelText("隐藏窗口"));
  expect(screen.queryByRole("region",{name:"内置浏览器"})).toBeNull();
  fireEvent.click(screen.getByLabelText("恢复窗口"));
  expect(screen.getByTitle("内置浏览器")).toBe(frame);
  mounted.unmount();
  render(dock);
  expect(screen.getByTitle("退出分屏")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("工作区布局"));
  fireEvent.click(screen.getByLabelText("重置布局"));
  expect(screen.queryByRole("region",{name:"内置浏览器"})).toBeNull();
  expect(localStorage.getItem("yoai.workspace.v1")).toBe("[]");
});

it("右栏分屏共享宽度，调整高度后重载保留顺序和比例", () => {
  const dock = <ToolDock runs={new Map()} ready onRunCommand={() => ""} />;
  const mounted = render(dock);
  for (const name of ["浏览器","终端"]) {
    fireEvent.click(tile(name));
    fireEvent.click(screen.getByTitle("右侧分屏"));
  }
  const panel = (name:string) => screen.getByRole("region",{name});
  const browser = panel("内置浏览器"), terminal = panel("终端");
  expect(browser.style.width).toBe(terminal.style.width);
  const height = parseFloat(browser.style.height);
  fireEvent.keyDown(screen.getByRole("separator"),{key:"ArrowDown"});
  expect(parseFloat(browser.style.height)).toBe(height+12);
  expect(parseFloat(terminal.style.height)).toBe(height-12);
  fireEvent.click(browser);
  mounted.unmount();
  render(dock);
  expect(panel("内置浏览器").style.top).toBe("0px");
  expect(parseFloat(panel("终端").style.height)).toBe(height-12);
  fireEvent.click(screen.getByLabelText("收起终端"));
  expect(screen.queryByRole("separator")).toBeNull();
  expect(parseFloat(panel("内置浏览器").style.height)).toBeGreaterThan(height+12);
});

it("移除内置预设后仍能保存和恢复文件分屏",()=>{
  render(<ToolDock runs={new Map()} ready={false} onRunCommand={()=>""}/>);
  const toggle=()=>fireEvent.click(screen.getByLabelText("工作区布局"));
  toggle();
  for(const name of ["开发","调研","写作","自由"])expect(screen.queryByText(name)).toBeNull();
  toggle();
  fireEvent.click(tile("文件"),{shiftKey:true});
  toggle();
  fireEvent.change(screen.getByLabelText("布局名称"),{target:{value:"文件布局"}});
  fireEvent.click(screen.getByText("保存"));
  fireEvent.click(screen.getByLabelText("重置布局"));
  toggle();
  fireEvent.click(screen.getByText("文件布局"));
  expect(document.querySelector(".ws-panel[data-split=true] .tool-files")).toBeTruthy();
  expect(document.querySelector(".ws-panel .tool-terminal")).toBeNull();
  localStorage.removeItem("yoai.workspace.saved");
});

it("Shift 点工具直接分屏，再次操作退出，不重载浏览器",()=>{
  render(<ToolDock runs={new Map()} ready={false} onRunCommand={()=>""}/>);
  const browser=tile("浏览器");
  fireEvent.click(browser,{shiftKey:true});
  const frame=screen.getByTitle("内置浏览器");
  expect(frame.closest(".ws-panel")?.getAttribute("data-split")).toBe("true");
  fireEvent.click(tile("终端"),{shiftKey:true});
  expect(screen.getByRole("separator")).toBeTruthy();
  fireEvent.click(browser,{shiftKey:true});
  expect(screen.getByTitle("内置浏览器")).toBe(frame);
  expect(frame.closest(".ws-panel")?.getAttribute("data-split")).toBe("false");
  expect(screen.queryByRole("separator")).toBeNull();
});

it("从布局找回已隐藏的分屏并将它提到浮窗上层",()=>{
  render(<ToolDock runs={new Map()} ready={false} onRunCommand={()=>""}/>);
  fireEvent.click(tile("浏览器"),{shiftKey:true});
  fireEvent.click(tile("终端"));
  fireEvent.click(screen.getByLabelText("隐藏窗口"));
  fireEvent.click(screen.getByLabelText("工作区布局"));
  const list=screen.getByLabelText("已打开的窗口");
  const entry=Array.from(list.querySelectorAll("button")).find(b=>b.textContent?.includes("浏览器"))!;
  expect(entry.textContent).toContain("已隐藏");
  fireEvent.click(entry);
  const browser=screen.getByRole("region",{name:"内置浏览器"});
  const terminal=screen.getByRole("region",{name:"终端"});
  expect(+browser.style.zIndex).toBeGreaterThan(+terminal.style.zIndex);
  expect(browser.dataset.split).toBe("true");
  expect(screen.queryByLabelText("已打开的窗口")).toBeNull();
});

it("上下键能在工具间切换焦点而不打开窗口",()=>{
  render(<ToolDock runs={new Map()} ready={false} onRunCommand={()=>""}/>);
  const browser=tile("浏览器");
  fireEvent.keyDown(browser,{key:"ArrowDown"});
  expect(document.activeElement).toBe(screen.getByRole("button",{name:"终端"}));
  expect(document.querySelector(".ws-hint")?.textContent).toBe("终端");
  expect(document.querySelector(".ws-panel")).toBeNull();
});

it("移除自定义布局需确认，保留当前窗口和未保存的布局名",()=>{
  const key="yoai.workspace.saved";
  localStorage.setItem(key,JSON.stringify([{name:"小窗",windows:[],external:[]}]));
  try {
    render(<ToolDock runs={new Map()} ready={false} onRunCommand={()=>""}/>);
    fireEvent.click(tile("浏览器"));
    const frame=screen.getByTitle("内置浏览器");
    fireEvent.click(screen.getByLabelText("工作区布局"));
    const input=screen.getByLabelText("布局名称") as HTMLInputElement;
    fireEvent.change(input,{target:{value:"新排列"}});
    fireEvent.click(screen.getByLabelText("移除布局 小窗"));
    fireEvent.click(screen.getByText("取消"));
    expect(localStorage.getItem(key)).toContain("小窗");
    fireEvent.click(screen.getByLabelText("移除布局 小窗"));
    fireEvent.click(screen.getByText("确认移除"));
    expect(localStorage.getItem(key)).toBe("[]");
    expect(input.value).toBe("新排列");
    expect(screen.getByTitle("内置浏览器")).toBe(frame);
  } finally { localStorage.removeItem(key); }
});

it("布局写入失败时说明真实原因",()=>{
  render(<ToolDock runs={new Map()} ready={false} onRunCommand={()=>""}/>);
  fireEvent.click(screen.getByLabelText("工作区布局"));
  fireEvent.change(screen.getByLabelText("布局名称"),{target:{value:"工作"}});
  vi.spyOn(Storage.prototype,"setItem").mockImplementation(()=>{throw new Error("quota")});
  fireEvent.click(screen.getByText("保存"));
  expect(screen.getByRole("alert").textContent).toContain("无法保存布局");
  expect(screen.queryByText(/无法打开独立窗口/)).toBeNull();
});

it("工具箱可固定、取消固定和打开工具",()=>{
  render(<ToolDock runs={new Map()} ready={false} onRunCommand={()=>""}/>);
  expect(screen.queryByLabelText("隐藏窗口")).toBeNull();
  fireEvent.click(tile("工具箱"));
  expect(screen.queryByText("额度")).toBeNull();
  expect(screen.queryByLabelText("固定便利贴")).toBeNull();
  const button=screen.getByLabelText("固定备忘");
  fireEvent.click(button);
  expect(document.querySelector('[data-tile="wb-memos"]')).toBeTruthy();
  fireEvent.click(button);
  expect(document.querySelector('[data-tile="wb-memos"]')).toBeNull();
  fireEvent.click(document.querySelector('.desk-tools button[title^="运行命令"]')!);
  expect(screen.getByRole("region",{name:"终端"})).toBeTruthy();
  localStorage.removeItem("yoai.toolbox.pins");
});

it("旧布局中的便利贴保留启用，停用后旧布局不能重新拉起它",async()=>{
  const key="yoai.workspace.saved";
  const layout=[{name:"原有布局",external:[],windows:[{id:"wb-notes",width:340,height:360,left:0,top:0}]}];
  localStorage.setItem(key,JSON.stringify(layout));
  try{
    await migrateNotes();
    render(<ToolDock runs={new Map()} ready={false} onRunCommand={()=>""}/>);
    fireEvent.click(tile("工具箱"));
    expect(screen.getByLabelText("固定便利贴")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("工作区布局"));
    fireEvent.click(screen.getByText("原有布局"));
    expect(screen.getByRole("region",{name:"便利贴"})).toBeTruthy();
    await act(()=>setNotesEnabled(false));
    expect(screen.queryByRole("region",{name:"便利贴"})).toBeNull();
    fireEvent.click(screen.getByLabelText("工作区布局"));
    fireEvent.click(screen.getByText("原有布局"));
    expect(screen.queryByRole("region",{name:"便利贴"})).toBeNull();
    expect(localStorage.getItem(key)).toBe(JSON.stringify(layout));
  }finally{localStorage.removeItem(key);localStorage.removeItem("yoai.extension.notes")}
});
