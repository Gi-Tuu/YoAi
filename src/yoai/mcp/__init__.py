"""YoAi MCP 客户端包（标准 JSON-RPC 协议，YoAi 侧扩展，Core 零改动）。"""

from yoai._lazy import package_dir, resolve_lazy

_LAZY_EXPORTS = {
    "McpClient": ("yoai.mcp.client", "McpClient"),
    "MCP_VERSION": ("yoai.mcp.client", "MCP_VERSION"),
    "McpHttpClient": ("yoai.mcp.http_client", "McpHttpClient"),
    "McpManager": ("yoai.mcp.manager", "McpManager"),
    "McpServerConfig": ("yoai.mcp.manager", "McpServerConfig"),
    "normalize_mcp_config": ("yoai.mcp.manager", "normalize_mcp_config"),
}

__all__ = ["McpClient", "McpHttpClient", "MCP_VERSION", "McpManager", "McpServerConfig",
           "normalize_mcp_config"]


def __getattr__(name: str):
    return resolve_lazy(__name__, _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return package_dir(globals(), _LAZY_EXPORTS)