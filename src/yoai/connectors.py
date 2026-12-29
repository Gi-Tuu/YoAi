"""通用外部服务连接器底座（凭据加密存储、HTTP 容错、连接器注册表）。

设计原则：
- 纯标准库 HTTP（urllib），零新增第三方依赖；自动环境代理 + Windows 系统代理兜底重试；
- 凭据使用 Windows DPAPI（adapters.secret.protect_secret）绑定当前登录用户落盘，绝不明文存储；
  状态视图只返回掩码（末 4 位），明文永不进入日志、异常消息或对话正文；
- 统一错误语义：401/403/404/429/网络错误归一为中文可读 ConnectorError；
- 模型工具与设置界面 IPC 共用同一 Store 与加密文件，实时生效、无需重启。
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, ClassVar

from yoai.adapters.secret import protect_secret, unprotect_secret
from yoai.computer_policy import resolve_data_dir


class ConnectorError(Exception):
    """连接器统一异常：code 用于程序判别，message 为可直接给用户/模型看的中文原因。"""

    def __init__(self, message: str, code: str = "error", status: int = 0, raw_code: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.raw_code = raw_code


def mask_token(token: str) -> str:
    t = str(token or "").strip()
    if not t:
        return ""
    if len(t) <= 6:
        return "****"
    return f"****{t[-4:]}"


def _redact(text: str, secrets: list[str]) -> str:
    out = str(text or "")
    for s in secrets:
        if s and len(s) >= 4:
            out = out.replace(s, "***")
    return out


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    data: Any = None


def _system_proxy_url() -> str:
    """读取 Windows 系统代理（如 Clash 开启系统代理时 127.0.0.1:7891）；未开启返回空串。"""
    if os.name != "nt":
        return ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            enable, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enable:
                return ""
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
            s = str(server or "").strip()
            if not s or "=" in s:  # 含分号的多协议分流脚本地址不强猜
                return ""
            if not s.startswith(("http://", "https://", "socks5://")):
                s = "http://" + s
            return s
    except Exception:  # noqa: BLE001
        return ""


class HttpClient:
    """轻量 HTTP 客户端：优先默认 opener（环境变量代理/直连），网络层失败时用系统代理重试一次。"""

    def __init__(self, default_timeout: int = 25) -> None:
        self.default_timeout = default_timeout
        self._default_opener = urllib.request.build_opener()
        self._sys_opener: Any = None

    def _get_sys_opener(self) -> Any:
        if self._sys_opener is None:
            proxy = _system_proxy_url()
            if proxy:
                handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
                self._sys_opener = urllib.request.build_opener(handler)
            else:
                self._sys_opener = False
        return self._sys_opener

    def request(
        self,
        method: str,
        url: str,
        *,
        token: str = "",
        params: dict[str, Any] | None = None,
        body: Any = None,
        form: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: int | None = None,
    ) -> HttpResponse:
        if params:
            clean_q = {k: v for k, v in params.items() if v is not None and str(v) != ""}
            if clean_q:
                url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(clean_q)
        hdrs = {
            "User-Agent": "YoAi-Desktop-Connector/1.0",
            "Accept": "application/json;q=0.9, */*;q=0.8",
        }
        if headers:
            hdrs.update({k: str(v) for k, v in headers.items()})
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        data_bytes: bytes | None = None
        if isinstance(body, (bytes, bytearray)):
            data_bytes = bytes(body)
            hdrs.setdefault("Content-Type", "application/octet-stream")
        elif form is not None:
            clean_form = {k: v for k, v in form.items() if v is not None}
            data_bytes = urllib.parse.urlencode(clean_form, doseq=True).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
        elif body is not None:
            hdrs["Content-Type"] = "application/json"
            data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data_bytes, headers=hdrs, method=method.upper())
        t_out = max(5, int(timeout or self.default_timeout))

        resp = None
        last_net_err: Exception | None = None
        try:
            resp = self._default_opener.open(req, timeout=t_out)
        except urllib.error.HTTPError as exc:
            return self._parse_error(exc, token)
        except Exception as exc:  # noqa: BLE001
            last_net_err = exc
            sys_opener = self._get_sys_opener()
            if sys_opener and sys_opener is not self._default_opener:
                try:
                    # 用新 Request 对象避免首次请求残留状态
                    req2 = urllib.request.Request(url, data=data_bytes, headers=hdrs, method=method.upper())
                    resp = sys_opener.open(req2, timeout=t_out)
                except urllib.error.HTTPError as exc2:
                    return self._parse_error(exc2, token)
                except Exception as exc2:  # noqa: BLE001
                    last_net_err = exc2
        if resp is None:
            detail = _redact(str(last_net_err or "连接失败"), [token])[:160]
            raise ConnectorError(
                f"网络连接失败（无法访问接口服务器）：{detail}。请检查网络或代理设置。",
                code="network",
            )
        with resp:
            raw = resp.read()
            rheaders = {k.lower(): v for k, v in (resp.headers or {}).items()}
            if not raw:
                return HttpResponse(status=resp.status, headers=rheaders, data=None)
            try:
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
            except Exception:  # noqa: BLE001
                parsed = raw.decode("utf-8", errors="replace")
            return HttpResponse(status=resp.status, headers=rheaders, data=parsed)

    def _parse_error(self, exc: urllib.error.HTTPError, token: str) -> HttpResponse:
        raw = b""
        try:
            raw = exc.read()
        except Exception:  # noqa: BLE001
            pass
        msg = ""
        raw_code = ""
        text_body = raw.decode("utf-8", errors="replace") if raw else ""
        try:
            obj = json.loads(text_body)
            if isinstance(obj, dict):
                msg = str(obj.get("message") or obj.get("error_description") or obj.get("error") or "")[:200]
        except Exception:  # noqa: BLE001
            pass
        if not msg and "<Code>" in text_body:
            # S3 / Cloudflare R2 等 XML 错误格式
            import re as _re
            mc = _re.search(r"<Code>(.*?)</Code>", text_body, _re.S)
            mm = _re.search(r"<Message>(.*?)</Message>", text_body, _re.S)
            raw_code = (mc.group(1).strip() if mc else "")[:40]
            msg = (mm.group(1).strip() if mm else "")[:200]
            if raw_code in ("SignatureDoesNotMatch", "InvalidAccessKeyId", "InvalidToken"):
                raise ConnectorError("R2/S3 凭据无效（Access Key 或 Secret 不正确，请核对后重新导入）。",
                                     code="auth", status=403, raw_code=raw_code)
            msg = f"[{raw_code}] {msg}" if raw_code else msg
        if not msg and text_body and msg != text_body[:160] and "<" not in text_body[:1]:
            msg = text_body[:160]
        msg = _redact(msg, [token])
        code_num = int(exc.code or 0)
        if code_num == 401:
            raise ConnectorError("凭证无效或已过期（401）：请检查或重新填入 Token。", code="auth", status=401)
        if code_num == 429:
            raise ConnectorError("接口请求触发限流（429）：请稍等片刻再试。", code="rate_limit", status=429)
        if code_num in (403, 404):
            if "rate limit" in msg.lower():
                raise ConnectorError("未认证或当前 Token 的接口速率额度已用尽（403 rate limit）：请配置/更新 Token 或稍后再试。",
                                     code="rate_limit", status=403)
            extra = "。" if code_num == 404 else "。私有资源需确认 Token 有对应权限范围"
            raise ConnectorError(
                f"无权限访问或资源不存在（{code_num}）{('：' + msg) if msg else extra}",
                code="forbidden" if code_num == 403 else "not_found", status=code_num, raw_code=raw_code,
            )
        if 400 <= code_num < 500:
            raise ConnectorError(f"请求参数被拒绝（{code_num}）{('：' + msg) if msg else ''}", code="bad_request", status=code_num)
        raise ConnectorError(f"外部服务接口异常（{code_num}）{('：' + msg) if msg else '，请稍后重试'}", code="upstream", status=code_num)


class BaseConnector:
    """外部服务连接器基类：子类定义 read_ops / write_ops 并实现 query / action / test_connection。"""

    service_id: ClassVar[str] = ""
    display_name: ClassVar[str] = ""
    description: ClassVar[str] = ""
    auth_hint: ClassVar[str] = ""
    token_url: ClassVar[str] = ""
    read_ops: ClassVar[tuple[str, ...]] = ()
    write_ops: ClassVar[tuple[str, ...]] = ()
    # 多字段凭据描述（空列表表示单 Token 输入框）；前端据此渲染表单并调用 encode_credential
    fields: ClassVar[list[dict[str, Any]]] = []
    # 工作台钥匙库中匹配本服务钥匙的名称/分组关键词（小写包含匹配）
    key_hints: ClassVar[tuple[str, ...]] = ()

    def encode_credential(self, args: dict[str, Any]) -> str:
        """把界面保存参数编码为传给 save_token 的凭据字符串（子类可多字段编码）。"""
        return str((args or {}).get("token") or "").strip()

    def candidates_from_keys(self, items: list[dict[str, Any]]) -> list[str]:
        """从工作台钥匙库 items（reveal=True）中找出本服务的候选凭据列表。"""
        hints = tuple(h.lower() for h in (self.key_hints or ())) or (self.display_name.lower(),)
        out = []
        for it in items or []:
            blob = f"{it.get('service', '')} {it.get('name', '')}".lower()
            k = str(it.get("key") or "").strip()
            if k and any(h in blob for h in hints if h):
                if k not in out:
                    out.append(k)
        return out

    def test_connection(self, token: str, http: HttpClient) -> dict[str, Any]:
        raise NotImplementedError

    def query(self, op: str, params: dict[str, Any], token: str, http: HttpClient) -> Any:
        raise NotImplementedError

    def action(self, op: str, params: dict[str, Any], token: str, http: HttpClient) -> Any:
        raise NotImplementedError


_REGISTRY: dict[str, BaseConnector] = {}


def register_connector(connector: BaseConnector) -> None:
    sid = str(connector.service_id or "").strip().lower()
    if not sid:
        raise ValueError("connector.service_id 不能为空")
    _REGISTRY[sid] = connector


def get_connector(service: str) -> BaseConnector | None:
    return _REGISTRY.get(str(service or "").strip().lower())


def all_connectors() -> list[BaseConnector]:
    return list(_REGISTRY.values())


class ConnectorStore:
    """连接器凭据与开关本地存储（加密落盘、线程安全、原子写入）。"""

    _instances: ClassVar[dict[str, "ConnectorStore"]] = {}
    _instances_lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(self, data_dir: str | Path | None = None) -> None:
        self.data_dir = resolve_data_dir(data_dir)
        self.path = self.data_dir / "connectors.json"
        self._lock = threading.RLock()

    @classmethod
    def shared(cls, data_dir: str | Path | None = None) -> "ConnectorStore":
        p = str(resolve_data_dir(data_dir))
        with cls._instances_lock:
            inst = cls._instances.get(p)
            if inst is None:
                inst = cls(p)
                cls._instances[p] = inst
            return inst

    def _load(self) -> dict[str, Any]:
        with self._lock:
            if not self.path.exists():
                return {"services": {}}
            try:
                obj = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(obj, dict) and isinstance(obj.get("services"), dict):
                    return obj
            except Exception:  # noqa: BLE001
                pass
            return {"services": {}}

    def _save(self, obj: dict[str, Any]) -> None:
        with self._lock:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)

    def _entry(self, obj: dict[str, Any], service: str) -> dict[str, Any]:
        return dict((obj.get("services") or {}).get(service) or {})

    def get_token(self, service: str) -> str:
        sid = str(service or "").strip().lower()
        e = self._entry(self._load(), sid)
        if e.get("enabled") is False:
            return ""
        return unprotect_secret(str(e.get("token_enc") or ""))

    def get_token_info(self, service: str) -> dict[str, Any]:
        sid = str(service or "").strip().lower()
        e = self._entry(self._load(), sid)
        return {
            "service": sid,
            "configured": bool(unprotect_secret(str(e.get("token_enc") or ""))) and e.get("enabled") is not False,
            "enabled": e.get("enabled") is not False,
            "token_masked": str(e.get("token_hint") or ""),
            "login": str(e.get("login") or ""),
            "scopes": list(e.get("scopes") or []),
            "updated_at": e.get("updated_at") or 0,
        }

    def save_token(self, service: str, token: str, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        sid = str(service or "").strip().lower()
        if sid not in _REGISTRY:
            raise ConnectorError(f"未知的外部服务连接器：{sid or '(空)'}", code="config")
        t = str(token or "").strip()
        if not t:
            raise ConnectorError("Token 不能为空；如需清除已保存的 Token 请使用清除操作。", code="config")
        if len(t) > 512 or any(c in t for c in ("\r", "\n", " ")):
            raise ConnectorError("凭据格式不正确（编码后不应包含空格或换行）。", code="config")
        hint_override = str((meta or {}).get("token_hint") or "")
        with self._lock:
            obj = self._load()
            prev = self._entry(obj, sid)
            entry = {
                "enabled": True,
                "token_enc": protect_secret(t),
                "token_hint": hint_override or mask_token(t),
                "login": str((meta or {}).get("login") or prev.get("login") or ""),
                "scopes": list((meta or {}).get("scopes") or prev.get("scopes") or []),
                "updated_at": int(time.time()),
            }
            obj.setdefault("services", {})[sid] = entry
            self._save(obj)
        return self.get_token_info(sid)

    def update_meta(self, service: str, meta: dict[str, Any]) -> None:
        sid = str(service or "").strip().lower()
        with self._lock:
            obj = self._load()
            e = self._entry(obj, sid)
            if not e:
                return
            if "login" in meta:
                e["login"] = str(meta.get("login") or "")
            if "scopes" in meta:
                e["scopes"] = list(meta.get("scopes") or [])
            obj["services"][sid] = e
            self._save(obj)

    def clear_token(self, service: str) -> dict[str, Any]:
        sid = str(service or "").strip().lower()
        with self._lock:
            obj = self._load()
            obj.get("services", {}).pop(sid, None)
            self._save(obj)
        return self.get_token_info(sid)

    def set_enabled(self, service: str, enabled: bool) -> dict[str, Any]:
        sid = str(service or "").strip().lower()
        with self._lock:
            obj = self._load()
            e = self._entry(obj, sid)
            if not e and not enabled:
                return self.get_token_info(sid)
            if not e:
                raise ConnectorError("尚未配置该服务的 Token，无法启用。", code="config")
            e["enabled"] = bool(enabled)
            obj["services"][sid] = e
            self._save(obj)
        return self.get_token_info(sid)

    def status_view(self) -> list[dict[str, Any]]:
        rows = []
        for c in all_connectors():
            info = self.get_token_info(c.service_id)
            rows.append({
                **info,
                "display_name": c.display_name,
                "description": c.description,
                "auth_hint": c.auth_hint,
                "token_url": c.token_url,
                "fields": list(getattr(c, "fields", []) or []),
                "read_ops": list(c.read_ops),
                "write_ops": list(c.write_ops),
            })
        return rows
