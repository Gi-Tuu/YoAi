"""YoAi 设备互联（默认独立、扫码配对、端到端加密、服务器零信任）。"""
from yoai.interop.crypto import (
    FrameCryptoError,
    decrypt_envelope,
    derive_session_key,
    encrypt_envelope,
    generate_pair_secret,
    generate_pid,
    hkdf_sha256,
)

__all__ = [
    "FrameCryptoError",
    "decrypt_envelope",
    "derive_session_key",
    "encrypt_envelope",
    "generate_pair_secret",
    "generate_pid",
    "hkdf_sha256",
]
