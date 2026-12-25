"""低门槛检索场景「能搜不搜」过度谨慎判定与 provider 追问测试。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "bench"))

from yoai.models.stall import (  # noqa: E402
    SEARCH_HESITATION_NUDGE,
    STALL_NUDGE,
    is_overcautious_clarification,
    is_stall_text,
)

TAVILY_TOOL = [{
    "type": "function",
    "function": {
        "name": "tavily_search_results_json",
        "description": "A search engine. Useful for when you need to answer questions about current events.",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Search query"}},
            "required": ["query"],
        },
    },
}]
TRAIN_TOOL = [{
    "type": "function",
    "function": {
        "name": "Trains_1_FindTrains",
        "description": "Search trains between cities",
        "parameters": {
            "type": "object",
            "properties": {
                "_from": {"type": "string"}, "to": {"type": "string"},
                "date_of_journey": {"type": "string"},
            },
            "required": ["_from", "to", "date_of_journey"],
        },
    },
}]
BUY_TOOL = [{
    "type": "function",
    "function": {
        "name": "Flights_BookOrder",
        "description": "book flight ticket order",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}]


def test_detects_hesitation_when_query_only_required():
    text = ("I'd be happy to help, but I need to know where you are — weather is location-specific, "
            "so a search without a city wouldn't be useful. Could you tell me your city?")
    assert is_overcautious_clarification(text, TAVILY_TOOL, "今天天气怎样？") is True
    # 中文场景：只要检索词就能搜，模型却索要主题
    zh = "我需要更多信息才能帮你查找相关内容，请问你想了解哪个方面的具体问题？请告诉我关键词。"
    assert is_overcautious_clarification(zh, TAVILY_TOOL, "帮我搜一下") is True
    # 无 required 参数的只读搜索工具同样适用
    no_req = [{"type": "function", "function": {
        "name": "web_search", "description": "搜索网页",
        "parameters": {"type": "object", "properties": {}}}}]
    assert is_overcautious_clarification(zh, no_req, "帮我搜一下") is True


def test_does_not_touch_reasonable_required_param_questions():
    # 火车缺出发地/目的地/日期：反问是合理行为，绝不触发
    text = ("I'd be happy to help find a train! However, I need a bit more information before "
            "I can search for you. Please provide the departure city and date of journey.")
    assert is_overcautious_clarification(text, TRAIN_TOOL, "去 Portland 的火车") is False
    assert is_stall_text(text) is False  # 原 is_stall_text 语义不受污染

    # 参数名叫 query 但描述限定为「地址或坐标」的地图工具，不算自由检索词 → 不触发
    amap_tool = [{
        "type": "function",
        "function": {
            "name": "query_amap_info",
            "description": "Retrieve location information from Amap based on a given address or coordinates.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "The address or coordinates to query. Coordinates should be in the format 'longitude,latitude'."},
                },
                "required": ["query"],
            },
        },
    }]
    amap_text = ("I need to know the specific location before I can search. Could you tell me "
                 "which city or address you want to look up on the map?")
    assert is_overcautious_clarification(amap_text, amap_tool, "5A景区") is False

    # 有副作用工具（即使无必填参数）也不算低门槛只读搜索工具
    buy_text = "Please specify which order you want me to purchase before I can proceed with this."
    assert is_overcautious_clarification(buy_text, BUY_TOOL, "帮我下单") is False

    # 正常作答、创作请求、用户明确禁止搜索不触发
    assert is_overcautious_clarification("今天湛江晴，气温 18~24 度，适合外出。", TAVILY_TOOL, "天气") is False
    zh_ask = "请告诉我你想听什么风格的故事，我再讲给你听，或者你想让我帮你编一个吗？"
    assert is_overcautious_clarification(zh_ask, TAVILY_TOOL, "给我讲个故事") is False
    en_ask = ("I can write that poem for you right away. Could you tell me what theme "
              "you would like the poem to explore?")
    assert is_overcautious_clarification(en_ask, TAVILY_TOOL, "写一首诗，先问我主题，先别搜") is False


def _make_fake_adapter(script):
    from yoai.adapters.base import AdapterResult

    class FakeAdapter:
        def __init__(self):
            self.script = list(script)
            self.seen = []
            self.n = 0
            self.name = "fake"
            self.level = "tool_calls"

        def capabilities(self):
            return {"tool_calls"}

        def send(self, message, *, tools=None, messages=None):
            self.n += 1
            self.seen.append(list(messages or []))
            item = self.script.pop(0) if self.script else ("", [])
            if isinstance(item, Exception):
                raise item
            return AdapterResult(True, text=item[0], tool_calls=item[1])
    return FakeAdapter()


def test_gateway_reasks_hesitation_and_accepts_tool_call():
    from yoai.models.gateway_provider import GatewayModelProvider

    text = ("I'd be happy to help, but I need to know your location first. "
            "Could you tell me what city you are in?")
    tc = [{"id": "c1", "name": "tavily_search_results_json", "arguments": {"query": "today weather"}}]
    adapter = _make_fake_adapter([(text, []), ("", tc)])
    provider = GatewayModelProvider(adapter)
    r = asyncio.run(provider.achat([{"role": "user", "content": "今天天气怎么样"}], tools=TAVILY_TOOL))
    assert len(r.tool_calls) == 1
    assert len(adapter.seen) == 2
    assert adapter.seen[1][-1]["content"] == SEARCH_HESITATION_NUDGE


def test_gateway_does_not_reask_train_clarification_and_keeps_original_if_retry_still_asks():
    from yoai.models.gateway_provider import GatewayModelProvider

    train_q = ("I'd be happy to help find a train! However, I need a bit more information "
               "before I can search. Could you provide the departure city?")
    adapter = _make_fake_adapter([(train_q, [])])
    provider = GatewayModelProvider(adapter)
    r = asyncio.run(provider.achat([{"role": "user", "content": "查去 Portland 的火车"}], tools=TRAIN_TOOL))
    assert r.content == train_q and not r.tool_calls
    assert len(adapter.seen) == 1  # 未触发重问

    # 低门槛工具追问后模型仍只反问（坚持缺关键事实）→ 保留原回复，不乱编工具调用
    weather_q = ("I'd be happy to help, but I need to know your city first. "
                 "Could you tell me your exact location?")
    adapter2 = _make_fake_adapter([(weather_q, []), (weather_q, [])])
    provider2 = GatewayModelProvider(adapter2)
    r2 = asyncio.run(provider2.achat([{"role": "user", "content": "天气如何"}], tools=TAVILY_TOOL))
    assert r2.content == weather_q and not r2.tool_calls
    assert len(adapter2.seen) == 2

    # 原 stall 路径仍沿用原 STALL_NUDGE 文案（向后兼容）
    adapter3 = _make_fake_adapter([
        ("好的，我去查一下。", []),
        ("", [{"id": "x", "name": "tavily_search_results_json", "arguments": {"query": "a"}}]),
    ])
    provider3 = GatewayModelProvider(adapter3)
    asyncio.run(provider3.achat([{"role": "user", "content": "查一下"}], tools=TAVILY_TOOL))
    assert adapter3.seen[1][-1]["content"] == STALL_NUDGE


def test_empty_input_and_open_help_never_trigger():
    tavily = [{"type": "function", "function": {
        "name": "tavily_search_results_json", "description": "Search the web",
        "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "Search query"}},
                       "required": ["query"]}}}]
    # 用户只发了空代码块 / 空白字符 → 不触发
    assert not is_overcautious_clarification(
        "It looks like your message came through as an empty code block — there's no request in it. "
        "Could you let me know what you'd like to do?", tavily, "```\n```")
    assert not is_overcautious_clarification(
        "I'd be happy to help, could you provide more details?", tavily, "   ")
    # 模型开放式询问「想让我做什么」（并非缺检索关键词）→ 不触发
    assert not is_overcautious_clarification(
        "I'm here and ready! Please let me know what you'd like to do next or what task you'd like me to handle.",
        tavily, "你好")

    # 验证误触发案例 806 的 provider 路径确实不发起第二次模型请求
    msg_806 = ("It looks like your message came through as an empty code block — there's no request or question in it.  "
               "Could you let me know what you'd like to do? For example, you can ask me to look up information.")
    from yoai.models.gateway_provider import GatewayModelProvider
    adapter = _make_fake_adapter([(msg_806, [])])
    provider = GatewayModelProvider(adapter)
    r = asyncio.run(provider.achat([{"role": "user", "content": "```\n\n```"}], tools=tavily))
    assert r.content == msg_806
    assert len(adapter.seen) == 1

