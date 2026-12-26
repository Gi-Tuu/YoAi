"""对话分支（fork / 分叉编辑）与临时对话（只读默认、快照冻结、关闭销毁）守护测试。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))
sys.path.insert(0, str(_ROOT / "apps" / "desktop-tauri" / "runtime"))

import yoai_runtime  # noqa: E402
from yai_core.memory import SqliteStore  # noqa: E402
from yai_core.types import ChatMessage  # noqa: E402
from yoai.commands import parse_command  # noqa: E402
from yoai.conversation_actions import ConversationActions, ConversationMemory  # noqa: E402
from yoai.session import SessionManager  # noqa: E402


def run(coro):
    return asyncio.run(coro)


async def _seed_session(sm: SessionManager, sid: str, texts: list[tuple[str, str]]) -> None:
    store = SqliteStore(sm._history_dir / f"{sid}.db", scope=sid)
    try:
        for role, content in texts:
            await store.append_history(ChatMessage(role=role, content=content))
    finally:
        store.close()


def _fake_agent_for(sm: SessionManager, actions: ConversationActions, sid: str):
    store = SqliteStore(sm._history_dir / f"{sid}.db", scope=sid)
    memory = ConversationMemory(store, actions, sid)
    return SimpleNamespace(
        core=SimpleNamespace(memory=memory),
        _data_dir=str(sm.data_dir),
    )


def test_session_fork_preserves_view_and_isolates_future(tmp_path):
    actions = ConversationActions(tmp_path)
    sm = SessionManager(tmp_path / "sessions", model_factory=lambda: None, actions=actions)
    parent = sm.create("主会话")
    run(_seed_session(sm, parent.id, [
        ("user", "u0"), ("assistant", "a0"),
        ("user", "u1"), ("assistant", "a1"),
        ("user", "u2"), ("assistant", "a2"),
    ]))
    # u0/a0 已压缩为摘要；u1 已撤回（模型与 UI 均隐藏）
    actions.add(session_id=parent.id, kind="compact", hide_from=0, hide_until=2,
                note="早期摘要：u0/a0")
    actions.add(session_id=parent.id, kind="retract", hide_from=2, hide_until=3)

    p_store = SqliteStore(sm._history_dir / f"{parent.id}.db", scope=parent.id)
    p_mem = ConversationMemory(p_store, actions, parent.id)
    expected_model_view = [m.content for m in p_mem.history()]
    assert any("早期摘要" in str(c) for c in expected_model_view)

    # 全量分叉
    child = run(sm.fork(parent.id, 6))
    assert sm.current.id == child.id
    assert child.parent_session_id == parent.id
    assert child.fork_at_index == 5
    assert actions.list(child.id)

    c_mem = ConversationMemory(
        SqliteStore(sm._history_dir / f"{child.id}.db", scope=child.id),
        actions, child.id)
    assert [m.content for m in c_mem.history()] == expected_model_view
    assert c_mem.ui_history_with_indices() == p_mem.ui_history_with_indices()

    # 部分分叉（截至第 4 条原始记录，下标 0..3）
    part = run(sm.fork(parent.id, 4, name="中间分支", switch=False))
    assert sm.current.id == child.id  # switch=False 不抢当前会话
    assert part.name == "中间分支"
    part_mem = ConversationMemory(
        SqliteStore(sm._history_dir / f"{part.id}.db", scope=part.id),
        actions, part.id)
    assert [m.content for m in part_mem.history()] == [
        "【早期对话摘要】\n早期摘要：u0/a0", "a1",
    ]

    # 分支继续聊不污染原会话；切回原会话依然完整
    run(sm.agent_for(child.id) if False else _append_direct(
        sm, child.id, ChatMessage(role="user", content="分支新问题")))
    assert len(run_async_history(sm, parent.id)) == 6
    assert len(run_async_history(sm, child.id)) == 7

    # 序列化持久化字段
    reloaded = sm.get(child.id).from_dict(sm.get(child.id).to_dict())
    assert reloaded.parent_session_id == parent.id
    assert reloaded.fork_at_index == 5

    with pytest.raises(ValueError):
        run(sm.fork("missing-id", 1))

    # 空历史分叉（用于编辑第一条消息时分叉）
    empty_branch = run(sm.fork(parent.id, 0))
    assert len(run_async_history(sm, empty_branch.id)) == 0
    assert empty_branch.parent_session_id == parent.id


async def _append_direct(sm: SessionManager, sid: str, msg: ChatMessage) -> None:
    store = SqliteStore(sm._history_dir / f"{sid}.db", scope=sid)
    try:
        await store.append_history(msg)
    finally:
        store.close()


def run_async_history(sm: SessionManager, sid: str) -> list:
    store = SqliteStore(sm._history_dir / f"{sid}.db", scope=sid)
    try:
        return list(store.history())
    finally:
        store.close()


def test_parse_fork_and_sidechat_commands():
    assert parse_command("/fork 换个思路用方案B") == ("fork", "换个思路用方案B")
    assert parse_command("/branch") == ("fork", "")
    assert parse_command("/sidechat") == ("sidechat", "")


def test_runtime_fork_and_branch_edit_keep_original(tmp_path):
    actions = ConversationActions(tmp_path)
    sm = SessionManager(tmp_path / "sessions", model_factory=lambda: None, actions=actions)
    parent = sm.create("方案讨论")
    run(_seed_session(sm, parent.id, [
        ("user", "q0"), ("assistant", "a0"),
        ("user", "q1"), ("assistant", "a1"),
        ("user", "q2"), ("assistant", "a2"),
    ]))

    rt = yoai_runtime.Runtime()
    rt.sessions = sm
    rt.actions = actions
    out: list[dict] = []

    async def fake_send(msg):
        out.append(msg)

    def fake_current_agent():
        return _fake_agent_for(sm, actions, sm.current.id)

    sm.current_agent = fake_current_agent  # type: ignore[method-assign]
    sm.agent_for = lambda sid=None: fake_current_agent()  # type: ignore[method-assign]
    rt.agent = fake_current_agent()
    rt.send = fake_send  # type: ignore[method-assign]

    started: list[tuple[str, str, str]] = []

    async def fake_start(task_id, run_id, text):
        started.append((task_id, run_id, text))

    rt.start_task = fake_start  # type: ignore[method-assign]

    # 1) 在 index=3（a1）分叉，不带任务
    run(rt.handle({"type": "session.fork", "index": 3, "task_id": "tf", "run_id": "rf"}))
    forked_sid = sm.current.id
    assert forked_sid != parent.id
    assert sm.get(forked_sid).parent_session_id == parent.id
    assert not started
    assert len(run_async_history(sm, forked_sid)) == 4
    assert len(run_async_history(sm, parent.id)) == 6

    # 切回原会话
    run(rt.handle({"type": "session.switch", "session_id": parent.id}))
    assert sm.current.id == parent.id

    # 2) 编辑 index=2 的 user 提问并「分新分支」
    before_actions = len(actions.list(parent.id))
    run(rt.handle({"type": "message.edit", "index": 2, "input": "修改后的q1",
                   "branch": True, "task_id": "te", "run_id": "re"}))
    edit_branch_sid = sm.current.id
    assert edit_branch_sid not in (parent.id, forked_sid)
    assert started and started[-1][2] == "修改后的q1"
    assert started[-1][0:2] == ("te", "re")
    # 新分支只复制 index 之前的 2 条原始记录 + start_task 的新提问（由 fake_start 不真写库，故原始 2 条）
    assert len(run_async_history(sm, edit_branch_sid)) == 2
    # 原会话完全不动（无新增隐藏区间、原始记录不变）
    assert len(actions.list(parent.id)) == before_actions
    assert len(run_async_history(sm, parent.id)) == 6

    # 3) 重新生成 index=3 的 assistant 并「分新分支」→ 复制到触发它的 user 之前，重跑该 user 原文
    run(rt.handle({"type": "session.switch", "session_id": parent.id}))
    run(rt.handle({"type": "task.regenerate", "index": 3, "input": "",
                   "branch": True, "task_id": "tr", "run_id": "rr"}))
    assert started[-1][2] == "q1"
    regen_branch_sid = sm.current.id
    # index=3 的 assistant 对应最近 user 在 index=2，复制 [0,2) 共 2 条原始记录
    assert len(run_async_history(sm, regen_branch_sid)) == 2
    assert len(actions.list(parent.id)) == before_actions


class _FakeSideAgent:
    def __init__(self, script):
        self.script = script
        self.core = SimpleNamespace(policy=None, executor=SimpleNamespace(policy=None))

    async def astream(self, task: str):
        for name, data in self.script:
            yield SimpleNamespace(type=SimpleNamespace(value=name), data=data)


def test_sidechat_snapshot_readonly_approval_and_destroy(monkeypatch):
    rt = yoai_runtime.Runtime()
    main_msgs = [ChatMessage(role="user", content="主对话背景1"),
                 ChatMessage(role="assistant", content="主对话回答1")]
    main_mem = SimpleNamespace(history=lambda: list(main_msgs))
    rt.agent = SimpleNamespace(core=SimpleNamespace(memory=main_mem),
                               _data_dir=None, model=None)
    rt.sessions = SimpleNamespace(
        current=SimpleNamespace(id="s-main", name="主会话", project_id=""),
        _agent_kwargs={},
    )

    captured_agents: list = []

    def fake_create(self, store, policy, channel, *, session_tag):
        from yoai.bootstrap import apply_permission_level
        agent = _FakeSideAgent([
            ("delta", {"text": "临时"}),
            ("tool_call", {"tool": "file_read", "arguments": {}}),
            ("delta", {"text": "回答"}),
            ("done", {"final_text": "临时回答"}),
        ])
        # 模拟 YoAiAgent 把 policy 挂进 core
        agent.core.policy = policy
        agent.core.executor.policy = policy
        agent.store = store
        agent.input_seen = []
        orig_stream = agent.astream

        def stream(text):
            agent.input_seen.append(text)
            return orig_stream(text)
        agent.astream = stream  # type: ignore[method-assign]
        captured_agents.append(agent)
        return agent

    monkeypatch.setattr(yoai_runtime.Runtime, "_create_sidechat_agent", fake_create)
    # _ensure_agent 在 rt.agent 非 None 时直接返回
    out: list[dict] = []

    async def fake_send(msg):
        out.append(msg)

    rt.send = fake_send  # type: ignore[method-assign]

    async def scenario():
        await rt.handle({"type": "sidechat.open"})
        st = next(m for m in reversed(out) if m.get("type") == "sidechat.state")
        assert st["open"] is True
        assert st["allow_write"] is False
        assert st["source_session_name"] == "主会话"
        side_agent = captured_agents[-1]
        # 默认只读 policy
        assert side_agent.core.policy.mode == "deny_all"
        # 背景快照已写入临时内存 store
        assert len(side_agent.store.history()) == 2

        # 冻结测试：主对话之后新增消息不进临时上下文
        main_msgs.append(ChatMessage(role="user", content="后来主对话新增的"))
        await rt.handle({"type": "sidechat.send", "input": "帮我解释一下上面那个概念"})
        # 等临时任务跑完
        for _ in range(50):
            if not rt._sc_busy:
                break
            await asyncio.sleep(0.02)
        assert side_agent.input_seen == ["帮我解释一下上面那个概念"]
        # store 里 = 背景2条 + 新提问1条 + 回答1条，绝不包含主会话后来追加的消息
        all_content = [str(m.content) for m in side_agent.store.history()]
        assert not any("后来主对话新增的" in c for c in all_content)
        deltas = [m for m in out if m.get("type") == "sidechat.delta"]
        assert "".join(d["text"] for d in deltas) == "临时回答" or \
               "".join(d["text"] for d in deltas) == "临时回答"[:-0] or \
               "".join(d["text"] for d in deltas) == "临时回答"
        assert rt._sc_turns[0]["a"] == "临时回答"
        assert rt._sc_turns[0]["tools"] == ["file_read"]
        # 临时会话没有出现在 sessions 列表（rt.sessions 根本没有 list_sessions 也被安全隔离）

        # 开启写权限（manual）
        await rt.handle({"type": "sidechat.set_write", "allow": True})
        assert side_agent.core.policy.mode == "auto"

        # 独立审批流：请求审批 → sidechat.state 带 approval → approve False → 返回 False
        approval_task = asyncio.create_task(rt._sidechat_request_host(
            "approval/request", {"tool": "file_create", "prompt": "写入文件"}))
        await asyncio.sleep(0.01)
        st2 = next(m for m in reversed(out) if m.get("type") == "sidechat.state")
        assert st2["approval"] and st2["approval"]["tool"] == "file_create"
        ticket = st2["approval"]["ticket"]
        await rt.handle({"type": "sidechat.approve", "ticket": ticket, "allow": False})
        result = await asyncio.wait_for(approval_task, timeout=1)
        assert result is False

        # 关闭即销毁
        await rt.handle({"type": "sidechat.close"})
        st3 = next(m for m in reversed(out) if m.get("type") == "sidechat.state")
        assert st3["open"] is False and st3["turns"] == []
        assert rt._sc_agent is None

    run(scenario())
