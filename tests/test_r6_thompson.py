"""R6.2 Thompson 路由 + §4.2 同格替换 / 旧精英 retired 守护测试。

关键前提：
- YOAI_ROUTER 默认关时路由行为与旧版逐字一致；
- 同格替换只在 R3 隔离验证 improved 时发生，新节点仍只进 probation（人工批准硬条件不变）。
"""

from __future__ import annotations

import random

from yoai.evolution import (
    ExpertRouter,
    ExpertSpec,
    NodeProfile,
    RouteDecision,
    TagProfile,
    fingerprint,
    thompson_enabled,
)
from yoai.evolution.thompson import choose, sample_candidates


def _profile(node_id: str, tag: str, wins: int, losses: int, tokens: int = 1000) -> NodeProfile:
    return NodeProfile(
        node_id=node_id, name=node_id, lifecycle="active",
        tags=[TagProfile(tag=tag, wins=wins, losses=losses, median_tokens=tokens)],
    )


# --- 开关默认关 ---
def test_thompson_disabled_by_default():
    assert thompson_enabled({}) is False
    assert thompson_enabled({"YOAI_ROUTER": ""}) is False
    assert thompson_enabled({"YOAI_ROUTER": "efficient"}) is False
    assert thompson_enabled({"YOAI_ROUTER": "ts"}) is True
    assert thompson_enabled({"YOAI_ROUTER": "TS"}) is True


def test_router_default_path_unchanged_even_with_profiles(tmp_path):
    """注入 profiles 但不开开关 → 必须走旧确定性打分，逐字一致。"""
    from yoai.evolution import EvolutionArchive, ExpertRouter, fingerprint

    ar = EvolutionArchive(tmp_path / "evolution.json")
    root = ar.create_root("root", ExpertSpec(capability_tags=("root",)))
    child = ar.create_child(root.id, "有标签", ExpertSpec(capability_tags=("memory",)))
    ar.transition(child.id, "active")
    profiles = [
        _profile(root.id, "memory", 20, 0, tokens=5000),
        _profile(child.id, "memory", 0, 20, tokens=100),
    ]
    a = ExpertRouter(ar, thompson_on=False).route("记住我偏好深色主题")
    b = ExpertRouter(ar, profiles=profiles, thompson_on=False).route("记住我偏好深色主题")
    assert a == b
    assert b.router_mode == "deterministic"
    # 确定性结果由旧打分决定，与注入的后验无关（这里 root 与 child 都可能命中）
    assert b.selected_id in (root.id, child.id)


def test_route_decision_audit_fields_backward_compatible():
    d = RouteDecision("t", fingerprint("x"), "n", "name", {}, "r", False)
    blob = d.to_dict()
    assert blob["router_mode"] == "deterministic"
    assert blob["thompson_samples"] == []


# --- Thompson 采样 ---
def test_sample_candidates_prefers_high_posterior():
    profiles = [
        _profile("strong", "memory", 20, 0),   # Beta(21,1)
        _profile("weak", "memory", 0, 20),     # Beta(1,21)
    ]
    fp = fingerprint("记住我偏好深色主题")
    # 固定种子：强节点应有稳定高采样均值
    rng = random.Random(42)
    samples = sample_candidates(profiles, fp, rng=rng)
    by_id = {s.node_id: s for s in samples}
    assert by_id["strong"].posterior_mean > by_id["weak"].posterior_mean
    assert by_id["strong"].score > by_id["weak"].score


def test_sample_candidates_skips_no_evidence():
    profiles = [_profile("empty", "memory", 0, 0), _profile("have", "memory", 5, 1)]
    samples = sample_candidates(profiles, fingerprint("记住我偏好深色主题"),
                                rng=random.Random(1))
    assert [s.node_id for s in samples] == ["have"]


def test_sample_candidates_cost_penalty():
    cheap = _profile("cheap", "memory", 10, 2, tokens=100)
    expensive = _profile("expensive", "memory", 10, 2, tokens=5000)
    samples = sample_candidates([cheap, expensive], fingerprint("记住我偏好深色主题"),
                                rng=random.Random(7))
    by_id = {s.node_id: s for s in samples}
    assert by_id["expensive"].cost_penalty > by_id["cheap"].cost_penalty
    assert by_id["cheap"].score > by_id["expensive"].score


def test_choose_falls_back_when_no_samples():
    picked, fell_back, reason = choose([])
    assert picked is None and fell_back and "回退" in reason


