"""R6.3 基因维度 / 差异化判据 / 规则表变异守护测试。

前提：旧档案（无基因字段）能原样加载、行为不变；工具只偏好不删除。
"""

from __future__ import annotations

import json
from pathlib import Path

from yoai.evidence.boundary import BoundaryRow
from yoai.evolution import (
    DESCRIPTOR_DIMS,
    MAX_MUTATION_DIMS,
    MIN_DISTINCT_DIMS,
    ExpertNode,
    ExpertRouter,
    ExpertSpec,
    behavior_descriptor,
    distinct_dims,
    is_distinct,
    mutation_dims,
    mutate_for_tag,
)
from yoai.evolution.models import ExpertNode as Node


def _node(spec: ExpertSpec, node_id: str = "n", parent_id: str | None = None) -> ExpertNode:
    return Node.create("test", 1, spec, parent_id=parent_id)


# --- 旧档案兼容（第一前提）---
def test_old_archive_loads_without_gene_fields(tmp_path):
    """没有基因字段的旧档案必须原样加载，路由行为不变。"""
    old = {
        "next_version": 2,
        "nodes": {
            "2be19f58dc": {
                "id": "2be19f58dc", "name": "通用根", "version": 1,
                "parent_id": None, "lifecycle": "active",
                "spec": {
                    "tools": [], "strategy_bias": "", "prompt_suffix": "",
                    "model_tier": "standard", "budget": None, "capability_tags": [],
                },
                "diff": {}, "dependencies": {}, "evidence": [],
                "created_at": "2026-11-21T09:37:14+00:00",
                "updated_at": "2026-11-21T09:37:14+00:00",
            }
        },
        "root_id": "2be19f58dc",
    }
    path = tmp_path / "evolution.json"
    path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")

    from yoai.evolution import EvolutionArchive
    ar = EvolutionArchive(path)
    assert ar.root.id == "2be19f58dc"
    s = ar.root.spec
    assert s.tools == () and s.strategy_bias == "" and s.model_tier == "standard"
    # 基因字段取缺省，不报错、不改变旧语义
    assert s.method == "" and s.tool_preference == ""
    assert s.verify == "off" and s.memory_policy == ""
    d = ExpertRouter(ar).route("记住我偏好深色主题")
    assert d.selected_id == ar.root.id


def test_real_archive_loads(tmp_path):
    """真实进化树档案（dist/output）能加载且根节点不变。"""
    real = Path(__file__).resolve().parents[1] / "dist" / "output" / "evolution" / "evolution.json"
    if not real.exists():
        return  # 干净检出没有真实数据，不算失败
    from yoai.evolution import EvolutionArchive
    ar = EvolutionArchive(real)
    assert ar.root is not None and ar.root.id == "2be19f58dc"
    assert ar.root.spec.verify == "off"


# --- 行为描述子与差异化判据 ---
def test_descriptor_has_five_dims():
    spec = ExpertSpec(
        strategy_bias="react", verify="self_check", memory_policy="先查事实",
        model_tier="strong", tool_preference="涉及时间先调 now / events_between 核对",
    )
    d = behavior_descriptor(spec)
    assert len(d) == len(DESCRIPTOR_DIMS) == 5
    assert d[0] == "react" and d[1] == "self_check" and d[2] == "先查事实"
    assert d[3] == "strong" and d[4] == "events_between"


def test_distinct_dims_counts_differences():
    a = ExpertSpec(strategy_bias="react", verify="self_check", memory_policy="先查事实")
    b = ExpertSpec(strategy_bias="react", verify="self_check", memory_policy="")
    assert distinct_dims(a, b) == ["memory_policy"]


def test_is_distinct_rejects_same_cell_with_parent():
    parent = _node(ExpertSpec(strategy_bias="react", verify="self_check"))
    # 只改 method：描述子 0 维不同 → 同质拒绝
    candidate = ExpertSpec(strategy_bias="react", verify="self_check", method="换个说法")
    ok, why = is_distinct(candidate, parent, [])
    assert not ok and "同质" in why


def test_is_distinct_rejects_same_cell_with_sibling():
    parent = _node(ExpertSpec(), parent_id="p")
    sibling = _node(ExpertSpec(strategy_bias="plan", verify="self_check"), node_id="s", parent_id="p")
    candidate = ExpertSpec(strategy_bias="plan", verify="self_check", memory_policy="先查事实")
    ok, why = is_distinct(candidate, parent, [sibling])
    assert not ok and "兄弟" in why


def test_is_distinct_accepts_two_dims():
    parent = _node(ExpertSpec())
    candidate = ExpertSpec(memory_policy="先查事件时间线", verify="self_check")
    ok, _ = is_distinct(candidate, parent, [])
    assert ok


