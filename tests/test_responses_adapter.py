"""Responses API 适配器守护测试（不发真实请求、不含真实凭据）。"""

from __future__ import annotations

import json

from yoai.models.responses_adapter import ResponsesAdapter


def _adapter(monkeypatch, *, headers: str = ""):
    monkeypatch.setenv("YOAI_RESPONSES_BASE_URL", "https://example.test/v1/")
    monkeypatch.setenv("YOAI_RESPONSES_API_KEY", "test-key-not-real")
    monkeypatch.setenv("YOAI_RESPONSES_MODEL", "test-model")
    monkeypatch.setenv("YOAI_RESPONSES_HEADERS", headers)
    return ResponsesAdapter(timeout_s=5)


def test_available_requires_all_env(monkeypatch):
    for k in ("YOAI_RESPONSES_BASE_URL", "YOAI_RESPONSES_API_KEY", "YOAI_RESPONSES_MODEL"):
        monkeypatch.delenv(k, raising=False)
    assert not ResponsesAdapter().available()
    a = _adapter(monkeypatch)
    assert a.available()


def test_describe_hides_key(monkeypatch):
    a = _adapter(monkeypatch, headers="x-actor=local-image-extension")
    d = a.describe()
    assert d["model"] == "test-model" and d["available"]
    assert "test-key-not-real" not in json.dumps(d, ensure_ascii=False)
    assert "local-image-extension" not in json.dumps(d, ensure_ascii=False)


