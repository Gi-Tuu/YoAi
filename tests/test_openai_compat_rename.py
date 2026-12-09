"""OpenAICompatAdapter 重命名守护测试（2026-12-09）。

算里免费活动结束后，实际后端改为 Core .env 的通用 OpenAI 兼容网关
（当前讯飞 MaaS / spark-x2.6）。类名去掉算里品牌，旧名保留兼容。
"""

from __future__ import annotations


def test_new_name_is_canonical():
    from yoai.models import OpenAICompatAdapter
    assert OpenAICompatAdapter.__name__ == "OpenAICompatAdapter"
    assert OpenAICompatAdapter.level == "L2"


def test_old_name_is_same_class():
    from yoai.models import OpenAICompatAdapter, SuanliAdapter
    assert SuanliAdapter is OpenAICompatAdapter


def test_old_module_path_still_works():
    """旧导入路径（含辅助函数与 monkeypatch 能力）不破坏。"""
    from yoai.models.suanli_adapter import (
        SuanliAdapter, flatten_stream_tool_calls, _extract_text,
    )
    from yoai.models import OpenAICompatAdapter
    assert SuanliAdapter is OpenAICompatAdapter
    assert callable(flatten_stream_tool_calls) and callable(_extract_text)


def test_registry_uses_new_name():
    """registry 的 l2 适配器列表用新类名（是否 available 取决于 .env 路径，另测）。"""
    import inspect
    from yoai.adapters import registry
    src = inspect.getsource(registry.build_registry)
    assert "OpenAICompatAdapter" in src
    assert "SuanliAdapter" not in src


def test_env_discovery_both_conventions(tmp_path, monkeypatch):
    """YAI_CORE_SRC 两种口径都能找到 .env（Core 根目录 / Core/src）。"""
    from yoai.models.openai_compat_adapter import _default_core_env

    monkeypatch.delenv("YAI_CORE_ENV", raising=False)
    core = tmp_path / "YAI Agent Core"
    (core / "src").mkdir(parents=True)
    (core / ".env").write_text("OPENAI_BASE_URL=x\n", encoding="utf-8")

    monkeypatch.setenv("YAI_CORE_SRC", str(core))          # 根目录口径
    assert _default_core_env() == core / ".env"
    monkeypatch.setenv("YAI_CORE_SRC", str(core / "src"))  # src 口径（本机）
    assert _default_core_env() == core / ".env"


def test_no_suanli_branding_in_active_code():
    """主链路不再提算里品牌（shim 与历史说明除外）。"""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "src" / "yoai"
    checks = ["bootstrap.py", "adapters/registry.py", "models/__init__.py"]
    for rel in checks:
        text = (root / rel).read_text(encoding="utf-8")
        assert "算里" not in text, f"{rel} 仍有算里品牌"
    # 新实现文件里允许"历史更名说明"，但类名必须是新名
    impl = (root / "models" / "openai_compat_adapter.py").read_text(encoding="utf-8")
    assert "class OpenAICompatAdapter" in impl
    assert "class SuanliAdapter" not in impl
