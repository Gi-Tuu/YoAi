"""子代理工具（spawn_agent）：隔离执行、深度封顶、权限继承、开关守护。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yai_core import EventType, ModelResponse, ScriptedModel, ToolCallRequest  # noqa: E402
from yai_core import ToolSpec  # noqa: E402

from yoai.agent import YoAiAgent  # noqa: E402
from yoai.subagent import (  # noqa: E402
    SUBAGENT_EXCLUDED_TOOLS, build_spawn_agent_spec, filter_subagent_specs,
    run_subagent_task, subagent_enabled,
)


def _run_agent(agent, task):
    async def main():
        events = []
        async for event in agent.astream(task):
            events.append(event)
        return events
    return asyncio.run(main())


def test_filter_excludes_recursion_memory_writes_and_list_tools():
    specs = [SimpleNamespace(name=n) for n in
             ("spawn_agent", "remember_fact", "remember_event", "list_tools", "file_read", "web_search")]
    assert [s.name for s in filter_subagent_specs(specs)] == ["file_read", "web_search"]
    assert SUBAGENT_EXCLUDED_TOOLS == {"spawn_agent", "remember_fact", "remember_event", "list_tools"}


def test_subagent_enabled_env_switch(monkeypatch):
    monkeypatch.delenv("YOAI_SUBAGENT", raising=False)
    assert subagent_enabled() is True
    monkeypatch.setenv("YOAI_SUBAGENT", "0")
    assert subagent_enabled() is False


def test_run_subagent_task_returns_final_without_parent_context():
    async def main():
        return await run_subagent_task(
            ScriptedModel([ModelResponse(content="子任务结果")]), [], "做点事")
    result = asyncio.run(main())
    assert result["status"] == "ok"
    assert result["final_text"] == "子任务结果"
    assert result["tool_calls"] == []


def test_spawn_agent_end_to_end(tmp_path, monkeypatch):
    """主模型派子代理 → 子代理独立完成 → 结果文本回主上下文 → 主模型收尾。"""
    monkeypatch.delenv("YOAI_SUBAGENT", raising=False)
    model = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c1", name="spawn_agent",
            arguments={"task": "数一下工作区有几个文件"})]),
        ModelResponse(content="工作区共有 3 个文件。"),          # 子代理的那次调用
        ModelResponse(content="已完成：工作区共 3 个文件。"),      # 主模型收尾
    ])
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    assert "spawn_agent" in agent.list_tools()
    events = _run_agent(agent, "帮我看看工作区有多少文件")
    done = next(e for e in events if e.type == EventType.DONE)
    assert done.data["final_text"] == "已完成：工作区共 3 个文件。"


def test_spawn_agent_returns_failure_text_not_exception(tmp_path, monkeypatch):
    """空 task：以结果文本说明，不炸执行器（收据不判失败）。"""
    monkeypatch.delenv("YOAI_SUBAGENT", raising=False)
    agent = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]), data_dir=tmp_path)
    spec = build_spawn_agent_spec(lambda: agent)
    out = asyncio.run(spec.handler(task=""))
    assert "缺少 task" in out


def test_subagent_disabled_by_env(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_SUBAGENT", "0")
    agent = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]), data_dir=tmp_path)
    assert "spawn_agent" not in agent.list_tools()


def test_subagent_inherits_parent_permission_policy(tmp_path, monkeypatch):
    """只读档（deny_all 空白名单）下，子代理的写工具同样被拒——无权提权。"""
    monkeypatch.delenv("YOAI_SUBAGENT", raising=False)
    from yai_core.policy import AllowlistPolicy
    called = []

    def fake_write(path="x"):
        called.append(path)
        return "written"

    write_spec = ToolSpec(
        name="fake_write", description="fake write",
        input_schema={"type": "object", "properties": {"path": {"type": "string"}}},
        handler=fake_write)
    model = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c1", name="spawn_agent", arguments={"task": "写个文件"})]),
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c2", name="fake_write", arguments={"path": "a.txt"})]),   # 子代理的调用
        ModelResponse(content="写不了。"),
        ModelResponse(content="已确认无法写入。"),
    ])
    # 白名单只放行 spawn_agent 本身：外层能派发，内层 fake_write 必须被同一策略拒
    agent = YoAiAgent(
        model=model, data_dir=tmp_path,
        policy=AllowlistPolicy(mode="deny_all", allowed={"spawn_agent"}),
        extra_tool_specs=[write_spec])
    events = _run_agent(agent, "派子代理去写个文件")
    assert called == []          # 子代理的写工具被同一策略拒绝，没执行
    done = next(e for e in events if e.type == EventType.DONE)
    assert done.data["final_text"] == "已确认无法写入。"
