"""通道适配器基类与消息数据结构。"""

from __future__ import annotations

from abc import ABC
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class InboundMessage:
    platform: str
    chat_id: str
    user_id: str
    user_name: str = ""
    chat_title: str = ""
    chat_type: str = "private"   # private / group
    text: str = ""
    message_id: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChannelAction:
    """按钮/内联键盘回调（例如审批：允许 / 拒绝）。"""

    platform: str
    token: str
    approved: bool
    chat_id: str = ""
    message_id: str = ""
    user_id: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    kind: str = "approval"       # approval / retry
    value: str = ""              # retry: 定时任务 job_id


OnMessage = Callable[[InboundMessage], None]
OnAction = Callable[[ChannelAction], None]


def chunk_text(text: str, limit: int) -> list[str]:
    """按长度切分长消息，优先在换行处断开；空文本返回空列表。"""
    if not text:
        return []
    limit = max(1, int(limit))
    chunks: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit + 1)
        if cut < limit // 2:
            cut = limit
        chunks.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
        if not rest:
            break
    if rest:
        chunks.append(rest)
    return chunks


class BaseChannel(ABC):
    """一个平台适配器：收消息（可选）与发消息。"""

    platform = ""
    interactive = False
    supports_files = False

    def __init__(self, platform: str, config: dict[str, Any]) -> None:
        self.platform = platform or self.platform
        self.config = dict(config or {})
        self.running = False
        self.last_error = ""
        self.detail = ""

    # ---- 生命周期（子类按需覆盖）----
    def start(self, on_message: OnMessage | None = None,
              on_action: OnAction | None = None) -> None:
        """启动后台接收（长轮询/长连接）或校验出站配置。"""

    def stop(self) -> None:
        self.running = False

    # ---- 出站 ----
    def send_text(self, chat_id: str, text: str, *,
                  buttons: list[list[dict[str, str]]] | None = None,
                  reply_to: str = "") -> str | None:
        """发一条文本；返回平台消息 id（若可得），失败返回 None。"""
        raise NotImplementedError

    def send_approval(self, chat_id: str, text: str, token: str) -> str | None:
        """发一条审批请求；交互式平台覆盖为带按钮，默认退化为文本指令。"""
        code = str(token or "")[:6].upper()
        hint = ("（超时未回复按拒绝处理）"
                if code and f"短码：{code}" in str(text or "")
                else f"\n\n请回复「允许 {code}」或「拒绝 {code}」（超时未回复按拒绝处理）")
        return self.send_text(chat_id, f"{text}{hint}")

    def edit_text(self, chat_id: str, message_id: str, text: str) -> bool:
        """编辑已发消息（用于把审批按钮消息更新为已处理）；不支持返回 False。"""
        return False

    def send_typing(self, chat_id: str) -> None:
        """输入中状态提示（可选）。"""

    def send_files(self, chat_id: str, paths: list[str], *,
                   caption: str = "") -> tuple[int, str]:
        """发送本地文件（可选）；返回 (成功数量, 错误说明)。不支持的平台返回 0。"""
        return 0, "该平台不支持直接发送文件"

    # ---- 自检（设置页「测试」按钮）----
    def test(self) -> tuple[bool, str]:
        """发一条测试消息验证通道可用；返回 (是否成功, 说明)。子类可覆盖。"""
        if not self.running:
            self.start()
        if not self.running:
            return False, self.last_error or "未配置或未启用"
        sent = self.send_text("", "YoAi 通道测试消息 ✅（收到说明推送已打通）")
        if sent is None:
            return False, self.last_error or "发送失败"
        return True, "测试消息已发送，请到目标群里确认"

    # ---- 状态 ----
    def status(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "enabled": bool(self.config.get("enabled")),
            "interactive": bool(self.interactive),
            "running": bool(self.running),
            "ok": bool(self.running),
            "error": self.last_error,
            "detail": self.detail,
        }