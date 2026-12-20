/** 业务任务中心：看板/详情、人工确认、新建与删除。 */
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, act, cleanup, waitFor } from "@testing-library/react";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn(async () => () => {}) }));

import { BusinessPage } from "../src/components/BusinessPage";
import { ipc } from "../src/lib/ipc";
import type {
  BusinessStateMsg, BusinessTask, BusinessTaskSummary, BusinessTemplate, RuntimeMsg,
} from "../src/types/ipc";

const templates: BusinessTemplate[] = [
  {
    id: "meeting_followup", name: "会议纪要跟进",
    summary: "提取行动项，人工确认后生成跟进表与提醒", description: "", steps_count: 3, approval_steps: 1,
    inputs: [
      { key: "meeting_title", label: "会议主题", type: "text", required: true, placeholder: "如 12 月产品周会" },
      { key: "transcript", label: "会议纪要原文", type: "textarea", required: true, placeholder: "粘贴纪要" },
    ],
  },
  {
    id: "custom", name: "自定义业务任务",
    summary: "单步目标与验收", description: "", steps_count: 1, approval_steps: 0,
    inputs: [
      { key: "goal", label: "任务目标", type: "textarea", required: true, placeholder: "要完成什么" },
      { key: "context", label: "补充背景", type: "textarea", required: false },
      { key: "acceptance", label: "验收标准", type: "text", required: false },
    ],
  },
];

function summary(over: Partial<BusinessTaskSummary> = {}): BusinessTaskSummary {
  return {
    id: "bt1", title: "产品周会跟进", template_id: "meeting_followup", template_name: "会议纪要跟进",
    description: "从纪要提取行动项并生成跟进表", status: "waiting_approval", project_id: "",
    steps_total: 3, steps_done: 1, current_step_id: "s1", pending_approval: null,
    reason_code: "", last_error: "", artifact_count: 1, notify_targets: [], notify_on: ["completed"],
    trigger: { kind: "manual" }, created_at: "2026-12-20T08:00:00+00:00",
    updated_at: "2026-12-20T08:10:00+00:00", started_at: "2026-12-20T08:01:00+00:00",
    finished_at: "", last_run_id: "br1", run_count: 1, knowledge_id: "", ...over,
  };
}

function detail(over: Partial<BusinessTask> = {}): BusinessTask {
  const base = summary();
  return {
    ...base,
    inputs: { meeting_title: "产品周会", transcript: "阿明跟进接口联调" },
    acceptance: "", notify_files: true, created_by: "user", approvals: [], runs: [
      { run_id: "br1", trigger: "manual", started_at: "2026-12-20T08:01:00+00:00", state: "waiting_approval", steps_done: 1, steps_total: 3 },
    ],
    steps: [
      {
        id: "s1", title: "提取行动项", prompt: "", depends_on: [], acceptance: "写入清单",
        requires_approval: true, allowed_tools: [], status: "waiting_approval", output: "- 阿明：周五前完成接口联调",
        error: "", reason_code: "", logs: [{ at: "2026-12-20T08:02:00+00:00", kind: "artifact", text: "写入 行动项清单.md" }],
        started_at: "", finished_at: "", attempt: 1, approved_at: "", approved_by: "", approval_note: "",
      },
      {
        id: "s2", title: "生成行动项跟进表", prompt: "", depends_on: ["s1"], acceptance: "",
        requires_approval: false, allowed_tools: [], status: "pending", output: "", error: "", reason_code: "",
        logs: [], started_at: "", finished_at: "", attempt: 0, approved_at: "", approved_by: "", approval_note: "",
      },
      {
        id: "s3", title: "生成跟进提醒", prompt: "", depends_on: ["s2"], acceptance: "",
        requires_approval: false, allowed_tools: [], status: "pending", output: "", error: "", reason_code: "",
        logs: [], started_at: "", finished_at: "", attempt: 0, approved_at: "", approved_by: "", approval_note: "",
      },
    ],
    artifacts: [{
      name: "行动项清单.md", path: "E:\\data\\business\\artifacts\\bt1\\br1\\行动项清单.md",
      action: "artifact", size: 128,
    }],
    ...over,
  };
}

function state(tasks: BusinessTaskSummary[], over: Partial<BusinessStateMsg> = {}): RuntimeMsg {
  return {
    v: 1, type: "business.state", enabled: true, tasks, templates,
    notify_targets: [{ id: "telegram", label: "Telegram · 主频道", platform: "telegram", ready: true }],
    session_id: "biz-session", ...over,
  };
}

async function feed(...msgs: RuntimeMsg[]) {
  await act(async () => {
    for (const m of msgs) ipc.inject(m);
    await new Promise((r) => setTimeout(r, 25));
  });
}

