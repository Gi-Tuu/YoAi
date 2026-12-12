"""会话消息动作覆盖层（YoAi 侧，内核零改动）。

撤回/编辑不物理删除 Core 历史：Core 的 MemoryStore 只有 append/history/clear，
没有单点删除。这里把「隐藏区间」记在独立 JSONL 里，包装 memory.history() 时
过滤这些区间；原始记录仍留在 SQLite，可审计、可回溯。

语义：
- retract：隐藏 [hide_from, hide_until)，通常是一条用户消息 + 紧随的助手回答；
- edit：隐藏 [hide_from, hide_until)，新提问由新任务追加到末尾（hide_until 是当前长度）；
- regenerate：只隐藏上一轮助手回答，重新生成的回答追加到末尾。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:16]


class ConversationActions:
    """按会话保存隐藏区间；纯数据层，线程安全，损坏不致命。"""

    def __init__(self, data_dir: str | Path) -> None:
        self.path = Path(data_dir) / "conversation_actions.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._records: list[dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                record = json.loads(line)
                if isinstance(record, dict):
                    self._records.append(record)
        except (OSError, ValueError):
            # 损坏不致命：备份后从空开始，避免 runtime 起不来
            try:
                self.path.replace(self.path.with_suffix(".jsonl.corrupt"))
            except OSError:
                pass
            self._records = []

    def _save(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".conv-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                for record in self._records:
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def add(self, *, session_id: str, kind: str, hide_from: int,
            hide_until: int, text_hash: str = "", note: str = "") -> dict[str, Any]:
        record = {
            "id": uuid.uuid4().hex[:12],
            "session_id": str(session_id),
            "kind": str(kind),
            "hide_from": int(hide_from),
            "hide_until": int(hide_until),
            "text_hash": str(text_hash),
            "note": str(note),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with self._lock:
            self._records.append(record)
            self._save()
        return record

    def hidden_indices(self, session_id: str, total: int) -> set[int]:
        hidden: set[int] = set()
        with self._lock:
            records: Iterable[dict[str, Any]] = self._records
            for record in records:
                if record.get("session_id") != session_id:
                    continue
                start = max(0, int(record.get("hide_from", -1)))
                end = min(total, int(record.get("hide_until", -1)))
                if 0 <= start < end:
                    hidden.update(range(start, end))
        return hidden

    def list(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._records if r.get("session_id") == session_id]

    def compactions(self, session_id: str) -> list[dict[str, Any]]:
        """本会话全部 compact 记录（按写入顺序，2026-12-12 增量压缩）。

        与 Core 循环内压缩一致：旧摘要不进新摘要的范围，读视图按顺序合成
        全部摘要消息（多次压缩即多条摘要，不丢旧要点）。"""
        with self._lock:
            return [dict(r) for r in self._records
                    if r.get("session_id") == session_id and r.get("kind") == "compact" and r.get("note")]


class ConversationMemory:
    """包装 Core MemoryStore：只改 history() 的读视图，其余原样委派。

    Core 与 YoAiAgent 持有的都是这个包装对象，因此模型上下文与 UI 快照
    都自然过滤掉撤回/编辑前的旧分支；新消息仍通过 append_history 写入底层。
    """

    def __init__(self, store: Any, actions: ConversationActions, session_id: str) -> None:
        self._store = store
        self._actions = actions
        self._session_id = session_id

    def history_full(self) -> list[Any]:
        """未过滤的原始历史，供动作命令定位索引。"""
        return list(self._store.history())

    def history_with_indices(self) -> list[tuple[int, Any]]:
        """返回 (原始序号, 消息)，供 UI 定位撤回/编辑目标。"""
        messages = self.history_full()
        hidden = self._actions.hidden_indices(self._session_id, len(messages))
        return [(i, m) for i, m in enumerate(messages) if i not in hidden]

    def history(self) -> list[Any]:
        messages = [message for _, message in self.history_with_indices()]
        compactions = self._compactions()
        if compactions:
            # 增量压缩的读视图：被压前缀已由 compact 区间隐藏，队首按顺序合成
            # 与 Core 压缩同格式的摘要消息（多次压缩多条摘要，与循环内压缩的
            # ctx 形态一致），模型下一轮直接看到摘要而不用每次重新摘要
            # （原始历史仍在底层 store，可审计）。
            return [self._summary_message(str(c.get("note") or "")) for c in compactions] + messages
        return messages

    # ---- 上下文摘要压缩写回（2026-12-12）----
    # Core 的 CompactionPolicy 只改单轮 ctx（事件里也没有摘要原文），持久化
    # 历史仍是全文，于是超水位后每轮都要重新摘要一次（多一次模型调用）。
    # 这里复用同一套区间选择（Core 纯函数）在 YoAiAgent 运行前先把旧轮摘要
    # 写成一条 compact 隐藏区间，history() 读视图即「摘要+最近轮」——与循环内
    # 压缩等价，但只在增量增长跨过水位时才需要摘要，下轮直接命中。
    def _compactions(self) -> list[dict[str, Any]]:
        return [c for c in self._actions.compactions(self._session_id)
                if int(c.get("hide_until", 0) or 0) > 0]

    @staticmethod
    def _summary_message(text: str) -> Any:
        try:
            from yai_core.types import ChatMessage
            return ChatMessage(role="system", content=f"【早期对话摘要】\n{text}")
        except Exception:  # pragma: no cover - Core 不可用时的降级
            from types import SimpleNamespace
            return SimpleNamespace(role="system", content=f"【早期对话摘要】\n{text}",
                                   tool_calls=())

    def plan_compaction(self, policy: Any) -> dict[str, Any] | None:
        """按 Core 同口径选出待摘要区间并映射到原始历史下标。

        返回 {text, hide_from, hide_until, meta} 或 None（未达水位/无可压旧轮）。
        text 是喂给摘要模型的渲染文本（与 Core render_for_summary 同格式）。"""
        from yai_core.kernel.compaction import render_for_summary, select_compaction_range
        from yai_core.kernel.context import message_cost
        from yai_core.types import ChatMessage
        pairs = self.history_with_indices()
        visible = [message for _, message in pairs]
        compactions = self._compactions()
        view = ([self._summary_message(str(c.get("note"))) for c in compactions]
                + visible)
        fake = [ChatMessage(role="system", content="")] + view
        rng = select_compaction_range(fake, policy)
        if rng is None:
            return None
        start, end = rng
        # fake → view → pairs：fake 首位是占位 system（镜像循环 ctx 的系统提示），
        # view 队首是历次合成摘要（无原始下标）；区间起点在首个 user 轮，必在
        # 真实可见消息内，向后逐级换算下标即可（旧摘要不进新区间，与 Core 一致）。
        offset = len(compactions)
        k_start = start - 1 - offset
        k_end = end - 1 - offset
        if k_start < 0 or k_end > len(pairs) or k_start >= k_end:
            return None
        hide_from = pairs[k_start][0]
        hide_until = pairs[k_end - 1][0] + 1
        return {
            "text": render_for_summary(fake, start, end),
            "hide_from": hide_from,
            "hide_until": hide_until,
            "meta": {
                "compacted_messages": end - start,
                "compacted_chars": sum(message_cost(m) for m in fake[start:end]),
                "kept_recent_rounds": getattr(policy, "keep_recent_rounds", 0),
            },
        }

    def commit_compaction(self, summary_text: str, hide_from: int, hide_until: int) -> dict[str, Any]:
        """把摘要原文写入 compact 记录（note 存原文，text_hash 存校验）。"""
        return self._actions.add(
            session_id=self._session_id, kind="compact",
            hide_from=int(hide_from), hide_until=int(hide_until),
            text_hash=content_hash(summary_text), note=summary_text)

    async def append_history(self, message: Any) -> None:
        await self._store.append_history(message)

    async def put(self, key: str, value: str, ttl_seconds: int | None = None) -> None:
        await self._store.put(key, value, ttl_seconds)

    async def get(self, key: str) -> str | None:
        return await self._store.get(key)

    async def clear(self) -> None:
        await self._store.clear()
