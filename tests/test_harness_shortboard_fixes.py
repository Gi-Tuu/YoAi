"""成绩单短板修复单测：记忆先读后写/追加合并、外部存储优先提示、思考截断恢复与参数解析。"""
from __future__ import annotations

import json

from yai_core import build_spec

from yoai.capabilities import PersonalCapabilities
from yoai.context import PersonalContext
from yoai.models.gateway_provider import GatewayModelProvider
from yoai.models.openai_compat_adapter import (
    OpenAICompatAdapter,
    _extract_text,
    _extract_tool_calls,
)
from yoai.adapters.base import AdapterResult
from yoai.tool_resilience import apply_disambiguation_hints, external_store_hints


# --- 1. 个人记忆先读后写与追加合并 ---

def test_remember_append_merges_and_dedupes(tmp_path):
    ctx = PersonalContext(tmp_path / "facts.json")
    assert ctx.remember("reading", "三体") == "已记住：reading"
    msg = ctx.remember("reading", "活着", mode="append")
    assert "三体、活着" in msg
    msg2 = ctx.remember("reading", "活着、人类简史", mode="append")
    assert ctx.recall("reading") == "三体、活着、人类简史"
    assert "共 3 项" in msg2


def test_remember_append_comma_list_and_key_normalization(tmp_path):
    ctx = PersonalContext(tmp_path / "facts.json")
    ctx.remember("Shopping", "鸡蛋,牛奶")
    ctx.remember("shopping", "牙膏,牛奶", mode="append")
    assert len(ctx.list_all()) == 1
    assert ctx.recall("Shopping") == "鸡蛋,牛奶,牙膏"
    # replace 仍是纯覆盖，不会把新旧城市拼在一起
    ctx.remember("Shopping", "苹果", mode="replace")
    assert ctx.recall("Shopping") == "苹果"


def test_remember_fact_schema_and_mode(tmp_path):
    class _Goals:
        pass

    cap = PersonalCapabilities(PersonalContext(tmp_path / "f.json"), _Goals())
    spec = build_spec(cap.remember_fact)
    mode_prop = spec.input_schema["properties"]["mode"]
    assert mode_prop["enum"] == ["replace", "append"]
    assert "读旧值" in spec.description
    cap.remember_fact("weekend_plan", "理发")
    cap.remember_fact("weekend_plan", "看电影、打球", mode="append")
    val = str(cap.recall_fact("weekend_plan"))
    assert "理发" in val and "看电影" in val and "打球" in val


# --- 2. 外部业务存储工具组提示 ---

class _Spec:
    def __init__(self, name: str, desc: str):
        self.name = name
        self.description = desc

    def __repr__(self):
        return f"_Spec({self.name})"


from dataclasses import dataclass


@dataclass
class _DSpec:
    name: str
    description: str


def test_external_store_hints_kv_group():
    specs = [
        _DSpec("kv_list", "列出记忆库当前所有键名"),
        _DSpec("kv_get", "按键读取记忆值"),
        _DSpec("kv_set", "写入或覆盖记忆键值"),
        _DSpec("memory_query", "只读查询长期记忆"),
        _DSpec("remember_fact", "记住一条个人事实"),
    ]
    out = apply_disambiguation_hints(specs, external_names={"kv_list", "kv_get", "kv_set"})
    by_name = {s.name: s.description for s in out}
    assert "先读后写" in by_name["kv_set"] and "写入或覆盖记忆键值" in by_name["kv_set"]
    assert "专用业务存储工具" in by_name["memory_query"]
    assert "原键名" in by_name["remember_fact"]
    # 幂等：再跑一次描述不重复叠加
    out2 = apply_disambiguation_hints(out, external_names={"kv_list", "kv_get", "kv_set"})
    assert all(a.description == b.description for a, b in zip(out, out2))


def test_external_store_hints_not_applied_without_pair():
    # 纯内置池不注入外部存储提示
    hints = external_store_hints(set())
    assert hints == {}
    # 只有写工具没有配套读工具，不算完整键值存储组，不引导「先读」
    hints2 = external_store_hints({"save_note"})
    assert hints2 == {}


# --- 3. adapter：finish_reason=length 不把半截思考冒充正文 ---

