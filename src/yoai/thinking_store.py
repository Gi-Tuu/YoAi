"""Thinking 持久化（YoAi 侧，不改内核）。

Core 的 history 只存最终文本，thinking 块不落库——导致历史消息里看不到思考。
本模块在 runtime 收到 thinking 事件时按 run 累积，done 后追加到
``<data_dir>/sessions/thinking/<session_id>.jsonl``：

    {"run_id": "...", "session_id": "...", "at": "...", "text": "...", "input": "..."}

读取时按 session_id 返回全部记录，snapshot 携带给前端展示。
文件追加写 + 上限裁剪（保留最近 500 条），避免无限增长。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

MAX_RECORDS = 500


class ThinkingStore:
    def __init__(self, data_dir: Path) -> None:
        self.dir = Path(data_dir) / "sessions" / "thinking"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._cache: dict[str, tuple[tuple[int, int], list[dict[str, Any]]]] = {}
        self._counts: dict[str, int] = {}

    def _path(self, session_id: str) -> Path:
        # session_id 是 uuid hex，安全；仍做一次字符过滤防路径穿越
        safe = "".join(c for c in session_id if c.isalnum() or c in "-_")
        return self.dir / f"{safe}.jsonl"

    def append(self, *, session_id: str, run_id: str, text: str,
               user_input: str = "", duration_ms: int | None = None) -> None:
        # 没有思考内容也可以只记一轮的用时（历史消息回放用）。
        if not session_id or (not text.strip() and duration_ms is None):
            return
        record = {
            "run_id": run_id,
            "session_id": session_id,
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "text": text,
            "input": user_input[:200],
        }
        if duration_ms is not None:
            record["duration_ms"] = max(0, int(duration_ms))
        with self._lock:
            path = self._path(session_id)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            key = str(path)
            known = self._counts.get(key)
            if known is not None and known + 1 <= MAX_RECORDS:
                self._counts[key] = known + 1
            else:
                self._trim(path)

    def _trim(self, path: Path) -> None:
        try:
            with self._lock:
                lines = path.read_text(encoding="utf-8").splitlines()
                if len(lines) > MAX_RECORDS:
                    # 原子替换，避免裁剪过程中崩溃写坏整份思考记录
                    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".yoai-think-", suffix=".tmp")
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8") as fh:
                            fh.write("\n".join(lines[-MAX_RECORDS:]) + "\n")
                            fh.flush()
                        os.replace(tmp, path)
                    finally:
                        if os.path.exists(tmp):
                            os.unlink(tmp)
                self._counts[str(path)] = min(len(lines), MAX_RECORDS)
        except OSError:
            pass

    def load(self, session_id: str) -> list[dict[str, Any]]:
        path = self._path(session_id)
        key = str(path)
        try:
            st = path.stat()
            sig = (int(st.st_mtime_ns), int(st.st_size))
        except OSError:
            return []
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None and hit[0] == sig:
                return [dict(r) for r in hit[1]]
            try:
                raw = path.read_text(encoding="utf-8")
            except OSError:
                return []
        out: list[dict[str, Any]] = []
        for line in raw.splitlines():
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    out.append(obj)
            except json.JSONDecodeError:
                continue
        with self._lock:
            try:
                st2 = path.stat()
                if (int(st2.st_mtime_ns), int(st2.st_size)) == sig:
                    self._cache[key] = (sig, out)
                    while len(self._cache) > 64:
                        self._cache.pop(next(iter(self._cache)))
            except OSError:
                pass
        return [dict(r) for r in out]
