"""知识自动沉淀：启发式候选提取、待确认收件箱、个人事实回填与 runtime 接线。"""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

from yoai.knowledge import KnowledgeStore
from yoai.knowledge_capture import extract_candidates, split_title_content

ROOT = Path(__file__).resolve().parents[1]
TAURI_RUNTIME = ROOT / "apps" / "desktop-tauri" / "runtime"
sys.path.insert(0, str(TAURI_RUNTIME))


# ---------------- 候选提取 ----------------

def test_explicit_remember_is_auto_saved():
    saved = extract_candidates("请记住：发布前必须同步随包副本", scope="p1")
    assert len(saved) == 1
    c = saved[0]
    assert c["auto"] is True
    assert c["source"] == "auto-explicit"
    assert c["confidence"] == 0.95
    assert c["scope"] == "p1"
    assert c["kind"] == "convention"
    assert "发布" in c["tags"]
    assert c["content"]

    en = extract_candidates("Remember that we always use pnpm.", scope="global")
    assert len(en) == 1 and en[0]["auto"] is True and en[0]["kind"] == "convention"

    # "我记得…"是陈述，不是命令
    assert extract_candidates("我记得这个项目的约定", scope="global") == []


def test_reference_remember_summarizes_assistant_as_pending():
    out = extract_candidates("记住刚才的结论", "发布前要同步 runtime 与 python 随包副本，再跑回归测试。")
    assert len(out) == 1
    c = out[0]
    assert c["auto"] is False
    assert c["source"] == "assistant-summary"
    assert c["confidence"] == 0.62
    assert "随包副本" in c["content"]
    # 没有上一轮内容时不产生空候选
    assert extract_candidates("记住这个", "") == []


def test_heuristics_detect_rules_decisions_preferences_and_skip_noise():
    rules = extract_candidates("以后都用 pnpm 管理依赖")
    assert len(rules) == 1
    c = rules[0]
    assert c["auto"] is False
    assert c["source"] == "rule-heuristic"
    assert c["kind"] == "convention"
    assert c["confidence"] == 0.78
    assert c["reason"]

    decision = extract_candidates("我们决定采用 Tauri 作为桌面壳")
    assert len(decision) == 1 and decision[0]["kind"] == "decision"
    assert decision[0]["auto"] is False and decision[0]["confidence"] == 0.74

    pref = extract_candidates("我习惯用 vim 写代码")
    assert len(pref) == 1 and pref[0]["kind"] == "fact"
    assert pref[0]["confidence"] == 0.64

    # 提问、闲聊、slash 命令、普通任务不长出候选
    assert extract_candidates("以后都用 pnpm 吗？") == []
    assert extract_candidates("今天天气不错") == []
    assert extract_candidates("/help") == []
    assert extract_candidates("帮我跑一下测试") == []
    # 多句里只取命中句，且去重
    multi = extract_candidates("今天先修 bug。以后统一用 pnpm。以后统一用 pnpm。")
    assert len(multi) == 1 and multi[0]["kind"] == "convention"


def test_split_title_content_variants():
    assert split_title_content("发布约定：发布前同步副本") == ("发布约定", "发布前同步副本")
    title, body = split_title_content("桌面端原则是动效要克制")
    assert title == "桌面端原则" and body == "动效要克制"
    title2, body2 = split_title_content("以后都用 pnpm")
    assert title2 == "以后都用 pnpm" and body2 == "以后都用 pnpm"


