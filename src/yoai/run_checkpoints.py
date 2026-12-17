"""任务断点（运行期失败/超时的可继续记录）。

不是内核级执行栈快照：保存的是「原始请求 + 已完成工具序列 + 当时已产出的文本 +
中断原因」，恢复时给模型一份明确的续跑提示，让它先核对现状再只做剩余步骤，
避免重复执行已有副作用。文件：``<data_dir>/runs/checkpoints.json``。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_KEEP = 8
MAX_TEXT = 4000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _trim(v: Any, limit: int = MAX_TEXT) -> str:
    s = str(v or "")
    return s if len(s) <= limit else s[:limit] + "…"


def build_resume_input(cp: dict[str, Any]) -> str:
    """把断点记录变成续跑提示：保留原请求与进度，明确不要重做已完成步骤。"""
    original = str(cp.get("input") or "")
    reason = str(cp.get("reason") or "interrupted")
    tools = [str(t) for t in (cp.get("tools") or []) if str(t).strip()]
    partial = str(cp.get("partial_text") or "").strip()
    lines = [
        "【继续上次中断的任务】",
        "请先根据已有对话/工具结果核对当前实际状态，只继续尚未完成的部分；"
        "不要重复执行已经成功且有副作用的操作。",
        f"中断原因：{reason}",
        f"原始请求：\n{original}",
    ]
    if tools:
        lines.append("中断前已经调用过的工具（供核对，不代表都要重做）："
                     + "、".join(tools[-20:]))
    if partial:
        lines.append(f"中断前已产出的内容（末尾）：\n{_trim(partial, 1500)}")
    lines.append("如果任务其实已经完成，请核对后直接给出最终结果。")
    return "\n\n".join(lines)


class RunCheckpoints:
    def __init__(self, data_dir: str | Path) -> None:
        self.path = Path(data_dir) / "runs" / "checkpoints.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, Any]] = self._read()

    def _read(self) -> dict[str, dict[str, Any]]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}

    def _write(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".yoai-cp-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._data, fh, ensure_ascii=False, indent=1)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def save(self, *, run_id: str, task_id: str, session_id: str, session_name: str,
             input: str, reason: str, error: str = "", tools: list[str] | None = None,
             partial_text: str = "") -> dict[str, Any]:
        rec = {
            "run_id": run_id,
            "task_id": task_id,
            "session_id": session_id,
            "session_name": session_name,
            "input": _trim(input, 50_000),
            "reason": reason,
            "error": _trim(error, 800),
            "tools": [str(t) for t in (tools or [])][-40:],
            "partial_text": _trim(partial_text, MAX_TEXT),
            "created_at": _now(),
            "created_ts": time.time(),
        }
        with self._lock:
            self._data[run_id] = rec
            ordered = sorted(self._data.items(), key=lambda kv: kv[1].get("created_ts", 0), reverse=True)
            self._data = dict(ordered[:MAX_KEEP])
            self._write()
        return dict(rec)

    def get(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._data.get(run_id)
            return dict(rec) if rec else None

    def list(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [dict(v) for v in self._data.values()]
        items.sort(key=lambda v: float(v.get("created_ts", 0) or 0), reverse=True)
        return items

    def remove(self, run_id: str) -> bool:
        with self._lock:
            if self._data.pop(run_id, None) is None:
                return False
            self._write()
            return True