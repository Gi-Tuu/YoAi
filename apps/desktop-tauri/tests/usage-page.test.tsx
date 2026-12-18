/** 运行观察与成本中心：摘要、窗口切换、预算保存、会话入口与空态。 */
import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn(async () => () => {}) }));

import { UsagePage } from "../src/components/UsagePage";
import { ipc } from "../src/lib/ipc";
import type { UsageReport, UsageStateMsg, UsageSummary } from "../src/types/ipc";

function summary(over: Partial<UsageSummary> = {}): UsageSummary {
  return {
    runs: 2, done: 1, failed: 1, timeout: 0, cancelled: 0, decided: 2,
    success_rate: 0.5, failure_rate: 0.5,
    prompt_tokens: 1400, completion_tokens: 600, total_tokens: 2000,
    avg_tokens: 1000, total_duration_ms: 3000, avg_duration_ms: 1500,
    model_calls: 3, tool_calls: 4, tool_duration_ms: 600,
    avg_tool_duration_ms: 150, tool_failures: 1, sessions: 1, models: 2,
    ...over,
  };
}

function makeReport(over: Partial<UsageReport> = {}): UsageReport {
  return {
    generated_at: "2026-12-17T12:00:00",
    windows: {
      today: summary(),
      "7d": summary({ runs: 9, done: 8, failed: 1, total_tokens: 12345, prompt_tokens: 9000, completion_tokens: 3345, failure_rate: 0.1111, sessions: 3, models: 2 }),
      "30d": summary({ runs: 20, done: 18, failed: 2, total_tokens: 50000, failure_rate: 0.1 }),
      all: summary({ runs: 20, done: 18, failed: 2, total_tokens: 50000, failure_rate: 0.1 }),
    },
    daily: [
      { date: "2026-12-16", runs: 1, failed: 0, tokens: 500, prompt_tokens: 400, completion_tokens: 100, tool_calls: 0, tool_duration_ms: 0, duration_ms: 500, model_calls: 1 },
      { date: "2026-12-17", runs: 2, failed: 1, tokens: 2000, prompt_tokens: 1400, completion_tokens: 600, tool_calls: 4, tool_duration_ms: 600, duration_ms: 3000, model_calls: 3 },
    ],
    models: [{
      model_id: "model-a", runs: 2, done: 1, failed: 1, prompt_tokens: 1400,
      completion_tokens: 600, total_tokens: 2000, avg_duration_ms: 1500, tool_calls: 4,
      last_at: "2026-12-17T11:00:00",
    }],
    sessions: [{
      session_id: "s1", session_name: "会话一", runs: 2, done: 1, failed: 1,
      prompt_tokens: 1400, completion_tokens: 600, total_tokens: 2000,
      total_duration_ms: 3000, avg_duration_ms: 1500, tool_calls: 4,
      last_at: "2026-12-17T11:00:00",
    }],
    recent: [{
      run_id: "r1", session_id: "s1", session_name: "会话一", model_id: "model-a",
      status: "done", bucket: "done", ts: "2026-12-17T11:00:00", duration_ms: 1500,
      prompt_tokens: 1000, completion_tokens: 500, total_tokens: 1500,
      model_calls: 2, tool_calls: 3, tool_duration_ms: 500, tool_failures: 0,
    }],
    audit: {
      window_days: 7, events: { tool_call: 4, tool_result: 4, approval: 1 },
      tool_call: 4, tool_result: 4, approval: 1, denied: 1,
      top_tools: [{ tool: "shell_run", calls: 3 }],
    },
    budget: {
      daily_token_limit: 2500, used_today: 2000, remaining: 500, ratio: 0.8, state: "warn",
    },
    data_files: { usage_exists: true, audit_exists: true },
    ...over,
  };
}

function inject(report: UsageReport) {
  const msg: UsageStateMsg = { v: 1, type: "usage.state", report };
  ipc.inject(msg);
}

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.restoreAllMocks();
});

