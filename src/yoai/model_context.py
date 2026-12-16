"""模型上下文窗口对齐：按当前模型推导上下文预算与压缩水位（YoAi 侧，纯标准库）。

优先级：环境变量 YOAI_MODEL_CONTEXT_WINDOW（含模型配置页保存的 context_window）
 > 模型名模式表 > 保守默认 128K。
工作预算 = 窗口 × 0.8（向下取整到千 token），压缩阈值再用 Core 的 0.85 折算，
即约窗口的 68% 触发压缩，留出输出/工具结果/摘要调用的余量。
"""

from __future__ import annotations

import os
from typing import Any

DEFAULT_CONTEXT_WINDOW = 128_000
DEFAULT_BUDGET_RATIO = 0.8

# 顺序敏感：更具体的前缀放前面
_MODEL_WINDOWS: tuple[tuple[str, int], ...] = (
    ("claude", 200_000),
    ("gemini", 1_000_000),
    ("gpt-4.1", 1_000_000),
    ("gpt-4o", 128_000),
    ("gpt-5", 400_000),
    ("deepseek", 128_000),
    ("spark", 128_000),
    ("glm", 128_000),
    ("qwen", 128_000),
    ("kimi", 128_000),
    ("moonshot", 128_000),
    ("llama", 128_000),
)


def provider_model_name(model: Any) -> str:
    """从任意包装链（Expert→Gateway→Adapter）里取模型名；取不到返回空串。"""
    node = model
    seen: set[int] = set()
    for _ in range(6):
        if node is None or id(node) in seen:
            break
        seen.add(id(node))
        config = getattr(node, "_config", None)
        if callable(config):
            try:
                parts = config()
                if isinstance(parts, (tuple, list)) and len(parts) >= 3 and parts[2]:
                    return str(parts[2]).strip()
            except Exception:  # noqa: BLE001
                pass
        nxt = getattr(node, "base", None) or getattr(node, "adapter", None)
        if nxt is None or nxt is node:
            break
        node = nxt
    for attr in ("model", "model_name", "name"):
        val = getattr(model, attr, None)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def resolve_context_window(model_name: str = "", configured: int | None = None) -> tuple[int, str]:
    """返回 (窗口 token 数, 来源)。来源：env / config / model / default。"""
    if isinstance(configured, (int, float)) and int(configured) > 0:
        return int(configured), "config"
    raw_env = os.environ.get("YOAI_MODEL_CONTEXT_WINDOW", "").strip()
    if raw_env:
        try:
            value = int(float(raw_env))
            if value > 0:
                return value, "env"
        except ValueError:
            pass
    name = str(model_name or "").lower()
    for pattern, window in _MODEL_WINDOWS:
        if pattern in name:
            return window, "model"
    return DEFAULT_CONTEXT_WINDOW, "default"


def budget_for_model(model_name: str = "", configured: int | None = None) -> dict[str, Any]:
    """推导工作预算、压缩触发阈值与保留最近轮数。"""
    window, source = resolve_context_window(model_name, configured)
    budget = max(4_000, int(window * DEFAULT_BUDGET_RATIO / 1000) * 1000)
    keep_recent_rounds = 2 if window <= 64_000 else 3
    return {
        "model": str(model_name or ""),
        "window_tokens": window,
        "budget_tokens": budget,
        "hard_tokens": int(budget * 0.85),
        "keep_recent_rounds": keep_recent_rounds,
        "source": source,
    }