"""信箱桥适配器 — 把 YoAi 文件信箱包装成 PeerAdapter。

外部 Agent 在目标应用（Trae CN / Qoder 等）里通过 YoAi 信箱 MCP 工具
（yoai_mailbox_pull / yoai_mailbox_reply）取信与回信；这里负责投递与等回信。
只借「传信」原语，不依赖任何第三方桥接项目。
"""

from __future__ import annotations

from typing import Any

from yoai.adapters.base import AdapterResult, PeerAdapter
from yoai.bridge import Mailbox, MailboxError

BRIDGE_TYPES = ("mcp_mailbox",)


class MailboxBridgeAdapter(PeerAdapter):
    """L2 信箱桥：发信即投递，等回信超时不判死（迟到回信由 runtime 轮询取回）。"""

    level = "L2"

    def __init__(
        self,
        name: str,
        mailbox_root: str,
        agent_id: str,
        *,
        bridge_type: str = "mcp_mailbox",
        enabled: bool = True,
        timeout_s: float = 60.0,
        poll_s: float = 0.2,
    ) -> None:
        super().__init__(name, enabled=enabled, timeout_s=timeout_s)
        self.mailbox = Mailbox(mailbox_root)
        self.agent_id = agent_id
        self.bridge_type = bridge_type if bridge_type in BRIDGE_TYPES else "mcp_mailbox"
        self.poll_s = poll_s

    def available(self) -> bool:
        return bool(self.enabled) and self.bridge_type in BRIDGE_TYPES

    def capabilities(self) -> list[str]:
        return ["chat", "bridge", "mailbox", "pull_based", "tasks", "files"]

    def send(self, message: str, files: list[dict[str, Any]] | None = None,
             on_letter: Any = None) -> AdapterResult:
        if not self.enabled:
            return AdapterResult(False, level=self.level, detail="适配器已禁用")
        try:
            letter = self.mailbox.post(self.agent_id, message, files=files or None)
            if callable(on_letter):
                try:
                    on_letter(str(letter["id"]))
                except Exception:  # noqa: BLE001 - 回调失败不能影响投递
                    pass
        except (MailboxError, OSError) as exc:
            return AdapterResult(False, level=self.level, detail=f"投递失败：{exc}")
        reply = self.mailbox.wait_reply_record(
            self.agent_id, letter["id"], self.timeout_s, poll_s=self.poll_s)
        if reply is not None:
            return AdapterResult(
                True, text=str(reply.get("text") or ""), level=self.level,
                meta={"bridge": True, "letter_id": letter["id"],
                      "files": list(reply.get("files") or [])},
            )
        meta: dict[str, Any] = {"bridge": True, "letter_id": letter["id"], "pending": True}
        detail = (f"信件已投递（编号 {letter['id']}），等待对方取信超时（{int(self.timeout_s)} 秒）；"
                  f"对方之后取信并回信时，回信会自动出现在本会话")
        rec = self.mailbox.get(self.agent_id, letter["id"])
        if rec is not None and rec.get("state") == "cancelled":
            meta["cancelled"] = True
            detail = "信件已取消"
        return AdapterResult(False, level=self.level, detail=detail, meta=meta)

    def cancel(self, letter_id: str) -> bool:
        try:
            return self.mailbox.cancel(self.agent_id, letter_id)
        except (MailboxError, OSError):
            return False

    def self_test(self) -> tuple[bool, str]:
        """不替用户发信：只确认信箱目录可写，并给出下一步提示。"""
        if not self.enabled:
            return False, "已停用"
        try:
            directory = self.mailbox.agent_dir(self.agent_id)
            directory.mkdir(parents=True, exist_ok=True)
            probe = directory / ".probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except (OSError, MailboxError) as exc:
            return False, f"信箱目录不可写：{exc}"
        pending = self.mailbox.pending_count(self.agent_id)
        tip = f"信箱已就绪（{pending} 封待取）" if pending else "信箱已就绪"
        return True, f"{tip}：在目标应用里让 Agent 调用 yoai_mailbox_pull 取信、yoai_mailbox_reply 回信（可附带本地文件路径）"

    def describe(self) -> dict[str, Any]:
        data = super().describe()
        data["bridge_type"] = self.bridge_type
        return data