"""IM 指令 → 定时任务定义（纯解析，不碰 I/O / 网络）。

支持在 Telegram 等双向消息通道里直接创建定时任务：
    /schedule daily 09:00 汇总今天的目标
    /schedule every 30m 检查服务状态
    /schedule cron 30 9 * * 1-5 整理本周工作
    /schedule once 2026-12-20 09:00 提醒我交作业
    /schedule weekly 一,三,五@08:30 做计划
"""

from __future__ import annotations

import re

from yoai.scheduler.models import MIN_INTERVAL_S, SchedulerError, Trigger
from yoai.scheduler.tools import parse_local_time, parse_weekdays

USAGE = (
    "用法：/schedule <规则> <任务内容>\n"
    "· /schedule daily 09:00 任务内容\n"
    "· /schedule every 30m 任务内容（最小 5m）\n"
    "· /schedule cron 30 9 * * 1-5 任务内容\n"
    "· /schedule once 2026-12-20 09:00 任务内容\n"
    "· /schedule weekly 一,三,五@08:30 任务内容"
)

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_EVERY = re.compile(r"^(\d+(?:\.\d+)?)(s|m|h|分钟|分|小时|时)?$", re.IGNORECASE)


def _split_prompt(tokens: list[str], index: int) -> str:
    prompt = " ".join(tokens[index:]).strip()
    if not prompt:
        raise SchedulerError("缺少任务内容\n" + USAGE)
    return prompt


def parse_schedule_command(text: str) -> tuple[Trigger, str]:
    """解析 /schedule 后面的参数部分；返回 (Trigger, prompt)。"""
    raw = str(text or "").strip()
    if not raw:
        raise SchedulerError(USAGE)
    parts = raw.split()
    kind = parts[0].lower()

    if kind in ("daily", "everyday"):
        if len(parts) < 3 or not _HHMM.match(parts[1]):
            raise SchedulerError("daily 格式：/schedule daily HH:MM 任务内容")
        return Trigger(kind="daily", time=parts[1]), _split_prompt(parts, 2)

    if kind in ("every", "interval"):
        if len(parts) < 3:
            raise SchedulerError("every 格式：/schedule every 30m 任务内容")
        match = _EVERY.match(parts[1])
        if not match:
            raise SchedulerError("间隔写法：30m / 2h / 30分钟")
        value = float(match.group(1))
        unit = (match.group(2) or "m").lower()
        seconds = value * (3600 if unit in ("h", "小时", "时") else 60)
        if int(seconds) < MIN_INTERVAL_S:
            raise SchedulerError(f"间隔不能小于 {MIN_INTERVAL_S // 60} 分钟")
        return Trigger(kind="interval", every_s=int(seconds)), _split_prompt(parts, 2)

    if kind == "cron":
        if len(parts) < 7:
            raise SchedulerError("cron 格式：/schedule cron 30 9 * * 1-5 任务内容")
        expr = " ".join(parts[1:6])
        return Trigger(kind="cron", expr=expr), _split_prompt(parts, 6)

    if kind == "once":
        if len(parts) < 4:
            raise SchedulerError("once 格式：/schedule once 2026-12-20 09:00 任务内容")
        dt = parse_local_time(f"{parts[1]} {parts[2]}")
        return Trigger(kind="once", at=dt.isoformat(timespec="seconds")), _split_prompt(parts, 3)

    if kind == "weekly":
        if len(parts) < 3:
            raise SchedulerError("weekly 格式：/schedule weekly 一,三,五@08:30 任务内容")
        if "@" in parts[1]:
            days_raw, _, time_raw = parts[1].partition("@")
            prompt_from = 2
        else:
            if len(parts) < 4:
                raise SchedulerError("weekly 格式：/schedule weekly 一,三,五 08:30 任务内容")
            days_raw, time_raw = parts[1], parts[2]
            prompt_from = 3
        if not _HHMM.match(time_raw):
            raise SchedulerError("weekly 的时刻格式应为 HH:MM")
        days = parse_weekdays(days_raw)
        return Trigger(kind="weekly", weekdays=days, time=time_raw), _split_prompt(parts, prompt_from)

    raise SchedulerError("未知规则：%s\n%s" % (kind, USAGE))


def job_name_from_prompt(prompt: str) -> str:
    line = " ".join(str(prompt or "").split())
    return (line[:20] + "…") if len(line) > 20 else (line or "IM 定时任务")