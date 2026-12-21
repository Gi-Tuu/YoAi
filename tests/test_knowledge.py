"""项目记忆 / 个人知识库：存储、关系图谱、检索、Agent 工具与自动上下文。"""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
import types
from pathlib import Path

import pytest

from yoai.knowledge import KnowledgeError, KnowledgeStore

ROOT = Path(__file__).resolve().parents[1]
TAURI_RUNTIME = ROOT / "apps" / "desktop-tauri" / "runtime"
sys.path.insert(0, str(TAURI_RUNTIME))


def make_store(tmp_path: Path) -> KnowledgeStore:
    return KnowledgeStore(tmp_path / "knowledge")


# ---------------- 存储与 CRUD ----------------

def test_add_get_update_delete_and_persist(tmp_path):
    store = make_store(tmp_path)
    entry = store.add("发布约定", "发布前必须同步随包 Python 副本", kind="convention",
                      tags="#发布, 约定 发布", scope="global", importance=9, pinned=True,
                      source="user")
    assert entry["id"].startswith("k-")
    assert entry["importance"] == 5                 # 钳制到 1..5
    assert entry["tags"] == ["发布", "约定"]         # 去重、去 #
    assert entry["pinned"] is True and entry["source"] == "user"
    assert entry["title"] == "发布约定"

    reloaded = KnowledgeStore(tmp_path / "knowledge")
    got = reloaded.get(entry["id"])
    assert got is not None and got["content"] == entry["content"]

    updated = reloaded.update(entry["id"], title="发布约定 v2", content="同步 runtime 与 python",
                              kind="decision", tags="发布, 桌面端", importance=4, pinned=False)
    assert updated["title"] == "发布约定 v2" and updated["kind"] == "decision"
    assert updated["tags"] == ["发布", "桌面端"] and updated["pinned"] is False
    assert updated["created_at"] == entry["created_at"]

    assert reloaded.delete(entry["id"]) is True
    assert reloaded.get(entry["id"]) is None
    assert reloaded.delete(entry["id"]) is False
    assert KnowledgeStore(tmp_path / "knowledge").get(entry["id"]) is None


def test_validation_errors(tmp_path):
    store = make_store(tmp_path)
    with pytest.raises(KnowledgeError):
        store.add("", "x")
    with pytest.raises(KnowledgeError):
        store.add("title", "x", kind="bogus")
    with pytest.raises(KnowledgeError):
        store.add("title", "x", scope="bad scope!")
    with pytest.raises(KnowledgeError):
        store.add("title", "x", tags="bad#tag")
    with pytest.raises(KnowledgeError):
        store.update("missing", title="x")
    with pytest.raises(KnowledgeError):
        store.link("a", "b")


def test_corrupt_file_backs_up_and_recovers(tmp_path):
    root = tmp_path / "knowledge"
    root.mkdir()
    (root / "graph.json").write_text("{broken", encoding="utf-8")
    store = KnowledgeStore(root)
    assert store.list_entries() == []
    assert (root / "graph.json.corrupt").exists()
    e = store.add("恢复后新增", "正常写入")
    assert KnowledgeStore(root).get(e["id"]) is not None


# ---------------- 关系图谱 ----------------

def test_explicit_links_mentions_and_unlink(tmp_path):
    store = make_store(tmp_path)
    a = store.add("发布流程", "先提交，再同步随包副本，最后打包。", tags="发布")
    b = store.add("随包副本", "runtime 与 python 两处都要同步。", tags="发布, 构建")
    c = store.add("打包脚本", "参考发布流程执行。", tags="构建")
    d = store.add("无关条目", "今天天气不错", tags="生活")

    snap = store.snapshot()
    edges = snap["edges"]
    # c 提及 a 的标题 → mentions
    ab = [e for e in edges if {e["source"], e["target"]} == {a["id"], c["id"]}]
    assert len(ab) == 1 and ab[0]["relation"] == "mentions"
    # 明确 link 复用同一对节点的边（不重复连线）
    edge = store.link(a["id"], b["id"], "depends_on", 1.5)
    assert edge["relation"] == "depends_on"
    again = store.link(b["id"], a["id"], "related")
    assert again["id"] == edge["id"] and again["weight"] == 1.5
    with pytest.raises(KnowledgeError):
        store.link(a["id"], a["id"], "related")
    assert store.neighbors(a["id"])

    graph = store.graph()
    entry_nodes = {n["id"] for n in graph["nodes"] if n["kind"] == "entry"}
    tag_nodes = {n["id"] for n in graph["nodes"] if n["kind"] == "tag"}
    assert entry_nodes == {a["id"], b["id"], c["id"], d["id"]}
    assert {"tag:发布", "tag:构建", "tag:生活"} <= tag_nodes
    tagged = [e for e in graph["edges"] if e["relation"] == "tagged"]
    assert len(tagged) == 5  # a:发布 b:发布 b:构建 c:构建 d:生活
    assert all(n["size"] > 0 for n in graph["nodes"])

    # 删除关系：显式边与提及边
    assert store.unlink(edge["id"]) == 1
    assert store.unlink(source=a["id"], target=c["id"]) == 1
    assert store.snapshot()["edges"] == []

    # 删除条目会清理相关关系
    store.link(a["id"], b["id"], "related")
    assert store.delete(a["id"]) is True
    assert all(a["id"] not in (e["source"], e["target"]) for e in store.snapshot()["edges"])


