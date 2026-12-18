"""对话任务队列持久化（task_queue.json）。

runtime 的对话队列（同一时间只跑一轮，其余按顺序排队）原本只在内存里：应用崩溃、
闪退或更新重启时，排在后面的用户消息会无声丢失。这里把队列落盘到数据目录：
- 入队 / 出队 / 取消排队时原子写入（tmp + os.replace）；
- 启动（hello）时由 runtime 读回并重新排进队列，属于已删除会话的条目自动丢弃；
- 读取损坏或字段缺失时容错返回空/跳过，绝不阻塞启动；
- 最多保留 MAX_PERSISTED_QUEUE 条，防止异常累积。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

MAX_PERSISTED_QUEUE = 20


def _clean_item(item: Any) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    task_id = str(item.get("task_id") or "")
    run_id = str(item.get("run_id") or "")
    text = str(item.get("input") or "")
    if not task_id or not run_id or not text:
        return None
    return {
        "task_id": task_id,
        "run_id": run_id,
        "input": text,
        "session_id": str(item.get("session_id") or ""),
    }


class TaskQueueStore:
    def __init__(self, data_dir: str | Path) -> None:
        self._path = Path(data_dir) / "task_queue.json"

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> list[dict[str, str]]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        rows = raw.get("items") if isinstance(raw, dict) else None
        if not isinstance(rows, list):
            return []
        out = [clean for clean in (_clean_item(r) for r in rows) if clean is not None]
        return out[-MAX_PERSISTED_QUEUE:]

    def save(self, items: list[dict[str, Any]]) -> None:
        rows = [clean for clean in (_clean_item(it) for it in items) if clean is not None]
        rows = rows[-MAX_PERSISTED_QUEUE:]
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"v": 1, "updated_at": time.time(), "items": rows},
                             ensure_ascii=False)
        fd, tmp = tempfile.mkstemp(prefix=".task_queue.", suffix=".tmp",
                                   dir=str(self._path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp, self._path)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass

    def clear(self) -> None:
        try:
            self._path.unlink()
        except OSError:
            pass