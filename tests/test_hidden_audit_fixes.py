"""「不可直观看见」机制问题回归测试：

1. 慢探测在跑时，task.cancel 不被队头阻塞；探测自身的 ack 仍会送达
2. MCP 重载同域严格保序，且 refresh 挪到 worker 线程不再冻结 asyncio 事件循环
3. EvidenceStore.query 支持按 session_id 在反序列化前过滤，结果与全量过滤一致
4. 运行中切换会话：thinking / checkpoint / trace 仍写回原会话，收尾后内存字典与 seq 计数器清理
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))
sys.path.insert(0, str(_ROOT / "apps" / "desktop-tauri" / "runtime"))

import yoai_runtime  # noqa: E402
import yoai.model_config as mc  # noqa: E402
from yoai.evidence.store import EvidenceStore  # noqa: E402
from test_e2e_journey import make_runtime, collect  # noqa: E402


@pytest.mark.asyncio
async def test_slow_probe_does_not_block_cancel(monkeypatch):
    rt = yoai_runtime.Runtime()

    def slow_test(patch):
        time.sleep(0.5)
        return True, "ok"

    class FakeCfg:
        def __init__(self, _):
            pass

        def resolve_key(self, pid, k):
            return k

        def masked(self):
            return {}

    monkeypatch.setattr(rt, "_test_model_config", slow_test)
    monkeypatch.setattr(mc, "ModelConfig", FakeCfg)
    out: list[dict] = []

    async def fake_send(msg):
        out.append(msg)

    rt.send = fake_send
    cancelled_at: list[float] = []

    async def long_job():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled_at.append(time.monotonic())
            raise

    job = asyncio.create_task(long_job())
    rt.tasks["r1"] = job
    queue: asyncio.Queue = asyncio.Queue()
    bg_tasks: set[asyncio.Task] = set()
    consumer = asyncio.create_task(yoai_runtime._command_consumer(rt, queue, bg_tasks))

    await queue.put({"type": "model.config_test", "ticket": "t1", "patch": {"model": "m"}})
    await asyncio.sleep(0.03)
    t0 = time.monotonic()
    await queue.put({"type": "task.cancel", "task_id": "t1", "run_id": "r1"})
    await asyncio.wait_for(asyncio.gather(job, return_exceptions=True), timeout=1.0)
    cancel_latency = time.monotonic() - t0
    assert cancel_latency < 0.25, f"慢探测阻塞了取消：等了 {cancel_latency:.3f}s"

    # 等慢探测后台任务完成，确认 ack 依然送达
    for _ in range(100):
        if any(m.get("type") == "model.config_ack" for m in out):
            break
        await asyncio.sleep(0.02)
    assert any(m.get("type") == "model.config_ack" for m in out)
    assert cancelled_at

    await queue.put({"type": "__eof__"})
    await asyncio.wait_for(consumer, timeout=2.0)
    if bg_tasks:
        await asyncio.gather(*list(bg_tasks), return_exceptions=True)


@pytest.mark.asyncio
async def test_mcp_reload_serialized_in_domain_but_fast_lane_open(monkeypatch):
    rt = yoai_runtime.Runtime()
    windows: list[tuple[str, float, float]] = []
    monkeypatch.setattr(rt, "_mcp_ack_state", lambda m: None, raising=False)

    # 用 monkeypatch 拦截 handle 中 mcp.reload 分支太重，直接用假 mcp_manager + 真 handle
    class FakeMgr:
        def refresh(self):
            t_start = time.monotonic()
            time.sleep(0.2)
            windows.append(("reload", t_start, time.monotonic()))
            return []

        def status(self):
            return {"servers": []}

    rt.mcp_manager = FakeMgr()
    out: list[dict] = []

    async def fake_send(msg):
        out.append(msg)

    rt.send = fake_send
    cancelled_at: list[float] = []

    async def long_job():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled_at.append(time.monotonic())
            raise

    job = asyncio.create_task(long_job())
    rt.tasks["r1"] = job
    queue: asyncio.Queue = asyncio.Queue()
    bg_tasks: set[asyncio.Task] = set()
    consumer = asyncio.create_task(yoai_runtime._command_consumer(rt, queue, bg_tasks))

    await queue.put({"type": "mcp.reload"})
    await asyncio.sleep(0.03)
    t0 = time.monotonic()
    await queue.put({"type": "task.cancel", "task_id": "t1", "run_id": "r1"})
    await queue.put({"type": "mcp.reload"})
    await asyncio.gather(job, return_exceptions=True)
    assert time.monotonic() - t0 < 0.15

    # 等两次 reload 都完成
    for _ in range(100):
        if len(windows) == 2:
            break
        await asyncio.sleep(0.02)
    assert len(windows) == 2
    # 同域第二次 reload 必须严格晚于第一次结束
    assert windows[1][1] >= windows[0][2] - 0.005, f"MCP 重载未保序：{windows}"

    await queue.put({"type": "__eof__"})
    await asyncio.wait_for(consumer, timeout=2.0)
    if bg_tasks:
        await asyncio.gather(*list(bg_tasks), return_exceptions=True)


@pytest.mark.asyncio
async def test_mcp_refresh_does_not_freeze_event_loop():
    rt = yoai_runtime.Runtime()

    class FakeMgr:
        def refresh(self):
            time.sleep(0.25)
            return []

        def status(self):
            return {"servers": []}

    rt.mcp_manager = FakeMgr()
    rt.send = lambda msg: asyncio.sleep(0)

    gaps: list[float] = []

    async def heartbeat():
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.01)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    hb = asyncio.create_task(heartbeat())
    await asyncio.sleep(0.03)
    await rt.handle({"type": "mcp.reload"})
    hb.cancel()
    with pytest.raises(asyncio.CancelledError):
        await hb
    assert max(gaps) < 0.12, f"事件循环被 MCP refresh 卡住：最大间隔 {max(gaps):.3f}s"


def test_evidence_query_by_session_matches_full_filter(tmp_path):
    st = EvidenceStore(tmp_path / "evidence.json")
    st._evidence = {
        str(i): {
            "id": f"ev{i}", "session_id": f"s{i % 3}", "sample_class": "evolution" if i % 2 else "user",
            "task": f"task {i}", "task_fingerprint": f"fp{i}", "fingerprint_tags": [f"t{i}"],
            "created_at": f"2026-01-01T00:00:{i:02d}",
        }
        for i in range(30)
    }
    st._loaded = True
    expected = [e for e in st.query() if e.session_id == "s2"]
    got = st.query(session_id="s2")
    assert [e.id for e in got] == [e.id for e in expected]
    assert got


class _SlowSwitchAgent:
    def __init__(self, gate: asyncio.Event):
        self.gate = gate
        self.memory_items = [{"role": "user", "content": "原始问题"}]

    async def astream(self, task: str):
        yield SimpleNamespace(type=SimpleNamespace(value="tool_call"),
                              data={"tool": "shell_run", "arguments": {"command": "echo hi"}})
        await self.gate.wait()
        yield SimpleNamespace(type=SimpleNamespace(value="thinking"), data={"text": "被切会话打断的思考"})
        yield SimpleNamespace(type=SimpleNamespace(value="done"), data={"final_text": "完成"})

    def list_tools(self):
        return []

    def _config(self):
        return ("", "", "fake-model")

    @property
    def core(self):
        items = self.memory_items
        return SimpleNamespace(memory=SimpleNamespace(
            history=lambda: list(items), history_full=lambda: list(items)))

    @property
    def context(self):
        return SimpleNamespace(list_all=lambda: {})

    @property
    def goals(self):
        return SimpleNamespace(list_goals=lambda: [])


@pytest.mark.asyncio
async def test_session_switch_mid_run_writes_to_origin_session(tmp_path):
    gate = asyncio.Event()
    agent_a = _SlowSwitchAgent(gate)
    rt = make_runtime(store_dir=tmp_path)
    rt.agent = agent_a
    rt.sessions.current = SimpleNamespace(id="s1", name="会话A")
    thinking_calls: list[dict] = []
    cp_calls: list[dict] = []
    trace_calls: list[dict] = []
    rt.thinking_store = SimpleNamespace(append=lambda **kw: thinking_calls.append(kw), load=lambda *a, **k: [])
    rt.checkpoints = SimpleNamespace(save=lambda **kw: cp_calls.append(kw), list=lambda: [])
    rt.trace_store = SimpleNamespace(append=lambda **kw: trace_calls.append(kw))
    rt._run_shell_cmds = {}
    collect(rt)

    await rt.start_task("t1", "r1", "问题A")
    task_id, run_id = "t1", "r1"
    # 等它进入流式循环并触发 tool_call
    for _ in range(100):
        if rt._run_shell_cmds.get(run_id):
            break
        await asyncio.sleep(0.01)
    assert rt._run_shell_cmds.get(run_id) == ["echo hi"]

    # 模拟用户在任务运行中切到会话 B：sessions.current 与 rt.agent 同时改变
    rt.sessions.current = SimpleNamespace(id="s2", name="会话B")
    rt.agent = _SlowSwitchAgent(asyncio.Event())
    gate.set()

    task_obj = rt.tasks.get(run_id)
    assert task_obj is not None
    await asyncio.wait_for(asyncio.shield(task_obj), timeout=3.0)
    # 等 done callback (_after_run) 执行
    for _ in range(50):
        if run_id not in rt.tasks:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.02)

    assert thinking_calls, "finally 应写 thinking"
    assert all(c["session_id"] == "s1" for c in thinking_calls), thinking_calls
    assert all(c["session_id"] == "s1" for c in trace_calls), trace_calls
    assert (task_id, run_id) not in rt.seq._counters
    assert run_id not in rt._run_shell_cmds
    assert run_id not in rt._user_cancelled