def test_candidate_noise_controls_and_pending_merge(tmp_path):
    # 口语问句、条件句、转述、临时决定不进入待确认收件箱
    assert extract_candidates("如果以后都用 pnpm 就好了") == []
    assert extract_candidates("听说以后统一用 pnpm") == []
    assert extract_candidates("你刚才说以后都用 pnpm") == []
    assert extract_candidates("以后都用 pnpm 吗") == []
    assert extract_candidates("今天先临时用 npm") == []
    # 口语填充前缀可剥离，正常约定仍可识别
    filled = extract_candidates("那以后统一用 pnpm 吧")
    assert len(filled) == 1 and filled[0]["content"].startswith("以后统一用 pnpm")

    store = make_store(tmp_path)
    r1 = store.capture({
        "title": "包管理器约定", "content": "以后都用 pnpm", "kind": "convention",
        "tags": ["约定"], "scope": "global", "source": "rule-heuristic",
        "reason": "检测到约定", "confidence": 0.78, "auto": False,
    })
    assert r1["action"] == "pending"
    cid = r1["candidate"]["id"]
    # 同主题候选更新原候选而不是再堆一条
    r2 = store.capture({
        "title": "包管理器约定", "content": "以后都用 pnpm 管理依赖", "kind": "convention",
        "tags": ["约定", "前端"], "scope": "global", "source": "rule-heuristic",
        "reason": "检测到约定", "confidence": 0.8, "auto": False,
    })
    assert r2["action"] == "pending" and r2["updated"] is True
    assert r2["candidate"]["id"] == cid and "管理依赖" in r2["candidate"]["content"]
    assert len(store.list_candidates()) == 1
    dup = store.capture({
        "title": "包管理器约定", "content": "以后都用 pnpm 管理依赖", "kind": "convention",
        "tags": ["约定"], "scope": "global", "source": "rule-heuristic",
        "reason": "检测到约定", "confidence": 0.78, "auto": False,
    })
    assert dup["action"] == "duplicate_candidate" and len(store.list_candidates()) == 1
    low = store.capture({
        "title": "噪声候选", "content": "也许以后用 npm", "kind": "convention",
        "scope": "global", "source": "rule-heuristic", "reason": "低置信度",
        "confidence": 0.3, "auto": False,
    })
    assert low["action"] == "ignored" and len(store.list_candidates()) == 1

    # 同标题不同内容且与已有条目冲突 → 待确认候选带上冲突标记
    existing = store.add("发布约定", "发布前必须同步随包副本", kind="convention")
    conflict = store.capture({
        "title": "发布约定", "content": "先发公告，再观察一小时", "kind": "convention",
        "scope": "global", "source": "rule-heuristic", "reason": "检测到约定",
        "confidence": 0.78, "auto": False,
    })
    assert conflict["action"] == "pending" and conflict.get("conflict") is True
    assert conflict["candidate"]["conflict_with"] == existing["id"]
    assert "冲突" in conflict["candidate"]["reason"]

    # 显式记住同标题冲突内容 → 直接更新已有条目并保留历史
    updated = store.capture({
        "title": "发布约定", "content": "先发公告，再观察一小时", "kind": "convention",
        "scope": "global", "source": "auto-explicit", "reason": "用户明确要求记住",
        "confidence": 0.95, "auto": True,
    })
    assert updated["action"] == "updated"
    assert store.get(existing["id"])["content"] == "先发公告，再观察一小时"
    assert len([e for e in store.list_entries() if e["title"] == "发布约定"]) == 1
    assert store.snapshot()["versions"]


# ---------------- 收件箱存储 ----------------

def make_store(tmp_path: Path) -> KnowledgeStore:
    return KnowledgeStore(tmp_path / "knowledge")


def _capture_pending(store: KnowledgeStore, title: str, body: str, **kw):
    return store.capture({
        "title": title, "content": body, "kind": kw.get("kind", "convention"),
        "tags": kw.get("tags", ["约定"]), "scope": kw.get("scope", "global"),
        "source": "rule-heuristic", "reason": "测试候选", "confidence": 0.78, "auto": False,
    })


def test_capture_pending_accept_dismiss_and_dedupe(tmp_path):
    store = make_store(tmp_path)
    r1 = _capture_pending(store, "包管理器约定", "以后都用 pnpm")
    assert r1["action"] == "pending"
    cid = r1["candidate"]["id"]
    # 待确认阶段重复捕获去重
    again = _capture_pending(store, "包管理器约定", "以后都用 pnpm")
    assert again["action"] == "duplicate_candidate"

    # 重启后候选仍在
    reloaded = KnowledgeStore(tmp_path / "knowledge")
    snap = reloaded.snapshot()
    assert snap["stats"]["candidates"] == 1
    assert [c["id"] for c in snap["candidates"]] == [cid]
    assert snap["entries"] == []

    # 接受后才进入条目
    acc = reloaded.accept_candidate(cid)
    assert acc["created"] is True and acc["entry"]["title"] == "包管理器约定"
    assert acc["entry"]["source"] == "rule-heuristic"
    assert acc["entry"]["importance"] == 4
    assert reloaded.list_candidates() == []
    assert reloaded.accept_candidate(cid) is None

    # 已存在的条目再次 capture 返回 duplicate
    dup = _capture_pending(reloaded, "包管理器约定", "以后都用 pnpm")
    assert dup["action"] == "duplicate" and dup["entry"]["id"] == acc["entry"]["id"]

    # dismiss 后删除且不产生条目
    r2 = _capture_pending(reloaded, "临时想法", "这个不必记住")
    assert reloaded.dismiss_candidate(r2["candidate"]["id"]) is True
    assert reloaded.dismiss_candidate(r2["candidate"]["id"]) is False
    assert reloaded.list_candidates() == []
    assert len(reloaded.list_entries()) == 1


