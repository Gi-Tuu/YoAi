"""行动链与模型失败收口测试（2026-12-24）。

复盘真实样本：
- 12-22 TokenRouter 返回 503 model_maintenance，被包装成普通助手文本写进历史、run 记 done；
- 12-24 用户发 😭，模型回复长段安慰 + “我重试一下”，0 工具调用却以 done 收尾。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yai_core.types import ModelResponse  # noqa: E402
from yoai.agent import YoAiAgent  # noqa: E402
from yoai.models.fail_closed import (  # noqa: E402
    FailClosedModelProvider, ModelGatewayError,
)
from yoai.models.gateway_provider import GatewayModelProvider  # noqa: E402
from yoai.models.stall import (  # noqa: E402
    action_promise_prompt, honest_stall_text, is_stall_text,
)

SCREENSHOT_REPLY = (
    "别哭别哭 🫂 刚才那个是模型服务在维护，返回 503，写着 model_maintenance，"
    "并不是你的搜索功能出了问题。我重试一下。"
)


# --- 1. 长句行动承诺识别 ---
def test_stall_text_catches_contextual_retry_promise():
    assert is_stall_text(SCREENSHOT_REPLY) is True
    assert is_stall_text("刚才失败了，我马上再跑一次。") is True
    assert is_stall_text("稍等，我重新搜索一下") is True
    assert is_stall_text("抱歉久等了。\n我来检查一下。") is True


def test_stall_text_ignores_offers_instructions_and_completed():
    assert is_stall_text("如果还是 503，你可以稍后重试一下。") is False
    assert is_stall_text("需要我重试一下吗？") is False
    assert is_stall_text("请先重试一下网络连接。") is False
    assert is_stall_text("我已经检查过了，文件没有问题。") is False
    assert is_stall_text("我已经重试并拿到结果了。") is False


def test_stall_prompts_and_honest_fallback():
    assert "工具" in action_promise_prompt(SCREENSHOT_REPLY)
    fallback = honest_stall_text(SCREENSHOT_REPLY)
    assert "仍未实际发起工具调用" in fallback


def test_gateway_provider_stall_retry_catches_screenshot_promise():
    from yoai.adapters.base import AdapterResult

    class FakeAdapter:
        name = "fake"
        def __init__(self):
            self.n = 0
        def capabilities(self):
            return {"tool_calls"}
        def send(self, message, *, tools=None, messages=None):
            self.n += 1
            if self.n == 1:
                return AdapterResult(True, text=SCREENSHOT_REPLY)
            return AdapterResult(True, tool_calls=[{
                "id": "x", "name": "web_search", "arguments": {"query": "测试信息"},
            }])

    adapter = FakeAdapter()
    gw = GatewayModelProvider(adapter)
    resp = asyncio.run(gw.achat([{"role": "user", "content": "😭"}],
                               tools=[{"type": "function"}]))
    assert adapter.n == 2
    assert resp.tool_calls


# --- 2. 模型网关错误不再写进 assistant 历史、DONE 必须 status=error ---
class _ErrorTextProvider:
    """模拟现有 GatewayModelProvider 在 503 时的非抛错返回契约。"""

    def __init__(self) -> None:
        self.last_error = {
            "status": "http_503", "http_status": 503,
            "detail": '{"error":{"code":"model_maintenance","message":"This model is undergoing maintenance"}}',
        }

    async def achat(self, messages, tools=None, *, tier="standard"):
        return ModelResponse(
            content='[模型网关错误] {"status":"http_503","detail":"model_maintenance"}'
        )


def test_fail_closed_provider_raises_on_gateway_error_text():
    p = FailClosedModelProvider(_ErrorTextProvider())
    with pytest.raises(ModelGatewayError) as ei:
        asyncio.run(p.achat([{"role": "user", "content": "测试一下"}]))
    assert "维护" in str(ei.value)
    assert "model_maintenance" in ei.value.detail


def test_core_loop_does_not_persist_gateway_error_as_assistant(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_KNOWLEDGE", "0")
    agent = YoAiAgent(model=_ErrorTextProvider(), data_dir=tmp_path / "a",
                      temporal_memory=False, builtin_tools=False)

    async def collect():
        return [ev async for ev in agent.astream("测试一下信息功能")]

    events = asyncio.run(collect())
    done = [ev.data for ev in events if getattr(ev.type, "value", "") == "done"]
    errs = [ev.data for ev in events if getattr(ev.type, "value", "") == "error"]
    assert done and done[-1]["status"] == "error"
    assert errs, events
    hist = list(agent.core.memory.history())
    assert all("[模型网关错误]" not in str(getattr(m, "content", "")) for m in hist)


# --- 3. Runtime 行动护栏与失败状态收口 ---
class _Event:
    def __init__(self, name: str, data: dict[str, Any]):
        self.type = SimpleNamespace(value=name)
        self.data = data


class _FakeSession:
    id = "s1"
    name = "测试会话"
    mode = "chat"
    agent_mode = "normal"


class _FakeSessions:
    def __init__(self, agent):
        self.current = _FakeSession()
        self._agent = agent

    def list_sessions(self):
        return [self.current]

    def current_agent(self):
        return self._agent


def _runtime_with_script(script, tmp_path, monkeypatch, *, user_input="😭"):
    runtime_dir = ROOT / "apps" / "desktop-tauri" / "runtime"
    if str(runtime_dir) not in sys.path:
        sys.path.insert(0, str(runtime_dir))
    import yoai_runtime

    monkeypatch.setattr(yoai_runtime, "_data_dir", lambda: tmp_path)
    monkeypatch.setenv("YOAI_KNOWLEDGE", "0")

    class ScriptedAgent:
        def __init__(self):
            self.tasks = []
            self.change_context = {}

        async def astream(self, task):
            self.tasks.append(task)
            for name, data in script[min(len(self.tasks) - 1, len(script) - 1)]:
                yield _Event(name, data)

        def list_tools(self):
            return ["web_search", "file_read"]

    rt = yoai_runtime.Runtime()
    agent = ScriptedAgent()
    rt.agent = agent
    rt.sessions = _FakeSessions(agent)
    rt.registry = {}
    rt.evidence_store = None
    rt.file_changes = None
    rt.thinking_store = None
    out: list[dict[str, Any]] = []

    async def fake_send(msg):
        out.append(msg)

    rt.send = fake_send
    monkeypatch.setattr(rt, "_push_snapshot", lambda: asyncio.sleep(0))
    monkeypatch.setattr(rt, "_push_checkpoints", lambda: asyncio.sleep(0))
    monkeypatch.setattr(rt, "_capture_knowledge_after_run",
                       lambda *a, **k: asyncio.sleep(0))
    async def _run():
        await rt.handle({"type": "task.start", "task_id": "t1", "run_id": "r1",
                         "input": user_input})
        task = rt.tasks.get("r1")
        if task is not None:
            await task

    asyncio.run(_run())
    return rt, agent, out


def test_runtime_action_guard_turns_promise_into_real_tool_call(tmp_path, monkeypatch):
    first = [("done", {"final_text": SCREENSHOT_REPLY})]
    second = [
        ("tool_result", {"tool": "web_search", "ok": True, "status": "ok"}),
        ("done", {"final_text": "已经重新搜索并拿到真实结果。"}),
    ]
    rt, agent, out = _runtime_with_script([first, second], tmp_path, monkeypatch)
    assert len(agent.tasks) == 2
    assert "没有任何新的工具执行记录" in agent.tasks[1]
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1 and "真实结果" in finals[0]["text"]
    assert any(m.get("type") == "status" and m.get("state") == "done" for m in out)


def test_runtime_action_guard_never_leaves_bare_retry_promise(tmp_path, monkeypatch):
    first = [("done", {"final_text": SCREENSHOT_REPLY})]
    second = [("done", {"final_text": "我重试一下。"})]
    _, agent, out = _runtime_with_script([first, second], tmp_path, monkeypatch)
    assert len(agent.tasks) == 2
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1
    assert "仍未实际发起工具调用" in finals[0]["text"]


def test_runtime_action_guard_can_be_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_ACTION_GUARD", "0")
    first = [("done", {"final_text": SCREENSHOT_REPLY})]
    _, agent, out = _runtime_with_script([first], tmp_path, monkeypatch)
    assert len(agent.tasks) == 1
    assert len([m for m in out if m["type"] == "final"]) == 1


def test_runtime_plan_mode_does_not_trigger_action_guard(tmp_path, monkeypatch):
    runtime_dir = ROOT / "apps" / "desktop-tauri" / "runtime"
    if str(runtime_dir) not in sys.path:
        sys.path.insert(0, str(runtime_dir))
    import yoai_runtime
    monkeypatch.setattr(yoai_runtime, "_data_dir", lambda: tmp_path)
    monkeypatch.setenv("YOAI_KNOWLEDGE", "0")

    class ScriptedAgent:
        def __init__(self):
            self.tasks = []
            self.change_context = {}
        async def astream(self, task):
            self.tasks.append(task)
            yield _Event("done", {"final_text": "别急着改，我重试一下。"})

    rt = yoai_runtime.Runtime()
    agent = ScriptedAgent()
    rt.agent = agent
    rt.sessions = _FakeSessions(agent)
    rt.sessions.current.agent_mode = "plan"
    rt.registry = {}
    rt.evidence_store = None
    rt.file_changes = None
    rt.thinking_store = None
    out = []
    async def fake_send(msg):
        out.append(msg)
    rt.send = fake_send
    monkeypatch.setattr(rt, "_push_snapshot", lambda: asyncio.sleep(0))
    monkeypatch.setattr(rt, "_capture_knowledge_after_run", lambda *a, **k: asyncio.sleep(0))

    async def _run():
        await rt.handle({"type": "task.start", "task_id": "t1", "run_id": "r1", "input": "先给方案"})
        if "r1" in rt.tasks:
            await rt.tasks["r1"]
    asyncio.run(_run())
    assert len(agent.tasks) == 1


def test_runtime_marks_done_error_as_failed_without_final(tmp_path, monkeypatch):
    script = [[
        ("error", {"stage": "model", "error": "ModelGatewayError: 上游模型正在维护（model_maintenance）"}),
        ("done", {"final_text": "", "status": "error",
                  "error": "ModelGatewayError: 上游模型正在维护（model_maintenance）"}),
    ]]
    rt, agent, out = _runtime_with_script(script, tmp_path, monkeypatch)
    assert len(agent.tasks) == 1
    assert not [m for m in out if m["type"] == "final"]
    failed_status = [m for m in out if m["type"] == "status" and m.get("state") == "failed"]
    assert failed_status, out
    # 错误正文进 run 事件，前端能直接看到（不是空白气泡）
    assert any(m["type"] == "event" and m.get("event") == "error" for m in out)


def test_stall_detects_promise_with_object_but_ignores_questions():
    from yoai.models.stall import is_stall_text
    # 带具体宾语的短行动承诺（旧正则只认光秃结尾，漏检导致“说查一下就没下文”）
    assert is_stall_text("我先查一下您之前记录过的房东收款信息。")
    assert is_stall_text("我去打开那个配置文件看看。")
    # 追问用户、条件建议、已完成陈述绝不能误判为 stall
    assert not is_stall_text("请问你想设明天早上几点的闹钟？")
    assert not is_stall_text("告诉我具体订单号，我才能帮你退款。")
    assert not is_stall_text("如果你愿意，我可以帮你查一下天气。")
    assert not is_stall_text("已经帮你查到邮箱了。")
