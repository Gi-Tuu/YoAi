"""YoAi 外部智能体适配器包。"""

from yoai.adapters.base import AdapterResult, PeerAdapter
from yoai.adapters.cli_adapter import CliAgentAdapter
from yoai.adapters.custom_adapter import OpenAICompatCustomAdapter
from yoai.adapters.hub import ExternalAgentHub
from yoai.adapters.launch_adapter import LaunchOnlyAdapter
from yoai.adapters.mailbox import MailboxBridgeAdapter
from yoai.adapters.external_peer import ExternalPeer
from yoai.adapters.store import AgentConfigError, ExternalAgentStore
from yoai.adapters.zen_adapter import ZenAdapter
from yoai.adapters.registry import build_registry, registry_report

__all__ = [
    "PeerAdapter", "AdapterResult", "CliAgentAdapter", "LaunchOnlyAdapter",
    "OpenAICompatCustomAdapter", "ExternalAgentHub", "ExternalAgentStore",
    "MailboxBridgeAdapter",
    "AgentConfigError", "ExternalPeer", "ZenAdapter", "build_registry", "registry_report",
]