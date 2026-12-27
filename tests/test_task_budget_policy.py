"""单次任务预算与防死循环策略测试（2026-12-27）。

覆盖：
- 默认不限硬停（Core Budget 为 None），显式配置或环境变量才启用硬上限；
- 策略保存白名单与类型/范围钳制、已存在 agent 热刷新；
- call_ledger 监听器回调/注销/异常隔离；
- 真实驱动 runtime ``_start_task_now`` 主循环：
  1) 超软预算只推 ``budget.notice`` 给 UI，任务继续跑到 done，且提醒绝不进入模型输入；
  2) 连续 N 次相同工具+相同参数触发防死循环保险丝，立即中断流并标 cancelled、给出说明；
  3) 参数不同或关闭保险丝时不误杀。
"""
from __future__ import annotations

import asyncio
import sys
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_RUNTIME_DIR = Path(__file__).resolve().parents[1] / "apps" / "desktop-tauri" / "runtime"
if str(_RUNTIME_DIR) not in sys.path:
    sys.path.insert(0, str(_RUNTIME_DIR))

from protocol import Seq, budget_notice, budget_policy  # noqa: E402
from runtime_handle_misc import RuntimeHandleMiscMixin  # noqa: E402
import runtime_handle_misc as misc_mod  # noqa: E402
import runtime_tasks as rt_mod  # noqa: E402
from runtime_tasks import RuntimeTaskMixin, _tool_call_signature  # noqa: E402

from yoai.models.call_ledger import (  # noqa: E402
    add_call_listener,
    clear_memory_ledger,
    current_run_id,
    record_call,
    remove_call_listener,
)
from yoai.task_budget_policy import (  # noqa: E402
    DEFAULT_POLICY,
    apply_budget_to_agent,
    build_hard_budget,
    load_policy,
    save_policy_patch,
)


@pytest.fixture(autouse=True)
def _clean_env_and_ledger(monkeypatch, tmp_path):
    for k in ("YOAI_TASK_BUDGET_TOKENS", "YOAI_TASK_MAX_TOOL_CALLS", "YOAI_TASK_MAX_MODEL_CALLS"):
        monkeypatch.delenv(k, raising=False)
    clear_memory_ledger()
    monkeypatch.setattr(rt_mod, "runtime_data_dir", lambda: tmp_path)
    monkeypatch.setattr(misc_mod, "runtime_data_dir", lambda: tmp_path)
    yield
    clear_memory_ledger()


# ---- 纯策略层 ----

def test_default_policy_means_no_hard_budget(tmp_path):
    p = load_policy(tmp_path)
    assert p["task_budget_unlimited"] is True
    assert p["task_budget_soft_limit"] == 200_000
    assert p["task_loop_guard_enabled"] is True
    assert p["task_loop_guard_max_repeat"] == 6
    assert build_hard_budget(tmp_path, environ={}) is None


def test_agent_kwargs_default_omits_budget_and_opt_in_hard_limit(tmp_path, monkeypatch):
    from yoai.bootstrap import agent_kwargs

    monkeypatch.delenv("YOAI_BUILTIN_TOOLS", raising=False)
    kw = agent_kwargs(tmp_path)
    assert "budget" not in kw  # 默认不再往 Core 传硬预算，任务不会因 token 耗尽熔断

    save_policy_patch(tmp_path, {
        "task_budget_unlimited": False,
        "task_hard_max_tokens": 500_000,
        "task_hard_max_tool_calls": 120,
        "task_hard_max_model_calls": 90,
    })
    kw2 = agent_kwargs(tmp_path)
    assert kw2["budget"].max_tokens == 500_000
    assert kw2["budget"].max_tool_calls == 120
    assert kw2["budget"].max_model_calls == 90

    # 环境变量显式指定时优先于「不限预算」配置
    save_policy_patch(tmp_path, {"task_budget_unlimited": True})
    monkeypatch.setenv("YOAI_TASK_BUDGET_TOKENS", "12345")
    monkeypatch.setenv("YOAI_TASK_MAX_TOOL_CALLS", "7")
    monkeypatch.setenv("YOAI_TASK_MAX_MODEL_CALLS", "9")
    kw3 = agent_kwargs(tmp_path)
    assert kw3["budget"].max_tokens == 12345
    assert kw3["budget"].max_tool_calls == 7
    assert kw3["budget"].max_model_calls == 9


