"""线上守望告警收敛：平时绝对安静、异常去重防刷屏、恢复自动报平安。

与定时任务引擎解耦的纯逻辑状态机，便于单元测试与跨任务复用。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Callable

_FAILURE_STATES = ("failed", "timeout", "interrupted")


@dataclass
class WatchDecision:
    push: bool
    kind: str            # alert / error / recover / ""
    text: str


def watch_fingerprint(text: str) -> str:
    """告警正文归一化指纹：抹掉时间/状态数字/URL 参数，避免同一故障换个时间戳就被当成新告警。"""
    s = str(text or "").lower()
    s = re.sub(r"https?://\S+", lambda m: m.group(0).split("?")[0], s)
    s = re.sub(r"\d+", "#", s)
    s = re.sub(r"[\s\W_]+", "", s, flags=re.UNICODE)
    return s[:120]


class WatchTracker:
    """按 job_id 记录当前告警指纹与最近一次推送时间。"""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._states: dict[str, dict[str, Any]] = {}

    def evaluate(
        self,
        job_id: str,
        job_name: str,
        state: str,
        summary: str,
        quiet: bool,
        cooldown_s: int = 1800,
        now: float | None = None,
    ) -> WatchDecision:
        ts = self._clock() if now is None else now
        cooldown = max(60, int(cooldown_s or 1800))
        name = (job_name or "线上守望").strip()
        clean_summary = (summary or "").strip()

        if state == "skipped":
            return WatchDecision(False, "", "")

        st = self._states.get(job_id) or {}

        # 正常且模型明确回复 NO_REPLY / quiet：平时完全不推；若之前在告警，补一条恢复通知
        if quiet:
            if st.get("alerting"):
                self._states.pop(job_id, None)
                return WatchDecision(
                    True, "recover",
                    f"✅ 守望已恢复「{name}」\n刚刚盯的对象恢复正常了，这一轮不会再打扰你。",
                )
            return WatchDecision(False, "", "")

        if state in _FAILURE_STATES:
            fp = f"runfail:{state}"
            title = f"❌ 守望任务失败「{name}」"
            detail = clean_summary[:600]
        else:
            fp = watch_fingerprint(clean_summary)
            title = f"🚨 线上守望告警「{name}」"
            detail = clean_summary[:600]

        last_fp = st.get("fp")
        last_ts = float(st.get("ts") or 0.0)
        if st.get("alerting") and last_fp and last_fp == fp and (ts - last_ts) < cooldown:
            return WatchDecision(False, "", "")

        self._states[job_id] = {"alerting": True, "fp": fp, "ts": ts}
        body = title
        if detail:
            body += f"\n\n{detail}"
        return WatchDecision(True, "alert" if state == "ok" else "error", body)
