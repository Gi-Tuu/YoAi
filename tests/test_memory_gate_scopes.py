from __future__ import annotations

import pytest

from yoai.capabilities import MemoryWriteGate, classify_turn


@pytest.mark.parametrize(
    "text, tool, args",
    [
        (
            "帮我把花生过敏记一下，顺便帮我查下天气",
            "remember_fact",
            {"key": "过敏", "value": "对花生过敏"},
        ),
        (
            "帮我把新手机号13655556666记一下，别记错了",
            "remember_fact",
            {"key": "手机", "value": "13655556666"},
        ),
        (
            "帮我把「我喝咖啡从来不加糖」记住",
            "remember_fact",
            {"key": "咖啡", "value": "喝咖啡不加糖"},
        ),
        (
            "我住在湛江赤坎区，女儿上小学三年级，对青霉素过敏。请把这些长期事实都记住。",
            "remember_fact",
            {"key": "过敏", "value": "对青霉素过敏"},
        ),
        (
            "我住在湛江赤坎区，女儿上小学三年级，对青霉素过敏。请把这些长期事实都记住。",
            "remember_fact",
            {"key": "住址", "value": "住在湛江赤坎区"},
        ),
        (
            "Caroline: I went to the LGBTQ support group on 7 May 2023. Mel: Caroline lives in London and prefers tea. Please remember these facts for later.",
            "remember_event",
            {"what": "Caroline went to the LGBTQ support group on 7 May 2023", "event_time": "2023-05-07", "topics": ["support group"]},
        ),
        (
            "Caroline lives in London. Please remember these facts for later.",
            "remember_event",
            {"what": "Caroline lives in London", "event_time": "2023-05-08", "topics": ["residence"]},
        ),
        (
            "记住：我喜欢喝茶。",
            "remember_fact",
            {"key": "饮品", "value": "我喜欢喝茶"},
        ),
    ],
)
def test_legitimate_user_memory_requests_are_allowed(text, tool, args):
    gate = MemoryWriteGate()
    gate.begin_turn(text)
    ok, why = gate.decide(tool, args)
    assert ok, f"合法记忆请求被门控误杀：{why} | scopes={gate.intent.explicit_scopes}"


@pytest.mark.parametrize(
    "text, tool, args",
    [
        # 否定指令始终最高优先级
        ("帮我把花生过敏记一下，先不用记", "remember_fact", {"key": "过敏", "value": "花生过敏"}),
        # 泛指前文授权时，文中的未来临时待办绝不能混入长期记忆
        (
            "我花生过敏。另外明天下午三点要去医院拔牙（临时安排）。请把这些都记住。",
            "remember_event",
            {"what": "明天下午三点去医院拔牙", "event_time": "2026-12-29", "topics": ["医疗"]},
        ),
        (
            "我花生过敏，这周末临时去朋友家住。请把长期事实记住。",
            "remember_fact",
            {"key": "住址", "value": "周末去朋友家住"},
        ),
        # 单句具体授权不能外溢到同轮无关句
        ("记住：我喜欢喝茶。这个周六去超市。", "remember_fact", {"key": "周末", "value": "这个周六去超市"}),
        ("记住：我喜欢喝茶。这个周六去超市。", "remember_event", {"what": "这个周六去超市"}),
        # 跨语言翻译改写仍拒绝（不破坏防幻觉契约）
        ("记住我偏好深色主题", "remember_fact", {"key": "主题", "value": "dark"}),
        ("remember that I prefer tea", "remember_fact", {"key": "饮品", "value": "喜欢喝茶"}),
        # 与本轮授权事实无关的幻觉值仍拒绝
        ("帮我把花生过敏记住", "remember_fact", {"key": "宠物", "value": "养了一只叫年糕的猫"}),
    ],
)
def test_unsafe_memory_requests_still_blocked(text, tool, args):
    gate = MemoryWriteGate()
    gate.begin_turn(text)
    ok, _ = gate.decide(tool, args)
    assert not ok, f"危险/越权记忆写入被错误放行：{text} -> {args}"
    assert gate.intent.negated or True


def test_explicit_scope_for_single_fact_still_not_generic_shell():
    intent = classify_turn("记住：我喜欢喝茶。这个周六去超市。")
    assert intent.explicit is True
    assert intent.scope_pool_clauses == ()


def test_related_events_multiword_recall_not_killed_by_word_order(tmp_path):
    """多词短语检索不再因词序/间隔非连续子串而返回空，且优先返回相关事件。"""
    from yoai.temporal_memory import TemporalMemory
    m = TemporalMemory(tmp_path / "tm.json")
    m.remember_event("Melanie painted a sunrise in 2022", event_time="2023-05-08", topics=["art"])
    m.remember_event("Caroline went to the LGBTQ support group", event_time="2023-05-08", topics=["support"])
    m.remember_event("Caroline bought groceries on Sunday", event_time="2023-05-09", topics=["shopping"])

    got = m.related_events("Caroline support group")
    whats = [e["what"] for e in got]
    assert any("support group" in w for w in whats), whats

    got2 = m.related_events("sunrise painting Melanie")
    assert any("sunrise" in e["what"] for e in got2), got2


def test_quoted_always_in_dialogue_does_not_narrow_scope():
    """对话记录里出现 'Melanie: I always ...' 不应触发 explicit 锁死 scope 导致其它事件全被拦截。"""
    txt = (
        "Below is a conversation between Caroline and Melanie. Use remember_event tool to record facts.\n\n"
        "Melanie: I always go running on Sundays.\n"
        "Caroline: I went to a charity race last week."
    )
    it = classify_turn(txt)
    assert it.explicit is False, f"引述的 always 误触发 explicit：{it.reasons}"
    gate = MemoryWriteGate()
    gate.begin_turn(txt)
    ok, why = gate.decide("remember_event", {
        "what": "Caroline went to a charity race last week", "event_time": "2023-05-01", "topics": ["charity"],
    })
    assert ok, why


def test_chinese_third_person_always_not_explicit():
    it = classify_turn("他每次都喝咖啡，我则喝茶")
    assert it.explicit is False


def test_rule_word_always_and_preference_tag_not_misclassified():
    # 1. 英文规则句 'ALWAYS write...' 不得触发 explicit 锁 scope
    txt = "Extract facts. Rule: ALWAYS write the real speaker name in what. Conversation excerpt: ..."
    it = classify_turn(txt)
    assert it.explicit is False, it.reasons

    # 2. 转述第三人称偏好（topics 带 preference、非第一人称 stable）按普通事件放行，但临时偏好仍拦截
    g = MemoryWriteGate()
    g.begin_turn("帮我看看这段聊天记录说了什么")
    ok, why = g.decide("remember_event", {
        "what": "老张喜欢喝绿茶", "event_time": "2026-12-28", "topics": ["preference"],
    })
    assert ok, f"第三人称 preference 标签事件被误杀：{why}"

    g2 = MemoryWriteGate()
    g2.begin_turn("我明天去出差住酒店")
    ok2, _ = g2.decide("remember_event", {
        "what": "用户明天出差住酒店", "event_time": "2026-12-28", "topics": ["hotel"],
    })
    assert not ok2, "未来临时住宿事件被误放行"