def test_update_creates_mention_edge(tmp_path):
    store = make_store(tmp_path)
    a = store.add("桌面端热更新", "见发布约定")
    b = store.add("发布约定", "更新必须保留回滚守卫")
    edges = store.snapshot()["edges"]
    assert len(edges) == 1 and edges[0]["relation"] == "mentions"
    assert {edges[0]["source"], edges[0]["target"]} == {a["id"], b["id"]}


def test_mention_auto_link_requires_title_length(tmp_path):
    store = make_store(tmp_path)
    a = store.add("X", "正文包含 Y")
    b = store.add("Y", "正文")
    assert store.snapshot()["edges"] == []
    store.update(a["id"], content="正文包含 桌面端")
    store.add("桌面端", "另一个条目")
    assert len(store.snapshot()["edges"]) == 1


# ---------------- 检索、作用域与上下文 ----------------

def test_search_scope_and_snippets(tmp_path):
    store = make_store(tmp_path)
    g = store.add("全局发布规范", "所有项目发布前要跑测试", tags="发布, 规范", importance=4)
    p = store.add("项目发布清单", "YoAi 桌面端同步随包副本并打包", tags="发布", scope="proj1")
    other = store.add("别的项目", "发布前不要动生产数据", scope="proj2")

    hits = store.search("发布", scope="proj1")
    ids = [h["id"] for h in hits]
    assert p["id"] in ids and g["id"] in ids and other["id"] not in ids
    assert all("score" in h for h in hits)
    assert hits[0]["snippet"]
    # 标题命中的两条都在前面
    assert set(ids[:2]) == {p["id"], g["id"]}

    only_global = store.search("发布", scope="global")
    assert [h["id"] for h in only_global] == [g["id"]]
    everything = store.search("发布", None, include_global=False)
    assert {h["id"] for h in everything} == {g["id"], p["id"], other["id"]}
    assert store.search("", scope="proj1") == []

    snap = store.snapshot(scope="proj1")
    assert [e["id"] for e in snap["entries"]] == [p["id"]]
    assert snap["stats"]["entries"] == 3 and snap["stats"]["shown"] == 1


def test_render_context_prioritizes_query_and_pinned(tmp_path):
    store = make_store(tmp_path)
    assert store.render_context("global", "发布") == ""
    pinned = store.add("置顶约定", "必须保留快捷方式", pinned=True, tags="桌面")
    rel = store.add("发布检查清单", "提交、同步副本、打包三步", tags="发布", importance=5)
    store.add("项目约定", "只在项目模式写文件", scope="proj1")
    store.add("全局噪音", "无关内容", scope="global")
    # 修正：项目条目不应进入 global
    ctx = store.render_context("global", "发布", max_chars=1400)
    assert "发布检查清单" in ctx and "置顶约定" in ctx
    assert "只在项目模式写文件" not in ctx
    assert ctx.startswith("【已知的项目记忆 / 个人知识库")
    # 项目作用域带上 global
    ctx_p = store.render_context("proj1", "", max_chars=1400)
    assert "只在项目模式写文件" in ctx_p and "发布检查清单" in ctx_p
    # 截断
    short = store.render_context("global", "", max_chars=80)
    assert len(short) <= 80 and short.endswith("…（已截断）")
    block = store.context_block("global", "发布")
    assert block.endswith("\n\n") and block == ctx + "\n\n"
    assert rel["id"] in [h["id"] for h in store.search("发布检查清单", "global")]


