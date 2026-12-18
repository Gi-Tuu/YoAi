"""对话任务队列持久化与子代理可靠性测试（2026-12-18，生产级加固）。"""
from __future__ import annotations

import asyncio
import json
import sys
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "apps" / "desktop-tauri" / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from yoai.task_queue_store import MAX_PERSISTED_QUEUE, TaskQueueStore  # noqa: E402


# ---------------------------------------------------------------------------
# TaskQueueStore
# ---------------------------------------------------------------------------

def test_store_roundtrip_and_tolerant_reads(tmp_path):
    store = TaskQueueStore(tmp_path)
    assert store.load() == []
    store.save([
        {"task_id": "t1", "run_id": "r1", "input": "第一问", "session_id": "s1"},
        {"task_id": "t2", "run_id": "r2", "input": "第二问", "session_id": ""},
        {"task_id": "", "run_id": "bad", "input": "缺 id 跳过"},
        "garbage",
    ])
    assert store.load() == [
        {"task_id": "t1", "run_id": "r1", "input": "第一问", "session_id": "s1"},
        {"task_id": "t2", "run_id": "r2", "input": "第二问", "session_id": ""},
    ]
    # 损坏文件不抛异常
    store.path.write_text("{not json", encoding="utf-8")
    assert store.load() == []
    # 超过上限只保留最近 MAX_PERSISTED_QUEUE 条
    store.save([{"task_id": f"t{i}", "run_id": f"r{i}", "input": f"q{i}"}
                for i in range(MAX_PERSISTED_QUEUE + 5)])
    rows = store.load()
    assert len(rows) == MAX_PERSISTED_QUEUE
    assert rows[-1]["run_id"] == f"r{MAX_PERSISTED_QUEUE + 4}"
    store.clear()
    assert not store.path.exists() and store.load() == []


# ---------------------------------------------------------------------------
# runtime 队列：落盘、恢复、上限、会话归属
# ---------------------------------------------------------------------------

def _bare_runtime(store_dir: Path):
    import yoai_runtime
    from yoai_runtime import Runtime

    rt = Runtime.__new__(Runtime)
    rt.tasks = {}
    rt.task_queue = deque()
    rt._queue_store = TaskQueueStore(store_dir)
    rt._active_chat_run = None
    rt._queue_pumping = False
    rt._active_task_id = ""
    rt._active_run_id = ""
    rt._user_cancelled = set()
    rt.seq = yoai_runtime.Seq()
    rt.stream_text = {}
    rt.think_buffer = {}
    rt.scheduler = None
    rt.inflight = None
    rt.checkpoints = None
    rt.evidence_store = None
    rt.file_changes = None
    rt.thinking_store = None
    rt.sessions = None
    rt._trial_for_task = lambda _input: None
    rt.sent = []

    async def fake_send(msg):
        rt.sent.append(msg)

    async def fake_snapshot():
        return None

    rt.send = fake_send
    rt._push_snapshot = fake_snapshot
    rt._ensure_agent = lambda: None
    rt._sync_permission_for_session = lambda _agent: None
    rt._push_permission_state = fake_snapshot
    return rt, yoai_runtime


class _SerialAgent:
    def __init__(self, delay=0.02):
        self.delay = delay
        self.order = []

    async def astream(self, text):
        self.order.append(text)
        await asyncio.sleep(self.delay)
        yield SimpleNamespace(type=SimpleNamespace(value="done"),
                              data={"final_text": f"答:{text}"})


def test_runtime_queue_persists_on_enqueue_dequeue_and_cancel(tmp_path, monkeypatch):
    rt, runtime_mod = _bare_runtime(tmp_path)
    agent = _SerialAgent(delay=0.08)
    rt.agent = agent
    monkeypatch.setattr(runtime_mod, "_claim_guard_enabled", lambda: False)

    async def main():
        await rt.start_task("t1", "r1", "第一问")
        await rt.start_task("t2", "r2", "第二问")
        await rt.start_task("t3", "r3", "第三问")
        rows = TaskQueueStore(tmp_path).load()
        assert [r["run_id"] for r in rows] == ["r2", "r3"]
        await rt.cancel_task("t3", "r3")
        assert [r["run_id"] for r in TaskQueueStore(tmp_path).load()] == ["r2"]
        for _ in range(400):
            if not rt.task_queue and rt._active_chat_run is None and not rt.tasks:
                break
            await asyncio.sleep(0.005)
        assert agent.order == ["第一问", "第二问"]
        assert TaskQueueStore(tmp_path).load() == []

    asyncio.run(main())


