import {describe, it, expect, vi} from "vitest";
import {render, screen, fireEvent} from "@testing-library/react";
import {HistoryRun} from "../src/app/chatRuns";
import {matchHistory} from "../src/lib/historyMatch";

const baseProps = {
  onCopy: vi.fn(), onShare: vi.fn(), onRegenerate: vi.fn(), onFeedback: vi.fn(),
};

describe("重启后历史回放", () => {
  it("带 run_trace 的历史消息恢复执行过程、工具步骤与失败状态徽标和时间戳", () => {
    render(
      <HistoryRun
        text={"[模型网关错误] 网关服务错误（503）：model_maintenance"}
        at="2026-12-22T08:12:38Z"
        idx={79}
        isError={true}
        canRegenerate={false}
        {...baseProps}
        runTrace={{
          state: "failed",
          duration_ms: 64200,
          events: [
            {seq: 1, name: "tool_call", data: {tool: "web_search", arguments: {q: "蜜雪冰城 主题曲"}}},
            {seq: 2, name: "error", data: {error: "model_maintenance 503"}},
          ],
        }}
      />,
    );
    // 执行过程折叠条（用时 + 步数）
    const toggle = screen.getByTitle(/执行过程 · 2 条记录/);
    expect(toggle.textContent).toContain("用时");
    expect(toggle.textContent).toContain("1 步");
    // 失败状态徽标与错误红字
    expect(screen.getByText("失败").className).toBe("state");
    expect(screen.getByText(/⚠️ model_maintenance 503/)).toBeTruthy();
    // 时间戳 <time> 存在且可解析
    const times = document.querySelectorAll("time.run-time");
    expect(times.length).toBeGreaterThan(0);
    // 展开执行过程后能看到具体工具调用与搜索参数
    fireEvent.click(toggle);
    expect(document.querySelector('[title="web_search"]')).not.toBeNull();
    expect(screen.getByText(/model_maintenance 503/)).toBeTruthy();
  });

  it("老会话没有 run_trace 时仍回退显示思考与用时", () => {
    render(
      <HistoryRun
        text="正常回复"
        at="2026-12-21T06:00:00Z"
        idx={5}
        thinking={{run_id: "r1", session_id: "s1", at: "2026-12-21T06:00:00Z", text: "当时想的", input: "问", duration_ms: 3000}}
        canRegenerate={false}
        {...baseProps}
      />,
    );
    fireEvent.click(screen.getByText(/查看思考过程/));
    expect(screen.getByText(/当时想的/)).toBeTruthy();
  });

  it("matchHistory 对同一提问的多次回复按顺序一对一匹配，不串到最后一条", () => {
    const log = [
      {run_id: "r1", session_id: "s", at: "2026-12-21T06:03:08Z", text: "第一次思考", input: "现在看看呢", duration_ms: 1000},
      {run_id: "r2", session_id: "s", at: "2026-12-21T06:13:08Z", text: "第二次思考", input: "现在看看呢", duration_ms: 2000},
    ] as any;
    const history = [
      {role: "user", text: "现在看看呢", at: "2026-12-21T06:03:00Z"},
      {role: "assistant", text: "答1", at: "2026-12-21T06:03:10Z"},
      {role: "user", text: "现在看看呢", at: "2026-12-21T06:13:00Z"},
      {role: "assistant", text: "答2", at: "2026-12-21T06:13:10Z"},
    ];
    const matched = matchHistory(history, log);
    expect(matched[1]?.text).toBe("第一次思考");
    expect(matched[3]?.text).toBe("第二次思考");
  });
});
