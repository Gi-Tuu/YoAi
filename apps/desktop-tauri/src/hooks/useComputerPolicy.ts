import { useCallback, useEffect, useRef, useState } from "react";
import { ipc } from "../lib/ipc";
import type { ComputerFocusMode, ComputerPolicy, ComputerVisionMode } from "../types/ipc";

export const DEFAULT_COMPUTER_POLICY: ComputerPolicy = {
  computer_focus_mode: "auto",
  computer_vision_mode: "auto",
};

export const FOCUS_MODE_DESCRIPTIONS: Record<ComputerFocusMode, string> = {
  auto: "AI 操作软件时优先在后台直接点击和填写，不碰你的鼠标、不切走当前窗口；遇到不支持后台操作的控件会瞬间借用一下前台（约 0.1~0.2 秒）后立刻归还你的焦点和鼠标位置。",
  strict: "绝不切换前台窗口、绝不移动你的鼠标和键盘，完全不打扰你当前工作；代价是部分自绘按钮、组合键或画布类操作会无法完成，工具会如实返回失败而不是强行抢焦点。",
  foreground: "AI 会把目标窗口切到前台，直接移动真实鼠标、敲真实键盘（兼容性最好），但任务运行期间会占用你的鼠标和当前焦点。",
};

export const VISION_MODE_DESCRIPTIONS: Record<ComputerVisionMode, string> = {
  auto: "大多数步骤快速决策（实测速度约为深思模式的 2.7 倍且通过率不降），遇到画面无变化或异常时自动切换带思考链复核自救。适合日常默认使用。",
  fast: "所有步骤都关闭思考链直接输出动作，速度最快；文字规则明确的界面很顺，复杂图标、自绘画布或精细位置判断更容易犹豫出错。",
  thinking: "每一步都先输出完整思考链再动手，复杂软件界面和精细位置判断最稳；代价是整体耗时明显更长。",
};

export function useComputerPolicy() {
  const [policy, setPolicy] = useState<ComputerPolicy>(DEFAULT_COMPUTER_POLICY);
  const [error, setError] = useState("");
  const prevRef = useRef<ComputerPolicy>(DEFAULT_COMPUTER_POLICY);

  useEffect(() => {
    const off = ipc.onMessage((m) => {
      if (m.type !== "computer.policy") return;
      setPolicy(m.policy);
      prevRef.current = m.policy;
      setError("");
    });
    void ipc.getComputerPolicy().catch(() => {
      // 后台尚未就绪时保留默认值显示，不弹错误打扰；用户主动保存失败时再提示。
    });
    return off;
  }, []);

  const updateFocus = useCallback((next: ComputerFocusMode) => {
    const prev = prevRef.current;
    const optimistic: ComputerPolicy = { ...prev, computer_focus_mode: next };
    prevRef.current = optimistic;
    setPolicy(optimistic);
    setError("");
    void ipc.setComputerPolicy({ computer_focus_mode: next }).catch((err) => {
      prevRef.current = prev;
      setPolicy(prev);
      setError(`焦点模式保存失败：${err instanceof Error ? err.message : String(err)}`);
    });
  }, []);

  const updateVision = useCallback((next: ComputerVisionMode) => {
    const prev = prevRef.current;
    const optimistic: ComputerPolicy = { ...prev, computer_vision_mode: next };
    prevRef.current = optimistic;
    setPolicy(optimistic);
    setError("");
    void ipc.setComputerPolicy({ computer_vision_mode: next }).catch((err) => {
      prevRef.current = prev;
      setPolicy(prev);
      setError(`视觉模式保存失败：${err instanceof Error ? err.message : String(err)}`);
    });
  }, []);

  return { policy, error, updateFocus, updateVision };
}
