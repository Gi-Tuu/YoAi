/** 回归：hello 后的 snapshot 必须驱动会话面板/输入区/侧栏。
 *  定位 GUI 中"ready 到了但快照没加载"的问题。 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, act, fireEvent } from "@testing-library/react";

const listeners: Set<(m: unknown) => void> = new Set();
vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(async (_ev: string, cb: (e: { payload: unknown }) => void) => {
    listeners.add((m) => cb({ payload: m }));
    return () => {};
  }),
}));

import App from "../src/App";
import type { SnapshotMsg } from "../src/types/ipc";

const snap: SnapshotMsg = {
  v: 1, type: "snapshot",
  sessions: [{ id: "s1", name: "测试会话" }],
  current_id: "s1",
  history: [],
  model: "spark-x2.6",
  facts: { "主题偏好": "深色" },
  goals: [],
  write_stats: { events: 2 },
  tools: [],
  thinking_log: [],
};

function emit(m: unknown) { for (const l of listeners) l(m); }

describe("App snapshot 消费", () => {
  beforeEach(() => { listeners.clear(); localStorage.clear(); });

  it("设置搜索不影响对话草稿，进出设置保留主题球",async()=>{
    render(<App/>);
    await waitFor(()=>expect(listeners.size).toBeGreaterThan(0));
    emit({v:1,type:"ready",tools:[],sessions:[],config:{}});
    emit(snap);
    const editor=await screen.findByRole("textbox",{name:"输入任务"});
    const sun=document.querySelector(".horizon-disc");
    const gear=screen.getByRole("button",{name:"设置"});
    expect(sun).toBeTruthy();
    const draft="尚未发送的草稿";
    editor.textContent=draft;
    fireEvent.input(editor);
    fireEvent.click(gear);
    expect(screen.getByRole("button",{name:"返回应用"})).toBe(gear);
    expect(document.querySelectorAll(".horizon-disc")).toHaveLength(1);
    expect(document.querySelector(".horizon-disc")).toBe(sun);
    const search=screen.getByLabelText("搜索设置");
    fireEvent.change(search,{target:{value:"有点卡"}});
    expect(screen.getByText("对话动效")).toBeTruthy();
    fireEvent.keyDown(window,{key:"Escape"});
    expect((search as HTMLInputElement).value).toBe("");
    expect(document.querySelector(".user-turn")).toBeNull();
    fireEvent.click(screen.getByRole("button",{name:"返回应用"}));
    expect(document.querySelector(".horizon-disc")).toBe(sun);
    expect(editor.textContent).toBe(draft);
  });

  it("统一界面默认隐藏工具，图钉跨重启生效",()=>{
    const app=render(<App/>);
    expect(screen.queryByRole("group",{name:"界面模式"})).toBeNull();
    fireEvent.click(screen.getByRole("button",{name:"今日概览"}));
    expect(screen.getByRole("main",{name:"今日概览"}).textContent).toContain("业务任务");
    fireEvent.click(screen.getByRole("button",{name:"← 返回对话"}));
    const dock=()=>document.querySelector(".ws-dock")!.getAttribute("data-visible");
    expect(dock()).toBe("false");
    fireEvent.pointerOver(screen.getByRole("button",{name:"工作工具栏"}));
    expect(dock()).toBe("true");
    fireEvent.click(screen.getByRole("button",{name:"固定工具栏"}));
    app.unmount();
    render(<App/>);
    expect(dock()).toBe("true");
    fireEvent.click(screen.getByRole("button",{name:"取消固定工具栏"}));
    expect(dock()).toBe("false");
  });

  it("合并两边的固定项，旧入口不重复恢复",()=>{
    localStorage.setItem("yoai-calm-pins",'["usage","model","unknown"]');
    localStorage.setItem("yoai-sidebar-links",'["model","skill"]');
    localStorage.setItem("yoai-sidebar-links-version","3");
    localStorage.setItem("yoai.toolbox.pins",'{"calm":["files"],"pro":["files","terminal"]}');
    const app=render(<App/>);
    expect(localStorage.getItem("yoai-sidebar-links")).toBe('["usage","model","skill"]');
    expect(localStorage.getItem("yoai.toolbox.pins")).toBe('["files","terminal"]');
    app.unmount();
    localStorage.setItem("yoai-sidebar-links",'["skill"]');
    render(<App/>);
    expect(localStorage.getItem("yoai-sidebar-links")).toBe('["skill"]');
  });

  it("在右侧提示正在使用的浏览器和待审批事项",async()=>{
    render(<App/>);
    await waitFor(()=>expect(listeners.size).toBeGreaterThan(0));
    const base={v:1,task_id:"simple",run_id:"simple"};
    emit(snap);
    emit({...base,type:"status",state:"running",seq:0});
    emit({...base,type:"event",seq:1,event:"tool_call",data:{tool:"browser_open"}});
    await waitFor(()=>expect(document.querySelector('[data-tile="browser"][data-working=true]')?.textContent).toBe("浏览器"));
    emit({...base,type:"approval.request",seq:2,tool:"browser_open",question:"是否继续？",detail:"测试"});
    await waitFor(()=>expect(document.querySelector(".edge-activity")?.textContent).toBe("待审批"));
    expect(document.querySelector(".permit")).toBeTruthy();
  });

  it("新对话和按顺序固定的快捷入口，重开后保留并过滤无效项",()=>{
    localStorage.setItem("yoai-display-mode","pro");
    const app=render(<App/>);
    const entries=()=>Array.from(document.querySelectorAll<HTMLElement>(".toc .rail-link[data-page]"),b=>b.dataset.page);
    const base=["chat","galaxy","knowledge","business","canvas","schedule","comms"];
    expect(entries()).toEqual(base);
    fireEvent.click(screen.getByRole("button",{name:"设置"}));
    fireEvent.click(screen.getByText(/添加入口/));
    fireEvent.click(screen.getByLabelText("固定技能"));
    fireEvent.click(screen.getByLabelText("固定模型"));
    fireEvent.click(screen.getByRole("button",{name:"返回应用"}));
    expect(entries()).toEqual([...base,"skill","model"]);
    expect(JSON.parse(localStorage.getItem("yoai-sidebar-links")!)).toEqual(["galaxy","knowledge","business","canvas","schedule","comms","skill","model"]);
    app.unmount();
    localStorage.setItem("yoai-sidebar-pins",JSON.stringify(["skill","chat","old","skill","model"]));
    render(<App/>);
    expect(entries()).toEqual([...base,"skill","model"]);
    fireEvent.click(screen.getByRole("button",{name:"设置"}));
    fireEvent.click(screen.getByLabelText("固定技能"));
    fireEvent.keyDown(window,{key:"Escape"});
    expect(entries()).toEqual([...base,"model"]);
  });

  it("老版本保存的侧栏顺序会自动补入业务入口，且只迁移一次",()=>{
    localStorage.setItem("yoai-display-mode","pro");
    localStorage.setItem("yoai-sidebar-links",JSON.stringify(["galaxy","knowledge","schedule","comms"]));
    const first=render(<App/>);
    const entries=()=>Array.from(document.querySelectorAll<HTMLElement>(".toc .rail-link[data-page]"),b=>b.dataset.page);
    expect(entries()).toEqual(["chat","galaxy","knowledge","business","canvas","schedule","comms"]);
    expect(JSON.parse(localStorage.getItem("yoai-sidebar-links")!)).toContain("business");
    first.unmount();
    localStorage.setItem("yoai-sidebar-links",JSON.stringify(["galaxy","schedule","comms"]));
    render(<App/>);
    expect(entries()).toEqual(["chat","galaxy","schedule","comms"]);
  });

  it("只有右侧工作面板放大盖住对话时才出现精简悬浮输入条，其他页面不出现", async () => {
    const { invoke } = await import("@tauri-apps/api/core");
    const inv = vi.mocked(invoke);
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    emit({ v: 1, type: "ready", tools: [], sessions: [], config: {} });
    emit(snap);
    await waitFor(() => expect(document.querySelector(".boot-bar")).toBeNull());
    expect(screen.queryByRole("textbox", { name: "快速输入任务" })).toBeNull();

    // 星球/定时/通讯页面不显示悬浮输入条
    fireEvent.click(screen.getByRole("button",{name:"今日概览"}));
    fireEvent.click(screen.getByRole("button",{name:/定时任务/}));
    expect(screen.queryByRole("textbox", { name: "快速输入任务" })).toBeNull();
    expect(screen.getByRole("button", { name: "← 返回今日概览" })).toBeTruthy();
    fireEvent.mouseUp(window,{button:3});
    expect(screen.getByRole("main",{name:"今日概览"})).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "← 返回对话" }));

    const main = await screen.findByRole("textbox", { name: "输入任务" });
    main.textContent = "还没写完的草稿";
    fireEvent.input(main);
    fireEvent.click(document.querySelector('[data-tile="memoryHub"]')!);
    expect(screen.queryByRole("textbox", { name: "快速输入任务" })).toBeNull();
    fireEvent.click(screen.getByTitle("放大"));

    const mini = await screen.findByRole("textbox", { name: "快速输入任务" }) as HTMLTextAreaElement;
    expect(mini.value).toBe("还没写完的草稿");
    fireEvent.change(mini, { target: { value: "在放大面板时发布任务" } });
    inv.mockClear();
    fireEvent.keyDown(mini, { key: "Enter" });
    await waitFor(() => expect(inv.mock.calls.some((call) =>
      JSON.stringify(call).includes("task.start") && JSON.stringify(call).includes("在放大面板时发布任务"))).toBe(true));
    expect(mini.value).toBe("");

    fireEvent.change(mini, { target: { value: "第二段草稿" } });
    fireEvent.click(screen.getByTitle("还原"));
    await waitFor(() => expect(screen.queryByRole("textbox", { name: "快速输入任务" })).toBeNull());
    expect(screen.getByRole("textbox", { name: "输入任务" }).textContent).toBe("第二段草稿");
  });

  it("目录题头只展示品牌图标和本地时钟", () => {
    const { container } = render(<App />);
    const header = container.querySelector(".toc-masthead")!;
    expect(header.querySelector("img")?.alt).toBe("YoAi");
    expect(header.textContent?.trim()).toMatch(/^\d{2}:\d{2}:\d{2}$/);
  });

  it.each(["failed", "cancelled"])("任务 %s 无定稿时也自动收起，支持回看", async state => {
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    const base = { v: 1, task_id: "interrupt", run_id: "interrupt-" + state };
    emit(snap);
    emit({ ...base, type: "status", state: "running", seq: 0 });
    emit({ ...base, type: "event", event: "tool_call", seq: 1, data: { tool: "file_read" } });
    const expanded=await screen.findByRole("button",{name:/执行过程.*1 步/});
    expect(expanded.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(expanded);
    const summary=await screen.findByRole("button",{name:/阅读中 · 1 步/});
    expect(screen.queryByText(/调用工具 读取文件/)).toBeNull();
    fireEvent.click(summary);
    expect(await screen.findByText(/调用工具 读取文件/)).toBeTruthy();
    emit({ ...base, type: "status", state, seq: 2 });
    const closed = await screen.findByRole("button", { name: /用时/ });
    expect(screen.queryByText(/调用工具 读取文件/)).toBeNull();
    fireEvent.click(closed);
    expect(screen.getByText(/调用工具 读取文件/)).toBeTruthy();
  });

  it("执行期间只显示进度，定稿一次排版并保留代码高亮", async () => {
    localStorage.setItem("yoai-display-mode","pro");
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    const base = { v: 1, task_id: "text-task", run_id: "text-run" };
    emit(snap);
    emit({ ...base, type: "status", state: "running", seq: 0 });
    emit({ ...base, type: "event", event: "delta", seq: 1, data: { text: "未完成草稿" } });
    emit({ ...base, type: "event", event: "model_message", seq: 2, data: { text: "过程中的模型正文" } });
    emit({ ...base, type: "event", event: "tool_call", seq: 3, data: { tool: "list_tools" } });
    emit({ ...base, type: "event", event: "thinking", seq: 4, data: { text: "内部思考" } });
    emit({ ...base, type: "event", event: "delta", seq: 5, data: { round: 1, text: "我先" } });
    emit({ ...base, type: "event", event: "delta", seq: 6, data: { round: 1, text: "读取文件。" } });
    emit({ ...base, type: "event", event: "tool_call", seq: 7, data: { tool: "file_read" } });
    expect(await screen.findByText("我先读取文件。")).toBeTruthy();
    expect(screen.getByText(/查看可用工具/)).toBeTruthy();
    expect(screen.queryByText(/内部思考/)).toBeNull();
    expect(document.body.textContent).not.toMatch(/未完成草稿|过程中的模型正文/);
    expect(document.querySelector(".final-answer")).toBeNull();
    emit({ ...base, type: "final", seq: 8, text: "**已完成**\n\n~~~js\nconst a = 42;\n~~~" });
    emit({ ...base, type: "status", state: "done", seq: 9 });
    const elapsed = await screen.findByRole("button", { name: /用时/ });
    expect(screen.queryByText("我先读取文件。")).toBeNull();
    fireEvent.click(elapsed);
    expect(screen.getByText("我先读取文件。")).toBeTruthy();
    expect(screen.queryByText(/内部思考/)).toBeNull();
    expect((await screen.findByText("已完成")).tagName).toBe("STRONG");
    expect(document.querySelector("pre code")?.textContent?.trim()).toBe("const a = 42;");
    expect(document.querySelector("pre .hljs-keyword")).toBeTruthy();
    expect(document.querySelectorAll(".chat-run .message-actions")).toHaveLength(1);
  });

  it.each(["", "Plan", "Goal"])("仅最新气泡可编辑、撤回，同文重发后按新索引合并快照 %s", async mode => {
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    const history = [
      { idx: 3, role: "user", text: "重复提问" },
      { idx: 4, role: "assistant", text: "旧回答" },
    ];
    emit({ v: 1, type: "ready", tools: [], sessions: [], config: {} });
    emit({ ...snap, history });
    await screen.findByText("旧回答");
    const editor = screen.getByRole("textbox", { name: "输入任务" });
    editor.textContent = "重复提问";
    fireEvent.input(editor);
    fireEvent.keyDown(editor, { key: "Enter" });
    const turn = document.querySelector<HTMLElement>("[data-turn]")!;
    expect(turn).toBeTruthy();
    expect(document.querySelector(".work-scene")).toBeTruthy();
    expect(screen.queryByText("撤回")).toBeNull();
    const run_id = turn.dataset.turn;
    emit({ v: 1, type: "status", run_id, task_id: "test", state: "done", seq: 1 });
    const text = mode ? `【当前处于 ${mode} 模式】\n说明\n\n用户请求：\n重复提问` : "重复提问";
    emit({ ...snap, history: [...history, { idx: 7, role: "user", text }] });
    await waitFor(() => expect(turn.contains(screen.getByText("撤回"))).toBe(true));
    expect(turn.contains(screen.getByText("编辑"))).toBe(true);
    expect(screen.getAllByText("重复提问")).toHaveLength(2);
    expect(document.querySelector('.work-scene[data-ending="true"]')).toBeTruthy();
    emit({ ...snap, history });
    emit({ v: 1, type: "message.updated", kind: "retract", index: 7 });
    await waitFor(() => expect(document.querySelector("[data-turn]")).toBeNull());
    expect(screen.getByText("重复提问")).toBeTruthy();
    expect(screen.getByText("撤回")).toBeTruthy();
  });

  it("历史消息仅最新一条 AI 回复显示重新生成", async () => {
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    emit({ v: 1, type: "ready", tools: [], sessions: [], config: {} });
    emit({ ...snap, history: [
      { idx: 1, role: "user", text: "问一" },
      { idx: 2, role: "assistant", text: "答一" },
      { idx: 3, role: "user", text: "问二" },
      { idx: 4, role: "assistant", text: "答二" },
    ] });
    await screen.findByText("答二");
    const buttons = screen.getAllByText("重新生成");
    expect(buttons).toHaveLength(1);
    expect(buttons[0]?.closest(".chat-run")?.textContent).toContain("答二");
  });

  it("队列移到分屏后可插队、暂停、编辑，恢复时只发送新的第一条", async () => {
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    emit({ v:1,type:"ready",tools:[],sessions:[],config:{} });
    emit(snap);
    await waitFor(()=>expect(document.querySelector(".boot-bar")).toBeNull());
    const editor=screen.getByRole("textbox",{name:"输入任务"});
    const send=(text:string)=>{ editor.textContent=text; fireEvent.input(editor); fireEvent.keyDown(editor,{key:"Enter"}); };
    send("执行中");
    const run=document.querySelector<HTMLElement>("[data-turn]")!.dataset.turn!;
    emit({v:1,type:"status",task_id:"t",run_id:run,state:"running",seq:0});
    await screen.findByRole("button",{name:"停止"});
    send("等一等");send("先做这个");
    fireEvent.click(screen.getByTitle("展开为浮窗"));
    fireEvent.click(screen.getByTitle("右侧分屏"));
    expect(document.querySelector(".ws-panel[data-split=true] .queue-tabs")).toBeTruthy();
    fireEvent.click(screen.getByTitle("移到下一条，不中断当前任务"));
    fireEvent.click(screen.getByTitle("暂停队列"));
    fireEvent.doubleClick(screen.getByText("先做这个"));
    fireEvent.change(screen.getByLabelText("编辑待发送消息"),{target:{value:"改后优先"}});
    emit({v:1,type:"status",task_id:"t",run_id:run,state:"done",seq:1});
    await screen.findByRole("button",{name:"发送"});
    fireEvent.click(screen.getByText("保存"));
    expect(document.querySelectorAll("[data-turn]").length).toBe(1);
    fireEvent.click(screen.getByTitle("继续发送"));
    await waitFor(()=>expect(document.querySelectorAll("[data-turn]").length).toBe(2));
    expect(document.querySelectorAll(".user-msg")[1]?.textContent).toContain("改后优先");
    expect(screen.getByText("等一等")).toBeTruthy();
  });

  it("运行中继续发送显示为待发送页签，支持删除/编辑并在结束后自动发送", async () => {
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    emit({ v: 1, type: "ready", tools: [], sessions: [], config: {} });
    emit(snap);
    await waitFor(() => expect(document.querySelector(".boot-bar")).toBeNull());
    const editor = screen.getByRole("textbox", { name: "输入任务" });
    editor.textContent = "第一问";
    fireEvent.input(editor);
    fireEvent.keyDown(editor, { key: "Enter" });
    await waitFor(() => expect(document.querySelectorAll("[data-turn]")).toHaveLength(1));
    const run1 = document.querySelector<HTMLElement>("[data-turn]")!.dataset.turn!;
    emit({ v: 1, type: "status", task_id: "t1", run_id: run1, state: "running", seq: 0 });
    expect(await screen.findByRole("button", { name: "停止" })).toBeTruthy();

    editor.textContent = "第二问";
    fireEvent.input(editor);
    fireEvent.keyDown(editor, { key: "Enter" });
    await screen.findByText("第二问");
    expect(document.querySelectorAll("[data-turn]")).toHaveLength(1);
    expect(document.querySelector(".queue-tab")).toBeTruthy();
    expect(screen.getByText("删除")).toBeTruthy();
    expect(screen.getByText("编辑")).toBeTruthy();
    expect(screen.getByText("立马发送")).toBeTruthy();

    editor.textContent = "第三问";
    fireEvent.input(editor);
    fireEvent.keyDown(editor, { key: "Enter" });
    await screen.findByText("第三问");
    expect(document.querySelectorAll(".queue-tab")).toHaveLength(2);
    fireEvent.click(screen.getAllByText("删除")[0]!);
    await waitFor(() => expect(screen.queryByText("第二问")).toBeNull());
    expect(screen.getByText("第三问")).toBeTruthy();

    fireEvent.click(screen.getByText("编辑"));
    const editBox = screen.getByLabelText("编辑待发送消息") as HTMLInputElement;
    expect(editBox.value).toBe("第三问");
    fireEvent.change(editBox, { target: { value: "第三问改" } });
    fireEvent.click(screen.getByText("保存"));
    expect(screen.getByText("第三问改")).toBeTruthy();

    emit({ v: 1, type: "final", task_id: "t1", run_id: run1, seq: 1, text: "答一" });
    emit({ v: 1, type: "status", task_id: "t1", run_id: run1, state: "done", seq: 2 });
    await waitFor(() => expect(document.querySelectorAll("[data-turn]")).toHaveLength(2));
    await waitFor(() => expect(document.querySelector(".queue-tabs")).toBeNull());
    const run2 = document.querySelectorAll<HTMLElement>("[data-turn]")[1]!.dataset.turn!;
    emit({ v: 1, type: "status", task_id: "t2", run_id: run2, state: "running", seq: 0 });
    emit({ v: 1, type: "final", task_id: "t2", run_id: run2, seq: 1, text: "答改" });
    emit({ v: 1, type: "status", task_id: "t2", run_id: run2, state: "done", seq: 2 });
    await screen.findByText("答改");
  });

  it("排队消息会等上一条回复的揭字动画播完再发出", async () => {
    const cw = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientWidth");
    const rgb = Object.getOwnPropertyDescriptor(Range.prototype, "getBoundingClientRect");
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => 320 });
    Object.defineProperty(Range.prototype, "getBoundingClientRect", {
      configurable: true,
      value: () => ({ right: 10, left: 0, top: 0, bottom: 10, width: 10, height: 10, x: 0, y: 0, toJSON: () => ({}) }),
    });
    try {
      render(<App />);
      await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
      emit({ v: 1, type: "ready", tools: [], sessions: [], config: {} });
      emit(snap);
      await waitFor(() => expect(document.querySelector(".boot-bar")).toBeNull());
      const editor = screen.getByRole("textbox", { name: "输入任务" });
      editor.textContent = "第一问";
      fireEvent.input(editor);
      fireEvent.keyDown(editor, { key: "Enter" });
      await waitFor(() => expect(document.querySelectorAll("[data-turn]")).toHaveLength(1));
      const run1 = document.querySelector<HTMLElement>("[data-turn]")!.dataset.turn!;
      emit({ v: 1, type: "status", task_id: "t1", run_id: run1, state: "running", seq: 0 });
      editor.textContent = "第二问";
      fireEvent.input(editor);
      fireEvent.keyDown(editor, { key: "Enter" });
      await screen.findByText("第二问");
      expect(document.querySelector(".queue-tab")).toBeTruthy();

      emit({ v: 1, type: "final", task_id: "t1", run_id: run1, seq: 1, text: "答一" });
      emit({ v: 1, type: "status", task_id: "t1", run_id: run1, state: "done", seq: 2 });
      await act(async () => { await new Promise(r => setTimeout(r, 20)); });
      // 上一条还在播揭字动画，队列不能抢跑
      expect(document.querySelector(".final-answer")?.getAttribute("data-revealing")).toBe("true");
      expect(document.querySelectorAll("[data-turn]")).toHaveLength(1);
      expect(document.querySelector(".queue-tab")).toBeTruthy();

      fireEvent.click(document.querySelector(".final-answer")!);
      await waitFor(() => expect(document.querySelectorAll("[data-turn]")).toHaveLength(2));
      await waitFor(() => expect(document.querySelector(".queue-tabs")).toBeNull());
    } finally {
      if (cw) Object.defineProperty(HTMLElement.prototype, "clientWidth", cw);
      else delete (HTMLElement.prototype as { clientWidth?: number }).clientWidth;
      if (rgb) Object.defineProperty(Range.prototype, "getBoundingClientRect", rgb);
      else delete (Range.prototype as { getBoundingClientRect?: unknown }).getBoundingClientRect;
    }
  });

  it("暗色：柔光三角切黑洞，排队提交触发短暂加速，完成后爆炸重组三角", async () => {
    localStorage.setItem("yoai-theme", "dark");
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    emit({ v: 1, type: "ready", tools: [], sessions: [], config: {} });
    emit(snap);
    await waitFor(() => expect(document.querySelector(".boot-bar")).toBeNull());
    expect(document.querySelector(".send-art-dark")).toBeTruthy();
    const editor = screen.getByRole("textbox", { name: "输入任务" });
    editor.textContent = "第一问";
    fireEvent.input(editor);
    fireEvent.keyDown(editor, { key: "Enter" });
    await waitFor(() => expect(document.querySelectorAll("[data-turn]")).toHaveLength(1));
    const run1 = document.querySelector<HTMLElement>("[data-turn]")!.dataset.turn!;
    emit({ v: 1, type: "status", task_id: "t1", run_id: run1, state: "running", seq: 0 });
    await screen.findByRole("button", { name: "停止" });
    expect(document.querySelector(".enter-art-dark")).toBeTruthy();
    await waitFor(() => expect(document.querySelector(".blackhole-art")).toBeTruthy(), { timeout: 1200 });
    expect(document.querySelector(".bh-halo")).toBeTruthy();

    const outline=document.querySelector(".blackhole-art polygon");
    expect(document.querySelector(".send-dark-stars")).toBeTruthy();
    const inv=vi.mocked((await import("@tauri-apps/api/core")).invoke);
    const before=inv.mock.calls.length;
    editor.textContent = "排队一问";
    fireEvent.input(editor);
    fireEvent.click(screen.getByRole("button",{name:"加入待发送队列"}));
    expect(screen.getByText("排队一问")).toBeTruthy();
    expect(inv.mock.calls.slice(before).some(call=>JSON.stringify(call).includes("task.cancel"))).toBe(false);
    expect(document.querySelector(".blackhole-art polygon")).toBe(outline);
    expect(screen.queryByRole("button", { name: "发送" })).toBeNull();
    await waitFor(() => expect(document.querySelector(".bh-burst-layer")).toBeTruthy());
    expect(document.querySelector(".action-square.stop")?.classList.contains("is-burst")).toBe(true);
    await waitFor(() => expect(document.querySelector(".bh-burst-layer")).toBeNull(), { timeout: 1500 });

    emit({ v: 1, type: "final", task_id: "t1", run_id: run1, seq: 1, text: "答一" });
    emit({ v: 1, type: "status", task_id: "t1", run_id: run1, state: "done", seq: 2 });
    await waitFor(() => expect(document.querySelector(".finish-art-dark")).toBeTruthy());
    const sparks=document.querySelector(".nova-sparks path")!;
    const first=sparks.getAttribute("d");
    expect(first?.split("M")).toHaveLength(33);
    await waitFor(()=>expect(sparks.getAttribute("d")).not.toBe(first));
    await waitFor(() => expect(document.querySelector(".send-art-dark")).toBeTruthy(), { timeout: 2100 });
    expect(document.querySelector(".finish-art-dark")).toBeNull();
  });

  it("亮色：三角形变为朱日，追加时墨环加速，完成后复原", async () => {
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    emit({ v: 1, type: "ready", tools: [], sessions: [], config: {} });
    emit(snap);
    await waitFor(() => expect(document.querySelector(".boot-bar")).toBeNull());
    expect(document.querySelector(".send-art-light")).toBeTruthy();
    const editor = screen.getByRole("textbox", { name: "输入任务" });
    editor.textContent = "第一问";
    fireEvent.input(editor);
    fireEvent.keyDown(editor, { key: "Enter" });
    await waitFor(() => expect(document.querySelectorAll("[data-turn]")).toHaveLength(1));
    const run1 = document.querySelector<HTMLElement>("[data-turn]")!.dataset.turn!;
    emit({ v: 1, type: "status", task_id: "t1", run_id: run1, state: "running", seq: 0 });
    await screen.findByRole("button", { name: "停止" });
    expect(document.querySelector(".enter-art-light")).toBeTruthy();
    await waitFor(() => expect(document.querySelector(".ink-sun-art")).toBeTruthy(), { timeout: 1200 });
    expect(document.querySelector(".ink-orbit")).toBeTruthy();

    editor.textContent = "排队一问";
    fireEvent.input(editor);
    fireEvent.keyDown(editor, { key: "Enter" });
    expect(screen.queryByRole("button", { name: "发送" })).toBeNull();
    await waitFor(() => expect(document.querySelector(".sun-burst-layer")).toBeTruthy());
    expect(document.querySelector(".action-square.stop")?.classList.contains("is-burst")).toBe(true);

    emit({ v: 1, type: "final", task_id: "t1", run_id: run1, seq: 1, text: "答一" });
    emit({ v: 1, type: "status", task_id: "t1", run_id: run1, state: "done", seq: 2 });
    await waitFor(() => expect(document.querySelector(".finish-art-light")).toBeTruthy());
    expect(document.querySelector(".finish-ink-dot")).toBeTruthy();
    await waitFor(() => expect(document.querySelector(".send-art-light")).toBeTruthy(), { timeout: 1600 });
    expect(document.querySelector(".finish-art-light")).toBeNull();
  });

  it("待发送页签的立马发送会取消当前任务并立即发出", async () => {
    const { invoke } = await import("@tauri-apps/api/core");
    const inv = vi.mocked(invoke);
    inv.mockClear();
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    emit({ v: 1, type: "ready", tools: [], sessions: [], config: {} });
    emit(snap);
    await waitFor(() => expect(document.querySelector(".boot-bar")).toBeNull());
    const editor = screen.getByRole("textbox", { name: "输入任务" });
    editor.textContent = "旧任务";
    fireEvent.input(editor);
    fireEvent.keyDown(editor, { key: "Enter" });
    await waitFor(() => expect(document.querySelectorAll("[data-turn]")).toHaveLength(1));
    const run1 = document.querySelector<HTMLElement>("[data-turn]")!.dataset.turn!;
    emit({ v: 1, type: "status", task_id: "t1", run_id: run1, state: "running", seq: 0 });
    await screen.findByRole("button", { name: "停止" });
    editor.textContent = "插队消息";
    fireEvent.input(editor);
    fireEvent.keyDown(editor, { key: "Enter" });
    await screen.findByText("插队消息");
    fireEvent.click(screen.getByText("立马发送"));
    await waitFor(() => expect(document.querySelectorAll("[data-turn]")).toHaveLength(2));
    expect(document.querySelector(".queue-tabs")).toBeNull();
    await waitFor(() => {
      const types = inv.mock.calls.map((call) => {
        try { return JSON.parse(String((call[1] as { json?: string })?.json ?? "{}")).type; }
        catch { return ""; }
      });
      expect(types).toContain("task.cancel");
    });
  });

  it("从会话菜单分享只预览目标会话，等待正确快照",async()=>{
    Object.assign(HTMLDialogElement.prototype,{showModal(){},close(){}});
    render(<App/>);
    await waitFor(()=>expect(listeners.size).toBeGreaterThan(0));
    const sessions=[...snap.sessions,{id:"s2",name:"另一个会话"}];
    await act(async()=>{
      emit({v:1,type:"ready",protocol:1,python:"3.13",tools:[],sessions:[],config:{}});
      emit({...snap,sessions,history:[{role:"user",text:"不应出现在预览"}]});
    });
    const target=await screen.findByRole("button",{name:"会话操作 另一个会话"});
    fireEvent.contextMenu(target.closest("li")!);
    fireEvent.click(await screen.findByText("分享会话"));
    expect(document.querySelector(".folio-modal")).toBeNull();
    await act(async()=>emit({...snap,sessions,current_id:"s2",history:[{role:"user",text:"目标会话内容"}]}));
    await waitFor(()=>expect(document.querySelector(".folio-modal")?.textContent).toContain("目标会话内容"));
    expect(document.querySelector(".folio-modal")?.textContent).not.toContain("不应出现在预览");
  });

  it("收到 ready + snapshot 后显示会话、输入区和事实", async () => {
    render(<App />);
    // 等 useEffect 注册 listener（listen 是异步 mock）
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    // 模拟 runtime 回复
    await act(async () => {
      emit({ v: 1, type: "ready", protocol: 1, python: "3.13", tools: [], sessions: [], config: {} });
      emit(snap);
      await new Promise((r) => setTimeout(r, 50));  // 等 requestAnimationFrame 批量 flush
    });

    const sessions = await screen.findByRole("region", { name: "会话" });
    expect(sessions.querySelector('[aria-current="true"]')?.textContent).toContain("测试会话");
    fireEvent.click(screen.getByRole("button",{name:"会话操作 测试会话"}));
    expect(screen.getByRole("button", { name: "重命名" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "删除会话" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button",{name:"置顶"}));
    expect(screen.getByRole("region",{name:"置顶"}).textContent).toContain("测试会话");
    fireEvent.click(screen.getByLabelText("会话操作 测试会话"));
    fireEvent.click(screen.getByRole("button",{name:"取消置顶"}));
    expect(screen.queryByText(/模型 · spark-x2\.6/)).toBeNull();
    expect(screen.queryByText("就绪")).toBeNull();
    expect(screen.queryByText("我的对话")).toBeNull();
    expect(screen.getByRole("button",{name:"新对话"})).toBeTruthy();
    const orb = screen.getByRole("button", { name: "进入悬浮窗" });
    expect(orb.closest(".window-controls")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "悬浮窗" })).toBeNull();
    const colophon = document.querySelector(".toc-colophon")!;
    expect(colophon.querySelector("button.ink-sun")).toBeTruthy();
    expect(colophon.textContent?.trim()).toBe("");
    const sun = screen.getByRole("button", { name: "切换到深色主题" });
    fireEvent.click(sun);
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(screen.getByRole("button", { name: "切换到浅色主题" })).toBeTruthy();
    const input = screen.getByRole("textbox", { name: "输入任务" });
    const tabs = screen.getByRole("group", { name: "输入区工具" });
    expect([...tabs.querySelectorAll("button")].map((b) => b.textContent))
      .toEqual(["＋ 附件", "指令 /", "放开写入 · 已关闭（仅当前会话生效）", "临时问"]);
    const contextBar = screen.getByRole("button", { name: /上下文/ });
    expect(contextBar.closest(".composer")).toBe(input.closest(".composer"));
    expect(screen.queryByRole("dialog", { name: "选择模型" })).toBeNull();
    fireEvent.click(contextBar);
    expect(screen.getByRole("dialog", { name: "选择模型" })).toBeTruthy();
    const permission = screen.getByRole("combobox", { name: "权限" });
    expect(permission.closest(".composer")).toBe(input.closest(".composer"));
    fireEvent.click(contextBar);
    expect(screen.queryByRole("dialog", { name: "选择模型" })).toBeNull();
    expect(screen.queryByText(/主题偏好/)).toBeNull();
    const facts = document.querySelector('[data-tile="memoryHub"]')!;
    fireEvent.pointerEnter(facts);
    const preview = await screen.findByRole("region", { name: "记忆" });
    fireEvent.pointerLeave(preview);
    await waitFor(() => expect(screen.queryByText(/主题偏好/)).toBeNull());
    fireEvent.pointerEnter(document.querySelector('[data-tile="memoryHub"]')!);
    const factsPanel = await screen.findByRole("region", { name: "记忆" });
    fireEvent.click(factsPanel);
    fireEvent.pointerLeave(factsPanel);
    expect(screen.getByText(/主题偏好/)).toBeTruthy();
    const memory = screen.getByRole("button", { name: /本轮记忆/ });
    fireEvent.click(memory);
    expect(factsPanel.querySelectorAll(".memory-tabs button")).toHaveLength(3);
    fireEvent.doubleClick(memory);
    fireEvent.click(screen.getByText("个人事实"));
    expect(screen.getByText(/主题偏好/)).toBeTruthy();
    expect(screen.getByText("本轮记忆 +2")).toBeTruthy();
    const memoryPanel = screen.getByRole("region", { name: "本轮记忆" });
    fireEvent.click(memoryPanel);
    expect(Number(memoryPanel.style.zIndex)).toBeGreaterThan(Number(factsPanel.style.zIndex));
    fireEvent.click(factsPanel);
    expect(Number(factsPanel.style.zIndex)).toBeGreaterThan(Number(memoryPanel.style.zIndex));
    fireEvent.click(screen.getByRole("button", { name: "收起记忆" }));
    expect(screen.queryByText(/主题偏好/)).toBeNull();
  });
it("显示工作模式选择器与模型对齐的上下文预算提示", async () => {
    const withMode: SnapshotMsg = {
      ...snap,
      agent_mode: "plan",
      agent_modes: [
        { id: "normal", label: "普通", desc: "直接执行" },
        { id: "plan", label: "Plan", desc: "只读规划" },
        { id: "goal", label: "Goal", desc: "目标驱动" },
      ],
      context_usage: { used: 100, limit: 1000 },
      context_budget: { model: "claude-sonnet-4-5", window_tokens: 200000, budget_tokens: 160000,
        source: "model", hard_tokens: 136000, keep_recent_rounds: 3 },
    };
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    await act(async () => {
      emit({ v: 1, type: "ready", protocol: 1, python: "3.13", tools: [], sessions: [], config: {} });
      emit(withMode);
      await new Promise((r) => setTimeout(r, 50));
    });
    const contextBar = screen.getByRole("button", { name: /上下文/ });
    expect(contextBar.getAttribute("title")).toContain("模型窗口 200,000 tokens");
    fireEvent.click(contextBar);
    const mode = screen.getByRole("combobox", { name: "工作模式" }) as HTMLSelectElement;
    expect(mode.value).toBe("plan");
    expect([...mode.options].map((o) => o.textContent)).toEqual(["普通", "Plan", "Goal"]);
    expect(screen.getByText("10%").getAttribute("title")).toContain("模型窗口 200,000 tokens");
  });
it("选中对话文本可拖入输入框光标处", async () => {
    const withHistory: SnapshotMsg = {
      ...snap,
      history: [
        { role: "user", text: "帮我看看这段" },
        { role: "assistant", text: "这是可拖拽的回复文本" },
      ],
    };
    const { container } = render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    await act(async () => {
      emit({ v: 1, type: "ready", protocol: 1, python: "3.13", tools: [], sessions: [], config: {} });
      emit(withHistory);
      await new Promise((r) => setTimeout(r, 50));
    });

    // 选中对话文本后开始拖动：写入自定义 MIME 与 text/plain
    const selectionSpy = vi.spyOn(window, "getSelection").mockReturnValue({
      toString: () => "拖拽选中的回复",
    } as unknown as Selection);
    const startData = new Map<string, string>();
    const startTransfer = {
      types: [] as string[],
      setData: (type: string, value: string) => { startData.set(type, value); },
      effectAllowed: "",
    };
    fireEvent.dragStart(container.querySelector(".chat-scroll")!, { dataTransfer: startTransfer });
    expect(startData.get("application/x-yoai-conversation-text")).toBe("拖拽选中的回复");
    expect(startData.get("text/plain")).toBe("拖拽选中的回复");
    selectionSpy.mockRestore();

    // 拖到输入区：按光标位置插入，并高亮输入区
    const input = screen.getByRole("textbox", { name: "输入任务" });
    input.textContent = "前文后文";
    fireEvent.input(input);
    const textNode = input.firstChild!;
    const caret = document.createRange();
    caret.setStart(textNode, 2);
    caret.collapse(true);
    const sel = window.getSelection()!;
    sel.removeAllRanges();
    sel.addRange(caret);
    const dropData = new Map<string, string>([
      ["application/x-yoai-conversation-text", "【拖入文本】"],
      ["text/plain", "【拖入文本】"],
    ]);
    const dropTransfer = {
      types: ["application/x-yoai-conversation-text", "text/plain"],
      getData: (type: string) => dropData.get(type) ?? "",
      dropEffect: "none",
    };
    const composer = input.closest(".composer")!;
    fireEvent.dragOver(composer, { dataTransfer: dropTransfer });
    expect(screen.getByText("松开放入输入框")).toBeTruthy();
    fireEvent.drop(composer, { dataTransfer: dropTransfer });
    await waitFor(() => expect(input.textContent).toBe("前文【拖入文本】后文"));
    expect(document.activeElement).toBe(input);
    expect(composer.classList.contains("drop-target")).toBe(false);
  });

  it("附件以胶囊内联插入正文，可针对某一附件继续输入", async () => {
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    await act(async () => {
      emit({ v: 1, type: "ready", protocol: 1, python: "3.13", tools: [], sessions: [], config: {} });
      emit(snap);
      await new Promise((r) => setTimeout(r, 50));
    });
    const input = screen.getByRole("textbox", { name: "输入任务" });
    input.textContent = "看看这张图 ";
    fireEvent.input(input);
    const caret = document.createRange();
    caret.selectNodeContents(input);
    caret.collapse(false);
    window.getSelection()!.removeAllRanges();
    window.getSelection()!.addRange(caret);

    await act(async () => {
      emit({ v: 1, type: "attachment.ready", attachment: {
        id: "att1", name: "Clipboard_Screenshot.png", size: 123, path: "C:\\tmp\\Clipboard_Screenshot.png",
        content: "", truncated: false,
      } });
      await new Promise((r) => setTimeout(r, 20));
    });

    const chip = input.querySelector(".inline-attachment") as HTMLElement;
    expect(chip).toBeTruthy();
    expect(chip.textContent).toContain("Clipboard_Screenshot.png");
    expect(input.querySelector(".attachment-chips")).toBeNull();
    expect(input.textContent).toContain("看看这张图 ");

    // 点胶囊上的 × 移除，附件胶囊与状态同步消失
    const remove = input.querySelector('[aria-label="移除附件 Clipboard_Screenshot.png"]') as HTMLElement;
    fireEvent.click(remove);
    await waitFor(() => expect(input.querySelector(".inline-attachment")).toBeNull());
  });
});

describe("历史消息 thinking 显示", () => {
  beforeEach(() => { listeners.clear(); localStorage.clear(); });

  it("snapshot 携带 thinking_log 时历史消息显示可展开入口", async () => {
    const withThink: SnapshotMsg = {
      ...snap,
      history: [
        { role: "user", text: "记住我叫小明", at: "2026-11-25T12:00:00Z" },
        { role: "assistant", text: "好的，已记住。", at: "2026-11-25T12:00:04Z" },
      ],
      thinking_log: [{
        run_id: "r1", session_id: "s1", at: "2026-11-25T12:00:00",
        text: "用户说叫小明，应当写入事实", input: "记住我叫小明",
      }],
    };
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    await act(async () => {
      emit({ v: 1, type: "ready", protocol: 1, python: "3.13", tools: [], sessions: [], config: {} });
      emit(withThink);
      await new Promise((r) => setTimeout(r, 50));
    });
    expect(screen.getByText("记住我叫小明").closest(".user-turn")?.querySelector("time")?.dateTime)
      .toBe("2026-11-25T12:00:00.000Z");
    expect(screen.getByText("好的，已记住。").closest(".history-run")?.querySelector("time")?.dateTime)
      .toBe("2026-11-25T12:00:04.000Z");
    const link = screen.getByText(/查看思考过程/);
    expect(link).toBeTruthy();
    // 默认折叠，点开展示正文
    await act(async () => { (link as HTMLElement).click(); await new Promise((r) => setTimeout(r, 30)); });
    expect(screen.getByText(/用户说叫小明/)).toBeTruthy();
  });
});

describe("审批弹窗交互（hook 级）", () => {
  it("任务取消后关闭待审批，不生成授权记录", async () => {
    const { renderHook, act } = await import("@testing-library/react");
    const { useTaskStream } = await import("../src/hooks/useTaskStream");
    const msgs = [{
      v: 1, type: "approval.request", task_id: "t1", run_id: "r1", seq: 1,
      tool: "request_capability", question: "确认执行?", detail: "{}",
    }];
    const { result,rerender } = renderHook((input:unknown) => useTaskStream(input as never),{initialProps:msgs as unknown});
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(result.current.runs.get("r1")?.approval?.tool).toBe("request_capability");
    rerender([...msgs,{type:"status",run_id:"r1",task_id:"t1",seq:2,state:"cancelled"}]);
    await act(async () => { await new Promise(r=>setTimeout(r,30)); });
    expect(result.current.runs.get("r1")?.receipt).toBeUndefined();
    expect(result.current.runs.get("r1")?.approval).toBeNull();
  });
});

describe("项目模式 UI", () => {
  it("按项目 ID 分组，同名普通会话与项目会话互不混淆", async () => {
    const { ProjectPanel } = await import("../src/components/ProjectPanel");
    render(<ProjectPanel projects={[{ id: "p", name: "daily", path: "D:/daily", created_at: "" }]}
      sessions={[{ id: "a", name: "同名" }, { id: "b", name: "同名", mode: "project", project_id: "p" },
        { id: "c", name: "旧项目", mode: "project", project_id: "missing" }]}
      currentSessionId="b" ready busy={false} onError={() => {}} />);
    expect(screen.getByRole("region", { name: "daily" }).querySelectorAll("li")).toHaveLength(1);
    expect(screen.getByRole("region", { name: "普通会话" }).querySelectorAll("li")).toHaveLength(1);
    expect(screen.getByRole("region", { name: "项目未关联" }).textContent).toContain("旧项目");
    expect(screen.getAllByText("同名")).toHaveLength(2);
    fireEvent.click(screen.getByText("daily"));
    expect(screen.getAllByText("同名")).toHaveLength(1);
    expect(screen.getByRole("region",{name:"普通会话"}).textContent).toContain("同名");
  });

  it("项目列表与创建入口渲染；项目会话显示当前项目", async () => {
    const { ProjectPanel } = await import("../src/components/ProjectPanel");
    const projects = [{ id: "p1", name: "我的项目", path: "<project-path>", created_at: "" }];
    const sessions = [{ id: "s1", name: "会话1", mode: "project" as const, project_id: "p1" }];
    render(<ProjectPanel projects={projects} sessions={sessions}
           currentSessionId="s1" ready={true} busy={false} onError={() => {}} />);
    expect(screen.getByText("我的项目")).toBeTruthy();
    expect(screen.getByRole("button",{name:"我的项目"}).getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByRole("button",{name:"创建项目"})).toBeTruthy();
  });

  it("聊天模式会话不显示当前项目条", async () => {
    const { ProjectPanel } = await import("../src/components/ProjectPanel");
    const sessions = [{ id: "s1", name: "会话1", mode: "chat" as const }];
    render(<ProjectPanel projects={[]} sessions={sessions}
           currentSessionId="s1" ready={true} busy={false} onError={() => {}} />);
    expect(screen.queryByText(/当前：/)).toBeNull();
    expect(screen.getByText("最近对话")).toBeTruthy();
  });

  it("final 后收到 evidence.recorded 才显示已计入证据", async () => {
    localStorage.setItem("yoai-display-mode","pro");
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    await act(async () => {
      emit({ v: 1, type: "ready", protocol: 1, python: "3.13", tools: [], sessions: [], config: {} });
      emit(snap);
      emit({ v: 1, type: "status", task_id: "t1", run_id: "r1", seq: 0, state: "running", detail: "" });
      emit({ v: 1, type: "final", task_id: "t1", run_id: "r1", seq: 1, text: "完成" });
      emit({ v: 1, type: "status", task_id: "t1", run_id: "r1", seq: 2, state: "done", detail: "" });
      await new Promise((r) => setTimeout(r, 80));
    });
    expect(await screen.findByText("完成")).toBeTruthy();
    expect(screen.queryByText("证据✓")).toBeNull();
    await act(async () => {
      emit({ v: 1, type: "evidence.recorded", task_id: "t1", run_id: "r1", seq: 3,
             evidence_id: "ev-1", recorded: true, error: "" });
      await new Promise((r) => setTimeout(r, 80));
    });
    await waitFor(() => expect(screen.getByText("证据✓")).toBeTruthy());
    expect(screen.getByText("证据✓").getAttribute("title")).toContain("ev-1");
  });
});


describe("斜杠指令菜单", () => {
  beforeEach(() => { listeners.clear(); localStorage.clear(); });

  it("输入 / 弹出指令菜单，点击后补全到输入框", async () => {
    render(<App />);
    await waitFor(() => expect(listeners.size).toBeGreaterThan(0));
    await act(async () => {
      emit({ v: 1, type: "ready", protocol: 1, python: "3.13", tools: [], sessions: [], config: {} });
      emit(snap);
      await new Promise((r) => setTimeout(r, 50));
    });
    const box = screen.getByRole("textbox", { name: "输入任务" });
    box.textContent = "/co";
    fireEvent.input(box);
    const menu = screen.getByRole("listbox", { name: "斜杠指令" });
    fireEvent.click(menu.querySelector("button")!);
    expect(box.textContent).toBe("/compact ");
    // 带参数后菜单收起
    expect(screen.queryByRole("listbox", { name: "斜杠指令" })).toBeNull();
    // 切换仅增删前导斜杠
    const command=screen.getByRole("button",{name:"指令 /"});
    fireEvent.click(command);
    expect(box.textContent).toBe("compact ");
    box.textContent="";
    fireEvent.input(box);
    fireEvent.click(command);
    expect(box.textContent).toBe("/");
    fireEvent.click(command);
    expect(box.textContent).toBe("");
    expect(screen.queryByRole("listbox",{name:"斜杠指令"})).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "指令 /" }));
    expect(screen.getByRole("listbox", { name: "斜杠指令" })).toBeTruthy();
  });
});
