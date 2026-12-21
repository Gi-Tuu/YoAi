"""MCP 标准协议客户端与工具桥接守护测试（fake stdio server）。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from yoai.mcp import McpClient, McpManager, MCP_VERSION

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "fake_mcp_server.py"


def _client() -> McpClient:
    return McpClient("fake", sys.executable, [str(FIXTURE)], timeout=10)


def test_mcp_client_lifecycle_list_and_call():
    async def scenario():
        client = _client()
        await client.start()
        try:
            assert client.server_info["name"] == "fake-mcp"
            assert "tools" in client.capabilities
            tools = await client.list_tools()
            assert [t["name"] for t in tools] == ["echo"]
            result = await client.call_tool("echo", {"text": "你好 mcp"})
            assert result["content"][0]["text"] == "你好 mcp"
            assert await client.ping() is True
        finally:
            await client.close()

    asyncio.run(scenario())


def test_mcp_manager_registers_tool_spec(tmp_path):
    config = tmp_path / "mcp" / "servers.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"servers": [{
        "name": "fake", "command": sys.executable,
        "args": [str(FIXTURE)], "enabled": True,
    }]}, ensure_ascii=False), encoding="utf-8")

    manager = McpManager(tmp_path, timeout=10)
    try:
        specs = manager.tool_specs()
        assert len(specs) == 1
        assert specs[0].name == "mcp__fake__echo"
        assert specs[0].source == "mcp"
        from yoai.security import has_untrusted_boundary
        out = specs[0].handler(text="桥接成功")
        assert has_untrusted_boundary(out) and "桥接成功" in out
        assert "source=mcp:fake" in out
        status = manager.status()
        assert status["tools"] == ["mcp__fake__echo"]
        assert status["servers"]["fake"]["running"] is True
    finally:
        manager.close()


def test_mcp_normalize_standard_mcp_servers_config(monkeypatch):
    from yoai.mcp import normalize_mcp_config

    monkeypatch.setenv("MCP_TEST_TOKEN", "secret-value")
    raw = {"mcpServers": {
        "fs": {
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
            "env": {"TOKEN": "${MCP_TEST_TOKEN}"},
        },
        "remote": {
            "type": "streamable-http",
            "url": "https://example.com/mcp",
            "headers": {"Authorization": "Bearer ${MCP_TEST_TOKEN}"},
        },
        "legacy": {"type": "sse", "url": "https://example.com/sse"},
        "off": {"command": "echo", "disabled": True},
    }}
    out = normalize_mcp_config(raw)
    servers = {s["name"]: s for s in out["servers"]}
    assert servers["fs"]["transport"] == "stdio"
    assert servers["fs"]["args"][0] == "-y"
    assert servers["fs"]["env"]["TOKEN"] == "secret-value"
    assert servers["remote"]["transport"] == "http"
    assert servers["remote"]["headers"]["Authorization"] == "Bearer secret-value"
    assert servers["legacy"]["transport"] == "http"
    assert servers["off"]["enabled"] is False


def test_mcp_manager_loads_standard_mcp_servers_file(tmp_path):
    config = tmp_path / "mcp" / "servers.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"mcpServers": {"fake": {
        "command": sys.executable, "args": [str(FIXTURE)],
    }}}, ensure_ascii=False), encoding="utf-8")
    manager = McpManager(tmp_path, timeout=10)
    try:
        specs = manager.tool_specs()
        assert [s.name for s in specs] == ["mcp__fake__echo"]
    finally:
        manager.close()


def test_mcp_version_is_standard():
    assert MCP_VERSION == "2025-06-18"


def test_tool_specs_refreshes_when_config_mtime_changes(tmp_path, monkeypatch):
    """2026-12-10：已有缓存时 servers.json 改了也必须触发刷新。"""
    config = tmp_path / "mcp" / "servers.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"servers": []}, ensure_ascii=False), encoding="utf-8")

    manager = McpManager(tmp_path, timeout=2)
    calls = {"n": 0}

    def fake_refresh():
        calls["n"] += 1
        manager._specs = []
        manager._mtime = manager._config_mtime()
        return []

    monkeypatch.setattr(manager, "refresh", fake_refresh)
    manager.tool_specs()          # 首次：mtime None != float → refresh
    assert calls["n"] == 1
    manager.tool_specs()          # mtime 未变 → 缓存命中
    assert calls["n"] == 1

    # 模拟配置被修改（mtime 变化）
    import os
    import time
    future = config.stat().st_mtime + 10
    os.utime(config, (future, future))
    manager.tool_specs()
    assert calls["n"] == 2, "配置 mtime 变化后必须重新 refresh"
