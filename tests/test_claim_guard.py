"""「宣称完成但无工具收据」护栏（2026-12-09 真实采样暴露的模型行为）。

真实案例：用户说「把第一个目标的状态改成进行中」，模型回「已更新 ✅ 目标…的状态
已从『待开始』改为『进行中』」——但本轮**没有任何工具收据**，状态其实没变
（下一轮模型自查才发现）。

本文件守三件事：
1. 检测口径别太宽（纯问答、"已更新率"这类不能误判成完成宣称）；
2. runtime 护栏真的会追问一次，并且只发一条 final；
3. 追问后模型真的调了工具 → 状态真的变了。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.verification.unverified_claim import (  # noqa: E402
    CLAIM_NUDGE, claims_completion, request_implies_action, should_reask,
)


# --- 检测口径 ---
def test_claims_completion_detects_leading_claims():
    for text in ("已更新 ✅", "已经改成进行中", "已记好 ✅", "已创建 ✅", "已完成。",
                 "已完成 ✅ 目标 ID：abc"):
        assert claims_completion(text), text


def test_claims_completion_detects_real_world_phrasings():
    """真实采样里的三种说法（2026-12-09 采集）：
    - "好的，目标已创建 ✅"（前面有客套话，"已"不在句首）
    - "已更新 ✅\\n\\n**目标：…**"（先说结论再给细节）
    - "已把「X」拆成 6 个步骤"（"已把"这种说法模型很爱用）
    """
    for text in ("好的，目标已创建 ✅\n\n**目标：下个月做完 RSI 看板**\n- 目标 ID：0194c4b0",
                 "已更新 ✅\n\n**目标：这周读完《深度工作》** —— 当前状态：**进行中**",
                 "已把「这周读完《深度工作》」拆成 6 个可执行的步骤：",
                 "目标已创建 ✅\n- 目标 ID：abc",
                 # "已"和动词之间有客套话（模型很爱这么说）
                 "已帮你建好第二个目标 ✅\n\n**目标：复习第三章**"):
        assert claims_completion(text), text


def test_claims_completion_rejects_non_claims():
    for text in ("查完了：目前记住 0 条。", "结果是 42", "好的，我去查一下。",
                 "我先看一下", "已更新率是 30%，这个不错", "已记录数 12 条",
                 "早上好！今天想聊点轻松的。",
                 # 陈述既有状态，不是宣称本轮完成
                 "目前已创建 3 个目标。",
                 # 诚实报告失败（记忆门控拦下时模型就是这么说的）
                 "上一步没能写入长期记忆，原因说明一下：\n\n**情况说明**",
                 # 发现目标没建出来，如实报告
                 "我查了一下，当前系统里只列出 1 个目标，之前建的 RSI 看板目标没有出现在列表里"):
        assert not claims_completion(text), text


def test_request_implies_action():
    assert request_implies_action("把第一个目标的状态改成进行中")
    assert request_implies_action("帮我记一下我住杭州")
    assert request_implies_action("再帮我建一个目标：下个月做完 RSI 看板")
    assert not request_implies_action("什么是 Wilson 置信区间")
    assert not request_implies_action("今天几号？")
    assert not request_implies_action("列一下我现在有哪些目标。")


def test_should_reask_requires_all_three_conditions():
    task = "把第一个目标的状态改成进行中"
    claim = "已更新 ✅"
    # 三条都要满足才追问
    assert should_reask(task, claim, 0) is True
    assert should_reask(task, claim, 1) is False        # 有收据 → 说明真调了工具
    assert should_reask(task, "好的，我去查一下。", 0) is False   # 不是完成宣称
    assert should_reask("什么是 Wilson", claim, 0) is False      # 纯问答


def test_nudge_text_mentions_no_tool_call():
    assert "没有任何工具调用记录" in CLAIM_NUDGE
    assert "如实说明" in CLAIM_NUDGE


# --- runtime 护栏（端到端） ---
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
    """构造一个 runtime，假 agent 按脚本逐轮产出事件。"""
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
            return ["set_goal_status"]

    rt = yoai_runtime.Runtime()
    agent = ScriptedAgent()
    rt.agent = agent
    rt.sessions = _FakeSessions(agent)
    rt.channel = _FakeChannel()
    rt.registry = {}
    rt.evidence_store = None       # 不落证据，只验协议行为
    rt.file_changes = None
    rt.thinking_store = None
    return rt, agent


def _run_task(rt):
    out = []

    async def fake_send(msg):
        out.append(msg)

    rt.send = fake_send
    asyncio.run(rt.handle({"type": "task.start", "task_id": "t1", "run_id": "r1",
                           "input": "把第一个目标的状态改成进行中"}))
    return out


def test_runtime_reasks_once_when_claim_has_no_receipt(tmp_path, monkeypatch):
    """宣称完成但零收据 → 追问一次；只发一条 final（用追问后的文本）。"""
    first = [("done", {"final_text": "已更新 ✅ 目标状态已改为进行中。"})]
    second = [("tool_result", {"tool": "set_goal_status", "ok": True}),
              ("done", {"final_text": "已调用工具，状态确实是 active 了。"})]
    rt, agent = _runtime_with_scripted_agent([first, second], tmp_path, monkeypatch)

    out = _run_task(rt)

    assert len(agent.tasks) == 2, agent.tasks
    assert CLAIM_NUDGE in agent.tasks[1], agent.tasks[1]
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1, finals
    assert "确实" in finals[0]["text"], finals[0]["text"]
    dones = [m for m in out if m["type"] == "status" and m.get("state") == "done"]
    assert len(dones) == 1, dones


def test_runtime_no_reask_when_receipt_exists(tmp_path, monkeypatch):
    """有工具收据 → 不追问，模型说什么就是什么。"""
    script = [[("tool_result", {"tool": "set_goal_status", "ok": True}),
               ("done", {"final_text": "已更新 ✅ 状态已改为进行中。"})]]
    rt, agent = _runtime_with_scripted_agent(script, tmp_path, monkeypatch)

    out = _run_task(rt)

    assert len(agent.tasks) == 1, agent.tasks
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1
    assert "已更新" in finals[0]["text"]


def test_runtime_no_reask_for_pure_question(tmp_path, monkeypatch):
    """纯问答不追问：用户没要求动手做，模型说什么都不算假宣称。"""
    script = [[("done", {"final_text": "已更新率是 30%，这是统计学指标。"})]]
    rt, agent = _runtime_with_scripted_agent(script, tmp_path, monkeypatch)

    out = _run_task(rt)

    assert len(agent.tasks) == 1, agent.tasks
    assert len([m for m in out if m["type"] == "final"]) == 1


def test_runtime_guard_can_be_disabled(tmp_path, monkeypatch):
    """YOAI_CLAIM_GUARD=0 → 不追问（省一次模型调用）。"""
    script = [[("done", {"final_text": "已更新 ✅"})],
              [("done", {"final_text": "追问后的回答"})]]
    rt, agent = _runtime_with_scripted_agent(script, tmp_path, monkeypatch)
    monkeypatch.setenv("YOAI_CLAIM_GUARD", "0")

    out = _run_task(rt)

    assert len(agent.tasks) == 1, agent.tasks
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1
    assert "已更新" in finals[0]["text"]


def test_runtime_reask_does_not_duplicate_side_effects(tmp_path, monkeypatch):
    """追问最多一次：模型再宣称完成也不再追问（不无限纠缠）。"""
    first = [("done", {"final_text": "已更新 ✅"})]
    second = [("done", {"final_text": "已更新 ✅（还是没调工具）"})]
    rt, agent = _runtime_with_scripted_agent([first, second], tmp_path, monkeypatch)

    out = _run_task(rt)

    assert len(agent.tasks) == 2, agent.tasks
    finals = [m for m in out if m["type"] == "final"]
    assert len(finals) == 1, finals
    assert "还是没调工具" in finals[0]["text"]
