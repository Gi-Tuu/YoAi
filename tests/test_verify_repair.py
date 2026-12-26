"""验收 verified_failure 后的自动返工护栏。

守三件事：
1. 只有 verified_failure 才触发，partial/unknown/success 不误触发；
2. 返工提示带失败原因与失败工具收据，让模型先核查再修复；
3. runtime 只追问一次、只发一条 final，可用 YOAI_VERIFY_REPAIR=0 关闭。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.verification.repair import repair_prompt, should_repair  # noqa: E402


# --- 判定与提示词 ---
def test_should_repair_only_for_verified_failure():
    assert should_repair({"status": "verified_failure"}) is True
    for status in ("verified_success", "partial", "unknown", "not_verifiable", ""):
        assert should_repair({"status": status}) is False, status
    assert should_repair(None) is False
    assert should_repair({}) is False
    assert should_repair("verified_failure") is False  # 非映射不崩


def test_repair_prompt_includes_reason_and_failed_receipts():
    verification = {
        "status": "verified_failure",
        "reason": "存在失败的工具收据：file_read 失败",
        "evidence": [
            {"kind": "receipt", "ok": True, "summary": "读取成功",
             "detail": {"tool": "file_list", "status": "succeeded"}},
            {"kind": "receipt", "ok": False, "summary": "文件不存在",
             "detail": {"tool": "file_read", "status": "failed"}},
            {"kind": "receipt", "summary": "目录读取异常",
             "detail": {"tool": "file_list", "status": "unknown"}},
        ],
    }
    prompt = repair_prompt(verification)
    assert "目标可能没有达成" in prompt
    assert "存在失败的工具收据" in prompt
    assert "file_read：文件不存在" in prompt
    assert "file_list：目录读取异常" in prompt
    assert "读取成功" not in prompt
    assert "如实说明" in prompt
    assert "不要谎称" in prompt


def test_repair_prompt_handles_missing_or_malformed_fields():
    prompt = repair_prompt(None)
    assert "目标可能没有达成" in prompt
    assert "无法完成" in prompt
    prompt = repair_prompt({"status": "verified_failure", "reason": "x" * 1000})
    assert len(prompt) < 1200
    assert "x" * 501 not in prompt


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
            return ["file_read"]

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
                           "input": "读取配置文件"}))
    return out


def _failure(run_id="r1"):
    return {"final_text": "文件读取失败了。", "verification": {
        "status": "verified_failure",
        "reason": "存在失败的工具收据：file_read 失败",
        "evidence": [{"kind": "receipt", "ok": False, "summary": "文件不存在",
                      "detail": {"tool": "file_read", "status": "failed"}}],
    }}


def test_runtime_repairs_once_after_verified_failure(tmp_path, monkeypatch):
    first = [("tool_result", {"tool": "file_read", "ok": False}),
             ("done", _failure())]
    second = [("tool_result", {"tool": "file_read", "ok": True}),
              ("done", {"final_text": "已找到配置文件并重新读取成功。"})]
    rt, agent = _runtime_with_scripted_agent([first, second], tmp_path, monkeypatch)

    out = _run_task(rt)

    assert len(agent.tasks) == 2, agent.tasks
    assert "目标可能没有达成" in agent.tasks[1]
    assert "file_read" in agent.tasks[1]
    assert "文件不存在" in agent.tasks[1]
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1, finals
    assert "读取成功" in finals[0]["text"], finals[0]["text"]
    dones = [m for m in out if m["type"] == "status" and m.get("state") == "done"]
    assert len(dones) == 1, dones


def test_runtime_no_repair_when_verified_success(tmp_path, monkeypatch):
    script = [[("tool_result", {"tool": "file_read", "ok": True}),
               ("done", {"final_text": "读到了。", "verification": {
                   "status": "verified_success", "reason": "全部工具收据成功"}})]]
    rt, agent = _runtime_with_scripted_agent(script, tmp_path, monkeypatch)

    out = _run_task(rt)

    assert len(agent.tasks) == 1, agent.tasks
    assert len([m for m in out if m["type"] == "final"]) == 1


def test_runtime_repair_only_once(tmp_path, monkeypatch):
    first = [("done", _failure())]
    second = [("done", _failure())]
    rt, agent = _runtime_with_scripted_agent([first, second], tmp_path, monkeypatch)

    out = _run_task(rt)

    assert len(agent.tasks) == 2, agent.tasks
    assert len([m for m in out if m["type"] == "final"]) == 1


def test_runtime_repair_can_be_disabled(tmp_path, monkeypatch):
    script = [[("done", _failure())],
              [("done", {"final_text": "返工后的回答"})]]
    rt, agent = _runtime_with_scripted_agent(script, tmp_path, monkeypatch)
    monkeypatch.setenv("YOAI_VERIFY_REPAIR", "0")

    out = _run_task(rt)

    assert len(agent.tasks) == 1, agent.tasks
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1
    assert "读取失败" in finals[0]["text"]


def test_runtime_no_repair_in_plan_mode(tmp_path, monkeypatch):
    script = [[("done", _failure())],
              [("done", {"final_text": "返工后的回答"})]]
    rt, agent = _runtime_with_scripted_agent(script, tmp_path, monkeypatch)
    monkeypatch.setattr(rt, "_current_agent_mode", lambda: "plan")

    out = _run_task(rt)

    assert len(agent.tasks) == 1, agent.tasks
    assert len([m for m in out if m["type"] == "final"]) == 1


def test_runtime_repair_failed_claim_keeps_main_answer(tmp_path, monkeypatch):
    first = [("tool_result", {"tool": "blender_run", "ok": True}),
             ("done", {"final_text": "搞定 ✅ 小猫已保存为 cat.blend 并渲染成功。", "verification": {
                 "status": "verified_failure",
                 "reason": "状态断言失败：目标值 cat.blend 未出现在真实个人事实中",
                 "evidence": [],
             }})]
    second = [("tool_result", {"tool": "remember_fact", "ok": False}),
              ("done", {"status": "ok", "final_text": "文件状态正常，但个人事实中仍不包含 cat.blend，remember_fact 被拒绝。"})]
    rt, agent = _runtime_with_scripted_agent([first, second], tmp_path, monkeypatch)
    out = _run_task(rt)
    assert len(agent.tasks) == 2
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1
    assert "搞定" in finals[0]["text"] and "cat.blend" in finals[0]["text"]
    assert "仍不包含" not in finals[0]["text"]