beforeEach(() => { cleanup(); vi.restoreAllMocks(); });

describe("业务任务中心页", () => {
  it("挂载拉取状态，展示看板与详情，并能完成人工确认", async () => {
    const getState = vi.spyOn(ipc, "getBusinessState").mockResolvedValue();
    const getTask = vi.spyOn(ipc, "getBusinessTask").mockResolvedValue();
    const approve = vi.spyOn(ipc, "approveBusinessTask").mockResolvedValue();
    const { container } = render(<BusinessPage projects={[{ id: "p1", name: "YoAi" } as never]} />);
    expect(getState).toHaveBeenCalled();

    const pendingSummary = summary({
      pending_approval: {
        step_id: "s1", title: "提取行动项", summary: "- 阿明：周五前完成接口联调",
        hint: "确认行动项清单后继续", created_at: "2026-12-20T08:02:00+00:00",
      },
      notify_targets: ["telegram"],
    });
    await feed(state([pendingSummary, summary({ id: "bt2", title: "已完成的复盘", status: "completed", steps_done: 3, artifact_count: 2 })], {
      notify_targets: [{ id: "telegram", label: "Telegram · 主频道", platform: "telegram", ready: true }],
    }));

    expect(screen.getByText("业务任务")).toBeTruthy();
    expect(screen.getByText("产品周会跟进")).toBeTruthy();
    expect(screen.getByText("已完成的复盘")).toBeTruthy();
    expect(screen.getByRole("tab", { name: /全部任务/ }).textContent).toContain("2");
    expect(container.querySelector('[data-column="approval"]')?.textContent).toContain("产品周会跟进");
    expect(container.querySelector('[data-column="done"]')?.textContent).toContain("已完成的复盘");

    fireEvent.click(container.querySelector('[data-task-id="bt1"]') as HTMLElement);
    expect(getTask).toHaveBeenCalledWith("bt1");
    await feed({ v: 1, type: "business.task", task: detail({ pending_approval: pendingSummary.pending_approval, notify_targets: ["telegram"] }) });

    expect(screen.getByText("待人工确认")).toBeTruthy();
    expect(screen.getAllByText("提取行动项").length).toBeGreaterThan(0);
    expect(screen.getByText("行动项清单.md")).toBeTruthy();
    expect(screen.getByText("写入 行动项清单.md")).toBeTruthy();

    fireEvent.change(screen.getByPlaceholderText(/确认备注/), { target: { value: "已核对" } });
    fireEvent.click(screen.getByRole("button", { name: "确认并继续" }));
    await waitFor(() => expect(approve).toHaveBeenCalledWith("bt1", "s1", true, "已核对"));
  });

  it("新建业务任务：按模板填写材料、通知目标并保存", async () => {
    vi.spyOn(ipc, "getBusinessState").mockResolvedValue();
    const getTask = vi.spyOn(ipc, "getBusinessTask").mockResolvedValue();
    const save = vi.spyOn(ipc, "saveBusinessTask").mockResolvedValue();
    render(<BusinessPage />);
    await feed(state([]));

    expect(screen.getByText("还没有业务任务")).toBeTruthy();
    fireEvent.click(screen.getAllByRole("button", { name: /新建业务任务/ })[0]!);
    expect(screen.getByRole("dialog", { name: "新建业务任务" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /创建任务/ }));
    expect(screen.getByRole("alert").textContent).toContain("会议主题");
    expect(save).not.toHaveBeenCalled();

    fireEvent.change(screen.getByPlaceholderText("留空则使用会议主题，如：12 月产品周会跟进"), { target: { value: "周会跟进" } });
    fireEvent.change(screen.getByLabelText(/会议主题/), { target: { value: "12 月产品周会" } });
    fireEvent.change(screen.getByLabelText(/会议纪要原文/), { target: { value: "阿明负责接口联调" } });
    fireEvent.click(screen.getByLabelText(/Telegram · 主频道/));
    fireEvent.click(screen.getByRole("button", { name: /创建任务/ }));

    await waitFor(() => expect(save).toHaveBeenCalledWith(expect.objectContaining({
      template_id: "meeting_followup", title: "周会跟进",
      inputs: { meeting_title: "12 月产品周会", transcript: "阿明负责接口联调" },
      notify_targets: ["telegram"], notify_on: ["completed", "waiting_approval", "failed"], notify_files: true,
    })));
    // 发送成功但后台还没确认前，弹窗保持打开；收到 ack 才关闭并选中新任务
    expect(screen.getByRole("dialog", { name: "新建业务任务" })).toBeTruthy();
    await feed({ v: 1, type: "business.ack", command: "business.save", ok: true, message: "已创建：周会跟进", task_id: "btnew" });
    expect(screen.queryByRole("dialog", { name: "新建业务任务" })).toBeNull();
    expect(getTask).toHaveBeenCalledWith("btnew");
  });

  it("失败任务可断点重试、两步确认删除，并能实时追加日志", async () => {
    vi.spyOn(ipc, "getBusinessState").mockResolvedValue();
    vi.spyOn(ipc, "getBusinessTask").mockResolvedValue();
    const retry = vi.spyOn(ipc, "retryBusinessTask").mockResolvedValue();
    const del = vi.spyOn(ipc, "deleteBusinessTask").mockResolvedValue();
    const { container } = render(<BusinessPage />);
    const failed = summary({ id: "bt9", title: "失败的跟进表", status: "failed", reason_code: "step_failed", last_error: "模型超时", steps_done: 1 });
    await feed(state([failed]));
    fireEvent.click(container.querySelector('[data-task-id="bt9"]') as HTMLElement);
    await feed({ v: 1, type: "business.task", task: detail({ ...failed, steps: [detail().steps[0]!, { ...detail().steps[1]!, status: "failed", error: "模型超时", reason_code: "step_failed" }], artifacts: [] }) });

    fireEvent.click(screen.getByRole("button", { name: "从断点重试" }));
    await waitFor(() => expect(retry).toHaveBeenCalledWith("bt9"));

    await feed({ v: 1, type: "business.log", task_id: "bt9", step_id: "s1", log: { at: "2026-12-20T08:20:00+00:00", kind: "info", text: "重新进入步骤" } });
    expect(screen.getByText("重新进入步骤")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "删除" }));
    fireEvent.click(screen.getByRole("button", { name: "确认删除？" }));
    await waitFor(() => expect(del).toHaveBeenCalledWith("bt9"));
  });
});
describe("业务任务触发器配置", () => {
  it("新建任务可配置每周定时触发并随草稿提交", async () => {
    vi.spyOn(ipc, "getBusinessState").mockResolvedValue();
    const save = vi.spyOn(ipc, "saveBusinessTask").mockResolvedValue();
    render(<BusinessPage />);
    await feed(state([]));
    fireEvent.click(screen.getAllByRole("button", { name: /新建业务任务/ })[0]!);
    fireEvent.click(screen.getByRole("button", { name: /自定义业务任务/ }));
    fireEvent.change(screen.getByLabelText(/任务目标/), { target: { value: "每周整理跟进表" } });
    fireEvent.change(screen.getByLabelText("业务触发方式"), { target: { value: "schedule" } });
    expect(screen.getByLabelText("定时频率")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("定时频率"), { target: { value: "weekly" } });
    fireEvent.change(screen.getByLabelText("触发时刻"), { target: { value: "08:30" } });
    fireEvent.click(screen.getByRole("button", { name: "一" }));
    fireEvent.change(screen.getByLabelText("错过执行窗口策略"), { target: { value: "skip" } });
    fireEvent.click(screen.getByRole("button", { name: /创建任务/ }));
    await waitFor(() => expect(save).toHaveBeenCalledWith(expect.objectContaining({
      trigger: {
        kind: "schedule", enabled: true, misfire: "skip",
        schedule: { kind: "weekly", weekdays: [0, 4], time: "08:30" },
      },
    })));
  });

  it("详情展示定时状态并可暂停/启用自动触发", async () => {
    vi.spyOn(ipc, "getBusinessState").mockResolvedValue();
    vi.spyOn(ipc, "getBusinessTask").mockResolvedValue();
    const toggle = vi.spyOn(ipc, "toggleBusinessTrigger").mockResolvedValue();
    const { container } = render(<BusinessPage />);
    const scheduled = summary({
      id: "bt7", title: "每周跟进表", status: "completed",
      trigger: {
        kind: "schedule", enabled: true, schedule_text: "每周五 09:00",
        next_fire_at: "2026-12-25T09:00:00+08:00",
        last_fired_at: "2026-12-18T09:00:00+08:00", last_result: "queued",
      },
      trigger_text: "定时 · 每周五 09:00",
    });
    await feed(state([scheduled]));
    fireEvent.click(container.querySelector('[data-task-id="bt7"]') as HTMLElement);
    await feed({ v: 1, type: "business.task", task: detail({ ...scheduled }) });
    expect(screen.getByText("定时 · 每周五 09:00")).toBeTruthy();
    expect(screen.getByText("下次触发")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "暂停自动触发" }));
    await waitFor(() => expect(toggle).toHaveBeenCalledWith("bt7", false));
  });
});

