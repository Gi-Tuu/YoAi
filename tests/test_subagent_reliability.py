"""子代理可靠性：超时保留部分进度、零副作用失败重试一次、取消如实记账。"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yai_core import ModelResponse, ScriptedModel  # noqa: E402

import yoai.subagent as sub  # noqa: E402


class Host:
    def __init__(self):
        self.model = ScriptedModel([ModelResponse(content="占位")])
        self._all_tool_specs = []
        self._policy = None
        self._channel = None
        self._router = None
        self.records = []

    def record_subagent_run(self, data):
        self.records.append(dict(data))


def test_run_subagent_task_fills_progress_dict():
    progress = {}

    async def main():
        return await sub.run_subagent_task(
            ScriptedModel([ModelResponse(content="子任务结果")]), [], "做点事", progress=progress)

    result = asyncio.run(main())
    assert result["status"] == "ok"
    assert progress["status"] == "ok" and progress["final_text"] == "子任务结果"


def test_timeout_keeps_partial_tools_and_text(monkeypatch):
    monkeypatch.setenv("YOAI_SUBAGENT_TIMEOUT", "0.05")

    async def fake(model, specs, task, *, policy=None, channel=None, router=None,
                   context_max_chars=None, full_schema_budget=None, context_max_tokens=None,
                   progress=None):
        if progress is not None:
            progress["tool_calls"] = ["file_read", "file_write"]
            progress["final_text"] = "已经写完一半"
            progress["status"] = "running"
        await asyncio.sleep(10)

    monkeypatch.setattr(sub, "run_subagent_task", fake)
    host = Host()
    spec = sub.build_spawn_agent_spec(lambda: host)
    out = asyncio.run(spec.handler(task="写一份长文档"))
    assert "子代理超时" in out
    assert "已调用工具：file_read、file_write" in out
    assert "已经写完一半" in out and "重试前请先核对" in out
    rec = host.records[-1]
    assert rec["status"] == "timeout" and rec["tool_calls"] == ["file_read", "file_write"]
    assert "已经写完一半" in rec["final_preview"]


def test_zero_tool_call_failure_retries_once(monkeypatch):
    calls = {"n": 0}

    async def fake(model, specs, task, *, policy=None, channel=None, router=None,
                   context_max_chars=None, full_schema_budget=None, context_max_tokens=None,
                   progress=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"status": "error", "final_text": "", "tool_calls": [], "errors": ["HTTP 502"]}
        return {"status": "ok", "final_text": "第二次成功", "tool_calls": [], "errors": []}

    monkeypatch.setattr(sub, "run_subagent_task", fake)
    host = Host()
    spec = sub.build_spawn_agent_spec(lambda: host)
    out = asyncio.run(spec.handler(task="查一下天气"))
    assert calls["n"] == 2
    assert "子代理已完成" in out and "第二次成功" in out
    assert host.records[-1]["status"] == "ok"


def test_failure_after_tool_call_is_not_retried(monkeypatch):
    calls = {"n": 0}

    async def fake(model, specs, task, *, policy=None, channel=None, router=None,
                   context_max_chars=None, full_schema_budget=None, context_max_tokens=None,
                   progress=None):
        calls["n"] += 1
        return {"status": "error", "final_text": "写了一半", "tool_calls": ["file_write"],
                "errors": ["boom"]}

    monkeypatch.setattr(sub, "run_subagent_task", fake)
    host = Host()
    spec = sub.build_spawn_agent_spec(lambda: host)
    out = asyncio.run(spec.handler(task="改文件"))
    assert calls["n"] == 1                      # 已经调过工具：不重试，避免重复副作用
    assert "未正常完成" in out and "写了一半" in out


def test_retry_can_be_disabled_by_env(monkeypatch):
    monkeypatch.setenv("YOAI_SUBAGENT_RETRY", "0")
    calls = {"n": 0}

    async def fake(model, specs, task, **kwargs):
        calls["n"] += 1
        return {"status": "error", "final_text": "", "tool_calls": [], "errors": ["HTTP 502"]}

    monkeypatch.setattr(sub, "run_subagent_task", fake)
    host = Host()
    spec = sub.build_spawn_agent_spec(lambda: host)
    asyncio.run(spec.handler(task="x"))
    assert calls["n"] == 1


def test_cancellation_is_recorded_and_propagated(monkeypatch):
    async def fake(model, specs, task, *, policy=None, channel=None, router=None,
                   context_max_chars=None, full_schema_budget=None, context_max_tokens=None,
                   progress=None):
        if progress is not None:
            progress["tool_calls"] = ["file_read"]
            progress["final_text"] = "读了一部分"
        await asyncio.sleep(10)

    monkeypatch.setattr(sub, "run_subagent_task", fake)
    host = Host()
    spec = sub.build_spawn_agent_spec(lambda: host)

    async def main():
        task = asyncio.create_task(spec.handler(task="慢慢做"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    rec = host.records[-1]
    assert rec["status"] == "cancelled" and rec["tool_calls"] == ["file_read"]