def test_search_natural_language_synonyms_and_ranking(tmp_path):
    store = make_store(tmp_path)
    release = store.add("发布约定", "发布前必须同步 runtime 与 python 随包副本，再打安装包",
                        tags="发布, 构建", importance=4)
    pkg = store.add("包管理器规范", "统一用 pnpm 管理依赖", tags="约定")
    noise = store.add("晚餐笔记", "今晚吃番茄炒蛋", tags="生活")

    # 自然语言问句 + “发版→发布”同义词扩展
    hits = store.search("发版前要做什么？", "global")
    ids = [h["id"] for h in hits]
    assert release["id"] in ids and noise["id"] not in ids
    assert hits[0]["id"] == release["id"]
    assert hits[0]["matched_terms"] and hits[0]["snippet"]

    # 英文/技术词命中
    pkg_hits = store.search("pnpm 依赖管理", "global")
    assert pkg_hits and pkg_hits[0]["id"] == pkg["id"]
    # 完全无关的提问不返回噪音
    assert store.search("火星温度是多少", "global") == []
    assert store.search("的了吗呢", "global") == []


def test_render_context_drops_noise_and_falls_back_when_no_hit(tmp_path):
    store = make_store(tmp_path)
    store.add("发布检查清单", "提交、同步副本、打包三步", tags="发布", importance=5)
    noise = store.add("随手笔记", "今天买水果", importance=3)
    store.add("置顶约定", "必须保留快捷方式", pinned=True)
    ctx = store.render_context("global", "发布前要做什么", max_chars=1400)
    assert "发布检查清单" in ctx and "置顶约定" in ctx
    assert noise["title"] not in ctx
    # 无命中时只保留置顶/高重要性背景，不把普通条目全灌进去
    ctx_miss = store.render_context("global", "火星温度是多少", max_chars=1400)
    assert "置顶约定" in ctx_miss and "发布检查清单" in ctx_miss
    assert noise["title"] not in ctx_miss


def test_merge_or_add_dedupes_and_updates_conflict_with_history(tmp_path):
    store = make_store(tmp_path)
    first = store.merge_or_add("发布约定", "发布前必须同步随包副本", kind="convention",
                               tags="发布", source="user")
    assert first["action"] == "saved"
    eid = first["entry"]["id"]

    exact = store.merge_or_add("发布约定", "发布前必须同步随包副本", kind="convention",
                               tags="发布, 桌面端", source="user")
    assert exact["action"] == "merged" and exact["entry"]["id"] == eid
    assert set(exact["entry"]["tags"]) >= {"发布", "桌面端"}
    assert len(store.list_entries()) == 1

    conflict = store.merge_or_add("发布约定", "先发公告，再观察一小时", kind="convention",
                                  tags="发布", source="agent", importance=5)
    assert conflict["action"] == "updated" and conflict["entry"]["id"] == eid
    assert "先发公告" in store.get(eid)["content"]
    assert store.get(eid)["importance"] == 5
    assert "agent" in store.get(eid).get("merged_sources", [])
    assert len(store.list_entries()) == 1
    assert len(store.snapshot()["versions"]) >= 1


def test_import_personal_facts_updates_changed_values_only(tmp_path):
    store = make_store(tmp_path)
    first = store.import_personal_facts({"name": "邓子轩", "city": "湛江"})
    assert first["imported"] == 2 and first["updated"] == 0
    second = store.import_personal_facts({"name": "邓子轩", "city": "湛江"})
    assert second["imported"] == 0 and second["updated"] == 0 and second["skipped"] == 2

    changed = store.import_personal_facts({"name": "邓子轩", "city": "东莞"})
    assert changed["imported"] == 0 and changed["updated"] == 1 and changed["skipped"] == 1
    entries = {e["title"]: e for e in store.list_entries()}
    assert entries["city"]["content"] == "东莞"
    assert entries["name"]["content"] == "邓子轩"

    # 手动维护的同名条目不被回填覆盖
    manual = store.add("school", "手动维护学校", scope="global", source="user")
    skipped = store.import_personal_facts({"school": "广东海洋大学"})
    assert skipped["updated"] == 0 and skipped["skipped"] == 1
    assert store.get(manual["id"])["content"] == "手动维护学校"


# ---------------- Agent 工具 ----------------