def test_restore_task_queue_after_restart_runs_pending_messages(tmp_path):
    TaskQueueStore(tmp_path).save([
        {"task_id": "t2", "run_id": "r2", "input": "上次没跑到", "session_id": ""},
        {"task_id": "t3", "run_id": "r3", "input": "排在后面的", "session_id": ""},
    ])
    rt, runtime_mod = _bare_runtime(tmp_path)
    agent = _SerialAgent(delay=0.01)
    rt.agent = agent

    async def main():
        await rt._restore_task_queue()
        assert [m["run_id"] for m in rt.sent
                if m.get("type") == "status" and m.get("state") == "queued"] == ["r2", "r3"]
        for _ in range(400):
            if not rt.task_queue and rt._active_chat_run is None and not rt.tasks:
                break
            await asyncio.sleep(0.005)

    asyncio.run(main())
    assert agent.order == ["上次没跑到", "排在后面的"]
    assert TaskQueueStore(tmp_path).load() == []


def test_restore_drops_rows_for_deleted_sessions(tmp_path):
    store = TaskQueueStore(tmp_path)
    store.save([
        {"task_id": "t1", "run_id": "r1", "input": "孤儿任务", "session_id": "gone"},
        {"task_id": "t2", "run_id": "r2", "input": "保留", "session_id": "alive"},
    ])
    rt, _ = _bare_runtime(tmp_path)
    rt.agent = _SerialAgent(delay=0.01)

    class FakeSessions:
        def __init__(self):
            self.current = SimpleNamespace(id="alive")

        def get(self, sid):
            return SimpleNamespace(id=sid) if sid == "alive" else None

    rt.sessions = FakeSessions()
    rt._switch_for_queued = lambda sid: asyncio.sleep(0)  # 不真的切会话

    async def main():
        await rt._restore_task_queue()
        assert [item[1] for item in rt.task_queue] == ["r2"]   # 已删除会话的 r1 被丢弃
        for _ in range(400):
            if not rt.task_queue and rt._active_chat_run is None and not rt.tasks:
                break
            await asyncio.sleep(0.005)

    asyncio.run(main())
    assert rt.agent.order == ["保留"]


def test_queue_full_is_rejected_with_clear_error(tmp_path, monkeypatch):
    rt, runtime_mod = _bare_runtime(tmp_path)
    rt._MAX_TASK_QUEUE = 2
    rt.agent = _SerialAgent(delay=0.2)
    monkeypatch.setattr(runtime_mod, "_claim_guard_enabled", lambda: False)

    async def main():
        await rt.start_task("t1", "r1", "正在跑")
        await rt.start_task("t2", "r2", "排队一")
        await rt.start_task("t3", "r3", "排队二")
        await rt.start_task("t4", "r4", "超限")
        await rt.cancel_task("t1", "r1")
        for _ in range(600):
            if not rt.task_queue and rt._active_chat_run is None and not rt.tasks:
                break
            await asyncio.sleep(0.005)

    asyncio.run(main())
    assert "排队已满" in json.dumps(rt.sent, ensure_ascii=False)
    assert any(m.get("run_id") == "r4" and m.get("state") == "failed" for m in rt.sent)
    assert all(item[1] != "r4" for item in rt.task_queue)


def test_queued_item_switches_back_to_its_own_session():
    from yoai_runtime import Runtime

    rt = Runtime.__new__(Runtime)
    calls = []

    class FakeSessions:
        def __init__(self):
            self.current = SimpleNamespace(id="s1")
            self._agent = object()

        def get(self, sid):
            return SimpleNamespace(id=sid) if sid in ("s1", "s2") else None

        def switch(self, sid):
            calls.append(sid)
            self.current = SimpleNamespace(id=sid)
            return True

        def current_agent(self):
            return self._agent

    rt.sessions = FakeSessions()
    rt.agent = None

    async def push_snapshot():
        calls.append("snapshot")

    async def push_perm():
        calls.append("perm")

    rt._sync_permission_for_session = lambda _a: calls.append("sync")
    rt._push_snapshot = push_snapshot
    rt._push_permission_state = push_perm

    asyncio.run(rt._switch_for_queued("s2"))
    assert rt.sessions.current.id == "s2" and "s2" in calls
    calls.clear()
    asyncio.run(rt._switch_for_queued("s2"))          # 已是当前会话：不动
    assert calls == []
    asyncio.run(rt._switch_for_queued("missing"))     # 会话不存在：不动
    assert calls == [] and rt.sessions.current.id == "s2"