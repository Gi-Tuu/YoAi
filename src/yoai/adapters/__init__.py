"""YoAi 外部智能体适配器包。"""

from yoai._lazy import package_dir, resolve_lazy

_LAZY_EXPORTS = {
    "AdapterResult": ("yoai.adapters.base", "AdapterResult"),
    "PeerAdapter": ("yoai.adapters.base", "PeerAdapter"),
    "CliAgentAdapter": ("yoai.adapters.cli_adapter", "CliAgentAdapter"),
    "OpenAICompatCustomAdapter": ("yoai.adapters.custom_adapter", "OpenAICompatCustomAdapter"),
    "ExternalAgentHub": ("yoai.adapters.hub", "ExternalAgentHub"),
    "LaunchOnlyAdapter": ("yoai.adapters.launch_adapter", "LaunchOnlyAdapter"),
    "MailboxBridgeAdapter": ("yoai.adapters.mailbox", "MailboxBridgeAdapter"),
    "ExternalPeer": ("yoai.adapters.external_peer", "ExternalPeer"),
    "AgentConfigError": ("yoai.adapters.store", "AgentConfigError"),
    "ExternalAgentStore": ("yoai.adapters.store", "ExternalAgentStore"),
    "ZenAdapter": ("yoai.adapters.zen_adapter", "ZenAdapter"),
    "build_registry": ("yoai.adapters.registry", "build_registry"),
    "registry_report": ("yoai.adapters.registry", "registry_report"),
}

__all__ = [
    "PeerAdapter", "AdapterResult", "CliAgentAdapter", "LaunchOnlyAdapter",
    "OpenAICompatCustomAdapter", "ExternalAgentHub", "ExternalAgentStore",
    "MailboxBridgeAdapter",
    "AgentConfigError", "ExternalPeer", "ZenAdapter", "build_registry", "registry_report",
]


def __getattr__(name: str):
    return resolve_lazy(__name__, _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return package_dir(globals(), _LAZY_EXPORTS)