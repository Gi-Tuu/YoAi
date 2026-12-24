"""阶段 0 逐次调用账本、缓存上报标记、业务工具失败识别与 Core 自检告警测试。"""
from __future__ import annotations

import asyncio
import inspect
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_TAURI = _ROOT / "apps" / "desktop-tauri" / "runtime"
if str(_TAURI) not in sys.path:
    sys.path.insert(0, str(_TAURI))

from yoai.models import GatewayModelProvider  # noqa: E402
from yoai.models.call_ledger import (  # noqa: E402
    clear_memory_ledger,
    current_ledger_path,
    current_purpose,
    current_run_id,
    current_session_id,
    purpose_scope,
    summarize_run_calls,
)
from yoai.models.openai_compat_adapter import _extract_text, _normalize_usage  # noqa: E402
from runtime_helpers import _looks_like_tool_error_preview  # noqa: E402


def _fake_result(text: str, prompt_tokens: int, completion_tokens: int = 10, *,
                 cached: int | None = None, reasoning: int | None = None) -> SimpleNamespace:
    usage: dict = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "cached_tokens": 0,
        "cached_reported": False,
        "reasoning_tokens": 0,
        "reasoning_reported": False,
    }
    if cached is not None:
        usage["cached_tokens"] = cached
        usage["cached_reported"] = True
    if reasoning is not None:
        usage["reasoning_tokens"] = reasoning
        usage["reasoning_reported"] = True
    return SimpleNamespace(
        ok=True, text=text, tool_calls=[], usage=usage, detail="",
        meta={"usage": usage, "http_status": 200, "call": {"attempts": 1}},
    )


class _ScriptedAdapter:
    name = "fake-gw"
    model = "fake-model"

    def __init__(self, results: list) -> None:
        self.results = list(results)
        self.calls: list = []
        self.last_call = {"attempts": 1}

    def capabilities(self):
        return ["tool_calls"]

    def send(self, prompt: str, tools=None, messages=None):
        self.calls.append({"prompt": prompt, "tools": tools, "messages": messages})
        return self.results.pop(0)


@pytest.fixture(autouse=True)
def _clean_ledger():
    clear_memory_ledger()
    yield
    clear_memory_ledger()


