"""群机器人 webhook 出站通道：飞书 / 钉钉 / 企业微信 / Discord。

只做「推送」：把消息发到群里（任务完成、失败、需要审批等）。
未授权接收消息（入站）不在此实现——那需要各平台的长连接/回调，后续阶段补。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
import urllib.parse
from typing import Any

from yoai.channels.base import BaseChannel, chunk_text
from yoai.channels.transport import ChannelHttpError, post_json

# 仅允许各平台官方 webhook 域名（防 SSRF）；本机回环地址留给测试。
ALLOWED_WEBHOOK_HOSTS: dict[str, tuple[str, ...]] = {
    "feishu": ("open.feishu.cn", "open.larksuite.com"),
    "dingtalk": ("oapi.dingtalk.com",),
    "wecom": ("qyapi.weixin.qq.com",),
    "discord": ("discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"),
}
_LOCAL_HOSTS = ("127.0.0.1", "localhost")


def validate_webhook_url(platform: str, url: str) -> str:
    """返回错误说明；合法返回空字符串。"""
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme not in ("https", "http") or not parsed.hostname:
        return "webhook 地址不是合法的 URL"
    host = parsed.hostname.lower()
    if host in _LOCAL_HOSTS:
        return ""
    if parsed.scheme != "https":
        return "webhook 地址必须使用 https"
    allowed = ALLOWED_WEBHOOK_HOSTS.get(platform, ())
    if host not in allowed and not any(host.endswith("." + a) for a in allowed):
        return f"webhook 域名 {host} 不是 {platform} 官方地址"
    return ""


def _sign_feishu(secret: str, timestamp: str) -> str:
    key = f"{timestamp}\n{secret}".encode("utf-8")
    digest = hmac.new(key, b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def _sign_dingtalk(secret: str, timestamp_ms: str) -> str:
    string_to_sign = f"{timestamp_ms}\n{secret}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), string_to_sign, hashlib.sha256).digest()
    return urllib.parse.quote_plus(base64.b64encode(digest).decode("ascii"))


class _WebhookChannel(BaseChannel):
    """群机器人公共部分：POST JSON、记录错误、测试。"""

    text_limit = 1800

    def __init__(self, platform: str, config: dict[str, Any]) -> None:
        super().__init__(platform, config)
        self.interactive = False

    def _url(self) -> str:
        return str(self.config.get("webhook_url") or "").strip()

    def start(self, on_message=None, on_action=None) -> None:  # noqa: ANN001
        url = self._url()
        err = validate_webhook_url(self.platform, url)
        if err:
            self.last_error = err
            self.running = False
            return
        self.last_error = ""
        self.running = True

    def _payload_and_url(self, text: str) -> tuple[str, dict[str, Any]]:
        raise NotImplementedError

    def _check_response(self, status: int, body: str) -> tuple[bool, str]:
        raise NotImplementedError

    def _post(self, text: str) -> tuple[bool, str]:
        try:
            url, payload = self._payload_and_url(text)
            status, body = post_json(url, payload, timeout=15)
        except ChannelHttpError as exc:
            self.last_error = str(exc)
            return False, str(exc)
        ok, message = self._check_response(status, body)
        if not ok:
            self.last_error = message
        else:
            self.last_error = ""
        return ok, message

    def send_text(self, chat_id: str, text: str, *, buttons=None, reply_to: str = "") -> str | None:  # noqa: ANN001
        if not self.running:
            self.start()
        if not self.running:
            return None
        chunks = chunk_text(str(text or ""), self.text_limit)
        sent = 0
        for chunk in chunks:
            ok, _ = self._post(chunk)
            if not ok:
                if sent == 0:
                    return None
                break
            sent += 1
        return str(sent) if sent else None


class FeishuBotChannel(_WebhookChannel):
    """飞书群自定义机器人。支持加签（secret）。"""

    text_limit = 4000

    def _payload_and_url(self, text: str) -> tuple[str, dict[str, Any]]:
        payload: dict[str, Any] = {"msg_type": "text", "content": {"text": text}}
        secret = str(self.config.get("secret") or "").strip()
        if secret:
            timestamp = str(int(time.time()))
            payload = {"timestamp": timestamp, "sign": _sign_feishu(secret, timestamp), **payload}
        return self._url(), payload

    def _check_response(self, status: int, body: str) -> tuple[bool, str]:
        if status < 200 or status >= 300:
            return False, f"飞书接口 HTTP {status}：{body[:160]}"
        try:
            data = __import__("json").loads(body or "{}")
        except ValueError:
            return False, f"飞书返回无法解析：{body[:160]}"
        code = data.get("code", data.get("StatusCode", 0))
        if int(code or 0) != 0:
            return False, f"飞书返回错误 {code}：{data.get('msg') or data.get('StatusMessage') or ''}"
        return True, ""


class DingTalkBotChannel(_WebhookChannel):
    """钉钉群自定义机器人（加签可选）。"""

    text_limit = 3500

    def _payload_and_url(self, text: str) -> tuple[str, dict[str, Any]]:
        url = self._url()
        secret = str(self.config.get("secret") or "").strip()
        if secret:
            timestamp = str(int(time.time() * 1000))
            sign = _sign_dingtalk(secret, timestamp)
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}timestamp={timestamp}&sign={sign}"
        payload = {"msgtype": "text", "text": {"content": text}}
        return url, payload

    def _check_response(self, status: int, body: str) -> tuple[bool, str]:
        if status < 200 or status >= 300:
            return False, f"钉钉接口 HTTP {status}：{body[:160]}"
        try:
            data = __import__("json").loads(body or "{}")
        except ValueError:
            return False, f"钉钉返回无法解析：{body[:160]}"
        errcode = int(data.get("errcode", 0) or 0)
        if errcode != 0:
            return False, f"钉钉返回错误 {errcode}：{data.get('errmsg', '')}"
        return True, ""


class WecomBotChannel(_WebhookChannel):
    """企业微信群机器人。"""

    text_limit = 600   # 企微 text 上限 2048 字节，中文按 3 字节算留足余量

    def _payload_and_url(self, text: str) -> tuple[str, dict[str, Any]]:
        return self._url(), {"msgtype": "text", "text": {"content": text}}

    def _check_response(self, status: int, body: str) -> tuple[bool, str]:
        if status < 200 or status >= 300:
            return False, f"企微接口 HTTP {status}：{body[:160]}"
        try:
            data = __import__("json").loads(body or "{}")
        except ValueError:
            return False, f"企微返回无法解析：{body[:160]}"
        errcode = int(data.get("errcode", 0) or 0)
        if errcode != 0:
            return False, f"企微返回错误 {errcode}：{data.get('errmsg', '')}"
        return True, ""


class DiscordWebhookChannel(_WebhookChannel):
    """Discord 频道 webhook（或 bot webhook token 地址）。"""

    text_limit = 1800

    def _payload_and_url(self, text: str) -> tuple[str, dict[str, Any]]:
        return self._url(), {"content": text, "username": "YoAi"}

    def _check_response(self, status: int, body: str) -> tuple[bool, str]:
        if 200 <= status < 300:
            return True, ""
        if status == 429:
            return False, f"Discord 限流（429）：{body[:160]}"
        return False, f"Discord 接口 HTTP {status}：{body[:160]}"


WEBHOOK_CHANNEL_TYPES: dict[str, type[_WebhookChannel]] = {
    "feishu": FeishuBotChannel,
    "dingtalk": DingTalkBotChannel,
    "wecom": WecomBotChannel,
    "discord": DiscordWebhookChannel,
}