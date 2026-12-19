"""YoAi 通讯内核。"""

from yoai._lazy import package_dir, resolve_lazy

_LAZY_EXPORTS = {
    "Channel": ("yoai.chat.channel", "Channel"),
    "Message": ("yoai.chat.models", "Message"),
    "Group": ("yoai.chat.models", "Group"),
    "AgentPeer": ("yoai.chat.peer", "AgentPeer"),
    "ChatStore": ("yoai.chat.store", "ChatStore"),
}

__all__ = ["Channel", "Message", "Group", "AgentPeer", "ChatStore"]


def __getattr__(name: str):
    return resolve_lazy(__name__, _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return package_dir(globals(), _LAZY_EXPORTS)