/** 产物/改动卡片回归：图1产物列表、图2改动摘要 + 行级 diff 展开。 */
import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, act } from "@testing-library/react";
import { Artifacts, Changes, DeliveryContext, FileGroup, DeliveryPanel } from "../src/components/FileChanges";

const base = {
  id: "c1", at: "2026-11-25T00:00:00Z", session_id: "s1", project_id: "p1", run_id: "r1",
  path: "src/agent.py", action: "patch" as const, added: 2, removed: 1,
  diff: [
    { kind: "context" as const, text: "def f():", old_line: 1, new_line: 1 },
    { kind: "remove" as const, text: "    return 1", old_line: 2 },
    { kind: "add" as const, text: "    return 2", new_line: 2 },
    { kind: "add" as const, text: "    return 3", new_line: 3 },
  ],
};

describe("产物卡片", () => {
  it("新建文件显示为产物，带下载按钮", () => {
    render(<Artifacts records={[{ ...base, action: "create", after: "<html>game</html>" }]} />);
    expect(screen.getByText("agent.py")).toBeTruthy();
    expect(screen.getByTitle("下载产物")).toBeTruthy();
    expect(screen.getByText(/字符/)).toBeTruthy();
  });

  it("无产物时不渲染", () => {
    const { container } = render(<Artifacts records={[]} />);
    expect(container.innerHTML).toBe("");
  });
});

describe("改动摘要 + 行级 diff", () => {
  it("显示 N 个文件已修改 与 +X/-Y 汇总", () => {
    render(<Changes records={[base]} />);
    expect(screen.getByText("1 个文件已修改")).toBeTruthy();
    expect(screen.getByText("+2")).toBeTruthy();
    expect(screen.getByText("-1")).toBeTruthy();
  });

  it("点击文件行展开行级 diff（绿+红-）", () => {
    render(<Changes records={[base]} />);
    fireEvent.click(document.querySelector(".changes-head") as HTMLElement);
    fireEvent.click(document.querySelector(".change-row-head") as HTMLElement);
    expect(screen.getByText("src/agent.py")).toBeTruthy();
    expect(document.querySelectorAll(".diff-add").length).toBe(2);
    expect(document.querySelectorAll(".diff-remove").length).toBe(1);
    expect(screen.getByText(/return 2/)).toBeTruthy();
  });
});

describe("文件组",()=>{
  const product={...base,action:"create" as const,after:"<script>demo</script>"};
  const view={records:[product],session:base.session_id,name:"会话",run:base.run_id,motion:true};
  it("预览按纯文本呈现，撤销需要确认",()=>{
    const calls:string[]=[];
    render(<DeliveryContext.Provider value={{view,revert:(session,id)=>calls.push(session+id)}}>
      <FileGroup records={[product]}/>
    </DeliveryContext.Provider>);
    fireEvent.click(screen.getByText("agent.py"));
    expect(screen.getByText(product.after)).toBeTruthy();
    fireEvent.click(screen.getByTitle("撤销（删除这个新建文件）"));
    expect(calls).toHaveLength(0);
    fireEvent.click(screen.getByText("确认删除"));
    expect(calls).toEqual([base.session_id+base.id]);
  });
  it("切换会话后悬浮组只读",()=>{
    render(<DeliveryContext.Provider value={{view:{...view,readonly:true},revert:()=>{throw Error()}}}>
      <DeliveryPanel/>
    </DeliveryContext.Provider>);
    expect(screen.queryByTitle("撤销（删除这个新建文件）")).toBeNull();
    expect(screen.getByTitle("下载产物")).toBeTruthy();
  });
});

describe("对话内联差异",()=>{
  it("跟随新写入，结束后折叠，手动展开保留",()=>{
    vi.useFakeTimers();
    try{
      const other={...base,id:"c2",path:"web/index.tsx"};
      const show=(live:boolean,records= [base])=><FileGroup records={records} inline live={live}/>;
      const {rerender,container}=render(show(true));
      const toggle=(i:number)=>container.querySelectorAll(".ink-toggle")[i]!;
      expect(toggle(0).getAttribute("aria-expanded")).toBe("true");
      rerender(show(true,[base,other]));
      expect(toggle(0).getAttribute("aria-expanded")).toBe("false");
      fireEvent.click(toggle(0));
      rerender(show(false,[base,other]));
      act(()=>vi.advanceTimersByTime(2100));
      expect(toggle(0).getAttribute("aria-expanded")).toBe("true");
      expect(toggle(1).getAttribute("aria-expanded")).toBe("false");
      expect(container.querySelector("mark")?.textContent).toBe("1");
    }finally{vi.useRealTimers()}
  });
  it("文档、配置和未知类型按纯文本安全展示，支持上下文和对照",()=>{
    const records=["docs/test.md","ci/build.yaml","raw.data"].map(path=>({...base,id:path,path,
      diff:[...Array.from({length:35},(_,i)=>({kind:"context" as const,text:"context"+i,old_line:i+1,new_line:i+1})),
        {kind:"remove" as const,text:"a=123",old_line:36},{kind:"add" as const,text:"a=124<script>",new_line:36}]}));
    const {container}=render(<FileGroup records={records} inline/>);
    expect(container.querySelector(".ink-line")).toBeNull();
    fireEvent.click(screen.getByText("raw.data"));
    expect(screen.queryByText("context0")).toBeNull();
    fireEvent.click(screen.getByText(/展开省略/));
    expect(screen.getByText("context0")).toBeTruthy();
    fireEvent.click(screen.getByText("左右对照"));
    expect(screen.getByText("修改后")).toBeTruthy();
    expect(container.querySelector("script")).toBeNull();
    expect(container.textContent).toContain("<script>");
  });
});
