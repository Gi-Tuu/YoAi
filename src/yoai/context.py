"""YoAi Personal Context — 个人事实与偏好的持久化存储。

定位：计划书 §3.2 Personal Context 模块的最小实现。
- 零第三方依赖，只用标准库。
- JSON 原子写（os.replace），避免半截文件。
- 与 Core 的 MemoryStore 解耦：这里存"用户画像事实"，Core 存"会话历史"。
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from yoai.shared_state import SharedJsonFile, synced

_ITEM_SPLIT_RE = re.compile(r"[,，、;；\n]+")


def _split_items(val: Any) -> list[str]:
    if isinstance(val, (list, tuple)):
        return [str(x).strip() for x in val if str(x).strip()]
    s = str(val or "").strip()
    if not s:
        return []
    return [p.strip() for p in _ITEM_SPLIT_RE.split(s) if p.strip()]


def _pick_joiner(old: str) -> str:
    for sep in ("\n", "、", "，", ",", "；", ";"):
        if sep in old:
            return sep
    return "、"


def _merge_append_value(old: Any, new: Any) -> tuple[Any, int]:
    """把新增项追加合并进旧值并去重（保序）；返回 (合并后的值, 总项数)。"""
    old_items = _split_items(old)
    new_items = _split_items(new)
    if not new_items:
        # 新值不是可拆分的列表项（如整段新文本），直接拼接避免误拆
        sep = _pick_joiner(str(old)) if old else ""
        merged_text = f"{old}{sep}{new}" if old and new else str(old or new)
        return merged_text, max(1, len(old_items) + len(new_items))
    merged: list[str] = []
    seen: set[str] = set()
    for item in old_items + new_items:
        marker = item.strip()
        if marker and marker not in seen:
            seen.add(marker)
            merged.append(item)
    joiner = _pick_joiner(str(old)) if isinstance(old, str) else "、"
    return joiner.join(merged), len(merged)


class PersonalContext(SharedJsonFile):
    """个人事实的键值存储。键区分大小写，值可为任意 JSON 可序列化对象。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._facts: dict[str, dict[str, Any]] = {}
        self._init_shared()   # 多会话共享同一文件：读写前自动同步（见 shared_state.py）

    def _reset_state(self) -> None:
        self._facts = {}

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._facts = raw
        except (json.JSONDecodeError, OSError):
            # 损坏不静默覆盖：保留空视图，写盘时走 quarantine 逻辑。
            backup = self.path.with_suffix(self.path.suffix + ".corrupt")
            try:
                self.path.replace(backup)
            except OSError:
                pass
            self._facts = {}

    def _save(self) -> None:
        """原子写：先写同目录临时文件再 replace，避免读到半截 JSON。"""
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=".yoai-ctx-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(
                    self._facts, fh, ensure_ascii=False, indent=2, sort_keys=True
                )
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
        self._mark_saved()

    @synced
    def remember(self, key: str, value: Any, *, tag: str = "", mode: str = "replace") -> str:
        """记住一条个人事实。key 为名称，value 为内容，tag 可选分类；mode=append 时与旧值合并去重。"""
        now = datetime.now(timezone.utc).isoformat()
        real_key = str(key)
        prev = self._facts.get(real_key)
        if prev is None and real_key.strip():
            # 仅当忽略大小写/首尾空白后完全同名时复用已有键名，避免 "City"/"city" 重复并存；
            # 不同语义键绝不盲目合并（如「城市」与「学校」互不影响）。
            norm = real_key.strip().lower()
            for existing in self._facts:
                if existing.strip().lower() == norm:
                    real_key = existing
                    prev = self._facts[existing]
                    break
        m = str(mode or "replace").strip().lower()
        merged_count: int | None = None
        if m == "append" and prev is not None and prev.get("value") is not None:
            value, merged_count = _merge_append_value(prev.get("value"), value)
        self._facts[real_key] = {
            "value": value,
            "tag": tag,
            "created_at": prev["created_at"] if prev else now,
            "updated_at": now,
        }
        self._save()
        if merged_count is not None:
            return f"已记住：{real_key}（已合并旧值，共 {merged_count} 项）：{str(value)[:200]}"
        return f"已记住：{real_key}"

    @synced
    def recall(self, key: str) -> Any | None:
        """按 key 取回个人事实，不存在返回 None。"""
        entry = self._facts.get(key)
        return entry["value"] if entry else None

    @synced
    def forget(self, key: str) -> bool:
        """删除一条个人事实，返回是否确实删掉。"""
        existed = self._facts.pop(key, None) is not None
        if existed:
            self._save()
        return existed

    @synced
    def list_all(self) -> dict[str, Any]:
        """列出全部个人事实（仅返回 value，不含元数据）。"""
        return {k: v["value"] for k, v in self._facts.items()}

    @synced
    def count(self) -> int:
        """统计已记住的事实条数。"""
        return len(self._facts)
