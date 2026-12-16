"""撤回/编辑覆盖层守护测试：软删除不物理改写 Core 历史。"""

from __future__ import annotations

from types import SimpleNamespace

from yoai.conversation_actions import ConversationActions, ConversationMemory, content_hash


class FakeStore:
    def __init__(self, messages):
        self.messages = list(messages)

    def history(self):
        return list(self.messages)

    async def append_history(self, message):
        self.messages.append(message)

    async def put(self, key, value, ttl_seconds=None):
        pass

    async def get(self, key):
        return None

    async def clear(self):
        self.messages.clear()


def _rounds_message_store(count=6, pad=100):
    from yai_core.types import ChatMessage
    messages = []
    for i in range(1, count + 1):
        messages.append(ChatMessage(role="user", content=f"问题{i}-" + "问" * pad))
        messages.append(ChatMessage(role="assistant", content=f"回答{i}-" + "答" * pad))
    return FakeStore(messages)


def test_compaction_writeback_synthesizes_summary(tmp_path):
    """增量压缩写回：摘要进读视图队首、原始历史与 UI 下标视图不变。"""
    from yai_core.kernel.compaction import CompactionPolicy
    actions = ConversationActions(tmp_path)
    memory = ConversationMemory(_rounds_message_store(), actions, "s1")
    policy = CompactionPolicy(hard_max_chars=800, target_chars=400, keep_recent_rounds=2)
    plan = memory.plan_compaction(policy)
    assert plan is not None
    assert plan["hide_from"] == 0 and plan["hide_until"] == 8   # 前 4 轮进摘要，留最近 2 轮
    assert "问题1" in plan["text"] and "回答4" in plan["text"]
    assert "问题5" not in plan["text"]
    memory.commit_compaction("这是摘要", plan["hide_from"], plan["hide_until"])
    hist = memory.history()
    assert hist[0].role == "system" and hist[0].content == "【早期对话摘要】\n这是摘要"
    assert [m.content[:3] for m in hist[1:]] == ["问题5", "回答5", "问题6", "回答6"]
    assert len(memory.history_full()) == 12                       # 原始历史仍在，可审计
    assert [i for i, _ in memory.history_with_indices()] == [8, 9, 10, 11]
    assert actions.compactions("s1")[0]["note"] == "这是摘要"
    # 写回后体积在水位下：下一轮不再重复摘要
    assert memory.plan_compaction(policy) is None


def test_second_compaction_supersedes_first(tmp_path):
    """再次超水位时新增第二条摘要（不吸收旧摘要，与 Core 循环内压缩同语义）。"""
    import asyncio
    from yai_core.kernel.compaction import CompactionPolicy
    from yai_core.types import ChatMessage
    actions = ConversationActions(tmp_path)
    memory = ConversationMemory(_rounds_message_store(), actions, "s1")
    policy = CompactionPolicy(hard_max_chars=800, target_chars=400, keep_recent_rounds=2)
    plan = memory.plan_compaction(policy)
    memory.commit_compaction("第一份摘要", plan["hide_from"], plan["hide_until"])

    async def grow():
        for i in (7, 8, 9, 10):
            await memory.append_history(ChatMessage(role="user", content=f"问题{i}-" + "问" * 100))
            await memory.append_history(ChatMessage(role="assistant", content=f"回答{i}-" + "答" * 100))
    asyncio.run(grow())
    plan2 = memory.plan_compaction(policy)
    assert plan2 is not None
    assert plan2["hide_from"] == 8          # 旧截断点之后继续（原始下标单调）
    assert "第一份摘要" not in plan2["text"]     # 旧摘要不进新区间（留在读视图里）
    memory.commit_compaction("第二份摘要", plan2["hide_from"], plan2["hide_until"])
    hist = memory.history()
    summaries = [m for m in hist if m.role == "system"]
    assert len(summaries) == 2            # 两份摘要按顺序保留，要点不丢
    assert "第一份摘要" in summaries[0].content and "第二份摘要" in summaries[1].content


def test_hidden_ranges_filter_memory_but_keep_raw(tmp_path):
    actions = ConversationActions(tmp_path)
    store = FakeStore([
        SimpleNamespace(role="user", content="旧问题"),
        SimpleNamespace(role="assistant", content="旧回答"),
        SimpleNamespace(role="user", content="新问题"),
        SimpleNamespace(role="assistant", content="新回答"),
    ])
    memory = ConversationMemory(store, actions, "s1")

    assert len(memory.history()) == 4
    actions.add(session_id="s1", kind="retract", hide_from=0, hide_until=2,
                text_hash=content_hash("旧问题"))
    assert [m.content for m in memory.history()] == ["新问题", "新回答"]
    assert len(store.history()) == 4          # 原始历史仍在，可审计
    assert len(actions.list("s1")) == 1

    # 只作用于本会话
    other = ConversationMemory(store, actions, "s2")
    assert len(other.history()) == 4


def test_corrupt_action_log_is_not_fatal(tmp_path):
    (tmp_path / "conversation_actions.jsonl").write_text("坏行\n", encoding="utf-8")
    actions = ConversationActions(tmp_path)
    assert actions.list("s1") == []


def test_manual_compaction_and_clear_reset_previous_summaries(tmp_path):
    actions = ConversationActions(tmp_path)
    memory = ConversationMemory(_rounds_message_store(), actions, "s1")
    actions.add(session_id="s1", kind="compact", hide_from=0, hide_until=4, note="旧摘要")
    # 手工压缩：reset 后旧摘要作废、所有原始消息隐藏
    plan = memory.plan_manual_compaction()
    assert plan is not None
    assert "问题3" in plan["text"]           # 可见区间（旧摘要 + 未被隐藏的最近消息）
    assert "旧摘要" in plan["text"]           # 旧摘要也要纳入新摘要
    memory.commit_compaction("合并摘要", plan["hide_from"], plan["hide_until"], reset=True)
    hist = memory.history()
    assert len(hist) == 1 and "合并摘要" in str(hist[0].content)
    assert [c["note"] for c in actions.compactions("s1")] == ["合并摘要"]

    # /clear：上下文清空，旧摘要也一并作废
    actions.add_clear("s1", len(memory.history_full()))
    assert memory.history() == []
    assert actions.compactions("s1") == []
    assert memory.plan_manual_compaction() is None
    stats = memory.context_stats()
    assert stats == {"messages": 0, "chars": 0, "summaries": 0}
