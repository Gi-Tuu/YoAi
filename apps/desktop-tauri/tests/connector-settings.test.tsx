/** 外部服务连接器设置面板：状态展示、测试并保存（成功清空输入框）、清除二次确认。 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, cleanup, waitFor } from "@testing-library/react";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn(async () => () => {}) }));

import { ConnectorSettings } from "../src/components/ConnectorSettings";
import { ipc } from "../src/lib/ipc";

const baseItem = {
  service: "github",
  display_name: "GitHub",
  description: "连接 GitHub 仓库、Issue 与 PR",
  configured: false,
  token_masked: "",
  enabled: true,
  meta: {},
  token_url: "https://github.com/settings/tokens",
};

describe("ConnectorSettings", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });
  afterEach(() => cleanup());

  it("加载列表并支持测试保存 Token，成功后清空输入框且只显示掩码", async () => {
    let saved = false;
    const spy = vi.spyOn(ipc, "connectorRequest").mockImplementation(async (op) => {
      if (op === "list") {
        return { connectors: [{ ...baseItem, configured: saved, token_masked: saved ? "****1234" : "", meta: saved ? { login: "octocat", scopes: "repo" } : {} }] } as never;
      }
      if (op === "save_token") {
        saved = true;
        return { info: { configured: true }, test: { ok: true, detail: "GitHub 连接正常：octocat", login: "octocat" } } as never;
      }
      return {} as never;
    });

    render(<ConnectorSettings tauri={true} />);
    await screen.findByPlaceholderText(/粘贴 GitHub Personal Access Token/);
    expect(spy).toHaveBeenCalledWith("list");

    const input = screen.getByPlaceholderText(/粘贴 GitHub Personal Access Token/) as HTMLInputElement;
    fireEvent.change(input, { target: { value: "ghp_secret1234" } });
    fireEvent.click(screen.getByRole("button", { name: "测试并保存" }));

    await screen.findByText(/GitHub 连接正常/);
    expect(spy).toHaveBeenCalledWith("save_token", { service: "github", token: "ghp_secret1234" });
    expect((screen.getByPlaceholderText(/输入新 Token 可替换/) as HTMLInputElement).value).toBe("");
    expect(screen.getByText(/@octocat · \*\*\*\*1234/)).toBeTruthy();
  });

  it("保存失败展示错误且不丢已有 Token，清除需二次确认", async () => {
    let configured = true;
    const spy = vi.spyOn(ipc, "connectorRequest").mockImplementation(async (op) => {
      if (op === "list") return { connectors: [{ ...baseItem, configured, token_masked: "****abcd", meta: { login: "tester" } }] } as never;
      if (op === "save_token") throw new Error("GitHub Token 无效或已过期（HTTP 401）。");
      if (op === "clear") {
        configured = false;
        return { info: { configured: false }, connectors: [{ ...baseItem, configured: false }] } as never;
      }
      return {} as never;
    });

    render(<ConnectorSettings tauri={true} />);
    await screen.findByText(/@tester · \*\*\*\*abcd/);

    const input = screen.getByPlaceholderText(/输入新 Token 可替换/);
    fireEvent.change(input, { target: { value: "ghp_bad" } });
    fireEvent.click(screen.getByRole("button", { name: "测试并保存" }));
    await screen.findByText(/HTTP 401/);

    fireEvent.click(screen.getByRole("button", { name: "清除 Token" }));
    expect(spy.mock.calls.some(([op]) => op === "clear")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "确认清除 Token" }));
    await waitFor(() => expect(spy.mock.calls.some(([op]) => op === "clear")).toBe(true));
  });
});
