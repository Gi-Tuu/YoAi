"""本地凭据保护：Windows 上用 DPAPI（绑定当前登录用户），其他平台退化为可逆编码。

只用于保护用户自定义外部智能体的 API Key，避免 agents 配置文件明文落盘。
不用于通信加密，也不假装是跨机器可迁移的安全存储。
"""

from __future__ import annotations

import base64
import ctypes
import sys

_PREFIX_DPAPI = "dpapi:"
_PREFIX_PLAIN = "plain:"


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.c_uint32),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_transform(data: bytes, *, protect: bool) -> bytes | None:
    if sys.platform != "win32":
        return None
    try:
        # 使用独立 DLL 句柄而非共享 ctypes.windll，避免其他模块给共享函数设置不同
        # _DataBlob argtypes 后互相覆盖引发 ctypes.ArgumentError；并显式声明 64 位指针签名。
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _sig = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
        ]
        crypt32.CryptProtectData.argtypes = _sig
        crypt32.CryptProtectData.restype = ctypes.c_bool
        crypt32.CryptUnprotectData.argtypes = _sig
        crypt32.CryptUnprotectData.restype = ctypes.c_bool
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
    except (AttributeError, OSError):
        return None
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DataBlob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    CRYPTPROTECT_UI_FORBIDDEN = 0x1
    ok = fn(
        ctypes.byref(blob_in),
        None if protect else ctypes.c_wchar_p("yoai"),
        None, None, None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(blob_out),
    )
    if not ok:
        return None
    try:
        out = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)
    return out


def protect_secret(text: str) -> str:
    """把明文凭据转成可落盘字符串；空字符串原样返回。"""
    if not text:
        return ""
    raw = text.encode("utf-8")
    protected = _dpapi_transform(raw, protect=True)
    if protected is not None:
        return _PREFIX_DPAPI + base64.b64encode(protected).decode("ascii")
    return _PREFIX_PLAIN + base64.b64encode(raw).decode("ascii")


def unprotect_secret(token: str) -> str:
    """还原 protect_secret 的结果；格式不对或解密失败返回空串。"""
    if not token:
        return ""
    try:
        if token.startswith(_PREFIX_DPAPI):
            raw = base64.b64decode(token[len(_PREFIX_DPAPI):])
            out = _dpapi_transform(raw, protect=False)
            return out.decode("utf-8") if out is not None else ""
        if token.startswith(_PREFIX_PLAIN):
            return base64.b64decode(token[len(_PREFIX_PLAIN):]).decode("utf-8")
        # 兼容未加前缀的历史值（按明文处理）
        return token
    except Exception:  # noqa: BLE001
        return ""