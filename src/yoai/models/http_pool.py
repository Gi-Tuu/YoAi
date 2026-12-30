"""模型 HTTP keep-alive 连接池（纯标准库，零新增第三方依赖）。

设计要点：
- 复用 http.client.HTTPConnection 长连接，免去每次请求的 TCP/TLS 握手开销。
- 代理与证书策略与 urllib.request.urlopen 完全一致：
  读取 urllib.request.getproxies()（环境变量 + Windows 系统代理）并遵守 proxy_bypass；
  TLS 使用 ssl.create_default_context()（系统根证书库），HTTPS 代理走 HTTP CONNECT 隧道。
- 连接复用安全约束：
  1. 只有响应体完整读到 EOF 且服务端未要求 Connection: close 时才归还空闲池；
  2. 流式响应若在 [DONE] 后提前退出，close() 会短暂排空尾随的分块终止符再归还，
     任何异常或超时路径直接关闭底层 socket，绝不把半截响应连接放回池里污染下一请求；
  3. 取出的旧连接若在请求开始阶段即被对端断开（典型空闲连接过期），静默换新连接重试一次；
     新连接失败不隐藏重试，直接抛给上层由既有 transport_retries / deadline 逻辑接管。
- 仅代理 scheme 为 http:// 或 https:// 时使用连接池，SOCKS 等代理交由上层回退 urllib 处理。
"""

from __future__ import annotations

import http.client
import io
import select
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Iterator

_MAX_IDLE_PER_KEY = 8
_REDIRECT_LIMIT = 4
_PROXY_CACHE_TTL = 5.0

_IDLE: dict[tuple[Any, ...], list[http.client.HTTPConnection]] = {}
_LOCK = threading.Lock()
_SSL_CTX: ssl.SSLContext | None = None
_PROXY_CACHE: tuple[float, dict[str, str]] = (0.0, {})


def _ssl_context() -> ssl.SSLContext:
    global _SSL_CTX
    if _SSL_CTX is None:
        _SSL_CTX = ssl.create_default_context()
    return _SSL_CTX


def _proxies() -> dict[str, str]:
    global _PROXY_CACHE
    now = time.monotonic()
    ts, cached = _PROXY_CACHE
    if now - ts < _PROXY_CACHE_TTL:
        return cached
    with _LOCK:
        if now - _PROXY_CACHE[0] < _PROXY_CACHE_TTL:
            return _PROXY_CACHE[1]
        try:
            p = urllib.request.getproxies()
        except Exception:  # noqa: BLE001 - 代理读取失败按无代理处理
            p = {}
        _PROXY_CACHE = (now, dict(p))
        return _PROXY_CACHE[1]


def _proxy_url_for(scheme: str, host: str, url: str) -> str | None:
    try:
        if urllib.request.proxy_bypass(host):
            return None
    except Exception:  # noqa: BLE001
        pass
    proxies = _proxies()
    p = proxies.get(scheme) or proxies.get("all")
    if p and p.startswith(("http://", "https://")):
        return p
    return None


def _conn_key(scheme: str, host: str, port: int, proxy_url: str | None) -> tuple[Any, ...]:
    return (scheme, host.lower(), port, proxy_url or "")


def _new_conn(parts: urllib.parse.SplitResult, proxy_url: str | None, timeout_s: float,
              tunnel_headers: dict[str, str]) -> http.client.HTTPConnection:
    target_host = parts.hostname or ""
    target_port = parts.port or (443 if parts.scheme == "https" else 80)
    if proxy_url:
        pp = urllib.parse.urlsplit(proxy_url)
        p_host = pp.hostname or ""
        p_port = pp.port or (443 if pp.scheme == "https" else 8080)
        proxy_auth = ""
        if pp.username is not None:
            import base64
            raw_u = f"{urllib.parse.unquote(pp.username)}:{urllib.parse.unquote(pp.password or '')}"
            proxy_auth = "Basic " + base64.b64encode(raw_u.encode("utf-8")).decode("ascii")
        hdrs = dict(tunnel_headers)
        if proxy_auth:
            hdrs["Proxy-Authorization"] = proxy_auth
        if parts.scheme == "https":
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                p_host, p_port, timeout=timeout_s, context=_ssl_context())
            conn.set_tunnel(target_host, target_port, headers=hdrs)
            return conn
        conn = http.client.HTTPConnection(p_host, p_port, timeout=timeout_s)
        return conn
    if parts.scheme == "https":
        return http.client.HTTPSConnection(
            target_host, target_port, timeout=timeout_s, context=_ssl_context())
    return http.client.HTTPConnection(target_host, target_port, timeout=timeout_s)


