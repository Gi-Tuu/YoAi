"""真实模型适配器测试：解析、错误路径、key 不回显、usage。

用假响应 + monkeypatch post_json，不真联网、不碰真实 key。
真实调用已在 docs/AGENT-PROBE.md 记录（HTTP 200 + 真实回答）。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pytest  # noqa: E402

from yoai.models.deepseek_adapter import DeepSeekAnthropicAdapter, _extract_text as ds_extract  # noqa: E402
from yoai.models.http_base import ModelHTTPError, ModelTransportError, read_env_file  # noqa: E402
from yoai.models.suanli_adapter import SuanliAdapter, _extract_text as sl_extract  # noqa: E402


# --- 解析 ---
def test_anthropic_extract_skips_thinking():
    data = {
        "content": [
            {"type": "thinking", "thinking": "内部思考"},
            {"type": "text", "text": "收到"},
        ],
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }
    text, usage = ds_extract(data)
    assert text == "收到" and "内部思考" not in text
    assert usage["total_tokens"] == 15


def test_openai_extract():
    data = {
        "choices": [{"message": {"content": "你好"}}],
        "usage": {"prompt_tokens": 8, "completion_tokens": 2, "total_tokens": 10},
    }
    text, usage = sl_extract(data)
    assert text == "你好" and usage["total_tokens"] == 10


def test_suanli_extract_falls_back_to_reasoning_when_content_empty():
    """deepseek 思考模型 content=None 时，答案在 reasoning_content，不能丢。

    真实事故：第一轮 LongMemEval 11 题空文本，根因就在这里。
    """
    data = {
        "choices": [{"message": {
            "content": None,
            "reasoning_content": "The user said the limit was increased to two cups.",
        }}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }
    text, usage = sl_extract(data)
    assert "two cups" in text and usage["total_tokens"] == 15


def test_suanli_extract_prefers_content_over_reasoning():
    """有正式 content 时优先用它，不把思考过程当答案。"""
    data = {
        "choices": [{"message": {
            "content": "正式答案",
            "reasoning_content": "内部思考过程",
        }}],
        "usage": {},
    }
    text, _ = sl_extract(data)
    assert text == "正式答案" and "内部思考" not in text


def test_read_env_file(tmp_path):
    p = tmp_path / ".env"
    p.write_text("# comment\nA=1\nB=\"quoted\"\nC='single'\nD\n", encoding="utf-8")
    d = read_env_file(p)
    assert d == {"A": "1", "B": "quoted", "C": "single"}


# --- 成功路径（假响应） ---
def test_deepseek_success_with_fake_response(monkeypatch):
    import yoai.models.deepseek_adapter as mod
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://fake")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "sk_fake_secret")
    monkeypatch.setenv("ANTHROPIC_MODEL", "fake-model")

    def fake_post(url, payload, headers, timeout):
        assert headers["x-api-key"] == "sk_fake_secret"
        return {"content": [{"type": "text", "text": "真回答"}],
                "usage": {"input_tokens": 3, "output_tokens": 2}}

    monkeypatch.setattr(mod, "post_json", fake_post)
    a = DeepSeekAnthropicAdapter()
    assert a.available() is True
    r = a.send("hi")
    assert r.ok is True and r.text == "真回答"
    assert "sk_fake_secret" not in r.detail and "sk_fake_secret" not in str(r.meta)


def test_suanli_success_with_fake_response(monkeypatch, tmp_path):
    import yoai.models.suanli_adapter as mod
    p = tmp_path / ".env"
    p.write_text("OPENAI_BASE_URL=https://fake/v1\nOPENAI_API_KEY=<fake-key>\n"
                 "LLM_MODEL=fake-model\n", encoding="utf-8")

    def fake_post(url, payload, headers, timeout):
        assert headers["Authorization"] == "Bearer <fake-key>"
        return {"choices": [{"message": {"content": "算里回答"}}],
                "usage": {"total_tokens": 9}}

    monkeypatch.setattr(mod, "post_json", fake_post)
    a = SuanliAdapter(env_path=p)
    a.stream = False   # 本测试验证非流式路径（SSE 路径另测）
    r = a.send("hi")
    assert r.ok is True and r.text == "算里回答"
    assert "<fake-key>" not in r.detail and "<fake-key>" not in str(r.meta)


# --- 错误路径 ---
def test_http_error_friendly(monkeypatch):
    import yoai.models.deepseek_adapter as mod
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://fake")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "k")
    monkeypatch.setenv("ANTHROPIC_MODEL", "m")

    def bad(url, payload, headers, timeout):
        raise ModelHTTPError(429, "rate limited")

    monkeypatch.setattr(mod, "post_json", bad)
    r = DeepSeekAnthropicAdapter().send("hi")
    assert r.ok is False and "429" in r.detail and "额度" in r.detail


def test_transport_error(monkeypatch):
    import yoai.models.suanli_adapter as mod
    def bad(url, payload, headers, timeout):
        raise ModelTransportError("connection refused")

    monkeypatch.setattr(mod, "post_json", bad)
    r = SuanliAdapter(env_path=Path("/nonexistent")).send("hi")
    assert r.ok is False  # 先因配置缺失返回，不打网络
    # 造一个能通过的假 .env 再测 transport
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / ".env"
        p.write_text("OPENAI_BASE_URL=https://fake\nOPENAI_API_KEY=k\nLLM_MODEL=m\n", encoding="utf-8")
        r2 = SuanliAdapter(env_path=p).send("hi")
        assert r2.ok is False and "连接失败" in r2.detail


def test_transport_retry_then_success(monkeypatch, tmp_path):
    """transport 抖动应重试，HTTP 错误不应重试（避免放大限流）。"""
    import yoai.models.suanli_adapter as mod
    from yoai.models.http_base import ModelHTTPError, ModelTransportError

    p = tmp_path / ".env"
    p.write_text("OPENAI_BASE_URL=https://fake\nOPENAI_API_KEY=k\nLLM_MODEL=m\n", encoding="utf-8")

    # transport 失败2次后成功 → 共3次尝试
    calls = []
    def flaky(url, payload, headers, timeout):
        calls.append(url)
        if len(calls) < 3:
            raise ModelTransportError("simulated timeout")
        return {"choices": [{"message": {"content": "ok"}}]}
    monkeypatch.setattr(mod, "post_json", flaky)
    monkeypatch.setattr(mod, "retry_delay", lambda *a, **k: 0)
    adapter = SuanliAdapter(env_path=p, transport_retries=2)
    adapter.stream = False   # 本测试验证非流式重试（SSE 路径另测）
    r = adapter.send("hi")
    assert r.ok is True and len(calls) == 3

    # HTTP 429 属于限流瞬态错误：按次数退避重试；401 等认证错误不重试
    calls.clear()
    def rate_limited(url, payload, headers, timeout):
        calls.append(url)
        raise ModelHTTPError(429, "rate limited")
    monkeypatch.setattr(mod, "post_json", rate_limited)
    limited = SuanliAdapter(env_path=p, transport_retries=3)
    limited.stream = False
    r2 = limited.send("hi")
    assert r2.ok is False and "429" in r2.detail and len(calls) == 4

    # 401 认证错误不重试
    calls.clear()
    def unauthorized(url, payload, headers, timeout):
        calls.append(url)
        raise ModelHTTPError(401, "bad key")
    monkeypatch.setattr(mod, "post_json", unauthorized)
    denied = SuanliAdapter(env_path=p, transport_retries=3)
    denied.stream = False
    assert denied.send("hi").ok is False
    assert len(calls) == 1

    # Retry-After 优先级高于指数退避
    delays = []
    monkeypatch.setattr(mod, "retry_delay", lambda exc, attempt, **k: delays.append(getattr(exc, "retry_after", None)) or 0)
    calls.clear()
    def limited_then_ok(url, payload, headers, timeout):
        calls.append(url)
        if len(calls) == 1:
            raise ModelHTTPError(429, "slow down", retry_after=7.0)
        return {"choices": [{"message": {"content": "ok"}}]}
    monkeypatch.setattr(mod, "post_json", limited_then_ok)
    ra = SuanliAdapter(env_path=p, transport_retries=1)
    ra.stream = False
    assert ra.send("hi").ok is True and len(calls) == 2
    assert delays and delays[0] == 7.0


def test_missing_config_is_unavailable(tmp_path):
    a = SuanliAdapter(env_path=tmp_path / "missing.env")
    assert a.available() is False
    r = a.send("hi")
    assert r.ok is False and "缺少" in r.detail


def test_suanli_stream_sse(monkeypatch, tmp_path):
    """OpenAI 兼容 SSE：content/reasoning 增量进 outbox，tool_calls 聚合。"""
    import json
    import yoai.models.suanli_adapter as mod

    p = tmp_path / ".env"
    p.write_text("OPENAI_BASE_URL=https://fake/v1\nOPENAI_API_KEY=k\nLLM_MODEL=m\n",
                 encoding="utf-8")

    lines = [
        'data: ' + json.dumps({"choices": [{"delta": {"reasoning_content": "先查"}}]}),
        'data: ' + json.dumps({"choices": [{"delta": {"content": "你"}}]}),
        'data: ' + json.dumps({"choices": [{"delta": {"content": "好"}}]}),
        'data: ' + json.dumps({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "c1", "function": {"name": "lookup", "arguments": '{"q":'}}
        ]}}]}),
        'data: ' + json.dumps({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": '"x"}'}}
        ]}}]}),
        'data: ' + json.dumps({"usage": {"prompt_tokens": 5, "completion_tokens": 3}}),
        'data: [DONE]',
    ]

    class _Resp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def __iter__(self):
            return iter([(line + "\n").encode() for line in lines])

    import urllib.request
    import yoai.models.openai_compat_adapter as _oca
    monkeypatch.setattr(_oca, "open_stream", lambda req, timeout: _Resp())
    a = SuanliAdapter(env_path=p)
    assert a.stream is True
    r = a.send("hi")
    assert r.ok is True and r.text == "你好"
    assert a.drain_text() == [(0, "你"), (0, "好")]
    assert a.drain_thinking() == ["先查"]
    # 扁平格式（与 GatewayModelProvider / 非流式路径一致）
    assert r.tool_calls and r.tool_calls[0]["name"] == "lookup"
    assert r.tool_calls[0]["arguments"] == {"q": "x"}
    assert "function" not in r.tool_calls[0]
    assert r.meta["usage"]["prompt_tokens"] == 5
    assert r.meta["usage"]["completion_tokens"] == 3
    assert a.drain_text() == []   # drain 后清空


def test_suanli_stream_transport_retry_rolls_back_partial(monkeypatch, tmp_path):
    """流式 transport 抖动应重连；失败轮已推入 outbox 的半截增量必须回滚。"""
    import json
    import urllib.request

    p = tmp_path / ".env"
    p.write_text("OPENAI_BASE_URL=https://fake/v1\nOPENAI_API_KEY=k\nLLM_MODEL=m\n",
                 encoding="utf-8")

    def sse(text: str) -> str:
        return "data: " + json.dumps({"choices": [{"delta": {"content": text}}]})

    class _PartialThenFail:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def __iter__(self):
            yield (sse("半截") + "\n").encode()
            raise TimeoutError("stalled")   # 模拟 socket 卡住

    class _Good:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def __iter__(self):
            return iter([(sse("好") + "\n").encode(), b"data: [DONE]\n"])

    calls = []
    def flaky(req, timeout):
        calls.append(timeout)
        return _PartialThenFail() if len(calls) == 1 else _Good()

    import yoai.models.openai_compat_adapter as _oca
    monkeypatch.setattr(_oca, "open_stream", flaky)
    monkeypatch.setattr("time.sleep", lambda _s: None)   # 不为退避等待测试时间
    a = SuanliAdapter(env_path=p, transport_retries=1)
    r = a.send("hi")
    assert r.ok is True and r.text == "好" and len(calls) == 2
    assert a.drain_text() == [(0, "好")]   # "半截" 已回滚，不会重复显示