def test_router_thompson_mode_selects_sampled_and_audits(tmp_path):
    from yoai.evolution import EvolutionArchive

    # 必须用临时档案：以前直接写 dist/output 的真实数据，每跑一次测试就往星图
    # 里塞一个重复候选，久而久之星图被同名候选淹没。
    ar = EvolutionArchive(tmp_path / "evolution.json")
    root = ar.create_root("通用根", ExpertSpec())
    child = ar.create_child(root.id, "记忆专精", ExpertSpec(capability_tags=("memory",)))
    ar.transition(child.id, "active")
    profiles = [
        _profile(ar.root.id, "memory", 2, 8),
        _profile(child.id, "memory", 20, 0),
    ]
    router = ExpertRouter(ar, profiles=profiles, thompson_on=True, rng=random.Random(42))
    d = router.route("记住我偏好深色主题")
    assert d.router_mode == "thompson"
    assert d.thompson_samples and d.selected_id in (ar.root.id, child.id)
    assert "Thompson" in d.reason


# --- 同格替换 + 旧精英 retired ---
def test_same_cell_replacement_retires_old_elite(tmp_path):
    """R3 improved + same_cell_with → 旧 active 精英 retired，新节点 probation。"""
    from yoai.evidence import FeedbackStore
    from yoai.evidence.store import EvidenceStore
    from yoai.evolution import EvolutionArchive, EvolutionReportStore, R3Promoter
    from yoai.evolution.validation import CandidateValidation

    ar = EvolutionArchive(tmp_path / "evolution.json")
    old = ar.create_root("old", ExpertSpec(capability_tags=("root",)))
    child = ar.create_child(old.id, "同格候选", ExpertSpec(
        strategy_bias=old.spec.strategy_bias,
        memory_policy="先查事件时间线",
        tool_preference="涉及时间先调 now / events_between 核对",
    ))
    # 标记与旧精英同格 + 合法变异维度（R3 guards 要求）
    child.diff["same_cell_with"] = old.id
    child.diff["dimension"] = "memory_policy,tool_preference"
    ar._save()

    validation = CandidateValidation(
        node_id=child.id, parent_id=old.id, verdict="improved",
        note="隔离验证 improved", total_samples=10,
        child_validation=6, parent_validation=6,
        report={"verdict": "improved", "note": "ok", "boundaries": [
            {"capability_tag": "temporal", "node_total": 6, "parent_total": 6,
             "node_rate": 0.9, "parent_rate": 0.5},
        ]},
    )
    # 成本守卫需要 validation 样本，构造最小证据
    store = EvidenceStore(tmp_path / "evidence.json")
    from yoai.evidence import ExecutionEvidence
    for i in range(6):
        for expert in (old.id, child.id):
            store.add(ExecutionEvidence.create(
                session_id="s", task=f"t{i}", task_fingerprint=f"f{i}",
                fingerprint_tags=("temporal",), expert_id=expert,
                status="ok", verification={"status": "verified_success"},
                sample_class="validation", usage={"total_tokens": 100},
            ))
    reports = EvolutionReportStore(tmp_path)
    decision = R3Promoter(ar, store, reports).apply(validation)

    assert decision.changed and decision.to_state == "probation"
    assert ar.get(old.id).lifecycle == "retired"
    assert decision.retired == old.id
    assert "retired" in decision.reason
    # 硬条件：新节点绝不直接 active
    assert ar.get(child.id).lifecycle == "probation"
    record = [r for r in reports.list() if r.get("kind") == "rsi_promotion"][-1]
    assert record["retired"] == old.id


def test_r3_guards_allow_new_gene_dimensions(tmp_path):
    """R6.3 新基因维度必须能晋升（否则 R6.2 没有候选可选）。"""
    from yoai.evidence import FeedbackStore
    from yoai.evidence.store import EvidenceStore
    from yoai.evolution import EvolutionArchive, EvolutionReportStore, R3Promoter
    from yoai.evolution.validation import CandidateValidation

    ar = EvolutionArchive(tmp_path / "evolution.json")
    root = ar.create_root("root", ExpertSpec())
    for dimension in ("verify", "memory_policy", "tool_preference", "verify,memory_policy"):
        child = ar.create_child(root.id, f"c-{dimension}", ExpertSpec())
        child.diff["dimension"] = dimension
        ar._save()
    validation = CandidateValidation(
        node_id="", parent_id=root.id, verdict="improved", note="ok",
        total_samples=10, child_validation=6, parent_validation=6,
        report={"verdict": "improved", "boundaries": []},
    )
    store = EvidenceStore(tmp_path / "evidence.json")
    reports = EvolutionReportStore(tmp_path)
    promoter = R3Promoter(ar, store, reports)
    for child in ar.list_nodes():
        if child.id == root.id:
            continue
        validation.node_id = child.id
        decision = promoter.apply(validation)
        assert "非法维度" not in decision.reason, (dimension, decision.reason)