def test_save_policy_patch_whitelist_and_clamp(tmp_path):
    merged = save_policy_patch(tmp_path, {
        "task_budget_unlimited": "false",
        "task_budget_soft_limit": -5,
        "task_loop_guard_max_repeat": 1,
        "evil_key": "should-not-persist",
    })
    assert merged["task_budget_unlimited"] is False
    assert merged["task_budget_soft_limit"] == 0
    assert merged["task_loop_guard_max_repeat"] == 2
    assert "evil_key" not in merged
    assert load_policy(tmp_path) == merged


def test_apply_budget_to_agent_hot_updates_core_and_loop(tmp_path):
    core = SimpleNamespace(budget="old", _loop=SimpleNamespace(budget="old"))
    agent = SimpleNamespace(core=core)
    save_policy_patch(tmp_path, {"task_budget_unlimited": False, "task_hard_max_tokens": 888})
    b = apply_budget_to_agent(agent, tmp_path)
    assert b is not None and b.max_tokens == 888
    assert core.budget is b and core._loop.budget is b

    save_policy_patch(tmp_path, {"task_budget_unlimited": True})
    apply_budget_to_agent(agent, tmp_path)
    assert core.budget is None and core._loop.budget is None


def test_call_ledger_listener_callback_isolation_and_removal():
    seen: list[dict[str, Any]] = []

    def bad_listener(row: dict[str, Any]) -> None:
        raise RuntimeError("listener boom")

    def good_listener(row: dict[str, Any]) -> None:
        seen.append(dict(row))

    add_call_listener(bad_listener)
    add_call_listener(good_listener)
    try:
        out = record_call({"run_id": "r-x", "total_tokens": 10, "ok": True}, path=None)
        assert out["total_tokens"] == 10
        assert len(seen) == 1 and seen[0]["run_id"] == "r-x"
        remove_call_listener(good_listener)
        remove_call_listener(bad_listener)
        record_call({"run_id": "r-x", "total_tokens": 5, "ok": True}, path=None)
        assert len(seen) == 1  # 注销后不再回调
    finally:
        remove_call_listener(good_listener)
        remove_call_listener(bad_listener)


def test_tool_call_signature_key_order_independent():
    assert _tool_call_signature("t", {"a": 1, "b": 2}) == _tool_call_signature("t", {"b": 2, "a": 1})
    assert _tool_call_signature("t", {"a": 1}) != _tool_call_signature("t", {"a": 2})
    assert _tool_call_signature("t1", {}) != _tool_call_signature("t2", {})


# ---- IPC 配置读写 ----

@pytest.mark.asyncio
async def test_misc_ipc_budget_policy_get_and_set(tmp_path):
    sent: list[dict[str, Any]] = []

    class FakeHost(RuntimeHandleMiscMixin):
        async def send(self, msg: dict[str, Any]) -> None:
            sent.append(msg)

    host = FakeHost()
    handled = await host._handle_misc_commands({"type": "budget.policy_set", "patch": {
        "task_budget_soft_limit": 50_000, "task_loop_guard_max_repeat": 4,
    }}, "budget.policy_set", "", "")
    assert handled is True
    assert sent[-1]["type"] == "budget.policy"
    assert sent[-1]["policy"]["task_budget_soft_limit"] == 50_000
    assert sent[-1]["policy"]["task_loop_guard_max_repeat"] == 4

    await host._handle_misc_commands({"type": "budget.policy_get"}, "budget.policy_get", "", "")
    assert sent[-1]["type"] == "budget.policy"
    assert sent[-1]["policy"]["task_loop_guard_max_repeat"] == 4

    assert budget_policy(policy=load_policy(tmp_path))["type"] == "budget.policy"
    bn = budget_notice("t", "r", used_tokens=1, soft_limit=2)
    assert "seq" not in bn and bn["used_tokens"] == 1


# ---- 真实主循环集成测试 ----

class _FakeAgent:
    def __init__(self, script: Any) -> None:
        self.model = None
        self.script = script
        self.seen_inputs: list[str] = []
        self.yielded_events = 0

    async def astream(self, text: str):
        self.seen_inputs.append(text)
        async for item in self.script(text):
            self.yielded_events += 1
            yield item


