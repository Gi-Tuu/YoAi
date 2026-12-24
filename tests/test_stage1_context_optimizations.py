"""阶段 1（P0 快赢）回归测试：护栏合并、历史隔离与清理、真实发现目录、工具瘦身、知识空库短路。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yai_core.llm.scripted import ScriptedModel
from yai_core.memory.sqlite_store import SqliteStore
from yai_core.policy.allowlist import AllowlistPolicy
from yai_core.types import ChatMessage, ModelResponse, ToolCallRequest

from yoai.agent import YoAiAgent
from yoai.agent_modes import build_mode_input
from yoai.conversation_actions import ConversationActions, ConversationMemory
from yoai.history_cleanup import apply_cleanup, plan_cleanup, restore_cleanup
from yoai.history_persistence import (
    HistoryWritePolicy, clean_user_history_text, history_write_scope,
)
from yoai.knowledge_capture import extract_candidates
from yoai.models.stall import is_creative_user_request, is_stall_text
from yoai.tool_catalog import YoAiToolCatalog
from yoai.verification.unverified_claim import CLAIM_NUDGE


# ── 1. 护栏合并收口与误伤边界 ──────────────────────────────────────────

def test_stall_and_claim_merge_into_single_extra_run(tmp_path, monkeypatch):
    from test_action_chain import _runtime_with_script
    rt, agent, out = _runtime_with_script([
        [("done", {"final_text": "我重试一下。"})],
        [("done", {"final_text": "我重试一下。"})],
    ], tmp_path, monkeypatch)
    assert len(agent.tasks) == 2  # 主轮 + 最多 1 次合并护栏（不再 claim、action 连跑两轮）
    assert "没有任何新的工具执行记录" in agent.tasks[1]
    final_events = [e for e in out if e.get("type") in ("task.finished", "task.done")]
    assert len(agent.tasks) == 2


def test_repair_priority_over_action_claim_and_self_check(tmp_path, monkeypatch):
    from test_action_chain import _runtime_with_script
    script = [
        [
            ("tool_call", {"tool": "file_patch", "arguments": {}}),
            ("tool_result", {"tool": "file_patch", "ok": False}),
            ("done", {
                "final_text": "我重试一下。",
                "verification": {"status": "verified_failure", "reason": "写入后文件内容未变化"},
            }),
        ],
        [("done", {"final_text": "已重新读取并确认写入成功。"})],
    ]
    rt, agent, out = _runtime_with_script(script, tmp_path, monkeypatch)
    assert len(agent.tasks) == 2
    assert agent.tasks[1].startswith("上一轮任务已经结束，但自动验收发现目标可能没有达成")
    assert "收尾自检：" not in agent.tasks[1]


def test_creative_user_request_skips_action_guard(tmp_path, monkeypatch):
    from test_action_chain import _runtime_with_script
    import runtime_tasks

    monkeypatch.setattr(runtime_tasks, "runtime_claim_guard_enabled", lambda: False)
    monkeypatch.setattr(runtime_tasks, "runtime_action_guard_enabled", lambda: True)
    rt, agent, _out = _runtime_with_script(
        [[("done", {"final_text": "好呀，稍等，我唱给你听。"})], [("done", {"final_text": "不该触发"})]],
        tmp_path, monkeypatch, user_input="给我唱首歌",
    )
    assert len(agent.tasks) == 1


def test_stall_creative_exclusion_and_no_global_action_word_gate():
    assert is_creative_user_request("给我唱首歌") is True
    assert is_creative_user_request("讲个笑话") is True
    assert is_creative_user_request("帮我查一下搜索为什么 503") is False
    # 工具承诺类短句仍然正常识别为 stall（不能全局要求 user_input 含动作词）
    assert is_stall_text("稍等，我重新搜索一下") is True


# ── 2. 历史落库清洗与护栏配对抑制 ──────────────────────────────────────

def _make_memory(tmp_path: Path, sid: str = "s1"):
    store = SqliteStore(tmp_path / f"{sid}.db", scope=sid)
    actions = ConversationActions(tmp_path / "actions")
    return store, ConversationMemory(store, actions, sid)


@pytest.mark.asyncio
async def test_history_write_policy_stores_clean_user_and_skips_guard_pair(tmp_path):
    sm = ScriptedModel([
        ModelResponse(content="天气晴朗。"),
        ModelResponse(content="好，我重试一下并拿到了结果。"),
        ModelResponse(content="收到。"),
    ])
    _store, mem = _make_memory(tmp_path)
    agent = YoAiAgent(model=sm, data_dir=tmp_path / "agent", memory=mem,
                      temporal_memory=False, builtin_tools=True)
    # Core loop 在构造时绑定 memory，断言确实走我们传入的包装对象
    assert agent.core.memory is mem

    # 模拟主轮：Core 实际收到的是带知识块 + Plan 模式包装的文本
    raw_task = "【知识库参考】\n一些资料\n\n" + build_mode_input("北京今天天气怎样？", "plan")
    with history_write_scope(HistoryWritePolicy(user_override="北京今天天气怎样？")):
        async for _ in agent.core.astream(raw_task):
            pass

    # 模拟护栏轮：nudge + 回复成对不落长期历史
    with history_write_scope(HistoryWritePolicy(suppress_pair=True)):
        async for _ in agent.core.astream(CLAIM_NUDGE):
            pass

    # 后续真实轮不受抑制标记泄漏影响
    async for _ in agent.core.astream("再帮我查一下明天"):  # noqa: ASYNC109
        pass

    msgs = mem.history()
    users = [m.content for m in msgs if m.role == "user"]
    assistants = [m.content for m in msgs if m.role == "assistant"]
    assert users == ["北京今天天气怎样？", "再帮我查一下明天"]
    assert all("Plan 模式" not in u and "【当前请求】" not in u and "当前请求" not in u for u in users)
    assert all("没有任何工具调用记录" not in u and "宣称已经完成了" not in u for u in users)
    assert assistants == ["天气晴朗。", "收到。"]


@pytest.mark.asyncio
async def test_conversation_memory_fallback_without_contextvar(tmp_path):
    _store, mem = _make_memory(tmp_path, "s2")
    await mem.append_history(ChatMessage(role="user", content="知识前缀\n\n【当前请求】\n真正的问题"))
    await mem.append_history(ChatMessage(role="assistant", content="正常回答"))
    # 无 contextvar 时的字符串兜底：识别 nudge user 并连带跳过紧邻 assistant
    await mem.append_history(ChatMessage(role="user", content=CLAIM_NUDGE))
    await mem.append_history(ChatMessage(role="assistant", content="nudge 的配对回答，不该落库"))
    await mem.append_history(ChatMessage(role="user", content="下一条正常提问"))
    msgs = mem.history()
    assert [(m.role, m.content) for m in msgs] == [
        ("user", "真正的问题"), ("assistant", "正常回答"), ("user", "下一条正常提问"),
    ]
    assert clean_user_history_text(build_mode_input("原始问题", "plan")) == "原始问题"
    assert clean_user_history_text(build_mode_input("原始问题", "goal")) == "原始问题"


# ── 3. 知识显式自动落库、敏感过滤与空库短路 ──────────────────────────────

def test_explicit_knowledge_autosave_and_secret_filter(tmp_path):
    cands = extract_candidates("记住：我们项目的发布暗号是Alpha九号", "好的，已记住。", scope="global")
    assert len(cands) == 1 and cands[0]["auto"] is True and cands[0]["source"] == "auto-explicit"
    # 敏感密码与 API Key 不生成自动入库候选
    assert extract_candidates("记住：我的密码是 SuperSecret999", "好", scope="global") == []
    assert extract_candidates("记住：key 是 sk-ABCDEFGHIJKLMNOPQRST1234", "好", scope="global") == []

    from yoai.knowledge import KnowledgeStore
    ks = KnowledgeStore(tmp_path / "kb")
    for c in cands:
        res = ks.capture(c)
        assert res["action"] in ("saved", "updated", "merged")
    assert len(ks.list_entries()) == 1


def test_kb_delete_not_auto_preloaded():
    from yoai.tool_resilience import PRELOAD_KEYWORDS
    assert "kb_delete" not in PRELOAD_KEYWORDS
    assert "kb_query" in PRELOAD_KEYWORDS and "kb_write" in PRELOAD_KEYWORDS


@pytest.mark.asyncio
async def test_knowledge_empty_store_short_circuit_and_default_chars(tmp_path):
    class _FakeKB:
        def __init__(self):
            self.entries = []
            self.calls = []

        def list_entries(self, *a, **k):
            return list(self.entries)

        def context_block(self, scope, task, *, max_chars=800):
            self.calls.append((scope, task, max_chars))
            return "【知识】命中内容"

        def tool_specs(self):
            return []

    kb = _FakeKB()
    sm = ScriptedModel([
        ModelResponse(content="第一次回复"),
        ModelResponse(content="第二次回复"),
    ])
    agent = YoAiAgent(model=sm, data_dir=tmp_path / "a", knowledge=kb,
                      temporal_memory=False, builtin_tools=True)
    tasks_seen = []

    orig_astream = agent.core.astream

    async def _spy_astream(task, *a, **k):
        tasks_seen.append(task)
        async for ev in orig_astream(task, *a, **k):
            yield ev

    monkeypatch_core = agent.core
    monkeypatch_core.astream = _spy_astream  # type: ignore[method-assign]

    async for _ in agent.astream("第一个问题"):
        pass
    assert kb.calls == []  # 空库直接短路，没有调用 context_block
    assert tasks_seen[0] == "第一个问题" or "第一个问题" in tasks_seen[0]

    kb.entries.append({"id": "e1", "title": "测试", "content": "内容"})
    async for _ in agent.astream("第二个问题"):
        pass
    assert len(kb.calls) == 1 and kb.calls[0][2] == 800  # 默认 1400 → 800
    assert "【知识】命中内容" in tasks_seen[1]


# ── 4. 存量清理工具 dry-run / apply / restore ────────────────────────────

def test_cleanup_history_dry_run_apply_and_restore(tmp_path):
    root = tmp_path / "data"
    db_dir = root / "sessions" / "history"
    db_dir.mkdir(parents=True)
    sid = "abc123def456"
    store = SqliteStore(db_dir / f"{sid}.db", scope=sid)
    for role, text in [
        ("user", "正常问题"),
        ("assistant", "正常回答"),
        ("assistant", "[模型网关错误] 503 maintenance"),
        ("user", CLAIM_NUDGE),
        ("assistant", "nudge 的回答"),
        ("user", "第二个正常问题"),
    ]:
        asyncio.run(store.append_history(ChatMessage(role=role, content=text)))
    store.close()

    plans = plan_cleanup(root, [sid])
    assert len(plans) == 1
    p = plans[0]
    reasons = sorted(r["reason"] for r in p.target_rows)
    assert reasons == ["gateway_error", "internal_nudge"]
    # dry-run 绝不创建动作文件、也不改原库
    assert not (root / "conversation_actions.jsonl").exists()

    applied = apply_cleanup(plans, root)
    bdir = Path(applied["backup_dir"])
    assert (bdir / "manifest.json").is_file()

    store2 = SqliteStore(db_dir / f"{sid}.db", scope=sid)
    mem = ConversationMemory(store2, ConversationActions(root), sid)
    vis = [(m.role, m.content) for m in mem.history()]
    # 只额外隐藏 2 个目标行本身（原区间按单行精确隐藏，不误伤相邻回答）
    vis_texts = [t for _, t in vis]
    assert "正常问题" in vis_texts and "正常回答" in vis_texts and "第二个正常问题" in vis_texts
    assert all("[模型网关错误]" not in t and "宣称已经完成了" not in t for t in vis_texts)
    assert len(store2.history()) == 6  # 原 SQLite 行数完全未变

    # 幂等：已隐藏的再次 plan 应为 0 新增
    assert plan_cleanup(root, [sid])[0].target_rows == []

    restored = restore_cleanup(root, bdir)
    assert restored["restore_action"] in ("restored", "removed_new_file")
    mem_after = ConversationMemory(store2, ConversationActions(root), sid)
    assert len(mem_after.history_full()) == 6
    # 还原备份后 6 条原始记录全部重新可见（无 compaction 摘要）
    assert len([m for m in mem_after.history() if m.role in ("user", "assistant")]) == 6
    store2.close()


# ── 5. 真实发现目录（request_capability）与白名单边界 ─────────────────────

@pytest.mark.asyncio
async def test_tool_catalog_discovers_real_specs_and_end_to_end_meta_tool(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_DISCLOSURE", "1")  # 渐进披露开启时 kb_query 初始不在 registry
    sm = ScriptedModel([
        ModelResponse(content="", tool_calls=[
            ToolCallRequest(id="c1", name="request_capability", arguments={"need": "查询知识库内容 kb_query"})
        ]),
        ModelResponse(content="已获取知识库查询能力。"),
    ])
    agent = YoAiAgent(model=sm, data_dir=tmp_path / "a", temporal_memory=False, builtin_tools=True)
    agent._apply_tool_filter("今天天气怎么样")
    # 确保目标工具处于未装载状态（不受关键词自动预装影响）
    agent.core.registry._tools.pop("kb_query", None)
    assert isinstance(agent.core.discovery, YoAiToolCatalog)
    assert not agent.core.registry.has("kb_query")  # 确认目标工具处于未装载状态

    # 直接调用目录接口（Core 传 available=已注册工具名）
    available = [s.name for s in agent.core.registry.all()]
    found = await agent._tool_catalog.discover("查询知识库 kb_query", task="查知识库", available=available)
    assert "kb_query" in [s.name for s in found]
    assert all(hasattr(s, "input_schema") for s in found)

    # 走完整 Core loop 调 request_capability：不再报“未在宿主能力目录中找到”
    discovered_events = []
    stream_payloads = []
    async for ev in agent.core.astream("帮我查一下知识库"):
        et = getattr(getattr(ev, "type", None), "value", str(getattr(ev, "type", "")))
        if et == "tool_discovered":
            discovered_events.append(ev.data)
        stream_payloads.append(str(getattr(ev, "data", "")))

    assert agent.core.registry.has("kb_query") is True
    assert discovered_events, f"应发出 TOOL_DISCOVERED 事件，实际 payload：{stream_payloads[:5]}"
    reg0 = discovered_events[0]
    assert "kb_query" in reg0.get("registered", []) and reg0.get("source") == "YoAiToolCatalog"


@pytest.mark.asyncio
async def test_tool_catalog_hard_whitelist_strict_policy_skill_and_subagent(tmp_path):
    agent = YoAiAgent(data_dir=tmp_path / "b", temporal_memory=False, builtin_tools=True)
    cat = agent._tool_catalog

    # 1) tool_filter 显式白名单
    agent.tool_filter = lambda task: {"file_read"}
    res = await cat.discover("kb_query 查知识库", task="查知识库", available=[])
    assert {s.name for s in res} <= {"file_read"}
    agent.tool_filter = None

    # 2) 定时/业务无人值守严格白名单 policy 标记
    pol = AllowlistPolicy(mode="auto", allowed={"file_read"})
    setattr(pol, "_yoai_strict_allowlist", True)
    old_policy = getattr(agent, "_policy", None)
    agent._policy = pol
    try:
        res2 = await cat.discover("shell_run 执行命令 kb_query", task="执行命令", available=[])
        assert {s.name for s in res2} <= {"file_read"}
    finally:
        agent._policy = old_policy

    # 3) Skill 白名单
    agent._skill_whitelist = {"grep_search"}
    res3 = await cat.discover("kb_query 查知识库 grep_search 搜代码", task="", available=[])
    assert {s.name for s in res3} <= {"grep_search"}
    agent._skill_whitelist = None

    # 4) 子代理环境：spawn/kb_write/kb_delete 不可经被动发现获得
    agent._is_subagent = True
    res4 = await cat.discover("spawn_agent kb_write kb_delete 创建子代理并写库", task="", available=[])
    names4 = {s.name for s in res4}
    assert "spawn_agent" not in names4 and "kb_write" not in names4 and "kb_delete" not in names4
    agent._is_subagent = False


def test_dynamic_tools_preserved_and_list_tools_compact(tmp_path):
    agent = YoAiAgent(data_dir=tmp_path / "c", temporal_memory=False, builtin_tools=True)
    spec = agent.core.registry.get("list_tools")
    raw = spec.handler()
    assert "\n" not in raw.strip()  # 紧凑 JSON 单行，不再 indent=1
    items = json.loads(raw)
    assert items and all(len(x["description"]) <= 56 for x in items)

    # 渐进披露下，load_tools / request_capability 装载进 _dynamic_tools 的工具不被重建清掉
    import os
    os.environ["YOAI_TOOL_DISCLOSURE"] = "1"
    try:
        agent._apply_tool_filter("只读问题")
        assert "kb_query" not in agent.list_tools()  # 默认未预装 kb_query（未命中关键词）
        agent._dynamic_tools.add("kb_query")
        agent._apply_tool_filter("另一个完全不相关的任务")
        assert "kb_query" in agent.list_tools()
    finally:
        os.environ.pop("YOAI_TOOL_DISCLOSURE", None)
        agent._dynamic_tools.discard("kb_query")


# ── 6. SessionManager 普通聊天会话注入 session_id ────────────────────────

def test_session_manager_injects_session_id_for_plain_chat(tmp_path, monkeypatch):
    import yoai.session as sess_mod
    from yoai.session import SessionManager

    captured = {}

    class _DummyAgent:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.change_context = kwargs.get("change_context") or {}

    monkeypatch.setattr(sess_mod, "YoAiAgent", _DummyAgent)
    sm = SessionManager(tmp_path / "sessions", model_factory=lambda: object())
    sess = sm.create("普通聊天", mode="chat")
    sm.agent_for(sess.id)
    assert captured["change_context"].get("session_id") == sess.id
