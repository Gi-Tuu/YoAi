"""重启后历史回放守护测试：报错可见、执行过程/状态/时间戳不丢、模型上下文不受污染。"""

from __future__ import annotations

import asyncio
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIR = ROOT / "apps" / "desktop-tauri" / "runtime"
if str(RUNTIME_DIR) not in sys.path:
    sys.path.insert(0, str(RUNTIME_DIR))

from yoai.conversation_actions import ConversationActions, ConversationMemory, content_hash
from yoai.run_trace_store import RunTraceStore, events_from_audit, match_traces_to_history, trim_event_data


def _store_file_rows(db: Path, sid: str) -> list[tuple[str, str, str]]:
    con = sqlite3.connect(str(db))
    try:
        return con.execute(
            "SELECT role, content, created_at FROM history WHERE scope = ? ORDER BY id", (sid,)
        ).fetchall()
    finally:
        con.close()


class _FakeSession:
    id = "s1"
    name = "测试会话"
    mode = "chat"
    agent_mode = "normal"
    project_id = ""

    def to_dict(self):
        return {"id": self.id, "name": self.name, "agent_mode": "normal"}


class _FakeSessions:
    def __init__(self, agent, db_dir: Path, sid: str = "s1"):
        self.current = _FakeSession()
        self._agent = agent
        self._db_dir = db_dir
        self._sid = sid

    def list_sessions(self):
        return [self.current]

    def current_agent(self):
        return self._agent

    def agent_for(self, sid):
        return self._agent

    def history_timestamps(self, session_id, messages):
        db = self._db_dir / f"{session_id}.db"
        rows = _store_file_rows(db, session_id)
        if [(r, c) for r, c, _ in rows] != [(m.role, m.content) for m in messages]:
            return []
        return [c.replace(" ", "T") + "Z" for _, _, c in rows]


def _build_rt(tmp_path: Path, agent, sessions):
    import yoai_runtime
    rt = yoai_runtime.Runtime()
    rt.agent = agent
    rt.sessions = sessions
    rt.registry = {}
    rt.evidence_store = None
    rt.file_changes = None
    rt.thinking_store = None
    rt.checkpoints = None
    rt.model_id = "test"
    rt.model_options = {}
    rt.projects = None
    rt.inflight = None
    rt.run_trace_store = RunTraceStore(tmp_path)
    return rt


def _make_sqlite_memory(tmp_path: Path, sid: str = "s1", actions: ConversationActions | None = None):
    from yai_core.memory import SqliteStore
    store = SqliteStore(tmp_path / "sessions" / "history" / f"{sid}.db", scope=sid)
    acts = actions or ConversationActions(tmp_path)
    return store, acts, ConversationMemory(store, acts, sid)


def test_context_cleanup_hidden_from_model_but_visible_in_ui(tmp_path):
    from yai_core.types import ChatMessage
    store, actions, mem = _make_sqlite_memory(tmp_path)

    async def fill():
        await store.append_history(ChatMessage(role="user", content="你好"))
        await store.append_history(ChatMessage(role="assistant", content="回答一"))
        await store.append_history(ChatMessage(role="user", content="再搜一次"))
        await store.append_history(ChatMessage(role="assistant", content='[模型网关错误] 网关服务错误（503）: model_maintenance'))
        await store.append_history(ChatMessage(role="user", content="普通提问"))
        await store.append_history(ChatMessage(role="assistant", content="普通回答"))

    asyncio.run(fill())
    # 模拟历史清理写入的 context_cleanup 区间（下标 3）
    actions.add(session_id="s1", kind="retract", hide_from=3, hide_until=4,
                text_hash="", note="context_cleanup: hide gateway error / internal nudge")
    # 模拟用户手动撤回「普通提问+普通回答」（下标 4,5，note 为空）
    actions.add(session_id="s1", kind="retract", hide_from=4, hide_until=6, text_hash="", note="")

    model_hist = mem.history()
    assert [m.content for m in model_hist] == ["你好", "回答一", "再搜一次"]
    ui_pairs = mem.ui_history_with_indices()
    # 下标 3 的报错对 UI 可见，且 idx 保持原始下标；手动撤回的下标 4,5 对 UI 依然隐藏
    assert [i for i, _ in ui_pairs] == [0, 1, 2, 3]
    assert ui_pairs[-1][1].content.startswith("[模型网关错误]")


