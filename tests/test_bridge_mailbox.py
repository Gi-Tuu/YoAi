"""传信桥（信箱桥）测试：文件信箱、桥适配器、MCP 信箱服务、Hub 与 runtime 链路。"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))
sys.path.insert(0, str(_ROOT / "apps" / "desktop-tauri" / "runtime"))

from yoai.adapters import AgentConfigError, ExternalAgentHub, MailboxBridgeAdapter  # noqa: E402
from yoai.bridge import Mailbox, MailboxError  # noqa: E402
from yoai.chat import Channel, ChatStore  # noqa: E402


# ---------------- 文件信箱 ----------------

def test_mailbox_post_pull_reply_and_wait(tmp_path):
    box = Mailbox(tmp_path / "bridge")
    letter = box.post("c_abc", "你好，信箱桥")
    assert letter["state"] == "pending" and letter["id"].startswith("m_")
    assert box.pending_count("c_abc") == 1

    # 取信：只取一次，第二次为空
    pulled = box.pull("c_abc")
    assert len(pulled) == 1 and pulled[0]["text"] == "你好，信箱桥"
    assert box.pull("c_abc") == []

    # 回信：同一封不能回两次
    box.reply("c_abc", letter["id"], "收到，这是回信")
    with pytest.raises(MailboxError):
        box.reply("c_abc", letter["id"], "再回一次")

    # 等待回信：直接领取，标记已送回，不会重复
    reply = box.wait_reply("c_abc", letter["id"], timeout_s=1.0, poll_s=0.05)
    assert reply == "收到，这是回信"
    assert box.claim_replies() == []

    # 非法输入
    with pytest.raises(MailboxError):
        box.post("c_abc", "   ")
    with pytest.raises(MailboxError):
        box.post("../evil", "hi")
    with pytest.raises(MailboxError):
        box.reply("c_abc", "m_not_exists", "hi")


def test_mailbox_claim_replies_once_and_late(tmp_path):
    box = Mailbox(tmp_path / "bridge")
    a = box.post("c_abc", "第一封")
    b = box.post("c_abc", "第二封")
    box.pull("c_abc")
    box.reply("c_abc", a["id"], "回一")
    box.reply("c_abc", b["id"], "回二")
    first = box.claim_replies()
    assert [x["text"] for x in first] == ["回一", "回二"]
    assert all(x["agent_id"] == "c_abc" for x in first)
    assert box.claim_replies() == []  # 每封只领一次


# ---------------- 桥适配器 ----------------

def test_bridge_adapter_reply_via_mailbox(tmp_path):
    root = tmp_path / "bridge"
    adapter = MailboxBridgeAdapter("Trae 信箱", str(root), "c_abc", timeout_s=5.0, poll_s=0.05)
    assert adapter.available() is True and adapter.level == "L2"

    box = Mailbox(root)

    def external_agent():
        # 模拟外部应用里的 Agent：取信 → 回信
        for _ in range(100):
            letters = box.pull("c_abc")
            if letters:
                assert letters[0]["text"] == "在吗"
                box.reply("c_abc", letters[0]["id"], "在的，这是 Trae 的回信")
                return
            time.sleep(0.02)

    t = threading.Thread(target=external_agent, daemon=True)
    t.start()
    result = adapter.send("在吗")
    t.join(timeout=2)
    assert result.ok is True and result.text == "在的，这是 Trae 的回信"
    assert result.meta.get("bridge") is True


def test_bridge_adapter_timeout_keeps_letter_then_late_reply_claimed(tmp_path):
    root = tmp_path / "bridge"
    adapter = MailboxBridgeAdapter("Qoder 信箱", str(root), "c_late", timeout_s=0.3, poll_s=0.05)
    result = adapter.send("迟到的信")
    assert result.ok is False and result.meta.get("bridge") is True
    assert "已投递" in result.detail and "超时" in result.detail

    box = Mailbox(root)
    letters = box.pull("c_late")
    assert len(letters) == 1 and letters[0]["text"] == "迟到的信"
    box.reply("c_late", letters[0]["id"], "迟到回信")
    claimed = box.claim_replies()
    assert len(claimed) == 1 and claimed[0]["text"] == "迟到回信"
    assert claimed[0]["agent_id"] == "c_late" and claimed[0]["letter_id"] == letters[0]["id"]


# ---------------- MCP 信箱服务（stdio 协议） ----------------

def test_mcp_mailbox_server_stdio_roundtrip(tmp_path):
    root = tmp_path / "bridge"
    box = Mailbox(root)
    sent = box.post("c_mcp", "来自 YoAi 的信：请只回 OK")

    env = dict(**__import__("os").environ)
    env["PYTHONPATH"] = str(_ROOT / "src") + (
        __import__("os").pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "yoai_mailbox_pull", "arguments": {}}},
    ]
    proc = subprocess.Popen(
        [sys.executable, "-m", "yoai.mcp.mailbox_server", "--root", str(root), "--mailbox", "c_mcp"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", env=env, cwd=str(_ROOT),
    )
    payload = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in requests)
    out, err = proc.communicate(payload, timeout=20)
    assert proc.returncode == 0, err
    replies = [json.loads(line) for line in out.splitlines() if line.strip()]
    assert len(replies) == 3  # 通知没有响应
    init, tools, pulled = replies
    assert init["result"]["serverInfo"]["name"] == "yoai-mailbox"
    assert "tools" in init["result"]["capabilities"]
    names = [t["name"] for t in tools["result"]["tools"]]
    assert names == ["yoai_mailbox_pull", "yoai_mailbox_reply"]
    pull_text = pulled["result"]["content"][0]["text"]
    assert "来自 YoAi 的信：请只回 OK" in pull_text and f"letter_id={sent['id']}" in pull_text
    assert pulled["result"]["isError"] is False

    # 第二轮：针对 letter_id 回信，随后 YoAi 侧能领到回信
    reply_req = {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                 "params": {"name": "yoai_mailbox_reply",
                            "arguments": {"letter_id": sent["id"], "text": "OK"}}}
    # 第一轮进程的 stdin 已关闭；起一个新进程验证「回信」工具
    proc2 = subprocess.Popen(
        [sys.executable, "-m", "yoai.mcp.mailbox_server", "--root", str(root), "--mailbox", "c_mcp"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", env=env, cwd=str(_ROOT),
    )
    out2, err2 = proc2.communicate(json.dumps(reply_req, ensure_ascii=False) + "\n", timeout=20)
    assert proc2.returncode == 0, err2
    reply_resp = json.loads(out2.splitlines()[0])
    assert reply_resp["result"]["isError"] is False
    assert "已回信" in reply_resp["result"]["content"][0]["text"]
    claimed = box.claim_replies()
    assert len(claimed) == 1 and claimed[0]["text"] == "OK"

    # 空信箱与未知工具/方法
    proc3 = subprocess.Popen(
        [sys.executable, "-m", "yoai.mcp.mailbox_server", "--root", str(root), "--mailbox", "c_empty"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", env=env, cwd=str(_ROOT),
    )
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "yoai_mailbox_pull", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 2, "method": "nope/unknown"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "yoai_mailbox_reply", "arguments": {"letter_id": "", "text": "x"}}},
    ]
    out3, err3 = proc3.communicate(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in reqs), timeout=20)
    lines3 = [json.loads(line) for line in out3.splitlines() if line.strip()]
    assert "没有新信" in lines3[0]["result"]["content"][0]["text"]
    assert lines3[1]["error"]["code"] == -32601
    assert lines3[2]["result"]["isError"] is True


# ---------------- 存储 / Hub ----------------

def test_store_accepts_bridge_kind_and_validates(tmp_path):
    hub = ExternalAgentHub(tmp_path)
    item = hub.create_custom({"name": "Trae 信箱", "kind": "bridge", "timeout_s": 20,
                              "bridge": {"type": "mcp_mailbox"}})
    cid = item["id"]
    assert item["custom_kind"] == "bridge" and item["level"] == "L2" and item["available"] is True
    assert item["config"]["bridge_type"] == "mcp_mailbox"
    mcp = item["config"]["mcp"]["mcpServers"]["yoai-mailbox"]
    assert mcp["args"][:3] == ["-m", "yoai.mcp.mailbox_server", "--root"]
    assert "--mailbox" in mcp["args"] and mcp["args"][-1] == cid
    assert mcp["command"] == sys.executable

    ok, message = hub.test(cid)
    assert ok is True and "信箱已就绪" in message

    adapter = hub.get_adapter(cid)
    assert isinstance(adapter, MailboxBridgeAdapter)

    with pytest.raises(AgentConfigError):
        hub.create_custom({"name": "坏桥", "kind": "bridge", "bridge": {"type": "cdp"}})

    # 删除自定义桥：配置与信箱目录一并清理
    box = Mailbox(hub.bridge_root)
    box.post(cid, "残留的信")
    assert (hub.bridge_root / cid).is_dir()
    assert hub.delete(cid) == "custom"
    assert not (hub.bridge_root / cid).exists()

    # 改名 / 停用保留信箱目录
    item2 = hub.create_custom({"name": "Qoder 信箱", "kind": "bridge"})
    cid2 = item2["id"]
    box.post(cid2, "改名前的信")
    hub.update_custom(cid2, {"name": "改个名"})
    assert (hub.bridge_root / cid2).is_dir()
    assert hub.get_adapter(cid2).name == "改个名"


# ---------------- runtime：发信 → 取信 → 回信；迟到回信轮询 ----------------

class _FakeAgent:
    def list_tools(self):
        return []


def _make_runtime(tmp_path):
    import yoai_runtime

    rt = yoai_runtime.Runtime()
    rt.agent = _FakeAgent()
    rt.channel = Channel(ChatStore(tmp_path / "chat" / "chat.json"))
    rt.agent_hub = ExternalAgentHub(tmp_path, drop_dir=tmp_path / "drops")
    out: list[dict[str, Any]] = []

    async def fake_send(msg):
        out.append(msg)

    rt.send = fake_send  # type: ignore[method-assign]
    return rt, out


def _last(out, typ):
    return [m for m in out if m.get("type") == typ][-1]


def test_runtime_bridge_roundtrip_and_late_reply(tmp_path):
    rt, out = _make_runtime(tmp_path)

    asyncio.run(rt.handle({"type": "chat.agent_save", "name": "Trae 信箱", "kind": "bridge",
                           "timeout_s": 20, "bridge": {"type": "mcp_mailbox"}}))
    ack = _last(out, "chat.ack")
    assert ack["ok"] is True
    cid = ack["target"]
    state = _last(out, "chat.state")
    item = next(a for a in state["external"] if a["id"] == cid)
    assert item["custom_kind"] == "bridge" and item["config"]["mcp"]["mcpServers"]["yoai-mailbox"]

    asyncio.run(rt.handle({"type": "chat.open_external", "id": cid}))
    target = f"ext-{cid}"
    assert _last(out, "chat.state")["opened_target"] == target

    box = Mailbox(rt.agent_hub.bridge_root)

    async def roundtrip():
        await rt.handle({"type": "chat.send", "target": target, "text": "帮我看看项目"})
        # 等信投进信箱
        for _ in range(100):
            letters = box.pull(cid)
            if letters:
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("信件没有投进信箱")
        assert letters[0]["text"] == "帮我看看项目"
        box.reply(cid, letters[0]["id"], "这是 Trae 里的回信")
        for _ in range(100):
            replies = [m for m in out if m.get("type") == "chat.msg"
                       and m.get("own") is False and m.get("content") == "这是 Trae 里的回信"]
            if replies:
                return replies[-1]
            await asyncio.sleep(0.05)
        raise AssertionError("没有收到回信")

    reply = asyncio.run(roundtrip())
    assert reply["target"] == target and reply["name"] == "Trae 信箱"

    # 迟到回信：把等待超时调到 0.3s，先让投递超时提示出现，再回信，由轮询送回会话
    rt.agent_hub.get_adapter(cid).timeout_s = 0.3

    async def late_flow():
        await rt.handle({"type": "chat.send", "target": target, "text": "第二封"})
        for _ in range(80):
            msgs = [m for m in out if m.get("type") == "chat.msg" and "已投递" in str(m.get("content"))]
            if msgs:
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("没有出现已投递提示")
        assert msgs[-1]["content"].startswith("[已投递]")
        letters = box.pull(cid)
        assert letters and letters[0]["text"] == "第二封"
        box.reply(cid, letters[0]["id"], "迟到的回信")
        handled = await rt._flush_bridge_replies()
        assert handled == 1
        assert await rt._flush_bridge_replies() == 0  # 不重复送回
        late = [m for m in out if m.get("type") == "chat.msg" and m.get("content") == "迟到的回信"]
        assert late and late[-1]["target"] == target

    asyncio.run(late_flow())
    history = rt.channel.history(target)
    contents = [m.content for m in history]
    assert "第二封" in contents and "迟到的回信" in contents

    # 删除智能体后信件清理，回信不再送进已删会话
    asyncio.run(rt.handle({"type": "chat.agent_delete", "id": cid}))
    assert not (rt.agent_hub.bridge_root / cid).exists()
    assert all(c["id"] != target for c in _last(out, "chat.state")["conversations"])