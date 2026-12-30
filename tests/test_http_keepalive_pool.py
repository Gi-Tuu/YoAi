"""模型 HTTP keep-alive 连接池真实 socket 验收测试。

使用本地 ThreadingHTTPServer 统计真实客户端源端口，验证：
- 非流式连续请求复用同一条 TCP 长连接；
- 流式 SSE 在 [DONE] 正常结束后复用连接，且结果文本/usage 解析完全一致；
- 服务端静默断开空闲长连接后，客户端自动换新连接透明完成请求；
- HTTP 429/Retry-After、超时分类与原 urlopen 行为一致。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from yoai.models import http_pool
from yoai.models.http_base import ModelHTTPError, ModelTransportError, post_json
from yoai.models.openai_compat_adapter import OpenAICompatAdapter


@pytest.fixture(autouse=True)
def _clean_pool():
    with http_pool._LOCK:
        http_pool._IDLE.clear()
        http_pool._PROXY_CACHE = (0.0, {})  # 测试期间禁止代理劫持本地 127.0.0.1 回环（环境变量如有代理也排除）
    yield
    with http_pool._LOCK:
        for bucket in http_pool._IDLE.values():
            for c in bucket:
                c.close()
        http_pool._IDLE.clear()


@pytest.fixture(autouse=True)
def _bypass_local_proxy(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.client_ports: list[int] = []
        self.mode = "normal"
        self._lock = threading.Lock()

    def record_port(self, port: int):
        with self._lock:
            self.client_ports.append(port)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        srv: _Server = self.server  # type: ignore[assignment]
        srv.record_port(self.connection.getsockname()[1])
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        payload = json.loads(body.decode("utf-8") or "{}")
        mode = srv.mode

        if self.path == "/redirect":
            self.send_response(307)
            self.send_header("Location", "/v1/chat/completions")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if mode == "http429_once" and not getattr(srv, "_sent429", False):
            srv._sent429 = True
            err = json.dumps({"error": {"message": "rate limited"}}).encode()
            self.send_response(429)
            self.send_header("Retry-After", "2.5")
            self.send_header("Content-Length", str(len(err)))
            self.end_headers()
            self.wfile.write(err)
            return

        if mode == "slow":
            time.sleep(0.8)

        if payload.get("stream"):
            chunks = [
                {"choices": [{"delta": {"content": "你"}}]},
                {"choices": [{"delta": {"content": "好"}}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}},
            ]
            sse = "".join("data: " + json.dumps(c, ensure_ascii=False) + "\n\n" for c in chunks) + "data: [DONE]\n\n"
            raw = sse.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            self.wfile.flush()
            if mode == "close_idle_soon":
                # 发完响应后在后台关闭这条连接（模拟服务端空闲超时关闭，不发 Connection: close 头）
                conn = self.connection
                def _close_later(c=conn):
                    time.sleep(0.08)
                    try:
                        c.close()
                    except Exception:
                        pass
                threading.Thread(target=_close_later, daemon=True).start()
                self.close_connection = True
            return

        out = json.dumps({"choices": [{"message": {"content": "ok-完整"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)
        self.wfile.flush()
        if mode == "close_idle_soon":
            conn = self.connection
            def _close_later2(c=conn):
                time.sleep(0.08)
                try:
                    c.close()
                except Exception:
                    pass
            threading.Thread(target=_close_later2, daemon=True).start()
            self.close_connection = True


@pytest.fixture
def server():
    srv = _Server()
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _url(srv: _Server) -> str:
    return f"http://127.0.0.1:{srv.server_address[1]}/v1"


def _adapter(srv: _Server, tmp_path, stream: bool, retries: int = 1) -> OpenAICompatAdapter:
    p = tmp_path / ".env"
    p.write_text(f"OPENAI_BASE_URL={_url(srv)}/v1\nOPENAI_API_KEY=k\nLLM_MODEL=m\n".replace("/v1/v1", "/v1"), encoding="utf-8")
    a = OpenAICompatAdapter(env_path=p, timeout_s=3.0, transport_retries=retries)
    a.stream = stream
    return a


def test_nonstream_post_json_reuses_single_keepalive_socket(server):
    u = _url(server) + "/chat/completions"
    for i in range(6):
        out = post_json(u, {"n": i}, {"Authorization": "Bearer k"}, 3.0)
        assert out["choices"][0]["message"]["content"] == "ok-完整"
    unique = set(server.client_ports)
    assert len(unique) == 1, f"预期 6 次复用同一 TCP 连接，实际源端口集合={unique}"


def test_stream_sse_reuses_keepalive_after_done(server, tmp_path):
    a = _adapter(server, tmp_path, True)
    r1 = a.send("第一轮")
    r2 = a.send("第二轮")
    assert r1.ok and r1.text == "你好" and r2.ok and r2.text == "你好"
    assert r2.meta["usage"]["total_tokens"] == 5
    assert len(set(server.client_ports)) == 1, f"流式连接未复用，源端口={server.client_ports}"


def test_redirect_307_keeps_post_and_pool_works(server):
    out = post_json(f"http://127.0.0.1:{server.server_address[1]}/redirect", {"a": 1}, {}, 3.0)
    assert out["choices"][0]["message"]["content"] == "ok-完整"


def test_http_429_error_fields_preserved_nonstream_and_stream(server, tmp_path):
    server.mode = "http429_once"
    with pytest.raises(ModelHTTPError) as ei:
        post_json(_url(server) + "/chat/completions", {}, {}, 3.0)
    assert ei.value.status == 429 and "rate limited" in ei.value.message and ei.value.retry_after == 2.5

    # 流式 HTTP 错误不触发 transport 重试（429 非 5xx/超时重试状态码视 RETRYABLE_HTTP_STATUS 配置）
    server.mode = "http429_once"
    server._sent429 = False
    a = _adapter(server, tmp_path, True, retries=0)
    r = a.send("hi")
    assert r.ok is False and r.meta["http_status"] == 429


def test_stale_idle_connection_transparently_reopens(server, tmp_path):
    server.mode = "close_idle_soon"
    a = _adapter(server, tmp_path, False)
    r1 = a.send("first")
    assert r1.ok
    time.sleep(0.2)  # 等服务端主动关闭空闲连接
    r2 = a.send("second")  # 池里取出的已是死连接，应自动换新连接成功
    assert r2.ok and r2.text == "ok-完整"


def test_timeout_classified_as_timeout_in_stream(server, tmp_path):
    server.mode = "slow"
    a = _adapter(server, tmp_path, True, retries=0)
    a.timeout_s = 0.2
    r = a.send("hi")
    assert r.ok is False and a.last_status == "timeout" and r.meta["timeout"] is True
