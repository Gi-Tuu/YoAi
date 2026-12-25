"""Desktop IPC runtime 离线测试：协议层 + runtime 命令分发（mock agent，不联网）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

RUNTIME = Path(__file__).resolve().parents[1] / "runtime"
sys.path.insert(0, str(RUNTIME))

from protocol import Seq, encode, error, event, final, ready, status  # noqa: E402


def test_protocol_messages_are_json_lines():
    for msg in (
        ready(tools=["a"], sessions=[], config={}, python="3.13"),
        status("t", "r", 0, "running"),
        event("t", "r", 1, "tool_call", {"tool": "x"}),
        final("t", "r", 2, "done"),
        error("runtime", "boom"),
    ):
        line = encode(msg)
        assert line.endswith("\n")
        parsed = json.loads(line)
        assert parsed["v"] == 1
        assert "\n" not in line[:-1]   # 单行


def test_seq_per_run_independent():
    seq = Seq()
    assert [seq.for_run("t1", "r1") for _ in range(3)] == [0, 1, 2]
    assert [seq.for_run("t1", "r2") for _ in range(2)] == [0, 1]
    seq.reset_run("t1", "r1")
    assert seq.for_run("t1", "r1") == 0


@pytest.mark.asyncio
async def test_runtime_task_start_emits_ordered_events(monkeypatch, capsys):
    """runtime 把 astream 事件翻成有序协议消息（mock agent，零内核改动）。"""
    import yoai_runtime as yr

    rt = yr.Runtime()

    class FakeAgent:
        async def astream(self, task):
            yield SimpleNamespace(type=SimpleNamespace(value="strategy_selected"),
                                  data={"strategy": "react"})
            yield SimpleNamespace(type=SimpleNamespace(value="done"),
                                  data={"final_text": "ok"})

    rt.agent = FakeAgent()
    rt._ensure_agent = lambda: None   # 不构造真 agent
    await rt.start_task("t1", "r1", "任务")
    # 等任务协程完成
    import asyncio
    for _ in range(50):
        if not rt.tasks:
            break
        await asyncio.sleep(0.01)

    lines = [json.loads(l) for l in capsys.readouterr().out.strip().split("\n") if l]
    types = [(m["type"], m.get("event") or m.get("state")) for m in lines]
    assert ("status", "running") in types
    assert ("event", "strategy_selected") in types
    assert ("final", None) in types
    assert ("status", "done") in types
    seqs = [m["seq"] for m in lines if m.get("run_id") == "r1"]
    assert seqs == sorted(set(seqs))   # 严格递增无重复


@pytest.mark.asyncio
async def test_runtime_unknown_command_reports_error(capsys):
    import yoai_runtime as yr
    rt = yr.Runtime()
    await rt.handle({"type": "no_such_cmd"})
    out = capsys.readouterr().out.strip()
    msg = json.loads(out)
    assert msg["type"] == "error" and "no_such_cmd" in msg["message"]


@pytest.mark.asyncio
async def test_runtime_cancel_emits_cancelled(monkeypatch, capsys):
    """取消任务必须发 status(cancelled)，不能静默。"""
    import asyncio
    import yoai_runtime as yr
    rt = yr.Runtime()

    class SlowAgent:
        async def astream(self, task):
            yield SimpleNamespace(type=SimpleNamespace(value="strategy_selected"), data={})
            await asyncio.sleep(5)
            yield SimpleNamespace(type=SimpleNamespace(value="done"), data={"final_text": "never"})

    rt.agent = SlowAgent()
    rt._ensure_agent = lambda: None
    await rt.start_task("tc", "rc", "慢任务")
    await asyncio.sleep(0.05)
    await rt.cancel_task("tc", "rc")
    if "rc" in rt.tasks:
        await rt.tasks["rc"]
    lines = [json.loads(l) for l in capsys.readouterr().out.strip().split("\n") if l]
    states = [m.get("state") for m in lines if m["type"] == "status"]
    assert "cancelled" in states


def test_capsule_drop_uses_local_session_and_rejects_traversal(tmp_path):
    import asyncio
    import base64
    from yoai_runtime import Runtime

    replies = []

    async def send(msg):
        replies.append(msg)

    host = SimpleNamespace(attachments=tmp_path, _session_id=lambda: "test", send=send)
    cmd = dict(type="attachment.prepare", ticket="ticket", name="memo.md",
               payload=base64.b64encode("测试".encode()).decode())
    asyncio.run(Runtime.handle(host, cmd))
    assert replies[-1]["ticket"] == "ticket"
    item = replies[-1]["attachment"]
    assert item["content"] == "测试"
    assert Path(item["path"]).parent == tmp_path / "test"
    for name in ("../x", "a:b", "C:/x"):
        asyncio.run(Runtime.handle(host, dict(cmd, name=name)))
        assert replies[-1]["type"] == "error"
    assert len(list((tmp_path / "test").iterdir())) == 1


def test_tool_file_drop_checks_workspace(tmp_path):
    import asyncio
    from yoai_runtime import Runtime

    root = tmp_path / "work"
    root.mkdir()
    (root / "a.md").write_text("hello", encoding="utf8")
    (tmp_path / "other.txt").write_text("outside", encoding="utf8")
    replies = []

    async def send(msg):
        replies.append(msg)

    host = SimpleNamespace(attachments=tmp_path / "files", _session_id=lambda: "test",
                           _file_root=lambda: (root, "工作区"), send=send)
    for path, workspace in [("../other.txt", root), ("a.md", tmp_path), ("a.md", root)]:
        asyncio.run(Runtime.handle(host, dict(type="attachment.prepare", path=path,
                                             workspace=str(workspace), ticket="test")))
    assert [m["type"] for m in replies] == ["error", "error", "attachment.ready"]
    assert replies[-1]["attachment"]["content"] == "hello"



@pytest.mark.asyncio
async def test_local_search_visible_ordinals_and_workspace(tmp_path):
    import sqlite3
    from yoai_runtime import Runtime
    from yoai.conversation_actions import ConversationActions

    history = tmp_path / "history"
    history.mkdir()
    workspace = tmp_path / "project"
    workspace.mkdir()
    (workspace / "月亮.md").write_text("demo", encoding="utf-8")
    (workspace / "node_modules").mkdir()
    (workspace / "node_modules" / "月亮.md").touch()
    db = history / "older.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE history(id INTEGER PRIMARY KEY,scope TEXT,role TEXT,content TEXT)")
    conn.executemany("INSERT INTO history(scope,role,content) VALUES (?,?,?)", [
        ("older", "user", "月亮撤回"), ("older", "tool", "月亮工具"),
        ("other", "user", "月亮越界"), ("older", "assistant", "月亮可见")])
    conn.commit()
    conn.close()
    original = db.read_bytes()
    actions = ConversationActions(tmp_path)
    actions.add(session_id="older", kind="retract", hide_from=0, hide_until=1)
    replies = []

    async def send(message):
        replies.append(message)

    host = SimpleNamespace(actions=actions, _session_id=lambda: "current", send=send,
                           _file_root=lambda: (workspace, "work"),
                           sessions=SimpleNamespace(data_dir=tmp_path, list_sessions=lambda: [
                               SimpleNamespace(id="current"), SimpleNamespace(id="older"),
                               SimpleNamespace(id="unused")]))
    await Runtime.handle(host, {"type":"search.local", "query":"月亮", "ticket":"t1"})
    await host._search_task
    result, = replies
    assert result["ticket"] == "t1" and not result["partial"]
    assert result["hits"] == [{"sid":"older", "idx":2, "role":"assistant", "text":"月亮可见"}]
    assert result["files"] == ["月亮.md"]
    assert db.read_bytes() == original and not (history / "unused.db").exists()
    await Runtime.handle(host, {"type":"search.local", "query":"月亮", "ticket":"t2"})
    await Runtime.handle(host, {"type":"search.local", "query":"", "ticket":"t3"})
    await host._search_task
    assert len(replies) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "full", "queued", "busy_session"])
async def test_resume_admission(tmp_path, case):
    import yoai_runtime as yr
    from yoai.run_checkpoints import RunCheckpoints

    rt = yr.Runtime()
    rt._ensure_agent = lambda: None
    rt._session_id = lambda: "s"
    rt.checkpoints = RunCheckpoints(tmp_path)
    sent = []

    async def capture(message):
        sent.append(message)

    rt.send = capture
    if case != "missing":
        rt.checkpoints.save(run_id="old", task_id="t", session_id="s", session_name="test",
                            input="测试", reason="timeout", error="timeout", tools=[], partial_text="")
    if case == "busy_session":
        rt.scheduler = SimpleNamespace(is_session=lambda sid: True, busy=lambda: True)
    else:
        rt._active_chat_run = "other"
        rt._MAX_TASK_QUEUE = 0 if case == "full" else 1
        rt._persist_task_queue = lambda: None
    await rt.handle({"type": "task.checkpoints_resume", "checkpoint_id": "old",
                     "task_id": "t2", "run_id": "new"})
    result = next(m for m in sent if m["type"] == "status")
    assert result["run_id"] == "new"
    assert result["state"] == ("queued" if case == "queued" else "failed")
    assert bool(rt.checkpoints.get("old")) == (case in {"full", "busy_session"})


@pytest.mark.asyncio
async def test_approval_matching_and_receipts(tmp_path, monkeypatch):
    import asyncio
    import yoai_runtime as yr

    monkeypatch.setattr(yr, "_data_dir", lambda: tmp_path)
    rt = yr.Runtime()
    rt._active_task_id, rt._active_run_id = "t", "r"
    sent = asyncio.Queue()
    rt.send = sent.put
    async def message():
        return await asyncio.wait_for(sent.get(), 1)
    first = asyncio.create_task(rt._request_host("approval/request", {"tool":"file_write"}))
    request = await message()
    second = asyncio.create_task(rt._request_host("approval/request", {"tool":"shell_run"}))
    cmd = dict(type="approval.reply", task_id="t", run_id="r", request_seq=request["seq"], allow=True)
    await rt.handle(dict(cmd, run_id="other"))
    await rt.handle(dict(cmd, allow="false"))
    await asyncio.sleep(0)
    assert not first.done() and sent.empty()
    await rt.handle(cmd)
    assert await asyncio.wait_for(first, 1) is True
    assert (await message())["data"]["allow"] is True
    next_request = await message()
    await rt.handle(cmd)
    await asyncio.sleep(0)
    assert not second.done()
    await rt.handle(dict(cmd, request_seq=next_request["seq"], allow=False))
    assert await asyncio.wait_for(second, 1) is False
    assert (await message())["data"]["allow"] is False
    assert not rt.pending_approvals


@pytest.mark.asyncio
async def test_space_file_scope_isolated(tmp_path):
    from yoai_runtime import Runtime
    a, b = tmp_path / "first", tmp_path / "other"
    a.mkdir()
    b.mkdir()
    (a / "memo.txt").write_text("A", encoding="utf-8")
    (b / "memo.txt").write_text("B", encoding="utf-8")
    replies = []

    async def send(msg):
        replies.append(msg)

    host = SimpleNamespace(projects={"a": SimpleNamespace(path=str(a), name="A")},
                           _file_root=lambda: (b, "B"), send=send)
    cmd = dict(type="fs.read", ticket="one", project_id="a", path="memo.txt")
    await Runtime.handle(host, cmd)
    assert replies[-1]["type"] == "project.file" and replies[-1]["ticket"] == "one"
    assert replies[-1]["result"]["content"] == "A"
    await Runtime.handle(host, dict(cmd, type="fs.list", path=""))
    assert replies[-1]["result"]["entries"][0]["name"] == "memo.txt"
    for invalid in (dict(cmd, path="../other/memo.txt"), dict(cmd, project_id="missing")):
        await Runtime.handle(host, invalid)
        assert replies[-1]["result"]["type"] == "error"
    await Runtime.handle(host, dict(type="fs.read", path="memo.txt"))
    assert replies[-1]["type"] == "file.content" and replies[-1]["content"] == "B"


@pytest.mark.asyncio
async def test_memory_receipt_only_new_project_entries(tmp_path):
    from yoai_runtime import Runtime
    from yoai.knowledge import KnowledgeStore
    store = KnowledgeStore(tmp_path / "knowledge")
    replies = []

    async def send(msg):
        replies.append(msg)

    host = SimpleNamespace(knowledge=store, scheduler=None, send=send,
                           sessions={"s": SimpleNamespace(mode="project", project_id="p1")},
                           _run_tools={})
    capture = Runtime._capture_knowledge_after_run
    for _ in range(2):
        await capture(host, "记住：项目采用本地存储。", "", "s", "auto")
    assert len(replies) == 1
    assert replies[0]["session_id"] == "s" and replies[0]["run_id"] == "auto"
    assert store.get(replies[0]["entry_ids"][0])["scope"] == "p1"
    before = {e["id"] for e in store.list_entries()}
    host._run_tools["tool"] = ["kb_remember"]
    store.add("其他项目", "其他项目的决定", source="agent", scope="p2")
    store.add("个人", "个人设置", source="agent", scope="global")
    await capture(host, "", "", "s", "tool", before)
    assert len(replies) == 1
    item = store.add("发布", "只发稳定版", source="agent", scope="p1")
    await capture(host, "", "", "s", "tool", before)
    assert replies[-1]["entry_ids"] == [item["id"]]
    assert replies[-1]["scope"] == "p1"


@pytest.mark.asyncio
async def test_memory_tool_receipt_in_stream(tmp_path, monkeypatch):
    import asyncio
    import yoai_runtime as yr
    from yoai.knowledge import KnowledgeStore
    monkeypatch.setenv("YOAI_DATA_DIR", str(tmp_path))
    rt = yr.Runtime()
    rt.knowledge = KnowledgeStore(tmp_path / "knowledge")
    messages = []

    async def send(msg):
        messages.append(msg)

    class Agent:
        async def astream(self, task):
            yield SimpleNamespace(type="tool_call", data={"tool": "kb_remember"})
            rt.knowledge.add("项目约定", "使用测试数据", source="agent")
            yield SimpleNamespace(type="tool_result", data={"tool": "kb_remember", "ok": True})
            yield SimpleNamespace(type="done", data={"final_text": "ok"})

    rt.agent = Agent()
    rt.send = send
    rt._ensure_agent = lambda: None
    await rt.start_task("task", "run", "记录项目约定")
    await asyncio.wait_for(asyncio.gather(*rt.tasks.values()), 3)
    assert not [m for m in messages if m["type"] == "error"]
    changed = [m for m in messages if m["type"] == "knowledge.changed"]
    assert len(changed) == 1 and changed[0]["saved"] == ["项目约定"]


def test_goal_save_ack_and_stale_edit(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock
    from yoai_runtime import Runtime
    from yoai.goals import GoalManager

    goals = GoalManager(tmp_path / "goals.json")
    rt = SimpleNamespace(agent=SimpleNamespace(goals=goals), _ensure_agent=lambda: None,
                         send=AsyncMock(), _push_snapshot=AsyncMock())
    cmd = dict(type="goal.save", ticket="t", plan=dict(title="远行", steps=["准备"], checked=[False]))
    asyncio.run(Runtime.handle(rt, cmd))
    ack = rt.send.await_args.args[0]
    assert ack["ticket"] == "t" and ack["type"] == "goal.saved"
    gid = ack["id"]
    cmd["plan"] = goals.get_goal(gid).copy()
    goals.update_steps(gid, ["[x] 准备"])
    asyncio.run(Runtime.handle(rt, cmd))
    assert rt.send.await_args.args[0]["error"]
    assert rt._push_snapshot.await_count == 2
    assert goals.get_goal(gid)["checked"] == [True]


def test_planning_requires_explicit_adoption(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock
    from yoai_runtime import Runtime
    from yoai.goals import GoalManager

    async def plan():
        goals = GoalManager(tmp_path / "plan.json")
        gid = goals.create_goal("山行", ["第一站"])
        before = goals.get_goal(gid).copy()
        model = SimpleNamespace(achat=AsyncMock(return_value=SimpleNamespace(
            content='[{"name":"近路","steps":["桥"]},{"name":"远路","steps":["渡口"]}]')))
        rt = SimpleNamespace(agent=SimpleNamespace(goals=goals, model=model), _ensure_agent=lambda: None,
                             send=AsyncMock(), _push_snapshot=AsyncMock())
        await Runtime.handle(rt, dict(type="goal.propose", ticket="p", id=gid,
                                     updated_at=before["updated_at"], prompt="尽量近"))
        await rt._planning
        response = rt.send.await_args.args[0]
        assert response["ticket"] == "p" and len(response["options"]) == 2
        assert before == goals.get_goal(gid)
        await Runtime.handle(rt, dict(type="goal.save", ticket="s", plan=dict(
            id=gid, updated_at=before["updated_at"], reroute=dict(response["options"][0],lane=-1))))
        assert goals.get_goal(gid)["steps"] == ["桥"]
        assert goals.get_goal(gid)["routes"][0]["steps"] == ["第一站"]
        rt._push_snapshot.assert_awaited_once()
    asyncio.run(plan())


@pytest.mark.asyncio
async def test_runtime_search_config_roundtrip_and_test(monkeypatch, tmp_path):
    """搜索设置 IPC：读取脱敏、保存生效、草稿测试（mock 搜索）。"""
    from unittest.mock import AsyncMock
    import yoai_runtime as yr
    from yoai import web_search as ws

    monkeypatch.setattr(yr, "_data_dir", lambda: tmp_path)
    rt = SimpleNamespace(send=AsyncMock())
    await yr.Runtime._handle_search_config(rt, "search.config_get", {})
    msg = rt.send.await_args.args[0]
    assert msg["type"] == "search.config"
    assert msg["config"]["tavily_enabled"] is True
    assert msg["config"]["tavily_api_key"] == ""

    rt.send.reset_mock()
    await yr.Runtime._handle_search_config(rt, "search.config_set", {
        "patch": {"serper_api_key": "serper-secret-123", "searxng_url": "http://127.0.0.1:8888/"},
    })
    saved = ws.SearchConfig(tmp_path).load()
    assert saved["serper_api_key"] == "serper-secret-123"
    assert saved["searxng_url"] == "http://127.0.0.1:8888"
    ack = rt.send.await_args.args[0]
    assert ack["type"] == "search.config_ack"
    assert "*" in ack["config"]["serper_api_key"]
    assert "serper-secret-123" not in str(ack)

    rt.send.reset_mock()
    await yr.Runtime._handle_search_config(rt, "search.config_set", {
        "patch": {"custom_providers": [{
            "id": "my_search", "name": "我的搜索",
            "url": "https://search.example/api", "method": "POST",
            "headers": {"Authorization": "Bearer custom-secret-456"},
            "body": {"query": "{query}", "count": "{size}"},
            "results_path": "data.items",
        }]},
    })
    saved = ws.SearchConfig(tmp_path).load()
    assert saved["custom_providers"][0]["id"] == "my_search"
    ack = rt.send.await_args.args[0]
    assert ack["config"]["custom_providers"][0]["headers"]["Authorization"] != \
        "Bearer custom-secret-456"
    assert "custom-secret-456" not in str(ack)
    assert ack["config"]["providers"][0]["id"] == "custom:my_search"

    rt.send.reset_mock()
    monkeypatch.setattr(ws, "run_search", lambda *a, **k: {
        "ok": True, "query": "Python", "queries_tried": ["Python"], "count": 2,
        "providers": {"succeeded": ["tavily"], "failed": []}, "results": [],
    })
    await yr.Runtime._handle_search_config(rt, "search.config_test", {
        "patch": {"tavily_enabled": True}, "query": "Python",
    })
    ack = rt.send.await_args.args[0]
    assert ack["type"] == "search.config_ack" and ack["test"]["ok"] is True
    assert "tavily" in ack["message"]


@pytest.mark.asyncio
async def test_runtime_mcp_config_accepts_standard_mcp_servers(tmp_path):
    """MCP 设置 IPC：粘贴标准 mcpServers 后规范化为内部 servers 格式并重载。"""
    from unittest.mock import AsyncMock
    import yoai_runtime as yr
    from yoai.mcp import McpManager

    manager = McpManager(tmp_path, timeout=2)
    manager.refresh = lambda: []           # 只验证配置解析与落盘，不拉起真实 server
    rt = SimpleNamespace(mcp_manager=manager, send=AsyncMock())
    standard = {"mcpServers": {"search": {
        "type": "http", "url": "https://example.com/mcp",
        "headers": {"Authorization": "Bearer token"},
    }, "local": {"command": "npx", "args": ["-y", "demo"]}}}
    await yr.Runtime._handle_tools_commands(
        rt, {"type": "mcp.config_set", "text": json.dumps(standard)}, "mcp.config_set", "", "")
    saved = json.loads(manager.path.read_text(encoding="utf-8"))
    by_name = {s["name"]: s for s in saved["servers"]}
    assert by_name["search"]["transport"] == "http"
    assert by_name["search"]["url"] == "https://example.com/mcp"
    assert by_name["local"]["transport"] == "stdio"
    assert by_name["local"]["command"] == "npx"
    assert rt.send.await_args_list[0].args[0]["type"] == "mcp.ack"


@pytest.mark.asyncio
async def test_change_published_before_next_step_and_deduplicated(tmp_path, capsys, monkeypatch):
    import asyncio
    import yoai_runtime as yr
    from yoai.file_changes import FileChangeStore

    monkeypatch.setattr(yr, "_data_dir", lambda: tmp_path)
    rt = yr.Runtime()
    rt._session_id = lambda: "test-session"
    rt.file_changes = FileChangeStore(tmp_path)
    rt._ensure_agent = lambda: None
    class Writer:
        wrote = False

        async def astream(self, task):
            def emit(name, **data):
                return SimpleNamespace(type=SimpleNamespace(value=name), data=data)
            if self.wrote:  # The optional post-write self-check only reads.
                yield emit("done", final_text="checked")
                return
            self.wrote = True
            for tool, action, path in (("proj_write", "create", "readme.md"),
                                       ("patch_text", "patch_text", "view.tsx"),
                                       ("other", "patch", "test.yaml")):
                yield emit("tool_call", tool=tool)
                rt.file_changes.append(session_id="test-session", project_id="p",
                                       run_id="rr", action=action, path=path, after="hello")
                yield emit("tool_result", tool=tool, ok=True)
            yield emit("done", final_text="ok")

    rt.agent = Writer()
    await rt.start_task("tt", "rr", "test")
    for _ in range(150):
        if not rt.tasks:
            break
        await asyncio.sleep(.01)
    messages = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    events = [m for m in messages if m.get("run_id") == "rr"]
    seqs = [m["seq"] for m in events]
    assert seqs == sorted(set(seqs))
    calls = [i for i,m in enumerate(events) if m.get("event")=="tool_call"]
    edits = [i for i,m in enumerate(events) if m["type"]=="file.changed"]
    assert [events[i]["change"]["path"] for i in edits] == ["readme.md","view.tsx","test.yaml"]
    assert edits[0] < calls[1] < edits[1] < calls[2] < edits[2]
    assert edits[2] < next(i for i,m in enumerate(events) if m["type"]=="final")