def test_normalize_usage_distinguishes_unreported_from_zero():
    # 上游未返回 prompt_tokens_details：不能当作“真 0 命中”
    u1 = _normalize_usage({"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
    assert u1["cached_reported"] is False
    assert u1["reasoning_reported"] is False

    # OpenAI 标准显式返回 0：cached_reported=True，cached_tokens=0
    u2 = _normalize_usage({
        "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
        "prompt_tokens_details": {"cached_tokens": 0},
    })
    assert u2["cached_reported"] is True and u2["cached_tokens"] == 0

    # DeepSeek 原生 prompt_cache_hit_tokens 也识别为已上报
    u3 = _normalize_usage({
        "prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
        "prompt_cache_hit_tokens": 64,
        "completion_tokens_details": {"reasoning_tokens": 12},
    })
    assert u3["cached_reported"] is True and u3["cached_tokens"] == 64
    assert u3["reasoning_reported"] is True and u3["reasoning_tokens"] == 12

    # 非流式 _extract_text 同样走归一化（不再总是把未上报写成 0）
    _, ex_u = _extract_text({"choices": [{"message": {"content": "ok"}}]})
    assert ex_u["cached_reported"] is False


@pytest.mark.asyncio
async def test_gateway_records_stall_retry_as_two_physical_calls(tmp_path):
    """stall 静默重试会真实发两次请求：账本记 2 次，且汇总 token 是两次之和。"""
    adapter = _ScriptedAdapter([
        _fake_result("刚才网关报错了，我现在重试一下", 100, 8),
        _fake_result("已查到真实结果", 180, 20, cached=90),
    ])
    gw = GatewayModelProvider(adapter)
    ledger_file = tmp_path / "runs" / "model_calls.jsonl"
    tools = [{"type": "function", "function": {"name": "web_search", "parameters": {"type": "object"}}}]

    t1 = current_run_id.set("run-stall")
    t2 = current_session_id.set("s-stall")
    t3 = current_ledger_path.set(ledger_file)
    try:
        resp = await gw.achat([{"role": "user", "content": "查一下"}], tools=tools)
        assert "已查到真实结果" in resp.content
    finally:
        current_run_id.reset(t1)
        current_session_id.reset(t2)
        current_ledger_path.reset(t3)

    assert len(adapter.calls) == 2  # 底层真实发了两次
    summary = summarize_run_calls("run-stall")
    assert summary["calls"] == 2
    assert summary["prompt_tokens"] == 280
    assert summary["completion_tokens"] == 28
    assert summary["cached_reported"] is True and summary["cached_tokens"] == 90
    assert summary["by_purpose"]["main_loop"]["calls"] == 2

    lines = [json.loads(x) for x in ledger_file.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 2
    assert all(r["run_id"] == "run-stall" for r in lines)
    assert lines[0]["cached_reported"] is False and lines[0]["cached_tokens"] is None
    assert lines[1]["cached_reported"] is True and lines[1]["cached_tokens"] == 90


@pytest.mark.asyncio
async def test_background_task_purpose_scope_isolated(tmp_path):
    """同进程旁路任务（补标签/影子评测）即使拷贝了主上下文，显式隔离后不串入主 run 用量。"""
    adapter = _ScriptedAdapter([
        _fake_result("主任务回答", 200, 10),
        _fake_result("标签结果", 50, 5),
        _fake_result("主任务第二次", 300, 20),
    ])
    gw = GatewayModelProvider(adapter)
    ledger_file = tmp_path / "runs" / "model_calls.jsonl"
    tp = current_ledger_path.set(ledger_file)
    try:
        with purpose_scope("main_loop", run_id="run-main", session_id="s1"):
            await gw.achat([{"role": "user", "content": "1"}])

            async def bg_job():
                with purpose_scope("evidence_classify", run_id=None, session_id=""):
                    await gw.achat([{"role": "user", "content": "补标签"}])

            await asyncio.create_task(bg_job())
            with purpose_scope("compaction", role="compaction"):
                await gw.achat([{"role": "user", "content": "压缩"}])
    finally:
        current_ledger_path.reset(tp)

    summary = summarize_run_calls("run-main")
    assert summary["calls"] == 2
    assert summary["prompt_tokens"] == 500  # 不含补标签的 50
    assert "compaction" in summary["by_purpose"]
    assert "evidence_classify" not in summary["by_purpose"]
    # 后台与 compaction 记录仍落盘（run_id 分别为 None 与 run-main）
    all_rows = [json.loads(x) for x in ledger_file.read_text(encoding="utf-8").splitlines()]
    assert len(all_rows) == 3
    assert sum(1 for r in all_rows if r["purpose"] == "evidence_classify") == 1


def test_looks_like_tool_error_preview_conservative():
    assert _looks_like_tool_error_preview("shell_run", '{"error": "quota exceeded"}') is True
    assert _looks_like_tool_error_preview("shell_run", '{"error": {"code": 500, "msg": "x"}}') is True
    assert _looks_like_tool_error_preview("web_search", '{"succeeded": [], "failed": {"tavily": 1}}') is True
    # 正常内容提到 error 或空 error 字段不误判
    assert _looks_like_tool_error_preview("file_read", '{"content": "handle error gracefully"}') is False
    assert _looks_like_tool_error_preview("shell_run", '{"error": ""}') is False
    assert _looks_like_tool_error_preview("web_search", '关于 error 的搜索结果 {"succeeded": ["a"]}') is False


@pytest.mark.asyncio
async def test_runtime_usage_uses_call_ledger_and_business_failures(monkeypatch, tmp_path):
    """runtime 写 usage.jsonl：有账本时以账本为准，业务失败工具计入 tool_failures。"""
    import yoai_runtime as runtime_mod

    monkeypatch.setattr(runtime_mod, "_data_dir", lambda: tmp_path)
    for name in ("_claim_guard_enabled", "_action_guard_enabled",
                 "_verify_repair_enabled", "_self_check_enabled"):
        if hasattr(runtime_mod, name):
            monkeypatch.setattr(runtime_mod, name, lambda: False)

    rt = runtime_mod.Runtime()
    rt.sessions = SimpleNamespace(
        current=SimpleNamespace(id="s-ledger", name="账本测试", mode="chat", agent_mode="normal")
    )
    rt._trial_for_task = lambda _input: None
    rt.model_id = "fake-model"

    async def fake_send(_msg):
        return None

    async def fake_snapshot():
        return None

    monkeypatch.setattr(rt, "send", fake_send)
    monkeypatch.setattr(rt, "_push_snapshot", fake_snapshot)

    from yoai.models.call_ledger import current_run_id as _cur_run, record_call

    class FakeAgent:
        model = None  # 无 total_usage 时也完全不影响账本路径
        change_context = {}

        async def astream(self, _text):
            rid = _cur_run.get()
            record_call({
                "run_id": rid, "session_id": "s-ledger", "purpose": "main_loop",
                "prompt_tokens": 321, "completion_tokens": 45, "total_tokens": 366,
                "cached_tokens": 200, "cached_reported": True,
                "reasoning_tokens": 12, "reasoning_reported": True,
                "attempts": 1, "ok": True, "status": "ok",
            })
            yield SimpleNamespace(
                type=SimpleNamespace(value="tool_result"),
                data={"tool": "web_search", "ok": True,
                      "preview": '{"error": "upstream quota exhausted"}'},
            )
            yield SimpleNamespace(
                type=SimpleNamespace(value="done"),
                data={"final_text": "已完成", "model_calls": 1, "status": "ok"},
            )

    rt.agent = FakeAgent()
    await rt.start_task("t-ledger", "run-ledger-1", "测试账本汇总")
    for _ in range(600):
        if not rt.tasks and rt._active_chat_run is None:
            break
        await asyncio.sleep(0.01)

    rows = [json.loads(x) for x in (tmp_path / "runs" / "usage.jsonl").read_text(encoding="utf-8").splitlines()]
    mine = [r for r in rows if r["run_id"] == "run-ledger-1"]
    assert mine, "必须写入该 run 的 usage 记录"
    row = mine[-1]
    assert row["usage_source"] == "call_ledger"
    assert row["prompt_tokens"] == 321 and row["completion_tokens"] == 45
    assert row["total_tokens"] == 366 and row["model_calls"] == 1
    assert row["cached_tokens"] == 200 and row["cached_reported"] is True
    assert row["reasoning_tokens"] == 12
    assert row["tool_failures"] == 1 and row["tool_business_failures"] == 1


def test_core_capability_warning_on_legacy_signature(monkeypatch):
    """旧 Core 不支持 context_max_tokens 时必须留下显式告警，不再静默吞掉。"""
    import yai_core
    from yoai.agent import YoAiAgent

    assert "context_max_tokens" in inspect.signature(yai_core.AgentCore.__init__).parameters

    orig_init = yai_core.AgentCore.__init__
    params = list(inspect.signature(orig_init).parameters.values())
    stripped = inspect.Signature(
        [p for p in params if p.name != "context_max_tokens"]
    )
    monkeypatch.setattr(orig_init, "__signature__", stripped, raising=False)

    agent = YoAiAgent(
        model=SimpleNamespace(),
        data_dir=Path(tempfile_mkdir()),
        builtin_tools=False,
        temporal_memory=False,
        context_compaction=True,
    )
    assert agent._context_max_tokens > 0
    assert any("context_max_tokens" in w for w in agent._core_capability_warnings)


def tempfile_mkdir() -> str:
    import tempfile
    p = tempfile.mkdtemp(prefix="yoai_core_warn_")
    import atexit, shutil
    atexit.register(shutil.rmtree, p, ignore_errors=True)
    return p
