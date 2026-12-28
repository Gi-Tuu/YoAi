"""TemporalMemory BM25 检索、原文证据句关联与 memory_query 视图裁剪测试（纯离线）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.capabilities import PersonalCapabilities, _event_view
from yoai.context import PersonalContext
from yoai.goals import GoalManager
from yoai.temporal_memory import TemporalMemory, link_evidence_to_events


def _make_tmem(tmp_path: Path, name: str = "tm.json") -> TemporalMemory:
    return TemporalMemory(tmp_path / name)


def test_bm25_prefers_rare_keyword_over_common_person(tmp_path: Path):
    m = _make_tmem(tmp_path)
    # 大量含 Caroline 的无关事件（模拟真实长期记忆里高频人名刷屏）
    for i in range(30):
        m.remember_event(f"Caroline went to work on day {i} and talked about weather", event_time=f"2023-05-{i+1:02d}", topics=["weather"])
    # 一条含稀有名词 Nicole 的事件混在中间，时间更晚
    m.remember_event('Caroline recommended the book "Becoming Nicole" to Melanie', event_time="2023-07-20", topics=["book"], evidence='Caroline: I read "Becoming Nicole" and recommended it to Melanie.')

    got = m.related_events("Caroline book Nicole", limit=5)
    assert len(got) >= 1
    assert "Becoming Nicole" in got[0]["what"] or "Becoming Nicole" in got[0].get("evidence", "")


def test_hiking_hike_morphology_match(tmp_path: Path):
    m = _make_tmem(tmp_path)
    m.remember_event("Caroline enjoyed hiking in the mountains", event_time="2023-05-08", topics=["outdoor"])
    got = m.related_events("hike Caroline", limit=5)
    assert any("hiking" in e["what"] for e in got)


def test_link_evidence_recovers_exact_words_not_in_what():
    turns = [
        {"speaker": "Melanie", "text": "What book should I read next?"},
        {"speaker": "Caroline", "text": "You should read Becoming Nicole by Amy Ellis Nutt, it was amazing! I recommended it last Tuesday."},
    ]
    events = [{"what": "Caroline recommended a book to Melanie", "event_time": "2023-05-08"}]
    link_evidence_to_events(events, turns, session_date="8 May, 2023")
    assert "evidence" in events[0]
    assert "Becoming Nicole" in events[0]["evidence"]
    assert "last Tuesday" in events[0]["evidence"]
    assert "8 May, 2023" in events[0]["evidence"]


def test_memory_query_hides_recorded_at_and_includes_evidence(tmp_path: Path):
    tmem = _make_tmem(tmp_path)
    tmem.remember_event("Caroline joined a support group", event_time="2023-05-06", topics=["support"], evidence="Caroline: I joined a support group last Friday.")
    ctx = PersonalContext(tmp_path / "ctx.json")
    goals = GoalManager(tmp_path / "goals.json")
    caps = PersonalCapabilities(context=ctx, goals=goals, temporal_memory=tmem)

    got = caps.memory_query(mode="related", topic="support group", limit=5)
    assert isinstance(got, list) and len(got) == 1
    assert "recorded_at" not in got[0]
    assert got[0]["evidence"] == "Caroline: I joined a support group last Friday."
    assert "last Friday" in _event_view(tmem._events[0])["evidence"]


def test_old_snapshot_without_evidence_still_works(tmp_path: Path):
    import json
    p = tmp_path / "old.json"
    p.write_text(json.dumps([
        {"what": "Melanie painted a sunset", "event_time": "2023-05-08", "recorded_at": "2026-01-01T00:00:00", "tag": "", "topics": ["art"], "speaker": "user"}
    ], ensure_ascii=False), encoding="utf-8")
    m = TemporalMemory(p)
    got = m.related_events("Melanie sunset", limit=5)
    assert len(got) == 1
