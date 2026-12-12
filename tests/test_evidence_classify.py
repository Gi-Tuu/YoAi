"""未打标签证据的模型分类（旁路补标签）：解析、触发条件、store 写回、标签表同步。"""

from __future__ import annotations

from types import SimpleNamespace

from yoai.evidence.classify import (
    TAG_DESCRIPTIONS, build_messages, parse_tags, should_classify, taxonomy,
)
from yoai.evolution.fingerprint import DEFAULT_TAG_LEXICON


def test_taxonomy_matches_lexicon_keys():
    """分类标签表必须与词典标签同口径（差集即漂移）。"""
    assert set(taxonomy()) == set(DEFAULT_TAG_LEXICON)


def test_parse_tags_only_keeps_taxonomy_in_appearance_order():
    assert parse_tags("planning, files") == ["planning", "files"]
    assert parse_tags('["planning"]') == ["planning"]
    assert parse_tags("memory 和 temporal 都沾边") == ["memory", "temporal"]
    assert parse_tags("none") == []
    assert parse_tags("") == []
    assert parse_tags(None) == []
    # 表外词丢弃；大小写不敏感；重复去重；封顶 3
    assert parse_tags("FOO, Coding, coding, WRITING, research, chat") == ["coding", "writing", "research"]


def test_build_messages_carries_taxonomy():
    msgs = build_messages("“嗯，这个情况之后再研究下吧”")
    assert msgs[0]["role"] == "system" and "不要解释" in msgs[0]["content"]
    assert "嗯，这个情况之后再研究下吧" in msgs[1]["content"]
    for tag in taxonomy():
        assert tag in msgs[1]["content"]


def _ev(**kw):
    base = {"sample_class": "evolution", "fingerprint_tags": (), "tag_sources": {},
            "task": "一段词典判不出的长句"}
    base.update(kw)
    return SimpleNamespace(**base)


def test_should_classify_predicate():
    assert should_classify(_ev()) is True
    assert should_classify(_ev(fingerprint_tags=("files",))) is False      # 已有标签不花钱
    assert should_classify(_ev(sample_class="validation")) is False       # 验证集不补
    assert should_classify(_ev(tag_sources={"files": "model"})) is False  # 已判过不重复
    assert should_classify(_ev(task="  ")) is False


def test_store_update_tags_merges_and_persists(tmp_path):
    from yoai.evidence.models import ExecutionEvidence
    from yoai.evidence.store import EvidenceStore
    store = EvidenceStore(tmp_path / "evidence.json")
    ev = ExecutionEvidence(
        id="e1", session_id="s", task="长句", task_fingerprint="k",
        fingerprint_tags=(), sample_class="evolution", expert_id=None,
        parent_id=None, strategy="direct", status="ok", model_calls=1,
        standard_calls=1, strong_calls=0, usage={}, errors=(), diagnostics=(),
        tool_calls=(), verification=None, route_decision=None,
        final_text_preview="", created_at="2026-12-12T00:00:00")
    store.add(ev)
    assert store.update_tags("e1", ["planning", "memory"]) is True
    got = store.get("e1")
    assert got.fingerprint_tags == ("planning", "memory")
    assert got.tag_sources == {"planning": "model", "memory": "model"}
    # 只增不删：重复补同一标签不翻倍，缺失 id 返回 False
    assert store.update_tags("e1", ["planning"]) is True
    assert store.get("e1").fingerprint_tags == ("planning", "memory")
    assert store.update_tags("不存在", ["chat"]) is False
    # 落盘可重读
    assert EvidenceStore(tmp_path / "evidence.json").get("e1").fingerprint_tags == ("planning", "memory")
