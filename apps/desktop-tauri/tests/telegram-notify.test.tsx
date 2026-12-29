/** Telegram 手机消息触达面板：状态展示、自动绑定 Chat ID、发送测试消息与开关即时持久化。 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup, waitFor } from "@testing-library/react";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn(async () => () => {}) }));

import { ConnectorSettings } from "../src/components/ConnectorSettings";
import { ipc } from "../src/lib/ipc";

const baseSettings = {
  enabled: true,
  notify_task_done: true,
  task_min_duration_s: 30,
  notify_task_error: true,
  notify_approval: true,
  quiet_enabled: false,
  quiet_start: "23:30",
  quiet_end: "08:00",
};

describe("TelegramNotifyPanel", () => {
  beforeEach(() => vi.restoreAllMocks());
  afterEach(() => cleanup());

  it("已配置 bot 与绑定会话时显示测试按钮，点击发送测试并切换开关调用 notify.set", async () => {
    let st: Record<string, unknown> = {
      bot_configured: true,
      token_masked: "****oASA",
      bot_username: "GiTuusYoAi_bot",
      chat_bound: true,
      chat_label: "@tester",
      settings: { ...baseSettings },
    };
    const spy = vi.spyOn(ipc, "connectorRequest").mockImplementation(async (op, args) => {
      if (op === "list") {
        return {
          connectors: [
            { service: "telegram", display_name: "Telegram Bot", description: "", configured: true, token_masked: "****oASA", enabled: true, fields: [], token_url: "" },
            { service: "github", display_name: "GitHub", description: "gh", configured: false, token_masked: "", enabled: true, fields: [{ name: "token", label: "Token" }], token_url: "" },
          ],
        } as never;
      }
      if (op === "notify.get") return st as never;
      if (op === "notify.set") {
        const patch = (args as { patch: Record<string, unknown> }).patch;
        st = { ...st, settings: { ...(st.settings as object), ...patch } };
        return st as never;
      }
      if (op === "notify.test") {
        return { ok: true, detail: "测试消息已发送，请查看手机 Telegram。", state: st } as never;
      }
      return st as never;
    });

    render(<ConnectorSettings tauri={true} />);
    await screen.findByText(/手机消息主动触达（Telegram）/);
    // 普通卡片列表里不重复渲染 telegram 卡片，只渲染 github
    await waitFor(() => expect(spy).toHaveBeenCalledWith("list"));
    expect(screen.queryByText("外部服务连接器")).not.toBeNull();

    const testBtn = await screen.findByRole("button", { name: "发送测试消息到手机" });
    fireEvent.click(testBtn);
    await screen.findByText(/测试消息已发送，请查看手机 Telegram。/);

    const master = screen.getByLabelText(/启用主动消息推送（总开关）/) as HTMLInputElement;
    fireEvent.click(master);
    await waitFor(() => expect(spy).toHaveBeenCalledWith("notify.set", { patch: { enabled: false } }, 60000));
  });
});
