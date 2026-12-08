"""统一成功口径（evidence/outcome.py）：无法判定的样本不进分母。离线，不依赖 Core。"""

from __future__ import annotations

from yoai.evidence import (
    BenchmarkLab,
    EvidenceStore,
    ExecutionEvidence,
    FeedbackStore,
    SAMPLE_VALIDATION,
    build_boundary_report,
)
from yoai.evidence.outcome import FAILURE, SUCCESS, UNDECIDED, outcome, tally


def _ev(status="ok", verification=None, errors=(), tags=("memory",), **kw):
    return ExecutionEvidence.create(
        session_id="s", task="t", task_fingerprint="fp", fingerprint_tags=tags,
        status=status, verification=verification, errors=errors, **kw,
    )


def test_outcome_rules():
    assert outcome(_ev(verification={"status": "verified_success"})) == SUCCESS
    assert outcome(_ev(verification={"status": "verified_failure"})) == FAILURE
    assert outcome(_ev(verification={"status": "partial"})) == FAILURE       # 保守：没完全确认
    assert outcome(_ev(verification={"status": "unknown"})) == FAILURE
    assert outcome(_ev(verification={"status": "not_verifiable"})) == UNDECIDED
    assert outcome(_ev(verification={"status": "not_verifiable"},
                       errors=({"stage": "model", "error": "超时"},))) == FAILURE
    assert outcome(_ev(status="error", verification={"status": "verified_success"})) == FAILURE
    assert outcome(_ev()) == SUCCESS                                        # 没有验收：没错误算成功
    assert outcome(_ev(errors=({"stage": "x"},))) == FAILURE
    assert outcome({"status": "ok", "verification": {"status": "not_verifiable"}}) == UNDECIDED


def test_tally_counts_decided_only():
    items = [_ev(verification={"status": "verified_success"}),
             _ev(verification={"status": "not_verifiable"}),
             _ev(verification={"status": "verified_failure"})]
    assert tally(items) == (1, 2, 1)


def test_boundary_excludes_undecided_from_rate_and_sample_threshold(tmp_path):
    store, fb = EvidenceStore(tmp_path / "e.json"), FeedbackStore(tmp_path)
    for i in range(20):
        store.add(_ev(verification={"status": "verified_success" if i < 15 else "verified_failure"}))
    for _ in range(30):                                   # 30 条纯聊天
        store.add(_ev(verification={"status": "not_verifiable"}))
    report = build_boundary_report(store, fb)
    assert report.total == 50 and report.decided == 20 and report.undecided == 30
    assert report.success == 15 and abs(report.success_rate - 0.75) < 1e-9   # 旧口径会是 30%
    row = next(r for r in report.rows if r.tag == "memory")
    assert (row.total, row.decided, row.undecided) == (50, 20, 30)
    assert row.sample_enough is True
    assert row.success_ci[0] <= row.success_rate <= row.success_ci[1]
    d = report.to_dict()
    assert d["decided"] == 20 and d["rows"][0]["undecided"] == 30


def test_boundary_only_undecided_is_insufficient_not_zero_percent(tmp_path):
    store, fb = EvidenceStore(tmp_path / "e.json"), FeedbackStore(tmp_path)
    for _ in range(25):
        store.add(_ev(verification={"status": "not_verifiable"}, tags=("chat",)))
    row = build_boundary_report(store, fb).rows[0]
    assert row.status == "insufficient" and row.decided == 0 and row.success_rate == 0.0


def test_benchmark_ignores_undecided_validation_samples(tmp_path):
    store = EvidenceStore(tmp_path / "e.json")
    for _ in range(3):
        store.add(_ev(sample_class=SAMPLE_VALIDATION, expert_id="cand",
                      verification={"status": "verified_success"}))
        store.add(_ev(sample_class=SAMPLE_VALIDATION, expert_id="parent",
                      verification={"status": "verified_success"}))
    for _ in range(5):                                    # 不该把候选拖成"退化"
        store.add(_ev(sample_class=SAMPLE_VALIDATION, expert_id="cand",
                      verification={"status": "not_verifiable"}))
    report = BenchmarkLab(store, min_samples=3).evaluate("cand", "parent")
    assert report.total_samples == 3
    assert report.verdict != "regression"
    assert report.boundaries[0].node_rate == 1.0
