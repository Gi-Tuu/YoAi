from __future__ import annotations

import time

from yoai import web_search as ws


LITE_SAMPLE = """
<html><body>
<table>
<tr><td><a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fbaike.baidu.com%2Fitem%2Ffoo&amp;rut=abc" class='result-link'>蜜雪冰城 <b>主题曲</b> - 百度百科</a></td></tr>
<tr><td class='result-snippet'>《蜜雪冰城主题曲》由 <b>蜜雪冰城</b> 于 2019 年推出。</td></tr>
<tr><td><a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fpage%3Fa%3D1%26b%3D2" class="result-link">第二 <b>条</b>结果</a></td></tr>
<tr><td class='result-snippet'>第二段摘要 &amp; 实体</td></tr>
<tr><td><a class="result-link" href="javascript:void(0)">无效链接</a></td></tr>
</table>
</body></html>
"""

HTML_SAMPLE = """
<div class="result__body">
<h2 class="result__title"><a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa">标题甲</a></h2>
<a class="result__snippet" href="...">摘要 <b>甲</b> 内容</a>
</div>
<style>.anomaly-modal { display: none; }</style>
"""

ANOMALY_SAMPLE = """
<html><body><div class="anomaly-modal__title">Unfortunately, bots use DuckDuckGo too.</div>
<form id="challenge-form"></form></body></html>
"""


def test_parse_lite_and_html_and_unwrap_urls():
    items = ws.parse_duckduckgo_html(LITE_SAMPLE, 10)
    assert len(items) == 2
    assert items[0]["url"] == "https://baike.baidu.com/item/foo"
    assert items[0]["title"] == "蜜雪冰城 主题曲 - 百度百科"
    assert items[0]["snippet"] == "《蜜雪冰城主题曲》由 蜜雪冰城 于 2019 年推出。"
    assert items[1]["url"] == "https://example.org/page?a=1&b=2"
    assert items[1]["snippet"] == "第二段摘要 & 实体"

    h_items = ws.parse_duckduckgo_html(HTML_SAMPLE, 5)
    assert len(h_items) == 1 and h_items[0]["title"] == "标题甲"
    assert h_items[0]["snippet"] == "摘要 甲 内容"


def test_config_flag_and_view_and_merge(tmp_path):
    sc = ws.SearchConfig(tmp_path)
    view = sc.view()
    assert view["duckduckgo_enabled"] is True
    assert any(p["id"] == "duckduckgo" for p in view["providers"])
    saved = sc.save({"duckduckgo_enabled": False})
    assert saved["duckduckgo_enabled"] is False
    assert "duckduckgo" not in ws._selected_providers(saved)
    assert "duckduckgo" not in [p["id"] for p in sc.view()["providers"]]


def test_challenge_triggers_cooldown_and_skips_next(monkeypatch):
    ws.clear_search_cooldowns()
    monkeypatch.setenv("YOAI_DDG_MIN_INTERVAL_S", "0")
    calls = {"n": 0}

    def fake_http(url, data, timeout):
        calls["n"] += 1
        return 202, ANOMALY_SAMPLE

    monkeypatch.setattr(ws, "_ddg_http_page", fake_http)
    try:
        ws._provider_duckduckgo("test", 5, {"language": "auto"}, 5)
        assert False, "应当抛出反爬限速异常"
    except RuntimeError as e:
        assert "429" in str(e) and "ddg_challenge" in str(e)
    assert calls["n"] == 2  # POST + GET 共尝试 2 次后放弃

    # 真实 _run_provider 记录专属冷却
    p, items, err = ws._run_provider("duckduckgo", "q", 5, {}, 5, runner=None)
    assert p == "duckduckgo" and items is None and "ddg_challenge" in err
    cds = ws._active_cooldowns()
    assert "duckduckgo" in cds and 60 <= cds["duckduckgo"] <= 121

    # 聚合入口在冷却期内不再调用 duckduckgo，并如实写进 failed 说明
    fake_res = {"title": "源结果", "url": "https://example.com/1", "snippet": "ok", "published_at": ""}
    monkeypatch.setattr(ws, "_provider_callable", lambda prov, cfg: (
        ws._provider_duckduckgo if prov == "duckduckgo" else (lambda q, s, c, t: [fake_res])
    ))
    before = calls["n"]
    out = ws.run_search("q", size=3, config={"duckduckgo_enabled": True}, providers_override=["duckduckgo", "mcp:fake"])
    assert calls["n"] == before  # 未新增请求，冷却期被跳过
    assert any(f["provider"] == "duckduckgo" and "cooldown" in f["error"] for f in out["providers"]["failed"])
    ws.clear_search_cooldowns()


def test_normal_css_anomaly_class_not_mistaken_as_block(monkeypatch):
    """正常结果页即使带 .anomaly-modal 样式类名，只要有结果就正常返回且不进冷却。"""
    monkeypatch.setenv("YOAI_DDG_MIN_INTERVAL_S", "0")
    monkeypatch.setattr(ws, "_ddg_http_page", lambda url, data, timeout: (200, HTML_SAMPLE))
    items = ws._provider_duckduckgo("q", 5, {}, 5)
    assert len(items) == 1 and items[0]["title"] == "标题甲"


def test_throttle_min_interval(monkeypatch):
    monkeypatch.setenv("YOAI_DDG_MIN_INTERVAL_S", "0.2")
    ws._DDG_LAST_TS[0] = 0.0
    t0 = time.time()
    ws._ddg_throttle()
    ws._ddg_throttle()
    assert time.time() - t0 >= 0.2
