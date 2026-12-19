"""上下文 / 工具输出治理测试：截断、旧结果折叠、参数折叠、预算丢弃与集成。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.adapters.base import AdapterResult  # noqa: E402
from yoai.context_governor import ContextGovernor, estimate_tokens  # noqa: E402
from yoai.models.gateway_provider import GatewayModelProvider  # noqa: E402
from yoai.models.sync_caller import call_chat_with_failover  # noqa: E402


def _tool_call(call_id: str, name: str, args: dict) -> dict:
    return {
        "id": call_id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
    }


def test_fresh_tool_output_truncated_head_tail_and_original_untouched():
    long_text = "<tool_output>\n" + ("A" * 2000) + "\n" + ("B" * 2000) + "\n</tool_output>"
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "read file"},
        {"role": "assistant", "content": "", "tool_calls": [_tool_call("c1", "file_read", {"path": "a"})]},
        {"role": "tool", "tool_call_id": "c1", "name": "file_read", "content": long_text},
    ]
    original_content = messages[-1]["content"]
    gov = ContextGovernor(
        model_name="deepseek", max_tokens=200_000,
        tool_output_max_chars=500, old_tool_output_max_chars=200,
    )
    out, stats = gov.govern(messages)

    assert messages[-1]["content"] == original_content  # 不修改入参
    content = out[-1]["content"]
    assert len(content) <= 500
    assert "上下文治理" in content and "file_read" in content
    assert content.startswith("<tool_output>") and content.endswith("</tool_output>")
    assert "A" in content and "B" in content   # 头尾都保留
    assert stats["tool_results_truncated"] == 1 and stats["saved_tokens"] > 0
    assert stats["changed"] is True


def test_old_tool_results_folded_new_ones_kept():
    messages = [{"role": "system", "content": "sys"}, {"role": "user", "content": "go"}]
    for i in range(6):
        messages.append({"role": "assistant", "content": "", "tool_calls": [
            _tool_call(f"c{i}", "shell_run", {"command": "echo hi"})]})
        messages.append({"role": "tool", "tool_call_id": f"c{i}", "name": "shell_run",
                         "content": f"result-{i}-" + ("X" * 1000)})
    gov = ContextGovernor(
        model_name="deepseek", max_tokens=200_000,
        keep_recent_tools=2, tool_output_max_chars=2000,
        old_tool_output_max_chars=220,
    )
    out, stats = gov.govern(messages)
    tool_msgs = [m for m in out if m["role"] == "tool"]
    assert len(tool_msgs) == 6
    for idx, msg in enumerate(tool_msgs):
        if idx < 4:
            assert "较早工具输出已折叠" in msg["content"]
            assert len(msg["content"]) <= 260
        else:
            assert "较早工具输出已折叠" not in msg["content"]
            assert msg["content"].startswith(f"result-{idx}-")
    assert stats["tool_results_folded"] == 4


def test_old_assistant_tool_args_folded_to_valid_json():
    huge_args = {"path": "big.txt", "content": "Z" * 6000}
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "write"},
        {"role": "assistant", "content": "", "tool_calls": [_tool_call("c1", "file_create", huge_args)]},
        {"role": "tool", "tool_call_id": "c1", "name": "file_create", "content": "ok"},
        {"role": "user", "content": "next"},
        {"role": "assistant", "content": "", "tool_calls": [_tool_call("c2", "file_create", huge_args)]},
        {"role": "tool", "tool_call_id": "c2", "name": "file_create", "content": "ok"},
    ]
    gov = ContextGovernor(
        model_name="deepseek", max_tokens=200_000,
        keep_recent_tools=1, arg_preview_chars=400,
        recent_tool_arg_max_chars=2000, tool_output_max_chars=2000,
    )
    out, stats = gov.govern(messages)
    old_args = out[2]["tool_calls"][0]["function"]["arguments"]
    new_args = out[5]["tool_calls"][0]["function"]["arguments"]
    old_obj = json.loads(old_args)
    new_obj = json.loads(new_args)
    assert old_obj["_folded"] is True and old_obj["_original_chars"] > 6000
    assert new_obj["_folded"] is True   # 最近超大参数也设硬上限
    assert stats["tool_args_folded"] == 2
    assert "content" not in old_obj


def test_total_budget_drops_oldest_full_rounds_and_keeps_recent():
    messages = [{"role": "system", "content": "sys"}]
    for i in range(4):
        messages.append({"role": "user", "content": f"用户第{i}轮 " + "甲" * 400})
        messages.append({"role": "assistant", "content": f"回答第{i}轮 " + "乙" * 400})
    gov = ContextGovernor(
        model_name="deepseek", max_tokens=500, keep_recent_rounds=1,
        keep_recent_tools=2, tool_output_max_chars=2000,
    )
    out, stats = gov.govern(messages)
    joined = "\n".join(str(m.get("content", "")) for m in out)
    assert "用户第0轮" not in joined and "用户第1轮" not in joined
    assert "用户第3轮" in joined and "回答第3轮" in joined
    assert stats["messages_dropped"] >= 4
    assert "上下文治理" in out[0]["content"]   # 提示挂在 system 上
    assert stats["final_tokens"] <= stats["original_tokens"]
    assert out[-1]["role"] == "assistant"


def test_hard_budget_shrinks_oversized_last_user_message():
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "请处理：" + ("长" * 4000)},
    ]
    gov = ContextGovernor(model_name="deepseek", max_tokens=300)
    out, stats = gov.govern(messages)
    assert stats["messages_shrunk"] >= 1
    assert stats["final_tokens"] <= 300 + 5
    assert stats["over_budget"] is False
    assert "预算兜底" in out[-1]["content"]
    assert len(messages[-1]["content"]) == len("请处理：") + 4000  # 入参不变


def test_small_messages_unchanged():
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
    ]
    gov = ContextGovernor(model_name="deepseek", max_tokens=100_000,
                          tool_output_max_chars=8000)
    out, stats = gov.govern(messages)
    assert out is messages and stats["changed"] is False
    assert stats["saved_tokens"] == 0


class _CaptureAdapter:
    level = "L2"

    def __init__(self) -> None:
        self.seen: list[dict] = []

    def available(self) -> bool:
        return True

    def capabilities(self) -> list[str]:
        return ["tool_calls"]

    def send(self, message: str, *, tools=None, messages=None, deadline_monotonic=None):
        self.seen = [dict(m) for m in (messages or [])]
        self.last_status = "ok"
        self.last_call = {"ok": True, "status": "ok", "attempts": 1, "elapsed_ms": 3,
                          "ttft_ms": None, "timeout_s": 30.0, "deadline_hit": False,
                          "stream": False}
        return AdapterResult(True, level=self.level, text="ok",
                             meta={"usage": {}, "call": dict(self.last_call)})


def test_gateway_provider_governs_before_send_and_exposes_stats(monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_OUTPUT_MAX_CHARS", "400")
    adapter = _CaptureAdapter()
    provider = GatewayModelProvider(adapter)
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "", "tool_calls": [_tool_call("c1", "file_read", {"path": "a"})]},
        {"role": "tool", "tool_call_id": "c1", "name": "file_read", "content": "Q" * 3000},
    ]
    resp = asyncio.run(provider.achat(messages))
    assert resp.content == "ok"
    sent_tool = next(m for m in adapter.seen if m["role"] == "tool")
    assert len(sent_tool["content"]) <= 400 and "上下文治理" in sent_tool["content"]
    assert provider.last_governance["changed"] is True
    assert provider.last_governance["tool_results_truncated"] == 1
    assert provider.last_call_meta["context"]["saved_tokens"] > 0


def test_sync_caller_applies_governance_and_reports_meta(monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_OUTPUT_MAX_CHARS", "300")

    class _Fake:
        def __init__(self) -> None:
            self.seen: list[dict] = []

        def available(self) -> bool:
            return True

        def send(self, message: str, *, tools=None, messages=None, deadline_monotonic=None):
            self.seen = [dict(m) for m in (messages or [])]
            return AdapterResult(True, level="L2", text="done", meta={
                "call": {"attempts": 1, "elapsed_ms": 4, "ttft_ms": None}})

    fake = _Fake()
    messages = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "", "tool_calls": [_tool_call("c1", "shell_run", {"command": "ls"})]},
        {"role": "tool", "tool_call_id": "c1", "name": "shell_run", "content": "R" * 2000},
    ]
    text, meta = call_chat_with_failover(
        messages, data_dir=Path("/nonexistent-yoai-dir"), adapter_factory=lambda p: fake,
        govern=True)
    assert text == "done"
    sent_tool = next(m for m in fake.seen if m["role"] == "tool")
    assert len(sent_tool["content"]) <= 300
    assert meta["governance"]["changed"] is True
    assert meta["governance"]["tool_results_truncated"] == 1