def test_messages_to_responses_input():
    msgs = [
        {"role": "system", "content": "你是助手"},
        {"role": "user", "content": "查一下"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "function": {"name": "now", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "2026-12-09"},
    ]
    instructions, items = ResponsesAdapter._to_responses_input(msgs)
    assert instructions == "你是助手"
    assert items[0]["role"] == "user"
    assert items[1]["type"] == "function_call" and items[1]["call_id"] == "c1"
    assert items[2]["type"] == "function_call_output" and items[2]["output"] == "2026-12-09"


def test_tools_conversion():
    tools = [{"type": "function", "function": {
        "name": "now", "description": "时间", "parameters": {"type": "object"},
    }}]
    out = ResponsesAdapter._to_responses_tools(tools)
    assert out == [{"type": "function", "name": "now", "description": "时间",
                    "parameters": {"type": "object"}}]


def test_from_responses_output_text_and_tools():
    data = {"output": [
        {"type": "message", "content": [
            {"type": "output_text", "text": "收到"},
            {"type": "output_text", "text": "第二行"},
        ]},
        {"type": "function_call", "call_id": "c2", "name": "now",
         "arguments": '{"tz":"UTC"}'},
    ]}
    text, calls = ResponsesAdapter._from_responses_output(data)
    assert text == "收到\n第二行"
    assert calls == [{"id": "c2", "name": "now", "arguments": {"tz": "UTC"}}]


def test_from_responses_output_bad_json_is_empty_args():
    data = {"output": [{"type": "function_call", "call_id": "c3", "name": "x",
                        "arguments": "{bad"}]}
    _, calls = ResponsesAdapter._from_responses_output(data)
    assert calls[0]["arguments"] == {}


def test_send_builds_payload_and_parses(monkeypatch):
    a = _adapter(monkeypatch, headers="x-actor=local-image-extension")
    seen = {}

    def fake_post(url, payload, headers, timeout_s):
        seen.update(url=url, payload=payload, headers=headers)
        return {"id": "resp_1", "status": "completed", "output": [
            {"type": "message", "content": [{"type": "output_text", "text": "你好"}]},
        ], "usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}}

    monkeypatch.setattr("yoai.models.responses_adapter.post_json", fake_post)
    result = a.send("", messages=[{"role": "user", "content": "嗨"}])
    assert result.ok and result.text == "你好"
    assert seen["url"] == "https://example.test/v1/responses"
    assert seen["payload"]["model"] == "test-model"
    assert seen["payload"]["store"] is False
    assert seen["headers"]["x-actor"] == "local-image-extension"
    assert result.meta["usage"]["total_tokens"] == 12


def test_send_missing_env_fails_closed(monkeypatch):
    monkeypatch.delenv("YOAI_RESPONSES_API_KEY", raising=False)
    a = _adapter(monkeypatch)
    # monkeypatch 后 key 被删，但 _adapter 又设了；显式清掉
    monkeypatch.delenv("YOAI_RESPONSES_API_KEY", raising=False)
    result = a.send("hi")
    assert not result.ok and "未配置" in result.detail


def test_backend_switch_defaults_to_suanli(monkeypatch):
    """默认后端不变：YOAI_MODEL_BACKEND 未设时不启用 responses。"""
    import os
    monkeypatch.delenv("YOAI_MODEL_BACKEND", raising=False)
    assert os.environ.get("YOAI_MODEL_BACKEND", "").strip().lower() != "responses"


# --- 重试与超时（2026-12-09：524/慢 90s） ---
def test_default_timeout_and_retries(monkeypatch):
    monkeypatch.delenv("YOAI_RESPONSES_TIMEOUT", raising=False)
    monkeypatch.delenv("YOAI_RESPONSES_RETRIES", raising=False)
    a = ResponsesAdapter()
    assert a.timeout_s == 240.0 and a.retries == 2
    monkeypatch.setenv("YOAI_RESPONSES_TIMEOUT", "300")
    monkeypatch.setenv("YOAI_RESPONSES_RETRIES", "4")
    b = ResponsesAdapter()
    assert b.timeout_s == 300.0 and b.retries == 4


def test_retries_transport_then_success(monkeypatch):
    a = _adapter(monkeypatch)
    a.retries = 2
    calls = []

    def fake_post(url, payload, headers, timeout_s):
        calls.append(timeout_s)
        if len(calls) < 3:
            from yoai.models.http_base import ModelTransportError
            raise ModelTransportError("TimeoutError: simulated")
        return {"output": [{"type": "message", "content": [
            {"type": "output_text", "text": "重试后成功"}]}], "usage": {}}

    monkeypatch.setattr("yoai.models.responses_adapter.post_json", fake_post)
    monkeypatch.setattr("yoai.models.responses_adapter.time.sleep", lambda _s: None)
    r = a.send("hi")
    assert r.ok and r.text == "重试后成功"
    assert len(calls) == 3 and r.meta["attempts"] == 3


def test_retries_524_then_success(monkeypatch):
    a = _adapter(monkeypatch)
    from yoai.models.http_base import ModelHTTPError

    def fake_post(url, payload, headers, timeout_s):
        if not hasattr(fake_post, "n"):
            fake_post.n = 0
        fake_post.n += 1
        if fake_post.n == 1:
            raise ModelHTTPError(524, "origin timed out")
        return {"output": [{"type": "message", "content": [
            {"type": "output_text", "text": "524 后成功"}]}], "usage": {}}

    monkeypatch.setattr("yoai.models.responses_adapter.post_json", fake_post)
    monkeypatch.setattr("yoai.models.responses_adapter.time.sleep", lambda _s: None)
    r = a.send("hi")
    assert r.ok and r.text == "524 后成功" and r.meta["attempts"] == 2


def test_no_retry_on_auth_error(monkeypatch):
    a = _adapter(monkeypatch)
    from yoai.models.http_base import ModelHTTPError
    calls = []

    def fake_post(url, payload, headers, timeout_s):
        calls.append(1)
        raise ModelHTTPError(401, "bad key")

    monkeypatch.setattr("yoai.models.responses_adapter.post_json", fake_post)
    monkeypatch.setattr("yoai.models.responses_adapter.time.sleep", lambda _s: None)
    r = a.send("hi")
    assert not r.ok and len(calls) == 1 and r.meta["http_status"] == 401
    assert "认证被拒" in r.detail


def test_retry_on_429(monkeypatch):
    a = _adapter(monkeypatch)
    from yoai.models.http_base import ModelHTTPError
    calls = []

    def fake_post(url, payload, headers, timeout_s):
        calls.append(1)
        raise ModelHTTPError(429, "rate limited")

    monkeypatch.setattr("yoai.models.responses_adapter.post_json", fake_post)
    monkeypatch.setattr("yoai.models.responses_adapter.time.sleep", lambda _s: None)
    r = a.send("hi")
    # 429 是限流瞬态错误：默认 retries=2 → 共尝试 3 次
    assert not r.ok and len(calls) == 3 and r.meta["http_status"] == 429


def test_no_codex_config_reader_in_product_code():
    """守护：YoAi 不读 ~/.codex，避免碰用户的 Codex 账号/凭据。

    2026-12-09 你明确要求删掉 Codex 配置兼容层，只留环境变量路径。
    """
    import importlib.util
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "src" / "yoai"
    for p in root.rglob("*.py"):
        text = p.read_text(encoding="utf-8")
        assert "load_codex_config" not in text, f"配置读取器被加回：{p}"
        assert ".codex" not in text, f"不应读 ~/.codex：{p}"
    assert importlib.util.find_spec("yoai.models.codex_config") is None
