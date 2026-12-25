"""互联端到端加密协议测试（含 RFC 5869 官方测试向量，确保与 Android JCA 实现对齐）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.interop.crypto import (
    FrameCryptoError,
    b64d,
    b64e,
    decrypt_envelope,
    derive_session_key,
    encrypt_envelope,
    generate_pair_secret,
    generate_pid,
    hkdf_sha256,
)


def test_hkdf_sha256_matches_rfc5869_case1():
    # RFC 5869 Appendix A.1：标准测试向量，跨语言 HKDF 实现的硬基准
    ikm = bytes.fromhex("0b" * 22)
    salt = bytes.fromhex("000102030405060708090a0b0c")
    info = bytes.fromhex("f0f1f2f3f4f5f6f7f8f9")
    expected_okm = bytes.fromhex(
        "3cb25f25faacd57a90434f64d0362f2a"
        "2d2d0a90cf1a5a4c5db02d56ecc4c5bf"
        "34007208d5b887185865"
    )
    assert hkdf_sha256(ikm, salt, info, 42) == expected_okm


def test_derive_session_key_symmetric_and_salted():
    secret = generate_pair_secret()
    m_nonce, d_nonce = "m" * 22 + "==", "d" * 22 + "=="
    # 使用合法 base64url 16 字节编码
    m_nonce = b64e(b"\x01" * 16)
    d_nonce = b64e(b"\x02" * 16)
    k1 = derive_session_key(secret, m_nonce, d_nonce)
    k2 = derive_session_key(secret, m_nonce, d_nonce)
    k3 = derive_session_key(secret, d_nonce, m_nonce)  # 顺序反了派生结果必须不同
    assert len(k1) == 32 and k1 == k2 and k1 != k3
    with pytest.raises(FrameCryptoError):
        derive_session_key(b64e(b"short"), m_nonce, d_nonce)


def test_encrypt_decrypt_roundtrip_and_room_binding():
    secret = generate_pair_secret()
    pid = generate_pid()
    key = derive_session_key(secret, b64e(b"\xaa" * 16), b64e(b"\xbb" * 16))
    payload = {
        "type": "task_offer",
        "task_id": "t-001",
        "title": "查一下明天湛江天气 🌤️",
        "goal": "整理成简短简报",
    }
    env1 = encrypt_envelope(key, pid, payload)
    env2 = encrypt_envelope(key, pid, payload)
    assert env1["n"] != env2["n"]  # 相同明文两次加密 nonce 不复用、密文不同
    assert "湛江" not in str(env1) and "task_offer" not in str(env1)  # 外层看不到明文

    assert decrypt_envelope(key, pid, env1) == payload
    # JSON 字符串输入也能直接解
    import json
    assert decrypt_envelope(key, pid, json.dumps(env1)) == payload

    # 跨房间重放（换 pid 或解到别的 expected_pid）→ GCM aad 校验失败
    with pytest.raises(FrameCryptoError):
        decrypt_envelope(key, generate_pid(), env1)
    # 篡改密文一字节 → 认证失败
    tampered = dict(env1)
    raw = bytearray(b64d(env1["d"]))
    raw[0] ^= 0x01
    tampered["d"] = b64e(bytes(raw))
    with pytest.raises(FrameCryptoError):
        decrypt_envelope(key, pid, tampered)
    # 错误密钥 → 失败
    wrong_key = derive_session_key(generate_pair_secret(), b64e(b"\xaa" * 16), b64e(b"\xbb" * 16))
    with pytest.raises(FrameCryptoError):
        decrypt_envelope(wrong_key, pid, env1)


def test_oversize_payload_rejected_before_sending():
    key = derive_session_key(generate_pair_secret(), b64e(b"\xaa" * 16), b64e(b"\xbb" * 16))
    with pytest.raises(FrameCryptoError):
        encrypt_envelope(key, generate_pid(), {"type": "chat", "text": "x" * 65_000})
