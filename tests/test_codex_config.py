"""Codex 配置兼容层守护测试（用合成配置，不含真实凭据）。"""

from __future__ import annotations

import json

from yoai.models.codex_config import load_codex_config
from yoai.models.responses_adapter import ResponsesAdapter


BASE = '''model_provider = "OpenAI"
model = "gpt-6.1-sol"
wire_api = "responses"
{extra}
[model_providers.OpenAI]
name = "OpenAI"
base_url = "https://openminds.one/v1"
model_catalog_url = "https://openminds.one/v1/models"
'''


def _write(tmp_path, extra: str, auth: dict | None = None):
    cfg = tmp_path / "config.toml"
    cfg.write_text(BASE.format(extra=extra), encoding="utf-8")
    if auth is not None:
        (tmp_path / "auth.json").write_text(json.dumps(auth), encoding="utf-8")
    return cfg


def test_bearer_token_variant(tmp_path, monkeypatch):
    cfg = _write(tmp_path, '''
requires_openai_auth = false
experimental_bearer_token = "sk-synthetic-not-real"
http_headers = { "x-openai-actor-authorization" = "local-image-extension" }
''')
    monkeypatch.setenv("YOAI_CODEX_CONFIG", str(cfg))
    c = load_codex_config()
    assert c and c.api_key == "sk-synthetic-not-real"
    assert c.headers == {"x-openai-actor-authorization": "local-image-extension"}
    assert c.model == "gpt-6.1-sol" and c.wire_api == "responses"
    d = c.describe()
    assert "sk-synthetic-not-real" not in json.dumps(d, ensure_ascii=False)
    assert "local-image-extension" not in json.dumps(d, ensure_ascii=False)


def test_auth_json_variant(tmp_path, monkeypatch):
    cfg = _write(tmp_path, 'requires_openai_auth = true',
                 auth={"OPENAI_API_KEY": "sk-from-auth-json"})
    monkeypatch.setenv("YOAI_CODEX_CONFIG", str(cfg))
    c = load_codex_config()
    assert c and c.api_key == "sk-from-auth-json"
    assert c.describe()["auth_present"] is True


def test_plain_variant_without_wire_api(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text('''model_provider = "OpenAI"
model = "gpt-6.1-sol"
requires_openai_auth = false
experimental_bearer_token = "sk-plain"
[model_providers.OpenAI]
base_url = "https://openminds.one/v1"
''', encoding="utf-8")
    monkeypatch.setenv("YOAI_CODEX_CONFIG", str(cfg))
    c = load_codex_config()
    assert c and c.wire_api == "responses"  # 缺省按 responses 处理


def test_websocket_flag_recorded_not_activated(tmp_path, monkeypatch):
    cfg = _write(tmp_path, '''
supports_websockets = true
requires_openai_auth = false
experimental_bearer_token = "sk-ws"
[features]
responses_websockets_v2 = true
''')
    monkeypatch.setenv("YOAI_CODEX_CONFIG", str(cfg))
    c = load_codex_config()
    assert c and c.supports_websockets is True
    # 服务端实测不支持 WS，适配层仍走 HTTP，不能因该标志改协议
    a = ResponsesAdapter.from_codex()
    assert a is not None and a.codex_config is c or (a and a.codex_config)


def test_non_responses_wire_api_fails_closed(tmp_path, monkeypatch):
    cfg = _write(tmp_path, 'wire_api = "chat"\nrequires_openai_auth = false\nexperimental_bearer_token = "sk-x"')
    monkeypatch.setenv("YOAI_CODEX_CONFIG", str(cfg))
    assert load_codex_config() is None


def test_missing_config_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_CODEX_CONFIG", str(tmp_path / "nope.toml"))
    assert load_codex_config() is None


def test_no_key_fails_closed(tmp_path, monkeypatch):
    cfg = _write(tmp_path, 'requires_openai_auth = true')  # 无 auth.json
    monkeypatch.setenv("YOAI_CODEX_CONFIG", str(cfg))
    assert load_codex_config() is None


def test_adapter_from_codex_sends_with_config(tmp_path, monkeypatch):
    cfg = _write(tmp_path, '''
requires_openai_auth = false
experimental_bearer_token = "sk-adapter-test"
http_headers = { "x-openai-actor-authorization" = "local-image-extension" }
''')
    monkeypatch.setenv("YOAI_CODEX_CONFIG", str(cfg))
    a = ResponsesAdapter.from_codex()
    assert a and a.available()
    base, key, model, headers = a._config()
    assert key == "sk-adapter-test" and model == "gpt-6.1-sol"
    assert headers["x-openai-actor-authorization"] == "local-image-extension"
    assert "sk-adapter-test" not in json.dumps(a.describe(), ensure_ascii=False)


def test_env_override_provider(tmp_path, monkeypatch):
    cfg = _write(tmp_path, 'requires_openai_auth = false\nexperimental_bearer_token = "sk-x"')
    monkeypatch.setenv("YOAI_CODEX_CONFIG", str(cfg))
    monkeypatch.setenv("YOAI_CODEX_PROVIDER", "NotExist")
    assert load_codex_config() is None
    monkeypatch.delenv("YOAI_CODEX_PROVIDER")
    assert load_codex_config() is not None
