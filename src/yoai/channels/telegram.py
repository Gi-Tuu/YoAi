"""Telegram Bot 适配器：长轮询收消息 + 发消息 + 内联按钮审批。

纯标准库 urllib 实现（无第三方依赖）。收消息在守护线程里跑 getUpdates 长轮询，
通过 host 提供的线程安全回调投递到 asyncio 主循环。
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any

from yoai.channels.base import BaseChannel, ChannelAction, InboundMessage, chunk_text
from yoai.channels.transport import ChannelHttpError, post_json, post_multipart

TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{20,}$")
API_BASE = "https://api.telegram.org"
MAX_TEXT = 4000
CALLBACK_PREFIX = "apv"


class TelegramError(Exception):
    pass


def validate_token(token: str) -> str:
    """返回错误说明；合法返回空字符串。"""
    if not TOKEN_RE.match(str(token or "").strip()):
        return "Telegram bot token 格式不对（应形如 123456:ABC...，从 @BotFather 获取）"
    return ""


class TelegramChannel(BaseChannel):
    interactive = True
    supports_files = True

    def __init__(self, platform: str, config: dict[str, Any]) -> None:
        super().__init__("telegram", config)
        self.username = ""
        self._on_message = None
        self._on_action = None
        self._stop_event: threading.Event | None = None
        self._thread: threading.Thread | None = None

    # ---- API ----
    def _token(self) -> str:
        return str(self.config.get("bot_token") or "").strip()

    def _api(self, method: str, payload: dict[str, Any] | None = None,
             *, timeout: float = 15.0) -> Any:
        url = f"{API_BASE}/bot{self._token()}/{method}"
        try:
            status, body = post_json(url, payload or {}, timeout=timeout)
        except ChannelHttpError as exc:
            raise TelegramError(str(exc)) from exc
        try:
            data = json.loads(body or "{}")
        except ValueError as exc:
            raise TelegramError(f"Telegram 返回无法解析（HTTP {status}）") from exc
        if not isinstance(data, dict) or not data.get("ok"):
            desc = data.get("description") if isinstance(data, dict) else ""
            raise TelegramError(f"Telegram {method} 失败：{desc or f'HTTP {status}'}")
        return data.get("result")

    # ---- 生命周期 ----
    def start(self, on_message=None, on_action=None) -> None:  # noqa: ANN001
        token = self._token()
        if not token:
            self.last_error = "还没有填写 bot token"
            self.running = False
            return
        err = validate_token(token)
        if err:
            self.last_error = err
            self.running = False
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._on_message = on_message
        self._on_action = on_action
        stop_event = threading.Event()
        self._stop_event = stop_event
        self.last_error = ""
        thread = threading.Thread(
            target=self._poll_loop, args=(stop_event,),
            name="yoai-telegram-poll", daemon=True)
        self._thread = thread
        thread.start()

    def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        self.running = False

    def _poll_loop(self, stop_event: threading.Event) -> None:
        offset = 0
        backoff = 1.0
        me: dict[str, Any] | None = None
        first = True
        while not stop_event.is_set():
            try:
                if me is None:
                    me = self._api("getMe", {}, timeout=10)
                    if isinstance(me, dict):
                        self.username = str(me.get("username") or "")
                        self.detail = f"@{self.username}" if self.username else ""
                updates = self._api("getUpdates", {
                    "offset": offset, "timeout": 10,
                    "allowed_updates": ["message", "callback_query"],
                }, timeout=20)
            except TelegramError as exc:
                if first:
                    self.detail = ""
                    first = False
                self.last_error = str(exc)
                self.running = False
                stop_event.wait(min(30.0, backoff))
                backoff = min(30.0, backoff * 2)
                continue
            first = False
            self.last_error = ""
            self.running = True
            backoff = 1.0
            if stop_event.is_set():
                break
            if not isinstance(updates, list):
                continue
            for update in updates:
                if not isinstance(update, dict):
                    continue
                try:
                    offset = max(offset, int(update.get("update_id", 0)) + 1)
                except (TypeError, ValueError):
                    pass
                try:
                    self._dispatch(update)
                except Exception as exc:  # noqa: BLE001
                    self.last_error = f"更新处理失败：{exc}"

    def _dispatch(self, update: dict[str, Any]) -> None:
        if "callback_query" in update and isinstance(update["callback_query"], dict):
            self._handle_callback(update["callback_query"])
            return
        msg = update.get("message")
        if not isinstance(msg, dict):
            return
        chat = msg.get("chat") if isinstance(msg.get("chat"), dict) else {}
        sender = msg.get("from") if isinstance(msg.get("from"), dict) else {}
        chat_id = str(chat.get("id", "") or "")
        if not chat_id:
            return
        text = str(msg.get("text") or msg.get("caption") or "")
        chat_type = "private" if chat.get("type") == "private" else "group"
        name_parts = [str(sender.get("first_name") or ""), str(sender.get("last_name") or "")]
        user_name = " ".join(p for p in name_parts if p).strip() or str(sender.get("username") or "")
        inbound = InboundMessage(
            platform="telegram",
            chat_id=chat_id,
            user_id=str(sender.get("id", "") or ""),
            user_name=user_name,
            chat_title=str(chat.get("title") or chat.get("username") or ""),
            chat_type=chat_type,
            text=text,
            message_id=str(msg.get("message_id", "") or ""),
        )
        if self._on_message is not None:
            self._on_message(inbound)

    def _handle_callback(self, cq: dict[str, Any]) -> None:
        cq_id = str(cq.get("id", "") or "")
        data = str(cq.get("data", "") or "")
        sender = cq.get("from") if isinstance(cq.get("from"), dict) else {}
        msg = cq.get("message") if isinstance(cq.get("message"), dict) else {}
        chat = msg.get("chat") if isinstance(msg.get("chat"), dict) else {}
        parts = data.split(":")
        approved: bool | None = None
        token = ""
        kind = "approval"
        value = ""
        if len(parts) == 3 and parts[0] == CALLBACK_PREFIX and parts[2] in ("0", "1"):
            token = parts[1]
            approved = parts[2] == "1"
        elif len(parts) == 2 and parts[0] == "jbr" and parts[1]:
            kind = "retry"
            value = parts[1]
            approved = True
        elif len(parts) == 3 and parts[0] == "bab" and parts[1] and parts[2] in ("0", "1"):
            kind = "business_approval"
            value = f"{parts[1]}:{parts[2]}"
            approved = parts[2] == "1"
        answer = ("已允许" if approved else "已拒绝") if approved is not None else "已失效"
        if kind == "retry":
            answer = "正在重试"
        elif kind == "business_approval":
            answer = "正在批准业务任务" if approved else "正在驳回业务任务"
        try:
            self._api("answerCallbackQuery", {
                "callback_query_id": cq_id, "text": answer,
            }, timeout=10)
        except TelegramError:
            pass
        if kind == "approval" and (approved is None or not token):
            return
        action = ChannelAction(
            platform="telegram", token=token, approved=bool(approved),
            chat_id=str(chat.get("id", "") or ""),
            message_id=str(msg.get("message_id", "") or ""),
            user_id=str(sender.get("id", "") or ""),
            kind=kind, value=value,
        )
        if self._on_action is not None:
            self._on_action(action)

    # ---- 出站 ----
    def send_text(self, chat_id: str, text: str, *,
                  buttons: list[list[dict[str, str]]] | None = None,
                  reply_to: str = "") -> str | None:
        chunks = chunk_text(str(text or ""), MAX_TEXT)
        if not chunks:
            return None
        last_id: str | None = None
        for index, chunk in enumerate(chunks):
            payload: dict[str, Any] = {
                "chat_id": chat_id, "text": chunk,
                "disable_web_page_preview": True,
            }
            if index == 0 and reply_to:
                payload["reply_to_message_id"] = reply_to
                payload["allow_sending_without_reply"] = True
            if index == 0 and buttons:
                payload["reply_markup"] = {"inline_keyboard": buttons}
            try:
                result = self._api("sendMessage", payload, timeout=20)
            except TelegramError as exc:
                self.last_error = str(exc)
                return last_id
            self.last_error = ""
            if isinstance(result, dict) and result.get("message_id") is not None:
                last_id = str(result["message_id"])
        return last_id

    def send_approval(self, chat_id: str, text: str, token: str) -> str | None:
        buttons = [[
            {"text": "✅ 允许", "callback_data": f"{CALLBACK_PREFIX}:{token}:1"},
            {"text": "❌ 拒绝", "callback_data": f"{CALLBACK_PREFIX}:{token}:0"},
        ]]
        return self.send_text(chat_id, str(text or "")[:MAX_TEXT], buttons=buttons)

    def edit_text(self, chat_id: str, message_id: str, text: str) -> bool:
        if not message_id:
            return False
        payload: dict[str, Any] = {
            "chat_id": chat_id, "message_id": message_id,
            "text": str(text or "")[:MAX_TEXT],
            "disable_web_page_preview": True,
        }
        try:
            self._api("editMessageText", payload, timeout=15)
            return True
        except TelegramError as exc:
            if "message is not modified" in str(exc):
                return True
            self.last_error = str(exc)
            return False

    def send_typing(self, chat_id: str) -> None:
        try:
            self._api("sendChatAction", {"chat_id": chat_id, "action": "typing"}, timeout=8)
        except TelegramError:
            pass

    def send_files(self, chat_id: str, paths: list[str], *,
                   caption: str = "") -> tuple[int, str]:
        """逐个用 sendDocument 上传；单文件上限 40MB。"""
        sent = 0
        last_error = ""
        for index, raw in enumerate(paths[:5]):
            path = Path(str(raw or ""))
            try:
                if not path.is_file():
                    last_error = f"文件不存在：{path.name or raw}"
                    continue
                if path.stat().st_size > 40 * 1024 * 1024:
                    last_error = f"文件超过 40MB，跳过：{path.name}"
                    continue
                data = path.read_bytes()
            except OSError as exc:
                last_error = f"读取文件失败：{exc}"
                continue
            fields: dict[str, str] = {"chat_id": str(chat_id)}
            if index == 0 and caption:
                fields["caption"] = caption[:1000]
            url = f"{API_BASE}/bot{self._token()}/sendDocument"
            try:
                status, body = post_multipart(
                    url, fields, {"document": (path.name, data, "application/octet-stream")},
                    timeout=60)
            except ChannelHttpError as exc:
                last_error = str(exc)
                continue
            try:
                result = json.loads(body or "{}")
            except ValueError:
                result = {}
            if 200 <= status < 300 and isinstance(result, dict) and result.get("ok"):
                sent += 1
                self.last_error = ""
            else:
                desc = result.get("description") if isinstance(result, dict) else ""
                last_error = f"Telegram sendDocument 失败：{desc or f'HTTP {status}'}"
                self.last_error = last_error
        return sent, last_error

    def test(self) -> tuple[bool, str]:
        """校验 token（getMe）；填了通知聊天 ID 则再发一条测试消息。"""
        token = self._token()
        if not token:
            return False, "还没有填写 bot token"
        err = validate_token(token)
        if err:
            return False, err
        try:
            me = self._api("getMe", {}, timeout=10)
        except TelegramError as exc:
            return False, str(exc)
        username = str((me or {}).get("username") or "") if isinstance(me, dict) else ""
        chat_id = str(self.config.get("notify_chat_id") or "").strip()
        if chat_id:
            sent = self.send_text(chat_id, "YoAi 通道测试消息 ✅（收到说明 Telegram 已打通）")
            if sent:
                return True, f"token 有效（@{username}），测试消息已发到 {chat_id}"
            return False, self.last_error or "测试消息发送失败（确认你已和机器人说过话）"
        return True, f"token 有效（@{username}）；填写通知聊天 ID 或直接给机器人发消息即可开始使用"

    def status(self) -> dict[str, Any]:
        data = super().status()
        data["username"] = self.username
        return data