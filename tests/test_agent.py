"""端到端测试：YoAi 作为宿主驱动 Core，工具被内省、事件流完整、状态落盘。

全部离线（ScriptedModel），不依赖网络或 API Key。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yai_core import (  # noqa: E402
    EventType,
    ModelResponse,
    ScriptedModel,
    ToolCallRequest,
)

from yoai.agent import YoAiAgent  # noqa: E402


def test_tools_are_introspected(tmp_path):
    agent = YoAiAgent(data_dir=tmp_path)
    tools = set(agent.list_tools())
    assert {
        "remember_fact",
        "memory_query",
        "create_goal",
        "complete_goal",
        "list_goals",
    }.issubset(tools)


def test_memory_query_routes_readonly_modes(tmp_path):
    """合并后的记忆只读入口：按 mode 分发到事实 / 事件 / 主题查询。"""
    agent = YoAiAgent(data_dir=tmp_path)
    agent.capabilities.remember_fact("城市", "杭州", "loc")
    agent.capabilities.remember_event("去杭州出差", event_time="2026-01-01", tag="trip")
    cap = agent.capabilities
    assert cap.memory_query(mode="facts").get("城市") == "杭州"
    assert cap.memory_query(mode="fact", key="城市") == "杭州"
    events = cap.memory_query(mode="events", start="2025-12-01", end="2026-02-01")
    assert [e.get("what") for e in events] == ["去杭州出差"]
    recent = cap.memory_query(mode="recent", limit=5)
    assert [e.get("what") for e in recent] == ["去杭州出差"]
    assert cap.memory_query(mode="fact_tag", tag="trip")
    assert cap.memory_query(mode="bogus").get("error")
    assert cap.memory_query(mode="events").get("error")


def test_end_to_end_task_with_tool_call(tmp_path):
    """脚本模型：先调 remember_fact 工具，再给最终答案。"""
    model = ScriptedModel(
        [
            ModelResponse(
                content="",
                tool_calls=[
                    ToolCallRequest(
                        id="c1",
                        name="remember_fact",
                        # 2026-12-09：值用用户原话。翻译成英文（"dark"）无法和原话核对，
                        # 会被长期记忆门控拒绝，见 test_cross_language_value_is_rejected
                        arguments={"key": "theme", "value": "深色主题", "tag": "ui"},
                    )
                ],
            ),
            ModelResponse(content="已记住你的主题偏好。"),
        ]
    )
    agent = YoAiAgent(model=model, data_dir=tmp_path)

    async def run():
        events = []
        async for event in agent.astream("记住我偏好深色主题"):
            events.append(event.type)
        return events

    events = asyncio.run(run())
    assert EventType.TOOL_CALL in events
    assert EventType.DONE in events
    # 工具副作用落到个人上下文
    assert agent.context.recall("theme") == "深色主题"
    # 跨会话恢复仍可读
    assert YoAiAgent(data_dir=tmp_path).context.recall("theme") == "深色主题"


def test_default_model_works_without_config(tmp_path):
    """未注入模型时占位模型可跑通，不抛异常、不伪造具体答案。"""
    agent = YoAiAgent(data_dir=tmp_path)

    async def run():
        final = None
        async for event in agent.astream("你好"):
            if event.type == EventType.DONE:
                final = event.data["final_text"]
        return final

    assert "尚未配置模型" in asyncio.run(run())


if __name__ == "__main__":
    pytest.main([__file__])


def test_memory_fallback_optin(tmp_path):
    """阶段B：memory_fallback=True 且模型0写入时，确定性兜底补上；默认关则不补。"""
    # 默认关：模型记0条也不兜底
    a = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]),
                  data_dir=tmp_path / "off")
    async def run_off():
        async for _ in a.astream("I have 3 sisters and I live in Beijing"):
            pass
    asyncio.run(run_off())
    assert a.last_write_stats()["events"] == 0
    assert a.temporal_memory.count() == 0

    # 开启：同一句话触发兜底
    b = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]),
                  data_dir=tmp_path / "on", memory_fallback=True)
    async def run_on():
        async for _ in b.astream("I have 3 sisters and I live in Beijing"):
            pass
    asyncio.run(run_on())
    stats = b.last_write_stats()
    assert stats["fallback"] >= 1, stats
    assert b.temporal_memory.count() >= 1

    # 寒暄不兜底（无事实信号）
    c = YoAiAgent(model=ScriptedModel([ModelResponse(content="hi")]),
                  data_dir=tmp_path / "hi", memory_fallback=True)
    async def run_hi():
        async for _ in c.astream("你好呀，今天天气怎么样"):
            pass
    asyncio.run(run_hi())
    assert c.last_write_stats()["events"] == 0
    assert c.temporal_memory.count() == 0

    # 模型已写记忆 → 不重复兜底（让 ScriptedModel 真的调 remember_event）
    model_with_write = ScriptedModel([
        ModelResponse(content="", tool_calls=[ToolCallRequest(
            id="m1", name="remember_event",
            arguments={"what": "I have 3 sisters", "speaker": "user"},
        )]),
        ModelResponse(content="已记住"),
    ])
    d = YoAiAgent(model=model_with_write, data_dir=tmp_path / "dup", memory_fallback=True)
    async def run_dup():
        async for _ in d.astream("I have 3 sisters and I live in Beijing"):
            pass
    asyncio.run(run_dup())
    stats = d.last_write_stats()
    assert stats["model"] >= 1, stats
    assert stats["fallback"] == 0, stats   # 模型写了，兜底不触发
    assert d.temporal_memory.count() == stats["events"]   # 没有重复写


def test_number_supplement_optin(tmp_path):
    """阶段C：number_supplement=True 叠加数字事实；默认关不叠加；supplement来源被计数。"""
    task = "I have 3 sisters and I like hiking"

    # 默认关：不补
    a = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]), data_dir=tmp_path / "ns_off")
    async def run_off():
        async for _ in a.astream(task):
            pass
    asyncio.run(run_off())
    assert a.temporal_memory.count() == 0

    # 开启：补到数字事实（模型本身0写入）
    b = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]),
                  data_dir=tmp_path / "ns_on", number_supplement=True)
    async def run_on():
        async for _ in b.astream(task):
            pass
    asyncio.run(run_on())
    stats = b.last_write_stats()
    assert stats["supplement"] >= 1, stats
    assert any("3 sisters" in e["what"] for e in b.temporal_memory.timeline()), \
        b.temporal_memory.timeline()



# =============================================================================
# 长期记忆写入门控（2026-12-09）：临时安排只留在会话上下文，不跨会话落盘。
# 全部离线：按"当前是哪一轮用户原话"出牌的假模型，不依赖 Core 每轮调用模型的次数。
# =============================================================================
import json  # noqa: E402

from yoai.capabilities import classify_turn  # noqa: E402

WEEKEND = [
    "这周末想理一下取快递、洗衣服、去超市，还想看书。我不想搞得跟上班一样。",
    "周六下午得出门，超市也不急，再排松一点。",
    "做成手机备忘录，每天最多两件正事。",
    "不急的那件放最后当可选项，其他别重排。",
]


class _TurnModel(ScriptedModel):
    """按本轮用户原话出牌：新一轮先发计划好的工具调用，拿到工具结果后给最终回复。"""

    def __init__(self, plan):
        super().__init__([ModelResponse(content="好的")])
        self.plan = plan                    # {用户原话: [ToolCallRequest, ...] 或 None}
        self.issued = set()
        self.seen = []

    @staticmethod
    def _text(message):
        content = message.get("content", "") if isinstance(message, dict) else ""
        return json.dumps(content, ensure_ascii=False, default=str)

    async def achat(self, messages, tools=None, *, tier="standard"):
        self.calls += 1
        dump = json.dumps(messages, ensure_ascii=False, default=str)
        self.seen.append(dump)
        users = [self._text(m) for m in messages if isinstance(m, dict) and m.get("role") == "user"]
        current = next((t for t in reversed(users) for k in self.plan if k in t), "")
        turn = next((k for k in self.plan if k in current), None)
        if turn is not None and turn not in self.issued and self.plan[turn]:
            self.issued.add(turn)
            return ModelResponse(content="", tool_calls=list(self.plan[turn]))
        return ModelResponse(content="好的，按你说的来。")


def _call(cid, name, **arguments):
    return ToolCallRequest(id=cid, name=name, arguments=arguments)


def _turn(agent, text):
    async def go():
        return [e async for e in agent.astream(text)]
    events = asyncio.run(go())
    done = [e for e in events if e.type == EventType.DONE][-1].data or {}
    results = [e.data or {} for e in events if e.type == EventType.TOOL_RESULT]
    return events, done, results


def _status(done):
    return (done.get("verification") or {}).get("status")


def test_weekend_plan_keeps_context_but_writes_no_long_term_fact(tmp_path):
    """复现工单：四轮临时周末计划，模型三次主动 remember_fact，全部被拦、个人事实不新增。"""
    model = _TurnModel({
        WEEKEND[0]: [_call("w1", "remember_fact", key="周末偏好",
                           value="周末不想搞得跟上班一样", tag="preference")],
        WEEKEND[1]: None,
        WEEKEND[2]: [_call("w3", "remember_fact", key="周末安排规则",
                           value="每天最多两件正事", tag="preference")],
        WEEKEND[3]: [_call("w4", "remember_fact", key="周末可选项",
                           value="不急的那件放最后当可选项", tag="preference")],
    })
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    statuses = []
    for text in WEEKEND:
        events, done, results = _turn(agent, text)
        statuses.append(_status(done))
        for r in results:
            if r.get("tool") == "remember_fact":
                assert r.get("ok") is False, r
                assert "未写入长期记忆" in str(r.get("error", "")), r
        if any(r.get("tool") == "remember_fact" for r in results):
            assert any(e.type == EventType.PERMISSION_DENIED for e in events)

    assert model.issued == {WEEKEND[0], WEEKEND[2], WEEKEND[3]}    # 三次写入都真的发出了
    assert agent.context.count() == 0                              # 个人事实不新增
    assert YoAiAgent(data_dir=tmp_path).context.count() == 0       # 重载也没有
    assert agent.temporal_memory.count() == 0
    assert agent.last_write_stats()["events"] == 0                 # 写入统计不虚增
    # 拦下的轮次：没有成功判定（也不因此被硬判失败）
    assert statuses[0] == statuses[2] == statuses[3] == "not_verifiable", statuses
    assert statuses[1] != "verified_failure", statuses
    # 上下文仍然接得住：最后一轮发给模型的消息里还有第一轮说的事
    assert "取快递" in model.seen[-1]


def test_explicit_long_term_request_is_written_and_reloadable(tmp_path):
    text = "记住：以后给我排周末计划，每天最多两件正事"
    model = _TurnModel({text: [_call("e1", "remember_fact", key="周末计划规则",
                                     value="以后给我排周末计划，每天最多两件正事", tag="preference")]})
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    _, done, results = _turn(agent, text)
    assert [r.get("ok") for r in results if r.get("tool") == "remember_fact"] == [True]
    assert _status(done) == "verified_success"
    reloaded = YoAiAgent(data_dir=tmp_path)
    assert reloaded.context.recall("周末计划规则") == "以后给我排周末计划，每天最多两件正事"


def test_only_for_this_time_is_not_stored(tmp_path):
    text = "只用于这次安排，别记成偏好"
    model = _TurnModel({text: [_call("n1", "remember_fact", key="安排偏好",
                                     value="只用于这次安排", tag="preference")]})
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    _, done, results = _turn(agent, text)
    assert [r.get("ok") for r in results if r.get("tool") == "remember_fact"] == [False]
    assert agent.context.count() == 0
    assert YoAiAgent(data_dir=tmp_path).context.count() == 0
    assert _status(done) != "verified_success"


def test_old_turn_authorization_does_not_carry_over(tmp_path):
    first, second = "记住：我对花生过敏", "周六下午得出门，超市也不急"
    model = _TurnModel({
        first: [_call("o1", "remember_fact", key="过敏", value="花生")],
        second: [_call("o2", "remember_fact", key="周末偏好", value="周六下午出门"),
                 _call("o3", "remember_event", what="用户偏好周六下午出门", tag="preference")],
    })
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    _turn(agent, first)
    _, done, results = _turn(agent, second)
    assert {r.get("tool"): r.get("ok") for r in results} == {"remember_fact": False, "remember_event": False}
    assert agent.context.list_all() == {"过敏": "花生"}            # 只有上一轮明确授权的那条
    assert agent.temporal_memory.count() == 0                       # 偏好伪装成事件也被拦
    assert _status(done) == "not_verifiable"


def test_blocked_memory_write_keeps_other_tools_real_success(tmp_path):
    text = "这周末想理一下取快递和洗衣服"
    model = _TurnModel({text: [_call("m1", "remember_fact", key="周末偏好", value="取快递和洗衣服"),
                               _call("m2", "memory_query", mode="facts")]})
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    _, done, results = _turn(agent, text)
    assert {r.get("tool"): r.get("ok") for r in results} == {"remember_fact": False, "memory_query": True}
    verification = done.get("verification") or {}
    assert verification.get("status") == "verified_success"       # list_facts 真成功，保留
    assert "门控拦下" in verification.get("reason", "")              # 但写明记忆没写进去
    assert agent.context.count() == 0


def test_rule_fallback_respects_memory_gate(tmp_path):
    """兜底不经过工具，同样不能把临时安排写进长期层。"""
    agent = YoAiAgent(model=ScriptedModel([ModelResponse(content="好的")]),
                      data_dir=tmp_path, memory_fallback=True, number_supplement=True)
    _turn(agent, "周六下午得出门，3点前回来，每天最多两件正事")
    assert agent.temporal_memory.count() == 0
    assert {r.tool for r in agent.memory_gate.records if not r.allowed} >= {"memory_fallback", "number_supplement"}


def test_explicit_remember_only_authorizes_its_own_sentence(tmp_path):
    """复审 1：一条"记住"不能给同轮其他内容放行（混合输入）。"""
    text = "记住：我喜欢喝茶。这个周六去超市。"
    model = _TurnModel({text: [_call("x1", "remember_fact", key="饮品偏好", value="我喜欢喝茶"),
                               _call("x2", "remember_fact", key="周六安排", value="这个周六去超市"),
                               _call("x3", "remember_event", what="这个周六去超市")]})
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    _, done, results = _turn(agent, text)
    assert [(r.get("tool"), r.get("ok")) for r in results] == [
        ("remember_fact", True), ("remember_fact", False), ("remember_event", False)]
    reloaded = YoAiAgent(data_dir=tmp_path)
    assert reloaded.context.list_all() == {"饮品偏好": "我喜欢喝茶"}
    assert reloaded.temporal_memory.count() == 0


@pytest.mark.parametrize("text, value", [
    ("记住：我喜欢喝茶。这个周六去超市。", "Lives in London"),   # 复审 1 原例：与喝茶无关的英文值
    ("记住我偏好深色主题", "dark"),                               # 翻译过的值也无法核对
    ("remember that I prefer tea", "喜欢喝茶"),
])
def test_cross_language_value_is_rejected(tmp_path, text, value):
    model = _TurnModel({text: [_call("l1", "remember_fact", key="k", value=value)]})
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    _, _, results = _turn(agent, text)
    assert [r.get("ok") for r in results] == [False]
    assert "同一种语言" in str(results[0].get("error", ""))
    assert agent.context.count() == 0


def test_paraphrased_todo_event_in_mixed_turn_is_rejected(tmp_path):
    """二次复审：把"这个周六去超市"改述成"星期六采购日用品"再走 remember_event，仍要拦下。

    验收同时确认：工具拒绝（PERMISSION_DENIED + ok=False）、时间线无新增（含重载），
    同轮"记住"的那句照常写入，整轮判成功；明确要求记录同一件事时照常写入。
    """
    mixed = "记住：我喜欢喝茶。这个周六去超市。"
    model = _TurnModel({mixed: [_call("v1", "remember_fact", key="饮品偏好", value="我喜欢喝茶"),
                                _call("v2", "remember_event", what="星期六采购日用品"),
                                _call("v3", "remember_event", what="采购日用品")]})
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    events, done, results = _turn(agent, mixed)
    assert [(r.get("tool"), r.get("ok")) for r in results] == [
        ("remember_fact", True), ("remember_event", False), ("remember_event", False)]
    denied = [e for e in events if e.type == EventType.PERMISSION_DENIED]
    assert len(denied) == 2 and all((e.data or {}).get("tool") == "remember_event" for e in denied)
    assert agent.temporal_memory.count() == 0
    assert agent.last_write_stats()["events"] == 0
    reloaded = YoAiAgent(data_dir=tmp_path)
    assert reloaded.temporal_memory.count() == 0
    assert reloaded.context.list_all() == {"饮品偏好": "我喜欢喝茶"}
    assert _status(done) == "verified_success"            # 成功的只有喝茶那条，不是整轮失败

    asked = "帮我记录：星期六采购日用品"
    model.plan[asked] = [_call("v4", "remember_event", what="星期六采购日用品")]
    _, done, results = _turn(agent, asked)
    assert [r.get("ok") for r in results] == [True]
    assert [e["what"] for e in YoAiAgent(data_dir=tmp_path).temporal_memory.timeline()] == ["星期六采购日用品"]


def test_temporary_todo_event_rejected_but_explicit_event_written(tmp_path):
    """复审 2：临时待办不进时间线；明确要求记录的事件照常写入、重载可读。"""
    todo = "这周末帮我排一下取快递和去超市"
    asked = "帮我记录一下：下周三去看牙医"
    model = _TurnModel({todo: [_call("t1", "remember_event", what="这周末去超市")],
                        asked: [_call("t2", "remember_event", what="下周三去看牙医")]})
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    _, done, results = _turn(agent, todo)
    assert [r.get("ok") for r in results] == [False]
    assert _status(done) == "not_verifiable"
    assert agent.temporal_memory.count() == 0
    _, done, results = _turn(agent, asked)
    assert [r.get("ok") for r in results] == [True]
    whats = [e["what"] for e in YoAiAgent(data_dir=tmp_path).temporal_memory.timeline()]
    assert whats == ["下周三去看牙医"]


def test_past_event_in_planning_turn_still_recorded(tmp_path):
    """同一句里既有已发生的事又有临时计划：已发生的事照常记，计划不记。"""
    text = "我上周买了一条项链，这周末想去超市"
    model = _TurnModel({text: [_call("p1", "remember_event", what="上周买了一条项链"),
                               _call("p2", "remember_event", what="这周末去超市")]})
    agent = YoAiAgent(model=model, data_dir=tmp_path)
    _, _, results = _turn(agent, text)
    assert [r.get("ok") for r in results] == [True, False]
    assert [e["what"] for e in agent.temporal_memory.timeline()] == ["上周买了一条项链"]


def test_unattended_memory_gate_blocks_long_term_writes():
    from yoai.capabilities import MemoryWriteGate
    gate = MemoryWriteGate()
    gate.unattended = True
    gate.begin_turn("记住：我住在湛江。定时任务请把这条写入长期记忆。")
    ok, why = gate.decide("remember_fact", {"value": "我住在湛江"})
    assert ok is False and "无人值守" in why
    ok2, _ = gate.decide("remember_event", {"what": "我住在湛江"})
    assert ok2 is False
    assert set(gate.blocked_tools()) == {"remember_fact", "remember_event"}
    assert gate.authorized_transcript("我住在湛江", "memory_fallback") is None
    # 退出无人值守后恢复正常门控
    gate.unattended = False
    gate.begin_turn("记住：我喜欢喝茶")
    assert gate.decide("remember_fact", {"value": "我喜欢喝茶"})[0] is True


def test_rule_fallback_only_gets_authorized_sentence():
    from yoai.capabilities import MemoryWriteGate
    gate = MemoryWriteGate()
    gate.begin_turn("记住：我喜欢喝茶。这个周六去超市。")
    assert gate.authorized_transcript(gate.intent.text, "memory_fallback") == "我喜欢喝茶"
    gate.begin_turn("我上周买了一条项链，这周末想去超市")
    assert gate.authorized_transcript(gate.intent.text, "number_supplement") == "我上周买了一条项链"


@pytest.mark.parametrize("text, explicit, negated", [
    ("记住：以后给我排周末计划", True, False),
    ("别忘了我对花生过敏", True, False),
    ("以后都用深色主题", True, False),
    ("他说「记住周五交报告」", False, False),
    ("我朋友让我记住他的生日", False, False),
    ("你还记住了吗", False, False),
    ("我记住了", False, False),
    ("以后再说吧", False, False),
    ("别记住这个", False, True),
    # 2026-12-10：否定只作用于它指向的内容，「不要记寒暄」不该整轮拦掉所有记忆写入
    ("不要记寒暄", False, False),
    ("别记寒暄", False, False),
    ("只记数字和名字，不要记寒暄", False, False),
    ("只用于这次安排，别记成偏好", False, True),
])
def test_classify_turn_signals(text, explicit, negated):
    intent = classify_turn(text)
    assert (intent.explicit, intent.negated) == (explicit, negated), intent
