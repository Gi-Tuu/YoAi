import { it, expect, vi, afterEach } from "vitest";
import { act, render, screen, fireEvent, cleanup, renderHook } from "@testing-library/react";
import { PageRefresh } from "../src/components/PageRefresh";
import { useConfigDraft } from "../src/hooks/useConfigDraft";
import { ipc } from "../src/lib/ipc";

async function deliver(message: Parameters<typeof ipc.inject>[0]) {
  await act(async () => {
    await new Promise<void>(resolve => {
      const off = ipc.onMessage(row => {
        if (row.type === message.type) { off(); resolve(); }
      });
      ipc.inject(message);
    });
  });
}

afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.useRealTimers(); });

it("waits for both MCP responses and ignores repeated clicks", async () => {
  const status = vi.spyOn(ipc,"getMcpStatus").mockResolvedValue();
  vi.spyOn(ipc,"getMcpConfig").mockResolvedValue();
  render(<PageRefresh source="mcp" />);
  const btn = screen.getByRole("button");
  fireEvent.click(btn);
  fireEvent.click(btn);
  expect(status).toHaveBeenCalledTimes(1);
  await deliver({v:1,type:"mcp.config",text:"{}"});
  expect(btn.textContent).toBe("刷新中");
  await deliver({v:1,type:"mcp.state",status:{config:"",servers:{},tools:[]}});
  await screen.findByText("已更新");
});

it("offers a retry on missing response", () => {
  vi.useFakeTimers();
  vi.spyOn(ipc,"getBoundary").mockResolvedValue();
  render(<PageRefresh source="boundary" />);
  fireEvent.click(screen.getByRole("button"));
  act(() => vi.advanceTimersByTime(10001));
  expect(screen.getByText("重试")).toBeTruthy();
});

it("keeps the draft over refresh and newer edits over an earlier save", async () => {
  vi.spyOn(ipc,"setSkillConfig").mockResolvedValue();
  const {result} = renderHook(() => useConfigDraft("skill","{}"));
  act(() => result.current.edit("first"));
  await deliver({v:1,type:"skill.config",text:"disk"});
  expect(result.current.text).toBe("first");
  act(() => result.current.save());
  act(() => result.current.edit("second"));
  await deliver({v:1,type:"skill.ack",message:"技能配置已保存并重载"});
  expect(result.current.saving).toBe(false);
  expect(result.current.status).toBe("未保存");
  expect(result.current.text).toBe("second");
});
