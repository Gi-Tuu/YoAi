"""业务任务触发规则：手动 / 定时 / 事件。

复用调度器的 Trigger 模型、cron/daily/weekly/once 计算与事件命名，但不把业务任务
塞进 scheduler 的 jobs.json：业务任务仍然只存在业务任务中心里，调度器只作为
时间计算与事件来源的复用层。触发状态（下次时间、最近结果、跳过原因）保存在
``task.trigger`` 内，随任务原子落盘。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from yoai.business.models import BusinessError

BUSINESS_TRIGGER_KINDS = ("manual", "schedule", "event")
EVENT_NAMES = (
    "app_started",
    "goal_created",
    "goal_status_changed",
    "goal_stale",
    "business_task_completed",
    "business_task_failed",
    "business_task_waiting_approval",
    "im_message",
)
EVENT_LABELS = {
    "app_started": "应用启动时",
    "goal_created": "新建目标时",
    "goal_status_changed": "目标状态变化时",
    "goal_stale": "目标停滞时",
    "business_task_completed": "业务任务完成时",
    "business_task_failed": "业务任务失败时",
    "business_task_waiting_approval": "业务任务待确认时",
    "im_message": "收到 IM 消息时",
}
MISFIRE_POLICIES = ("run_once", "skip")
_IM_FILTER_KEYS = ("platform", "chat_type", "chat_id", "contains")
_RUNTIME_KEYS = (
    "next_fire_at", "last_fired_at", "last_result", "last_error",
    "last_skip_at", "last_skip_reason", "last_source",
)
_SCHEDULE_SEED_KEYS = ("at", "every_s", "time", "weekdays", "expr", "event", "params", "tz")


def _clean_scalar(value: Any, *, limit: int = 200) -> Any:
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return value
    text = " ".join(str(value or "").split())
    if len(text) > limit:
        raise BusinessError(f"触发条件过长（最多 {limit} 字）")
    return text


def clean_params(raw: Any, *, event: str) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise BusinessError("事件触发条件必须是键值对象")
    out: dict[str, Any] = {}
    for key, value in list(raw.items())[:16]:
        name = str(key or "").strip()
        if not name or len(name) > 60:
            raise BusinessError("事件条件字段名不合法")
        if isinstance(value, (dict, list, tuple)):
            raise BusinessError(f"事件条件「{name}」只能是文本或数字")
        clean = _clean_scalar(value)
        if event == "im_message" and name not in _IM_FILTER_KEYS:
            raise BusinessError(f"IM 事件不认识条件「{name}」（支持 platform / chat_type / chat_id / contains）")
        if name == "contains" and not str(clean).strip():
            raise BusinessError("关键词不能为空")
        if name == "days":
            try:
                days = float(clean)
            except (TypeError, ValueError) as exc:
                raise BusinessError("停滞天数必须是数字") from exc
            if days < 1:
                raise BusinessError("目标停滞天数至少为 1")
            clean = int(days) if days.is_integer() else days
            if event == "goal_stale":
                out[name] = clean
                continue
        if str(clean).strip() == "":
            continue
        out[name] = clean
    if event == "goal_stale" and "days" not in out:
        out["days"] = 3
    return out


def _runtime_from(raw: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in _RUNTIME_KEYS:
        value = raw.get(key)
        if isinstance(value, str) and value:
            out[key] = value[:300]
    return out


def clean_trigger(raw: Any) -> dict[str, Any]:
    """校验并规范化业务任务 trigger（不计算 next_fire_at，留给 host 按当前时间处理）。"""
    if not isinstance(raw, dict):
        return {"kind": "manual"}
    kind = str(raw.get("kind") or "manual").strip()
    if kind not in BUSINESS_TRIGGER_KINDS:
        raise BusinessError(f"未知触发方式：{kind}（支持手动 / 定时 / 事件）")

    if kind == "manual":
        return {"kind": "manual"}

    if kind == "schedule":
        from yoai.scheduler.models import SchedulerError, Trigger
        from yoai.scheduler.triggers import describe

        schedule_raw = raw.get("schedule")
        if not isinstance(schedule_raw, dict):
            schedule_raw = {k: raw[k] for k in _SCHEDULE_SEED_KEYS if k in raw}
        if not isinstance(schedule_raw, dict) or not schedule_raw:
            raise BusinessError("定时触发需要配置执行频率")
        try:
            trigger = Trigger.from_dict(schedule_raw)
            trigger.validate()
            text = describe(trigger)
        except SchedulerError as exc:
            raise BusinessError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise BusinessError(f"定时触发配置不合法：{exc}") from exc
        if trigger.kind == "event":
            raise BusinessError("定时触发不能选择 event 类型，请改用事件触发")
        misfire = str(raw.get("misfire") or "run_once")
        if misfire not in MISFIRE_POLICIES:
            raise BusinessError("未知错过补偿策略")
        out: dict[str, Any] = {
            "kind": "schedule",
            "enabled": bool(raw.get("enabled", True)),
            "schedule": trigger.to_dict(),
            "misfire": misfire,
            "schedule_text": text,
        }
        out.update(_runtime_from(raw))
        return out

    # event
    event = str(raw.get("event") or "").strip()
    if event not in EVENT_NAMES:
        raise BusinessError(f"未知事件：{event or '（空）'}")
    params = clean_params(raw.get("params"), event=event)
    out = {
        "kind": "event",
        "enabled": bool(raw.get("enabled", True)),
        "event": event,
        "params": params,
        "event_text": describe_event(event, params),
    }
    out.update(_runtime_from(raw))
    return out


def describe_event(event: str, params: dict[str, Any] | None = None) -> str:
    label = EVENT_LABELS.get(event, event)
    parts: list[str] = []
    for key, value in (params or {}).items():
        if key == "contains":
            parts.append(f"包含「{value}」")
        elif key == "days" and event == "goal_stale":
            continue
        elif key == "platform":
            parts.append(f"平台 {value}")
        elif key == "chat_type":
            parts.append("私聊" if str(value) == "private" else "群聊")
        elif key == "task_id":
            parts.append(f"任务 {value}")
        elif key == "template_id":
            parts.append(f"模板 {value}")
        elif key == "status":
            parts.append(f"状态 {value}")
        else:
            parts.append(f"{key}={value}")
    return label + (f"（{' · '.join(parts)}）" if parts else "")


def describe_trigger(trigger: Any) -> str:
    if not isinstance(trigger, dict):
        return "手动 / 智能体调用"
    kind = str(trigger.get("kind") or "manual")
    if kind == "manual":
        return "手动 / 智能体调用"
    if kind == "schedule":
        text = str(trigger.get("schedule_text") or "")
        if not text:
            try:
                from yoai.scheduler.models import Trigger
                from yoai.scheduler.triggers import describe
                text = describe(Trigger.from_dict(trigger.get("schedule") or {}))
            except Exception:  # noqa: BLE001
                text = "定时"
        state = "" if trigger.get("enabled", True) else "（已暂停）"
        return f"定时 · {text}{state}"
    if kind == "event":
        event = str(trigger.get("event") or "")
        params = trigger.get("params") if isinstance(trigger.get("params"), dict) else {}
        text = str(trigger.get("event_text") or describe_event(event, params))
        state = "" if trigger.get("enabled", True) else "（已暂停）"
        return f"事件 · {text}{state}"
    return kind


def _scalar_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return str(a).strip().lower() == str(b).strip().lower()
    if a == b:
        return True
    return str(a).strip() == str(b).strip()


def event_matches(trigger: dict[str, Any], payload: dict[str, Any]) -> bool:
    params = trigger.get("params") if isinstance(trigger.get("params"), dict) else {}
    for key, expected in params.items():
        if key == "contains":
            needle = str(expected or "").strip().lower()
            haystack = str(payload.get("text") or "")
            if not needle or needle not in haystack.lower():
                return False
            continue
        if not _scalar_equal(payload.get(key, ""), expected):
            return False
    return True


def compute_next_fire(trigger: dict[str, Any], now: datetime) -> str:
    """按 scheduler 规则计算下一次触发时间；一次性过去时间视为配置错误。"""
    from yoai.scheduler.models import SchedulerError, Trigger, to_iso
    from yoai.scheduler.triggers import next_fire_time

    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    try:
        parsed = Trigger.from_dict(trigger.get("schedule") or {})
        parsed.validate()
        nxt = next_fire_time(parsed, now)
    except SchedulerError as exc:
        raise BusinessError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise BusinessError(f"计算下次触发时间失败：{exc}") from exc
    if nxt is None:
        if parsed.kind == "once":
            raise BusinessError("一次性触发时间必须晚于当前时间")
        return ""
    return to_iso(nxt)


def prepare_schedule_trigger(trigger: dict[str, Any], *, now: datetime,
                             previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """保存/启动时刷新 schedule trigger 的 next_fire_at，保留未变化的排期。"""
    if trigger.get("kind") != "schedule":
        return trigger
    out = dict(trigger)
    if not out.get("enabled", True):
        out["next_fire_at"] = ""
        return out
    prev = previous if isinstance(previous, dict) else {}
    same_schedule = (
        prev.get("kind") == "schedule"
        and prev.get("enabled", True) == out.get("enabled", True)
        and prev.get("schedule") == out.get("schedule")
        and bool(prev.get("next_fire_at"))
    )
    if same_schedule:
        out["next_fire_at"] = str(prev.get("next_fire_at") or "")
        return out
    out["next_fire_at"] = compute_next_fire(out, now)
    out["last_error"] = ""
    return out


def next_after_fire(trigger: dict[str, Any], now: datetime) -> str:
    """触发后推进到下一次；一次性任务返回空字符串。"""
    from yoai.scheduler.models import Trigger, to_iso
    from yoai.scheduler.triggers import next_fire_time

    try:
        parsed = Trigger.from_dict(trigger.get("schedule") or {})
        nxt = next_fire_time(parsed, now)
    except Exception:  # noqa: BLE001
        return ""
    return to_iso(nxt) if nxt is not None else ""