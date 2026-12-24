"""历史落库清洗与护栏配对抑制（2026-12-24，阶段 1.4）。

问题背景：
1. Core 每轮把传给 `core.astream(task)` 的整段 `task` 原样 append_history(role="user")，
   于是前置的知识块、任务板快照、`【当前请求】` 包装、Plan/Goal 模式说明全部混进长期历史；
2. runtime 护栏追问把内部 nudge 当 user 消息 append_history，随后紧跟一条 assistant 回答，
   下一轮模型看到“内部指令 → 回答”，下一轮用户提问时误以为这是用户自己的对话。

做法（不改 Core 源码，全部在 YoAi 的 ConversationMemory.append_history 包装层处理）：
- `HistoryWritePolicy` 经 contextvars 传一次 run 的策略：主轮 `user_override` 存干净原文；
  护栏轮 `suppress_pair` 跳过本 stream 的 user+assistant 成对落库（避免孤儿 assistant）。
- 兜底纯函数：即使外部直接 `core.astream` 或测试绕过 runtime contextvar，
  也会剥离 `【当前请求】` / `用户请求：` 包装前缀、识别固定 nudge 前缀并跳过紧邻的配对 assistant。
"""
from __future__ import annotations

import contextlib
from contextvars import ContextVar
from dataclasses import dataclass, is_dataclass, replace
from types import SimpleNamespace
from typing import Any, Iterator


@dataclass
class HistoryWritePolicy:
    """一次流式 run 的历史写入策略（同一 run 内只作用于首个 user 及其配对 assistant）。"""

    user_override: str | None = None   # 主轮：首个 user 落库改用这段干净文本
    suppress_pair: bool = False        # 护栏轮：跳过首个 user 与紧随的 assistant 落库
    user_seen: bool = False


current_write_policy: ContextVar[HistoryWritePolicy | None] = ContextVar(
    "yoai_history_write_policy", default=None
)


@contextlib.contextmanager
def history_write_scope(policy: HistoryWritePolicy) -> Iterator[HistoryWritePolicy]:
    token = current_write_policy.set(policy)
    try:
        yield policy
    finally:
        try:
            current_write_policy.reset(token)
        except Exception:  # noqa: BLE001 - 跨 task reset 兜底
            pass


# 护栏内部提示固定前缀（与各 prompt 生成函数的开头是同一来源常量，不靠模糊猜测）
_NUDGE_PREFIXES = (
    "你上一条回复宣称已经完成了",
    "系统检测到你在上一轮回复里承诺了要继续/重试某个操作",
    "上一轮任务已经结束，但自动验收发现目标可能没有达成：",
    "收尾自检：本轮执行了高风险操作（",
)


def is_internal_nudge_text(text: str) -> bool:
    s = str(text or "").lstrip()
    return any(s.startswith(p) for p in _NUDGE_PREFIXES)


def clean_user_history_text(text: str) -> str:
    """从拼装进 core.astream 的文本里提取真实用户原文。"""
    s = str(text or "")
    # 知识 / 任务板注入块："\n\n【当前请求】\n" + 原文（或纯边界开头）
    marker = "【当前请求】\n"
    idx = s.rfind("\n\n" + marker)
    if idx >= 0:
        s = s[idx + len("\n\n" + marker):]
    elif s.startswith(marker):
        s = s[len(marker):]
    # Plan / Goal 模式包装（agent_modes.build_mode_input）：以 "用户请求：" 作尾界
    if s.startswith("【当前处于 Plan") or s.startswith("【当前处于 Goal"):
        p_idx = s.rfind("\n\n用户请求：\n")
        if p_idx >= 0:
            s = s[p_idx + len("\n\n用户请求：\n"):]
    return s


def with_updated_content(message: Any, text: str) -> Any:
    """在不改变原对象的前提下替换 content（兼容 dataclass / pydantic / 普通对象）。"""
    try:
        if hasattr(message, "model_copy"):
            return message.model_copy(update={"content": text})
    except Exception:  # noqa: BLE001
        pass
    try:
        if is_dataclass(message) and not isinstance(message, type):
            return replace(message, content=text)
    except Exception:  # noqa: BLE001
        pass
    try:
        return type(message)(role=getattr(message, "role", "user"), content=text)
    except Exception:  # noqa: BLE001
        return SimpleNamespace(role=getattr(message, "role", "user"), content=text)
