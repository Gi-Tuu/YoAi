"""会话身份与持久化 · 让对话继续而不是每次新开。

设计依据（探测 Core 源码确认）：
- Core 的会话历史存在 MemoryStore；loop 每轮 append_history，下次任务从 history() 读。
- SqliteStore 原生支持 scope 列做会话隔离（history/kv 都按 scope 分区）。
- 一个 AgentCore 实例 = 一条串行会话（Core 并发契约）。

因此：一个 YoAi session = 一个 AgentCore 实例 + 一个 SqliteStore(scope=session_id)。
session_id 是稳定 uuid，元数据落盘；切换会话就是切到对应的 agent 实例。
个人事实（PersonalContext/Goals）跨会话共享，不随 session 分裂（符合设计单"人格记忆共享"）。
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import closing
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from yai_core.memory import SqliteStore
from yai_core.types import ChatMessage

from yoai.agent import YoAiAgent


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Session:
    """一条会话的元数据（身份）。历史正文在 SqliteStore，不在这里。"""

    id: str
    name: str
    created_at: str
    last_active: str
    message_count: int = 0
    mode: str = "chat"             # "chat"(沙箱，默认) | "project"(项目模式，可写)
    project_id: str = ""           # 项目模式时绑定的项目 id
    agent_mode: str = "normal"     # "normal" | "plan"(只读规划) | "goal"(目标驱动执行)
    parent_session_id: str = ""    # 分叉来源会话 id（普通会话为空）
    fork_at_index: int = -1        # 分叉点父会话原始下标（-1 表示空历史分叉或未分叉）

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name,
            "created_at": self.created_at, "last_active": self.last_active,
            "message_count": self.message_count,
            "mode": self.mode, "project_id": self.project_id,
            "agent_mode": self.agent_mode,
            "parent_session_id": self.parent_session_id,
            "fork_at_index": self.fork_at_index,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Session:
        return cls(
            id=d["id"], name=d.get("name", ""),
            created_at=d.get("created_at", ""), last_active=d.get("last_active", ""),
            message_count=int(d.get("message_count", 0)),
            mode=d.get("mode", "chat") if d.get("mode") in ("chat", "project") else "chat",
            project_id=str(d.get("project_id", "")),
            agent_mode=(d.get("agent_mode") if d.get("agent_mode") in ("normal", "plan", "goal")
                        else "normal"),
            parent_session_id=str(d.get("parent_session_id") or ""),
            fork_at_index=int(d.get("fork_at_index", -1) or -1),
        )


class SessionManager:
    """管理多条会话：身份、实例缓存、切换、持久化。"""

    def __init__(
        self,
        data_dir: str | Path,
        *,
        model_factory: Callable[[], Any],
        shared_context_dir: str | Path | None = None,
        agent_kwargs: dict[str, Any] | None = None,
        agent_kwargs_for_session: Callable[[Any], dict[str, Any] | None] | None = None,
        memory_dir_for_session: Callable[[Any], Path | None] | None = None,
        memory_for_session: Callable[[str, Any], Any] | None = None,
        actions: Any = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._index_path = self.data_dir / "sessions.json"
        self._history_dir = self.data_dir / "history"
        self._history_dir.mkdir(parents=True, exist_ok=True)
        self._model_factory = model_factory
        # 构造 agent 时透传的额外参数（如 builtin_tools / workspace_root）。
        # 桌面端必须显式传，否则 session 里的 agent 用默认参数、工具开不起来。
        self._agent_kwargs: dict[str, Any] = dict(agent_kwargs or {})
        # 项目模式按会话注入：返回 None 表示该会话用默认 _agent_kwargs（聊天模式）
        self._agent_kwargs_for_session = agent_kwargs_for_session
        self._memory_dir_for_session = memory_dir_for_session
        self._memory_for_session = memory_for_session
        self._actions = actions   # ConversationActions（可选）：分叉时复制隐藏/压缩区间
        self.shared_context_dir = Path(shared_context_dir) if shared_context_dir else self.data_dir / "shared"
        self._sessions: dict[str, Session] = {}
        self._agents: dict[str, YoAiAgent] = {}   # session_id -> 实例缓存
        self._current_id: str | None = None
        self._lock = threading.RLock()
        self._ts_cache: dict[str, tuple[tuple[int, int], list[tuple[Any, Any]], list[str]]] = {}
        self._load_index()

    # --- 索引持久化 ---
    def _load_index(self) -> None:
        if not self._index_path.exists():
            return
        try:
            raw = json.loads(self._index_path.read_text(encoding="utf-8"))
            self._sessions = {
                d["id"]: Session.from_dict(d)
                for d in raw.get("sessions", []) if isinstance(d, dict)
            }
            self._current_id = raw.get("current_id")
        except (json.JSONDecodeError, OSError, KeyError, ValueError):
            backup = self._index_path.with_suffix(".json.corrupt")
            try:
                self._index_path.replace(backup)
            except OSError:
                pass
            self._sessions, self._current_id = {}, None
        # current_id 为空、或指向一条已不存在的会话（索引被外部改过、
        # 删会话时没同步改索引……）——不能让 agent_for() 抛 KeyError 把
        # runtime 整个卡在启动阶段（2026-12-09 实测：runtime 直接 fatal 退出）。
        # 退回最近活跃的那条会话；一条都没有就留空（上层会自己建）。
        if not self._current_id or self._current_id not in self._sessions:
            self._current_id = (
                max(self._sessions.values(), key=lambda s: str(s.last_active)).id
                if self._sessions else None
            )

    def _save_index(self) -> None:
        fd, tmp = tempfile.mkstemp(
            dir=str(self.data_dir), prefix=".yoai-sessions-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({
                    "current_id": self._current_id,
                    "sessions": [s.to_dict() for s in self._sessions.values()],
                }, fh, ensure_ascii=False, indent=2, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self._index_path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    # --- 会话 CRUD ---
    def create(self, name: str = "", *, mode: str = "chat", project_id: str = "",
               agent_mode: str = "normal") -> Session:
        sid = uuid.uuid4().hex[:12]
        now = _now()
        session = Session(id=sid, name=name or f"会话 {len(self._sessions) + 1}",
                          created_at=now, last_active=now,
                          mode=mode if mode in ("chat", "project") else "chat",
                          project_id=project_id,
                          agent_mode=agent_mode if agent_mode in ("normal", "plan", "goal") else "normal")
        self._sessions[sid] = session
        self._current_id = sid
        self._save_index()
        return session

    def list_sessions(self) -> list[Session]:
        return sorted(self._sessions.values(), key=lambda s: s.last_active, reverse=True)

    def get(self, session_id: str) -> Session | None:
        return self._sessions.get(session_id)

    @property
    def current(self) -> Session | None:
        return self._sessions.get(self._current_id) if self._current_id else None

    def switch(self, session_id: str) -> bool:
        if session_id not in self._sessions:
            return False
        self._current_id = session_id
        self._sessions[session_id].last_active = _now()
        self._save_index()
        return True

    def rename(self, session_id: str, name: str) -> bool:
        session = self.get(session_id)
        name = name.strip()
        if session is None or not name:
            return False
        previous = session.name
        session.name = name
        try:
            self._save_index()
        except OSError:
            session.name = previous
            raise
        return True

    async def fork(self, parent_id: str, upto_count: int, *, name: str = "",
                  switch: bool = True) -> Session:
        """从父会话分叉出一条新会话（原会话完全不动）。

        复制父库前 upto_count 条原始记录，并原样复制落在 [0, upto_count) 内的
        隐藏区间与压缩记录（新分支原始下标与父会话 0..upto-1 一一对应，因此
        模型读视图 / UI 历史 / 压缩摘要与分叉那一刻完全一致）。
        """
        parent = self._sessions.get(parent_id)
        if parent is None:
            raise ValueError("原会话不存在或已被删除")
        upto = int(upto_count)
        if upto < 0:
            raise ValueError("分叉位置无效")
        src_store = SqliteStore(self._history_dir / f"{parent_id}.db", scope=parent_id)
        try:
            full = list(src_store.history())
        finally:
            try:
                src_store.close()
            except Exception:  # noqa: BLE001
                pass
        upto = min(upto, len(full))
        prev_current = self._current_id
        session = self.create(
            name.strip() or f"{parent.name} · 分支",
            mode=parent.mode, project_id=parent.project_id,
            agent_mode=parent.agent_mode,
        )
        session.parent_session_id = parent_id
        session.fork_at_index = upto - 1
        session.message_count = upto
        if not switch:
            self._current_id = prev_current
        self._save_index()

        if upto > 0:
            dst_store = SqliteStore(self._history_dir / f"{session.id}.db", scope=session.id)
            try:
                for m in full[:upto]:
                    await dst_store.append_history(m)
            finally:
                try:
                    dst_store.close()
                except Exception:  # noqa: BLE001
                    pass
        if self._actions is not None:
            for rec in self._actions.list(parent_id):
                start = int(rec.get("hide_from", -1))
                end = int(rec.get("hide_until", -1))
                if start >= 0 and 0 < end <= upto:
                    self._actions.add(
                        session_id=session.id, kind=str(rec.get("kind") or "retract"),
                        hide_from=start, hide_until=end,
                        text_hash=str(rec.get("text_hash") or ""),
                        note=str(rec.get("note") or ""),
                        reset=bool(rec.get("reset")),
                    )
        return session

    def set_agent_mode(self, session_id: str, mode: str) -> bool:
        """切换会话的工作模式（normal / plan / goal），会持久化到 sessions.json。"""
        session = self.get(session_id)
        if session is None or mode not in ("normal", "plan", "goal"):
            return False
        session.agent_mode = mode
        self._save_index()
        return True

    def delete(self, session_id: str) -> bool:
        if session_id not in self._sessions:
            return False
        self._sessions.pop(session_id)
        self._agents.pop(session_id, None)
        # 历史文件保留（不物理删除，避免误删；仅移出路由）
        if self._current_id == session_id:
            self._current_id = next(iter(self._sessions), None)
        self._save_index()
        return True

    # --- 实例（懒加载 + 缓存）---
    def agent_for(self, session_id: str | None = None) -> YoAiAgent:
        """取会话的 agent 实例；同一 session 复用同一实例（历史自然累积）。"""
        sid = session_id or self._current_id
        if not sid or sid not in self._sessions:
            raise KeyError("没有活动会话，请先 create() 或 switch()")

        if sid not in self._agents:
            # 每个 session 独立 SqliteStore(scope=sid) → 历史按会话隔离、跨启动持久化
            store = SqliteStore(self._history_dir / f"{sid}.db", scope=sid)
            session = self._sessions[sid]
            # 项目模式：按会话注入项目工具/记忆目录；聊天模式保持全局共享。
            kwargs = dict(self._agent_kwargs)
            if self._agent_kwargs_for_session is not None:
                override = self._agent_kwargs_for_session(session)
                if override:
                    kwargs.update(override)
            # 统一给每条会话注入真实 session_id（普通聊天也隔离任务工作台，避免共用 "default" 串台）
            _cc = dict(kwargs.get("change_context") or {})
            _cc["session_id"] = session.id
            kwargs["change_context"] = _cc
            memory_dir = self.shared_context_dir
            if self._memory_dir_for_session is not None:
                memory_dir = self._memory_dir_for_session(session) or memory_dir
            agent = YoAiAgent(
                model=self._model_factory(),
                data_dir=memory_dir,                 # 项目模式按项目隔离，聊天模式全局共享
                memory=(self._memory_for_session(sid, store)
                        if self._memory_for_session is not None else store),  # 构造时绑定，Core loop 才生效
                **kwargs,                            # 桌面端在此注入 builtin_tools / 项目工具等
            )
            self._agents[sid] = agent

        with self._lock:
            self._sessions[sid].last_active = _now()
            self._save_index()
        return self._agents[sid]

    def replace_model_factory(self, factory: Callable[[], Any]) -> None:
        """Rebuild cached agents on next access, preserving each session's history."""
        self._model_factory = factory
        self._agents.clear()

    def current_agent(self) -> YoAiAgent:
        return self.agent_for()

    def touch(self, session_id: str | None = None, *, delta: int = 1) -> None:
        with self._lock:
            sid = session_id or self._current_id
            if sid and sid in self._sessions:
                self._sessions[sid].message_count += delta
                self._sessions[sid].last_active = _now()
                self._save_index()

    def _db_ro_paths(self, session_id: str) -> tuple[str, str]:
        """返回 (sqlite 只读 URI, 用于 stat 的原始文件路径)。"""
        db = (self._history_dir / f"{session_id}.db").resolve()
        # Tauri 以 \\?\E:\... 扩展路径启动 runtime 时，Path.as_uri() 会生成
        # file://%3F/E%3A/... 这种非法 URI，导致 sqlite 报错后静默返回空时间戳。
        raw = str(db)
        if raw.startswith("\\\\?\\"):
            raw = raw[4:]
        return Path(raw).as_uri() + "?mode=ro", raw

    @staticmethod
    def _db_sig(raw_path: str) -> tuple[int, int] | None:
        try:
            st = os.stat(raw_path)
        except OSError:
            return None
        return (int(st.st_mtime_ns), int(st.st_size))

    def history_timestamps(self, session_id: str, messages: list[ChatMessage]) -> list[str]:
        """Read UTC timestamps for the exact history snapshot returned by Core."""
        if not messages or session_id not in self._sessions:
            return []
        db_uri, raw_path = self._db_ro_paths(session_id)
        sig = self._db_sig(raw_path)
        if sig is not None:
            with self._lock:
                hit = self._ts_cache.get(session_id)
                if hit is not None and hit[0] == sig:
                    if hit[1] == [(m.role, m.content) for m in messages]:
                        return list(hit[2])
                    return []
        try:
            with closing(sqlite3.connect(db_uri, uri=True)) as conn:
                rows = conn.execute(
                    "SELECT role, content, created_at FROM history WHERE scope = ? ORDER BY id",
                    (session_id,),
                ).fetchall()
        except sqlite3.Error:
            return []
        # If the store changed between reads, showing no time is safer than mismatching rows.
        rc_rows = [(role, content) for role, content, _ in rows]
        matched = rc_rows == [(m.role, m.content) for m in messages]
        result = [created.replace(" ", "T") + "Z" for _, _, created in rows] if matched else []
        if sig is not None and self._db_sig(raw_path) == sig:
            with self._lock:
                self._ts_cache[session_id] = (sig, rc_rows, result)
                while len(self._ts_cache) > 32:
                    self._ts_cache.pop(next(iter(self._ts_cache)))
        return list(result)

    def history_len(self, session_id: str | None = None) -> int:
        """从持久化记忆读该会话历史条数（跨会话恢复验证用）。"""
        sid = session_id or self._current_id
        if not sid or sid not in self._sessions:
            return 0
        db_uri, _raw_path = self._db_ro_paths(sid)
        try:
            with closing(sqlite3.connect(db_uri, uri=True)) as conn:
                row = conn.execute(
                    "SELECT COUNT(*) FROM history WHERE scope = ?", (sid,)
                ).fetchone()
            return int(row[0]) if row else 0
        except sqlite3.Error:
            store = SqliteStore(self._history_dir / f"{sid}.db", scope=sid)
            try:
                return len(store.history())
            finally:
                try:
                    store.close()
                except Exception:  # noqa: BLE001
                    pass

    def status(self) -> dict[str, Any]:
        return {
            "total": len(self._sessions),
            "current_id": self._current_id,
            "names": [s.name for s in self.list_sessions()],
        }