def test_capture_auto_and_accept_all_merges_duplicates(tmp_path):
    store = make_store(tmp_path)
    auto = store.capture({
        "title": "发布检查", "content": "发布前跑回归", "kind": "decision",
        "tags": ["发布"], "scope": "global", "source": "auto-explicit",
        "reason": "用户明确要求记住", "confidence": 0.95, "auto": True,
    })
    assert auto["action"] == "saved"
    assert auto["entry"]["kind"] == "decision" and auto["entry"]["importance"] == 4

    _capture_pending(store, "候选A", "以后统一用 ruff")
    _capture_pending(store, "候选B", "以后统一用 pytest")
    # 候选A 在确认前已被手动写入相同条目 → 接受时合并
    store.add("候选A", "以后统一用 ruff", scope="global")
    result = store.accept_all_candidates()
    assert result == {"accepted": 2, "created": 1, "merged": 1}
    assert store.list_candidates() == []
    titles = [e["title"] for e in store.list_entries()]
    assert sorted(titles) == sorted(["候选A", "候选B", "发布检查"])
    assert store.accept_all_candidates() == {"accepted": 0, "created": 0, "merged": 0}


def test_import_personal_facts_is_idempotent(tmp_path):
    store = make_store(tmp_path)
    facts = {"name": "邓子轩", "school": "广东海洋大学", "empty": "", "tags": ["a", "b"]}
    first = store.import_personal_facts(facts, scope="global")
    assert first["imported"] == 3 and first["skipped"] == 1
    entries = {e["title"]: e for e in store.list_entries(scope="global")}
    assert entries["name"]["kind"] == "fact" and entries["name"]["content"] == "邓子轩"
    assert entries["name"]["source"] == "personal-facts"
    assert "个人事实" in entries["name"]["tags"]
    assert __import__("json").loads(entries["tags"]["content"]) == ["a", "b"]

    second = KnowledgeStore(tmp_path / "knowledge").import_personal_facts(facts, scope="global")
    assert second["imported"] == 0 and second["skipped"] == 4
    assert len(store.list_entries(scope="global")) == 3

    # 回填到项目作用域时同样按目标范围去重
    proj = store.import_personal_facts({"name": "邓子轩"}, scope="p1")
    assert proj["imported"] == 1 and proj["skipped"] == 0


# ---------------- runtime 协议与自动捕获 ----------------

def _fake_runtime(store: KnowledgeStore, facts: dict | None = None):
    import yoai_runtime

    sent: list[dict] = []
    fake = types.SimpleNamespace()
    fake.knowledge = store
    fake.projects = types.SimpleNamespace(to_list=lambda: [{"id": "p1", "name": "YoAi"}])
    fake.agent = types.SimpleNamespace(
        context=types.SimpleNamespace(list_all=lambda: dict(facts or {})))

    async def send(msg):
        sent.append(msg)

    async def push(scope=None, extra=None):
        await yoai_runtime.Runtime._push_knowledge_state(fake, scope, extra)

    fake.send = send
    fake._push_knowledge_state = push
    fake._handle_knowledge = types.MethodType(yoai_runtime.Runtime._handle_knowledge, fake)
    fake._capture_knowledge_after_run = types.MethodType(
        yoai_runtime.Runtime._capture_knowledge_after_run, fake)
    fake.sessions = types.SimpleNamespace(get=lambda sid: None)
    fake.scheduler = types.SimpleNamespace(is_session=lambda sid: False)
    fake._run_tools = {}
    return fake, sent


