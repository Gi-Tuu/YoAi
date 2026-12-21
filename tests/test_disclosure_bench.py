"""渐进披露对比评测脚本的离线单测（不调真模型）。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "src"))

from yai_core.types import ModelResponse, ToolCallRequest  # noqa: E402

import disclosure_bench as db  # noqa: E402


class _FakeProvider:
    """模拟：看到目标工具就直接选；看不到就 find_tools → load_tools → 选目标。"""

    def __init__(self, tasks=None) -> None:
        self.last_error = None
        self.requests = 0
        self.tasks = list(tasks) if tasks is not None else list(db.TASKS)

    async def achat(self, messages, tools=None, *, tier="standard"):
        self.requests += 1
        names = {s["function"]["name"] for s in (tools or [])}
        prompt = next(m["content"] for m in messages if m.get("role") == "user")
        expected = next(t["expected"] for t in self.tasks if t["prompt"] == prompt)
        if expected in names:
            return ModelResponse(content="", tool_calls=[
                ToolCallRequest(id="1", name=expected, arguments={})])
        tool_names = [m.get("name") for m in messages if m.get("role") == "tool"]
        if "find_tools" in names and "find_tools" not in tool_names:
            return ModelResponse(content="", tool_calls=[
                ToolCallRequest(id="2", name="find_tools", arguments={"query": expected})])
        if "load_tools" in names and "load_tools" not in tool_names:
            return ModelResponse(content="", tool_calls=[
                ToolCallRequest(id="3", name="load_tools", arguments={"names": [expected]})])
        return ModelResponse(content="放弃", tool_calls=[])


def _agent(tmp_path):
    return db._make_agent(tmp_path / "data")


def test_full_vs_disclosure_scores_and_schema_shrinks(tmp_path):
    tasks = [t for t in db.TASKS if t["id"] in {"web_search", "run_tests"}]
    result = asyncio.run(db.run_benchmark(_FakeProvider(), _agent(tmp_path), tasks))
    summary = result["summary"]
    assert summary["full"]["accuracy"] == 1.0
    assert summary["disclosure"]["accuracy"] == 1.0
    assert summary["disclosure"]["schema_count"] < summary["full"]["schema_count"]
    assert summary["schema_reduction"]["schema_chars_ratio"] < 0.8
    rows = {r["task"]: r for r in result["rows"]}
    assert rows["web_search"]["disclosure"]["rounds"] == 1
    # 任务关键词预装载后直接选目标，不再走 find_tools → load_tools 两轮。
    assert rows["run_tests"]["disclosure"]["rounds"] == 1
    assert rows["run_tests"]["disclosure"]["tool_calls"] == ["run_tests"]


def test_disclosure_find_tools_auto_loads_and_saves_a_round(tmp_path):
    task = [{"id": "fallback", "prompt": "帮我处理一下这个事", "expected": "shell_run"}]
    result = asyncio.run(db.run_benchmark(_FakeProvider(task), _agent(tmp_path), task))
    disc = result["rows"][0]["disclosure"]
    assert disc["ok"] is True
    assert disc["rounds"] == 2
    assert disc["tool_calls"] == ["find_tools", "shell_run"]


class _NoToolProvider:
    def __init__(self) -> None:
        self.last_error = None

    async def achat(self, messages, tools=None, *, tier="standard"):
        return ModelResponse(content="不会调用工具", tool_calls=[])


def test_no_tool_call_is_marked_failure(tmp_path):
    task = [t for t in db.TASKS if t["id"] == "web_search"]
    result = asyncio.run(db.run_benchmark(_NoToolProvider(), _agent(tmp_path), task))
    row = result["rows"][0]
    assert row["full"]["ok"] is False
    assert "no tool call" in row["full"]["error"]
    assert row["disclosure"]["ok"] is False