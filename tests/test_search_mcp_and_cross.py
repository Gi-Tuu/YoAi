"""通用 MCP 搜索源、限流冷却与多源交叉验证单测（离线）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from yoai import web_search as ws
from yoai.search_mcp import call_mcp_search, parse_mcp_search_payload


@pytest.fixture(autouse=True)
def _clean_cooldowns():
    ws.clear_search_cooldowns()
    yield
    ws.clear_search_cooldowns()


def test_parse_mcp_payload_structured_and_text():
    payload = {
        "structuredContent": {
            "data": {"items": [{"title": "A", "url": "https://a.com/1", "description": "摘要A"}, {"title": "bad", "url": "javascript:1"}]}
        }
    }
    items = parse_mcp_search_payload(payload, results_path="data.items")
    assert len(items) == 1 and items[0]["url"] == "https://a.com/1" and items[0]["snippet"] == "摘要A"

    payload2 = {
        "content": [{"type": "text", "text": json.dumps({"results": [{"title": "B", "link": "https://b.com/2", "snippet": "s2"}]})}]
    }
    items2 = parse_mcp_search_payload(payload2)
    assert len(items2) == 1 and items2[0]["url"] == "https://b.com/2"


def test_mcp_search_config_save_and_view_masks_headers(tmp_path):
    cfg = ws.SearchConfig(tmp_path)
    saved = cfg.save({
        "mcp_search_sources": [{
            "id": "My MCP", "name": "我的MCP", "url": "https://mcp.example.com/sse",
            "headers": {"Authorization": "Bearer sk-secret123"},
            "tool_name": "web_search", "args_template": {"q": "{query}", "limit": "{size}"},
        }]
    })
    entry = saved["mcp_search_sources"][0]
    assert entry["id"] == "my_mcp" and entry["headers"]["Authorization"] == "Bearer sk-secret123"
    view = cfg.view()
    mcp_view = next(p for p in view["providers"] if p["id"] == "mcp:my_mcp")
    assert mcp_view["configured"] is True
    assert "*" in view["mcp_search_sources"][0]["headers"]["Authorization"]
    # 脱敏回传不覆盖原 key
    saved2 = cfg.save({"mcp_search_sources": view["mcp_search_sources"]})
    assert saved2["mcp_search_sources"][0]["headers"]["Authorization"] == "Bearer sk-secret123"
    assert "mcp:my_mcp" in ws._selected_providers(saved2)


def test_call_mcp_search_via_fake_client(monkeypatch):
    class FakeClient:
        def __init__(self):
            self.calls = []

        async def call_tool(self, name, arguments):
            self.calls.append((name, arguments))
            return {
                "content": [{"type": "text", "text": json.dumps({
                    "hits": [{"name": "结果1", "url": "https://x.com/1", "summary": "关于" + arguments["keyword"]}]
                })}]
            }

    fake = FakeClient()

    async def fake_get_client(_key, _fp, _conn, _timeout):
        return fake

    monkeypatch.setattr("yoai.search_mcp._get_client_async", fake_get_client)
    entry = {
        "id": "fakemcp", "url": "https://mcp.example.com/mcp", "transport": "http",
        "tool_name": "search_it",
        "args_template": {"keyword": "{query}", "top_n": "{size}"},
        "results_path": "hits",
        "fields": {"title": "name", "snippet": "summary"},
    }
    items = call_mcp_search(entry, "蜜雪冰城", 5, {"language": "auto"}, timeout=5.0)
    assert fake.calls[0][0] == "search_it"
    assert fake.calls[0][1] == {"keyword": "蜜雪冰城", "top_n": 5}
    assert items == [{"title": "结果1", "url": "https://x.com/1", "snippet": "关于蜜雪冰城", "published_at": ""}]


def test_429_triggers_cooldown_and_skips_provider_next_time(monkeypatch):
    calls = []

    def boom_429(q, s, c, t):
        calls.append("tavily")
        raise RuntimeError('HTTP 429 {"error":{"code":"ip_rate_limit_exceeded"}}')

    def ok_serper(q, s, c, t):
        calls.append("serper")
        return [{"title": "蜜雪冰城主题曲歌词", "url": "https://music.example.com/mixue", "snippet": "蜜雪冰城主题曲歌词甜蜜蜜"}]

    monkeypatch.setitem(ws._PROVIDERS, "tavily", boom_429)
    monkeypatch.setitem(ws._PROVIDERS, "serper", ok_serper)
    cfg = {"tavily_enabled": True, "serper_api_key": "s-key"}
    # runner_map 传 None 走真实 _PROVIDERS（已被 monkeypatch 为桩）以验证真实冷却逻辑
    r1 = ws.run_search("蜜雪冰城主题曲", size=3, config=cfg, providers_override=["tavily", "serper"], relevance_threshold=0.0)
    assert "tavily" in calls and "serper" in calls
    assert r1["cross_validated"] is False and r1["source_count"] == 1

    calls.clear()
    r2 = ws.run_search("蜜雪冰城主题曲", size=3, config=cfg, providers_override=["tavily", "serper"], relevance_threshold=0.0)
    assert "tavily" not in calls
    assert any("cooldown" in f["error"] and f["provider"] == "tavily" for f in r2["providers"]["failed"])


def test_cross_validated_true_only_with_two_sources():
    def src_a(q, s, c, t):
        return [{"title": "蜜雪冰城主题曲 甜蜜蜜", "url": "https://shared.com/a", "snippet": "蜜雪冰城甜蜜蜜歌词"}]

    def src_b(q, s, c, t):
        return [{"title": "蜜雪冰城主题曲歌词", "url": "https://shared.com/a", "snippet": "你爱我我爱你蜜雪冰城甜蜜蜜"}]

    r = ws.run_search(
        "蜜雪冰城主题曲", size=3, config={},
        providers_override=["tavily", "querit"],
        runner_map={"tavily": src_a, "querit": src_b},
        relevance_threshold=0.0,
    )
    assert r["ok"] is True and r["cross_validated"] is True
    assert r["source_count"] == 2 and r["corroborated_count"] == 1
    assert r["degraded"] is False
    assert "交叉验证成立" in r["notice"]
