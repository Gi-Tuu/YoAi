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
from pathlib import Path
from typing import Any

from yoai.channels.base import BaseChannel, chunk_text
from yoai.channels.transport import ChannelHttpError, post_json, post_multipart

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
    """企业微信群机器人。支持文本与文件上传。"""

    text_limit = 600   # 企微 text 上限 2048 字节，中文按 3 字节算留足余量
    supports_files = True

    def _upload_url(self) -> str:
        parsed = urllib.parse.urlparse(self._url())
        query = urllib.parse.parse_qs(parsed.query)
        key = (query.get("key") or [""])[0]
        if not key:
            return ""
        return f"{parsed.scheme}://{parsed.netloc}/cgi-bin/webhook/upload_media?key={urllib.parse.quote(key)}&type=file"

    def send_files(self, chat_id: str, paths: list[str], *,
                   caption: str = "") -> tuple[int, str]:
        upload = self._upload_url()
        if not upload:
            return 0, "企微 webhook 缺少 key"
        sent = 0
        last_error = ""
        for raw in paths[:5]:
            path = Path(str(raw or ""))
            try:
                if not path.is_file():
                    last_error = f"文件不存在：{path.name or raw}"
                    continue
                if path.stat().st_size > 20 * 1024 * 1024:
                    last_error = f"文件超过 20MB，跳过：{path.name}"
                    continue
                data = path.read_bytes()
            except OSError as exc:
                last_error = f"读取文件失败：{exc}"
                continue
            try:
                status, body = post_multipart(
                    upload, {}, {"media": (path.name, data, "application/octet-stream")},
                    timeout=60)
            except ChannelHttpError as exc:
                last_error = str(exc)
                continue
            try:
                uploaded: Any = __import__("json").loads(body or "{}")
            except ValueError:
                uploaded = {}
            errcode = uploaded.get("errcode") if isinstance(uploaded, dict) else None
            try:
                ok_code = int(errcode) == 0 if errcode is not None else False
            except (TypeError, ValueError):
                ok_code = False
            if not (200 <= status < 300) or not ok_code:
                last_error = f"企微上传失败：{uploaded.get('errmsg') or f'HTTP {status}'}"
                continue
            media_id = str(uploaded.get("media_id") or "")
            if not media_id:
                last_error = "企微上传未返回 media_id"
                continue
            try:
                status2, body2 = post_json(
                    self._url(), {"msgtype": "file", "file": {"media_id": media_id}}, timeout=15)
                sent_payload: Any = __import__("json").loads(body2 or "{}")
            except (ChannelHttpError, ValueError) as exc:
                last_error = f"企微发送文件失败：{exc}"
                continue
            err2 = sent_payload.get("errcode") if isinstance(sent_payload, dict) else None
            try:
                ok_code2 = int(err2) == 0 if err2 is not None else False
            except (TypeError, ValueError):
                ok_code2 = False
            if 200 <= status2 < 300 and ok_code2:
                sent += 1
            else:
                last_error = f"企微发送文件失败：{sent_payload.get('errmsg') or f'HTTP {status2}'}"
        return sent, last_error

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
    """Discord 频道 webhook（或 bot webhook token 地址）。支持 multipart 文件上传。"""

    text_limit = 1800
    supports_files = True

    def _payload_and_url(self, text: str) -> tuple[str, dict[str, Any]]:
        return self._url(), {"content": text, "username": "YoAi"}

    def _check_response(self, status: int, body: str) -> tuple[bool, str]:
        if 200 <= status < 300:
            return True, ""
        if status == 429:
            return False, f"Discord 限流（429）：{body[:160]}"
        return False, f"Discord 接口 HTTP {status}：{body[:160]}"

    def send_files(self, chat_id: str, paths: list[str], *,
                   caption: str = "") -> tuple[int, str]:
        sent = 0
        last_error = ""
        for index, raw in enumerate(paths[:5]):
            path = Path(str(raw or ""))
            try:
                if not path.is_file():
                    last_error = f"文件不存在：{path.name or raw}"
                    continue
                if path.stat().st_size > 8 * 1024 * 1024:
                    last_error = f"文件超过 8MB，跳过：{path.name}"
                    continue
                data = path.read_bytes()
            except OSError as exc:
                last_error = f"读取文件失败：{exc}"
                continue
            payload: dict[str, Any] = {
                "content": (caption[:1800] if index == 0 and caption else ""),
                "username": "YoAi",
                "attachments": [{"id": 0, "filename": path.name}],
            }
            try:
                status, body = post_multipart(
                    self._url(), {"payload_json": __import__("json").dumps(payload, ensure_ascii=False)},
                    {"files[0]": (path.name, data, "application/octet-stream")}, timeout=60)
            except ChannelHttpError as exc:
                last_error = str(exc)
                continue
            ok, message = self._check_response(status, body)
            if ok:
                sent += 1
                self.last_error = ""
            else:
                last_error = message
                self.last_error = message
        return sent, last_error


WEBHOOK_CHANNEL_TYPES: dict[str, type[_WebhookChannel]] = {
    "feishu": FeishuBotChannel,
    "dingtalk": DingTalkBotChannel,
    "wecom": WecomBotChannel,
    "discord": DiscordWebhookChannel,
}