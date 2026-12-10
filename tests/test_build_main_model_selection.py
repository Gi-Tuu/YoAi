"""build_main_model 后端选择守护（2026-12-10 修 Anthropic 分支不可达）。

核心：显式选 anthropic 时必须真的拿到 Anthropic provider；
默认/openai/responses 的既有优先级不变。用 monkeypatch 隔离真实网关，不发网络请求。
"""
from __future__ import annotations

from pathlib import Path

import pytest

import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import yoai.bootstrap as boot  # noqa: E402


class _FakeBackend:
    def __init__(self, name: str) -> None:
        self.name = name


def _underlying(provider):
    """穿透 ExpertModelProvider → 底层 provider。"""
    base = provider
    for _ in range(5):
        nxt = getattr(base, "base", None) or getattr(base, "adapter", None)
        if nxt is None or nxt is base:
            break
        base = nxt
    return base


@pytest.fixture
def isolated(monkeypatch):
    """所有后端都'可用'，但用假 provider 替代，避免真实网关/网络。"""
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.test")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "sk-synthetic-token")
    monkeypatch.setenv("ANTHROPIC_MODEL", "test-anthropic")
    monkeypatch.delenv("YOAI_MODEL_BACKEND", raising=False)
    monkeypatch.setattr(boot, "core_anthropic_available", lambda: True, raising=False)

    # 局部导入在 build_main_model 内，需要 patch 到实际模块
    import yoai.models.core_anthropic_provider as cap
    import yoai.models as models
    monkeypatch.setattr(cap, "core_anthropic_available", lambda: True)
    monkeypatch.setattr(cap, "CoreAnthropicModelProvider",
                        lambda: _FakeBackend("anthropic"))
    monkeypatch.setattr(models, "core_anthropic_available", lambda: True)
    monkeypatch.setattr(models, "OpenAICompatAdapter", lambda *a, **k: _FakeAdapter())
    monkeypatch.setattr(models, "ResponsesAdapter", lambda *a, **k: _FakeAdapter())
    monkeypatch.setattr(models, "GatewayModelProvider", lambda adapter: _FakeBackend("gateway"))
    # 避免 archive 落盘到真实目录
    monkeypatch.setattr(boot, "_default_data_dir",
                        lambda: Path(__import__("tempfile").mkdtemp()), raising=False)


class _FakeAdapter:
    def available(self) -> bool:
        return True

    def capabilities(self):
        return {"tool_calls"}


def test_explicit_anthropic_selects_anthropic(isolated, monkeypatch, tmp_path):
    provider, _ = boot.build_main_model(tmp_path, model_id="anthropic")
    assert _underlying(provider).name == "anthropic"


def test_explicit_responses_selects_responses(isolated, monkeypatch, tmp_path):
    monkeypatch.setenv("YOAI_MODEL_BACKEND", "responses")
    provider, _ = boot.build_main_model(tmp_path, model_id="")
    # responses 分支仍优先（显式 backend）
    assert _underlying(provider).name == "gateway"


def test_default_still_openai_compatible(isolated, monkeypatch, tmp_path):
    # 默认 model_id="" → 不应误选 anthropic（anthropic 只在显式选时启用）
    # 用可区分的假 adapter 验证走 openai 分支
    import yoai.models as models
    monkeypatch.setattr(models, "OpenAICompatAdapter",
                        lambda *a, **k: _NamedAdapter("openai-adapter"))
    monkeypatch.setattr(models, "GatewayModelProvider",
                        lambda adapter: _FakeBackend(adapter.name))
    provider, _ = boot.build_main_model(tmp_path, model_id="")
    assert _underlying(provider).name == "openai-adapter"


class _NamedAdapter:
    def __init__(self, name: str) -> None:
        self.name = name

    def available(self) -> bool:
        return True

    def capabilities(self):
        return {"tool_calls"}
