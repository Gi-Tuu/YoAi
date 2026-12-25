"""切换主模型后，旧供应商档案仍保留在快速选择列表中且可直连。"""

from __future__ import annotations

import json
from pathlib import Path

from yoai.bootstrap import available_main_models, build_main_model


def _write_cfg(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg = {
        "active_id": "dots-official",
        "base_url": "https://note3-prev-api.askdiandian.com/v1",
        "api_key": "ak_dots_test",
        "model": "dots3-note-prev",
        "providers": [
            {
                "id": "default",
                "name": "TokenRouter",
                "base_url": "https://api.tokenrouter.com/v1",
                "api_key": "sk-tr-test",
                "model": "deepseek/deepseek-v4.1-flash-1214-free",
                "enabled": True,
            },
            {
                "id": "dots-official",
                "name": "小红书 Dots",
                "base_url": "https://note3-prev-api.askdiandian.com/v1",
                "api_key": "ak_dots_test",
                "model": "dots3-note-prev",
                "enabled": True,
            },
        ],
        "fallback_ids": ["default"],
    }
    (data_dir / "model_config.json").write_text(json.dumps(cfg), encoding="utf-8")


def test_saved_non_active_provider_appears_in_options(tmp_path: Path, monkeypatch) -> None:
    _write_cfg(tmp_path)
    monkeypatch.setenv("YOAI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("YOAI_BASE_URL", "https://note3-prev-api.askdiandian.com/v1")
    monkeypatch.setenv("YOAI_API_KEY", "ak_dots_test")
    monkeypatch.setenv("YOAI_MODEL", "dots3-note-prev")

    opts = available_main_models(tmp_path)
    assert opts.get("openai") == "dots3-note-prev"
    assert opts.get("provider:default") == "deepseek/deepseek-v4.1-flash-1214-free"
    # active 供应商不重复出现
    assert "provider:dots-official" not in opts
    # 离线 Demo 槽位保留
    assert opts.get("demo") == "离线 Demo"


def test_build_main_model_with_provider_option_uses_bound_profile(tmp_path: Path, monkeypatch) -> None:
    _write_cfg(tmp_path)
    monkeypatch.setenv("YOAI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("YOAI_BASE_URL", "https://note3-prev-api.askdiandian.com/v1")
    monkeypatch.setenv("YOAI_API_KEY", "ak_dots_test")
    monkeypatch.setenv("YOAI_MODEL", "dots3-note-prev")

    provider, _archive = build_main_model(tmp_path, model_id="provider:default")
    # 穿透 ExpertModelProvider 包装找到 GatewayModelProvider 再到底层 adapter
    cur = provider
    adapter = None
    for _ in range(6):
        if hasattr(cur, "adapter") and getattr(cur, "adapter") is not None:
            adapter = cur.adapter
            break
        cur = getattr(cur, "base", cur)
        if not hasattr(cur, "base") and not hasattr(cur, "adapter"):
            break
    assert adapter is not None, "未找到底层 OpenAICompatAdapter"
    base_url, _key, model = adapter._config()
    assert base_url == "https://api.tokenrouter.com/v1"
    assert model == "deepseek/deepseek-v4.1-flash-1214-free"


def test_missing_provider_option_falls_back_without_crash(tmp_path: Path, monkeypatch) -> None:
    _write_cfg(tmp_path)
    monkeypatch.setenv("YOAI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("YOAI_BASE_URL", raising=False)
    monkeypatch.delenv("YOAI_API_KEY", raising=False)
    monkeypatch.delenv("YOAI_MODEL", raising=False)
    provider, _ = build_main_model(tmp_path, model_id="provider:nonexistent")
    assert provider is not None