class _FakeRuntime(RuntimeTaskMixin):
    def __init__(self, tmp_path: Path, agent: _FakeAgent) -> None:
        self.agent = agent
        self.model_id = "test-model"
        self.seq = Seq()
        self.sent: list[dict[str, Any]] = []
        self.tasks: dict[str, asyncio.Task] = {}
        self.task_queue: deque = deque()
        self.stream_text: dict[str, str] = {}
        self.think_buffer: dict[str, str] = {}
        self._user_cancelled: set[str] = set()
        self._active_chat_run: str | None = None
        self._active_task_id = ""
        self._active_run_id = ""
        self._queue_pumping = False
        self.inflight = None
        self.thinking_store = None
        self.scheduler = None
        self.business = None
        self.channel_host = None
        self.checkpoints = None
        self.evidence_store = None
        self.run_trace_store = None
        self.file_changes = None
        self.sessions = None
        self._tmp_path = tmp_path

    async def send(self, msg: dict[str, Any]) -> None:
        self.sent.append(msg)

    def _session_id(self) -> str:
        return "sess-test"

    def _ensure_agent(self) -> None:
        pass

    def _apply_agent_mode(self, agent: Any) -> None:
        pass

    def _mode_prompt_input(self, agent: Any, text: str) -> str:
        return text

    def _current_agent_mode(self) -> str:
        return "chat"

    def _trial_for_task(self, text: str) -> Any:
        return None

    async def _push_snapshot(self) -> None:
        pass

    async def _push_checkpoints(self) -> None:
        pass

    async def _persist_ui_error(self, *args: Any, **kwargs: Any) -> None:
        pass

    async def _capture_knowledge_after_run(self, *args: Any, **kwargs: Any) -> None:
        pass


def _ev(name: str, data: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(type=SimpleNamespace(value=name), data=data)


async def _run_harness(monkeypatch, tmp_path: Path, script: Any) -> tuple[_FakeRuntime, _FakeAgent]:
    # 关掉与测试无关的护栏追问，专注验证预算/保险丝本身
    monkeypatch.setattr(rt_mod, "runtime_self_check_enabled", lambda: False)
    monkeypatch.setattr(rt_mod, "runtime_verify_repair_enabled", lambda: False)
    monkeypatch.setattr(rt_mod, "runtime_action_guard_enabled", lambda: False)
    monkeypatch.setattr(rt_mod, "runtime_claim_guard_enabled", lambda: False)
    monkeypatch.setattr(rt_mod, "audit_security", lambda *a, **k: None) if hasattr(rt_mod, "audit_security") else None

    agent = _FakeAgent(script)
    host = _FakeRuntime(tmp_path, agent)
    await host._start_task_now("task-1", "run-1", "帮我完成这个长任务")
    for _ in range(200):
        t = host.tasks.get("run-1")
        if t is None or t.done():
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.05)  # 等 call_soon_threadsafe 投递的提醒协程落地
    return host, agent


@pytest.mark.asyncio
async def test_soft_budget_only_notifies_ui_and_never_stops_or_pollutes_model(monkeypatch, tmp_path):
    # 软预算设为 10 万，模型每次调用 8 万 token，共 4 次模型调用（累计 32 万，远超旧 20 万硬上限的翻倍）
    save_policy_patch(tmp_path, {"task_budget_soft_limit": 100_000})

    async def script(text: str):
        for i in range(4):
            record_call({
                "run_id": current_run_id.get(), "total_tokens": 80_000,
                "prompt_tokens": 78_000, "completion_tokens": 2_000, "ok": True,
            }, path=None)
            yield _ev("delta", {"text": f"第{i + 1}步进展。", "round": i})
            await asyncio.sleep(0.01)
        yield _ev("done", {"final_text": "全部 4 步已完成", "status": "ok", "model_calls": 4})

    host, agent = await _run_harness(monkeypatch, tmp_path, script)

    notices = [m for m in host.sent if m.get("type") == "budget.notice"]
    assert len(notices) == 1, f"超预算应只提醒一次，实际 {len(notices)} 次: {host.sent}"
    assert notices[0]["used_tokens"] >= 100_000
    assert notices[0]["soft_limit"] == 100_000

    statuses = [m["state"] for m in host.sent if m.get("type") == "status"]
    errs = [m for m in host.sent if m.get("type") == "error" or (m.get("type") == "event" and m.get("event") == "error")]
    assert statuses[-1] == "done", f"超预算不得硬停任务，状态流: {statuses}, 错误: {errs}"
    finals = [m for m in host.sent if m.get("type") == "final"]
    assert finals and finals[-1]["text"] == "全部 4 步已完成"

    # 关键红线：提醒绝不能喂给模型上下文
    joined_inputs = "\n".join(agent.seen_inputs)
    assert "预算" not in joined_inputs and "100" not in joined_inputs
    assert agent.seen_inputs == ["帮我完成这个长任务"]