def test_run_trace_store_trims_and_matches(tmp_path):
    big = "x" * 5000
    ev = trim_event_data({"tool": "web_search", "arguments": {"q": "蜜雪"}, "preview": big, "api_key": "SECRET"})
    assert "api_key" not in ev
    assert len(ev["preview"]) <= 601

    store = RunTraceStore(tmp_path)
    store.append(session_id="s1", run_id="r1", status="done", duration_ms=1200,
                 events=[{"seq": 1, "name": "tool_call", "data": {"tool": "web_search", "arguments": {"q": "蜜雪"}}, "at": 1}],
                 user_index=0)
    store.append(session_id="s1", run_id="r2", status="failed", duration_ms=3000,
                 events=[{"seq": 1, "name": "error", "data": {"error": "503"}, "at": 2}],
                 user_index=2)

    # 模拟新进程重新实例化（重启）
    store2 = RunTraceStore(tmp_path)
    traces = store2.merged_traces("s1")
    assert [t["run_id"] for t in traces] == ["r1", "r2"]
    entries = [("user", 100.0), ("assistant", 101.2), ("user", 110.0), ("assistant", 113.0)]
    mapping = match_traces_to_history(traces, entries)
    assert mapping[1]["run_id"] == "r1"
    assert mapping[3]["run_id"] == "r2"


def test_legacy_audit_and_usage_rebuild_process_events(tmp_path):
    import json, time
    runs = tmp_path / "runs"
    runs.mkdir(parents=True)
    audit = tmp_path / "audit"
    audit.mkdir(parents=True)
    now_local = time.strftime("%Y-%m-%dT%H:%M:%S")
    (runs / "usage.jsonl").write_text(json.dumps({
        "run_id": "r_old_1", "session_id": "s1", "status": "failed",
        "duration_ms": 8800, "tool_calls": 1, "ts": now_local,
    }) + "\n", encoding="utf-8")
    audit_lines = [
        {"ts": now_local, "event": "tool_call", "run_id": "r_old_1", "tool": "web_search",
         "args": {"q": '"蜜雪冰城" 主题曲 歌词', "size": 5}},
        {"ts": now_local, "event": "tool_result", "run_id": "r_old_1", "tool": "web_search", "status": "error"},
    ]
    (audit / "security.jsonl").write_text("\n".join(json.dumps(x) for x in audit_lines) + "\n", encoding="utf-8")

    store = RunTraceStore(tmp_path)
    traces = store.merged_traces("s1")
    assert len(traces) == 1
    tr = traces[0]
    assert tr["status"] == "failed" and tr["duration_ms"] == 8800
    names = [e["name"] for e in tr["events"]]
    assert names == ["tool_call", "tool_result"]
    assert tr["events"][0]["data"]["arguments"]["q"] == '"蜜雪冰城" 主题曲 歌词'
    assert tr["events"][1]["data"]["ok"] is False


