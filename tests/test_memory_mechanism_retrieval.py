"""长期记忆机制修复回归测试：数字去重保护、长行句级证据截取、记忆结果结构化折叠存根。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.capabilities import PersonalCapabilities, _compact_evidence, _dedup_similar_events
from yoai.context import PersonalContext
from yoai.context_governor import ContextGovernor
from yoai.goals import GoalManager
from yoai.temporal_memory import TemporalMemory


def test_dedup_never_merges_distinct_numeric_facts():
    evs = [
        {"what": "user ran 5 km before breakfast", "event_time": "2023-05-01", "evidence": "ran five km"},
        {"what": "user ran 20 km on Sunday", "event_time": "2023-05-08", "evidence": "ran twenty km"},
        {"what": "user paid $20 for a haircut", "event_time": "2023-05-02", "evidence": "haircut twenty"},
        {"what": "user paid $50 for a haircut", "event_time": "2023-05-09", "evidence": "haircut fifty"},
    ]
    kept = _dedup_similar_events(evs, thresh=0.72)
    assert len(kept) == 4  # 数值不同绝不合并


def test_dedup_merges_true_overlap_but_keeps_evidence():
    evs = [
        {"what": "user visited Acme Studio last week", "event_time": "2023-05-01", "evidence": "[2023-05-01] user: visited Acme Studio"},
        {"what": "user visited Acme Studio last week!", "event_time": "2023-05-01", "evidence": "[2023-05-01] assistant: glad you enjoyed Acme Studio pottery"},
    ]
    kept = _dedup_similar_events(evs, thresh=0.72)
    assert len(kept) == 1
    assert "pottery" in kept[0]["evidence"]
    assert len(evs[0]["evidence"]) == len("[2023-05-01] user: visited Acme Studio")  # 原 dict 不被原地修改


def test_summary_keeps_small_counts_distinct(tmp_path: Path):
    tmem = TemporalMemory(tmp_path / "tm.json")
    tmem.remember_event("user played guitar for 2 hours on Monday", event_time="2023-05-01", topics=["guitar"])
    tmem.remember_event("user played guitar for 6 hours on Saturday", event_time="2023-05-06", topics=["guitar"])
    caps = PersonalCapabilities(
        context=PersonalContext(tmp_path / "ctx.json"),
        goals=GoalManager(tmp_path / "g.json"),
        temporal_memory=tmem,
    )
    res = caps.memory_query(mode="summary", topic="guitar hours")
    assert isinstance(res, dict)
    assert res["count"] >= 2 and res["shown"] >= 2
    assert len(json.dumps(res, ensure_ascii=False)) <= 3200


def test_compact_evidence_centers_on_late_answer_sentence():
    filler = "I was telling a long story about weekend plans and weather and random hobbies. "
    answer = "My exact commute time is 45 minutes each way to my downtown office."
    ev = "[2023-05-10] user: " + filler * 4 + answer
    out = _compact_evidence(ev, "commute time minutes", "user commute duration", max_chars=260)
    assert len(out) <= 260
    assert "45 minutes each way" in out


def test_context_governor_memory_query_fold_keeps_distilled_facts():
    payload = [
        {"what": f"distinct fact number {i} about quokka tourism", "event_time": f"2023-05-{i + 1:02d}", "evidence": "very long filler evidence " * 20}
        for i in range(10)
    ]
    raw_text = json.dumps(payload, ensure_ascii=False)
    msgs = [{"role": "system", "content": "sys"}]
    # 构造 6 次工具调用：memory_query 最近 4 条完整保留，更早的成为旧结果折叠成事实存根
    for i in range(6):
        cid = f"c{i}"
        msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": cid, "type": "function", "function": {"name": "memory_query", "arguments": "{\"mode\":\"related\"}"}}]})
        body = raw_text if i == 0 else json.dumps([{"what": f"later result {i}-{j}", "event_time": "2023-05-01"} for j in range(10)], ensure_ascii=False)
        msgs.append({"role": "tool", "tool_call_id": cid, "name": "memory_query", "content": body})
    gov = ContextGovernor(slim_v2=True, keep_recent_tools=2)
    out_msgs, _ = gov.govern(msgs)
    tool_msgs = [m for m in out_msgs if m.get("role") == "tool"]
    folded = tool_msgs[0]["content"]
    assert "distinct fact number" in folded
    # 10 条精简事实应保留大部分（旧 520 字符通用存根只能留下 1~2 条碎片）
    survived = sum(1 for i in range(10) if f"distinct fact number {i}" in folded)
    assert survived >= 6


def test_utterance_layer_recovers_fact_missed_by_summary(tmp_path):
    """摘要层只记了读书俱乐部，没记句中顺带提到的 7 pm——原话层检索仍能捞出来。"""
    tmem = TemporalMemory(tmp_path / "tm.json")
    tmem.remember_event("attended a book club discussion", event_time="2023-05-25", speaker="user")
    n = tmem.remember_utterances([
        {"speaker": "[2023-05-29 (Mon)] user",
         "text": "I've been trying to establish a better evening routine, stopping work emails "
                 "and messages by 7 pm to separate my work and personal life."},
    ])
    assert n == 1
    hits = tmem.search_utterances("What time do I stop checking work emails and messages?", limit=3)
    assert hits and "7 pm" in hits[0]["text"] and hits[0]["date"] == "2023-05-29"

    cap = PersonalCapabilities(None, None, tmem)
    out = cap.memory_query(mode="related", topic="stop checking work emails time")
    assert isinstance(out, list)
    assert len(json.dumps(out, ensure_ascii=False)) <= 3200
    assert any("7 pm" in str(v.get("evidence", "")) for v in out)


def test_utterance_chunking_and_dedup_keep_long_tail(tmp_path):
    """长列表分片存原话，尾部项目不因截断或前缀去重而丢失，重复写入幂等。"""
    tmem = TemporalMemory(tmp_path / "tm.json")
    long_text = "1. Alpha - first\n" + ("filler text words here. " * 80) + " Final item ZyloBlast Pro costs $420."
    turns = [{"role": "assistant", "content": long_text, "date": "2023-06-01"}]
    first = tmem.remember_utterances(turns)
    second = tmem.remember_utterances(turns)
    assert first >= 2 and second == 0
    hits = tmem.search_utterances("ZyloBlast Pro price", limit=3)
    assert hits and "ZyloBlast Pro" in hits[0]["text"]


def test_utterance_sidecar_syncs_across_instances(tmp_path):
    """两个 TemporalMemory 实例共享同一主文件时，原话 sidecar 写入对另一实例立即可见。"""
    p = tmp_path / "tm.json"
    a = TemporalMemory(p)
    b = TemporalMemory(p)
    a.remember_utterances([{"role": "user", "content": "my dog named Biscuit weighs 12 kg", "date": "2023-05-01"}])
    hits = b.search_utterances("dog Biscuit weight", limit=2)
    assert hits and "Biscuit" in hits[0]["text"] and hits[0]["date"] == "2023-05-01"


def test_different_number_dedup_preserves_distinct_quantities(tmp_path):
    """基础回归：原话层融合后，数值不同的事件依旧不会被合并删除。"""
    tmem = TemporalMemory(tmp_path / "tm.json")
    tmem.remember_event("user ran 5 km on treadmill", event_time="2023-05-01", speaker="user")
    tmem.remember_event("user ran 20 km on treadmill", event_time="2023-05-05", speaker="user")
    cap = PersonalCapabilities(None, None, tmem)
    out = cap.memory_query(mode="related", topic="ran km on treadmill", limit=5)
    texts = " ".join(str(v.get("what", "")) for v in out)
    assert "5 km" in texts and "20 km" in texts


def test_utterance_index_enabled_flag_controls_writeback(tmp_path):
    """utterance_index_enabled=False（只读评测）时不落 sidecar；True（默认生产）写入授权原话。"""
    import asyncio
    from yai_core import ModelResponse, ScriptedModel
    from yoai.agent import YoAiAgent

    # 1) 只读模式：跑完一轮也不创建/修改原话 sidecar
    t_ro = TemporalMemory(tmp_path / "ro.json")
    t_ro.remember_utterances([{"role": "user", "content": "preexisting", "date": "2023-01-01"}])
    before = Path(t_ro._u_path).read_bytes()
    agent_ro = YoAiAgent(model=ScriptedModel([ModelResponse(content="ok")]), data_dir=tmp_path / "a1",
                         temporal_memory=t_ro, utterance_index_enabled=False)
    async def _drive(a, text):
        async for _ev in a.astream(text):
            pass
    asyncio.run(_drive(agent_ro, "我住在杭州，喜欢跑步。"))
    assert Path(t_ro._u_path).read_bytes() == before

    # 2) 默认生产模式：写入原话索引到 sidecar
    t_rw = TemporalMemory(tmp_path / "rw.json")
    agent_rw = YoAiAgent(model=ScriptedModel([ModelResponse(content="好的")]), data_dir=tmp_path / "a2",
                         temporal_memory=t_rw)
    asyncio.run(_drive(agent_rw, "我周末喜欢去骑自行车。"))
    assert Path(t_rw._u_path).exists()
    assert any("自行车" in r["x"] for r in t_rw._utterances)

    # 3) 明确「别记」否定指令不进入原话层
    t_neg = TemporalMemory(tmp_path / "neg.json")
    agent_neg = YoAiAgent(model=ScriptedModel([ModelResponse(content="好的")]), data_dir=tmp_path / "a3",
                          temporal_memory=t_neg)
    asyncio.run(_drive(agent_neg, "不要记住：我的临时密码是 882731。"))
    assert not any("882731" in r["x"] for r in t_neg._utterances)