@pytest.mark.asyncio
async def test_loop_guard_trips_on_identical_repeats_and_halts_stream(monkeypatch, tmp_path):
    save_policy_patch(tmp_path, {"task_loop_guard_max_repeat": 4})

    async def script(text: str):
        for i in range(10):
            yield _ev("tool_call", {"tool": "shell_run", "arguments": {"command": "dir"}, "call_id": str(i)})
            yield _ev("tool_result", {"tool": "shell_run", "status": "ok", "ok": True})
        yield _ev("done", {"final_text": "不应到达", "status": "ok"})

    host, agent = await _run_harness(monkeypatch, tmp_path, script)
    # 第 4 次相同 tool_call 即触发（第 4 次 tool_call 之后的 tool_result 尚未产出就被掐断）
    assert agent.yielded_events == 7, f"应在第 4 次 tool_call 立刻截停（3*2+1=7 个事件），实际 {agent.yielded_events}"

    loop_errors = [
        m for m in host.sent
        if m.get("type") == "event" and m.get("event") == "error" and m.get("data", {}).get("stage") == "loop_guard"
    ]
    assert len(loop_errors) == 1 and "shell_run" in loop_errors[0]["data"]["error"]
    statuses = [m for m in host.sent if m.get("type") == "status"]
    assert statuses[-1]["state"] == "cancelled"


@pytest.mark.asyncio
async def test_loop_guard_ignores_varied_args_and_respects_disable(monkeypatch, tmp_path):
    save_policy_patch(tmp_path, {"task_loop_guard_max_repeat": 4})

    async def varied_script(text: str):
        for i in range(8):
            yield _ev("tool_call", {"tool": "file_read", "arguments": {"path": f"f{i}.txt"}})
            yield _ev("tool_result", {"tool": "file_read", "status": "ok", "ok": True})
        yield _ev("done", {"final_text": "逐个读完了", "status": "ok"})

    host, _ = await _run_harness(monkeypatch, tmp_path, varied_script)
    assert [m for m in host.sent if m.get("type") == "status"][-1]["state"] == "done"

    # 显式关闭保险丝后，即使连续重复也不拦截
    save_policy_patch(tmp_path, {"task_loop_guard_enabled": False})

    async def repeat_script(text: str):
        for i in range(7):
            yield _ev("tool_call", {"tool": "now", "arguments": {}})
            yield _ev("tool_result", {"tool": "now", "status": "ok", "ok": True})
        yield _ev("done", {"final_text": "查完时间了", "status": "ok"})

    host2, _ = await _run_harness(monkeypatch, tmp_path, repeat_script)
    assert [m for m in host2.sent if m.get("type") == "status"][-1]["state"] == "done"


@pytest.mark.asyncio
async def test_late_budget_notice_dropped_once_run_closing(monkeypatch, tmp_path):
    """最后一次模型调用才超预算时不弹迟到提醒；_send_budget_notice_safe 拒绝已关闭 run。"""
    # 软预算 20 万：前两次模型调用合计 15 万不超，最后一次（第 3 次）加到 21 万超预算，
    # 但此时模型直接输出最终 done（没有后续工具步骤），不应弹提醒打扰交付。
    save_policy_patch(tmp_path, {"task_budget_soft_limit": 200_000})

    async def script(text: str):
        for i in range(2):
            record_call({"run_id": current_run_id.get(), "total_tokens": 75_000,
                         "prompt_tokens": 74_000, "completion_tokens": 1_000, "ok": True}, path=None)
            yield _ev("tool_call", {"tool": "file_read", "arguments": {"path": f"a{i}.txt"}})
            yield _ev("tool_result", {"tool": "file_read", "status": "ok", "ok": True})
        record_call({"run_id": current_run_id.get(), "total_tokens": 60_000,
                     "prompt_tokens": 59_000, "completion_tokens": 1_000, "ok": True}, path=None)
        yield _ev("done", {"final_text": "直接交付结果", "status": "ok"})

    host, _ = await _run_harness(monkeypatch, tmp_path, script)
    assert [m for m in host.sent if m.get("type") == "status"][-1]["state"] == "done"
    assert [m for m in host.sent if m.get("type") == "budget.notice"] == []

    # 直接测发送门控：已关闭或已移除的 run 一律丢弃
    host2 = _FakeRuntime(tmp_path, _FakeAgent(None))
    host2._budget_states = {"r-closed": {"closed": True}, "r-open": {"closed": False}}
    await host2._send_budget_notice_safe("t", "r-closed", 300_000, 200_000)
    await host2._send_budget_notice_safe("t", "r-missing", 300_000, 200_000)
    assert host2.sent == []
    await host2._send_budget_notice_safe("t", "r-open", 300_000, 200_000)
    assert len(host2.sent) == 1 and host2.sent[0]["type"] == "budget.notice"
