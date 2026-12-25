"""联网搜索栈测试：配置脱敏、查询改写、RRF 融合、重试与 web_fetch 安全。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai import web_search as ws
from yoai.security import has_untrusted_boundary


def _item(title, url, snippet="", published_at=""):
    return {"title": title, "url": url, "snippet": snippet,
            "published_at": published_at}


def test_config_roundtrip_masks_keys_and_preserves_masked(tmp_path):
    cfg = ws.SearchConfig(tmp_path)
    saved = cfg.save({
        "tavily_api_key": "tvly-secret-123456",
        "serper_api_key": "serper-key-abcdef",
        "searxng_url": "http://127.0.0.1:8888/",
        "jina_mode": "fallback",
        "language": "zh-CN",
    })
    assert saved["searxng_url"] == "http://127.0.0.1:8888"
    view = cfg.view()
    assert view["tavily_api_key"] != "tvly-secret-123456"
    assert "*" in view["tavily_api_key"]
    assert view["tavily_api_key_set"] is True
    pids = [p["id"] for p in view["providers"]]
    assert pids[0] == "searxng"
    assert "serper" in pids and "tavily" in pids and pids[-1] == "freeserp"

    # 前端回传脱敏值：保留原 key；空串表示清除
    cfg.save({"tavily_api_key": view["tavily_api_key"],
              "serper_api_key": ""})
    loaded = cfg.load()
    assert loaded["tavily_api_key"] == "tvly-secret-123456"
    assert loaded["serper_api_key"] == ""

    with pytest.raises(ValueError):
        cfg.save({"searxng_url": "ftp://bad.example"})
    with pytest.raises(ValueError):
        cfg.save({"jina_mode": "sometimes"})


def test_rewrite_query_strips_filler():
    assert ws.rewrite_query("请问一下 广东海洋大学是什么") == "广东海洋大学"
    assert ws.rewrite_query("Python") == ""
    assert ws.rewrite_query("帮我 查一下 OpenAI Responses API 怎么用？") == "OpenAI Responses API 怎么用"


def test_emphasize_query_and_variants_quote_leading_entity():
    assert ws.emphasize_query("蜜雪冰城 主题曲 歌词") == '"蜜雪冰城" 主题曲 歌词'
    assert ws.emphasize_query('"蜜雪冰城" 主题曲') == ""
    assert ws.query_variants("蜜雪冰城 主题曲 歌词") == [
        "蜜雪冰城 主题曲 歌词", '"蜜雪冰城" 主题曲 歌词']
    assert ws.query_variants("请问一下 广东海洋大学是什么")[1] == "广东海洋大学"


def test_run_search_filters_low_relevance_and_retries_quoted_entity():
    seen = []

    def runner(q, size, cfg, timeout):
        seen.append(q)
        if q.startswith('"蜜雪冰城"'):
            return [_item("蜜雪冰城主题曲歌词完整版", "https://music.example/mixue",
                          "蜜雪冰城 主题曲歌词")]
        return [
            _item("爱情转移 主题曲 歌词", "https://lyrics.example/a", "主题曲 歌词"),
            _item("大理寺少卿游 主题曲", "https://tv.example/b", "主题曲"),
        ]

    result = ws.run_search(
        "蜜雪冰城 主题曲 歌词", 3,
        config={"tavily_enabled": True},
        providers_override=["tavily"],
        runner_map={"tavily": runner},
    )
    assert seen == ["蜜雪冰城 主题曲 歌词", '"蜜雪冰城" 主题曲 歌词']
    assert result["ok"] is True
    assert result["queries_tried"] == seen
    assert result["best_query"] == '"蜜雪冰城" 主题曲 歌词'
    assert result["filtered_out"] >= 2
    assert result["results"][0]["url"] == "https://music.example/mixue"
    assert all(r["relevance"] >= result["relevance_threshold"] for r in result["results"])


def test_run_search_all_low_relevance_returns_empty_with_notice():
    def runner(q, size, cfg, timeout):
        return [_item("天气预报表", "https://weather.example/1", "今天晴")]

    result = ws.run_search(
        "蜜雪冰城 主题曲 歌词", 3,
        config={"tavily_enabled": True},
        providers_override=["tavily"],
        runner_map={"tavily": runner},
    )
    assert result["ok"] is False
    assert result["count"] == 0
    assert result["results"] == []
    assert "已过滤" in result["notice"]
    assert result["filtered_out"] >= 1


def test_querit_provider_request_mapping_and_selection(monkeypatch):
    seen = {}

    def fake_http(url, **kwargs):
        seen["url"] = url
        seen.update(kwargs)
        return {
            "error_code": 200,
            "results": {"result": [{
                "title": "示例标题",
                "url": "https://example.com/a",
                "snippet": "短摘要",
                "highlights": ["更完整的相关片段内容"],
                "page_age": "2026-12-20T00:00:00Z",
            }]},
        }

    monkeypatch.setattr(ws, "_http_json", fake_http)
    items = ws._provider_querit("示例查询", 3, {"querit_api_key": "q-key"}, 8.0)
    assert seen["url"] == "https://api.querit.ai/v1/search"
    assert seen["method"] == "POST"
    assert seen["headers"] == {"Authorization": "Bearer q-key"}
    assert seen["payload"]["query"] == "示例查询"
    assert seen["payload"]["count"] == 3
    assert items == [{
        "title": "示例标题",
        "url": "https://example.com/a",
        "snippet": "更完整的相关片段内容",
        "published_at": "2026-12-20T00:00:00Z",
    }]
    selected = ws._selected_providers({"querit_api_key": "q-key"})
    assert selected == ["querit", "tavily", "duckduckgo"]
    assert "duckduckgo" not in ws._selected_providers({"querit_api_key": "q-key", "duckduckgo_enabled": False})


def test_querit_error_code_raises(monkeypatch):
    monkeypatch.setattr(ws, "_http_json", lambda *a, **k: {
        "error_code": 429, "error_msg": "rate limited"})
    with pytest.raises(RuntimeError, match="rate limited"):
        ws._provider_querit("q", 1, {"querit_api_key": "k"}, 1.0)


def test_custom_search_provider_config_masks_headers_and_roundtrips(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_SEARCH_ENV_TOKEN", "env-token-456")
    captured = {}

    def fake_http(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return {"payload": {"hits": [{
            "name": "Python 官方文档",
            "link": "https://docs.python.org/3/",
            "summary": "Python 官方文档与教程",
            "date": "2026-12-01",
        }]}}

    monkeypatch.setattr(ws, "_http_json_value", fake_http)
    cfg = ws.SearchConfig(tmp_path)
    saved = cfg.save({"tavily_enabled": False, "custom_providers": [{
        "id": "My_Search",
        "name": "我的搜索",
        "url": "https://search.example/api",
        "method": "POST",
        "headers": {
            "Authorization": "Bearer direct-secret-token-123",
            "X-Trace": "${MY_SEARCH_ENV_TOKEN}",
        },
        "params": {"lang": "{language}"},
        "body": {"q": "{query}", "n": "{size}", "items": [{"q": "{query}"}]},
        "results_path": "payload.hits",
        "fields": {"title": "name", "url": "link",
                   "snippet": "summary", "published_at": "date"},
    }]})
    entry = saved["custom_providers"][0]
    assert entry["id"] == "my_search"

    view = cfg.view()
    dumped = json.dumps(view, ensure_ascii=False)
    assert "direct-secret-token-123" not in dumped
    assert "env-token-456" not in dumped
    assert "*" in view["custom_providers"][0]["headers"]["Authorization"]
    assert view["custom_providers"][0]["headers"]["X-Trace"] == "${MY_SEARCH_ENV_TOKEN}"
    assert view["providers"][0]["id"] == "custom:my_search"

    # 前端回传脱敏 headers 时应保留原 token。
    cfg.save({"custom_providers": view["custom_providers"]})
    assert cfg.load()["custom_providers"][0]["headers"]["Authorization"] == \
        "Bearer direct-secret-token-123"

    result = ws.run_search("Python 官方文档", 3, data_dir=tmp_path)
    assert result["ok"] is True
    assert result["providers"]["succeeded"] == ["custom:my_search"]
    assert result["results"][0]["url"] == "https://docs.python.org/3/"
    assert captured["method"] == "POST"
    assert "lang=zh-CN" in captured["url"]
    assert captured["headers"]["Authorization"] == "Bearer direct-secret-token-123"
    assert captured["headers"]["X-Trace"] == "env-token-456"
    assert captured["payload"] == {
        "q": "Python 官方文档", "n": 3, "items": [{"q": "Python 官方文档"}]}

    with pytest.raises(ValueError):
        cfg.save({"custom_providers": [{"id": "bad", "url": "ftp://wrong"}]})


def test_custom_search_provider_get_and_top_level_array(monkeypatch):
    seen = {}

    def fake_http(url, **kwargs):
        seen["url"] = url
        seen.update(kwargs)
        return [{"title": "示例结果", "url": "https://example.com/a",
                 "snippet": "示例摘要", "published_at": "2026-12-20"}]

    monkeypatch.setattr(ws, "_http_json_value", fake_http)
    cfg = {"custom_providers": [{
        "id": "get_list", "url": "https://search.example/query?q={query}",
        "method": "GET", "headers": {}, "params": {"count": "{size}"},
        "results_path": "$", "fields": {"title": "title", "url": "url",
                                        "snippet": "snippet", "published_at": "published_at"},
    }]}
    items = ws._provider_custom("get_list", "中文 搜索", 2, cfg, 5.0)
    assert seen["method"] == "GET"
    assert "q=%E4%B8%AD%E6%96%87+%E6%90%9C%E7%B4%A2" in seen["url"]
    assert "count=2" in seen["url"]
    assert items == [{
        "title": "示例结果", "url": "https://example.com/a",
        "snippet": "示例摘要", "published_at": "2026-12-20",
    }]


def test_merge_dedupes_urls_and_caps_domains():
    results = [
        ("tavily", [
            _item("Python 官方教程", "https://www.python.org/doc/?utm_source=x",
                  "Python 官方文档与教程", "2026-12-01"),
            _item("Python 下载", "https://python.org/downloads"),
            _item("Python 帮助", "https://docs.python.org/3/", "Python 文档"),
            _item("Python 第三方", "https://python.org/about"),
        ]),
        ("serper", [
            _item("Python 官方教程", "https://python.org/doc",
                  "Python 官方文档与教程（更长一点的摘要）"),
            _item("另一来源", "https://example.com/python", "Python guide"),
        ]),
    ]
    merged = ws._merge_results(results, "Python 官方文档", 10)
    urls = [r["url"] for r in merged]
    # python.org/doc 两条跟踪参数链接合并为一条，且有两个来源
    doc = next(r for r in merged if "python.org/doc" in r["url"])
    assert set(doc["providers"]) == {"tavily", "serper"}
    # 同主机名最多保留 2 条
    assert sum(1 for u in urls if ws._domain(u) == "python.org") <= 2
    # 摘要合并取更长的一份，日期来自真实返回字段
    assert "更长一点" in doc["snippet"]
    assert doc["published_at"] == "2026-12-01"
    # 没有日期的条目不能凭空补日期
    other = next(r for r in merged if r["url"] == "https://example.com/python")
    assert "published_at" not in other or not other["published_at"]


def test_run_search_multi_source_rrf_and_failed_provider():
    calls = []

    def tavily(q, size, cfg, timeout):
        calls.append(("tavily", q))
        return [_item("Python 官方文档", "https://python.org/doc", "Python 教程"),
                _item("无关页", "https://unrelated.example/x", "天气")]

    def serper(q, size, cfg, timeout):
        calls.append(("serper", q))
        return [_item("Python 官方文档", "https://www.python.org/doc", "Python 文档"),
                _item("Python 教程", "https://docs.python.org/3/tutorial", "Python tutorial")]

    def broken(q, size, cfg, timeout):
        raise RuntimeError("HTTP 429 rate limited")

    result = ws.run_search(
        "Python 官方文档", 5,
        config={"tavily_enabled": True, "language": "auto"},
        providers_override=["tavily", "serper", "brave"],
        runner_map={"tavily": tavily, "serper": serper, "brave": broken},
    )
    assert result["ok"] is True
    assert result["providers"]["succeeded"] == ["serper", "tavily"]
    assert any(f["provider"] == "brave" and "429" in f["error"]
               for f in result["providers"]["failed"])
    top = result["results"][0]
    assert "python.org/doc" in top["url"]
    assert set(top["providers"]) == {"tavily", "serper"}
    assert top["rrf_score"] > 0
    assert calls  # provider actually called


def test_run_search_rewrites_and_retries_when_results_irrelevant():
    seen = []

    def runner(q, size, cfg, timeout):
        seen.append(q)
        if q == "请问一下 Python 是什么":
            return [_item("天气预报表", "https://weather.example/1", "今天晴")]
        return [_item("Python 官方文档", "https://python.org/doc",
                      "Python 是什么：一门编程语言")]

    result = ws.run_search(
        "请问一下 Python 是什么", 3,
        config={"tavily_enabled": True},
        providers_override=["tavily"],
        runner_map={"tavily": runner},
    )
    assert result["queries_tried"][0] == "请问一下 Python 是什么"
    assert result["queries_tried"][1] == "Python"
    assert "Python" in seen
    assert result["results"][0]["url"] == "https://python.org/doc"
    assert result["ok"] is True


def test_run_search_falls_back_to_freeserp_when_all_primary_fail():
    def broken(q, size, cfg, timeout):
        raise RuntimeError("HTTP 500")

    def freeserp(q, size, cfg, timeout):
        return [_item("Python", "https://python.org", "Python 官网")]

    result = ws.run_search(
        "Python", 3, config={"tavily_enabled": True},
        providers_override=["tavily"],
        runner_map={"tavily": broken, "freeserp": freeserp},
    )
    assert result["ok"] is True
    assert result["fallback_used"] is True
    assert "freeserp" in result["providers"]["succeeded"]


def test_run_search_all_fail_reports_error():
    def broken(q, size, cfg, timeout):
        raise RuntimeError("timeout")

    result = ws.run_search(
        "Python", 3, config={"tavily_enabled": True},
        providers_override=["tavily"],
        runner_map={"tavily": broken},
    )
    assert result["ok"] is False
    assert result["count"] == 0
    assert "所有搜索来源均失败" in result["error"]


def test_run_fetch_blocks_private_and_non_https(monkeypatch):
    for url in ("http://example.com", "https://127.0.0.1/a",
                "https://localhost/a", "https://192.168.1.10/a",
                "https://[::1]/a"):
        out = ws.run_fetch(url, config={"jina_mode": "off"})
        assert out["ok"] is False
        assert "error" in out


def test_run_fetch_local_extract_and_jina_fallback(monkeypatch):
    html = ("<html><head><title>示例 页面</title><style>.x{}</style></head>"
            "<body><nav>导航噪声</nav><article><h1>标题</h1>"
            "<p>第一段 &amp; 内容</p><script>var x=1</script></article>"
            "<footer>页脚</footer></body></html>")
    monkeypatch.setattr(ws, "_fetch_local", lambda url, timeout: {
        "final_url": url, "title": "示例 页面", "content": ws._strip_html(html)[1],
        "extractor": "local"})
    out = ws.run_fetch("https://example.com/a", 12000, config={"jina_mode": "off"})
    assert out["ok"] is True and out["extractor"] == "local"
    assert "第一段 & 内容" in out["content"]
    assert "导航噪声" not in out["content"]
    assert "var x" not in out["content"]

    # fallback：本地过短且启用 Jina 时补抓
    monkeypatch.setattr(ws, "_fetch_local", lambda url, timeout: {
        "final_url": url, "title": "", "content": "短", "extractor": "local"})
    monkeypatch.setattr(ws, "_jina_reader", lambda url, key, timeout: {
        "final_url": url, "title": "Jina 标题",
        "content": "Jina 补抓的完整正文 " * 40, "extractor": "jina"})
    out2 = ws.run_fetch("https://example.com/a", 12000,
                        config={"jina_mode": "fallback", "jina_api_key": ""})
    assert out2["ok"] is True and out2["extractor"] == "jina"
    assert "privacy_note" in out2
    assert out2["chars"] > 0 and out2["truncated"] is False


def test_search_tool_text_wrapped_as_untrusted(tmp_path, monkeypatch):
    monkeypatch.setattr(ws, "run_search", lambda q, size, data_dir=None: {
        "ok": True, "query": q, "count": 1,
        "results": [_item("标题", "https://example.com", "摘要")]})
    text = ws.search_tool_text("测试", 2, data_dir=tmp_path)
    assert has_untrusted_boundary(text)
    assert "source=web_search" in text
    payload = json.loads(text[text.index("{"):text.rindex("}") + 1])
    assert payload["results"][0]["url"] == "https://example.com"


def test_builtin_specs_search_uses_bound_data_dir(tmp_path, monkeypatch):
    from yoai.tools_builtin import builtin_tool_specs
    seen = {}

    def fake_search(q, size=5, data_dir=None):
        seen["data_dir"] = data_dir
        return "ok"

    monkeypatch.setattr(ws, "search_tool_text", fake_search)
    specs = {s.name: s for s in builtin_tool_specs(tmp_path / "ws", data_dir=tmp_path / "data")}
    assert "web_search" in specs and "web_fetch" in specs
    # 直接调用闭包（Core 执行层也会走同一 handler），确认绑定了 data_dir
    result = specs["web_search"].handler(q="x", size=1)
    assert result == "ok"
    assert Path(seen["data_dir"]) == tmp_path / "data"


def test_session_web_search_reads_root_search_config(tmp_path, monkeypatch):
    """聊天/项目会话的 agent data_dir 在子目录时，联网工具仍读根目录 search_config.json。"""
    import json
    from yai_core import ModelResponse, ScriptedModel
    from yoai.bootstrap import agent_kwargs
    from yoai.session import SessionManager

    monkeypatch.delenv("YOAI_DATA_DIR", raising=False)
    root = tmp_path
    (root / "search_config.json").write_text(json.dumps({
        "tavily_enabled": True,
        "tavily_api_key": "tvly-test-key",
        "querit_api_key": "q-test-key",
    }), encoding="utf-8")

    seen_cfgs = []

    def fake_tavily(q, size, cfg, timeout):
        seen_cfgs.append(("tavily", cfg.get("tavily_api_key")))
        return [{"title": f"Tavily {q}", "url": "https://example.com/tavily", "snippet": "t"}]

    def fake_querit(q, size, cfg, timeout):
        seen_cfgs.append(("querit", cfg.get("querit_api_key")))
        return [{"title": f"Querit {q}", "url": "https://example.com/querit", "snippet": "q"}]

    def fake_freeserp(q, size, cfg, timeout):
        raise AssertionError("主源成功时不应回退到 freeserp")

    sm = SessionManager(
        root / "sessions",
        model_factory=lambda: ScriptedModel([ModelResponse(content="ok")]),
        agent_kwargs=agent_kwargs(root),
        memory_dir_for_session=lambda s: root / "sessions" / "shared",
    )
    sm.create("chat")
    agent = sm.current_agent()
    assert Path(agent._data_dir) == root / "sessions" / "shared"
    assert Path(agent._search_data_dir) == root

    orig_run_search = ws.run_search

    def traced_run_search(q, size=5, *, data_dir=None, **kw):
        return orig_run_search(q, size, data_dir=data_dir,
                               runner_map={"tavily": fake_tavily, "querit": fake_querit,
                                           "freeserp": fake_freeserp}, **kw)

    monkeypatch.setattr(ws, "run_search", traced_run_search)
    # 闭包内部是 from yoai.web_search import search_tool_text，替换模块属性即可生效
    specs = {s.name: s for s in agent._all_tool_specs}
    raw = specs["web_search"].handler(q="蜜雪冰城 主题曲", size=3)
    payload = json.loads(raw[raw.find("{"):raw.rfind("}") + 1])

    assert ("tavily", "tvly-test-key") in seen_cfgs
    assert ("querit", "q-test-key") in seen_cfgs
    assert set(payload["providers"]["succeeded"]) == {"querit", "tavily"}
    assert payload["fallback_used"] is False
    assert payload["ok"] is True