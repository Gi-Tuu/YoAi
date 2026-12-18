"""运行观察与成本中心统计（usage_stats）单元测试。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from yoai.usage_stats import build_usage_report


def _write_jsonl(path: Path, rows: list[dict | str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write((row if isinstance(row, str) else json.dumps(row, ensure_ascii=False)) + "\n")


def _seed(tmp_path: Path) -> datetime:
    now = datetime(2026, 12, 17, 12, 0, 0)
    usage = [
        {"run_id": "r1", "task_id": "t1", "session_id": "s1", "session_name": "会话一",
         "model_id": "model-a", "status": "done", "duration_ms": 2000,
         "prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500,
         "ts": "2026-12-17T10:00:00"},
        {"run_id": "r2", "task_id": "t2", "session_id": "s1", "session_name": "会话一",
         "model_id": "model-b", "status": "failed", "duration_ms": 1000,
         "prompt_tokens": 400, "completion_tokens": 100, "total_tokens": 500,
         "model_calls": 2, "tool_calls": 1, "tool_duration_ms": 300, "tool_failures": 1,
         "ts": "2026-12-17T11:00:00"},
        {"run_id": "r3", "task_id": "t3", "session_id": "s2", "session_name": "会话二",
         "model_id": "model-a", "status": "cancelled", "duration_ms": 500,
         "prompt_tokens": 100, "completion_tokens": 100, "total_tokens": 200,
         "ts": "2026-12-16T09:00:00"},
        {"run_id": "r4", "task_id": "t4", "session_id": "s3", "session_name": "旧会话",
         "model_id": "model-a", "status": "done", "duration_ms": 5000,
         "prompt_tokens": 10000, "completion_tokens": 2000, "total_tokens": 12000,
         "ts": "2026-12-07T09:00:00"},
        "{bad json",
        "",
    ]
    _write_jsonl(tmp_path / "runs" / "usage.jsonl", usage)
    audit = [
        {"ts": "2026-12-17T10:00:01", "event": "tool_call", "run_id": "r1", "tool": "shell_run"},
        {"ts": "2026-12-17T10:00:02", "event": "tool_result", "run_id": "r1", "tool": "shell_run", "status": "ok"},
        {"ts": "2026-12-17T10:00:03", "event": "tool_call", "run_id": "r1", "tool": "shell_run"},
        {"ts": "2026-12-17T10:00:04", "event": "tool_result", "run_id": "r1", "tool": "shell_run", "ok": False},
        {"ts": "2026-12-17T10:00:05", "event": "approval", "run_id": "r1", "tool": "shell_run", "decision": "deny"},
        {"ts": "2026-12-16T09:00:01", "event": "tool_call", "run_id": "r3", "tool": "file_read"},
        {"ts": "2026-12-16T09:00:02", "event": "tool_result", "run_id": "r3", "tool": "file_read", "status": "ok"},
    ]
    _write_jsonl(tmp_path / "audit" / "security.jsonl", audit)
    return now


def test_usage_report_windows_and_tool_fallback(tmp_path):
    now = _seed(tmp_path)
    report = build_usage_report(tmp_path, now=now)

    today = report["windows"]["today"]
    assert today["runs"] == 2 and today["done"] == 1 and today["failed"] == 1
    assert today["success_rate"] == pytest.approx(0.5)
    assert today["failure_rate"] == pytest.approx(0.5)
    assert today["total_tokens"] == 2000
    assert today["avg_tokens"] == 1000
    assert today["avg_duration_ms"] == 1500
    # r1 没有 tool_calls 字段 → 从审计日志补齐 2 次调用 + 1 次失败；r2 自带 1 次调用/1 次失败
    assert today["tool_calls"] == 3
    assert today["tool_failures"] == 2
    assert today["tool_duration_ms"] == 300
    assert today["model_calls"] == 2
    assert today["sessions"] == 1 and today["models"] == 2

    week = report["windows"]["7d"]
    assert week["runs"] == 3 and week["cancelled"] == 1
    assert week["decided"] == 2
    assert week["total_tokens"] == 2200
    assert week["tool_calls"] == 4  # r1 2 + r2 1 + r3 审计 1
    assert week["sessions"] == 2

    month = report["windows"]["30d"]
    assert month["runs"] == 4 and month["total_tokens"] == 14200
    assert report["windows"]["all"]["runs"] == 4

    assert len(report["daily"]) == 14
    assert report["daily"][-1]["date"] == "2026-12-17"
    heat = report["calendar"]
    assert len(heat) == 25 * 7 + 4
    assert datetime.fromisoformat(heat[0]["date"]).weekday() == 0
    assert heat[-1]["date"] == "2026-12-17"
    assert heat[0]["tokens"] == 0
    assert heat[0]["models"] == []
    assert heat[-1]["models"] == [{"label": "model-a", "tokens": 1500}, {"label": "model-b", "tokens": 500}]
    assert heat[-1]["sessions"] == [{"label": "会话一", "tokens": 2000}]
    assert [day["tokens"] for day in heat[-14:]] == [day["tokens"] for day in report["daily"]]
    assert report["daily"][-1]["tokens"] == 2000
    assert report["daily"][-2]["tokens"] == 200
    assert report["daily"][-11]["date"] == "2026-12-07"

    models = report["models"]
    assert [m["model_id"] for m in models] == ["model-a", "model-b"]
    assert models[0]["total_tokens"] == 13700
    # 会话按最近时间倒序
    sessions = report["sessions"]
    assert [s["session_id"] for s in sessions] == ["s1", "s2", "s3"]
    assert sessions[0]["session_name"] == "会话一"
    assert sessions[0]["total_tokens"] == 2000
    # 最近运行按时间倒序
    assert report["recent"][0]["run_id"] == "r2"
    assert report["recent"][0]["bucket"] == "failed"

    audit = report["audit"]
    assert audit["tool_call"] == 3 and audit["tool_result"] == 3
    assert audit["approval"] == 1 and audit["denied"] == 1
    assert audit["top_tools"][0] == {"tool": "shell_run", "calls": 2}


def test_usage_budget_states(tmp_path):
    now = _seed(tmp_path)
    off = build_usage_report(tmp_path, now=now)["budget"]
    assert off["state"] == "off" and off["remaining"] is None

    (tmp_path / "config.json").write_text(json.dumps({"usage_daily_token_budget": 2400}), encoding="utf-8")
    warn = build_usage_report(tmp_path, now=now)["budget"]
    assert warn["state"] == "warn" and warn["remaining"] == 400
    assert warn["ratio"] == pytest.approx(2000 / 2400, abs=1e-3)

    (tmp_path / "config.json").write_text(json.dumps({"usage_daily_token_budget": 1800}), encoding="utf-8")
    over = build_usage_report(tmp_path, now=now)["budget"]
    assert over["state"] == "over" and over["remaining"] == 0

    (tmp_path / "config.json").write_text(json.dumps({"usage_daily_token_budget": 10000}), encoding="utf-8")
    ok = build_usage_report(tmp_path, now=now)["budget"]
    assert ok["state"] == "ok" and ok["remaining"] == 8000


def test_usage_report_empty_dir(tmp_path):
    report = build_usage_report(tmp_path, now=datetime(2026, 12, 17, 12, 0, 0))
    assert report["windows"]["today"]["runs"] == 0
    assert report["models"] == [] and report["sessions"] == [] and report["recent"] == []
    assert report["data_files"] == {"usage_exists": False, "audit_exists": False}
    assert len(report["daily"]) == 14