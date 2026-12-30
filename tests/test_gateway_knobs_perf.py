"""reask_on_stall 可关闭开关与 tools_chars 缓存的一致性测试。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from yoai.bootstrap import _env_reask_on_stall
from yoai.model_failover import _reask_stall_for
from yoai.models.gateway_provider import GatewayModelProvider


def test_reask_stall_for_profiles():
    assert _reask_stall_for({}) is True
    assert _reask_stall_for({"reask_on_stall": True}) is True
    assert _reask_stall_for({"reask_on_stall": False}) is False
    for v in ("0", "false", "False", "off", "NO"):
        assert _reask_stall_for({"reask_on_stall": v}) is False
    assert _reask_stall_for({"reask_on_stall": "1"}) is True


def test_env_reask_on_stall(monkeypatch):
    monkeypatch.delenv("YOAI_REASK_ON_STALL", raising=False)
    assert _env_reask_on_stall() is True
    assert _env_reask_on_stall(None) is True
    monkeypatch.setenv("YOAI_REASK_ON_STALL", "false")
    assert _env_reask_on_stall() is False
    assert _env_reask_on_stall({}) is False
    assert _env_reask_on_stall({"reask_on_stall": True}) is True


class _StubAdapter:
    def __init__(self):
        self.send_calls = []

    def capabilities(self):
        return ['chat']

    def send(self, prompt, **kwargs):
        self.send_calls.append(kwargs)
        return SimpleNamespace(
            ok=True,
            text="ok",
            tool_calls=[],
            usage={"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
            meta={"finish_reason": "stop"},
        )


@pytest.mark.asyncio
async def test_tools_chars_cache_and_ledger_consistency(tmp_path):
    import yoai.models.gateway_provider as gpmod

    orig_dumps = json.dumps
    clean_calls = []
    dumps_on_cleaned = {"c1": 0, "c2": 0}
    holders = {}

    def fake_clean(raw):
        clean_calls.append(raw)
        if len(raw) == 1:
            holders["c1"] = [dict(raw[0])]
            return holders["c1"]
        holders["c2"] = [dict(t) for t in raw]
        return holders["c2"]

    import inspect as _insp

    def spy_dumps(obj, *args, **kwargs):
        caller = _insp.currentframe().f_back.f_code.co_name
        if caller == "_ask_once":
            if obj is holders.get("c1"):
                dumps_on_cleaned["c1"] += 1
            elif obj is holders.get("c2"):
                dumps_on_cleaned["c2"] += 1
        return orig_dumps(obj, *args, **kwargs)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(gpmod, "clean_outbound_tools", fake_clean)
    monkeypatch.setattr(gpmod.json, "dumps", spy_dumps)
    try:
        adapter = _StubAdapter()
        gw = GatewayModelProvider(adapter)
        gw.ledger_path = tmp_path / "ledger.jsonl"
        ledger_rows = []
        gw._record_ledger_entry = lambda **kw: ledger_rows.append(kw)  # type: ignore[method-assign]
        raw_tools = [{"type": "function", "function": {"name": "t1", "description": "测试", "parameters": {"type": "object"}}}]
        expected_chars = len(orig_dumps(raw_tools, ensure_ascii=False, default=str))

        for _ in range(3):
            resp, is_err = await gw._ask_once([{"role": "user", "content": "hi"}], raw_tools)
            assert not is_err and resp.content == "ok"

        assert len(ledger_rows) == 3
        assert [r["tools_chars"] for r in ledger_rows] == [expected_chars] * 3
        # 关键断言：clean_outbound_tools 每轮照常执行（3 次），但 json.dumps(tools) 只算了 1 次
        assert len(clean_calls) == 3
        assert dumps_on_cleaned["c1"] == 1

        raw_tools_2 = raw_tools + [{"type": "function", "function": {"name": "t2", "parameters": {"type": "object"}}}]
        await gw._ask_once([{"role": "user", "content": "hi"}], raw_tools_2)
        expected_2 = len(orig_dumps(raw_tools_2, ensure_ascii=False, default=str))
        assert ledger_rows[-1]["tools_chars"] == expected_2 and expected_2 != expected_chars
        assert dumps_on_cleaned["c2"] == 1
    finally:
        monkeypatch.undo()
