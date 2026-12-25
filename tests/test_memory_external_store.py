from __future__ import annotations

from yai_core import ModelResponse, ScriptedModel, build_spec

from yoai.agent import YoAiAgent
from yoai.capabilities import MemoryWriteGate, external_write_tool_names
from yoai.tool_resilience import DISAMBIGUATION_HINTS

ORIGINAL_TASK = "我的通知邮箱换成 zhangsan2026@qq.com，手机号没变，另外记一下免打扰时间是晚上23点到早上8点。"


def test_external_write_tool_names_filters_readonly():
    assert external_write_tool_names(["kv_list", "kv_get", "kv_set"]) == ("kv_set",)
    got = external_write_tool_names([
        "get_config", "update_settings", "save_note", "search_items",
        "find_tools", "todo_create", "read_records", "list_items",
    ])
    assert set(got) == {"save_note", "todo_create", "update_settings"}


def test_gate_default_message_backward_compatible():
    gate = MemoryWriteGate()
    gate.begin_turn("今天外面挺热的")
    d = gate.gate_for("remember_fact")({"value": "今天外面挺热"}, None)
    assert d.reject.startswith("未写入长期记忆")
    assert "不要告诉用户已经记住" in d.reject
    assert "请他明确说" in d.reject


def test_gate_reject_gives_external_store_and_original_text_rescue():
    gate = MemoryWriteGate()
    gate.external_write_tools = ("kv_set",)
    gate.begin_turn(ORIGINAL_TASK)
    # 用户已说「记一下」，但模型把时间换算成纯数字格式导致字面重合度不足被拒
    ok, _ = gate.decide("remember_fact", {"value": "23:00-08:00"})
    assert not ok
    d = gate.gate_for("remember_fact")({"value": "23:00-08:00"}, None)
    assert d.reject.startswith("未写入长期记忆")
    assert "kv_set" in d.reject
    assert "新增字段" in d.reject
    assert "用户本轮已明确要求记住" in d.reject
    assert "原话短语" in d.reject
    # 用户本轮明明已经说了「记一下」，不能再误导模型让用户去说「记住」
    assert "请他明确说" not in d.reject
    assert "不要告诉用户已经记住" in d.reject


def test_disambiguation_hint_prioritizes_external_store():
    hint = DISAMBIGUATION_HINTS["remember_fact"]
    assert "专用存储" in hint and "不要用 remember_fact 代替" in hint


def test_agent_registers_external_write_tools_for_gate(tmp_path):
    def kv_set(key: str, value: str) -> str:
        """写入或覆盖指定键的记忆值"""
        return '{"ok":true}'

    def kv_get(key: str) -> str:
        """按键名读取记忆值"""
        return '""'

    def kv_list() -> str:
        """列出记忆库中当前所有键名"""
        return '[]'

    specs = [
        build_spec(kv_set), build_spec(kv_get), build_spec(kv_list),
    ]
    agent = YoAiAgent(
        model=ScriptedModel([ModelResponse(content="ok")]),
        data_dir=tmp_path / "data",
        extra_tool_specs=specs,
    )
    assert "kv_set" in agent.memory_gate.external_write_tools
    assert "kv_get" not in agent.memory_gate.external_write_tools
    assert "kv_list" not in agent.memory_gate.external_write_tools
    rf = next(s for s in agent._all_tool_specs if s.name == "remember_fact")
    assert "专用存储" in rf.description
