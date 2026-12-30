"""通讯数据的持久化存储：消息历史 + 群定义。

复用 PersonalContext 的原子写 + 损坏隔离思路（JSON，标准库，零依赖）。
与 Context/Goals 分开文件，避免个人画像和聊天记录互相污染。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

from yoai.chat.models import Group, Message


class ChatStore:
    """把消息与群定义落盘；同一目录两个 JSON 文件。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._messages: list[dict[str, Any]] = []
        self._groups: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._id_index: dict[str, int] = {}
        self._load()

    def _rebuild_id_index(self) -> None:
        # 记录每个 id 首次出现的下标（与原先线性扫描返回第一条的语义一致）
        idx: dict[str, int] = {}
        for i, item in enumerate(self._messages):
            mid = item.get("id") if isinstance(item, dict) else None
            if isinstance(mid, str) and mid and mid not in idx:
                idx[mid] = i
        self._id_index = idx

    def _load(self) -> None:
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._messages = raw.get("messages", [])
                    self._groups = raw.get("groups", {})
            except (json.JSONDecodeError, OSError):
                backup = self.path.with_suffix(self.path.suffix + ".corrupt")
                try:
                    self.path.replace(backup)
                except OSError:
                    pass
                self._messages, self._groups = [], {}
        self._rebuild_id_index()

    def _save(self) -> None:
        fd, tmp = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=".yoai-chat-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                # 紧凑 JSON（json.loads 结果完全相同），显著减少 2000 条上限下的写盘体积
                json.dump(
                    {"messages": self._messages, "groups": self._groups},
                    fh, ensure_ascii=False, separators=(",", ":"),
                )
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def append_message(self, message: Message, *, max_messages: int = 2000) -> None:
        with self._lock:
            self._messages.append(message.to_dict())
            mid = str(message.id or "")
            if len(self._messages) > max_messages:
                self._messages = self._messages[-max_messages:]
                self._rebuild_id_index()
            elif mid and mid not in self._id_index:
                self._id_index[mid] = len(self._messages) - 1
            self._save()

    def messages(self, *, channel: str = "") -> list[Message]:
        with self._lock:
            items = self._messages
            if channel:
                items = [m for m in items if m["recipient"] == channel or m["sender"] == channel]
            return [Message.from_dict(m) for m in items]

    def get_message(self, message_id: str) -> Message | None:
        with self._lock:
            idx = self._id_index.get(message_id) if message_id else None
            if idx is not None and 0 <= idx < len(self._messages) and self._messages[idx].get("id") == message_id:
                return Message.from_dict(self._messages[idx])
            for item in self._messages:
                if item.get("id") == message_id:
                    return Message.from_dict(item)
            return None

    def update_message_meta(self, message_id: str, patch: dict[str, Any]) -> Message | None:
        """原地更新一条消息的 meta 并落盘；task 字段做浅合并保留其它任务字段。"""
        with self._lock:
            target_idx: int | None = None
            idx = self._id_index.get(message_id) if message_id else None
            if idx is not None and 0 <= idx < len(self._messages) and self._messages[idx].get("id") == message_id:
                target_idx = idx
            else:
                for i, item in enumerate(self._messages):
                    if item.get("id") == message_id:
                        target_idx = i
                        break
            if target_idx is None:
                return None
            raw = self._messages[target_idx]
            meta = dict(raw.get("meta") or {})
            for key, value in patch.items():
                if key == "task" and isinstance(value, dict) and isinstance(meta.get("task"), dict):
                    meta["task"] = {**meta["task"], **value}
                else:
                    meta[key] = value
            raw["meta"] = meta
            self._save()
            return Message.from_dict(raw)

    def find_task_by_letter(self, letter_id: str) -> Message | None:
        """通过信箱编号找到对应的任务消息（迟到回信写回任务卡用）。"""
        needle = str(letter_id or "").strip()
        if not needle:
            return None
        with self._lock:
            for raw in reversed(self._messages):
                task = (raw.get("meta") or {}).get("task")
                if isinstance(task, dict) and str(task.get("letter_id") or "") == needle:
                    return Message.from_dict(raw)
            return None

    def save_group(self, group: Group) -> None:
        with self._lock:
            self._groups[group.id] = group.to_dict()
            self._save()

    def groups(self) -> list[Group]:
        with self._lock:
            return [Group.from_dict(g) for g in self._groups.values()]

    def get_group(self, group_id: str) -> Group | None:
        with self._lock:
            data = self._groups.get(group_id)
            return Group.from_dict(data) if data else None

    def delete_group(self, group_id: str) -> bool:
        with self._lock:
            existed = self._groups.pop(group_id, None) is not None
            if existed:
                self._save()
            return existed

    def rename_group(self, group_id: str, name: str) -> bool:
        with self._lock:
            data = self._groups.get(group_id)
            if not data:
                return False
            data["name"] = name
            self._save()
            return True

    def delete_messages(self, target: str) -> int:
        """删除与某个会话（peer id 或群 id）相关的全部消息。"""
        with self._lock:
            before = len(self._messages)
            self._messages = [
                m for m in self._messages
                if m.get("recipient") != target and m.get("sender") != target
            ]
            removed = before - len(self._messages)
            if removed:
                self._rebuild_id_index()
                self._save()
            return removed

    def purge_demo(self, demo_peer_ids: set[str], demo_group_name: str) -> dict[str, int]:
        """清理旧版演示数据：演示 peer 参与的消息、演示群及其消息（一次性迁移，幂等）。"""
        with self._lock:
            removed_groups: list[str] = []
            for gid, data in list(self._groups.items()):
                members = data.get("members", [])
                if data.get("name") == demo_group_name and all(pid in demo_peer_ids for pid in members):
                    removed_groups.append(gid)
                    self._groups.pop(gid, None)
            drop_ids = set(demo_peer_ids) | set(removed_groups)
            before = len(self._messages)
            self._messages = [
                m for m in self._messages
                if m.get("recipient") not in drop_ids and m.get("sender") not in drop_ids
            ]
            removed_messages = before - len(self._messages)
            if removed_groups or removed_messages:
                self._rebuild_id_index()
                self._save()
            return {"groups": len(removed_groups), "messages": removed_messages}

    def count(self) -> int:
        with self._lock:
            return len(self._messages)
