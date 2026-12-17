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


def test_legacy_single_provider_auto_migrates(tmp_path):
    (tmp_path / "model_config.json").write_text(json.dumps({
        "backend": "openai", "base_url": "https://old.example.test/v1",
        "api_key": "sk-legacy-1234567890wxyz", "model": "old-model",
    }), encoding="utf-8")
    c = ModelConfig(tmp_path)
    view = c.masked()
    assert view["configured"] is True
    assert view["active_id"] == "default"
    assert len(view["providers"]) == 1
    p = view["providers"][0]
    assert p["id"] == "default" and p["active"] is True
    assert p["model"] == "old-model"
    assert p["api_key"].endswith("wxyz") and "1234567890" not in p["api_key"]


def test_multi_provider_switch_and_masked_key_kept(tmp_path, monkeypatch):
    for k in ("YOAI_BASE_URL", "YOAI_API_KEY", "YOAI_MODEL", "YOAI_MODEL_BACKEND"):
        monkeypatch.delenv(k, raising=False)
    c = ModelConfig(tmp_path)
    # 旧接口先建一个，再新增第二个供应商
    first = c.save({"backend": "openai", "base_url": "https://a.example.test/v1",
                    "api_key": "sk-aaaa-1234567890-1111", "model": "model-a"})
    first_id = first["active_id"]
    second = c.save_provider({
        "name": "TokenRouter", "backend": "openai",
        "base_url": "https://api.tokenrouter.com/v1",
        "api_key": "sk-bbbb-1234567890-2222", "model": "model-b",
        "context_window": "1000000",
    })
    second_id = second["active_id"]
    assert first_id != second_id

    view = c.masked()
    assert len(view["providers"]) == 2
    assert view["active_id"] == second_id
    assert [p["active"] for p in view["providers"]].count(True) == 1
    assert view["model"] == "model-b" and view["context_window"] == 1000000
    assert view["api_key"].endswith("2222") and "1234567890" not in view["api_key"]
    c.apply_to_env()
    import os
    assert os.environ["YOAI_MODEL"] == "model-b"
    assert os.environ["YOAI_MODEL_CONTEXT_WINDOW"] == "1000000"

    # 切回第一个：环境变量与顶层视图同步
    c.switch_provider(first_id)
    c.apply_to_env()
    assert os.environ["YOAI_MODEL"] == "model-a"
    assert "YOAI_MODEL_CONTEXT_WINDOW" not in os.environ
    assert c.masked()["active_id"] == first_id

    # 前端回传脱敏 key 保存：不能把真 key 覆盖成星号
    masked_key = c.masked()["api_key"]
    c.save_provider({"api_key": masked_key, "model": "model-a2"}, provider_id=first_id)
    raw = json.loads((tmp_path / "model_config.json").read_text(encoding="utf-8"))
    assert raw["api_key"] == "sk-aaaa-1234567890-1111"
    assert raw["model"] == "model-a2"
    assert raw["providers"][0]["api_key"] == "sk-aaaa-1234567890-1111"


def test_resolve_key_and_delete_provider(tmp_path, monkeypatch):
    for k in ("YOAI_BASE_URL", "YOAI_API_KEY", "YOAI_MODEL",
              "YOAI_MODEL_BACKEND", "YOAI_MODEL_CONTEXT_WINDOW"):
        monkeypatch.delenv(k, raising=False)
    c = ModelConfig(tmp_path)
    c.save_provider({"name": "A", "base_url": "https://a.test/v1",
                     "api_key": "sk-aaaa-1234567890-1111", "model": "a"})
    pid_a = c.masked()["active_id"]
    c.save_provider({"name": "B", "base_url": "https://b.test/v1",
                     "api_key": "sk-bbbb-1234567890-2222", "model": "b"})
    pid_b = c.masked()["active_id"]

    masked_a = next(p["api_key"] for p in c.masked()["providers"] if p["id"] == pid_a)
    assert c.resolve_key(pid_a, masked_a) == "sk-aaaa-1234567890-1111"
    assert c.resolve_key(pid_a, "") == "sk-aaaa-1234567890-1111"
    assert c.resolve_key("", masked_a) == ""          # 新增供应商不能借用当前 key
    assert c.resolve_key("", "sk-new-real-key") == "sk-new-real-key"
    assert c.resolve_key(None, masked_a) == "sk-bbbb-1234567890-2222"  # 旧调用取当前生效

    # 删除当前供应商 B 自动切到 A；再删 A 清空并收回环境变量
    c.delete_provider(pid_b)
    assert c.masked()["active_id"] == pid_a
    c.apply_to_env()
    import os
    assert os.environ["YOAI_MODEL"] == "a"
    c.delete_provider(pid_a)
    view = c.masked()
    assert view["providers"] == [] and view["configured"] is False
    c.apply_to_env()
    assert "YOAI_BASE_URL" not in os.environ and "YOAI_MODEL" not in os.environ
