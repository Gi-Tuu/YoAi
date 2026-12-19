"""通道 HTTP 传输：标准库 urllib 的薄封装，便于测试注入/替换。"""

from __future__ import annotations

import json
import mimetypes
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

USER_AGENT = "YoAi-Channels/1.0"


def _encode_multipart(fields: dict[str, str],
                      files: dict[str, tuple[str, bytes, str]]) -> tuple[bytes, str]:
    boundary = f"----YoAiBoundary{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for name, value in (fields or {}).items():
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        chunks.append(str(value).encode("utf-8"))
        chunks.append(b"\r\n")
    for field, (filename, data, content_type) in (files or {}).items():
        safe = str(filename).replace('"', "_").replace("\r", "").replace("\n", "")
        ctype = content_type or mimetypes.guess_type(str(filename))[0] or "application/octet-stream"
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="{field}"; filename="{safe}"\r\n'.encode())
        chunks.append(f"Content-Type: {ctype}\r\n\r\n".encode())
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def post_multipart(url: str, fields: dict[str, str] | None = None,
                   files: dict[str, tuple[str, bytes, str]] | None = None, *,
                   timeout: float = 30.0) -> tuple[int, str]:
    """POST multipart/form-data（文件上传）。网络异常抛 ChannelHttpError。"""
    body, content_type = _encode_multipart(fields or {}, files or {})
    request = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": content_type, "User-Agent": USER_AGENT},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:  # noqa: S310
            return int(resp.status), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            text = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            text = ""
        return int(exc.code), text
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ChannelHttpError(f"网络错误：{reason}") from exc


class ChannelHttpError(Exception):
    """网络层失败（连不上 / 超时 / DNS）；HTTP 非 2xx 由调用方按状态码处理。"""

    def __init__(self, message: str, status: int = 0, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


def post_json(url: str, payload: Any = None, *, timeout: float = 15.0,
              method: str = "POST") -> tuple[int, str]:
    """POST JSON（payload 为 None 表示空 body）。返回 (status, body text)。

    网络异常抛 ChannelHttpError；HTTP 4xx/5xx 返回对应状态码和响应体，不抛。
    """
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data if data is not None else b"{}",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": USER_AGENT,
        },
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:  # noqa: S310
            return int(resp.status), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        return int(exc.code), body
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ChannelHttpError(f"网络错误：{reason}") from exc