def test_failed_run_persists_error_for_ui_and_trace_replays_after_restart(tmp_path, monkeypatch):
    """端到端：模型 503 失败 → 不落模型历史 → 重启后 UI 看到报错、执行过程与状态，模型仍看不到报错。"""
    import yoai_runtime
    from yai_core.types import ChatMessage

    monkeypatch.setattr(yoai_runtime, "_data_dir", lambda: tmp_path)
    monkeypatch.setenv("YOAI_KNOWLEDGE", "0")

    class _Ev:
        def __init__(self, typ, data):
            self.type = SimpleNamespace(value=typ)
            self.data = data

    class ScriptedAgent:
        def __init__(self, mem):
            self.core = SimpleNamespace(memory=mem)
            self.model = None
            self.change_context = {}
            self.n = 0

        async def astream(self, task):
            await self.core.memory.append_history(ChatMessage(role="user", content=task))
            self.n += 1
            if self.n == 1:
                yield _Ev("tool_call", {"tool": "web_search", "arguments": {"q": "蜜雪冰城"}})
                yield _Ev("error", {"stage": "gateway", "error": "网关服务错误（503）：model_maintenance"})
                yield _Ev("done", {"status": "error", "final_text": ""})
            else:
                yield _Ev("tool_call", {"tool": "web_search", "arguments": {"q": '"蜜雪冰城"'}})
                yield _Ev("tool_result", {"tool": "web_search", "ok": True, "status": "ok", "result": "ok结果"})
                await self.core.memory.append_history(ChatMessage(role="assistant", content="搜到了正常结果"))
                yield _Ev("done", {"status": "ok", "final_text": "搜到了正常结果"})

        def list_tools(self):
            return ["web_search"]

        def last_write_stats(self):
            return {}

    store, actions, mem = _make_sqlite_memory(tmp_path)
    agent = ScriptedAgent(mem)
    rt = _build_rt(tmp_path, agent, _FakeSessions(agent, tmp_path / "sessions" / "history"))
    rt.actions = actions
    out: list[dict[str, Any]] = []

    async def fake_send(msg):
        out.append(msg)

    rt.send = fake_send
    monkeypatch.setattr(rt, "_push_checkpoints", lambda: asyncio.sleep(0))
    monkeypatch.setattr(rt, "_capture_knowledge_after_run", lambda *a, **k: asyncio.sleep(0))

    async def run_one(tid, rid, text):
        await rt.handle({"type": "task.start", "task_id": tid, "run_id": rid, "input": text})
        task = rt.tasks.get(rid)
        if task is not None:
            await task

    asyncio.run(run_one("t1", "r_fail", "查蜜雪冰城"))
    # 第一轮 503 失败：Core 收到 status failed，不发 final
    assert any(m.get("type") == "status" and m.get("state") == "failed" for m in out)
    assert not [m for m in out if m["type"] == "final"]

    # 模型上下文绝不包含报错 JSON
    model_texts = [str(m.content) for m in mem.history()]
    assert not any("[模型网关错误]" in t for t in model_texts)
    assert "查蜜雪冰城" in model_texts

    # 紧接着再来一轮正常成功的对话，验证上一轮报错隐藏不会打乱新对话历史
    asyncio.run(run_one("t2", "r_ok", "再查一次"))

    # === 模拟完全退出进程并重启：新建 store、actions、memory、runtime，从同一数据目录加载 ===
    store_b, actions_b, mem_b = _make_sqlite_memory(tmp_path, actions=ConversationActions(tmp_path))

    class ReloadedAgent(ScriptedAgent):
        def __init__(self, m):
            super().__init__(m)

    agent2 = ReloadedAgent(mem_b)
    # 让重启后的 runtime 从磁盘 sqlite 读时间戳
    sess2 = _FakeSessions(agent2, tmp_path / "sessions" / "history")
    rt2 = _build_rt(tmp_path, agent2, sess2)
    rt2.actions = actions_b
    snap = rt2._snapshot()
    hist = snap["history"]

    # 1. 报错消息在重启后的 UI 快照里完整出现
    err_rows = [h for h in hist if h.get("is_error")]
    assert len(err_rows) == 1
    assert "503" in err_rows[0]["text"] or "model_maintenance" in err_rows[0]["text"]
    # 2. 时间戳全部恢复（不再因隐藏行存在而整批返回空）
    assert all(h.get("at") and h["at"].endswith("Z") for h in hist), f"时间戳缺失: {hist}"
    # 3. 每轮 assistant 都带上了可回放执行过程的 run_trace
    asst = [h for h in hist if h["role"] == "assistant"]
    assert len(asst) == 2
    assert asst[0].get("run_trace") is not None
    # 第一轮失败且记录了 tool_call 与 error 事件
    names0 = [e["name"] for e in asst[0]["run_trace"]["events"]]
    assert "tool_call" in names0 and "error" in names0
    assert asst[0]["run_trace"]["state"] == "failed"
    # 第二轮成功，run_trace 有完整工具调用与回复
    assert asst[1]["run_trace"]["state"] == "done"
    names1 = [e["name"] for e in asst[1]["run_trace"]["events"]]
    assert "tool_call" in names1 and "tool_result" in names1

    # 4. 重启后模型侧读到的历史依然干净（报错不入模型上下文）
    m_texts2 = [str(m.content) for m in mem_b.history()]
    assert not any("[模型网关错误]" in t for t in m_texts2)
