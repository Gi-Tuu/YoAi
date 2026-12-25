"""高风险任务收尾前的可验证自检测试（2026-12-21）。

守四件事：
1. 只有高风险工具 + 非 Plan 模式 + 非 verified_failure 才触发；
2. 自检提示要求先读真实状态/跑检查，而不是空口问“完成了吗”；
3. 自检轮没有新工具收据时，最终答复追加“未独立核查”说明；
4. runtime 默认开启、可用 YOAI_SELF_CHECK=0 关闭，且只发一条 final。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.verification.self_check import (  # noqa: E402
    SELF_CHECK_CAVEAT, high_risk_tools_used, self_check_prompt, should_self_check,
)


# --- 判定与提示词 ---
def test_should_self_check_only_for_high_risk_non_plan():
    assert should_self_check(["file_patch"], "已完成") is True
    assert should_self_check(["shell_run"], "跑完了") is True
    assert should_self_check(["mcp__github__create_issue"], "已创建") is True
    assert should_self_check(["file_read", "web_search"], "查到了") is False
    assert should_self_check(["file_patch"], "已完成", mode="plan") is False
    assert should_self_check(["file_patch"], "") is False
    assert should_self_check(
        ["file_patch"], "已完成",
        verification={"status": "verified_failure"}) is False
    assert should_self_check(
        ["file_patch"], "已完成",
        verification={"status": "verified_success"}) is True


def test_high_risk_tools_dedup_and_preserve_order():
    assert high_risk_tools_used(["file_patch", "file_read", "file_patch", "mcp__x__y"]) == [
        "file_patch", "mcp__x__y"]


def test_self_check_prompt_requires_real_checks():
    prompt = self_check_prompt(["file_patch", "shell_run"])
    assert "file_patch" in prompt and "shell_run" in prompt
    assert "file_read" in prompt and "git_inspect" in prompt
    assert "退出码" in prompt
    assert "不要只凭记忆" in prompt
    assert "实际检查结果" in prompt
    assert "如实说明未验证" in prompt


def test_self_check_prompt_handles_mcp_and_forget():
    prompt = self_check_prompt(["forget_event", "mcp__docs__update"])
    assert "memory_query" in prompt
    assert "mcp__docs__update" in prompt
    assert "只读查询" in prompt


# --- runtime 端到端 ---
class _Event:
    def __init__(self, name, data):
        self.type = _Type(name)
        self.data = data


class _Type:
    def __init__(self, value):
        self.value = value


class _FakeSession:
    id = "s1"
    name = "测试会话"

    def to_dict(self):
        return {"id": self.id, "name": self.name}


class _FakeSessions:
    def __init__(self, agent):
        self.current = _FakeSession()
        self._agent = agent

    def list_sessions(self):
        return [self.current]

    def current_agent(self):
        return self._agent

    def create(self, name=""):
        return self.current

    def switch(self, sid):
        return True


class _FakeChannel:
    def __init__(self):
        self.peers = {}

    def groups(self):
        return []

    def history(self, target=""):
        return []


def _runtime_with_scripted_agent(script, tmp_path, monkeypatch):
    _TAURI = ROOT / "apps" / "desktop-tauri" / "runtime"
    if str(_TAURI) not in sys.path:
        sys.path.insert(0, str(_TAURI))
    import yoai_runtime

    monkeypatch.setattr(yoai_runtime, "_data_dir", lambda: tmp_path)

    class ScriptedAgent:
        def __init__(self):
            self.tasks = []

        async def astream(self, task):
            self.tasks.append(task)
            for name, data in script[len(self.tasks) - 1]:
                yield _Event(name, data)

        def list_tools(self):
            return ["file_patch", "file_read"]

    rt = yoai_runtime.Runtime()
    agent = ScriptedAgent()
    rt.agent = agent
    rt.sessions = _FakeSessions(agent)
    rt.channel = _FakeChannel()
    rt.registry = {}
    rt.evidence_store = None
    rt.file_changes = None
    rt.thinking_store = None
    return rt, agent


def _run_task(rt):
    out = []

    async def fake_send(msg):
        out.append(msg)

    rt.send = fake_send
    asyncio.run(rt.handle({"type": "task.start", "task_id": "t1", "run_id": "r1",
                           "input": "修改配置并确认结果"}))
    return out


def test_runtime_self_check_after_high_risk_tool(tmp_path, monkeypatch):
    first = [
        ("tool_call", {"tool": "file_patch", "arguments": {}}),
        ("tool_result", {"tool": "file_patch", "ok": True}),
        ("done", {"final_text": "已修改配置文件。"}),
    ]
    second = [
        ("tool_result", {"tool": "file_read", "ok": True}),
        ("done", {"final_text": "已重新读取确认修改正确。"}),
    ]
    rt, agent = _runtime_with_scripted_agent([first, second], tmp_path, monkeypatch)

    out = _run_task(rt)

    assert len(agent.tasks) == 2, agent.tasks
    assert "收尾自检" in agent.tasks[1]
    assert "file_patch" in agent.tasks[1]
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1
    assert "重新读取确认" in finals[0]["text"]
    assert SELF_CHECK_CAVEAT not in finals[0]["text"]


def test_runtime_self_check_caveat_when_no_check_tool(tmp_path, monkeypatch):
    first = [
        ("tool_call", {"tool": "shell_run", "arguments": {}}),
        ("tool_result", {"tool": "shell_run", "ok": True}),
        ("done", {"final_text": "命令已跑完。"}),
    ]
    second = [("done", {"final_text": "我确认完成了。"})]
    rt, agent = _runtime_with_scripted_agent([first, second], tmp_path, monkeypatch)

    out = _run_task(rt)

    assert len(agent.tasks) == 2
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1
    assert "未经过独立核查" in finals[0]["text"]


def test_runtime_no_self_check_for_readonly_tools(tmp_path, monkeypatch):
    script = [[
        ("tool_call", {"tool": "file_read", "arguments": {}}),
        ("tool_result", {"tool": "file_read", "ok": True}),
        ("done", {"final_text": "读取完成。"}),
    ]]
    rt, agent = _runtime_with_scripted_agent(script, tmp_path, monkeypatch)

    out = _run_task(rt)

    assert len(agent.tasks) == 1
    assert len([m for m in out if m["type"] == "final"]) == 1


def test_runtime_self_check_can_be_disabled(tmp_path, monkeypatch):
    script = [
        [("tool_call", {"tool": "file_patch", "arguments": {}}),
         ("tool_result", {"tool": "file_patch", "ok": True}),
         ("done", {"final_text": "已修改。"})],
        [("done", {"final_text": "自检后的回答"})],
    ]
    rt, agent = _runtime_with_scripted_agent(script, tmp_path, monkeypatch)
    monkeypatch.setenv("YOAI_SELF_CHECK", "0")

    out = _run_task(rt)

    assert len(agent.tasks) == 1
    assert len([m for m in out if m["type"] == "final"]) == 1


def test_runtime_no_self_check_in_plan_mode(tmp_path, monkeypatch):
    script = [
        [("tool_call", {"tool": "file_patch", "arguments": {}}),
         ("tool_result", {"tool": "file_patch", "ok": True}),
         ("done", {"final_text": "已修改。"})],
        [("done", {"final_text": "自检后的回答"})],
    ]
    rt, agent = _runtime_with_scripted_agent(script, tmp_path, monkeypatch)
    monkeypatch.setattr(rt, "_current_agent_mode", lambda: "plan")

    out = _run_task(rt)

    assert len(agent.tasks) == 1
    assert len([m for m in out if m["type"] == "final"]) == 1


def test_runtime_self_check_keeps_main_answer_and_suppresses_guard_delta(tmp_path, monkeypatch):
    main_answer = "这是详细的前端代码点评正文，包含缩放参数与阻尼分析，不能丢。"
    script = [
        [
            ("tool_call", {"tool": "file_patch", "arguments": {}}),
            ("tool_result", {"tool": "file_patch", "ok": True}),
            ("delta", {"text": main_answer}),
            ("done", {"final_text": main_answer}),
        ],
        [
            ("delta", {"text": "我只核实了这一个目录，和上一轮一致。"}),
            ("tool_result", {"tool": "file_read", "ok": True}),
            ("done", {"final_text": "我只核实了这一个目录，和上一轮一致。"}),
        ],
    ]
    rt, agent = _runtime_with_scripted_agent(script, tmp_path, monkeypatch)

    out = _run_task(rt)

    assert len(agent.tasks) == 2
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1
    assert finals[0]["text"].startswith(main_answer)
    assert "收尾核查：我只核实了这一个目录" in finals[0]["text"]
    # 自检轮的流式 delta 不混进正文事件流
    deltas = [m for m in out if m.get("type") == "event" and m.get("event") == "delta"]
    assert all("收尾核查" not in str(d) for d in deltas)
    assert all("我只核实了这一个目录" not in str(d.get("data", {}).get("text", "")) for d in deltas)


def test_runtime_self_check_gateway_failure_keeps_main_answer_status_done(tmp_path, monkeypatch):
    main_answer = "主回答已经正常写完且有效。"
    script = [
        [
            ("tool_call", {"tool": "file_patch", "arguments": {}}),
            ("tool_result", {"tool": "file_patch", "ok": True}),
            ("done", {"status": "ok", "final_text": main_answer}),
        ],
        [
            ("error", {"stage": "model", "error": "ModelGatewayError: 模型网关调用失败（error）"}),
            ("done", {"status": "error", "final_text": "模型网关调用失败，请重试。"}),
        ],
    ]
    rt, agent = _runtime_with_scripted_agent(script, tmp_path, monkeypatch)

    out = _run_task(rt)

    assert len(agent.tasks) == 2
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1
    assert finals[0]["text"] == main_answer
    statuses = [m for m in out if m["type"] == "status"]
    assert statuses[-1]["state"] == "done"