def _checkout(key: tuple[Any, ...], make_factory: Any) -> tuple[http.client.HTTPConnection, bool]:
    with _LOCK:
        bucket = _IDLE.get(key)
        while bucket:
            conn = bucket.pop()
            if getattr(conn, "sock", None) is not None:
                return conn, True
    return make_factory(), False  # type: ignore[no-any-return]


def _release(key: tuple[Any, ...], conn: http.client.HTTPConnection, reusable: bool) -> None:
    if not reusable:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass
        return
    with _LOCK:
        bucket = _IDLE.setdefault(key, [])
        if len(bucket) < _MAX_IDLE_PER_KEY and conn not in bucket:
            bucket.append(conn)
        else:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def _is_stale_idle_error(exc: BaseException) -> bool:
    if isinstance(exc, (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError,
                        ConnectionAbortedError, ssl.SSLEOFError)):
        return True
    if isinstance(exc, OSError) and isinstance(exc.__cause__, (http.client.RemoteDisconnected, BrokenPipeError)):
        return True
    # socket 关闭/复位类错误码（10053/10054/10038/32 broken pipe/104 reset）
    errno_val = getattr(exc, "errno", None) or getattr(exc, "winerror", None)
    if errno_val in (32, 104, 10038, 10053, 10054):
        return True
    msg = str(exc).lower()
    return "remote end closed connection" in msg or "connection reset" in msg


def _open_response(url: str, method: str, headers: dict[str, str], body: bytes | None,
                   timeout_s: float) -> tuple[http.client.HTTPResponse, tuple[Any, ...], http.client.HTTPConnection, urllib.parse.SplitResult, bool, str, dict[str, str]]:
    """打开响应，返回 (resp, key, conn, parts, is_https, request_target, extra_headers)。"""
    cur_url = url
    cur_method = method
    cur_body = body
    for _hop in range(_REDIRECT_LIMIT + 1):
        parts = urllib.parse.urlsplit(cur_url)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https") or not parts.hostname:
            raise urllib.error.URLError(f"unsupported URL scheme for pool: {cur_url}")
        proxy_url = _proxy_url_for(scheme, parts.hostname, cur_url)
        is_https = scheme == "https"
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        extra_headers: dict[str, str] = {}
        if proxy_url and not is_https:
            target = cur_url  # HTTP 代理绝对 URI 形式
            pp = urllib.parse.urlsplit(proxy_url)
            if pp.username is not None:
                import base64
                raw_u = f"{urllib.parse.unquote(pp.username)}:{urllib.parse.unquote(pp.password or '')}"
                extra_headers["Proxy-Authorization"] = "Basic " + base64.b64encode(raw_u.encode("utf-8")).decode("ascii")
        hdrs = {k: v for k, v in headers.items() if k.lower() != "connection"}
        hdrs.update(extra_headers)
        key = _conn_key(scheme, parts.hostname, parts.port or (443 if is_https else 80), proxy_url)
        conn, reused = _checkout(key, lambda: _new_conn(parts, proxy_url, timeout_s, {}))
        try:
            for attempt_try in (0, 1):
                try:
                    conn.timeout = timeout_s
                    if getattr(conn, "sock", None) is not None:
                        try:
                            conn.sock.settimeout(timeout_s)  # type: ignore[union-attr]
                        except Exception:  # noqa: BLE001
                            pass
                    conn.request(cur_method, target, body=cur_body, headers=hdrs)
                    resp = conn.getresponse()
                    break
                except Exception as exc:  # noqa: BLE001
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                    if reused and attempt_try == 0 and _is_stale_idle_error(exc):
                        conn = _new_conn(parts, proxy_url, timeout_s, {})
                        reused = False
                        continue
                    raise
            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                resp.read()  # 排空响应体后归还连接
                _release(key, conn, not resp.will_close)
                if loc:
                    cur_url = urllib.parse.urljoin(cur_url, loc)
                    if resp.status in (301, 302, 303) and cur_method == "POST":
                        cur_method = "GET"
                        cur_body = None
                    continue
            return resp, key, conn, parts, is_https, target, extra_headers
        except urllib.error.HTTPError:
            raise
        except Exception as exc:  # noqa: BLE001
            _release(key, conn, False)
            raise _map_transport_exc(exc) from None
    raise urllib.error.URLError("redirect loop exceeded")


def _map_transport_exc(exc: BaseException) -> BaseException:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return TimeoutError("timed out")
    if isinstance(exc, urllib.error.URLError):
        return exc
    return urllib.error.URLError(str(exc) or type(exc).__name__)


