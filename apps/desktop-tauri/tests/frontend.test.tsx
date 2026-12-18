/** 前端回归测试：事件去重、过程行渲染、流式碎片合并（性能相关用数据量断言）。 */
import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { ProcessPanel } from "../src/components/ProcessPanel";
import { Changes } from "../src/components/FileChanges";
import type { ProcEvent } from "../src/hooks/useTaskStream";

// Tauri API 在 jsdom 下不可用，ipc 模块在组件测试里不需要连接
vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn() }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn() }));

describe("ProcessPanel", () => {
  const mk = (n: number): ProcEvent[] =>
    Array.from({ length: n }, (_, i) => ({
      seq: i, name: i % 2 ? "tool_result" : "tool_call",
      data: { tool: `tool_${i}` }, at: i,
    }));

  it("默认折叠：只显示摘要，完全隐藏记录", () => {
    const { container } = render(<ProcessPanel events={mk(10000)} thinking="" />);
    expect(screen.getByText(/10000 条记录/)).toBeTruthy();
    expect(container.querySelectorAll(".proc-row")).toHaveLength(0);
  });

  it("思考默认折叠，只留入口", () => {
    render(<ProcessPanel events={[]} thinking="try, I checked facts" />);
    expect(screen.getByText(/查看思考过程/)).toBeTruthy();
    expect(screen.queryByText(/try, I checked/)).toBeNull();
  });

  it("大量标签+内容同行渲染（标签后无块级元素）", () => {
    const events = mk(3);
    const longResult = "长工具结果".repeat(90) + "结尾可见";
    events[1]!.data.result = longResult;
    const { container } = render(<ProcessPanel events={events} thinking="" />);
    const toggle = screen.getByRole("button", { name: /执行过程/ });
    fireEvent.click(toggle);
    expect(container.querySelector(".process-scroll")).toBeNull();
    const rows = container.querySelectorAll(".proc-row");
    expect(rows).toHaveLength(3);
    expect(rows[1]?.textContent).toContain(longResult);
    rows.forEach((row) => {
      expect(row.querySelector(".proc-label")).toBeTruthy();
      expect(row.textContent).toMatch(/\[(调用工具|工具完成)\]/);
    });
    fireEvent.click(toggle);
    expect(container.querySelectorAll(".proc-row")).toHaveLength(0);
  });

  it("context_compacted 显示压缩明细而非原始 JSON", () => {
    const events: ProcEvent[] = [{
      seq: 0, name: "context_compacted", at: 0,
      data: { compacted_messages: 12, compacted_chars: 18000, summary_chars: 900,
              kept_recent_rounds: 3 },
    }];
    const { container } = render(<ProcessPanel events={events} thinking="" />);
    fireEvent.click(screen.getByRole("button", { name: /执行过程/ }));
    const row = container.querySelector(".proc-row");
    expect(row?.textContent).toContain("[压缩上下文]");
    expect(row?.textContent).toContain("12 条早期消息");
    expect(row?.textContent).toContain("摘要 900 字");
    expect(row?.textContent).not.toContain("compacted_messages");
  });

  it("subagent_completed 显示子代理明细（状态与内部工具）", () => {
    const events: ProcEvent[] = [{
      seq: 0, name: "subagent_completed", at: 0,
      data: { task: "数一下工作区文件", status: "ok", tool_calls: ["file_list"],
              final_preview: "共 3 个", isolated: true, merged_files: ["f.txt"] },
    }];
    const { container } = render(<ProcessPanel events={events} thinking="" />);
    fireEvent.click(screen.getByRole("button", { name: /执行过程/ }));
    const row = container.querySelector(".proc-row");
    expect(row?.textContent).toContain("[子代理]");
    expect(row?.textContent).toContain("✓ 数一下工作区文件（工具：file_list）［隔离·已合并 1 文件］");
  });

  it("工具调用与结果合并为单行，右侧显示 done/failure 状态标记", () => {
    const events: ProcEvent[] = [
      { seq: 0, name: "tool_call", at: 0, data: { tool: "screen_capture" } },
      { seq: 1, name: "tool_result", at: 1, data: { tool: "screen_capture", ok: true } },
      { seq: 2, name: "tool_call", at: 2, data: { tool: "desktop_tree" } },
      { seq: 3, name: "tool_result", at: 3, data: { tool: "desktop_tree", ok: false, error: "boom" } },
    ];
    const { container } = render(<ProcessPanel events={events} thinking="" live />);
    const rows = container.querySelectorAll(".progress-action");
    expect(rows).toHaveLength(2);
    expect(rows[0]?.textContent).toContain("调用工具 screen_capture");
    expect(rows[0]?.querySelector(".progress-status")?.textContent).toBe("done");
    expect(rows[1]?.textContent).toContain("调用工具 desktop_tree");
    expect(rows[1]?.querySelector(".progress-status")?.textContent).toBe("failure");
    expect(rows[1]?.getAttribute("title")).toBe("boom");
    expect(container.textContent).not.toContain("工具完成 screen_capture");
    expect(container.textContent).not.toContain("工具出错 desktop_tree");
  });
});

describe("Changes 撤销按钮", () => {
  it("展开改动行后点击撤销以记录 id 回调（patch_text 记录同样可见可撤）", () => {
    const onRevert = vi.fn();
    render(<Changes onRevert={onRevert} records={[{
      id: "chg1", at: "2026-12-13T00:00:00Z", path: "src/a.py", action: "patch_text",
      added: 1, removed: 1, diff: [], session_id: "s1", project_id: "", run_id: "r1",
    }]} />);
    fireEvent.click(screen.getByText(/个文件已修改/));
    fireEvent.click(screen.getByText(/a\.py/));
    fireEvent.click(screen.getByText("撤销此改动"));
    expect(onRevert).toHaveBeenCalledWith("chg1");
  });
});