def test_extract_text_reasoning_fallback_only_on_normal_finish():
    d = {"choices": [{"finish_reason": "length", "message": {"content": "", "reasoning_content": "We need to parse..."}}]}
    text, _ = _extract_text(d)
    assert text == ""
    d_stop = {"choices": [{"finish_reason": "stop", "message": {"content": None, "reasoning_content": "最终答案"}}]}
    text2, _ = _extract_text(d_stop)
    assert text2 == "最终答案"


def _make_adapter(tmp_path, monkeypatch, payload_resp=None, sse_lines=None):
    p = tmp_path / ".env"
    p.write_text("OPENAI_BASE_URL=https://fake/v1\nOPENAI_API_KEY=k\nLLM_MODEL=m\n", encoding="utf-8")
    captured: list[dict] = []
    if payload_resp is not None:
        import yoai.models.openai_compat_adapter as mod

        def fake_post(url, payload, headers, timeout):
            captured.append(payload)
            return payload_resp

        monkeypatch.setattr(mod, "post_json", fake_post)
    if sse_lines is not None:
        import urllib.request

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def __iter__(self):
                return iter([(line + "\n").encode() for line in sse_lines])

        import yoai.models.openai_compat_adapter as _oca
        monkeypatch.setattr(_oca, "open_stream", lambda req, timeout: _Resp())
        import urllib.request as ureq

        orig_req = ureq.Request

        class _CapReq(orig_req):
            def __init__(self, url, data=None, *a, **kw):
                captured.append(json.loads(data.decode("utf-8")))
                super().__init__(url, data=data, *a, **kw)

        monkeypatch.setattr(urllib.request, "Request", _CapReq)
    a = OpenAICompatAdapter(env_path=p, transport_retries=0, max_tokens=2048)
    return a, captured


def test_nonstream_length_truncation_returns_empty_ok_and_max_tokens_override(tmp_path, monkeypatch):
    resp = {
        "choices": [{
            "finish_reason": "length",
            "message": {"content": None, "reasoning_content": "We need to parse the user's request..."},
        }],
        "usage": {"prompt_tokens": 100, "completion_tokens": 2048},
    }
    a, captured = _make_adapter(tmp_path, monkeypatch, payload_resp=resp)
    a.stream = False
    r = a.send("hi")
    assert r.ok is True and r.text == "" and not r.tool_calls
    assert r.meta["finish_reason"] == "length" and r.meta["truncated_reasoning"] is True

    # 单次 max_tokens 覆盖生效且不污染实例默认值
    ok_resp = {
        "choices": [{
            "finish_reason": "tool_calls",
            "message": {"content": None, "tool_calls": [
                {"id": "1", "function": {"name": "f", "arguments": '{"x": 1}'}}
            ]},
        }],
        "usage": {"prompt_tokens": 100, "completion_tokens": 200},
    }
    monkeypatch.setattr("yoai.models.openai_compat_adapter.post_json",
                        lambda url, payload, headers, timeout: (captured.append(payload) or ok_resp))
    r2 = a.send("hi", max_tokens=4096)
    assert r2.tool_calls and r2.tool_calls[0]["arguments"] == {"x": 1}
    assert captured[-1]["max_tokens"] == 4096
    assert a.max_tokens == 2048


def test_stream_length_truncation_not_fallback_reasoning(tmp_path, monkeypatch):
    lines = [
        "data: " + json.dumps({"choices": [{"delta": {"reasoning_content": "We need to parse"}}]}),
        "data: " + json.dumps({"choices": [{"delta": {"reasoning_content": " the user"}}]}),
        "data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "length"}],
                               "usage": {"prompt_tokens": 10, "completion_tokens": 2048}}),
        "data: [DONE]",
    ]
    a, _ = _make_adapter(tmp_path, monkeypatch, sse_lines=lines)
    a.stream = True
    r = a.send("hi")
    assert r.ok is True and r.text == "" and not r.tool_calls
    assert r.meta["finish_reason"] == "length" and r.meta["truncated_reasoning"] is True


def test_nonstream_tool_calls_bad_json_not_silent_empty():
    data = {"choices": [{"message": {"tool_calls": [
        {"id": "a", "function": {"name": "f1", "arguments": '{"city": "广州'}},
        {"id": "b", "function": {"name": "f2", "arguments": "[1,2]"}},
    ]}}]}
    calls = _extract_tool_calls(data)
    assert calls[0]["arguments"] == {"city": "广州"}  # repair 成功
    assert "_parse_error" in calls[1]["arguments"]  # 非对象参数不再静默 {} 或丢成空参


