"""ModelConfig 数据层守护测试（合成配置，不含真实 key）。"""

from __future__ import annotations

import json

from yoai.model_config import ModelConfig, mask_key


def test_mask_key():
    assert mask_key("") == ""
    assert mask_key("short") == "*****"
    key = "sk-synthetic-key-1234567890abcd"
    masked = mask_key(key)
    assert masked.startswith("sk-") and masked.endswith("abcd")
    assert "synthetic" not in masked and key not in masked


def test_save_load_and_masked(tmp_path):
    c = ModelConfig(tmp_path)
    assert c.load() == {}
    c.save({"backend": "openai", "base_url": "https://example.test/v1",
            "api_key": "sk-synthetic-1234567890abcd", "model": "test-model"})
    raw = json.loads((tmp_path / "model_config.json").read_text(encoding="utf-8"))
    assert raw["api_key"] == "sk-synthetic-1234567890abcd"  # 落本地文件
    view = c.masked()
    assert view["configured"] is True
    assert view["api_key"].endswith("abcd") and "synthetic" not in view["api_key"]


def test_empty_key_keeps_old_value(tmp_path):
    c = ModelConfig(tmp_path)
    c.save({"api_key": "sk-real-1234567890abcd", "model": "m1"})
    c.save({"api_key": "", "model": "m2"})  # 前端不回传完整 key
    assert c.load()["api_key"] == "sk-real-1234567890abcd"
    assert c.load()["model"] == "m2"


def test_invalid_backend_rejected(tmp_path):
    c = ModelConfig(tmp_path)
    try:
        c.save({"backend": "unknown"})
    except ValueError:
        pass
    else:
        raise AssertionError("非法后端应被拒绝")


def test_apply_to_env_openai(tmp_path, monkeypatch):
    for k in ("YOAI_BASE_URL", "YOAI_API_KEY", "YOAI_MODEL", "YOAI_MODEL_BACKEND"):
        monkeypatch.delenv(k, raising=False)
    c = ModelConfig(tmp_path)
    c.save({"backend": "openai", "base_url": "https://example.test/v1",
            "api_key": "sk-synthetic", "model": "m1"})
    c.apply_to_env()
    import os
    assert os.environ["YOAI_BASE_URL"] == "https://example.test/v1"
    assert os.environ["YOAI_MODEL"] == "m1"
    assert "YOAI_MODEL_BACKEND" not in os.environ


def test_apply_to_env_responses(tmp_path, monkeypatch):
    for k in ("YOAI_RESPONSES_BASE_URL", "YOAI_RESPONSES_API_KEY",
              "YOAI_RESPONSES_MODEL", "YOAI_RESPONSES_HEADERS", "YOAI_MODEL_BACKEND"):
        monkeypatch.delenv(k, raising=False)
    c = ModelConfig(tmp_path)
    c.save({"backend": "responses", "base_url": "https://example.test/v1",
            "api_key": "sk-synthetic", "model": "m2",
            "headers": {"x-actor": "local"}})
    c.apply_to_env()
    import os
    assert os.environ["YOAI_RESPONSES_MODEL"] == "m2"
    assert os.environ["YOAI_RESPONSES_HEADERS"] == "x-actor=local"
    assert os.environ["YOAI_MODEL_BACKEND"] == "responses"


def test_context_window_roundtrip_and_env(tmp_path, monkeypatch):
    for k in ("YOAI_BASE_URL", "YOAI_API_KEY", "YOAI_MODEL", "YOAI_MODEL_BACKEND",
              "YOAI_MODEL_CONTEXT_WINDOW"):
        monkeypatch.delenv(k, raising=False)
    c = ModelConfig(tmp_path)
    c.save({"backend": "openai", "base_url": "https://example.test/v1",
            "api_key": "sk-synthetic", "model": "m1", "context_window": "200000"})
    assert c.masked()["context_window"] == 200000
    c.apply_to_env()
    import os
    assert os.environ["YOAI_MODEL_CONTEXT_WINDOW"] == "200000"
    # 清空窗口：移除环境变量
    c.save({"context_window": ""})
    c.apply_to_env()
    assert "YOAI_MODEL_CONTEXT_WINDOW" not in os.environ


def test_apply_to_env_noop_when_incomplete(tmp_path, monkeypatch):
    monkeypatch.delenv("YOAI_MODEL", raising=False)
    c = ModelConfig(tmp_path)
    c.save({"base_url": "https://example.test", "model": "m"})  # 无 key
    c.apply_to_env()
    import os
    assert "YOAI_MODEL" not in os.environ