class PooledStream:
    """与 urllib 响应兼容的最小上下文管理器：__iter__ 按行产出 bytes、close 负责归还或关闭。"""

    def __init__(self, resp: http.client.HTTPResponse, key: tuple[Any, ...],
                 conn: http.client.HTTPConnection, url: str) -> None:
        self._resp = resp
        self._key = key
        self._conn = conn
        self._url = url
        self.status = resp.status
        self.headers = resp.headers
        self._eof = False
        self._closed = False

    def __enter__(self) -> "PooledStream":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.close(drain=(exc_type is None))
        return False

    def readline(self, limit: int = -1) -> bytes:
        try:
            line = self._resp.readline(limit)
            if not line:
                self._eof = True
            return line
        except BaseException:
            self._closed = True
            _release(self._key, self._conn, False)
            raise

    def __iter__(self) -> Iterator[bytes]:
        while True:
            line = self.readline()
            if not line:
                return
            yield line

    def _drain_tail(self) -> bool:
        """流式 [DONE] 提前退出后，非阻塞尽量读完分块终止符；成功读到 EOF 返回 True。"""
        sock = getattr(self._conn, "sock", None)
        if sock is None or self._resp.will_close:
            return False
        old_timeout: float | None = None
        try:
            old_timeout = sock.gettimeout()
            sock.settimeout(0.25)
            for _ in range(6):
                if self._resp.isclosed():
                    self._eof = True
                    return True
                ready, _, _ = select.select([sock], [], [], 0.05)
                if not ready:
                    break
                chunk = self._resp.read1(16384)
                if not chunk:
                    self._eof = True
                    return True
                if len(chunk) < 16384 and self._resp.length in (0, None) and not self._resp.chunked:
                    self._eof = True
                    return True
            if self._resp.length == 0 or self._resp.isclosed():
                self._eof = True
                return True
        except Exception:  # noqa: BLE001 - 排空失败直接弃用该连接
            return False
        finally:
            if sock is not None and not self._eof:
                try:
                    sock.settimeout(old_timeout)
                except Exception:  # noqa: BLE001
                    pass
        return False

    def close(self, drain: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        reusable = False
        if self._eof and not self._resp.will_close:
            reusable = True
        elif drain:
            reusable = self._drain_tail()
        _release(self._key, self._conn, reusable)


def _use_urllib_fallback(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    proxy = _proxy_url_for(parts.scheme.lower(), parts.hostname or "", url)
    return bool(proxy and not proxy.startswith(("http://", "https://")))


def post_bytes(url: str, body: bytes, headers: dict[str, str], timeout_s: float) -> tuple[int, Any, bytes]:
    """发 POST（内部走 keep-alive 池），返回 (status, headers, raw_body)，非 2xx 原样返回状态码由调用方转 ModelHTTPError。"""
    if _use_urllib_fallback(url):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as r:
                return int(r.status), r.headers, r.read()
        except urllib.error.HTTPError as exc:
            return int(exc.code), exc.headers, exc.read()
    resp, key, conn, *_ = _open_response(url, "POST", headers, body, timeout_s)
    try:
        raw = resp.read()
        _release(key, conn, not resp.will_close)
        return int(resp.status), resp.headers, raw
    except Exception as exc:  # noqa: BLE001
        _release(key, conn, False)
        raise _map_transport_exc(exc) from None


class _UrllibStreamAdapter:
    """特殊代理回退路径的 urlopen 包装（接口对齐 PooledStream）。"""

    def __init__(self, cm: Any) -> None:
        self._cm = cm

    def __enter__(self) -> Any:
        return self._cm.__enter__()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        return self._cm.__exit__(exc_type, exc, tb)


def open_stream(req: urllib.request.Request, timeout: float) -> Any:
    """为模型流式调用打开 keep-alive SSE 连接；HTTP >=400 抛 urllib.error.HTTPError（与原 urlopen 契约一致）。"""
    if _use_urllib_fallback(req.full_url):
        return _UrllibStreamAdapter(urllib.request.urlopen(req, timeout=timeout))
    url = req.full_url
    headers = dict(req.header_items())
    # urllib Request.headers 中自定义键首字母大写规范化不影响 HTTP；去掉默认 Connection 保活头
    body = req.data
    if isinstance(body, str):
        body = body.encode("utf-8")
    resp, key, conn, *_ = _open_response(
        url, req.get_method(), headers, body, float(timeout))
    if int(resp.status) >= 400:
        try:
            raw = resp.read(131072)
        except Exception:  # noqa: BLE001
            raw = b""
        finally:
            _release(key, conn, not resp.will_close and not resp.isclosed())
        err = urllib.error.HTTPError(url, int(resp.status), getattr(resp, "reason", "") or "",
                                    resp.headers, io.BytesIO(raw))
        raise err
    return PooledStream(resp, key, conn, url)


def pool_idle_stats() -> dict[int, int]:
    """测试与诊断用：返回当前空闲池规模（连接键哈希 -> 数量），不含敏感地址。"""
    with _LOCK:
        return {hash(k) % 100000: len(v) for k, v in _IDLE.items() if v}
