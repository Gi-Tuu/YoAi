import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { CanvasNodeCard, type NodeCardCallbacks } from "../src/components/CanvasNodeCard";
import type { CanvasNode } from "../src/components/canvasPresets";

function makeCb(): NodeCardCallbacks {
  return {
    onMouseDownCard: vi.fn(), onStartLink: vi.fn(), onResizeStart: vi.fn(), onContextMenuCard: vi.fn(),
    onPatchNode: vi.fn(), onDeleteNode: vi.fn(), onDeriveImage: vi.fn(), onLightbox: vi.fn(), onOpen3D: vi.fn(),
    onPlayVideo: vi.fn(), onStopVideo: vi.fn(), onRunAction: vi.fn(), onAskYoAiModel: vi.fn(),
    onCancelTask: vi.fn(), onRetryTask: vi.fn(), onDissolveGroup: vi.fn(), onAskYoAiCard: vi.fn(), onRevealAsset: vi.fn(),
    videoRefs: { current: {} },
  };
}

const chainNode = (overrides: Partial<CanvasNode> = {}): CanvasNode => ({
  id: "c1", type: "prompt", title: "创作链 · 森林小屋", prompt: "森林小屋四季短片",
  x: 0, y: 0, w: 380, h: 340,
  meta: {
    kind: "chain", chain_label: "分镜短片", template_key: "storyboard_video",
    chain_state: {
      status: "error", next_index: 1, error: "第2步图片超时",
      steps: [{ title: "分镜脚本", type: "storyboard" }, { title: "分镜画面", type: "image" }, { title: "成片", type: "concat_video" }],
    },
  },
  task: { status: "error", message: "停在第2步", action: "run_chain", params: { ref_ids: ["ref_img_1"] } },
  ...overrides,
});

describe("创作链控制器卡与模板工作流 UI", () => {
  it("链卡展示步骤进度与从断点继续，不渲染生图渠道参数区", () => {
    const cb = makeCb();
    render(<CanvasNodeCard n={chainNode()} selected={false} urls={{}} videoUrl="" keys={[]} blenderOk cb={cb} />);
    expect(screen.getByText("分镜脚本")).toBeTruthy();
    expect(screen.getByText("分镜画面")).toBeTruthy();
    expect(screen.queryByText(/渠道与参数/)).toBeNull();

    const btn = screen.getByRole("button", { name: /从断点继续/ });
    fireEvent.click(btn);
    expect(cb.onRunAction).toHaveBeenCalledTimes(1);
    const calls = (cb.onRunAction as ReturnType<typeof vi.fn>).mock.calls;
    expect(calls.length).toBe(1);
    const call = calls[0] as [string, CanvasNode, Record<string, unknown>];
    const params = call[2];
    expect(call[0]).toBe("run_chain");
    expect(params).toMatchObject({ template: "storyboard_video", resume: true, prompt: "森林小屋四季短片", ref_ids: ["ref_img_1"] });
    expect("fresh" in params).toBe(false);
  });

  it("跑完的链卡提供再跑一轮（fresh 重开，保留上次参数）", () => {
    const cb = makeCb();
    const doneN = chainNode({
      meta: {
        kind: "chain", chain_label: "海报套图", template_key: "poster_pack",
        chain_state: { status: "done", next_index: 4, steps: [{ title: "主视觉" }, { title: "场景" }, { title: "特写" }, { title: "轮播" }] },
      },
      task: { status: "done", action: "run_chain", params: { template: "poster_pack", key_ref: "ms-key-1" } },
    });
    render(<CanvasNodeCard n={doneN} selected={false} urls={{}} videoUrl="" keys={[]} blenderOk cb={cb} />);
    fireEvent.click(screen.getByRole("button", { name: /再跑一轮/ }));
    const params = (cb.onRunAction as ReturnType<typeof vi.fn>).mock.calls[0]?.[2] as Record<string, unknown>;
    expect(params.fresh).toBe(true);
    expect(params.key_ref).toBe("ms-key-1");
    expect(params.resume).toBe(true);
  });

  it("普通生图卡仍保留渠道与参数与生成按钮（不受链卡改动影响）", () => {
    const cb = makeCb();
    const imgPrompt: CanvasNode = {
      id: "p1", type: "prompt", title: "AI 生图", prompt: "猫", x: 0, y: 0, w: 360, h: 400, meta: { kind: "image" },
    };
    render(<CanvasNodeCard n={imgPrompt} selected={false} urls={{}} videoUrl="" keys={[]} blenderOk cb={cb} />);
    expect(screen.getByText(/渠道与参数/)).toBeTruthy();
    expect(screen.getByRole("button", { name: /生成图片/ })).toBeTruthy();
  });

  it("链卡运行中显示取消而不显示底部重跑按钮", () => {
    const cb = makeCb();
    const running = chainNode({ task: { status: "running", message: "创作链 2/3：分镜画面 进行中", action: "run_chain" } });
    render(<CanvasNodeCard n={running} selected={false} urls={{}} videoUrl="" keys={[]} blenderOk cb={cb} />);
    expect(screen.getByRole("button", { name: "取消" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /从断点继续/ })).toBeNull();
  });
});
