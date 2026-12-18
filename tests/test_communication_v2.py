"""通讯页生产化测试：外部智能体单聊、自定义接入、管理操作与演示数据清理。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))
sys.path.insert(0, str(_ROOT / "apps" / "desktop-tauri" / "runtime"))

from yoai.adapters import AgentConfigError, ExternalAgentHub, ExternalAgentStore  # noqa: E402
from yoai.adapters.custom_adapter import OpenAICompatCustomAdapter  # noqa: E402
from yoai.adapters.secret import protect_secret, unprotect_secret  # noqa: E402
from yoai.chat import Channel, ChatStore, Message  # noqa: E402
from yoai.models.http_base import ModelHTTPError, ModelTransportError  # noqa: E402


def _cli_payload(name: str = "回声助手", *, timeout_s: float = 20.0) -> dict[str, Any]:
    return {
        "name": name,
        "kind": "cli",
        "timeout_s": timeout_s,
        "cli": {
            "command": [sys.executable, "-c",
                        "import sys; print('echo:' + sys.argv[1])", "{message}"],
            "cwd": "",
            "json_output": False,
        },
    }


# ---------------- 凭据保护 ----------------

def test_secret_roundtrip_and_hidden():
    token = protect_secret("sk-super-secret-123")
    assert token and "sk-super-secret-123" not in token
    assert unprotect_secret(token) == "sk-super-secret-123"
    assert protect_secret("") == ""
    assert unprotect_secret("") == ""
    assert unprotect_secret("dpapi:not-base64") == ""


# ---------------- 外部智能体存储 ----------------

def test_store_custom_crud_and_validation(tmp_path):
    store = ExternalAgentStore(tmp_path / "external_agents.json")
    rec = store.create_custom({
        "name": "我的网关", "kind": "openai", "timeout_s": 30,
        "openai": {"base_url": "https://relay.example.com/v1", "api_key": "sk-abc",
                   "model": "gpt-x", "system_prompt": "简洁", "max_tokens": 512},
    })
    cid = rec["id"]
    assert cid.startswith("c_")
    raw_text = (tmp_path / "external_agents.json").read_text(encoding="utf-8")
    assert "sk-abc" not in raw_text                       # 密钥不落明文
    assert store.api_key_of(store.get_custom(cid)) == "sk-abc"  # 可还原使用

    # 留空 api_key = 保持原密钥；其他字段更新生效
    updated = store.update_custom(cid, {
        "name": "改名网关", "kind": "openai", "timeout_s": 40, "enabled": False,
        "openai": {"base_url": "https://relay.example.com/v1", "api_key": "",
                   "model": "gpt-y", "max_tokens": 1024},
    })
    assert updated["name"] == "改名网关" and updated["enabled"] is False
    assert store.api_key_of(updated) == "sk-abc"
    assert updated["openai"]["model"] == "gpt-y"

    # 校验：以下都应拒绝且不破坏已有记录
    bad_cases = [
        {"name": "", "kind": "cli", "cli": {"command": ["x", "{message}"]}},
        {"name": "a", "kind": "cli", "cli": {"command": ["x"]}},                      # 缺占位符
        {"name": "a", "kind": "cli", "cli": {"command": []}},
        {"name": "a", "kind": "openai", "openai": {"base_url": "ftp://x", "api_key": "k", "model": "m"}},
        {"name": "a", "kind": "openai", "openai": {"base_url": "https://x", "api_key": "", "model": "m"}},
        {"name": "a", "kind": "openai", "openai": {"base_url": "https://x", "api_key": "k", "model": ""}},
        {"name": "a", "kind": "other"},
        {"name": "a", "kind": "cli", "timeout_s": 1, "cli": {"command": ["x", "{message}"]}},
    ]
    for payload in bad_cases:
        with pytest.raises(AgentConfigError):
            store.create_custom(payload)
    assert len(store.custom_records()) == 1

    assert store.delete_custom(cid) is True
    assert store.delete_custom(cid) is False
    assert store.custom_records() == {}


def test_store_corrupt_file_falls_back(tmp_path):
    path = tmp_path / "external_agents.json"
    path.write_text("{not json", encoding="utf-8")
    store = ExternalAgentStore(path)
    assert store.custom_records() == {}
    assert store.hidden_builtin() == []
    assert path.with_suffix(".json.corrupt").exists()


# ---------------- 自定义 OpenAI 兼容适配器 ----------------

class _Resp:
    def __init__(self, data):
        self._data = data

    def read(self):
        import json
        return json.dumps(self._data).encode("utf-8")


def test_custom_openai_adapter_success_and_errors(monkeypatch):
    calls: list[dict[str, Any]] = []

    def fake_post(url, payload, headers, timeout):
        calls.append({"url": url, "payload": payload, "headers": headers, "timeout": timeout})
        return {"choices": [{"message": {"content": "pong"}}], "usage": {"total_tokens": 3}}

    monkeypatch.setattr("yoai.adapters.custom_adapter.post_json", fake_post)
    adapter = OpenAICompatCustomAdapter(
        "自建网关", base_url="https://relay.example.com/v1/", api_key="sk-k",
        model="m1", system_prompt="你是助手", max_tokens=256, timeout_s=12,
    )
    assert adapter.available() is True
    result = adapter.send("你好")
    assert result.ok and result.text == "pong"
    assert calls[0]["url"] == "https://relay.example.com/v1/chat/completions"
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-k"
    assert calls[0]["payload"]["model"] == "m1"
    assert calls[0]["payload"]["messages"][0]["role"] == "system"

    # 空文本 → 失败
    monkeypatch.setattr("yoai.adapters.custom_adapter.post_json",
                        lambda *a, **k: {"choices": [{"message": {"content": ""}}]})
    assert adapter.send("x").ok is False

    # 401 不重试
    attempts = {"n": 0}

    def unauthorized(*a, **k):
        attempts["n"] += 1
        raise ModelHTTPError(401, "bad key")

    monkeypatch.setattr("yoai.adapters.custom_adapter.post_json", unauthorized)
    res = adapter.send("x")
    assert res.ok is False and "认证被拒" in res.detail and attempts["n"] == 1

    # 429 重试一次后成功（缩短退避）
    monkeypatch.setattr("yoai.adapters.custom_adapter.time.sleep", lambda *_: None)
    state = {"n": 0}

    def flaky(*a, **k):
        state["n"] += 1
        if state["n"] == 1:
            raise ModelHTTPError(429, "slow down")
        return {"choices": [{"message": {"content": "恢复了"}}]}

    monkeypatch.setattr("yoai.adapters.custom_adapter.post_json", flaky)
    assert adapter.send("x").text == "恢复了"
    assert state["n"] == 2

    # 传输错误重试耗尽
    state["n"] = 0

    def down(*a, **k):
        state["n"] += 1
        raise ModelTransportError("connection reset")

    monkeypatch.setattr("yoai.adapters.custom_adapter.post_json", down)
    res = adapter.send("x")
    assert res.ok is False and state["n"] == 2


# ---------------- Hub：合并、测试、改名、隐藏/恢复 ----------------

def test_hub_builtin_custom_merge_and_operations(tmp_path):
    hub = ExternalAgentHub(tmp_path)
    builtin_ids = [a["id"] for a in hub.list_agents() if a["kind"] == "builtin"]
    assert "Claude Code" in builtin_ids

    created = hub.create_custom(_cli_payload("回声助手"))
    cid = created["id"]
    assert created["kind"] == "custom" and created["level"] == "L2" and created["available"] is True
    listed = {a["id"]: a for a in hub.list_agents()}
    assert cid in listed and listed[cid]["name"] == "回声助手"

    ok, message = hub.test(cid)
    assert ok and "echo:这是一条连接测试" in message

    # 内置项：改名 + 隐藏 + 恢复
    hub.rename_builtin("Claude Code", "我的 Claude")
    assert any(a["id"] == "Claude Code" and a["name"] == "我的 Claude" for a in hub.list_agents())
    hub.hide_builtin("Claude Code")
    assert all(a["id"] != "Claude Code" for a in hub.list_agents())
    assert hub.hidden_count() == 1
    assert hub.get_adapter("Claude Code") is None
    assert hub.restore_builtins() == 1
    assert any(a["id"] == "Claude Code" for a in hub.list_agents())
    # 改名在重启后仍保留
    hub2 = ExternalAgentHub(tmp_path)
    assert any(a["id"] == "Claude Code" and a["name"] == "我的 Claude" for a in hub2.list_agents())
    assert cid in [a["id"] for a in hub2.list_agents()]

    # 内置 L1 测试如实提示不能对话
    l1 = next((a for a in hub.list_agents() if a["level"] == "L1"), None)
    if l1 is not None:
        ok, message = hub.test(l1["id"])
        assert ok is False and "仅支持唤起" in message

    # 删除：自定义项真删；内置项隐藏
    assert hub.delete(cid) == "custom"
    assert hub.get_adapter(cid) is None
    assert hub.delete("Qoder") == "builtin"
    assert hub.hidden_count() == 1


def test_hub_openai_agent_public_config_hides_key(tmp_path):
    hub = ExternalAgentHub(tmp_path)
    item = hub.create_custom({
        "name": "中转 GPT", "kind": "openai",
        "openai": {"base_url": "https://relay.example.com/v1", "api_key": "sk-secret",
                   "model": "gpt-x", "system_prompt": "", "max_tokens": 256},
    })
    assert item["config"]["api_key_set"] is True
    assert "sk-secret" not in str(item)
    assert "sk-secret" not in (tmp_path / "external_agents.json").read_text(encoding="utf-8")


# ---------------- 通讯内核：群管理 + 演示数据清理 ----------------

def test_chat_store_group_ops_and_purge_demo(tmp_path):
    store = ChatStore(tmp_path / "chat.json")
    ch = Channel(store)

    class _Peer:
        def __init__(self, pid, name):
            self.id, self.name = pid, name

        async def handle(self, message):
            return "ok"

    for pid in ("p1", "p2", "p3"):
        ch.register(_Peer(pid, pid))
    demo = ch.create_group("YoAi 工作台", ["p1", "p2", "p3"])
    real = ch.create_group("真实群", ["p1"])
    ch._emit(Message.create("user", demo.id, "demo"))
    ch._emit(Message.create("user", real.id, "keep"))
    ch.rename_group(real.id, "改过名的群")
    assert ch.groups()[-1].name == "改过名的群"
    assert ch.remove_member(real.id, "p1") is True
    assert ch.add_member(real.id, "p1") is True

    removed = store.purge_demo({"p1", "p2", "p3"}, "YoAi 工作台")
    assert removed["groups"] == 1 and removed["messages"] == 1
    remaining = store.groups()
    assert [g.name for g in remaining] == ["改过名的群"]
    assert all(m.content != "demo" for m in store.messages())

    assert ch.delete_group(real.id) is True
    assert store.groups() == []
    assert store.count() == 0  # 删群同时清掉该群的历史消息


def test_channel_delete_conversation_removes_history(tmp_path):
    store = ChatStore(tmp_path / "chat.json")
    ch = Channel(store)

    class _Peer:
        id = "ext-x"
        name = "X"

        async def handle(self, message):
            return "reply"

    ch.register(_Peer())
    asyncio.run(ch.send(Message.create("user", "ext-x", "hi")))
    assert len(ch.history("ext-x")) == 2
    assert ch.delete_conversation("ext-x") == "peer"
    assert "ext-x" not in ch.peers
    assert ch.history("ext-x") == []


# ---------------- runtime 通讯页命令链路 ----------------

class _FakeRuntimeAgent:
    def list_tools(self):
        return []


class _NoopRuntime:
    pass


def _make_chat_runtime(tmp_path):
    import yoai_runtime

    rt = yoai_runtime.Runtime()
    rt.agent = _FakeRuntimeAgent()  # 非 None：_ensure_agent 直接返回
    rt.channel = Channel(ChatStore(tmp_path / "chat" / "chat.json"))
    rt.agent_hub = ExternalAgentHub(tmp_path, drop_dir=tmp_path / "drops")
    out: list[dict[str, Any]] = []

    async def fake_send(msg):
        out.append(msg)

    rt.send = fake_send  # type: ignore[method-assign]
    return rt, out


def _run(coro):
    return asyncio.run(coro)


def _last(out: list[dict[str, Any]], typ: str) -> dict[str, Any]:
    return [m for m in out if m.get("type") == typ][-1]


def test_runtime_chat_state_has_no_demo_peers(tmp_path):
    rt, out = _make_chat_runtime(tmp_path)
    _run(rt.handle({"type": "chat.state"}))
    state = _last(out, "chat.state")
    assert state["conversations"] == []          # 不再预置小策/小满/老K 和演示群
    names = {a["name"] for a in state["external"]}
    assert "小策" not in names
    assert any(a["kind"] == "builtin" for a in state["external"])
    assert state["hidden_builtin"] == 0


def test_runtime_external_single_chat_and_management(tmp_path):
    rt, out = _make_chat_runtime(tmp_path)

    # 新建自定义 CLI 智能体
    _run(rt.handle({"type": "chat.agent_save", **_cli_payload("回声助手")}))
    ack = _last(out, "chat.ack")
    assert ack["ok"] is True and ack["target"].startswith("c_")
    cid = ack["target"]

    # 新建 OpenAI 兼容智能体：返回里绝不出现密钥
    _run(rt.handle({"type": "chat.agent_save", "name": "中转", "kind": "openai", "timeout_s": 20,
                    "openai": {"base_url": "https://relay.example.com/v1", "api_key": "sk-secret-xyz",
                               "model": "m", "max_tokens": 128}}))
    import json
    assert "sk-secret-xyz" not in json.dumps(out, ensure_ascii=False)
    state = _last(out, "chat.state")
    assert any(a["id"] == cid and a["kind"] == "custom" for a in state["external"])

    # 点外部智能体 → 直接打开单聊
    _run(rt.handle({"type": "chat.open_external", "id": cid}))
    state = _last(out, "chat.state")
    target = f"ext-{cid}"
    assert state["opened_target"] == target
    conv = next(c for c in state["conversations"] if c["id"] == target)
    assert conv["name"] == "回声助手" and conv["external"] is True

    # 单聊真收发（走自定义 CLI 子进程）
    async def _send_and_wait():
        await rt.handle({"type": "chat.send", "target": target, "text": "你好"})
        for _ in range(200):
            replies = [m for m in out if m.get("type") == "chat.msg" and m.get("own") is False]
            if replies:
                return replies[-1]
            await asyncio.sleep(0.05)
        return None
    reply = _run(_send_and_wait())
    assert reply is not None and "echo:你好" in reply["content"]

    # 测试连接
    _run(rt.handle({"type": "chat.agent_test", "id": cid}))
    ack = _last(out, "chat.ack")
    assert ack["command"] == "chat.agent_test" and ack["ok"] is True
    assert "echo:" in ack["message"]

    # 重命名单聊（同步改智能体显示名）
    _run(rt.handle({"type": "chat.rename", "target": target, "name": "新名字"}))
    state = _last(out, "chat.state")
    assert next(c for c in state["conversations"] if c["id"] == target)["name"] == "新名字"
    assert any(a["id"] == cid and a["name"] == "新名字" for a in state["external"])

    # 建群（空群）→ 拉外部智能体入群（自动注册）→ 移出 → 改群名
    _run(rt.handle({"type": "chat.new_group", "name": "协作群"}))
    state = _last(out, "chat.state")
    gid = state["opened_target"]
    _run(rt.handle({"type": "chat.add_member", "target": gid, "peer_id": cid}))
    state = _last(out, "chat.state")
    group = next(c for c in state["conversations"] if c["id"] == gid)
    assert group["member_ids"] == [target]
    _run(rt.handle({"type": "chat.group_remove", "target": gid, "peer_id": target}))
    state = _last(out, "chat.state")
    assert next(c for c in state["conversations"] if c["id"] == gid)["member_ids"] == []
    _run(rt.handle({"type": "chat.rename", "target": gid, "name": "改名群"}))
    state = _last(out, "chat.state")
    assert next(c for c in state["conversations"] if c["id"] == gid)["name"] == "改名群"

    # 清空历史 + 删除群
    _run(rt.handle({"type": "chat.clear_history", "target": target}))
    assert _last(out, "chat.ack")["message"].startswith("已清空")
    _run(rt.handle({"type": "chat.delete", "target": gid}))
    state = _last(out, "chat.state")
    assert all(c["id"] != gid for c in state["conversations"])

    # 删除自定义智能体：其单聊与会话一并清理
    _run(rt.handle({"type": "chat.agent_delete", "id": cid}))
    state = _last(out, "chat.state")
    assert all(a["id"] != cid for a in state["external"])
    assert all(c["id"] != target for c in state["conversations"])

    # 停用 / 启用内置项 & 隐藏 / 恢复
    builtin_id = "Claude Code"
    _run(rt.handle({"type": "chat.agent_toggle", "id": builtin_id, "enabled": False}))
    state = _last(out, "chat.state")
    assert any(a["id"] == builtin_id and a["enabled"] is False for a in state["external"])
    _run(rt.handle({"type": "chat.agent_delete", "id": builtin_id}))
    state = _last(out, "chat.state")
    assert all(a["id"] != builtin_id for a in state["external"])
    assert state["hidden_builtin"] == 1
    _run(rt.handle({"type": "chat.builtins_restore"}))
    state = _last(out, "chat.state")
    assert any(a["id"] == builtin_id for a in state["external"])
    assert state["hidden_builtin"] == 0

    # 非法请求返回明确失败原因
    _run(rt.handle({"type": "chat.agent_save", "name": "坏配置", "kind": "cli",
                    "cli": {"command": ["echo", "hi"]}}))
    ack = _last(out, "chat.ack")
    assert ack["ok"] is False and "{message}" in ack["message"]
    _run(rt.handle({"type": "chat.delete", "target": "no-such"}))
    ack = _last(out, "chat.ack")
    assert ack["ok"] is False and "不存在" in ack["message"]


def test_runtime_open_disabled_external_rejected(tmp_path):
    rt, out = _make_chat_runtime(tmp_path)
    _run(rt.handle({"type": "chat.agent_save", **_cli_payload("停用助手")}))
    cid = _last(out, "chat.ack")["target"]
    _run(rt.handle({"type": "chat.agent_toggle", "id": cid, "enabled": False}))
    _run(rt.handle({"type": "chat.open_external", "id": cid}))
    ack = _last(out, "chat.ack")
    assert ack["ok"] is False and "已停用" in ack["message"]
    state = _last(out, "chat.state")
    assert all(c["id"] != f"ext-{cid}" for c in state["conversations"])