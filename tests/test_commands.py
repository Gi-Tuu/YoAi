"""斜杠指令解析 + 手工 /compact 测试（离线，不联网）。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.commands import COMMANDS, help_text, parse_command  # noqa: E402


def test_parse_command_basic_and_aliases():
    assert parse_command("/help") == ("help", "")
    assert parse_command("  /compact  保留建模细节 ") == ("compact", "保留建模细节")
    assert parse_command("/compress") == ("compact", "")
    assert parse_command("/mem") == ("memory", "")
    assert parse_command("/PERM ctrl+alt+q") == ("permission", "ctrl+alt+q")
    assert parse_command("/unknown x") == ("unknown", "x")
    # 非指令文本原样交给模型
    assert parse_command("帮我写个脚本") is None
    assert parse_command("/etc/hosts 是什么") is None or parse_command("/etc/hosts 是什么") == ("etc", "hosts 是什么")


def test_help_text_lists_all_commands():
    text = help_text()
    for c in COMMANDS:
        assert c["usage"] in text
    for name in ("/compact", "/clear", "/new", "/model", "/permission", "/status", "/memory",
                 "/plan", "/goal", "/mode"):
        assert name in text


def test_manual_compact_now_summarizes_and_resets_history(tmp_path):
    from yai_core import ModelResponse, ScriptedModel
    from yai_core.memory.inmemory import InMemoryStore
    from yai_core.types import ChatMessage
    from yoai.agent import YoAiAgent
    from yoai.conversation_actions import ConversationActions, ConversationMemory

    store = InMemoryStore()

    async def seed():
        for i in range(1, 4):
            await store.append_history(ChatMessage(role="user", content=f"问题{i}-" + "问" * 50))
            await store.append_history(ChatMessage(role="assistant", content=f"回答{i}-" + "答" * 50))

    asyncio.run(seed())

    class CapturingModel(ScriptedModel):
        def __init__(self, responses):
            super().__init__(responses)
            self.seen: list[list[dict]] = []

        async def achat(self, messages, tools=None, *, tier="standard"):
            self.seen.append([dict(m) for m in messages])
            return await super().achat(messages, tools, tier=tier)

    model = CapturingModel([ModelResponse(content="手工摘要：三个问题和回答")])
    # 桌面会话里 memory 被 SessionManager 包成 ConversationMemory
    wrapped = ConversationMemory(store, ConversationActions(tmp_path), "s1")
    agent = YoAiAgent(model=model, data_dir=tmp_path, memory=wrapped)

    result = asyncio.run(agent.compact_now("保留关键结论"))
    assert result["ok"] is True
    assert result["summary"] == "手工摘要：三个问题和回答"
    assert result["compacted_messages"] == 6
    assert "保留关键结论" in model.seen[0][0]["content"]
    assert "问题1" in model.seen[0][1]["content"]
    memory = agent.core.memory
    hist = memory.history()
    assert len(hist) == 1 and "手工摘要：三个问题和回答" in str(hist[0].content)
    assert len(memory.history_full()) == 6             # 原始历史仍保留可审计
    stats = memory.context_stats()
    assert stats["messages"] == 1 and stats["summaries"] == 1

    # 空上下文再压缩：友好失败，不改历史
    empty_store = ConversationMemory(InMemoryStore(), ConversationActions(tmp_path / "empty"), "e1")
    empty = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]),
                      data_dir=tmp_path / "empty", memory=empty_store)
    res2 = asyncio.run(empty.compact_now())
    assert res2["ok"] is False and "为空" in res2["error"]