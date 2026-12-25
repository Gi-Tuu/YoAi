"""互联端到端加密协议（与 docs/INTEROP-MVP-DESIGN.md 第 3 节逐字节对齐）。

跨语言对齐保证：
- HKDF-SHA256 用标准库 hmac/hashlib 按 RFC 5869 实现，Android 侧用 JCA `Mac("HmacSHA256")` 照同一规则 20 行即可实现；
- AES-256-GCM 输出为 `ciphertext || 16-byte tag`，与 Android `Cipher.getInstance("AES/GCM/NoPadding")` 完全一致；
- `cryptography` 仅在真正加解密时懒加载，未开启互联的桌面环境零依赖开销。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
from typing import Any

PID_RE = re.compile(r"^[0-9a-f]{16}$")
HKDF_INFO = b"yoai-interop-v1-aes256"
MAX_PLAINTEXT_BYTES = 60_000  # 留出 nonce/tag/base64/JSON 开销，确保外层单帧 <= 65536


class FrameCryptoError(ValueError):
    """密文信封格式错误、房间不匹配或 GCM 认证失败。"""


def b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64d(text: str) -> bytes:
    s = str(text or "").strip()
    pad = (-len(s)) % 4
    try:
        return base64.urlsafe_b64decode(s + ("=" * pad))
    except Exception as exc:
        raise FrameCryptoError("invalid base64url") from exc


def generate_pair_secret() -> str:
    """32 字节随机主密钥（只通过扫码传递，不经中继）。"""
    return b64e(secrets.token_bytes(32))


def generate_pid() -> str:
    """16 位小写十六进制公开房间号。"""
    return secrets.token_hex(8)


def generate_nonce_b64(nbytes: int = 16) -> str:
    return b64e(secrets.token_bytes(nbytes))


def hkdf_sha256(ikm: bytes, salt: bytes, info: bytes, length: int = 32) -> str | bytes:
    """RFC 5869 HKDF-SHA256（默认返回 32 字节 bytes）。"""
    if length <= 0 or length > 255 * 32:
        raise ValueError("invalid hkdf length")
    if not salt:
        salt = b"\x00" * 32
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out = b""
    block = b""
    counter = 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def derive_session_key(secret_b64: str, mobile_nonce_b64: str, desktop_nonce_b64: str) -> bytes:
    """从 pair_secret 与双方连接 nonce 派生 32 字节会话密钥。

    c_nonce 固定为 mobile 方连接 nonce，s_nonce 固定为 desktop 方连接 nonce。
    """
    secret = b64d(secret_b64)
    if len(secret) != 32:
        raise FrameCryptoError("pair_secret must decode to 32 bytes")
    m_nonce = b64d(mobile_nonce_b64)
    d_nonce = b64d(desktop_nonce_b64)
    if len(m_nonce) != 16 or len(d_nonce) != 16:
        raise FrameCryptoError("handshake nonce must decode to 16 bytes")
    return hkdf_sha256(secret, m_nonce + d_nonce, HKDF_INFO, 32)


def _aesgcm(key: bytes):
    if len(key) != 32:
        raise FrameCryptoError("session key must be 32 bytes")
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM(key)


def encrypt_envelope(session_key: bytes, pid: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not PID_RE.match(str(pid or "")):
        raise FrameCryptoError("invalid pid")
    plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(plaintext) > MAX_PLAINTEXT_BYTES:
        raise FrameCryptoError(f"payload too large ({len(plaintext)} bytes); use LAN transfer for large files")
    nonce = secrets.token_bytes(12)
    ct = _aesgcm(session_key).encrypt(nonce, plaintext, pid.encode("ascii"))
    return {
        "v": 1,
        "type": "enc",
        "pid": pid,
        "n": b64e(nonce),
        "d": b64e(ct),
    }


def decrypt_envelope(session_key: bytes, expected_pid: str, envelope: dict[str, Any] | str) -> dict[str, Any]:
    if isinstance(envelope, str):
        try:
            envelope = json.loads(envelope)
        except json.JSONDecodeError as exc:
            raise FrameCryptoError("envelope is not valid JSON") from exc
    if not isinstance(envelope, dict) or envelope.get("type") != "enc" or envelope.get("v") != 1:
        raise FrameCryptoError("not an enc envelope")
    pid = str(envelope.get("pid") or "")
    if pid != expected_pid:
        raise FrameCryptoError("envelope pid mismatch")
    nonce = b64d(str(envelope.get("n") or ""))
    ct = b64d(str(envelope.get("d") or ""))
    if len(nonce) != 12 or len(ct) < 17:
        raise FrameCryptoError("invalid nonce or ciphertext length")
    from cryptography.exceptions import InvalidTag
    try:
        plaintext = _aesgcm(session_key).decrypt(nonce, ct, pid.encode("ascii"))
    except InvalidTag as exc:
        raise FrameCryptoError("authentication tag verification failed") from exc
    try:
        data = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FrameCryptoError("decrypted payload is not valid JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise FrameCryptoError("decrypted payload must be an object with string 'type'")
    return data