def _call(spec, **kwargs):
    result = spec.handler(**kwargs)
    if inspect.isawaitable(result):
        result = asyncio.run(result)
    return result


def test_tool_specs_roundtrip(tmp_path):
    pytest.importorskip("yai_core")
    store = make_store(tmp_path)
    specs = {s.name: s for s in store.tool_specs("proj1")}
    assert set(specs) == {"kb_query", "kb_write", "kb_delete"}

    saved = json.loads(_call(specs["kb_write"], action="remember", title="发布约定",
                             content="同步 runtime 与 python 副本", kind="convention",
                             tags="发布, 桌面端", importance=4))
    assert saved["saved"] is True and saved["scope"] == "proj1"
    eid = saved["id"]

    # 工具绑定了会话作用域，scope 不能由模型随意改
    scoped_saved = json.loads(_call(specs["kb_write"], action="remember", title="全局偏好",
                                     content="回答简洁", tags="偏好"))
    assert scoped_saved["scope"] == "proj1"
    g = store.add("全局偏好", "回答简洁", scope="global")

    found = json.loads(_call(specs["kb_query"], action="search", query="副本"))
    assert found["count"] >= 1 and any(r["id"] == eid for r in found["results"])
    got = json.loads(_call(specs["kb_query"], action="get", entry_id=eid))
    assert got["entry"]["title"] == "发布约定"

    other = store.add("随包副本", "两处目录保持一致", scope="proj1")
    linked = json.loads(_call(specs["kb_write"], action="link", source_id=eid, target_id=other["id"],
                              relation="depends_on"))
    assert linked["linked"] is True and linked["relation"] == "depends_on"

    updated = json.loads(_call(specs["kb_write"], action="update", entry_id=eid,
                               title="发布约定（修订）", importance=5))
    assert updated["updated"] is True
    assert store.get(eid)["title"] == "发布约定（修订）"
    assert store.get(eid)["importance"] == 5

    all_hits = json.loads(_call(specs["kb_query"], action="search", query="偏好", scope_filter="all"))
    assert any(r["id"] == g["id"] for r in all_hits["results"])

    deleted = _call(specs["kb_delete"], entry_id=eid)
    assert "已删除" in deleted and store.get(eid) is None
    assert "找不到" in _call(specs["kb_delete"], entry_id=eid)
    assert "action 只能是" in _call(specs["kb_write"], action="bogus")
    assert "必须提供 entry_id" in _call(specs["kb_write"], action="update")
    assert "必须提供 source_id" in _call(specs["kb_write"], action="link", source_id=eid)
    assert "检索失败" in _call(specs["kb_query"], action="search", query="x", scope_filter="bad scope!")


# ---------------- 权限与 Agent 接入 ----------------

def test_permission_whitelists_only_read_tools():
    from yoai.bootstrap import PERMISSION_LEVELS  # noqa: F401
    from yoai import bootstrap
    import inspect as _inspect
    src = _inspect.getsource(bootstrap)
    assert '"kb_query"' in src
    assert '"kb_remember"' not in src  # 写工具不进智能档白名单
    from yoai.scheduler.policy import READ_ONLY_TOOLS, DEFAULT_UNATTENDED, NEVER_UNATTENDED
    assert {"kb_query"} <= set(READ_ONLY_TOOLS)
    for write_tool in ("kb_remember", "kb_update", "kb_link", "kb_delete"):
        assert write_tool not in READ_ONLY_TOOLS
        assert write_tool not in DEFAULT_UNATTENDED
        assert write_tool not in NEVER_UNATTENDED  # 未擅自放行，也不永久封死


def test_subagent_filters_knowledge_writes():
    from yoai.subagent import filter_subagent_specs, SUBAGENT_EXCLUDED_TOOLS
    for name in ("kb_write", "kb_delete"):
        assert name in SUBAGENT_EXCLUDED_TOOLS
    specs = [types.SimpleNamespace(name=n) for n in
             ("kb_query", "kb_write", "kb_delete", "file_read")]
    left = {s.name for s in filter_subagent_specs(specs)}
    assert left == {"kb_query", "file_read"}


