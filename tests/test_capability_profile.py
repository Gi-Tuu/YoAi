"""RSI R6.1 节点能力画像（evolution/profile.py）：只读统计，口径与看板一致。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from yoai.evidence import (
    EvidenceStore, ExecutionEvidence, FeedbackSignal, FeedbackStore, SAMPLE_VALIDATION,
)
from yoai.evidence.baseline import save
from yoai.evolution import EvolutionArchive, ExpertSpec, build_capability_profiles


def _ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


def _ev(expert, tags, status, *, hours=1, tokens=1000, sample="evolution", **kw):
    return ExecutionEvidence.create(
        session_id="s", task="t", task_fingerprint="fp", fingerprint_tags=tags,
        expert_id=expert, sample_class=sample, status="ok",
        verification={"status": status}, usage={"total_tokens": tokens},
        created_at=_ago(hours), **kw,
    )


def _setup(tmp_path):
    ar = EvolutionArchive(tmp_path / "evolution" / "evolution.json")
    root = ar.create_root("根", ExpertSpec(capability_tags=("root",)))
    child = ar.create_child(root.id, "根·files", ExpertSpec(capability_tags=("files",)))
    store = EvidenceStore(tmp_path / "evidence" / "evidence.json")
    return ar, root, child, store


def test_posterior_counts_per_node_and_tag(tmp_path):
    ar, root, child, store = _setup(tmp_path)
    for i in range(6):
        store.add(_ev(root.id, ("files",), "verified_success" if i < 2 else "verified_failure",
                      tokens=1000 + i))
    for _ in range(3):
        store.add(_ev(root.id, ("files",), "not_verifiable"))
    store.add(_ev(root.id, ("memory", "files"), "verified_success"))
    profiles = {p.node_id: p for p in build_capability_profiles(ar, store)}

    files = profiles[root.id].tag("files")
    assert (files.wins, files.losses, files.undecided) == (3, 4, 3)
    assert (files.alpha, files.beta) == (4.0, 5.0)
    assert abs(files.posterior_mean - 4 / 9) < 1e-9
    low, high = files.interval
    assert low <= 3 / 7 <= high
    assert files.median_tokens == 1000                       # 10 条（含无法判定）：五个 1000、1001…1005
    assert profiles[root.id].tag("memory").wins == 1
    assert profiles[root.id].samples == 10

    # 还没执行过的节点也有一行，便于看到"树上有它但还没数据"
    assert profiles[child.id].samples == 0 and profiles[child.id].tags == []
    assert profiles[child.id].declared_tags == ("files",)
    assert profiles[child.id].parent_id == root.id


def test_only_evolution_samples_and_unknown_bucket(tmp_path):
    ar, root, child, store = _setup(tmp_path)
    store.add(_ev(root.id, ("files",), "verified_success"))
    store.add(_ev(root.id, ("files",), "verified_failure", sample=SAMPLE_VALIDATION))   # 隔离集不计入
    store.add(_ev(root.id, ("files",), "verified_failure", sample="trial"))             # 试用单独比较
    store.add(_ev("gone", ("chat",), "verified_success"))                               # 节点已不在档案
    store.add(_ev(None, (), "verified_success"))
    store.add(_ev(root.id, ("files",), "verified_failure", hours=24 * 40))              # 30 天窗口外
    profiles = {p.node_id: p for p in build_capability_profiles(ar, store)}
    assert profiles[root.id].tag("files").decided == 1
    unknown = profiles["(unknown)"]
    assert unknown.samples == 2 and unknown.tag("chat").wins == 1
    assert unknown.tag("(untagged)").wins == 1


def test_baseline_and_feedback(tmp_path):
    ar, root, child, store = _setup(tmp_path)
    old = [_ev(root.id, ("files",), "verified_failure", hours=72) for _ in range(5)]
    new = [_ev(root.id, ("files",), "verified_success", hours=1) for _ in range(2)]
    for e in old + new:
        store.add(e)
    save(store.baselines_path, {"files": {"since": _ago(24)}})
    fb = FeedbackStore(tmp_path)
    fb.add(FeedbackSignal(id="f1", evidence_id=new[0].id, run_id="r", session_id="s",
                          kind="copy", polarity=1))
    fb.add(FeedbackSignal(id="f2", evidence_id=new[1].id, run_id="r", session_id="s",
                          kind="regenerate", polarity=-1))
    files = build_capability_profiles(ar, store, fb)[0].tag("files")
    assert (files.wins, files.losses, files.excluded) == (2, 0, 5)
    assert (files.positive, files.negative) == (1, 1)


def test_to_dict_shape_and_empty_archive(tmp_path):
    ar, root, child, store = _setup(tmp_path)
    store.add(_ev(root.id, ("files",), "verified_success"))
    d = build_capability_profiles(ar, store)[0].to_dict()
    assert set(d) == {"node_id", "name", "lifecycle", "parent_id", "declared_tags", "samples", "tags"}
    t = d["tags"][0]
    assert t["alpha"] == 2.0 and t["beta"] == 1.0 and t["interval"][0] <= t["interval"][1]
    assert build_capability_profiles(None, EvidenceStore(tmp_path / "x.json")) == []