describe("运行观察与成本中心", () => {
  it("展示摘要、预算提醒、模型/会话表，并可切换窗口与打开会话", async () => {
    const getUsage = vi.spyOn(ipc, "getUsage").mockResolvedValue();
    const onOpenSession = vi.fn();
    render(<UsagePage onOpenSession={onOpenSession} />);
    await act(async () => {
      inject(makeReport());
      await new Promise((r) => setTimeout(r, 30));
    });
    await waitFor(() => expect(screen.getByText("用量")).toBeTruthy());
    expect(getUsage).toHaveBeenCalled();
    const day = screen.getByRole("button", {name:"2026-12-16 · 500 token"});
    fireEvent.focus(day);
    expect(day.getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByText(/2026-12-16 · 500 token · 1 轮 · 工具 0 次/)).toBeTruthy();
    fireEvent.mouseEnter(screen.getByRole("button", {name:"2026-12-17 · 2,000 token"}));
    expect(day.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(screen.getByRole("button",{name:"预算与单价 ↓"}));
    expect(screen.getByText("接近上限")).toBeTruthy();
    expect(screen.getByText(/今日剩余约 500 token/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button",{name:"运行详情"}));
    expect(screen.getAllByText("2,000").length).toBeGreaterThan(0);
    expect(screen.getByText("50.0%")).toBeTruthy();
    expect(screen.getAllByText("shell_run").length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("tab", { name: "近 7 天" }));
    expect(screen.getByText("1.2 万")).toBeTruthy();
    expect(screen.getByText("11.1%")).toBeTruthy();

    fireEvent.click(screen.getAllByRole("button", { name: "会话一" })[0]!);
    expect(onOpenSession).toHaveBeenCalledWith("s1");
  });

  it("保存每日 token 预算并支持快捷上限", async () => {
    const setBudget = vi.spyOn(ipc, "setUsageBudget").mockResolvedValue();
    render(<UsagePage />);
    await act(async () => {
      inject(makeReport());
      await new Promise((r) => setTimeout(r, 30));
    });
    fireEvent.click(screen.getByRole("button",{name:"预算与单价 ↓"}));
    const input = screen.getByLabelText("每日 token 预算") as HTMLInputElement;
    expect(input.value).toBe("2500");
    fireEvent.change(input, { target: { value: "123456" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "保存上限" }));
    });
    expect(setBudget).toHaveBeenCalledWith(123456);
    expect(input.disabled).toBe(true);
    expect(screen.queryByText(/已设每日预算/)).toBeNull();
    async function acknowledge(limit:number){
      const report=makeReport();
      report.budget.daily_token_limit=limit;
      act(()=>inject(report));
      await waitFor(()=>expect(input.disabled).toBe(false));
    }
    await acknowledge(123456);
    expect(screen.getByText(/已设每日预算/)).toBeTruthy();

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "100 万" }));
    });
    expect(setBudget).toHaveBeenCalledWith(1_000_000);
    await acknowledge(1_000_000);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "不限" }));
    });
    expect(setBudget).toHaveBeenCalledWith(0);
    await acknowledge(0);
  });

  it("按填写单价估算费用", async () => {
    render(<UsagePage />);
    await act(async () => {
      inject(makeReport({
        windows: {
          today: summary({ prompt_tokens: 1_000_000, completion_tokens: 500_000, total_tokens: 1_500_000 }),
          "7d": summary(), "30d": summary(), all: summary(),
        },
      }));
      await new Promise((r) => setTimeout(r, 30));
    });
    fireEvent.click(screen.getByRole("button",{name:"预算与单价 ↓"}));
    fireEvent.change(screen.getByPlaceholderText("例如 0.5"), { target: { value: "2" } });
    fireEvent.change(screen.getByPlaceholderText("例如 2"), { target: { value: "8" } });
    expect(screen.getByText("6.00")).toBeTruthy();
  });

  it("趋势图的山脊和星座共用零点与峰值，切换范围只取最近七天",async()=>{
    render(<UsagePage/>);
    const daily=Array.from({length:14},(_,i)=>({...makeReport().daily[0]!,date:`2026-12-${i+10}`,tokens:i===7?0:i*100}));
    act(()=>inject(makeReport({daily})));
    const nodes=()=>document.querySelectorAll(".trend-plot button");
    await waitFor(()=>expect(nodes().length).toBe(14));
    fireEvent.click(screen.getByRole("button",{name:"近 7 天"}));
    expect(nodes().length).toBe(7);
    expect(document.querySelector(".ridge path")?.getAttribute("d")).toMatch(/^M32 180.*768 24/);
    expect(document.querySelector(".constellation")?.getAttribute("points")).toMatch(/^32,180.*768,24$/);
    expect(screen.queryByText("失败率")).toBeNull();
  });

  it("半年热力图默认打开，日期从周一开始，支持键盘跨周和返回曲线",async()=>{
    render(<UsagePage/>);
    const calendar=Array.from({length:179},(_,i)=>({
      date:new Date(Date.UTC(2026,5,22+i)).toISOString().slice(0,10),tokens:i*10,runs:1,tool_calls:2
    }));
    act(()=>inject(makeReport({calendar})));
    const cells=()=>document.querySelectorAll<HTMLButtonElement>(".heat-grid button");
    await waitFor(()=>expect(cells().length).toBe(179));
    expect(cells()[0]!.style.gridRow).toBe("2");
    expect(cells()[0]!.style.backgroundColor).toBe("transparent");
    expect(cells()[178]!.style.gridColumn).toBe("27");
    fireEvent.keyDown(cells()[178]!,{key:"ArrowLeft"});
    expect(document.activeElement).toBe(cells()[171]);
    fireEvent.click(screen.getByRole("button",{name:"近 14 天"}));
    expect(document.querySelector(".trend-plot")).toBeTruthy();
    fireEvent.click(screen.getByRole("button",{name:"热力图"}));
    expect(cells().length).toBe(179);
  });

  it("悬停日历显示模型和会话，圆环合并长尾并显示总量占比",async()=>{
    render(<UsagePage/>);
    const report=makeReport();
    report.calendar=[{date:"2026-12-17",runs:2,tokens:2000,tool_calls:4,
      models:[{label:"示例模型",tokens:2000}],sessions:[{label:"测试会话",tokens:2000}]}];
    report.models=Array.from({length:7},(_,i)=>({...report.models[0]!,model_id:"M"+i,total_tokens:100*(i+1)}));
    act(()=>inject(report));
    fireEvent.mouseEnter(await screen.findByRole("button",{name:"2026-12-17 · 2,000 token"}));
    expect(screen.getByRole("tooltip").textContent).toContain("示例模型");
    expect(screen.getByRole("tooltip").textContent).toContain("测试会话");
    fireEvent.keyDown(window,{key:"Escape"});
    expect(screen.queryByRole("tooltip")).toBeNull();
    expect(document.querySelectorAll(".ring-disc circle")).toHaveLength(6);
    fireEvent.focus(screen.getByRole("button",{name:"M6 · 700 Token · 25.0%"}));
    expect(document.querySelectorAll(".ring-disc .dim")).toHaveLength(5);
    expect(screen.getByRole("button",{name:"其他 · 300 Token · 10.7%"})).toBeTruthy();
  });

  it("没有记录时显示空态", async () => {
    render(<UsagePage />);
    await act(async () => {
      inject(makeReport({
        windows: {
          today: summary({ runs: 0, done: 0, failed: 0, decided: 0, total_tokens: 0, prompt_tokens: 0, completion_tokens: 0 }),
          "7d": summary({ runs: 0, decided: 0 }), "30d": summary({ runs: 0, decided: 0 }),
          all: summary({ runs: 0, done: 0, failed: 0, decided: 0, total_tokens: 0, prompt_tokens: 0, completion_tokens: 0 }),
        },
        models: [], sessions: [], recent: [],
        budget: { daily_token_limit: 0, used_today: 0, remaining: null, ratio: 0, state: "off" },
        data_files: { usage_exists: false, audit_exists: false },
      }));
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(screen.getByText("还没有运行用量记录。")).toBeTruthy();
  });
});