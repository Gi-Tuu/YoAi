/** 联网搜索设置：读取脱敏配置、保存草稿、测试结果展示。 */
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, act, cleanup } from "@testing-library/react";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({ listen: vi.fn(async () => () => {}) }));

import { SearchSettings } from "../src/components/SearchSettings";
import { ipc } from "../src/lib/ipc";
import type { SearchConfigInfo, RuntimeMsg } from "../src/types/ipc";

const config: SearchConfigInfo = {
  tavily_enabled: true,
  duckduckgo_enabled: true,
  tavily_api_key: "tvly****3456",
  tavily_api_key_set: true,
  searxng_url: "",
  serper_api_key: "",
  serper_api_key_set: false,
  brave_api_key: "",
  brave_api_key_set: false,
  exa_api_key: "",
  exa_api_key_set: false,
  jina_mode: "off",
  jina_api_key: "",
  jina_api_key_set: false,
  language: "auto",
  providers: [
    { id: "tavily", label: "Tavily（有 key）", configured: true },
    { id: "freeserp", label: "freeserp（兜底）", configured: true },
  ],
};

async function feed(...msgs: RuntimeMsg[]) {
  await act(async () => {
    for (const m of msgs) ipc.inject(m);
    await new Promise((r) => setTimeout(r, 25));
  });
}

describe("SearchSettings", () => {
  beforeEach(() => {
    vi.spyOn(ipc, "getSearchConfig").mockResolvedValue();
    vi.spyOn(ipc, "setSearchConfig").mockResolvedValue();
    vi.spyOn(ipc, "testSearchConfig").mockResolvedValue();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("展示来源并保存草稿；回传脱敏 key 与修改后的 SearXNG 地址", async () => {
    render(<SearchSettings />);
    expect(ipc.getSearchConfig).toHaveBeenCalled();
    await feed({ v: 1, type: "search.config", config });
    expect(screen.getByDisplayValue("tvly****3456")).toBeTruthy();
    expect(screen.getByText("Tavily（有 key）")).toBeTruthy();

    fireEvent.change(screen.getByPlaceholderText(/127\.0\.0\.1:8888/), {
      target: { value: "http://127.0.0.1:8888" },
    });
    fireEvent.change(screen.getByLabelText("测试搜索词"), { target: { value: "Python" } });
    fireEvent.click(screen.getByText("保存并生效"));

    expect(ipc.setSearchConfig).toHaveBeenCalledWith(expect.objectContaining({
      tavily_api_key: "tvly****3456",
      searxng_url: "http://127.0.0.1:8888",
      jina_mode: "off",
    }));
    await feed({
      v: 1, type: "search.config_ack", message: "搜索配置已保存并生效",
      config: { ...config, searxng_url: "http://127.0.0.1:8888" },
    });
    expect(screen.getByText("搜索配置已保存并生效")).toBeTruthy();
  });

  it("解析自定义搜索源 JSON，非法 JSON 不提交", async () => {
    render(<SearchSettings />);
    await feed({ v: 1, type: "search.config", config });
    const custom = screen.getByLabelText("自定义搜索源");
    fireEvent.change(custom, {
      target: { value: JSON.stringify([{
        id: "my_search", url: "https://search.example/api", method: "POST",
        body: { query: "{query}", count: "{size}" }, results_path: "data.items",
      }]) },
    });
    fireEvent.click(screen.getByText("保存并生效"));
    expect(ipc.setSearchConfig).toHaveBeenCalledWith(expect.objectContaining({
      custom_providers: [expect.objectContaining({
        id: "my_search", url: "https://search.example/api",
      })],
    }));
    await feed({
      v: 1, type: "search.config_ack", message: "搜索配置已保存并生效",
      config: { ...config, custom_providers: [{
        id: "my_search", url: "https://search.example/api", method: "POST",
        body: { query: "{query}", count: "{size}" }, results_path: "data.items",
      }] },
    });
    vi.mocked(ipc.setSearchConfig).mockClear();
    fireEvent.change(custom, { target: { value: "{bad json" } });
    fireEvent.click(screen.getByText("保存并生效"));
    expect(ipc.setSearchConfig).not.toHaveBeenCalled();
    expect(screen.getByText(/JSON 解析失败/)).toBeTruthy();
  });

  it("测试草稿并在结束后展示摘要与失败来源", async () => {
    vi.spyOn(ipc, "getSearchConfig").mockResolvedValue();
    render(<SearchSettings />);
    await feed({ v: 1, type: "search.config", config });
    fireEvent.click(screen.getByText("测试当前草稿"));
    expect(ipc.testSearchConfig).toHaveBeenCalledWith(
      expect.objectContaining({ tavily_enabled: true }), "Python 官方文档");

    await feed({
      v: 1,
      type: "search.config_ack",
      message: "搜索测试成功：1 条结果，来源 tavily，用时 120ms",
      config,
      test: {
        ok: true,
        query: "Python 官方文档",
        queries_tried: ["Python 官方文档", "Python 官方文档 下载"],
        count: 1,
        providers: {
          succeeded: ["tavily"],
          failed: [{ provider: "brave", error: "HTTP 401" }],
        },
        elapsed_ms: 120,
        results: [{ title: "Python 官方文档", url: "https://docs.python.org/3/" }],
      },
    });
    expect(screen.getByText(/返回 1 条 · 120ms/)).toBeTruthy();
    expect(screen.getByText("成功：tavily")).toBeTruthy();
    expect(screen.getByText(/失败：brave（HTTP 401）/)).toBeTruthy();
    expect(screen.getByText("Python 官方文档")).toBeTruthy();
  });
});
