"""模型对齐上下文预算测试：不同模型窗口 → 不同 token 预算/压缩水位。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.model_context import budget_for_model, provider_model_name, resolve_context_window  # noqa: E402


def test_known_windows_and_default(monkeypatch):
    monkeypatch.delenv("YOAI_MODEL_CONTEXT_WINDOW", raising=False)
    assert resolve_context_window("claude-sonnet-4-5") == (200000, "model")
    assert resolve_context_window("deepseek/deepseek-v4.1-flash-1017") == (128000, "model")
    assert resolve_context_window("spark-x2.6") == (128000, "model")
    assert resolve_context_window("gemini-2.5-pro") == (1000000, "model")
    assert resolve_context_window("some-unknown-model") == (128000, "default")
    # 显式配置优先于模型表与环境
    monkeypatch.setenv("YOAI_MODEL_CONTEXT_WINDOW", "32000")
    assert resolve_context_window("claude-sonnet-4-5") == (32000, "env")
    assert resolve_context_window("claude-sonnet-4-5", configured=64000) == (64000, "config")


def test_budget_scales_with_window_and_keep_recent(monkeypatch):
    monkeypatch.delenv("YOAI_MODEL_CONTEXT_WINDOW", raising=False)
    small = budget_for_model("unknown-small", configured=32000)
    assert small["budget_tokens"] == 25000 and small["hard_tokens"] == 21250
    assert small["keep_recent_rounds"] == 2
    big = budget_for_model("claude-sonnet-4-5")
    assert big["budget_tokens"] == 160000 and big["hard_tokens"] == 136000
    assert big["keep_recent_rounds"] == 3
    huge = budget_for_model("gemini-2.5-pro")
    assert huge["budget_tokens"] == 800000


def test_provider_model_name_walks_wrappers():
    class Adapter:
        def _config(self):
            return ("base", "key", "claude-sonnet-4-5")

    class Gateway:
        adapter = Adapter()

    class Expert:
        base = Gateway()

    assert provider_model_name(Expert()) == "claude-sonnet-4-5"


def test_agent_budget_aligns_to_model_and_env_override(tmp_path, monkeypatch):
    from yai_core import ModelResponse, ScriptedModel
    from yoai.agent import YoAiAgent

    class ClaudeModel(ScriptedModel):
        def _config(self):
            return ("base", "key", "claude-sonnet-4-5")

    monkeypatch.delenv("YOAI_CONTEXT_MAX_TOKENS", raising=False)
    monkeypatch.delenv("YOAI_MODEL_CONTEXT_WINDOW", raising=False)
    agent = YoAiAgent(model=ClaudeModel([ModelResponse(content="ok")]),
                      data_dir=tmp_path / "claude")
    assert agent._context_window_tokens == 200000
    assert agent._context_max_tokens == 160000
    assert agent._context_budget_source == "model"
    policy = agent.core._loop.compaction_policy
    assert getattr(policy, "max_tokens", 0) in (0, 136000)

    # 小窗口模型：预算收窄且只保留最近 2 轮
    monkeypatch.setenv("YOAI_MODEL_CONTEXT_WINDOW", "32000")
    agent2 = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]),
                       data_dir=tmp_path / "small")
    assert agent2._context_window_tokens == 32000
    assert agent2._context_max_tokens == 25000
    assert agent2._context_budget_source == "env"
    assert agent2.core._loop.compaction_policy.keep_recent_rounds == 2

    # 显式 YOAI_CONTEXT_MAX_TOKENS 仍然最高优先级
    monkeypatch.setenv("YOAI_CONTEXT_MAX_TOKENS", "20000")
    agent3 = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]),
                       data_dir=tmp_path / "explicit")
    assert agent3._context_max_tokens == 20000 and agent3._context_budget_source == "env"