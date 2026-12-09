"""目标状态更新 / 已有目标步骤更新工具（2026-12-09 真实采样暴露的能力缺口）。

真实问题：采样时模型被问「把目标状态改成进行中」「把这个目标拆成几个步骤」，
它如实回答做不到——因为工具表里只有 create_goal / complete_goal / list_goals：
- 状态只有 "done" 可达，pending/active/cancelled 改不了；
- 没有"更新已有目标的步骤"，模型只能**另建一个同名目标**，列表里留下重复。

这两处都不是 bug（模型说得对），是能力缺口。本文件守住补齐后的行为：
工具要被内省出来（模型得看得见）、状态别名要认中文、错误路径要给出可操作提示、
智能档要自动放行（目标元数据不是破坏性操作）。
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yai_core import ModelResponse, ScriptedModel, ToolCallRequest  # noqa: E402

from yoai.agent import YoAiAgent  # noqa: E402
from yoai.goals import GoalManager  # noqa: E402


# --- 可发现性：模型得看得见这些工具 ---
def test_goal_tools_are_discoverable(tmp_path):
    """工具没被内省出来，模型就永远只会说"做不到"。"""
    agent = YoAiAgent(data_dir=tmp_path)
    tools = set(agent.list_tools())
    assert "set_goal_status" in tools
    assert "update_goal_steps" in tools
    assert "create_goal" in tools and "list_goals" in tools


# --- 状态更新 ---
def test_set_goal_status_updates_status(tmp_path):
    agent = YoAiAgent(data_dir=tmp_path)
    gid = agent.capabilities.create_goal("两周内把 RSI 看板跑通")
    assert agent.capabilities.set_goal_status(gid, "active").endswith("active。")
    goal = agent.goals.get_goal(gid)
    assert goal["status"] == "active"


def test_set_goal_status_accepts_chinese_and_aliases(tmp_path):
    """模型说的是中文或 in_progress 这类变体——判非法等于让它以为没这能力。"""
    agent = YoAiAgent(data_dir=tmp_path)
    for asked, expected in (("进行中", "active"), ("in_progress", "active"),
                            ("已完成", "done"), ("完成", "done"),
                            ("已取消", "cancelled"), ("pending", "pending"),
                            ("ACTIVE", "active")):
        gid = agent.capabilities.create_goal(f"目标-{asked}")
        agent.capabilities.set_goal_status(gid, asked)
        assert agent.goals.get_goal(gid)["status"] == expected, asked


def test_set_goal_status_unknown_goal_is_actionable(tmp_path):
    agent = YoAiAgent(data_dir=tmp_path)
    msg = agent.capabilities.set_goal_status("nope", "active")
    assert "找不到目标" in msg and "list_goals" in msg, msg


def test_set_goal_status_invalid_status_is_actionable(tmp_path):
    agent = YoAiAgent(data_dir=tmp_path)
    gid = agent.capabilities.create_goal("目标")
    msg = agent.capabilities.set_goal_status(gid, "大概进行中吧")
    assert "状态只能是" in msg, msg
    assert agent.goals.get_goal(gid)["status"] == "pending", "非法状态不应改动目标"


# --- 已有目标的步骤更新 ---
def test_update_goal_steps_replaces_by_default(tmp_path):
    agent = YoAiAgent(data_dir=tmp_path)
    gid = agent.capabilities.create_goal("读完一本书", ["选书"])
    agent.capabilities.update_goal_steps(gid, ["第一步", "第二步"])
    assert agent.goals.get_goal(gid)["steps"] == ["第一步", "第二步"]


def test_update_goal_steps_append_mode(tmp_path):
    agent = YoAiAgent(data_dir=tmp_path)
    gid = agent.capabilities.create_goal("读完一本书", ["选书"])
    agent.capabilities.update_goal_steps(gid, ["定节奏"], mode="append")
    assert agent.goals.get_goal(gid)["steps"] == ["选书", "定节奏"]


def test_update_goal_steps_does_not_create_duplicate_goal(tmp_path):
    """回归本条要解决的现象：改步骤时另建目标 → 列表里留下同名重复。"""
    agent = YoAiAgent(data_dir=tmp_path)
    gid = agent.capabilities.create_goal("两周内把 RSI 看板跑通")
    agent.capabilities.update_goal_steps(gid, ["第一步", "第二步"])
    goals = agent.goals.list_goals()
    assert len(goals) == 1, [g["title"] for g in goals]
    assert goals[0]["id"] == gid


def test_update_goal_steps_unknown_goal_is_actionable(tmp_path):
    agent = YoAiAgent(data_dir=tmp_path)
    msg = agent.capabilities.update_goal_steps("nope", ["第一步"])
    assert "找不到目标" in msg and "list_goals" in msg, msg


def test_update_goal_steps_invalid_mode_is_actionable(tmp_path):
    agent = YoAiAgent(data_dir=tmp_path)
    gid = agent.capabilities.create_goal("目标")
    msg = agent.capabilities.update_goal_steps(gid, ["x"], mode="bogus")
    assert "mode 只能是" in msg, msg


def test_update_goal_steps_refreshes_updated_at(tmp_path):
    """改步骤说明目标有新进展——"停滞 N 天未更新"的计时要随之重置。"""
    goals = GoalManager(tmp_path / "goals.json")
    gid = goals.create_goal("目标")
    before = goals.get_goal(gid)["updated_at"]
    time.sleep(0.01)
    assert goals.update_steps(gid, ["第一步"]) is True
    assert goals.get_goal(gid)["updated_at"] > before


def test_update_steps_unknown_goal_returns_false(tmp_path):
    goals = GoalManager(tmp_path / "goals.json")
    assert goals.update_steps("nope", ["x"]) is False


# --- 权限：目标元数据不是破坏性操作 → 智能档自动放行 ---
def test_goal_tools_auto_approved_in_smart_mode():
    from yai_core.policy import AllowlistPolicy
    from yai_core.spi.policy import PermissionDecision as PD

    from yoai.bootstrap import apply_permission_level

    policy = AllowlistPolicy()
    apply_permission_level(policy, "smart")
    assert asyncio.run(policy.check("set_goal_status", {})) == PD.ALLOW
    assert asyncio.run(policy.check("update_goal_steps", {})) == PD.ALLOW
    # 删除类仍然要弹窗——别把新工具顺手加进删除白名单
    assert asyncio.run(policy.check("forget_fact", {})) == PD.ASK


# --- 端到端：模型真的能通过工具链改状态 / 改步骤 ---
def test_model_can_change_goal_status_through_tool_chain(tmp_path):
    """脚本模型调 set_goal_status → 目标状态真的变了。"""
    # 先用同一个 goals.json 建目标，好让脚本模型知道 id
    goals = GoalManager(tmp_path / "goals.json")
    gid = goals.create_goal("读一本书")
    model = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c1", name="set_goal_status",
            arguments={"goal_id": gid, "status": "进行中"})]),
        ModelResponse(content="已改为进行中。"),
    ])
    agent = YoAiAgent(model=model, data_dir=tmp_path)

    async def run():
        async for _ in agent.astream("把目标状态改成进行中"):
            pass

    asyncio.run(run())
    assert agent.goals.get_goal(gid)["status"] == "active"


def test_model_can_update_steps_through_tool_chain(tmp_path):
    """脚本模型调 update_goal_steps → 步骤真的变了，且没有多出目标。"""
    goals = GoalManager(tmp_path / "goals.json")
    gid = goals.create_goal("读一本书")
    model = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="c1", name="update_goal_steps",
            arguments={"goal_id": gid, "steps": ["第一步", "第二步"]})]),
        ModelResponse(content="步骤已更新。"),
    ])
    agent = YoAiAgent(model=model, data_dir=tmp_path)

    async def run():
        async for _ in agent.astream("把这个目标拆成几个步骤"):
            pass

    asyncio.run(run())
    listed = agent.goals.list_goals()
    assert len(listed) == 1, [g["title"] for g in listed]
    assert listed[0]["steps"] == ["第一步", "第二步"]
