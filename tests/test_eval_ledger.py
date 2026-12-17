"""评测账本与回归门禁。"""
from __future__ import annotations

import json

from yoai.eval_ledger import compare_to_baseline, save_baseline, summarize, write_report


def _report(tasks, *, meta=None):
    return summarize("offline", "test", tasks, meta=meta)


def test_summary_computes_score_failures_and_tokens():
    r = _report([
        {"name": "a", "ok": True, "secs": 1.2, "tokens": 100},
        {"name": "b", "ok": False, "secs": 2.0, "tokens": 50, "detail": "boom", "error": "trace"},
    ])
    assert r["passed"] == 1 and r["total"] == 2 and r["score"] == 0.5
    assert r["tokens"] == 150 and r["secs"] == 3.2
    assert r["failures"] == [{"name": "b", "detail": "boom", "error": "trace"}]


def test_explicit_accuracy_overrides_pass_ratio():
    r = _report([{"name": "longmemeval", "ok": True}], meta={"score": 0.7321})
    assert r["score"] == 0.7321


def test_write_report_updates_latest(tmp_path):
    r = _report([{"name": "a", "ok": True}])
    path = write_report(r, tmp_path / "registry")
    assert path.exists()
    latest = tmp_path / "registry" / "latest-offline-test.json"
    assert latest.exists() and json.loads(latest.read_text(encoding="utf-8"))["score"] == 1.0


def test_compare_detects_score_drop_and_task_regression(tmp_path):
    base = _report([
        {"name": "a", "ok": True},
        {"name": "b", "ok": True},
        {"name": "c", "ok": False},
    ])
    bp = save_baseline(base, tmp_path / "baseline.json")
    assert bp.exists()

    same = _report([
        {"name": "a", "ok": True},
        {"name": "b", "ok": True},
        {"name": "c", "ok": False},
    ])
    assert compare_to_baseline(same, base)["ok"] is True

    worse = _report([
        {"name": "a", "ok": True},
        {"name": "b", "ok": False},
        {"name": "c", "ok": False},
    ])
    diff = compare_to_baseline(worse, base)
    assert diff["ok"] is False
    assert any("总分下降" in x for x in diff["regressions"])
    assert any("任务回归：b" in x for x in diff["regressions"])


def test_new_failures_or_missing_tasks_rank_regression():
    base = _report([{"name": "a", "ok": True}, {"name": "b", "ok": True}])
    worse = _report([{"name": "a", "ok": True}])
    diff = compare_to_baseline(worse, base)
    assert diff["ok"] is False
    assert any("任务缺失：b" in x for x in diff["regressions"])