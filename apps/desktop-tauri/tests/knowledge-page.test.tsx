/** 项目记忆 / 知识图谱页：状态渲染、筛选、新建/编辑/关联/删除、导入。 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, act, waitFor, cleanup } from "@testing-library/react";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn(async () => () => {}) }));

import { KnowledgePage, KIND_LABEL, RELATION_LABEL } from "../src/components/KnowledgePage";
import { ipc } from "../src/lib/ipc";
import type {
  KnowledgeCandidate, KnowledgeEntry, KnowledgeGraph, KnowledgeStateMsg, RuntimeMsg,
} from "../src/types/ipc";
import { mainEntries } from "../src/lib/sidebar";

function entry(over: Partial<KnowledgeEntry> = {}): KnowledgeEntry {
  return {
    id: "k1", title: "发布约定", content: "发布前同步 runtime 与 python 两套随包副本。",
    kind: "convention", tags: ["发布", "桌面"], scope: "global", source: "user",
    importance: 4, pinned: true, created_at: "2026-12-19T08:00:00+00:00",
    updated_at: "2026-12-19T09:00:00+00:00", ...over,
  };
}

function candidate(over: Partial<KnowledgeCandidate> = {}): KnowledgeCandidate {
  return {
    id: "cand-1", title: "包管理器约定", content: "以后都用 pnpm 管理依赖",
    kind: "convention", tags: ["约定"], scope: "global", source: "rule-heuristic",
    reason: "检测到约定 / 规范类表述", confidence: 0.78,
    created_at: "2026-12-20T08:00:00+00:00", ...over,
  };
}

function state(entries: KnowledgeEntry[], over: Partial<KnowledgeStateMsg> = {}): RuntimeMsg {
  const graph: KnowledgeGraph = {
    nodes: [
      ...entries.map((e) => ({
        id: e.id, label: e.title, kind: "entry" as const, entry_kind: e.kind,
        scope: e.scope, tags: e.tags, importance: e.importance, pinned: e.pinned,
        degree: 1, size: 8,
      })),
      ...Array.from(new Set(entries.flatMap((e) => e.tags))).map((t) => ({
        id: `tag:${t}`, label: `#${t}`, kind: "tag" as const, entry_kind: "tag" as const,
        scope: "tag", tags: [t], importance: 2, pinned: false, degree: 1, size: 5,
      })),
    ],
    edges: entries.length >= 2 ? [{
      id: "e1", source: entries[0]!.id, target: entries[1]!.id, relation: "related", weight: 1,
    }] : [],
  };
  return {
    v: 1, type: "knowledge.state", scope: "",
    projects: [{ id: "p1", name: "YoAi" }],
    entries, edges: entries.length >= 2 ? [{
      id: "e1", source: entries[0]!.id, target: entries[1]!.id, relation: "related",
      weight: 1, created_at: "2026-12-19T08:00:00+00:00",
    }] : [],
    graph,
    stats: { entries: entries.length, shown: entries.length, edges: entries.length >= 2 ? 1 : 0, tags: 2 },
    ...over,
  } as RuntimeMsg;
}

async function feed(...msgs: RuntimeMsg[]) {
  await act(async () => {
    for (const m of msgs) ipc.inject(m);
    await new Promise((r) => setTimeout(r, 25));
  });
}

const fakeCtx = () => {
  const grad = { addColorStop: vi.fn() };
  return {
    setTransform: vi.fn(), clearRect: vi.fn(), beginPath: vi.fn(), moveTo: vi.fn(),
    fillRect:vi.fn(),save:vi.fn(),restore:vi.fn(),rotate:vi.fn(),translate:vi.fn(),closePath:vi.fn(),quadraticCurveTo:vi.fn(),
    lineTo: vi.fn(), stroke: vi.fn(), arc: vi.fn(), fill: vi.fn(),
    createRadialGradient: vi.fn(() => grad), measureText: vi.fn((t: string) => ({ width: t.length * 7 })),
    strokeText: vi.fn(), fillText: vi.fn(),
    fillStyle: "", strokeStyle: "", lineWidth: 1, globalAlpha: 1, font: "", lineJoin: "round",
  };
};

beforeEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(fakeCtx() as unknown as CanvasRenderingContext2D);
});

describe("项目记忆 / 知识图谱页", () => {
  it("挂载拉取状态，渲染统计、条目列表与图谱画布", async () => {
    const get = vi.spyOn(ipc, "getKnowledgeState").mockResolvedValue();
    const { container } = render(<KnowledgePage />);
    expect(get).toHaveBeenCalledWith("");
    const e1 = entry();
    const e2 = entry({ id: "k2", title: "随包副本", kind: "fact", tags: ["发布"], scope: "p1", pinned: false, importance: 3 });
    await feed(state([e1, e2]));

    expect(screen.getByText("项目记忆")).toBeTruthy();
    expect(screen.getByText("发布约定")).toBeTruthy();
    expect(screen.getByText("随包副本")).toBeTruthy();
    expect(screen.getByLabelText("知识库统计").textContent).toContain("2 条目");
    const canvas = screen.getByRole("img", { name: /知识关系图谱：4 个节点/ });
    expect(canvas.tagName).toBe("CANVAS");
    expect(container.querySelector(".kb-graph-legend")?.textContent).toContain("知识条目");
    expect(container.querySelector(".kb-graph-tools")).toBeTruthy();

    // 点击条目进入详情：显示正文、类型、归属、标签、关系
    fireEvent.click(screen.getByRole("button", { name: /发布约定/ }));
    expect(screen.getByText("发布前同步 runtime 与 python 两套随包副本。")).toBeTruthy();
    expect(screen.getByText("个人知识库", { selector: ".kb-scope-badge" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: /关系/ })).toBeTruthy();
    expect(screen.getByText(RELATION_LABEL.related!, { selector: ".kb-neighbor-list small" })).toBeTruthy();
    expect(screen.getByText(KIND_LABEL.convention)).toBeTruthy();
    expect(screen.getByText("随包副本", { selector: ".kb-neighbor-list span" })).toBeTruthy();

    // 返回概览
    fireEvent.click(screen.getByRole("button", { name: /返回概览/ }));
    expect(screen.getByRole("button", { name: /发布约定/ })).toBeTruthy();
  });

  it("切换范围发请求、搜索与筛选、清除筛选", async () => {
    const get = vi.spyOn(ipc, "getKnowledgeState").mockResolvedValue();
    render(<KnowledgePage />);
    const e1 = entry();
    const e2 = entry({ id: "k2", title: "随包副本", kind: "fact", tags: ["发布"], scope: "p1", pinned: false });
    const e3 = entry({ id: "k3", title: "界面配色", kind: "note", tags: ["前端"], scope: "global", pinned: false });
    await feed(state([e1, e2, e3]));

    fireEvent.click(screen.getByRole("tab", { name: "YoAi" }));
    expect(get).toHaveBeenCalledWith("p1");
    await feed(state([e2], { scope: "p1" }));
    expect(screen.getByText("随包副本")).toBeTruthy();
    expect(screen.queryByText("发布约定")).toBeNull();

    fireEvent.click(screen.getByRole("tab", { name: "全部" }));
    await feed(state([e1, e2, e3]));
    fireEvent.change(screen.getByLabelText("搜索知识"), { target: { value: "配色" } });
    expect(screen.getByText("界面配色")).toBeTruthy();
    expect(screen.queryByText("发布约定")).toBeNull();
    expect(screen.getByText("1 / 3")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("搜索知识"), { target: { value: "不存在的词" } });
    expect(screen.getByText("没有匹配的条目")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "清除搜索与筛选" }));
    expect(screen.getByText("发布约定")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("按类型筛选"), { target: { value: "fact" } });
    expect(screen.queryByText("发布约定")).toBeNull();
    expect(screen.getByText("随包副本")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("按标签筛选"), { target: { value: "前端" } });
    expect(screen.getByText("没有匹配的条目")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "清除筛选" }));
    expect(screen.getByText("发布约定")).toBeTruthy();
  });

  it("新建条目：校验标题、提交载荷、回执后进入详情", async () => {
    vi.spyOn(ipc, "getKnowledgeState").mockResolvedValue();
    const add = vi.spyOn(ipc, "addKnowledge").mockResolvedValue();
    render(<KnowledgePage />);
    await feed(state([]));
    expect(screen.getByText("还没有知识条目")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "＋ 新建条目" }));
    const dialog = screen.getByRole("dialog", { name: "新建知识条目" });
    expect(dialog).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "保存条目" }));
    expect(screen.getByText("标题不能为空")).toBeTruthy();
    expect(add).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText("条目标题"), { target: { value: "桌面端原则" } });
    fireEvent.change(screen.getByLabelText("条目内容"), { target: { value: "动效要克制、可关闭。" } });
    fireEvent.change(screen.getByLabelText("条目类型"), { target: { value: "decision" } });
    fireEvent.change(screen.getByLabelText("重要度"), { target: { value: "5" } });
    fireEvent.change(screen.getByLabelText("标签"), { target: { value: "前端, 动效" } });
    fireEvent.click(screen.getByRole("button", { name: "保存条目" }));
    expect(add).toHaveBeenCalledWith({
      title: "桌面端原则", content: "动效要克制、可关闭。", kind: "decision",
      tags: "前端, 动效", importance: 5, pinned: false, scope: "global",
    });

    const created = entry({
      id: "k-new", title: "桌面端原则", content: "动效要克制、可关闭。", kind: "decision",
      tags: ["前端", "动效"], importance: 5, pinned: false,
    });
    await feed(
      { v: 1, type: "knowledge.ack", ok: true, command: "knowledge.add", id: "k-new", message: "已保存「桌面端原则」" },
      state([created]),
    );
    expect(screen.queryByRole("dialog", { name: "新建知识条目" })).toBeNull();
    expect(screen.getByRole("heading", { name: "桌面端原则" })).toBeTruthy();
    expect(screen.getByText("已保存「桌面端原则」")).toBeTruthy();
  });

  it("编辑、置顶、添加关系与删除条目", async () => {
    vi.spyOn(ipc, "getKnowledgeState").mockResolvedValue();
    const update = vi.spyOn(ipc, "updateKnowledge").mockResolvedValue();
    const link = vi.spyOn(ipc, "linkKnowledge").mockResolvedValue();
    const unlink = vi.spyOn(ipc, "unlinkKnowledge").mockResolvedValue();
    const del = vi.spyOn(ipc, "deleteKnowledge").mockResolvedValue();
    render(<KnowledgePage />);
    const e1 = entry();
    const e2 = entry({ id: "k2", title: "随包副本", kind: "fact", tags: ["发布"], scope: "p1", pinned: false });
    await feed(state([e1, e2]));

    fireEvent.click(screen.getByRole("button", { name: /发布约定/ }));
    // 置顶切换
    fireEvent.click(screen.getByRole("button", { name: "取消置顶" }));
    expect(update).toHaveBeenCalledWith({ id: "k1", pinned: false });

    // 编辑
    fireEvent.click(screen.getByRole("button", { name: "编辑" }));
    const dialog = screen.getByRole("dialog", { name: "编辑知识条目" });
    expect(dialog).toBeTruthy();
    fireEvent.change(screen.getByLabelText("条目标题"), { target: { value: "发布约定（更新）" } });
    fireEvent.click(screen.getByRole("button", { name: "保存修改" }));
    expect(update).toHaveBeenCalledWith({
      id: "k1", title: "发布约定（更新）", content: e1.content, kind: "convention",
      tags: "发布, 桌面", importance: 4, pinned: true,
    });
    await feed(
      { v: 1, type: "knowledge.ack", ok: true, command: "knowledge.update", id: "k1", message: "已更新" },
      state([{ ...e1, title: "发布约定（更新）" }, e2]),
    );
    expect(screen.queryByRole("dialog", { name: "编辑知识条目" })).toBeNull();

    // 添加关系（已有关系时仍可发起；UI 依赖后端合并/更新）
    fireEvent.change(screen.getByLabelText("关联到条目"), { target: { value: "k2" } });
    fireEvent.change(screen.getByLabelText("关系类型"), { target: { value: "depends_on" } });
    fireEvent.click(screen.getByRole("button", { name: "添加关系" }));
    expect(link).toHaveBeenCalledWith("k1", "k2", "depends_on", "");

    fireEvent.click(screen.getByRole("button", { name: "删除与 随包副本 的关系" }));
    expect(unlink).toHaveBeenCalledWith("e1", "");

    // 删除
    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    const confirm = screen.getByRole("alertdialog", { name: "删除知识条目" });
    expect(confirm.textContent).toContain("发布约定（更新）");
    fireEvent.click(screen.getByRole("button", { name: "确认删除" }));
    expect(del).toHaveBeenCalledWith("k1", "");
    await feed(
      { v: 1, type: "knowledge.ack", ok: true, command: "knowledge.delete", id: "k1", message: "已删除条目及其关系" },
      state([e2]),
    );
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(screen.queryByRole("heading", { name: "发布约定（更新）" })).toBeNull();
  });

  it("导入 Markdown：提交文本与回执提示", async () => {
    vi.spyOn(ipc, "getKnowledgeState").mockResolvedValue();
    const imp = vi.spyOn(ipc, "importKnowledge").mockResolvedValue();
    render(<KnowledgePage />);
    await feed(state([]));
    fireEvent.click(screen.getByRole("button", { name: "导入" }));
    const dialog = screen.getByRole("dialog", { name: "导入知识" });
    expect(dialog.textContent).toContain("# 标题");
    const submit = screen.getByRole("button", { name: "开始导入" }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("导入内容"), { target: { value: "# 架构\n桌面端 + Python runtime" } });
    fireEvent.change(screen.getByLabelText("导入归属"), { target: { value: "p1" } });
    fireEvent.change(screen.getByLabelText("导入标签"), { target: { value: "调研" } });
    fireEvent.change(screen.getByLabelText("导入类型"), { target: { value: "file" } });
    fireEvent.click(submit);
    expect(imp).toHaveBeenCalledWith("# 架构\n桌面端 + Python runtime", "p1", "调研", "file");
    await feed(
      { v: 1, type: "knowledge.ack", ok: true, command: "knowledge.import", imported: 1, message: "已导入 1 条知识" },
      state([], { imported: 1 }),
    );
    expect(screen.queryByRole("dialog", { name: "导入知识" })).toBeNull();
    expect(screen.getAllByText("已导入 1 条知识").length).toBeGreaterThan(0);
    await feed({ v: 1, type: "error", stage: "knowledge", message: "这些内容已经导入过，没有新增条目" });
    expect(screen.getByText("这些内容已经导入过，没有新增条目")).toBeTruthy();
  });

  it("待确认收件箱：查看候选、保留/丢弃、处理完后自动收起", async () => {
    vi.spyOn(ipc, "getKnowledgeState").mockResolvedValue();
    const accept = vi.spyOn(ipc, "acceptKnowledgeCandidate").mockResolvedValue();
    const dismiss = vi.spyOn(ipc, "dismissKnowledgeCandidate").mockResolvedValue();
    render(<KnowledgePage />);
    const c1 = candidate();
    const c2 = candidate({
      id: "cand-2", title: "发布决策", content: "最终采用 Tauri 作为桌面壳",
      kind: "decision", tags: ["架构", "决策"], source: "rule-heuristic", confidence: 0.74,
    });
    await feed(state([entry()], { candidates: [c1, c2] }));
    expect(screen.getByLabelText("知识库统计").textContent).toContain("2 待确认");
    expect(screen.getByRole("button", { name: "回填个人事实" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "待确认候选 2 条" }));
    const dialog = screen.getByRole("dialog", { name: "待确认知识候选" });
    expect(dialog.textContent).toContain(c1.content);
    expect(dialog.textContent).toContain(c2.content);
    expect(dialog.textContent).toContain("78%");
    expect(dialog.textContent).toContain("检测到约定 / 规范类表述");

    fireEvent.click(screen.getByRole("button", { name: `保留 ${c1.title}` }));
    expect(accept).toHaveBeenCalledWith("cand-1", "");
    await feed(state([entry()], { candidates: [c2] }));
    expect(screen.getByRole("button", { name: "全部保留（1）" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: `丢弃 ${c2.title}` }));
    expect(dismiss).toHaveBeenCalledWith("cand-2", "");
    await feed(
      { v: 1, type: "knowledge.ack", ok: true, command: "knowledge.inbox_dismiss", id: "cand-2", message: "已丢弃该候选" },
      state([entry()], { candidates: [] }),
    );
    expect(screen.queryByRole("dialog", { name: "待确认知识候选" })).toBeNull();
    expect(screen.getByText("已丢弃该候选")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /待确认候选/ })).toBeNull();
  });

  it("待确认收件箱：全部保留，按当前范围请求知识状态", async () => {
    const get = vi.spyOn(ipc, "getKnowledgeState").mockResolvedValue();
    const acceptAll = vi.spyOn(ipc, "acceptAllKnowledgeCandidates").mockResolvedValue();
    const accept = vi.spyOn(ipc, "acceptKnowledgeCandidate").mockResolvedValue();
    render(<KnowledgePage />);
    const c1 = candidate({ scope: "p1" });
    const c2 = candidate({ id: "cand-2", title: "个人偏好", content: "我习惯用 vim", kind: "fact", scope: "global" });
    await feed(state([], { candidates: [c1, c2] }));
    fireEvent.click(screen.getByRole("tab", { name: "YoAi" }));
    expect(get).toHaveBeenLastCalledWith("p1");
    await feed(state([], { scope: "p1", candidates: [c1, c2] }));
    fireEvent.click(screen.getByRole("button", { name: "待确认候选 2 条" }));
    fireEvent.click(screen.getByRole("button", { name: `保留 ${c1.title}` }));
    expect(accept).toHaveBeenCalledWith("cand-1", "p1");
    expect((screen.getByRole("button", { name: "全部保留（2）" }) as HTMLButtonElement).disabled).toBe(true);
    await feed(state([], {scope:"p1",candidates:[c2]}));
    fireEvent.click(screen.getByRole("button", { name: "全部保留（1）" }));
    expect(acceptAll).toHaveBeenCalledWith("");
  });

  it("回填个人事实：仅全部/个人范围显示，回执后提示结果", async () => {
    vi.spyOn(ipc, "getKnowledgeState").mockResolvedValue();
    const backfill = vi.spyOn(ipc, "backfillPersonalFacts").mockResolvedValue();
    render(<KnowledgePage />);
    await feed(state([]));
    fireEvent.click(screen.getByRole("button", { name: "回填个人事实" }));
    expect(backfill).toHaveBeenCalledWith("global");
    await feed({
      v: 1, type: "knowledge.ack", ok: true, command: "knowledge.backfill_facts",
      imported: 2, skipped: 1, message: "已从个人事实回填 2 条（跳过 1 条已存在/空值）",
    });
    expect(screen.getByText("已从个人事实回填 2 条（跳过 1 条已存在/空值）")).toBeTruthy();

    // 项目范围不显示回填按钮（个人事实只回填到个人知识库）
    fireEvent.click(screen.getByRole("tab", { name: "YoAi" }));
    await feed(state([], { scope: "p1" }));
    expect(screen.queryByRole("button", { name: "回填个人事实" })).toBeNull();
    fireEvent.click(screen.getByRole("tab", { name: "个人知识库" }));
    expect(screen.getByRole("button", { name: "回填个人事实" })).toBeTruthy();
  });

  it("knowledge.changed 推送会提示并刷新当前范围", async () => {
    const get = vi.spyOn(ipc, "getKnowledgeState").mockResolvedValue();
    render(<KnowledgePage />);
    await feed(state([]));
    get.mockClear();
    await feed({
      v: 1, type: "knowledge.changed", scope: "global", saved: ["发布检查"],
      pending: ["包管理器约定"], message: "已自动记入知识库：发布检查；有 1 条知识候选待确认",
    });
    expect(get).toHaveBeenCalledWith("");
    expect(screen.getByText("已自动记入知识库：发布检查；有 1 条知识候选待确认")).toBeTruthy();
  });

  it("侧栏注册了记忆入口，图谱工具按钮可点击不报错", async () => {
    vi.spyOn(ipc, "getKnowledgeState").mockResolvedValue();
    expect(mainEntries.some((e) => e.id === "knowledge")).toBe(true);
    const { container } = render(<KnowledgePage />);
    await feed(state([entry()]));
    fireEvent.click(screen.getByRole("button", { name: "放大图谱" }));
    fireEvent.click(screen.getByRole("button", { name: "缩小图谱" }));
    fireEvent.click(screen.getByRole("button", { name: "适应画布" }));
    expect(container.querySelector(".kb-graph-canvas")).toBeTruthy();
    // 空内容条目与空标签条目也能正常展示
    await feed(state([entry({ id: "k9", title: "无正文", content: "", tags: [], pinned: false })]));
    fireEvent.click(screen.getByRole("button", { name: /无正文/ }));
    expect(screen.getByText("（这条记忆还没有正文）")).toBeTruthy();
    await waitFor(() => expect(screen.getByText("无正文")).toBeTruthy());
  });
});
it("记忆时间线按收录日期排序，跨视图保留选择并可回到来源会话",async()=>{
  const jump=vi.fn();
  localStorage.setItem("yoai-origin:k1","s1");
  const {container}=render(<KnowledgePage dark sessions={[{id:"s1",name:"来源会话"}]} openSession={jump}/>);
  await feed(state([entry(),entry({id:"k2",title:"新记录",created_at:"2026-12-24T01:00:00Z"})]));
  fireEvent.click(screen.getByText("时间线"));
  expect(container.querySelector(".kb-entry-row strong")?.textContent).toBe("新记录");
  fireEvent.click(screen.getByText("发布约定"));
  fireEvent.click(screen.getByText("列表"));
  fireEvent.click(screen.getByText(/回到会话/));
  expect(jump).toHaveBeenCalledWith("s1");
  fireEvent.click(screen.getByText("图谱"));
  expect(container.querySelector(".kb-detail")).toBeTruthy();
  localStorage.removeItem("yoai-origin:k1");
});

it("待整理按归属比较，确认后才写入选中的记忆",async()=>{
  const send=vi.spyOn(ipc,"send").mockResolvedValue();
  render(<KnowledgePage motion={false}/>);
  await feed(state([entry({stamp:"one"}),entry({id:"k2",stamp:"two"}),entry({id:"k3",scope:"p1"})]));
  fireEvent.click(screen.getByText("待整理"));
  fireEvent.click(screen.getByText(/发布约定 \/ 发布约定/));
  expect(send.mock.calls.some(([m])=>m.type==="knowledge.revise")).toBe(false);
  fireEvent.click(screen.getByText("确认合并"));
  expect(send).toHaveBeenCalledWith(expect.objectContaining({action:"merge",ids:["k1","k2"],stamps:{k1:"one",k2:"two"}}));
  await feed({v:1,type:"knowledge.ack",command:"knowledge.revise",ok:true,id:"k1"});
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("双库纠正只默认提交已有来源键，未核对旧事实不自动更新",async()=>{
  const send=vi.spyOn(ipc,"send").mockResolvedValue();
  render(<KnowledgePage motion={false}/>);
  await feed(state([entry({stamp:"entry",fact_keys:["绑定"]})],{personal:[
    {key:"绑定",value:"原始值",stamp:"original"},{key:"发布约定",value:"待核对值",stamp:"other"}]}));
  fireEvent.click(screen.getByText("发布约定"));
  fireEvent.click(screen.getByText("纠正"));
  expect((screen.getByLabelText(/绑定 · 已关联/) as HTMLInputElement).checked).toBe(true);
  expect((screen.getByLabelText(/发布约定 · 待核对/) as HTMLInputElement).checked).toBe(false);
  fireEvent.change(screen.getByLabelText("生效内容"),{target:{value:"新内容"}});
  fireEvent.click(screen.getByText("确认纠正"));
  expect(send).toHaveBeenCalledWith(expect.objectContaining({type:"knowledge.revise",facts:{"绑定":"original"}}));
  await feed({v:1,type:"knowledge.ack",command:"knowledge.revise",ok:true,id:"k1"});
});
