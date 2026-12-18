"""模型指纹定时监控：默认关闭、自定义间隔校验、到点判定与运行记录。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from yoai import model_fingerprint_schedule as sched


NOW = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)


def test_default_schedule_is_disabled_and_does_not_run(tmp_path: Path):
    current = sched.load_schedule(tmp_path)
    assert current["enabled"] is False
    assert current["interval_minutes"] == 24 * 60
    assert current["samples"] == 1
    assert current["next_run_at"] == ""
    assert sched.is_due(current, NOW) is False
    assert not (tmp_path / "model_fingerprint_schedule.json").exists()


def test_enable_schedules_next_period_without_immediate_run(tmp_path: Path):
    saved = sched.set_schedule(tmp_path, {
        "enabled": True, "interval_minutes": 6 * 60, "samples": 1,
    }, now=NOW)
    assert saved["enabled"] is True
    assert saved["interval_minutes"] == 360
    assert saved["next_run_at"] == "2026-12-18T16:00:00Z"
    # 开启后不会立刻触发，必须等到下一周期
    assert sched.is_due(saved, NOW) is False
    assert sched.is_due(saved, NOW + timedelta(hours=5, minutes=59)) is False
    assert sched.is_due(saved, NOW + timedelta(hours=6)) is True


def test_same_interval_keeps_next_run_but_changing_interval_reschedules(tmp_path: Path):
    first = sched.set_schedule(tmp_path, {"enabled": True, "interval_minutes": 360}, now=NOW)
    later = NOW + timedelta(hours=1)
    same = sched.set_schedule(tmp_path, {"enabled": True, "interval_minutes": 360}, now=later)
    assert same["next_run_at"] == first["next_run_at"]
    changed = sched.set_schedule(tmp_path, {"enabled": True, "interval_minutes": 24 * 60}, now=later)
    assert changed["next_run_at"] == "2026-12-19T11:00:00Z"


def test_disable_clears_next_run_and_invalid_interval_rejected(tmp_path: Path):
    sched.set_schedule(tmp_path, {"enabled": True, "interval_minutes": 60}, now=NOW)
    off = sched.set_schedule(tmp_path, {"enabled": False, "interval_minutes": 60}, now=NOW)
    assert off["enabled"] is False
    assert off["next_run_at"] == ""
    assert sched.is_due(off, NOW + timedelta(days=2)) is False
    with pytest.raises(ValueError):
        sched.set_schedule(tmp_path, {"enabled": True, "interval_minutes": 59}, now=NOW)
    with pytest.raises(ValueError):
        sched.set_schedule(tmp_path, {"enabled": True, "interval_minutes": 31 * 24 * 60}, now=NOW)


def test_record_run_updates_status_and_advances_next_even_on_failure(tmp_path: Path):
    sched.set_schedule(tmp_path, {"enabled": True, "interval_minutes": 120}, now=NOW)
    due_at = NOW + timedelta(hours=2)
    ok_result = {
        "ok": True, "key": "provider:p1",
        "message": "指纹测量完成：8/8 通过，与基线一致",
        "comparison": {"verdict": "stable", "reasons": []},
    }
    after_ok = sched.record_run(tmp_path, ok_result, now=due_at)
    assert after_ok["last_ok"] is True
    assert after_ok["last_verdict"] == "stable"
    assert after_ok["last_attempt_at"] == "2026-12-18T12:00:00Z"
    assert after_ok["next_run_at"] == "2026-12-18T14:00:00Z"
    assert sched.should_alert(ok_result) is False
    assert sched.should_alert({**ok_result, "comparison": {"verdict": "suspicious"}}) is True

    fail_at = due_at + timedelta(hours=2)
    fail_result = {"ok": False, "key": "", "message": "指纹测量失败：HTTP 500", "error": "HTTP 500"}
    after_fail = sched.record_run(tmp_path, fail_result, now=fail_at)
    assert after_fail["last_ok"] is False
    assert after_fail["last_verdict"] == "error"
    assert after_fail["last_error"] == "HTTP 500"
    assert after_fail["next_run_at"] == "2026-12-18T16:00:00Z"
    assert sched.should_alert(fail_result) is True


def test_corrupt_schedule_file_falls_back_to_default(tmp_path: Path):
    (tmp_path / "model_fingerprint_schedule.json").write_text("{broken", encoding="utf-8")
    assert sched.load_schedule(tmp_path)["enabled"] is False