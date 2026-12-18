"""运行用量与成本统计（只读 usage.jsonl / security.jsonl，纯标准库）。

数据来源：
- ``<data_dir>/runs/usage.jsonl``：runtime 每轮结束追加一行，含 token、状态、耗时、
  模型、会话等；新版本还记录 model_calls / tool_calls / tool_duration_ms。
- ``<data_dir>/audit/security.jsonl``：工具调用/结果/审批审计；旧版 usage 记录
  没有工具字段时，用这里的 run_id 聚合补齐工具调用次数与失败数。

只做本地聚合，不访问网络，不写 usage 记录；预算写在 config.json 的
``usage_daily_token_budget``（字段由 runtime 保存）。
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

_DONE_STATES = {"done", "success", "ok", "completed", "succeeded"}
_FAIL_STATES = {"failed", "timeout", "error"}
_CANCEL_STATES = {"cancelled", "canceled"}
_OK_TOOL_STATES = {"", "ok", "success", "done", "completed", "succeeded", "cached"}


def _parse_ts(raw: Any) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        try:
            dt = datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        return out
    return out


def _int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _audit_summary(data_dir: Path) -> tuple[dict[str, dict[str, int]], list[dict[str, Any]]]:
    """按 run_id 聚合审计事件，并返回带解析时间的原始记录。"""
    by_run: dict[str, dict[str, int]] = defaultdict(
        lambda: {"tool_calls": 0, "tool_failures": 0})
    parsed: list[dict[str, Any]] = []
    for rec in _read_jsonl(data_dir / "audit" / "security.jsonl"):
        dt = _parse_ts(rec.get("ts"))
        if dt is None:
            continue
        item = {"dt": dt, "event": str(rec.get("event") or ""), "raw": rec}
        parsed.append(item)
        run_id = str(rec.get("run_id") or "")
        if rec.get("event") == "tool_call":
            if run_id:
                by_run[run_id]["tool_calls"] += 1
        elif rec.get("event") == "tool_result":
            status = str(rec.get("status") or "").strip().lower()
            if not status and rec.get("ok") is False:
                status = "error"
            if run_id and status not in _OK_TOOL_STATES:
                by_run[run_id]["tool_failures"] += 1
    return by_run, parsed


def _normalize_record(rec: dict[str, Any], audit_by_run: dict[str, dict[str, int]]) -> dict[str, Any]:
    dt = _parse_ts(rec.get("ts"))
    run_id = str(rec.get("run_id") or "")
    status = str(rec.get("status") or "").strip().lower()
    prompt_tokens = _int(rec.get("prompt_tokens"))
    completion_tokens = _int(rec.get("completion_tokens"))
    total_tokens = _int(rec.get("total_tokens"))
    if total_tokens == 0 and (prompt_tokens or completion_tokens):
        total_tokens = prompt_tokens + completion_tokens
    audit_tools = audit_by_run.get(run_id) or {}
    if "tool_calls" in rec:
        tool_calls = _int(rec.get("tool_calls"))
    else:
        tool_calls = audit_tools.get("tool_calls", 0)
    if "tool_failures" in rec:
        tool_failures = _int(rec.get("tool_failures"))
    else:
        tool_failures = audit_tools.get("tool_failures", 0)
    out = {
        "run_id": run_id,
        "task_id": str(rec.get("task_id") or ""),
        "session_id": str(rec.get("session_id") or ""),
        "session_name": str(rec.get("session_name") or ""),
        "model_id": str(rec.get("model_id") or "未知模型"),
        "status": status,
        "ts": str(rec.get("ts") or ""),
        "dt": dt,
        "date": dt.date().isoformat() if dt else "",
        "duration_ms": _int(rec.get("duration_ms")),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "model_calls": _int(rec.get("model_calls")),
        "tool_calls": tool_calls,
        "tool_duration_ms": _int(rec.get("tool_duration_ms")),
        "tool_failures": tool_failures,
        "final_chars": _int(rec.get("final_chars")),
    }
    if status in _DONE_STATES:
        out["bucket"] = "done"
    elif status in _FAIL_STATES:
        out["bucket"] = "failed"
    elif status in _CANCEL_STATES:
        out["bucket"] = "cancelled"
    else:
        out["bucket"] = "failed" if status else "cancelled"
    return out


def _empty_summary() -> dict[str, Any]:
    return {
        "runs": 0, "done": 0, "failed": 0, "timeout": 0, "cancelled": 0,
        "decided": 0, "success_rate": 0.0, "failure_rate": 0.0,
        "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
        "avg_tokens": 0, "total_duration_ms": 0, "avg_duration_ms": 0,
        "model_calls": 0, "tool_calls": 0, "tool_duration_ms": 0,
        "avg_tool_duration_ms": 0, "tool_failures": 0,
        "sessions": 0, "models": 0,
    }


def _summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    s = _empty_summary()
    if not records:
        return s
    sessions: set[str] = set()
    models: set[str] = set()
    timed_runs = 0
    timed_tools = 0
    for r in records:
        s["runs"] += 1
        bucket = r["bucket"]
        if bucket == "done":
            s["done"] += 1
        elif bucket == "failed":
            s["failed"] += 1
            if r["status"] == "timeout":
                s["timeout"] += 1
        elif bucket == "cancelled":
            s["cancelled"] += 1
        s["prompt_tokens"] += r["prompt_tokens"]
        s["completion_tokens"] += r["completion_tokens"]
        s["total_tokens"] += r["total_tokens"]
        s["model_calls"] += r["model_calls"]
        s["tool_calls"] += r["tool_calls"]
        s["tool_duration_ms"] += r["tool_duration_ms"]
        s["tool_failures"] += r["tool_failures"]
        if r["duration_ms"] > 0:
            s["total_duration_ms"] += r["duration_ms"]
            timed_runs += 1
        if r["tool_calls"] > 0 or r["tool_duration_ms"] > 0:
            timed_tools += 1
        if r["session_id"]:
            sessions.add(r["session_id"])
        if r["model_id"]:
            models.add(r["model_id"])
    s["decided"] = s["done"] + s["failed"]
    if s["decided"]:
        s["success_rate"] = round(s["done"] / s["decided"], 4)
        s["failure_rate"] = round(s["failed"] / s["decided"], 4)
    s["avg_tokens"] = round(s["total_tokens"] / s["runs"]) if s["runs"] else 0
    s["avg_duration_ms"] = round(s["total_duration_ms"] / timed_runs) if timed_runs else 0
    s["avg_tool_duration_ms"] = (
        round(s["tool_duration_ms"] / s["tool_calls"]) if s["tool_calls"] else 0)
    s["sessions"] = len(sessions)
    s["models"] = len(models)
    return s


def _window(records: list[dict[str, Any]], today: date, days: int | None) -> list[dict[str, Any]]:
    if days is None:
        return records
    start = today - timedelta(days=days - 1)
    return [r for r in records if r["date"] and r["date"] >= start.isoformat()]


def _heat_parts(items: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    """每日按模型或会话聚合，只发送前四项和其余合计，不发送任务正文。"""
    totals: dict[str, int] = defaultdict(int)
    labels: dict[str, str] = {}
    for item in items:
        group = item[key]
        totals[group] += item["total_tokens"]
        labels[group] = group if key == "model_id" else (item["session_name"] or group[:12] or "未知会话")
    ordered = sorted(totals, key=lambda k: (-totals[k], k))
    parts = [{"label": labels[k][:80], "tokens": totals[k]} for k in ordered[:4]]
    if len(ordered) > 4:
        parts.append({"label": f"其他 {len(ordered) - 4} 项", "tokens": sum(totals[k] for k in ordered[4:])})
    return parts


def _daily_series(records: list[dict[str, Any]], today: date, days: int = 14) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        if r["date"]:
            buckets[r["date"]].append(r)
    out: list[dict[str, Any]] = []
    for offset in range(days - 1, -1, -1):
        day = (today - timedelta(days=offset)).isoformat()
        items = buckets.get(day, [])
        s = _summarize(items)
        out.append({
            "date": day,
            "models": _heat_parts(items, "model_id"),
            "sessions": _heat_parts(items, "session_id"),
            "runs": s["runs"],
            "failed": s["failed"],
            "tokens": s["total_tokens"],
            "prompt_tokens": s["prompt_tokens"],
            "completion_tokens": s["completion_tokens"],
            "tool_calls": s["tool_calls"],
            "tool_duration_ms": s["tool_duration_ms"],
            "duration_ms": s["total_duration_ms"],
            "model_calls": s["model_calls"],
        })
    return out


def _model_rows(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        grouped[r["model_id"] or "未知模型"].append(r)
    rows: list[dict[str, Any]] = []
    for model_id, items in grouped.items():
        s = _summarize(items)
        rows.append({
            "model_id": model_id,
            "runs": s["runs"],
            "done": s["done"],
            "failed": s["failed"],
            "prompt_tokens": s["prompt_tokens"],
            "completion_tokens": s["completion_tokens"],
            "total_tokens": s["total_tokens"],
            "avg_duration_ms": s["avg_duration_ms"],
            "tool_calls": s["tool_calls"],
            "last_at": max((r["ts"] for r in items), default=""),
        })
    rows.sort(key=lambda row: (-row["total_tokens"], -row["runs"], row["model_id"]))
    return rows


def _session_rows(records: list[dict[str, Any]], limit: int = 12) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in records:
        sid = r["session_id"] or "unknown"
        grouped[sid].append(r)
    rows: list[dict[str, Any]] = []
    for session_id, items in grouped.items():
        s = _summarize(items)
        name = next((r["session_name"] for r in reversed(items) if r["session_name"]), "")
        rows.append({
            "session_id": session_id,
            "session_name": name,
            "runs": s["runs"],
            "done": s["done"],
            "failed": s["failed"],
            "prompt_tokens": s["prompt_tokens"],
            "completion_tokens": s["completion_tokens"],
            "total_tokens": s["total_tokens"],
            "total_duration_ms": s["total_duration_ms"],
            "avg_duration_ms": s["avg_duration_ms"],
            "tool_calls": s["tool_calls"],
            "last_at": max((r["ts"] for r in items), default=""),
        })
    rows.sort(key=lambda row: row["last_at"], reverse=True)
    return rows[:limit]


def _recent_rows(records: list[dict[str, Any]], limit: int = 20) -> list[dict[str, Any]]:
    ordered = sorted(records, key=lambda r: r["ts"], reverse=True)[:limit]
    return [{
        "run_id": r["run_id"],
        "session_id": r["session_id"],
        "session_name": r["session_name"],
        "model_id": r["model_id"],
        "status": r["status"],
        "bucket": r["bucket"],
        "ts": r["ts"],
        "duration_ms": r["duration_ms"],
        "prompt_tokens": r["prompt_tokens"],
        "completion_tokens": r["completion_tokens"],
        "total_tokens": r["total_tokens"],
        "model_calls": r["model_calls"],
        "tool_calls": r["tool_calls"],
        "tool_duration_ms": r["tool_duration_ms"],
        "tool_failures": r["tool_failures"],
    } for r in ordered]


def _audit_stats(audit: list[dict[str, Any]], cutoff: date) -> dict[str, Any]:
    events: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    approvals = 0
    denied = 0
    for item in audit:
        if item["dt"].date() < cutoff:
            continue
        event = item["event"]
        events[event] += 1
        raw = item["raw"]
        if event == "tool_call":
            tool = str(raw.get("tool") or "").strip()
            if tool:
                tools[tool] += 1
        elif event == "approval":
            approvals += 1
            decision = str(raw.get("decision") or "").strip().lower()
            if decision in {"deny", "denied", "reject", "rejected", "block", "blocked", "false", "no"}:
                denied += 1
    return {
        "window_days": 7,
        "events": dict(events),
        "tool_call": events.get("tool_call", 0),
        "tool_result": events.get("tool_result", 0),
        "approval": approvals,
        "denied": denied,
        "top_tools": [{"tool": name, "calls": count}
                      for name, count in tools.most_common(8)],
    }


def _budget(data_dir: Path, used_today: int) -> dict[str, Any]:
    limit = 0
    try:
        from yoai.user_config import UserConfig
        raw = UserConfig(data_dir).load().get("usage_daily_token_budget")
        limit = _int(raw)
    except Exception:  # noqa: BLE001 - 读取配置失败不能挡住统计页
        limit = 0
    if limit <= 0:
        return {
            "daily_token_limit": 0, "used_today": used_today, "remaining": None,
            "ratio": 0.0, "state": "off",
        }
    ratio = used_today / limit
    if ratio >= 1.0:
        state = "over"
    elif ratio >= 0.8:
        state = "warn"
    else:
        state = "ok"
    return {
        "daily_token_limit": limit,
        "used_today": used_today,
        "remaining": max(0, limit - used_today),
        "ratio": round(ratio, 4),
        "state": state,
    }


def build_usage_report(data_dir: Path | str, *, now: datetime | None = None) -> dict[str, Any]:
    """聚合本地用量记录，返回给「用量与成本」页面的完整报告。"""
    base = Path(data_dir)
    now_dt = now or datetime.now()
    today = now_dt.date()
    audit_by_run, audit = _audit_summary(base)
    raw_records = _read_jsonl(base / "runs" / "usage.jsonl")
    records = [_normalize_record(rec, audit_by_run) for rec in raw_records]
    # 时间升序便于最近记录/会话取最后值
    records_sorted = sorted(records, key=lambda r: r["ts"])
    today_records = _window(records_sorted, today, 1)
    week_records = _window(records_sorted, today, 7)
    month_records = _window(records_sorted, today, 30)
    # 从 25 周前的周一至今天；未来日期不补零，原 daily 契约仍为 14 天。
    calendar = _daily_series(records_sorted, today, 25 * 7 + today.weekday() + 1)
    report = {
        "generated_at": now_dt.strftime("%Y-%m-%dT%H:%M:%S"),
        "windows": {
            "today": _summarize(today_records),
            "7d": _summarize(week_records),
            "30d": _summarize(month_records),
            "all": _summarize(records_sorted),
        },
        "daily": [{k: v for k, v in day.items() if k not in ("models", "sessions")} for day in calendar[-14:]],
        "calendar": [{k: day[k] for k in ("date", "tokens", "runs", "tool_calls", "models", "sessions")}
                     for day in calendar],
        "models": _model_rows(month_records),
        "sessions": _session_rows(month_records),
        "recent": _recent_rows(records_sorted),
        "audit": _audit_stats(audit, today - timedelta(days=6)),
        "budget": _budget(base, _summarize(today_records)["total_tokens"]),
        "data_files": {
            "usage_exists": (base / "runs" / "usage.jsonl").exists(),
            "audit_exists": (base / "audit" / "security.jsonl").exists(),
        },
    }
    return report