"""阶段 2（上下文经济化与工具命中率）单元测试与门禁测试。

覆盖：
- 2A Core 预算计入 tools schema 与瞬态块尾部放置开关透传与一键回滚；
- 2B 工具路由 V2（139 条标注门禁、真实工具名、只增不删、否定/白名单/kb_delete 边界、find_tools 自动装载）；
- 2C 工具结果结构化存根、句柄回读与跨会话拒绝、历史三段瘦身不污染 UI/压缩原文与开关回滚。
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_tool_route_gate():
    spec = importlib.util.spec_from_file_location("tool_route_gate", ROOT / "tools" / "tool_route_gate.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _NullKnowledge:
    def tool_specs(self, *args, **kwargs):
        return []

    def context_block(self, *args, **kwargs):
        return ""

    def list_entries(self, *args, **kwargs):
        return []


@pytest.fixture(autouse=True)
def _clean_stage2_env(monkeypatch):
    for key in (
        "YOAI_TOOL_ROUTE_V2", "YOAI_TOOL_RESULT_SLIM_V2", "YOAI_HISTORY_SLIM_V2",
        "YOAI_CORE_ECONOMIC_CTX", "YOAI_TOOL_DISCLOSURE", "YOAI_CONTEXT_SOFT_MAX_TOKENS",
    ):
        monkeypatch.delenv(key, raising=False)
    yield


class _DummyModel:
    async def achat(self, *args, **kwargs):
        raise AssertionError("离线单测不应真正调用模型")


def _make_agent(tmp_path: Path, **kwargs):
    from yoai.agent import YoAiAgent
    kwargs.setdefault("model", _DummyModel())
    kwargs.setdefault("builtin_tools", True)
    kwargs.setdefault("project_root", str(tmp_path))
    kwargs.setdefault("data_dir", tmp_path / "data")
    kwargs.setdefault("knowledge", _NullKnowledge())
    return YoAiAgent(**kwargs)


def _registry_names(agent) -> set[str]:
    return {s.name for s in agent.core.registry.all()}


# --- 2D 门禁 ---

def test_tool_route_gate_139_cases_all_green():
    mod = _load_tool_route_gate()
    res = mod.run_gate()
    assert res["ok"] is True, json.dumps(res["fails"][:10], ensure_ascii=False)
    assert res["summary"]["reach_rate"] >= 0.95
    assert res["summary"]["v2_top1_rate"] >= res["summary"]["baseline_find_tools_top1_rate"]
    assert res["summary"]["kb_delete_preloads"] == 0
    assert res["summary"]["forbid_preloads"] == 0


# --- 2A Core 经济上下文透传 ---

def test_core_economic_context_enabled_by_default(tmp_path):
    agent = _make_agent(tmp_path)
    assert getattr(agent.core._loop, "count_tools_in_budget", False) is True
    assert getattr(agent.core._loop, "transient_at_tail", False) is True
    assert not getattr(agent, "_core_capability_warnings", [])


def test_core_economic_context_env_off(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_CORE_ECONOMIC_CTX", "0")
    agent = _make_agent(tmp_path)
    assert getattr(agent.core._loop, "count_tools_in_budget", True) is False
    assert getattr(agent.core._loop, "transient_at_tail", True) is False


def test_core_transient_at_tail_preserves_prefix_and_ctx():
    from yai_core.kernel.context import Context
    from yai_core.types import ChatMessage

    ctx = Context(system_prompt="稳定系统前缀", max_tokens=100000)
    ctx.add(ChatMessage(role="user", content="第一条用户消息"))
    ctx.add(ChatMessage(role="assistant", content="第一条助手回复"))
    before = [m.content for m in ctx.messages]
    out_tail = ctx.llm_messages(transient_system="临时运行状态XYZ", transient_at_tail=True)
    # 瞬态块放尾部，不改变 ctx.messages 本体
    assert [m.content for m in ctx.messages] == before
    assert "临时运行状态XYZ" in str(out_tail[-1]["content"])
    assert "临时运行状态XYZ" not in str(out_tail[1]["content"])
    out_head = ctx.llm_messages(transient_system="临时运行状态XYZ", transient_at_tail=False)
    assert any("临时运行状态XYZ" in str(m["content"]) for m in out_head[:2])


# --- 2B 工具路由 V2 在 Agent 上的集成 ---

def test_agent_smalltalk_uses_light_tools(tmp_path):
    agent = _make_agent(tmp_path, change_context={"session_id": "s-light"})
    agent._apply_tool_filter("你好呀")
    names = _registry_names(agent)
    non_meta = names - {"find_tools", "list_tools", "load_tools", "request_capability"}
    assert len(non_meta) <= 12
    assert "web_search" in names and "file_read" in names


def test_agent_route_negation_blocks_web_search(tmp_path):
    agent = _make_agent(tmp_path, change_context={"session_id": "s-neg"})
    agent._apply_tool_filter("别搜了直接说答案")
    assert "web_search" not in _registry_names(agent)


def test_agent_route_monotonic_across_turns(tmp_path):
    agent = _make_agent(tmp_path, change_context={"session_id": "s-mono"})
    agent._apply_tool_filter("帮我搜一下今天的新闻")
    assert "web_search" in _registry_names(agent)
    # 第二轮变成闲聊，会话内已可见工具保持不丢（保护连续性）
    agent._apply_tool_filter("哈哈")
    assert "web_search" in _registry_names(agent)


def test_explicit_tool_filter_not_bypassed_by_route_v2(tmp_path):
    agent = _make_agent(
        tmp_path,
        tool_filter=lambda _task: {"file_read", "web_search"},
        change_context={"session_id": "s-tf"},
    )
    agent._apply_tool_filter("帮我改代码并跑测试再搜索")
    assert _registry_names(agent) <= {"file_read", "web_search"}


def test_find_tools_autoloads_matches_in_v2(tmp_path):
    agent = _make_agent(tmp_path, change_context={"session_id": "s-ft"})
    agent._apply_tool_filter("你好")
    ft_spec = next((s for s in agent.core.registry.all() if s.name == "find_tools"), None)
    assert ft_spec is not None
    ft_spec.handler(query="blender 建模渲染", limit=5)
    assert "blender_run" in getattr(agent, "_dynamic_tools", set())
    assert "blender_run" in _registry_names(agent)


def test_switch_route_v2_off_restores_unfiltered_registry(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_DISCLOSURE", "0")
    monkeypatch.setenv("YOAI_TOOL_ROUTE_V2", "0")
    agent = _make_agent(tmp_path, change_context={"session_id": "s-off"})
    agent._apply_tool_filter("你好")
    assert len(_registry_names(agent)) >= len(agent._all_tool_specs)
    monkeypatch.setenv("YOAI_TOOL_ROUTE_V2", "1")
    agent2 = _make_agent(tmp_path, change_context={"session_id": "s-on"})
    agent2._apply_tool_filter("你好")
    assert len(_registry_names(agent2)) < len(_registry_names(agent))


# --- 2C 工具结果存根与句柄回读 ---

def test_structured_search_stub_keeps_urls_and_wrapper():
    from yoai.context_governor import _fold_tool_output

    payload = {
        "query": "蜜雪冰城 主题曲",
        "fallback_used": True,
        "succeeded": ["freeserp"],
        "results": [
            {"title": f"蜜雪冰城甜蜜蜜主题曲资料 {i}", "url": f"https://example.com/item/{i}",
             "snippet": "歌词内容摘要" * 30}
            for i in range(5)
        ],
    }
    raw = "<tool_output>" + json.dumps(payload, ensure_ascii=False) + "</tool_output>"
    out = _fold_tool_output(raw, "web_search", 520, structured=True, handle="a1b2c3d4_e5f60718293a")
    assert len(out) <= 520
    assert out.startswith("<tool_output>") and out.endswith("</tool_output>")
    assert "较早工具输出已折叠" in out
    assert "https://example.com/item/0" in out
    inner_end = out.rfind("</tool_output>")
    ptr_pos = out.find("完整结果句柄:a1b2c3d4_e5f60718293a")
    assert 0 < ptr_pos < inner_end


def test_handle_store_roundtrip_and_cross_session_rejected(tmp_path):
    from yoai.tool_output_store import read_tool_output_slice, save_tool_output

    text = "ABCDEF" * 2000
    handle = save_tool_output(text, "session-A", data_dir=tmp_path)
    assert handle and len(handle) == 21

    res_ok = read_tool_output_slice(handle, "session-A", 0, 60, data_dir=tmp_path)
    assert res_ok["ok"] is True
    assert res_ok["content"] == text[:60] and res_ok["total_chars"] == len(text)

    res_wrong = read_tool_output_slice(handle, "session-B", 0, 60, data_dir=tmp_path)
    assert res_wrong["ok"] is False
    assert "其他会话" in res_wrong["error"]

    assert read_tool_output_slice("../escape", "session-A", data_dir=tmp_path)["ok"] is False


def test_read_tool_output_spec_registered_and_rolls_back(tmp_path, monkeypatch):
    agent = _make_agent(tmp_path)
    names = {s.name for s in agent._all_tool_specs}
    assert "read_tool_output" in names

    monkeypatch.setenv("YOAI_TOOL_RESULT_SLIM_V2", "0")
    agent_off = _make_agent(tmp_path)
    assert "read_tool_output" not in {s.name for s in agent_off._all_tool_specs}


def test_governor_tools_budget_and_duplicate_call_fold():
    from yoai.context_governor import ContextGovernor

    gov = ContextGovernor(model_name="deepseek", max_tokens=2000, slim_v2=True, keep_recent_tools=2)
    big_tools = [
        {"type": "function", "function": {"name": f"tool_{i}", "description": "长描述" * 80,
                                         "parameters": {"type": "object", "properties": {}}}}
        for i in range(20)
    ]
    msgs = [{"role": "user", "content": "你好"}]
    out, stats = gov.govern(msgs, tools=big_tools)
    assert stats["tools_tokens"] > 0
    assert out[0]["content"] == "你好"

    # 相同工具+参数+完全相同结果紧邻重复 → 第二次折叠为防重提示
    dup_msgs = [
        {"role": "user", "content": "查两次"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "web_search", "arguments": '{"q":"蜜雪"}'}}]},
        {"role": "tool", "tool_call_id": "t1", "name": "web_search", "content": "相同结果内容" * 50},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "t2", "type": "function", "function": {"name": "web_search", "arguments": '{"q":"蜜雪"}'}}]},
        {"role": "tool", "tool_call_id": "t2", "name": "web_search", "content": "相同结果内容" * 50},
    ]
    gov_big = ContextGovernor(model_name="deepseek", max_tokens=200000, slim_v2=True)
    _out2, st2 = gov_big.govern(dup_msgs, tools=None)
    assert st2.get("duplicate_tool_calls_folded", 0) >= 1


# --- 2C 历史三段瘦身与工具痕迹旁路索引 ---

@pytest.mark.asyncio
async def test_history_slim_keeps_ui_and_compaction_intact(tmp_path, monkeypatch):
    from yai_core.memory import SqliteStore
    from yai_core.types import ChatMessage
    from yoai.conversation_actions import ConversationActions, ConversationMemory

    store = SqliteStore(tmp_path / "hist.db", scope="s")
    try:
        mem = ConversationMemory(store, ConversationActions(tmp_path), "s")
        raw_assistants = []
        for i in range(12):
            await mem.append_history(ChatMessage(role="user", content=f"第{i+1}轮问题"))
            long_txt = f"第{i+1}轮长报告结论：已完成模块 {i} 优化。参考 https://example.com/{i}\n" + ("过程细节描述。" * 120)
            raw_assistants.append(long_txt)
            await mem.append_history(ChatMessage(role="assistant", content=long_txt))

        slim = mem.history()
        slim_assistants = [m for m in slim if m.role == "assistant"]
        # 最近 2 轮原文不动
        assert slim_assistants[-1].content == raw_assistants[-1]
        assert slim_assistants[-2].content == raw_assistants[-2]
        # 第 7 轮以前的旧长报告被压短
        assert len(str(slim_assistants[0].content)) < len(raw_assistants[0]) // 2

        # UI 全量视图原封不动
        full = mem.history_full()
        full_assistants = [m for m in full if m.role == "assistant"]
        assert [m.content for m in full_assistants] == raw_assistants

        # 手工压缩计划用未瘦身原文且包含旧摘要
        plan = mem.plan_manual_compaction()
        assert raw_assistants[0] in plan["text"]

        # 一键关闭历史瘦身开关 → 完全恢复原文
        monkeypatch.setenv("YOAI_HISTORY_SLIM_V2", "0")
        raw_view = [m for _, m in mem.history_with_indices()]
        assert [m.content for m in mem.history()] == [m.content for m in raw_view]
    finally:
        store.close()


@pytest.mark.asyncio
async def test_tool_trace_index_appended_only_in_model_view(tmp_path):
    from yai_core.memory import SqliteStore
    from yai_core.types import ChatMessage
    from yoai.conversation_actions import ConversationActions, ConversationMemory
    from yoai.history_slim import save_tool_trace

    store = SqliteStore(tmp_path / "t.db", scope="t")
    try:
        mem = ConversationMemory(store, ConversationActions(tmp_path), "trace-sess")
        assistant_txt = "我查到了相关资料。" + ("详细说明。" * 200)
        await mem.append_history(ChatMessage(role="user", content="帮我搜一下"))
        await mem.append_history(ChatMessage(role="assistant", content=assistant_txt))

        save_tool_trace(
            mem._actions.path.parent,
            "trace-sess",
            assistant_txt,
            [{"tool": "web_search", "ok": True, "hint": "https://example.com/doc"}],
        )
        slim_texts = [str(m.content) for m in mem.history() if m.role == "assistant"]
        assert any("历史工具索引" in t and "web_search" in t for t in slim_texts)

        full_texts = [str(m.content) for m in mem.history_full() if m.role == "assistant"]
        assert all("历史工具索引" not in t for t in full_texts)
        assert full_texts[-1] == assistant_txt
    finally:
        store.close()
