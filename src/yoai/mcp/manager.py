"""MCP server 管理与工具桥接（YoAi 侧，Core 零改动）。

配置文件：<data_dir>/mcp/servers.json
{
  "servers": [
    {"name": "fs", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "<path>"],
     "enabled": true, "allowed_tools": [], "env": {}, "cwd": ""}
  ]
}
allowed_tools 为空表示全部；权限仍走 Core AllowlistPolicy/审批通道。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from yai_core.types import ToolSpec
from yoai.security import wrap_untrusted

_log = logging.getLogger(__name__)

# McpClient / McpHttpClient 在 _refresh_async 里按需导入：无配置 MCP server 时
# 启动不必加载 urllib 等 HTTP 传输依赖。


_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env(value: str) -> str:
    """把配置里的 ${VAR} 替换为宿主环境变量；未定义时保留原样。"""
    return _ENV_REF.sub(lambda m: os.environ.get(m.group(1), m.group(0)), str(value))


def _string_map(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(k): _expand_env(str(v)) for k, v in value.items()}


def _normalize_transport(raw_type: Any, url: str, command: str) -> str:
    value = str(raw_type or "").strip().lower().replace("_", "-")
    if value in ("streamable-http", "streamablehttp", "http", "sse"):
        return "http"
    if value == "stdio":
        return "stdio"
    # 没有显式 type 时按字段推断：标准 mcpServers 的远程项通常只写 url。
    return "http" if url else "stdio"


def normalize_mcp_config(raw: Any) -> dict[str, Any]:
    """把内部 servers.json 与标准 mcpServers 配置统一成内部 servers 列表。

    支持两种常见输入：
    - {"servers": [{name, transport, command/args 或 url/headers, ...}]}
    - {"mcpServers": {"name": {"command": "...", "args": [...]} | {"url": "...", "headers": {...}}}}

    返回 {"servers": [...]}；无效条目忽略，保证导入一个分享配置不会因单条坏项失败。
    """
    if not isinstance(raw, dict):
        raise ValueError("MCP 配置需为 JSON 对象")
    servers: list[dict[str, Any]] = []

    def add(name: str, item: Any) -> None:
        if not isinstance(item, dict):
            return
        name = str(name or item.get("name") or "").strip()
        if not name:
            return
        command = str(item.get("command") or "").strip()
        url = str(item.get("url") or item.get("serverUrl") or "").strip()
        transport = _normalize_transport(
            item.get("transport") or item.get("type"), url, command)
        args_raw = item.get("args")
        if isinstance(args_raw, list):
            args = [str(_expand_env(a)) for a in args_raw]
        elif isinstance(args_raw, str) and args_raw.strip():
            args = args_raw.split()
        else:
            args = []
        enabled = bool(item.get("enabled", True)) and not bool(item.get("disabled", False))
        allowed = item.get("allowed_tools", item.get("allowedTools", []))
        if not isinstance(allowed, list):
            allowed = []
        servers.append({
            "name": name,
            "transport": transport,
            "command": command,
            "args": args,
            "url": url,
            "headers": _string_map(item.get("headers")),
            "env": _string_map(item.get("env")),
            "cwd": str(item.get("cwd") or ""),
            "enabled": enabled,
            "allowed_tools": [str(t) for t in allowed if str(t).strip()],
        })

    if isinstance(raw.get("mcpServers"), dict):
        for name, item in raw["mcpServers"].items():
            add(str(name), item)
    servers_raw = raw.get("servers")
    if isinstance(servers_raw, list):
        for item in servers_raw:
            if isinstance(item, dict):
                add(str(item.get("name") or ""), item)
    elif isinstance(servers_raw, dict):
        for name, item in servers_raw.items():
            add(str(name), item)
    return {"servers": servers}


@dataclass
class McpServerConfig:
    name: str
    transport: str = "stdio"
    command: str = ""
    args: list[str] = field(default_factory=list)
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    enabled: bool = True
    allowed_tools: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "McpServerConfig":
        return cls(
            name=str(data.get("name", "")).strip(),
            transport=str(data.get("transport") or "stdio").strip().lower(),
            command=str(data.get("command", "")).strip(),
            args=[str(a) for a in (data.get("args") or [])],
            url=str(data.get("url", "")).strip(),
            headers={str(k): str(v) for k, v in (data.get("headers") or {}).items()},
            env={str(k): str(v) for k, v in (data.get("env") or {}).items()},
            cwd=str(data.get("cwd") or ""),
            enabled=bool(data.get("enabled", True)),
            allowed_tools=[str(t) for t in (data.get("allowed_tools") or [])],
        )


def _tool_name(server: str, tool: str) -> str:
    def clean(value: str) -> str:
        return re.sub(r"[^A-Za-z0-9_-]", "_", value).strip("_") or "x"
    base = f"mcp__{clean(server)}__{clean(tool)}"
    if len(base) <= 64:
        return base
    suffix = hashlib.sha1(f"{server}:{tool}".encode("utf-8")).hexdigest()[:8]
    return f"{base[:55].rstrip('_')}_{suffix}"


class McpManager:
    def __init__(self, data_dir: str | Path, *, timeout: float = 30.0) -> None:
        self.path = Path(data_dir) / "mcp" / "servers.json"
        self.timeout = timeout
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._clients: dict[str, McpClient] = {}
        self._specs: list[ToolSpec] = []
        self._mtime: float | None = None
        self._closed = False
        self._refresh_timer: threading.Timer | None = None

    # --- 配置 ---
    def _load_configs(self) -> list[McpServerConfig]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            normalized = normalize_mcp_config(raw)
        except (OSError, ValueError):
            return []
        result = []
        for item in normalized["servers"]:
            config = McpServerConfig.from_dict(item)
            configured = (config.command if config.transport == "stdio"
                          else config.url.startswith(("http://", "https://")))
            if config.name and config.transport in ("stdio", "http") and configured:
                result.append(config)
        return result

    def _config_mtime(self) -> float | None:
        try:
            return self.path.stat().st_mtime if self.path.exists() else None
        except OSError:
            return None

    # --- 后台事件循环 ---
    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._closed:
                raise RuntimeError("McpManager 已关闭")
            if self._loop and self._loop.is_running():
                return self._loop
            self._ready.clear()

            def run() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                self._loop = loop
                self._ready.set()
                loop.run_forever()

            self._thread = threading.Thread(target=run, name="yoai-mcp", daemon=True)
            self._thread.start()
            self._ready.wait(timeout=5)
            assert self._loop is not None
            return self._loop

    def _run(self, coro) -> Any:
        loop = self._ensure_loop()
        return asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=self.timeout + 10)

    # --- 生命周期 ---
    def refresh(self) -> list[ToolSpec]:
        """重新读取配置并重建 MCP 工具（坏 server 不影响其它 server）。"""
        with self._refresh_lock:
            self._run(self._refresh_async())
            with self._lock:
                return list(self._specs)

    async def _refresh_async(self) -> None:
        for client in list(self._clients.values()):
            try:
                await client.close()
            except Exception as exc:  # noqa: BLE001 - 关闭失败不影响重建
                _log.debug("mcp client close failed during refresh: %s", exc)
        self._clients.clear()
        specs: list[ToolSpec] = []
        for config in self._load_configs():
            if not config.enabled:
                continue
            if config.transport == "http":
                from yoai.mcp.http_client import McpHttpClient
                client = McpHttpClient(
                    config.name, config.url, headers=config.headers,
                    timeout=self.timeout,
                )
            else:
                from yoai.mcp.client import McpClient
                client = McpClient(
                    config.name, config.command, config.args,
                    env=config.env, cwd=config.cwd or None, timeout=self.timeout,
                )
            client.on_notification = lambda message, server=config.name: \
                self._on_notification(server, message)
            try:
                await client.start()
                tools = await client.list_tools()
            except Exception as exc:  # noqa: BLE001
                print(f"[mcp] {config.name} 不可用：{exc}", file=__import__("sys").stderr,
                      flush=True)
                await client.close()
                continue
            self._clients[config.name] = client
            allowed = set(config.allowed_tools)
            for tool in tools:
                name = str(tool.get("name", ""))
                if not name or (allowed and name not in allowed):
                    continue
                tool_name = _tool_name(config.name, name)
                handler = self._make_handler(config.name, name)
                specs.append(ToolSpec(
                    name=tool_name,
                    description=str(tool.get("description") or tool.get("title") or name),
                    input_schema=dict(tool.get("inputSchema") or {"type": "object"}),
                    handler=handler, source="mcp", version="v1",
                ))
        with self._lock:
            self._specs = specs
            self._mtime = self._config_mtime()

    def _make_handler(self, server: str, tool: str):
        def handler(**kwargs: Any) -> str:
            return self.call_tool(server, tool, kwargs)
        handler.__name__ = _tool_name(server, tool)
        handler.__doc__ = f"调用 MCP server {server} 的工具 {tool}。"
        return handler

    def _on_notification(self, server: str, message: dict[str, Any]) -> None:
        method = str(message.get("method", ""))
        if method != "notifications/tools/list_changed":
            print(f"[mcp:{server}] {method}", file=__import__("sys").stderr, flush=True)
            return
        with self._lock:
            if self._refresh_timer is not None:
                return
            self._refresh_timer = threading.Timer(0.5, self._refresh_from_notification)
            self._refresh_timer.daemon = True
            self._refresh_timer.start()

    def _refresh_from_notification(self) -> None:
        with self._lock:
            self._refresh_timer = None
        try:
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            print(f"[mcp] refresh after notification failed: {exc}",
                  file=__import__("sys").stderr, flush=True)

    def tool_specs(self) -> list[ToolSpec]:
        """按需刷新：仅当配置 mtime 未变时返回缓存，不重连 server。

        2026-12-10 修复：原条件 `if self._specs or self._mtime == ...`
        在已有任意工具时短路返回，servers.json 改了也不刷新。
        改为只以 mtime 判定（refresh 成功后会同步更新 _mtime）。
        """
        with self._lock:
            if self._mtime == self._config_mtime():
                return list(self._specs)
        return self.refresh()

    def call_tool(self, server: str, tool: str, arguments: dict[str, Any]) -> str:
        client = self._clients.get(server)
        if client is None:
            return f"MCP server {server} 未连接"
        try:
            result = self._run(client.call_tool(tool, arguments))
        except Exception as exc:  # noqa: BLE001 - 对外返回错误文本
            _log.warning("MCP %s.%s call failed: %s", server, tool, exc, exc_info=True)
            return f"MCP {server}.{tool} 调用失败：{exc}"
        blocks = result.get("content") or []
        parts = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text":
                parts.append(str(block.get("text", "")))
            elif kind in ("image", "audio"):
                parts.append(f"[{kind} {block.get('mimeType', 'application/octet-stream')}]")
            elif kind == "resource_link":
                parts.append(f"[resource] {block.get('uri', '')}")
        if "structuredContent" in result:
            parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
        text = "\n".join(p for p in parts if p).strip()
        if result.get("isError"):
            return f"MCP 工具错误：{text or result}"
        return wrap_untrusted(text or json.dumps(result, ensure_ascii=False),
                              source=f"mcp:{server}")

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "config": str(self.path),
                "servers": {
                    name: {"running": client.running,
                           "server_info": client.server_info,
                           "stderr_tail": list(getattr(client, "_stderr_tail", [])[-5:])}
                    for name, client in self._clients.items()
                },
                "tools": [spec.name for spec in self._specs],
            }

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with self._lock:
            if self._refresh_timer is not None:
                self._refresh_timer.cancel()
                self._refresh_timer = None
        loop = self._loop
        if loop and loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self._close_async(), loop).result(timeout=10)
                loop.call_soon_threadsafe(loop.stop)
            except Exception as exc:  # noqa: BLE001 - 线程退出阶段清理失败只能记录
                _log.debug("mcp background loop stop failed: %s", exc)

    async def _close_async(self) -> None:
        for client in self._clients.values():
            try:
                await client.close()
            except Exception as exc:  # noqa: BLE001 - 关闭失败不影响其他 client
                _log.debug("mcp client close failed: %s", exc)
        self._clients.clear()