# --- 规则表变异：≤2 维、工具只偏好不删除 ---
def test_rule_mutation_max_two_dims():
    parent = ExpertSpec(tools=("list_facts",))
    for tag in ("temporal", "files", "memory", "chat", "coding", "research", "planning", "unknown"):
        child, diff, reason = mutate_for_tag(parent, tag)
        dims = mutation_dims(parent, child)
        assert len(dims) <= MAX_MUTATION_DIMS, (tag, dims)
        assert child.tools == parent.tools, (tag, "工具白名单被改动")
        assert len(distinct_dims(parent, child)) >= MIN_DISTINCT_DIMS, (tag, "描述子不足 2 维")


def test_rule_mutation_tool_preference_not_whitelist():
    parent = ExpertSpec(tools=("list_facts",))
    child, diff, reason = mutate_for_tag(parent, "temporal")
    assert "events_between" in child.tool_preference
    assert "events_between" not in child.tools
    assert "tools" not in diff.get("dimensions", [])


def test_rule_mutation_reason_is_auditable():
    parent = ExpertSpec()
    child, diff, reason = mutate_for_tag(parent, "files", cause="能力归因")
    assert diff["tag"] == "files" and diff["cause"] == "能力归因"
    assert "工具只偏好不删除" in reason
    assert all(k in ("strategy_bias", "method", "tool_preference", "verify", "memory_policy", "model_tier")
               for k in diff["dimensions"])


def test_rule_mutation_skips_unchanged_dims():
    parent = ExpertSpec(verify="self_check", memory_policy="先查事实")
    child, diff, reason = mutate_for_tag(parent, "memory")
    # 父已经带 memory 规则的两维 → 换兜底规则；仍不得动 tools
    assert child.tools == parent.tools
    assert len(mutation_dims(parent, child)) <= MAX_MUTATION_DIMS


# --- trigger 拒绝同质候选并写报告 ---
def test_trigger_marks_same_cell_candidate_for_r3(tmp_path):
    """R6.2 §4.2 后半：与兄弟同格 → 生成候选并标记 same_cell_with，替换交给 R3 隔离验证。

    R6.3 的"同格拒绝"只针对**与父同格**（无意义微调）；与兄弟同格是新格子竞争者，
    由 R3 验证显著更好才让旧精英 retired。
    """
    from yoai.evidence import Attribution, EvidenceStore, ExecutionEvidence, FeedbackStore, build_boundary_report
    from yoai.evolution import EvolutionArchive, EvolutionReportStore, TriggerEngine

    ev = EvidenceStore(tmp_path / "evidence.json")
    fb = FeedbackStore(tmp_path)
    ar = EvolutionArchive(tmp_path / "evolution" / "evolution.json")
    root = ar.create_root("root", ExpertSpec(tools=("list_facts",), capability_tags=("root",)))
    brother = ar.create_child(root.id, "已占格", ExpertSpec(
        tools=("list_facts",), memory_policy="先查事件时间线",
        tool_preference="涉及时间先调 now / events_between 核对",
    ))
    from yoai.evidence import FeedbackSignal
    for i in range(20):
        ok = i < 12
        e = ExecutionEvidence.create(
            session_id="s1", task=f"任务{i}", task_fingerprint=f"fp{i}",
            fingerprint_tags=("temporal",), expert_id=root.id,
            status="ok" if ok else "error",
            verification={"status": "verified_success" if ok else "verified_failure"},
            tool_calls=("events_between",), usage={"total_tokens": 1000},
        )
        ev.add(e)
        ev.add_attribution(Attribution(evidence_id=e.id, cause="capability",
                                       confidence=0.8, reason="测试能力归因"))
        if i < 5:
            fb.add(FeedbackSignal(
                id=f"f{i}", evidence_id=e.id, run_id=f"r{i}", session_id="s1",
                kind="regenerate", polarity=-1, task_fingerprint=f"fp{i}",
                fingerprint_tags=("temporal",),
            ))
    reports = EvolutionReportStore(tmp_path)
    before = len(ar.list_nodes())
    decisions = TriggerEngine(ar, ev, reports).evaluate(build_boundary_report(ev, fb))
    temporal = next(d for d in decisions if d.tag == "temporal")
    assert temporal.created and temporal.node_id
    node = ar.get(temporal.node_id)
    assert node.diff.get("same_cell_with") == brother.id
    assert "同格" in temporal.reason and "R3" in temporal.reason
    assert len(ar.list_nodes()) == before + 1  # 候选已生成，但仍是 candidate
