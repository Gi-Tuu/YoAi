"""R4 元策略守护测试：版本化、受界提案、人工批准。"""

from __future__ import annotations

from yoai.evolution import EvolutionReportStore, MetaEvolution, MetaPolicyStore


def test_meta_policy_propose_and_approve(tmp_path):
    reports = EvolutionReportStore(tmp_path)
    store = MetaPolicyStore(tmp_path)
    evolution = MetaEvolution(store, reports)

    assert evolution.status()["active"]["version"] == 1
    assert evolution.propose()["created"] is False

    for i in range(3):
        reports.add({"id": f"val-{i}", "kind": "rsi_validation",
                     "verdict": "improved", "created_at": "2026-11-26T00:00:00Z"})
    proposal = evolution.propose()
    assert proposal["created"] is True
    assert proposal["policy"]["version"] == 2
    assert proposal["policy"]["parent_id"] == "meta-v1"
    assert proposal["policy"]["min_trial_samples"] < 20

    approved = evolution.approve(2, "tester")
    assert approved.version == 2
    assert evolution.status()["active"]["version"] == 2
    assert any(r.get("kind") == "rsi_meta_approve" for r in reports.list())


def test_meta_policy_bounds_and_approval_required(tmp_path):
    reports = EvolutionReportStore(tmp_path)
    store = MetaPolicyStore(tmp_path)
    evolution = MetaEvolution(store, reports)
    for i in range(4):
        reports.add({"id": f"rollback-{i}", "kind": "rsi_rollback",
                     "created_at": "2026-11-26T00:00:00Z"})
    reports.add({"id": "promo", "kind": "r3_promotion",
                 "created_at": "2026-11-26T00:00:00Z"})
    proposal = evolution.propose()
    assert proposal["created"] is True
    policy = proposal["policy"]
    assert policy["weak_gap"] <= 0.25
    assert policy["cost_ratio"] >= 1.0
    assert policy["weak_rework"] >= 0.10
    assert store.active().version == 1   # 提案不自动生效


def test_meta_store_keeps_good_lines_and_does_not_overwrite_bad_file(tmp_path):
    """2026-12-10：坏行不应清空已加载策略，也不应被 v1 覆盖原文件。"""
    import json
    root = tmp_path / "evolution"
    root.mkdir(parents=True, exist_ok=True)
    path = root / "meta_policies.jsonl"
    good1 = {"version": 1, "reason": "good-one"}
    good2 = {"version": 2, "reason": "good-two", "parent_id": "meta-v1"}
    # 第1行好、第2行坏 JSON、第3行好
    path.write_text(
        json.dumps(good1, ensure_ascii=False) + "\n"
        + "{broken json line\n"
        + json.dumps(good2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    before = path.read_text(encoding="utf-8")
    store = MetaPolicyStore(tmp_path)
    versions = {p.version for p in store._policies}
    assert 1 in versions and 2 in versions, "坏行不应清空其它已加载策略"
    assert path.read_text(encoding="utf-8") == before, "不得覆盖含坏行的原文件"


def test_meta_store_all_bad_file_not_overwritten(tmp_path):
    """全坏行时内存回退 v1，但原文件不被覆盖。"""
    root = tmp_path / "evolution"
    root.mkdir(parents=True, exist_ok=True)
    path = root / "meta_policies.jsonl"
    path.write_text("not-json\n{bad\n", encoding="utf-8")
    store = MetaPolicyStore(tmp_path)
    assert [p.version for p in store._policies] == [1]
    assert path.read_text(encoding="utf-8") == "not-json\n{bad\n"


def test_meta_store_keeps_good_lines_and_does_not_overwrite_bad_file(tmp_path):
    """2026-12-10：坏行不应清空已加载策略，也不应被 v1 覆盖原文件。"""
    import json
    root = tmp_path / "evolution"
    root.mkdir(parents=True, exist_ok=True)
    path = root / "meta_policies.jsonl"
    good1 = {"version": 1, "reason": "good-one"}
    good2 = {"version": 2, "reason": "good-two", "parent_id": "meta-v1"}
    # 第1行好、第2行坏 JSON、第3行好
    path.write_text(
        json.dumps(good1, ensure_ascii=False) + "\n"
        + "{broken json line\n"
        + json.dumps(good2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    before = path.read_text(encoding="utf-8")
    store = MetaPolicyStore(tmp_path)
    versions = {p.version for p in store._policies}
    assert 1 in versions and 2 in versions, "坏行不应清空其它已加载策略"
    assert path.read_text(encoding="utf-8") == before, "不得覆盖含坏行的原文件"


def test_meta_store_all_bad_file_not_overwritten(tmp_path):
    """全坏行时内存回退 v1，但原文件不被覆盖。"""
    root = tmp_path / "evolution"
    root.mkdir(parents=True, exist_ok=True)
    path = root / "meta_policies.jsonl"
    path.write_text("not-json\n{bad\n", encoding="utf-8")
    store = MetaPolicyStore(tmp_path)
    assert [p.version for p in store._policies] == [1]
    assert path.read_text(encoding="utf-8") == "not-json\n{bad\n"