# --- 4. GatewayModelProvider：思考截断自动提预算恢复一次 ---

class _FakeAdapter:
    max_tokens = 2048

    def __init__(self, results):
        self.results = list(results)
        self.seen = []

    def capabilities(self):
        return {"tool_calls"}

    def send(self, message, *, tools=None, messages=None, max_tokens=None):
        self.seen.append({"max_tokens": max_tokens, "messages": list(messages or [])})
        return self.results.pop(0)


def test_gateway_recovers_truncated_reasoning_with_boost(tmp_path):
    first = AdapterResult(True, text="", level="ok", meta={"finish_reason": "length"}, tool_calls=[])
    second = AdapterResult(
        True, text="", level="ok", meta={"finish_reason": "tool_calls"},
        tool_calls=[{"id": "c1", "name": "calc", "arguments": {"x": 1}}],
    )
    ad = _FakeAdapter([first, second])
    prov = GatewayModelProvider(ad)
    resp = asyncio_run(prov.achat([{"role": "user", "content": "算一下"}], [{"type": "function", "function": {"name": "calc"}}]))
    assert resp.tool_calls and resp.tool_calls[0].name == "calc"
    assert len(ad.seen) == 2
    assert ad.seen[0]["max_tokens"] is None
    assert ad.seen[1]["max_tokens"] == 4096
    assert "截断" in ad.seen[1]["messages"][-1]["content"]


def test_gateway_recovers_length_cut_when_thinking_leaked_into_content():
    # Dots 有时把英文推理草稿直接写进 content，并以 finish_reason=length 截断、无 tool_calls
    first = AdapterResult(True, text="We need to parse the user request. It contains...", level="ok",
                          meta={"finish_reason": "length"}, tool_calls=[])
    second = AdapterResult(
        True, text="", level="ok", meta={"finish_reason": "tool_calls"},
        tool_calls=[
            {"id": "c1", "name": "disp", "arguments": {"t": 5}},
            {"id": "c2", "name": "disp", "arguments": {"t": 10}},
        ],
    )
    ad = _FakeAdapter([first, second])
    prov = GatewayModelProvider(ad)
    resp = asyncio_run(prov.achat([{"role": "user", "content": "算位移"}],
                                  [{"type": "function", "function": {"name": "disp"}}]))
    assert len(resp.tool_calls) == 2
    assert ad.seen[1]["max_tokens"] == 4096
    assert "直接输出所需的工具调用" in ad.seen[1]["messages"][-1]["content"] or "工具调用" in ad.seen[1]["messages"][-1]["content"]


def test_gateway_recovers_length_cut_with_partial_tool_calls():
    # 已发出 1 个 tool_call 但随后被 length 截断（并行少发），同样应触发恢复并返回恢复后的完整调用
    first = AdapterResult(
        True, text="We need to parse...", level="ok", meta={"finish_reason": "length"},
        tool_calls=[{"id": "c1", "name": "disp", "arguments": {"t": 5}}],
    )
    second = AdapterResult(
        True, text="", level="ok", meta={"finish_reason": "tool_calls"},
        tool_calls=[
            {"id": "r1", "name": "disp", "arguments": {"t": 5}},
            {"id": "r2", "name": "disp", "arguments": {"t": 10}},
            {"id": "r3", "name": "disp", "arguments": {"t": 15}},
        ],
    )
    ad = _FakeAdapter([first, second])
    prov = GatewayModelProvider(ad)
    resp = asyncio_run(prov.achat([{"role": "user", "content": "算位移"}],
                                  [{"type": "function", "function": {"name": "disp"}}]))
    assert len(resp.tool_calls) == 3 and resp.tool_calls[0].id == "r1"
    assert ad.seen[1]["max_tokens"] == 4096


def test_gateway_normal_stop_reasoning_fallback_no_reask(tmp_path):
    ok = AdapterResult(True, text="最终答案", level="ok", meta={"finish_reason": "stop"}, tool_calls=[])
    ad = _FakeAdapter([ok])
    prov = GatewayModelProvider(ad)
    resp = asyncio_run(prov.achat([{"role": "user", "content": "hi"}], None))
    assert resp.content == "最终答案" and len(ad.seen) == 1


def asyncio_run(coro):
    import asyncio
    return asyncio.run(coro)
