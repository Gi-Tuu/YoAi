"""统一评测入口（harness 套件）的离线单测。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import eval_suite  # noqa: E402


def test_harness_and_offline_targets_exist():
    for rel in eval_suite.OFFLINE_TARGETS + eval_suite.HARNESS_TARGETS:
        assert (ROOT / rel).exists(), rel
    assert "tests/test_tool_resilience.py" in eval_suite.HARNESS_TARGETS
    assert "tests/test_disclosure_bench.py" in eval_suite.HARNESS_TARGETS
    assert "tests/test_verify_repair.py" in eval_suite.HARNESS_TARGETS
    assert "tests/test_self_check.py" in eval_suite.HARNESS_TARGETS
    assert "tests/test_core_lock.py" in eval_suite.HARNESS_TARGETS
    assert "tests/test_task_board.py" in eval_suite.HARNESS_TARGETS


def test_run_pytest_targets_parses_passed_count(monkeypatch):
    def fake_run(cmd, **kwargs):
        assert "-m" in cmd and "pytest" in cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="8 passed in 0.10s\n", stderr="")

    monkeypatch.setattr(eval_suite, "_run", fake_run)
    report = eval_suite._run_pytest_targets(
        "harness", "harness-offline", ["tests/test_tool_resilience.py"])
    assert report["suite"] == "harness"
    assert report["model"] == "harness-offline"
    assert report["passed"] == 1 and report["total"] == 1
    assert report["score"] == 1.0
    assert "8 passed" in report["tasks"][0]["detail"]


def test_run_pytest_targets_marks_failure_and_missing(monkeypatch):
    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="1 failed, 2 passed\n", stderr="boom")

    monkeypatch.setattr(eval_suite, "_run", fake_run)
    report = eval_suite._run_pytest_targets(
        "harness", "harness-offline", ["tests/test_tool_resilience.py", "tests/no_such_file.py"])
    assert report["passed"] == 0 and report["total"] == 2
    assert report["score"] == 0.0
    assert {t["name"] for t in report["failures"]} == {
        "test_tool_resilience", "tests/no_such_file.py"}


def test_run_disclosure_parses_summary_and_meta(monkeypatch):
    import json

    def fake_run(cmd, **kwargs):
        out = Path(cmd[cmd.index("--json-out") + 1])
        out.write_text(json.dumps({
            "elapsed_s": 1.2,
            "rows": [
                {"task": "web_search",
                 "full": {"ok": True, "error": ""},
                 "disclosure": {"ok": True, "error": ""}},
                {"task": "run_tests",
                 "full": {"ok": True, "error": ""},
                 "disclosure": {"ok": False, "error": "wrong tool: shell_run"}},
            ],
            "summary": {
                "full": {"accuracy": 1.0, "schema_count": 47, "schema_chars": 50000},
                "disclosure": {"accuracy": 0.5, "schema_count": 24, "schema_chars": 25000},
                "schema_reduction": {"schema_chars_ratio": 0.5},
                "recommend_default_on": True,
            },
        }, ensure_ascii=False), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(eval_suite, "_run", fake_run)

    class _Args:
        model = "fake-small"
        data_dir = "D:/x/data"
        only = ""

    report = eval_suite.run_disclosure(_Args())
    assert report["suite"] == "disclosure"
    assert report["passed"] == 1 and report["total"] == 2
    assert report["meta"]["recommend_default_on"] is True
    assert report["meta"]["schema_reduction"]["schema_chars_ratio"] == 0.5