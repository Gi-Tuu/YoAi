"""Telegram Bot 客户端与连接器注册。

关键约束：
- Bot Token 存 ConnectorStore（Windows DPAPI 加密），异常与 URL 绝不外泄明文 token；
- sendMessage 默认纯文本（不设 parse_mode），避免代码/日志中的 Markdown 特殊字符导致 400；
- 代理：优先 HttpClient（环境变量代理 → 系统代理回退）；仍失败时自动探测本机 7891/7890 端口代理兜底。
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from typing import Any

from yoai.connectors import BaseConnector, ConnectorError, HttpClient, register_connector

_API_ROOT = "https://api.telegram.org"


def _local_proxy_opener() -> Any:
    """本机 Clash/V2ray 常见端口（7891/7890）在监听时构造 HTTP 代理 opener。"""
    for port in (7891, 7890, 10809):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                proxy = f"http://127.0.0.1:{port}"
                return urllib.request.build_opener(
                    urllib.request.ProxyHandler({"http": proxy, "https": proxy})
                )
        except Exception:  # noqa: BLE001
            continue
    return None


class TgClient:
    def __init__(self, token: str, default_timeout: int = 15) -> None:
        self.token = str(token or "").strip()
        if not self.token:
            raise ConnectorError("尚未配置 Telegram Bot Token。", code="config")
        self.http = HttpClient(default_timeout=default_timeout)
        self.default_timeout = default_timeout

    def call(self, method: str, payload: dict[str, Any] | None = None, timeout: int | None = None) -> Any:
        url = f"{_API_ROOT}/bot{self.token}/{method}"
        body = dict(payload or {})
        try:
            r = self.http.request("POST", url, body=body, timeout=timeout or self.default_timeout)
            obj = r.data if isinstance(r.data, dict) else {}
            if not obj.get("ok", True):
                desc = str(obj.get("description") or "Telegram API 返回失败")[:200]
                raise ConnectorError(f"Telegram 接口返回错误：{desc}", code="upstream")
            return obj.get("result")
        except ConnectorError as exc:
            if exc.code == "network":
                # 本机端口代理兜底（适用于未开系统代理但 Clash 内核在跑的场景）
                opener = _local_proxy_opener()
                if opener is not None:
                    try:
                        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                        req = urllib.request.Request(
                            url, data=raw, method="POST",
                            headers={"Content-Type": "application/json"},
                        )
                        with opener.open(req, timeout=timeout or self.default_timeout) as resp:
                            obj = json.loads(resp.read().decode("utf-8", errors="replace"))
                        if not obj.get("ok"):
                            raise ConnectorError(f"Telegram 接口返回错误：{str(obj.get('description'))[:200]}", code="upstream")
                        return obj.get("result")
                    except ConnectorError:
                        raise
                    except urllib.error.HTTPError as he:
                        raise ConnectorError(f"Telegram 请求被拒绝（HTTP {he.code}）", code="bad_request") from None
                    except Exception:
                        pass
            raise ConnectorError(str(exc).replace(self.token, "***"), code=exc.code, status=exc.status) from None
        except Exception as exc:  # noqa: BLE001
            raise ConnectorError(f"Telegram 网络异常：{str(exc).replace(self.token, '***')[:120]}", code="network") from None

    def get_me(self) -> dict[str, Any]:
        return dict(self.call("getMe") or {})

    def send_message(self, chat_id: str, text: str, reply_markup: dict[str, Any] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": str(chat_id),
            # 单条上限 4096 字符；纯文本不解析 Markdown，防代码片段触发解析错误
            "text": str(text or "")[:3800],
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return dict(self.call("sendMessage", payload, timeout=20) or {})

    def edit_message_reply_markup(self, chat_id: str, message_id: int, reply_markup: dict[str, Any] | None = None) -> None:
        self.call("editMessageReplyMarkup", {
            "chat_id": str(chat_id), "message_id": int(message_id),
            "reply_markup": reply_markup or {"inline_keyboard": []},
        })

    def answer_callback_query(self, callback_query_id: str, text: str = "") -> None:
        self.call("answerCallbackQuery", {"callback_query_id": str(callback_query_id), "text": text[:180]}, timeout=10)

    def get_updates(self, offset: int | None = None, limit: int = 50) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"limit": min(100, max(1, limit)), "timeout": 0}
        if offset is not None and offset > 0:
            payload["offset"] = int(offset)
        res = self.call("getUpdates", payload, timeout=20)
        return list(res) if isinstance(res, list) else []


class TelegramConnector(BaseConnector):
    service_id = "telegram"
    display_name = "Telegram Bot"
    key_hints = ("telegram", "botfather")
    description = "Telegram 机器人消息主动触达凭据（Token 加密保存在此，推送开关与 Chat ID 在下方手机通知面板配置）"
    auth_hint = "在 Telegram 中向官方 @BotFather 发送 /newbot 获取的 Bot Token。"
    token_url = "https://t.me/BotFather"
    read_ops = ("test",)
    write_ops = ()

    def test_connection(self, token: str, http: HttpClient) -> dict[str, Any]:
        client = TgClient(token)
        me = client.get_me()
        uname = me.get("username") or "bot"
        return {
            "ok": True, "login": f"@{uname}", "scopes": ["sendMessage"],
            "detail": f"Telegram Bot 连接正常：@{uname}（{me.get('first_name') or ''}）",
            "token_hint": f"{str(token).split(':')[0]}:****{str(token).strip()[-4:]}",
        }

    def query(self, op: str, params: dict[str, Any], token: str, http: HttpClient) -> Any:
        if str(op or "").lower() == "test":
            return self.test_connection(token, http)
        raise ConnectorError("Telegram 连接器仅提供连通测试，请在下方的「手机消息触达」面板配置通知。", code="bad_request")


telegram_connector = TelegramConnector()
register_connector(telegram_connector)
