"""Tauri runtime 协议层测试（不依赖 PySide6 / 不联网）。

覆盖：protocol 构造器字段与前端 types/ipc.ts 的契约、bootstrap 纯函数
（clean_final_text / resolve_model_name / agent_kwargs）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_TAURI = Path(__file__).resolve().parents[1] / "apps" / "desktop-tauri" / "runtime"
sys.path.insert(0, str(_TAURI))

from protocol import (  # noqa: E402
    PROTOCOL_VERSION, Seq, approval_request, archive_state, chat_msg,
    chat_state, encode, error, event, evidence_recorded, final, model_config,
    model_config_ack, model_fingerprint_event, ready, snapshot, status,
)
from yoai.bootstrap import agent_kwargs, clean_final_text, resolve_model_name  # noqa: E402


# ---- Seq：每 run 独立单调递增 ----

def test_seq_per_run_monotonic_and_reset():
    seq = Seq()
    assert [seq.for_run("t", "r1"), seq.for_run("t", "r1")] == [0, 1]
    assert seq.for_run("t", "r2") == 0          # 不同 run 不串号
    seq.reset_run("t", "r1")
    assert seq.for_run("t", "r1") == 0          # 重置后从头计数


def test_encode_compact_ascii_false():
    line = encode({"type": "hello", "text": "中文"})
    assert line.endswith("\n") and "中文" in line
    assert ", " not in line                      # 紧凑分隔
    assert json.loads(line)["text"] == "中文"


# ---- 消息构造器：字段名与前端契约一一对应 ----

def test_snapshot_fields():
    m = snapshot(sessions=[{"id": "a", "name": "s"}], current_id="a",
                 history=[{"role": "user", "text": "hi"}], model="spark-x2.6",
                 facts={"名": "值"}, goals=[{"id": "g", "title": "t", "status": "pending"}],
                 write_stats={"events": 2}, tools=["now"])
    assert m["type"] == "snapshot"
    assert m["model"] == "spark-x2.6" and m["write_stats"]["events"] == 2
    assert m["history"][0]["role"] == "user"


def test_chat_state_and_msg_fields():
    cs = chat_state(conversations=[{"id": "g1", "name": "群", "kind": "group", "members": 2}],
                    external=[{"name": "邮箱", "level": "L2", "available": True}])
    assert cs["type"] == "chat.state"
    assert cs["conversations"][0]["kind"] == "group"
    cm = chat_msg(target="g1", sender="ext-邮箱", name="邮箱", content="你好", own=False)
    assert cm["type"] == "chat.msg" and cm["own"] is False
    assert {"target", "sender", "name", "content", "own"} <= set(cm)


def test_archive_state_fields():
    n = {"id": "root", "name": "通用根", "lifecycle": "active", "version": 1,
         "parent_id": "", "depth": 0, "capability_tags": [], "tools": [],
         "strategy_bias": "", "model_tier": "", "diff": "", "evidence_count": 0,
         "created_at": "", "prompt_suffix": ""}
    ar = archive_state(nodes=[n])
    assert ar["type"] == "archive.state" and ar["nodes"][0]["depth"] == 0


def test_evidence_recorded_fields():
    m = evidence_recorded("t", "r", 7, evidence_id="ev-1")
    assert m["type"] == "evidence.recorded" and m["seq"] == 7
    assert m["evidence_id"] == "ev-1" and m["recorded"] is True and m["error"] == ""
    bad = evidence_recorded("t", "r", 8, recorded=False, error="disk full")
    assert bad["recorded"] is False and bad["error"] == "disk full" and bad["evidence_id"] == ""


def test_v1_messages_unchanged():
    assert ready(tools=[], sessions=[], config={}, python="3")["protocol"] == PROTOCOL_VERSION
    s = status("t", "r", 0, "running", "")
    assert s["state"] == "running" and s["seq"] == 0
    e = event("t", "r", 1, "tool_call", {"tool": "now"})
    assert e["event"] == "tool_call"
    f = final("t", "r", 2, "答案")
    assert f["text"] == "答案"
    a = approval_request("t", "r", 3, "file_create", "确认执行该操作？", "{}")
    assert a["tool"] == "file_create"
    assert error("runtime", "boom")["stage"] == "runtime"


# ---- bootstrap 纯函数 ----

def test_clean_final_text_unwraps_tool_output():
    raw = "<tool_output><attribution>查询</attribution>结果数据</tool_output>\n\n结论"
    out = clean_final_text(raw)
    assert "结果数据" in out and "<tool_output" not in out and "<attribution>" not in out


def test_clean_final_text_collapses_blank_lines():
    assert clean_final_text("a\n\n\n\n\nb") == "a\n\nb"


def test_resolve_model_name_walks_wrappers():
    class Adapter:
        name = "算里 DeepSeek"

        def _config(self):
            return ("base", "key", "spark-x2.6")

    class Gateway:
        adapter = Adapter()

    class Expert:
        base = Gateway()

    assert resolve_model_name(Expert()) == "spark-x2.6"

    class DemoModel:
        pass

    assert resolve_model_name(DemoModel()) == "离线 Demo"


def test_agent_kwargs_builtin_tools_off(monkeypatch):
    monkeypatch.setenv("YOAI_BUILTIN_TOOLS", "0")
    kwargs = agent_kwargs(auto_approve=True)
    assert kwargs["builtin_tools"] is False and "policy" in kwargs


def test_clean_final_text_removes_legacy_dsml_blocks():
    """历史遗留 DSML（11-24 路由根治前）不显示乱码；正常提到 DSML 一词保留。"""
    raw = (
        "正常说明文字\n\n"
        "<｜｜DSML｜｜ calls> <｜｜DSML｜｜ invoke name=\"list_facts\"> "
        "<｜｜DSML｜｜ parameter name=\"reason\" string=\"true\">检查\n"
        "</｜｜DSML｜｜ parameter> </｜｜DSML｜｜ invoke> </｜｜DSML｜｜ calls>"
    )
    out = clean_final_text(raw)
    assert "正常说明文字" in out
    assert "DSML" not in out and "list_facts" not in out and "invoke" not in out

    # 模型在正文里正常讨论 DSML 时不能误删
    prose = "DSML 块被解析、被发出去了，但没有结果块回来。"
    assert clean_final_text(prose) == prose


def test_thinking_store_append_load_and_trim(tmp_path):
    """thinking 持久化：按会话隔离、可读回、上限裁剪。"""
    from yoai.thinking_store import MAX_RECORDS, ThinkingStore

    store = ThinkingStore(tmp_path)
    store.append(session_id="s1", run_id="r1", text="思考一", user_input="问题一")
    store.append(session_id="s1", run_id="r2", text="思考二", user_input="问题二")
    store.append(session_id="s2", run_id="r3", text="别的会话", user_input="问题三")

    s1 = store.load("s1")
    assert len(s1) == 2 and s1[0]["text"] == "思考一" and s1[1]["input"] == "问题二"
    assert len(store.load("s2")) == 1
    assert store.load("missing") == []

    # 上限裁剪保留最近记录
    for i in range(MAX_RECORDS + 5):
        store.append(session_id="s1", run_id=f"r{i}", text=f"t{i}")
    assert len(store.load("s1")) == MAX_RECORDS
    assert store.load("s1")[-1]["text"] == f"t{MAX_RECORDS + 4}"


def test_thinking_store_append_load_and_trim(tmp_path):
    """thinking 持久化：按会话隔离、可读回、上限裁剪。"""
    from yoai.thinking_store import MAX_RECORDS, ThinkingStore

    store = ThinkingStore(tmp_path)
    store.append(session_id="s1", run_id="r1", text="思考一", user_input="问题一")
    store.append(session_id="s1", run_id="r2", text="思考二", user_input="问题二")
    store.append(session_id="s2", run_id="r3", text="别的会话", user_input="问题三")

    s1 = store.load("s1")
    assert len(s1) == 2 and s1[0]["text"] == "思考一" and s1[1]["input"] == "问题二"
    assert len(store.load("s2")) == 1
    assert store.load("missing") == []

    # 上限裁剪保留最近记录
    for i in range(MAX_RECORDS + 5):
        store.append(session_id="s1", run_id=f"r{i}", text=f"t{i}")
    assert len(store.load("s1")) == MAX_RECORDS
    assert store.load("s1")[-1]["text"] == f"t{MAX_RECORDS + 4}"


def test_thinking_store_records_duration_for_turns_without_thinking(tmp_path):
    from yoai.thinking_store import ThinkingStore
    store = ThinkingStore(tmp_path)
    store.append(session_id="s1", run_id="r1", text="", user_input="直接回答", duration_ms=27000)
    rows = store.load("s1")
    assert len(rows) == 1
    assert rows[0]["input"] == "直接回答"
    assert rows[0]["duration_ms"] == 27000
    assert rows[0]["text"] == ""


@pytest.mark.asyncio
async def test_task_queue_runs_serially_and_skips_cancelled(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    import yoai_runtime as runtime_mod
    from yoai_runtime import Runtime

    rt = Runtime.__new__(Runtime)
    rt.tasks = {}
    rt.task_queue = __import__("collections").deque()
    rt._active_chat_run = None
    rt._queue_pumping = False
    rt._active_task_id = ""
    rt._active_run_id = ""
    rt._user_cancelled = set()
    rt.seq = Seq()
    rt.stream_text = {}
    rt.think_buffer = {}
    rt.scheduler = None
    rt.inflight = None
    rt.evidence_store = None
    rt.file_changes = None
    rt.thinking_store = None
    rt.sessions = None
    rt._trial_for_task = lambda _input: None

    sent = []
    async def fake_send(msg):
        sent.append(msg)
    async def fake_snapshot():
        return None
    monkeypatch.setattr(rt, "send", fake_send)
    monkeypatch.setattr(rt, "_push_snapshot", fake_snapshot)
    monkeypatch.setattr(rt, "_ensure_agent", lambda: None)
    monkeypatch.setattr(runtime_mod, "_claim_guard_enabled", lambda: False)

    class FakeAgent:
        change_context = {}
        active = 0
        peak = 0
        order = []
        async def astream(self, text):
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.order.append(text)
            try:
                await asyncio.sleep(0.02)
                yield SimpleNamespace(type=SimpleNamespace(value="done"),
                                      data={"final_text": f"答:{text}"})
            finally:
                self.active -= 1

    agent = FakeAgent()
    rt.agent = agent
    await rt.start_task("t1", "r1", "第一问")
    await rt.start_task("t2", "r2", "第二问")
    await rt.start_task("t3", "r3", "第三问")
    assert [m["run_id"] for m in sent if m.get("type") == "status" and m.get("state") == "queued"] == ["r2", "r3"]
    await rt.cancel_task("t3", "r3")
    for _ in range(300):
        if not rt.task_queue and rt._active_chat_run is None and not rt.tasks:
            break
        await asyncio.sleep(0.005)
    assert rt.task_queue == type(rt.task_queue)()
    assert rt._active_chat_run is None
    assert agent.order == ["第一问", "第二问"]
    assert agent.peak == 1
    assert [m["run_id"] for m in sent if m.get("type") == "final"] == ["r1", "r2"]
    assert any(m.get("type") == "status" and m.get("run_id") == "r3"
               and m.get("state") == "cancelled" for m in sent)


# ---- model.config 协议（2026-12-09 配置页） ----

def test_model_config_message_carries_masked_config_only():
    cfg = {"backend": "openai", "base_url": "https://example.test/v1",
           "api_key": "sk-***abcd", "model": "m1", "configured": True}
    msg = model_config(config=cfg)
    assert msg["type"] == "model.config"
    assert msg["config"] == cfg
    assert "sk-***abcd" in json.dumps(msg) and "synthetic" not in json.dumps(msg)


def test_model_config_ack_optional_config():
    a = model_config_ack(message="已保存")
    assert a["type"] == "model.config_ack" and "config" not in a
    b = model_config_ack(message="已保存", config={"configured": True})
    assert b["config"]["configured"] is True


def test_runtime_slash_commands_help_compact_clear_and_unknown(tmp_path, monkeypatch):
    """Runtime._run_slash_command：不进历史、直接回 final、/compact 写回摘要。"""
    import asyncio
    import yoai_runtime as rt

    class FakeAgent:
        def __init__(self):
            self.compact_calls = []

        async def compact_now(self, instruction=""):
            self.compact_calls.append(instruction)
            if instruction == "空":
                return {"ok": False, "error": "当前上下文为空，无需压缩"}
            return {"ok": True, "summary": "摘要正文", "compacted_messages": 4,
                    "compacted_chars": 120, "summary_chars": 4, "context_chars_after": 4}

    r = rt.Runtime.__new__(rt.Runtime)
    r.agent = FakeAgent()
    r.seq = rt.Seq()
    r.tasks = {}
    r.model_options = {"m1": "模型一", "m2": "模型二"}
    r.model_id = "m1"
    r.sessions = None
    r.actions = None
    r.scheduler = None
    r._model_name = lambda: "模型一"
    sent = []

    async def fake_send(msg):
        sent.append(msg)

    monkeypatch.setattr(r, "send", fake_send)
    monkeypatch.setattr(r, "_push_snapshot", lambda: asyncio.sleep(0))
    monkeypatch.setattr(r, "_push_permission_state", lambda: asyncio.sleep(0))

    async def run(text):
        from yoai.commands import parse_command
        sent.clear()
        await r._run_slash_command("t1", "r1", parse_command(text), text)
        return {m["type"]: m for m in sent if m["type"] in ("final", "status")}

    out = asyncio.run(run("/help"))
    assert "可用指令" in out["final"]["text"] and "/compact" in out["final"]["text"]
    assert out["status"]["state"] == "done"
    assert r.agent.compact_calls == []

    out = asyncio.run(run("/compact 保留接口设计"))
    assert r.agent.compact_calls == ["保留接口设计"]
    assert "已压缩上下文" in out["final"]["text"] and "摘要正文" in out["final"]["text"]

    out = asyncio.run(run("/compact 空"))
    assert "为空" in out["final"]["text"]

    out = asyncio.run(run("/nope"))
    assert "未知指令" in out["final"]["text"]

    out = asyncio.run(run("/status"))
    assert "模型：m1" in out["final"]["text"]
    out = asyncio.run(run("/model"))
    assert "m2" in out["final"]["text"]


@pytest.mark.asyncio
async def test_task_timeout_saves_checkpoint_and_usage(monkeypatch, tmp_path):
    """超过总时长上限：中止任务、保存断点、推给前端并记录用量日志。"""
    import asyncio
    from types import SimpleNamespace
    import yoai_runtime as runtime_mod
    from yoai.run_checkpoints import RunCheckpoints

    monkeypatch.setattr(runtime_mod, "_data_dir", lambda: tmp_path)
    monkeypatch.setattr(runtime_mod, "_task_timeout_s", lambda: 0.35)
    monkeypatch.setattr(runtime_mod, "_claim_guard_enabled", lambda: False)
    data = tmp_path / "data"
    rt = runtime_mod.Runtime()
    rt.sessions = SimpleNamespace(current=SimpleNamespace(id="s1", name="会话一", mode="chat", agent_mode="normal"))
    rt._trial_for_task = lambda _input: None
    rt.checkpoints = RunCheckpoints(data)
    sent = []
    async def fake_send(msg):
        sent.append(msg)
    async def fake_snapshot():
        return None
    monkeypatch.setattr(rt, "send", fake_send)
    monkeypatch.setattr(rt, "_push_snapshot", fake_snapshot)

    class SlowAgent:
        change_context = {}
        async def astream(self, _text):
            yield SimpleNamespace(type=SimpleNamespace(value="tool_call"),
                                  data={"tool": "grep_search", "args": {"q": "x"}})
            await asyncio.sleep(5)
            yield SimpleNamespace(type=SimpleNamespace(value="done"), data={"final_text": "晚了"})

    rt.agent = SlowAgent()
    await rt.start_task("t1", "r1", "把测试修好")
    for _ in range(800):
        if not rt.tasks and rt._active_chat_run is None:
            break
        await asyncio.sleep(0.01)

    cp = rt.checkpoints.get("r1")
    assert cp is not None and cp["reason"] == "timeout"
    assert cp["tools"] == ["grep_search"] and cp["session_id"] == "s1"
    assert any(m.get("type") == "task.checkpoints" and any(i["run_id"] == "r1" for i in m["items"])
               for m in sent)
    assert any(m.get("type") == "status" and m.get("state") == "failed" and "断点" in m.get("detail", "")
               for m in sent)
    usage = tmp_path / "runs" / "usage.jsonl"
    assert usage.exists()
    import json
    row = json.loads(usage.read_text(encoding="utf-8").splitlines()[-1])
    assert row["run_id"] == "r1" and row["status"] == "timeout"
    assert row["session_id"] == "s1" and row["session_name"] == "会话一"
    assert row["tool_calls"] == 1 and row["tool_failures"] == 0
    assert row["model_calls"] == 0 and row["tool_duration_ms"] == 0


@pytest.mark.asyncio
async def test_usage_commands_report_and_budget(monkeypatch, tmp_path):
    """usage.get 推聚合报告；usage.set_budget 写入 config 并回推新预算状态。"""
    import time
    import yoai_runtime as runtime_mod

    monkeypatch.setattr(runtime_mod, "_data_dir", lambda: tmp_path)
    usage = tmp_path / "runs" / "usage.jsonl"
    usage.parent.mkdir(parents=True, exist_ok=True)
    usage.write_text(json.dumps({
        "run_id": "r1", "task_id": "t1", "session_id": "s1", "session_name": "测试会话",
        "model_id": "m1", "status": "done", "duration_ms": 800,
        "prompt_tokens": 80, "completion_tokens": 40, "total_tokens": 120,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }, ensure_ascii=False) + "\n", encoding="utf-8")

    rt = runtime_mod.Runtime()
    sent = []
    async def fake_send(msg):
        sent.append(msg)
    monkeypatch.setattr(rt, "send", fake_send)

    await rt.handle({"type": "usage.get"})
    assert sent[-1]["type"] == "usage.state"
    report = sent[-1]["report"]
    assert report["windows"]["today"]["runs"] == 1
    assert report["windows"]["today"]["total_tokens"] == 120
    assert report["budget"]["state"] == "off"

    await rt.handle({"type": "usage.set_budget", "daily_token_limit": 5000})
    assert sent[-1]["type"] == "usage.state"
    budget = sent[-1]["report"]["budget"]
    assert budget["daily_token_limit"] == 5000
    assert budget["used_today"] == 120 and budget["remaining"] == 4880
    assert budget["state"] == "ok"
    cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert cfg["usage_daily_token_budget"] == 5000

    await rt.handle({"type": "usage.set_budget", "daily_token_limit": 0})
    assert sent[-1]["report"]["budget"]["state"] == "off"


# ---- 模型指纹定时监控（用户可设定间隔，默认关闭） ----

def test_model_fingerprint_event_and_schedule_ack_fields():
    a = model_config_ack(message="已保存", fingerprint_schedule={"enabled": True})
    assert a["type"] == "model.config_ack"
    assert a["fingerprint_schedule"]["enabled"] is True
    ev = model_fingerprint_event(
        fingerprint={"ok": True, "message": "ok"},
        schedule={"enabled": True, "next_run_at": "2026-12-18T12:00:00Z"},
        alert=False,
        trend={"key": "provider:p1", "items": []},
    )
    assert ev["type"] == "model.fingerprint_event"
    assert ev["alert"] is False
    assert ev["trend"]["key"] == "provider:p1"


@pytest.mark.asyncio
async def test_runtime_scheduled_fingerprint_runs_only_when_due(monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone
    import yoai_runtime as runtime_mod
    from yoai import model_fingerprint as mf
    from yoai import model_fingerprint_schedule as sched

    monkeypatch.setattr(runtime_mod, "_data_dir", lambda: tmp_path)
    rt = runtime_mod.Runtime()
    sent = []
    async def fake_send(msg):
        sent.append(msg)
    monkeypatch.setattr(rt, "send", fake_send)
    base = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    sched.set_schedule(tmp_path, {
        "enabled": True, "interval_minutes": 60, "samples": 1,
    }, now=base)
    calls = []
    def fake_run(patch, data_dir, *, provider_id="", provider_name="", samples=1, transport=None):
        calls.append({"patch": patch, "samples": samples, "provider_id": provider_id})
        return {
            "ok": True, "key": "provider:p1", "provider": {},
            "message": "指纹测量完成：8/8 通过，与基线一致", "error": "",
            "snapshot": {"id": "fp1"}, "comparison": {"verdict": "stable", "reasons": []},
            "history_count": 1,
        }
    monkeypatch.setattr(mf, "run_fingerprint", fake_run)
    monkeypatch.setattr(mf, "fingerprint_history", lambda *a, **k: {
        "key": "provider:p1", "baseline_id": "", "baseline_at": "",
        "history_count": 1, "items": [],
    })

    assert await rt._run_scheduled_fingerprint_if_due(now=base + timedelta(minutes=30)) is None
    assert calls == [] and sent == []

    result = await rt._run_scheduled_fingerprint_if_due(now=base + timedelta(minutes=60))
    assert result and result["ok"] is True
    assert len(calls) == 1 and calls[0]["samples"] == 1
    assert sent[-1]["type"] == "model.fingerprint_event"
    ev = sent[-1]
    assert ev["alert"] is False
    assert ev["schedule"]["last_verdict"] == "stable"
    assert ev["schedule"]["next_run_at"] == "2026-12-18T12:00:00Z"
    assert "api_key" not in json.dumps(ev) and "sk-" not in json.dumps(ev)

    # 下一次运行时间已推进，不会重复触发
    assert await rt._run_scheduled_fingerprint_if_due(now=base + timedelta(minutes=61)) is None
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_runtime_fingerprint_schedule_set_validates_and_acks(monkeypatch, tmp_path):
    import yoai_runtime as runtime_mod

    monkeypatch.setattr(runtime_mod, "_data_dir", lambda: tmp_path)
    rt = runtime_mod.Runtime()
    sent = []
    async def fake_send(msg):
        sent.append(msg)
    monkeypatch.setattr(rt, "send", fake_send)
    monkeypatch.setattr(rt, "_ensure_fingerprint_monitor", lambda: None)

    await rt._handle_model_config("model.fingerprint_schedule_set", {
        "enabled": True, "interval_minutes": 360, "samples": 1,
    })
    ack = sent[-1]
    assert ack["type"] == "model.config_ack"
    assert ack["fingerprint_schedule"]["enabled"] is True
    assert ack["fingerprint_schedule"]["interval_minutes"] == 360
    assert ack["fingerprint_schedule"]["next_run_at"]
    assert "启用" in ack["message"] or "开启" in ack["message"]

    await rt._handle_model_config("model.fingerprint_schedule_set", {
        "enabled": True, "interval_minutes": 1, "samples": 1,
    })
    assert sent[-1]["type"] == "error" and sent[-1]["stage"] == "model"
    assert "间隔" in sent[-1]["message"]


def test_move_session_project(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock, Mock
    from yoai_runtime import Runtime
    from yoai.session import SessionManager

    def load():
        return SessionManager(tmp_path, model_factory=lambda: None)

    rt = Runtime.__new__(Runtime)
    rt.sessions = load()
    session = rt.sessions.create("保留历史")
    current = rt.sessions.create("当前")
    rt.sessions._agents[session.id] = object()
    rt.projects = {"p": object(), "q": object()}
    rt.tasks, rt.scheduler = {}, None
    rt._ensure_agent = rt._sync_permission_for_session = Mock()
    rt._push_snapshot, rt._push_permission_state, rt.send = AsyncMock(), AsyncMock(), AsyncMock()

    def move(sid, pid):
        asyncio.run(rt.handle(dict(type="session.move", session_id=sid, project_id=pid)))

    move(session.id, "p")
    assert session.id not in rt.sessions._agents
    assert load().current.id == current.id
    assert load().get(session.id).project_id == "p"
    move(session.id, "missing")
    assert load().get(session.id).project_id == "p"
    rt.tasks = {"busy": Mock(done=lambda: False)}
    move(session.id, "q")
    assert load().get(session.id).project_id == "p"
    rt.tasks.clear()
    move(session.id, "q")
    assert load().get(session.id).project_id == "q"
    rt.sessions.current_agent = Mock(side_effect=lambda: (rt.sessions._save_index(), object())[1])
    move(current.id, "p")
    assert load().current.mode == "project"
    assert load().current.project_id == "p"
    assert rt.send.await_count == 2
