"""模型指纹定时监控：保存用户设定的间隔与最近运行状态（纯标准库）。

这个模块只负责持久化与时间判定，真正调用指纹探针由 runtime 的后台循环完成。
定时检测默认关闭，开启后从下一个周期开始，不会因为打开开关而立刻消耗 token。
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

STORE_VERSION = 1
MIN_INTERVAL_MINUTES = 60          # 最短 1 小时，避免误设成高频跑探针烧 token
MAX_INTERVAL_MINUTES = 30 * 24 * 60  # 最长 30 天
DEFAULT_INTERVAL_MINUTES = 24 * 60   # 默认每天一次
DEFAULT_SAMPLES = 1                  # 定时检测固定用最少采样，省 token
MAX_SAMPLES = 5

_LOCK = threading.RLock()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _path(data_dir: Path | str) -> Path:
    return Path(data_dir) / "model_fingerprint_schedule.json"


def default_schedule() -> dict[str, Any]:
    return {
        "version": STORE_VERSION,
        "enabled": False,
        "interval_minutes": DEFAULT_INTERVAL_MINUTES,
        "samples": DEFAULT_SAMPLES,
        "next_run_at": "",
        "last_run_at": "",
        "last_attempt_at": "",
        "last_ok": None,
        "last_verdict": "",
        "last_message": "",
        "last_key": "",
        "last_error": "",
        "updated_at": "",
    }


def _int_or(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clamp_interval(value: Any) -> int:
    n = _int_or(value, DEFAULT_INTERVAL_MINUTES)
    return max(MIN_INTERVAL_MINUTES, min(MAX_INTERVAL_MINUTES, n))


def _clamp_samples(value: Any) -> int:
    n = _int_or(value, DEFAULT_SAMPLES)
    return max(1, min(MAX_SAMPLES, n))


def _normalize(raw: Any) -> dict[str, Any]:
    out = default_schedule()
    if not isinstance(raw, dict):
        return out
    out["enabled"] = bool(raw.get("enabled", False))
    out["interval_minutes"] = _clamp_interval(raw.get("interval_minutes"))
    out["samples"] = _clamp_samples(raw.get("samples"))
    for key in ("next_run_at", "last_run_at", "last_attempt_at", "last_verdict",
                "last_message", "last_key", "last_error", "updated_at"):
        out[key] = str(raw.get(key, "") or "")
    last_ok = raw.get("last_ok")
    out["last_ok"] = last_ok if isinstance(last_ok, bool) else None
    return out


def _write(data_dir: Path | str, schedule: dict[str, Any]) -> None:
    path = _path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_schedule(data_dir: Path | str) -> dict[str, Any]:
    path = _path(data_dir)
    if not path.exists():
        return default_schedule()
    with _LOCK:
        try:
            return _normalize(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return default_schedule()


def set_schedule(
    data_dir: Path | str,
    patch: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """更新定时设置并返回规范化后的完整状态。

    - interval_minutes 必须明确提供，范围 60~43200 分钟；
    - 只在从未开启、修改间隔、或缺少下次时间时安排 next_run_at；
    - 启用时不会立即运行，next_run_at = now + interval，避免开启即消耗 token。
    """
    patch = patch if isinstance(patch, dict) else {}
    with _LOCK:
        current = load_schedule(data_dir)
        enabled = bool(patch.get("enabled", current["enabled"]))
        raw_interval = patch.get("interval_minutes", current["interval_minutes"])
        try:
            interval = int(raw_interval)
        except (TypeError, ValueError) as exc:
            raise ValueError("指纹定时间隔必须是整数分钟") from exc
        if interval < MIN_INTERVAL_MINUTES or interval > MAX_INTERVAL_MINUTES:
            raise ValueError(
                f"指纹定时间隔需在 {MIN_INTERVAL_MINUTES // 60} 小时到 "
                f"{MAX_INTERVAL_MINUTES // (24 * 60)} 天之间"
            )
        samples = _clamp_samples(patch.get("samples", current.get("samples", DEFAULT_SAMPLES)))
        now_dt = now or _utc_now()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        was_enabled = bool(current.get("enabled"))
        interval_changed = interval != current.get("interval_minutes")
        existing_next = _parse_iso(current.get("next_run_at"))
        next_run = ""
        if enabled:
            if not was_enabled or interval_changed or existing_next is None:
                next_run = _iso(now_dt + timedelta(minutes=interval))
            else:
                next_run = _iso(existing_next)
        current.update({
            "version": STORE_VERSION,
            "enabled": enabled,
            "interval_minutes": interval,
            "samples": samples,
            "next_run_at": next_run,
            "updated_at": _iso(now_dt),
        })
        _write(data_dir, current)
        return current


def is_due(schedule: dict[str, Any], now: datetime | None = None) -> bool:
    if not isinstance(schedule, dict) or not schedule.get("enabled"):
        return False
    next_dt = _parse_iso(schedule.get("next_run_at"))
    if next_dt is None:
        return False
    now_dt = now or _utc_now()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    return now_dt.astimezone(timezone.utc) >= next_dt


def record_run(
    data_dir: Path | str,
    result: dict[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """记录一次定时检测结果，并按间隔安排下一次。失败也推进 next_run_at，避免连续重试烧 token。"""
    result = result if isinstance(result, dict) else {}
    with _LOCK:
        current = load_schedule(data_dir)
        now_dt = now or _utc_now()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        now_dt = now_dt.astimezone(timezone.utc)
        ok = bool(result.get("ok"))
        comparison = result.get("comparison") if isinstance(result.get("comparison"), dict) else {}
        verdict = str(comparison.get("verdict") or ("" if ok else "error"))
        message = str(result.get("message") or ("" if ok else "指纹检测失败"))
        current.update({
            "last_attempt_at": _iso(now_dt),
            "last_run_at": _iso(now_dt) if ok else current.get("last_run_at", ""),
            "last_ok": ok,
            "last_verdict": verdict,
            "last_message": message[:300],
            "last_key": str(result.get("key") or ""),
            "last_error": str(result.get("error") or "")[:300] if not ok else "",
            "next_run_at": (
                _iso(now_dt + timedelta(minutes=int(current.get("interval_minutes") or DEFAULT_INTERVAL_MINUTES)))
                if current.get("enabled") else ""
            ),
            "updated_at": _iso(now_dt),
        })
        _write(data_dir, current)
        return current


def should_alert(result: dict[str, Any]) -> bool:
    """哪些定时结果需要提醒用户：失败，或对比判定出现 notice / suspicious。"""
    if not isinstance(result, dict):
        return False
    if not result.get("ok"):
        return True
    comparison = result.get("comparison") if isinstance(result.get("comparison"), dict) else {}
    return str(comparison.get("verdict") or "") in ("notice", "suspicious")


def schedule_message(schedule: dict[str, Any]) -> str:
    """生成给用户的中文状态文案（供 runtime ack 使用）。"""
    if not schedule.get("enabled"):
        return "已关闭定时指纹检测"
    minutes = int(schedule.get("interval_minutes") or DEFAULT_INTERVAL_MINUTES)
    if minutes % (24 * 60) == 0:
        label = f"每 {minutes // (24 * 60)} 天"
    elif minutes % 60 == 0:
        label = f"每 {minutes // 60} 小时"
    else:
        label = f"每 {minutes} 分钟"
    nxt = str(schedule.get("next_run_at") or "")
    return f"已开启定时指纹检测：{label}一次" + (f"，下次 {nxt}" if nxt else "")