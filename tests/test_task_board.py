"""任务工作台测试：计划/步骤更新、持久化隔离、过期、自动注入与开关。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.task_board import TaskBoardStore, render_board  # noqa: E402


def test_store_plan_update_and_preserve_status(tmp_path):
    store = TaskBoardStore(tmp_path / "task_boards.json")
    board = store.set_plan("s1", "修复登录", ["复现问题", "定位原因", "修复并验证"],
                           notes="不要改数据库结构")
    assert board["goal"] == "修复登录"
    assert [s["status"] for s in board["steps"]] == ["pending"] * 3

    ok, message, updated = store.update_step("s1", 1, "done")
    assert ok and "已完成" in message
    ok, _, _ = store.update_step("s1", 2, "进行中", note="怀疑是 token 过期")
    assert ok

    # 重写步骤时同名步骤保留状态和备注
    board = store.set_plan("s1", "修复登录", ["复现问题", "定位原因", "修复并验证", "回归测试"])
    by_text = {s["text"]: s for s in board["steps"]}
    assert by_text["复现问题"]["status"] == "done"
    assert by_text["定位原因"]["status"] == "doing"
    assert by_text["定位原因"]["note"] == "怀疑是 token 过期"
    assert by_text["回归测试"]["status"] == "pending"

    text = render_board(board)
    assert "进度：1/4 完成" in text
    assert "[x] 1. 复现问题" in text
    assert "[~] 2. 定位原因（进行中）" in text
    assert "备注：不要改数据库结构" in text


def test_store_validation_and_clear(tmp_path):
    store = TaskBoardStore(tmp_path / "task_boards.json")
    ok, message, board = store.update_step("s1", 1, "done")
    assert not ok and "没有任务工作台" in message and board is None

    store.set_plan("s1", "任务", ["第一步"])
    ok, message, _ = store.update_step("s1", 0, "done")
    assert not ok and "超出范围" in message
    ok, message, _ = store.update_step("s1", 1, "乱填")
    assert not ok and "未知状态" in message

    assert store.set_plan("s1", "", [], "") == {}
    assert store.get("s1") is None
    assert store.clear("s1") is False


def test_store_session_isolation_persistence_and_expiry(tmp_path, monkeypatch):
    path = tmp_path / "task_boards.json"
    store = TaskBoardStore(path)
    store.set_plan("s1", "任务 A", ["步骤 1"])
    store.set_plan("s2", "任务 B", ["步骤 1"])

    reopened = TaskBoardStore(path)
    assert reopened.get("s1")["goal"] == "任务 A"
    assert reopened.get("s2")["goal"] == "任务 B"
    assert reopened.get("s3") is None

    import yoai.task_board as tb
    future = tb._now() + __import__("datetime").timedelta(hours=48)
    monkeypatch.setattr(tb, "_now", lambda: future)
    assert store.get("s1") is None


def test_context_block_hides_completed_board(tmp_path):
    store = TaskBoardStore(tmp_path / "task_boards.json")
    assert store.context_block("s1") == ""
    store.set_plan("s1", "任务", ["一", "二"])
    block = store.context_block("s1")
    assert "目标：任务" in block and "进度：0/2 完成" in block
    store.update_step("s1", 1, "done")
    store.update_step("s1", 2, "done")
    assert store.context_block("s1") == ""
    # 仍可显式查看
    assert store.get("s1")["goal"] == "任务"


def test_agent_registers_tools_and_injects_board(tmp_path, monkeypatch):
    pytest.importorskip("yai_core")
    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel

    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "agent",
                      change_context={"session_id": "s1"})
    names = set(agent.list_tools())
    assert {"task_plan_update", "get_task_plan"} <= names

    spec = next(s for s in agent._all_tool_specs if s.name == "task_plan_update")
    out = spec.handler(action="set", goal="发布前检查", steps=["跑测试", "同步副本"])
    assert "已保存任务工作台" in out

    captured: list[str] = []

    async def fake_core_astream(text: str):
        captured.append(text)
        if False:  # pragma: no cover
            yield None

    agent.core.astream = fake_core_astream  # type: ignore[method-assign]

    async def run():
        async for _ev in agent.astream("继续"):
            pass

    asyncio.run(run())
    assert captured and "目标：发布前检查" in captured[0]
    assert captured[0].endswith("【当前请求】\n继续")

    # 另一个会话不注入
    agent.change_context["session_id"] = "s2"
    captured.clear()
    asyncio.run(run())
    assert captured == ["继续"]

    # 步骤全完成后不再自动注入
    agent.change_context["session_id"] = "s1"
    agent.task_board.update_step("s1", 1, "done")
    agent.task_board.update_step("s1", 2, "done")
    captured.clear()
    asyncio.run(run())
    assert captured == ["继续"]

    # 开关关闭不注册工具
    monkeypatch.setenv("YOAI_TASK_BOARD", "0")
    off = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "off")
    assert "task_plan_update" not in set(off.list_tools())


def test_tool_update_step_cn_status_and_get(tmp_path):
    pytest.importorskip("yai_core")
    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel

    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "agent",
                      change_context={"session_id": "s1"})
    specs = {s.name: s for s in agent._all_tool_specs}
    specs["task_plan_update"].handler(action="set", goal="测试", steps=["查资料", "写结论"])
    out = specs["task_plan_update"].handler(action="update", step=1, status="阻塞", note="等权限")
    assert "已更新第 1 步为「阻塞」" in out
    assert "[!] 1. 查资料（阻塞）" in out
    got = specs["get_task_plan"].handler()
    assert "目标：测试" in got and "等权限" in got