def test_agent_knowledge_tools_scope_and_context_injection(tmp_path, monkeypatch):
    pytest.importorskip("yai_core")
    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel

    store = make_store(tmp_path / "data")
    store.add("发布约定", "发布前同步 runtime 与 python 副本并保留快捷方式", scope="p1",
              tags="发布", pinned=True)
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "agent",
                      knowledge=store, knowledge_scope="", change_context={"project_id": "p1"})
    names = set(agent.list_tools())
    assert {"kb_query", "kb_write", "kb_delete"} <= names
    assert agent.knowledge_scope == "p1"

    captured: list[str] = []

    async def fake_core_astream(text: str):
        captured.append(text)
        if False:  # pragma: no cover - 让它成为异步生成器
            yield None

    agent.core.astream = fake_core_astream  # type: ignore[method-assign]

    async def run():
        async for _ev in agent.astream("发布前要做什么？"):
            pass

    asyncio.run(run())
    assert captured and "发布约定" in captured[0]
    assert captured[0].endswith("【当前请求】\n发布前要做什么？")

    # 关闭自动注入后原样传递
    agent._knowledge_context = False
    captured.clear()
    asyncio.run(run())
    assert captured == ["发布前要做什么？"]


def test_agent_default_store_and_env_disable(tmp_path, monkeypatch):
    pytest.importorskip("yai_core")
    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel

    monkeypatch.setenv("YOAI_KNOWLEDGE", "1")
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "d1")
    assert agent.knowledge is not None and agent.knowledge_scope == "global"
    assert "kb_query" in set(agent.list_tools())
    assert (tmp_path / "d1" / "knowledge").is_dir()

    monkeypatch.setenv("YOAI_KNOWLEDGE", "0")
    off = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "d2")
    assert off.knowledge is None and "kb_query" not in set(off.list_tools())


# ---------------- runtime 协议 ----------------

def test_runtime_knowledge_commands(tmp_path):
    import yoai_runtime

    store = make_store(tmp_path)
    sent: list[dict] = []

    fake = types.SimpleNamespace()
    fake.knowledge = store
    fake.projects = types.SimpleNamespace(to_list=lambda: [{"id": "p1", "name": "YoAi", "path": "E:/"}])

    async def send(msg):
        sent.append(msg)

    async def push(scope=None, extra=None):
        await yoai_runtime.Runtime._push_knowledge_state(fake, scope, extra)

    fake.send = send
    fake._push_knowledge_state = push
    fake._handle_knowledge = types.MethodType(yoai_runtime.Runtime._handle_knowledge, fake)
    handle = fake._handle_knowledge

    async def main():
        await handle("knowledge.state", {})
        await handle("knowledge.add", {"title": "首页约定", "content": "标题保留记忆入口",
                                       "kind": "convention", "tags": "前端, 桌面", "scope": "global"})
        await handle("knowledge.add", {"title": "随包副本", "content": "python 与 runtime 两处",
                                       "scope": "p1"})
        await handle("knowledge.state", {"scope": "p1"})
        await handle("knowledge.import", {"text": "# 发布流程\n先跑测试再打包\n\n# 回滚\n保留上一版安装包",
                                          "scope": "global", "tags": "发布"})
        await handle("knowledge.import", {"text": "# 发布流程\n先跑测试再打包", "scope": "global"})
        await handle("knowledge.link", {"source": "missing", "target": "also-missing", "scope": "global"})
        await handle("knowledge.unknown", {})

    asyncio.run(main())
    states = [m for m in sent if m["type"] == "knowledge.state"]
    acks = [m for m in sent if m["type"] == "knowledge.ack"]
    errors = [m for m in sent if m["type"] == "error"]
    assert states[0]["entries"] == [] and states[0]["projects"][0]["id"] == "p1"
    assert any(e["title"] == "首页约定" and e["kind"] == "convention" for e in store.list_entries())
    assert any(e["scope"] == "p1" and e["title"] == "随包副本" for e in store.list_entries())
    scoped = next(s for s in states if s["scope"] == "p1")
    assert [e["title"] for e in scoped["entries"]] == ["随包副本"]
    assert any(a["command"] == "knowledge.import" and a["imported"] == 2 for a in acks)
    assert len(store.list_entries(scope="global")) == 3  # 首页约定 + 导入 2 条
    assert any("已经导入过" in e.get("message", "") for e in errors)
    assert errors and errors[-1]["type"] == "error"
    # 图谱字段齐全
    graph = scoped["graph"]
    assert {"nodes", "edges"} <= set(graph)
    assert {"entries", "shown", "edges", "tags"} <= set(scoped["stats"])