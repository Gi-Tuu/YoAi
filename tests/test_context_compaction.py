"""上下文摘要压缩接线测试（2026-12-12）：YoAiAgent 默认开启 Core CompactionPolicy。

背景：此前从不开启压缩，长会话到 Context 硬上限（24000 字符）就静默丢弃
最旧轮。现在默认开：超高水位时旧轮压成一条摘要、最近 3 轮原样保留，
失败回退硬裁剪。全离线：ScriptedModel 子类捕获每次调用的消息断言替换结果。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yai_core import EventType, ModelResponse, ScriptedModel  # noqa: E402
from yai_core.memory.inmemory import InMemoryStore  # noqa: E402
from yai_core.types import ChatMessage  # noqa: E402

from yoai.agent import YoAiAgent  # noqa: E402


class CapturingModel(ScriptedModel):
    def __init__(self, responses):
        super().__init__(responses)
        self.seen: list[list[dict]] = []

    async def achat(self, messages, tools=None, *, tier="standard"):
        self.seen.append([dict(m) for m in messages])
        return await super().achat(messages, tools, tier=tier)


def _agent_with_long_history(tmp_path, model, **kwargs):
    """6 个完整历史轮、每轮约 4800 字符；构造时临时把预算压到旧默认
    24000（含高水位 20400），好用小数据量复现触发；构造后恢复环境。"""
    store = InMemoryStore()

    async def seed():
        for i in range(1, 7):
            await store.append_history(
                ChatMessage(role="user", content=f"第{i}轮标记{i}-" + "问" * 2400))
            await store.append_history(
                ChatMessage(role="assistant", content=f"回答{i}-" + "答" * 2400))

    asyncio.run(seed())
    import os
    _old = os.environ.get("YOAI_CONTEXT_MAX_CHARS")
    _old_tok = os.environ.get("YOAI_CONTEXT_MAX_TOKENS")
    os.environ["YOAI_CONTEXT_MAX_CHARS"] = "24000"
    os.environ["YOAI_CONTEXT_MAX_TOKENS"] = "0"   # 本组用例走字符口径复现触发
    try:
        return YoAiAgent(model=model, data_dir=tmp_path, memory=store, **kwargs)
    finally:
        if _old is None:
            os.environ.pop("YOAI_CONTEXT_MAX_CHARS", None)
        else:
            os.environ["YOAI_CONTEXT_MAX_CHARS"] = _old
        if _old_tok is None:
            os.environ.pop("YOAI_CONTEXT_MAX_TOKENS", None)
        else:
            os.environ["YOAI_CONTEXT_MAX_TOKENS"] = _old_tok


def _run(agent, task="继续推进"):
    async def run():
        events = []
        async for event in agent.astream(task):
            events.append(event)
        return events
    return asyncio.run(run())


def test_default_wiring_enables_compaction(tmp_path, monkeypatch):
    monkeypatch.delenv("YOAI_CONTEXT_COMPACT", raising=False)
    monkeypatch.delenv("YOAI_CONTEXT_MAX_CHARS", raising=False)
    monkeypatch.delenv("YOAI_CONTEXT_MAX_TOKENS", raising=False)
    agent = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]),
                      data_dir=tmp_path)
    policy = agent.core._loop.compaction_policy
    assert policy is not None
    # 2026-12-13 大窗口默认：预算 120000 字符，Core Context 同步透传（不再卡 24000）。
    assert policy.hard_max_chars == int(120000 * 0.85)
    assert policy.keep_recent_rounds == 3
    assert agent._context_max_chars == 120000
    # Core 未升级到 context_max_chars 时透传自动跳过（签名守卫），此时 loop 无此属性
    assert getattr(agent.core._loop, "context_max_chars", 120000) == 120000
    # 按模型窗口对齐：未知模型走默认 128K 窗口 × 0.8 = 102000 token 预算
    assert agent._context_max_tokens == 102000
    assert getattr(agent.core._loop, "context_max_tokens", 102000) == 102000
    assert agent._context_window_tokens == 128000
    assert getattr(policy, "max_tokens", 0) in (0, 86700)   # 旧 Core 无字段时为 0


def test_env_can_disable_and_resize(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_CONTEXT_COMPACT", "0")
    agent = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]),
                      data_dir=tmp_path / "off")
    assert agent.core._loop.compaction_policy is None

    monkeypatch.setenv("YOAI_CONTEXT_COMPACT", "1")
    monkeypatch.setenv("YOAI_CONTEXT_MAX_CHARS", "40000")
    agent2 = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]),
                       data_dir=tmp_path / "big")
    assert agent2.core._loop.compaction_policy.hard_max_chars == int(40000 * 0.85)
    assert agent2._context_max_chars == 40000
    assert getattr(agent2.core._loop, "context_max_chars", 40000) == 40000


def test_context_max_tokens_env_resize_and_off(tmp_path, monkeypatch):
    """YOAI_CONTEXT_MAX_TOKENS：可调到小窗口值；=0 关闭回纯字符口径（max_tokens=0）。"""
    monkeypatch.setenv("YOAI_CONTEXT_COMPACT", "1")
    monkeypatch.setenv("YOAI_CONTEXT_MAX_TOKENS", "20000")
    agent = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]),
                      data_dir=tmp_path / "tok")
    assert agent._context_max_tokens == 20000
    assert getattr(agent.core._loop.compaction_policy, "max_tokens", 0) in (0, 17000)
    assert getattr(agent.core._loop, "context_max_tokens", 20000) == 20000

    monkeypatch.setenv("YOAI_CONTEXT_MAX_TOKENS", "0")
    agent2 = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]),
                       data_dir=tmp_path / "tokoff")
    assert agent2._context_max_tokens == 0
    assert getattr(agent2.core._loop.compaction_policy, "max_tokens", 0) == 0


def test_explicit_false_disables(tmp_path):
    agent = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]),
                      data_dir=tmp_path, context_compaction=False)
    assert agent.core._loop.compaction_policy is None


def test_long_history_is_compacted_before_model_call(tmp_path):
    model = CapturingModel([
        ModelResponse(content="早期对话摘要：用户在讨论第1轮的标记1目标。"),
        ModelResponse(content="已继续推进。"),
    ])
    agent = _agent_with_long_history(tmp_path, model)
    events = _run(agent)

    types = [e.type for e in events]
    assert EventType.CONTEXT_COMPACTED in types
    compacted = next(e for e in events if e.type == EventType.CONTEXT_COMPACTED)
    assert compacted.data["compacted_messages"] > 0
    assert compacted.data["kept_recent_rounds"] == 3
    done = next(e for e in events if e.type == EventType.DONE)
    assert done.data["final_text"] == "已继续推进。"

    # 第二次调用（主回答）看到的是摘要 system + 最近轮，早期轮原文已被替换
    assert model.calls == 2
    main_messages = model.seen[1]
    texts = [str(m.get("content", "")) for m in main_messages]
    assert any("早期对话摘要" in t for t in texts)
    assert not any("第1轮标记1" in t for t in texts)
    assert any("第6轮标记6" in t for t in texts)   # 最近轮原样保留


def test_compaction_disabled_no_event_and_no_summary_call(tmp_path):
    model = CapturingModel([ModelResponse(content="已继续推进。")])
    agent = _agent_with_long_history(tmp_path, model, context_compaction=False)
    events = _run(agent)
    assert EventType.CONTEXT_COMPACTED not in [e.type for e in events]
    assert model.calls == 1   # 没有为摘要多花一次调用；超限由硬裁剪兜底


def test_preemptive_compaction_writes_back_and_skips_resummarize(tmp_path, monkeypatch):
    """增量压缩（2026-12-12）：memory 为 ConversationMemory 时，运行前先把旧轮
    摘要写回持久读视图；下一轮直接命中摘要，不再重复花一次摘要调用。
    普通 InMemoryStore（上方用例）则仍走循环内单轮压缩。"""
    from yoai.conversation_actions import ConversationActions, ConversationMemory
    store = ConversationMemory(InMemoryStore(), ConversationActions(tmp_path), "s1")

    async def seed():
        for i in range(1, 7):
            await store.append_history(
                ChatMessage(role="user", content=f"第{i}轮标记{i}-" + "问" * 2400))
            await store.append_history(
                ChatMessage(role="assistant", content=f"回答{i}-" + "答" * 2400))
    asyncio.run(seed())
    model = CapturingModel([
        ModelResponse(content="第一轮摘要：早期讨论要点。"),   # 运行前摘要调用
        ModelResponse(content="已继续推进。"),                 # 第 1 轮主回答
        ModelResponse(content="已再次推进。"),                 # 第 2 轮主回答（无摘要调用）
    ])
    monkeypatch.setenv("YOAI_CONTEXT_MAX_CHARS", "24000")  # 小数据量复现触发（见 helper）
    monkeypatch.setenv("YOAI_CONTEXT_MAX_TOKENS", "0")     # 同上：字符口径
    agent = YoAiAgent(model=model, data_dir=tmp_path, memory=store)
    events = _run(agent, "继续推进")
    compacted = [e for e in events if e.type == EventType.CONTEXT_COMPACTED]
    assert len(compacted) == 1 and compacted[0].data.get("written_back") is True
    assert model.calls == 2                      # 摘要 + 主回答，与循环内压缩同量
    hist = store.history()
    assert hist[0].role == "system" and "第一轮摘要" in hist[0].content
    main_texts = [str(m.get("content", "")) for m in model.seen[1]]
    assert any("第一轮摘要" in t for t in main_texts)
    assert not any("第1轮标记1" in t for t in main_texts)

    events2 = _run(agent, "再继续")
    assert model.calls == 3                      # 第二轮只多一次主调用，没有再摘要
    assert not [e for e in events2 if e.type == EventType.CONTEXT_COMPACTED]
