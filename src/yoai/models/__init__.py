"""YoAi 真实模型网关适配器包。

定位：把环境变量 / Core .env 里已配好的真实模型网关接成 L2 peer。
所有 key 只在内存使用，不回显、不写盘、不进结果。
"""

from yoai._lazy import package_dir, resolve_lazy

_LAZY_EXPORTS = {
    "CoreAnthropicModelProvider": (
        "yoai.models.core_anthropic_provider", "CoreAnthropicModelProvider"),
    "core_anthropic_available": (
        "yoai.models.core_anthropic_provider", "core_anthropic_available"),
    "DeepSeekAnthropicAdapter": ("yoai.models.deepseek_adapter", "DeepSeekAnthropicAdapter"),
    "GatewayModelProvider": ("yoai.models.gateway_provider", "GatewayModelProvider"),
    "ExpertModelProvider": ("yoai.models.expert_provider", "ExpertModelProvider"),
    "ModelHTTPError": ("yoai.models.http_base", "ModelHTTPError"),
    "ModelTransportError": ("yoai.models.http_base", "ModelTransportError"),
    "friendly_http_error": ("yoai.models.http_base", "friendly_http_error"),
    "read_env_file": ("yoai.models.http_base", "read_env_file"),
    "OpenAICompatAdapter": ("yoai.models.openai_compat_adapter", "OpenAICompatAdapter"),
    # 旧名兼容别名（历史品牌名已改为通用名，实现不变）
    "SuanliAdapter": ("yoai.models.suanli_adapter", "SuanliAdapter"),
    "ResponsesAdapter": ("yoai.models.responses_adapter", "ResponsesAdapter"),
}

__all__ = [
    "DeepSeekAnthropicAdapter", "OpenAICompatAdapter", "SuanliAdapter", "ResponsesAdapter",
    "GatewayModelProvider", "ExpertModelProvider",
    "CoreAnthropicModelProvider", "core_anthropic_available",
    "ModelHTTPError", "ModelTransportError", "friendly_http_error", "read_env_file",
]


def __getattr__(name: str):
    return resolve_lazy(__name__, _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return package_dir(globals(), _LAZY_EXPORTS)