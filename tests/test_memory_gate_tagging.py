"""门控拦下的记忆写入，证据必须仍然计入 memory 标签（2026-12-09 真实数据复现）。

真实问题：Core 只在 gate 通过**之后**才发 TOOL_CALL 事件
（``yai_core/policy/authorize.py``）。被长期记忆门控拒绝的调用只有收据
（status=not_started）、没有 TOOL_CALL，采集器因此拿不到工具名——
那一轮证据就掉进 ``(untagged)``，看板看不出"模型反复想写记忆却被拒"。

修复（YoAi 侧，内核零改动）：门控自己知道拦了哪些工具（``MemoryWriteGate``），
宿主把它传给采集器，标签按 ``gate`` 来源补回来，并单独存进证据
（``blocked_tools``），保证重算标签时不会再丢。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yai_core import ModelResponse, ScriptedModel, ToolCallRequest  # noqa: E402

from yoai.agent import YoAiAgent  # noqa: E402
from yoai.evidence import ExecutionEvidenceCollector  # noqa: E402
from yoai.evidence.tags import SOURCE_GATE, enrich_tags, tool_tags  # noqa: E402


def _collect(agent: YoAiAgent, text: str) -> tuple[ExecutionEvidenceCollector, tuple[str, ...]]:
    """跑一轮，把事件喂给采集器；返回 (采集器, 门控拦下的工具名)。"""
    collector = ExecutionEvidenceCollector()

    async def run():
        async for ev in agent.astream(text):
            collector.observe(ev)

    asyncio.run(run())
    return collector, tuple(agent.memory_gate.blocked_tools())


def _finish(collector: ExecutionEvidenceCollector, task: str,
            blocked: tuple[str, ...]) -> object:
    return collector.finish(
        session_id="s1", task=task, task_fingerprint="fp1", fingerprint_tags=(),
        sample_class="evolution", expert_id=None, parent_id=None,
        blocked_tools=blocked)


def test_gate_blocked_tool_maps_to_tag():
    """门控拦下的工具名按同一套映射转标签。"""
    assert tool_tags(["remember_fact"]) == ("memory",)
    assert tool_tags(["remember_event"]) == ("memory",)


def test_enrich_tags_adds_gate_source():
    """被拦下的调用补出标签，来源记成 gate（和真实执行过的 tool 区分）。"""
    tags, src = enrich_tags("我平时写代码主要是 Python", (), (), (),
                            blocked_tools=("remember_fact",))
    assert tags == ("memory",)
    assert src == {"memory": SOURCE_GATE}

    # 真实执行过的仍优先记 tool
    tags, src = enrich_tags("记住城市", (), ["remember_fact"], (),
                            blocked_tools=("remember_event",))
    assert tags == ("memory",)
    assert src == {"memory": "tool"}


def test_gate_blocked_memory_call_is_tagged_memory(tmp_path):
    """端到端：门控真的拦下写入，证据仍要有 memory 标签，且事实没落盘。

    用的这轮是"临时安排"（本周末去超市）——门控按设计拒绝把它写进长期记忆。
    """
    model = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c1", name="remember_fact",
            arguments={"key": "todo", "value": "周六下午去超市采购日用品", "tag": "plan"})]),
        ModelResponse(content="好的。"),
    ])
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    collector, blocked = _collect(agent, "这周六下午我要去超市采购日用品。")
    tool_calls = list(collector._acc.tool_calls)

    assert blocked == ("remember_fact",), "门控应当拦下这次写入"
    assert "remember_fact" not in tool_calls, "Core 对被拒的调用不发 TOOL_CALL（这正是问题根源）"
    assert agent.context.count() == 0, "被拦下的写入不应落盘"

    evidence = _finish(collector, "这周六下午我要去超市采购日用品。", blocked)
    assert "memory" in evidence.fingerprint_tags, evidence.fingerprint_tags
    assert evidence.tag_sources["memory"] == SOURCE_GATE
    assert evidence.blocked_tools == ("remember_fact",)


def test_gate_blocked_event_call_is_tagged_memory(tmp_path):
    """remember_event 与 remember_fact 受同一道门控管，两个都得算 memory 标签。"""
    model = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c1", name="remember_event",
            arguments={"what": "周六下午去超市采购日用品", "speaker": "user"})]),
        ModelResponse(content="好的。"),
    ])
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    collector, blocked = _collect(agent, "这周六下午我要去超市采购日用品。")

    assert blocked == ("remember_event",), blocked
    assert agent.temporal_memory.count() == 0

    evidence = _finish(collector, "这周六下午我要去超市采购日用品。", blocked)
    assert "memory" in evidence.fingerprint_tags, evidence.fingerprint_tags
    assert evidence.tag_sources["memory"] == SOURCE_GATE


def test_blocked_tools_survive_persistence(tmp_path):
    """blocked_tools 要落盘，否则重算标签时又会丢。"""
    from yoai.evidence import ExecutionEvidence

    evidence = ExecutionEvidence.create(
        session_id="s1", task="我平时写代码主要是 Python",
        task_fingerprint="fp1", fingerprint_tags=("memory",),
        blocked_tools=("remember_fact",))
    restored = ExecutionEvidence.from_dict(evidence.to_dict())
    assert restored.blocked_tools == ("remember_fact",)
    assert restored.fingerprint_tags == ("memory",)

    # 旧证据（没有这个字段）不能炸
    old = ExecutionEvidence.from_dict({"session_id": "s1", "task": "x"})
    assert old.blocked_tools == ()


def test_allowed_memory_call_still_tagged_as_tool(tmp_path):
    """回归护栏：正常放行的写入仍然是 tool 来源，别被新逻辑改成 gate。"""
    model = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c1", name="remember_fact",
            arguments={"key": "theme", "value": "深色主题", "tag": "ui"})]),
        ModelResponse(content="已记住。"),
    ])
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    collector, blocked = _collect(agent, "记住我偏好深色主题")
    tool_calls = list(collector._acc.tool_calls)

    assert blocked == ()
    assert "remember_fact" in tool_calls
    assert agent.context.recall("theme") == "深色主题"

    evidence = _finish(collector, "记住我偏好深色主题", blocked)
    assert "memory" in evidence.fingerprint_tags
    assert evidence.tag_sources["memory"] == "tool"
    assert evidence.blocked_tools == ()
