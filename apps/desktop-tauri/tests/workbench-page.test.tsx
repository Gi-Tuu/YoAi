import { expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";

const native = vi.hoisted(() => ({
  invoke: vi.fn(async (name: string) =>
    name === "workbench_url" ? "http://127.0.0.1:50123" : null),
}));
vi.mock("@tauri-apps/api/core", () => ({ invoke: native.invoke }));

it("按模块打开工作台内嵌页并带主题", async () => {
  vi.stubGlobal("__TAURI_INTERNALS__", {});
  try {
    const { WorkbenchPage } = await import("../src/components/WorkbenchPage");
    const first = render(<WorkbenchPage view="traffic" dark />);
    const frame = await waitFor(() => screen.getByTitle("私人工作台 · 流量") as HTMLIFrameElement);
    expect(frame.getAttribute("src")).toBe(
      "http://127.0.0.1:50123/embed?theme=dark&view=traffic#/traffic");
    const send=vi.spyOn(frame.contentWindow!, "postMessage");
    first.rerender(<WorkbenchPage view="traffic" dark={false}/>);
    expect(screen.getByTitle("私人工作台 · 流量")).toBe(frame);
    expect(frame.getAttribute("src")).toContain("theme=dark");
    expect(send).toHaveBeenCalledWith({type:"yoai-theme",theme:"light"},"*");
    first.unmount();
    render(<WorkbenchPage view="memos" dark={false} />);
    const next = await waitFor(() => screen.getByTitle("私人工作台 · 备忘") as HTMLIFrameElement);
    expect(next.getAttribute("src")).toBe(
      "http://127.0.0.1:50123/embed?theme=light&view=memos#/memos");
  } finally {
    vi.unstubAllGlobals();
  }
});

it("非桌面端给出提示", async () => {
  const { WorkbenchPage } = await import("../src/components/WorkbenchPage");
  render(<WorkbenchPage view="traffic" dark={false} />);
  expect(screen.getByText("私人工作台需要在桌面端中打开")).toBeTruthy();
});