def test_runtime_inbox_and_backfill_commands(tmp_path):
    store = make_store(tmp_path)
    fake, sent = _fake_runtime(store, facts={"name": "邓子轩", "school": "广东海洋大学", "city": ""})

    async def main():
        c1 = _capture_pending(store, "候选一", "以后统一跑 ruff")
        c2 = _capture_pending(store, "候选二", "以后统一跑 pytest")
        c3 = _capture_pending(store, "候选三", "以后都用 pnpm")
        await fake._handle_knowledge("knowledge.inbox_accept", {"id": c1["candidate"]["id"]})
        await fake._handle_knowledge("knowledge.inbox_dismiss", {"id": c2["candidate"]["id"]})
        await fake._handle_knowledge("knowledge.inbox_dismiss", {"id": "missing"})
        await fake._handle_knowledge("knowledge.inbox_accept_all", {"scope": ""})
        await fake._handle_knowledge("knowledge.backfill_facts", {"scope": "global"})
        await fake._handle_knowledge("knowledge.backfill_facts", {"scope": "global"})

    asyncio.run(main())
    acks = [m for m in sent if m["type"] == "knowledge.ack"]
    errors = [m for m in sent if m["type"] == "error"]
    assert any(a["command"] == "knowledge.inbox_accept" and a.get("created") is True for a in acks)
    assert any(a["command"] == "knowledge.inbox_dismiss" and a.get("ok") for a in acks)
    assert any(e.get("stage") == "knowledge" and "候选不存在" in e.get("message", "") for e in errors)
    accept_all = [a for a in acks if a["command"] == "knowledge.inbox_accept_all"]
    assert accept_all[-1]["accepted"] == 1 and accept_all[-1]["created"] == 1
    backfills = [a for a in acks if a["command"] == "knowledge.backfill_facts"]
    assert backfills[0]["imported"] == 2 and backfills[0]["skipped"] == 1
    assert backfills[1]["imported"] == 0 and backfills[1]["skipped"] == 3
    assert store.list_candidates() == []
    titles = {e["title"] for e in store.list_entries()}
    assert {"候选一", "候选三", "name", "school"} <= titles
    states = [m for m in sent if m["type"] == "knowledge.state"]
    assert "candidates" in states[-1] and states[-1]["stats"]["candidates"] == 0


def test_runtime_auto_capture_scope_and_skips(tmp_path):
    store = make_store(tmp_path)
    fake, sent = _fake_runtime(store)

    # 项目会话 → 写入项目作用域
    fake.sessions = types.SimpleNamespace(get=lambda sid: types.SimpleNamespace(
        mode="project", project_id="p1"))
    asyncio.run(fake._capture_knowledge_after_run(
        "记住：项目约定是发布前同步随包副本", "", "sess-1", "run-1"))
    changed = [m for m in sent if m["type"] == "knowledge.changed"]
    assert len(changed) == 1 and changed[0]["scope"] == "p1" and changed[0]["saved"]
    entry = store.list_entries(scope="p1")[0]
    assert entry["source"] == "auto-explicit"
    assert entry["scope"] == "p1"

    # 普通会话的启发式规则 → 待确认 + knowledge.changed
    fake.sessions = types.SimpleNamespace(get=lambda sid: None)
    sent.clear()
    asyncio.run(fake._capture_knowledge_after_run(
        "我们决定以后统一用 pnpm 管理依赖", "", "sess-2", "run-2"))
    changed = [m for m in sent if m["type"] == "knowledge.changed"]
    assert changed and changed[0]["scope"] == "global" and changed[0]["pending"]
    assert len(store.list_candidates()) == 1
    assert store.list_candidates()[0]["scope"] == "global"

    # 定时任务会话跳过
    fake.scheduler = types.SimpleNamespace(is_session=lambda sid: True)
    sent.clear()
    asyncio.run(fake._capture_knowledge_after_run("记住：不应写入", "", "sess-sched", "run-3"))
    assert not [m for m in sent if m["type"] == "knowledge.changed"]
    assert len(store.list_entries()) == 1

    # 本轮工具已调用 kb_remember → 跳过避免重复
    fake.scheduler = types.SimpleNamespace(is_session=lambda sid: False)
    fake._run_tools = {"run-4": ["kb_remember"]}
    sent.clear()
    asyncio.run(fake._capture_knowledge_after_run("记住：已由工具保存", "", "sess-4", "run-4"))
    assert not [m for m in sent if m["type"] == "knowledge.changed"]
    assert len(store.list_entries()) == 1