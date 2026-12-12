import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CommsPage } from "../src/components/CommsPage";

vi.mock("@tauri-apps/api/core", () => ({ invoke: vi.fn(async () => {}) }));
vi.mock("@tauri-apps/api/event", () => ({
  listen: vi.fn(async () => () => {}),
}));

describe("通讯页", () => {
  it("头部常驻「不落证据」说明，让人一眼知道通讯不进 RSI", () => {
    render(<CommsPage />);
    expect(screen.getByText(/通讯消息不落证据、不进能力评估/)).toBeTruthy();
    expect(screen.getByText(/对话.*页发送/)).toBeTruthy();
  });
});
