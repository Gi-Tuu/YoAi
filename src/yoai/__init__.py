"""YoAi — 基于 YAI Agent Core 的个人自主智能体。"""

from yoai._lazy import package_dir, resolve_lazy

__version__ = "0.0.1"

# 延迟导出：``import yoai`` 不应顺带加载 AgentCore/工具/模型全家桶
_LAZY_EXPORTS = {
    "YoAiAgent": ("yoai.agent", "YoAiAgent"),
    "PersonalContext": ("yoai.context", "PersonalContext"),
    "GoalManager": ("yoai.goals", "GoalManager"),
}

__all__ = ["YoAiAgent", "PersonalContext", "GoalManager", "__version__"]


def __getattr__(name: str):
    return resolve_lazy(__name__, _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return package_dir(globals(), _LAZY_EXPORTS)