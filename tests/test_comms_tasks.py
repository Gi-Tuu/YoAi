"""通讯任务化 + 文件/产物传递测试：任务文件收存、信箱文件、MCP、runtime 任务流。"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))
sys.path.insert(0, str(_ROOT / "apps" / "desktop-tauri" / "runtime"))

from yoai.adapters import ExternalAgentHub  # noqa: E402
from yoai.bridge import Mailbox, MailboxError  # noqa: E402
from yoai.chat import Channel, ChatStore  # noqa: E402
from yoai.comms_tasks import CommsTaskStore, TaskFileError  # noqa: E402
from yoai.mcp.mailbox_server import MailboxMcpServer  # noqa: E402


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


# ---------------- 任务文件收存 ----------------

def test_comms_task_store_inputs_retry_and_artifacts(tmp_path):
    store = CommsTaskStore(tmp_path / "comms_tasks")
    inputs = store.save_inputs("t_demo1", [
        {"name": "../简报.txt", "payload": _b64("任务输入内容")},
        {"name": "data.csv", "payload": _b64("a,b\n1,2\n")},
    ])
    assert len(inputs) == 2
    assert inputs[0]["name"] == "简报.txt"  # basename + 去掉穿越
    assert inputs[0]["size"] == len("任务输入内容".encode("utf-8"))
    assert Path(inputs[0]["path"]).is_file()
    assert store.owns_path(inputs[0]["path"]) is True
    assert store.owns_path(tmp_path / "outside.txt") is False

    copied = store.copy_inputs("t_retry1", inputs)
    assert len(copied) == 2 and copied[0]["path"] != inputs[0]["path"]
    assert Path(copied[0]["path"]).read_text(encoding="utf-8") == "任务输入内容"

    artifact = tmp_path / "out report.md"
    artifact.write_text("# 报告\n", encoding="utf-8")
    accepted, errors = store.save_artifacts("t_demo1", [str(artifact), str(tmp_path / "missing.txt")])
    assert len(accepted) == 1 and accepted[0]["name"] == "out report.md"
    assert Path(accepted[0]["path"]).read_text(encoding="utf-8") == "# 报告\n"
    assert errors and "不存在" in errors[0]

    with pytest.raises(TaskFileError):
        store.save_inputs("t_demo1", [{"name": "bad.txt", "payload": "not-base64"}])
    with pytest.raises(TaskFileError):
        store.save_inputs("t_demo1", [{"name": f"f{i}.txt", "payload": _b64("x")} for i in range(6)])


# ---------------- 信箱文件 / 取消 ----------------

def test_mailbox_files_cancel_and_reply_files(tmp_path):
    box = Mailbox(tmp_path / "bridge")
    letter = box.post("c_files", "请处理附件", files=[{"path": "/tmp/a.txt", "name": "a.txt"}])
    pulled = box.pull("c_files")
    assert pulled[0]["files"] == [{"path": "/tmp/a.txt", "name": "a.txt"}]

    box.reply("c_files", letter["id"], "已完成", files=["/tmp/out.md", {"path": "/tmp/out2.md"}])
    rec = box.wait_reply_record("c_files", letter["id"], timeout_s=0.5, poll_s=0.02)
    assert rec is not None and rec["text"] == "已完成"
    assert [f["name"] for f in rec["files"]] == ["out.md", "out2.md"]
    assert box.claim_replies() == []

    letter2 = box.post("c_files", "会被取消")
    assert box.cancel("c_files", letter2["id"]) is True
    assert box.pull("c_files") == []
    assert box.wait_reply_record("c_files", letter2["id"], timeout_s=0.05, poll_s=0.02) is None
    with pytest.raises(MailboxError):
        box.reply("c_files", letter2["id"], "迟到回信")
    assert box.get("c_files", letter2["id"])["state"] == "cancelled"


def test_mcp_mailbox_server_file_roundtrip(tmp_path):
    root = tmp_path / "bridge"
    box = Mailbox(root)
    sent = box.post("c_mcp_files", "请读取附件", files=[{"path": "/tmp/in.txt", "name": "in.txt"}])
    server = MailboxMcpServer(box, "c_mcp_files")
    pull = server.handle({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "yoai_mailbox_pull", "arguments": {}},
    })
    text = pull["result"]["content"][0]["text"]
    assert f"letter_id={sent['id']}" in text and "/tmp/in.txt" in text

    reply = server.handle({
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "yoai_mailbox_reply", "arguments": {
            "letter_id": sent["id"], "text": "做好了", "files": ["/tmp/result.txt"],
        }},
    })
    assert reply["result"]["isError"] is False and "1 个文件" in reply["result"]["content"][0]["text"]
    claimed = box.claim_replies()
    assert claimed[0]["files"] == [{"path": "/tmp/result.txt", "name": "result.txt"}]


# ---------------- runtime：任务卡 + 附件 + 产物 + 取消/重试 ----------------

class _FakeAgent:
    def list_tools(self):
        return []


def _make_runtime(tmp_path):
    import yoai_runtime

    rt = yoai_runtime.Runtime()
    rt.agent = _FakeAgent()
    rt.channel = Channel(ChatStore(tmp_path / "chat" / "chat.json"))
    rt.agent_hub = ExternalAgentHub(tmp_path, drop_dir=tmp_path / "drops")
    rt.comms_task_store = CommsTaskStore(tmp_path / "comms_tasks")
    out: list[dict[str, Any]] = []

    async def fake_send(msg):
        out.append(msg)

    rt.send = fake_send  # type: ignore[method-assign]
    return rt, out


def _msgs(out, typ):
    return [m for m in out if m.get("type") == typ]


def _wait_for(predicate, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


async def _wait_for_async(predicate, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return bool(predicate())


def test_runtime_task_bridge_files_artifacts_cancel_and_retry(tmp_path):
    rt, out = _make_runtime(tmp_path)

    async def flow():
        await rt.handle({"type": "chat.agent_save", "name": "Trae 信箱", "kind": "bridge",
                         "timeout_s": 5, "bridge": {"type": "mcp_mailbox"}})
        cid = _msgs(out, "chat.ack")[-1]["target"]
        await rt.handle({"type": "chat.open_external", "id": cid})
        target = f"ext-{cid}"
        box = Mailbox(rt.agent_hub.bridge_root)

        # 1) 创建带附件的任务：信件里带任务标题/截止/附件路径，任务卡状态推进到 waiting
        await rt.handle({
            "type": "chat.task.create", "target": target, "title": "整理周报",
            "text": "根据附件生成摘要", "deadline": "2099-01-01T00:00:00Z",
            "files": [{"name": "brief.txt", "payload": _b64("本周进展")}],
        })
        assert await _wait_for_async(lambda: any(m.get("kind") == "task" for m in _msgs(out, "chat.msg")))
        task_msg = next(m for m in _msgs(out, "chat.msg") if m.get("kind") == "task")
        task_id = task_msg["task"]["id"]
        input_path = task_msg["task"]["files"][0]["path"]
        assert Path(input_path).is_file() and task_msg["task"]["title"] == "整理周报"
        assert await _wait_for_async(lambda: box.pending_count(cid) == 1)
        letters = box.pull(cid)
        assert len(letters) == 1
        assert "【任务】整理周报" in letters[0]["text"]
        assert "根据附件生成摘要" in letters[0]["text"]
        assert input_path in letters[0]["text"]
        assert letters[0]["files"][0]["path"] == input_path

        # 2) 外部回信并附带产物文件：任务卡变 done，产物复制进任务目录，回复气泡带文件
        artifact_src = tmp_path / "report.md"
        artifact_src.write_text("# 周报产物\n", encoding="utf-8")
        box.reply(cid, letters[0]["id"], "总结完成，见附件", files=[str(artifact_src)])
        assert await _wait_for_async(lambda: any(
            m.get("type") == "chat.msg.updated" and m.get("id") == task_msg["id"]
            and m.get("task", {}).get("status") == "done"
            for m in out
        ))
        updated = next(m for m in _msgs(out, "chat.msg.updated") if m.get("id") == task_msg["id"]
                       and m.get("task", {}).get("status") == "done")
        artifacts = updated["task"]["artifacts"]
        assert len(artifacts) == 1 and Path(artifacts[0]["path"]).read_text(encoding="utf-8") == "# 周报产物\n"
        assert updated["task"]["result"] == "总结完成，见附件"
        reply_msgs = [m for m in _msgs(out, "chat.msg") if m.get("kind") == "reply" and m.get("files")]
        assert reply_msgs and reply_msgs[-1]["files"][0]["name"] == "report.md"
        history = rt._chat_history(target)
        task_entry = next(e for e in history if e.get("kind") == "task")
        assert task_entry["task"]["status"] == "done" and task_entry["task"]["id"] == task_id

        # 3) 取消待取信件任务：信件不再被 pull 到
        await rt.handle({
            "type": "chat.task.create", "target": target, "title": "取消测试",
            "text": "这单会取消", "files": [{"name": "a.txt", "payload": _b64("x")}],
        })
        assert await _wait_for_async(lambda: any(
            m.get("kind") == "task" and m.get("task", {}).get("title") == "取消测试"
            for m in _msgs(out, "chat.msg")
        ))
        cancel_msg = next(m for m in _msgs(out, "chat.msg")
                          if m.get("kind") == "task" and m.get("task", {}).get("title") == "取消测试")
        assert await _wait_for_async(lambda: box.pending_count(cid) == 1)
        await rt.handle({"type": "chat.task.cancel", "target": target, "task_id": cancel_msg["id"]})
        ack = [m for m in _msgs(out, "chat.ack") if m.get("command") == "chat.task.cancel"][-1]
        assert ack["ok"] is True and "已取消" in ack["message"]
        assert box.pull(cid) == []
        cancelled_task = next(m["task"] for m in _msgs(out, "chat.msg.updated")
                              if m.get("id") == cancel_msg["id"] and m.get("task", {}).get("status") == "cancelled")
        assert cancelled_task["status"] == "cancelled"

        # 4) 重试：生成新任务并复制原附件到新任务目录
        await rt.handle({"type": "chat.task.retry", "target": target, "task_id": cancel_msg["id"]})
        assert await _wait_for_async(lambda: any(
            m.get("kind") == "task" and m.get("task", {}).get("retry_of") == cancel_msg["task"]["id"]
            for m in _msgs(out, "chat.msg")
        ))
        retried = next(m for m in _msgs(out, "chat.msg")
                       if m.get("kind") == "task" and m.get("task", {}).get("retry_of") == cancel_msg["task"]["id"])
        assert retried["task"]["title"] == "取消测试"
        assert len(retried["task"]["files"]) == 1
        assert retried["task"]["files"][0]["path"] != cancel_msg["task"]["files"][0]["path"]
        assert Path(retried["task"]["files"][0]["path"]).read_text(encoding="utf-8") == "x"
        await rt.handle({"type": "chat.task.cancel", "target": target, "task_id": retried["id"]})

    asyncio.run(flow())


def test_runtime_task_deadline_timeout(tmp_path):
    rt, out = _make_runtime(tmp_path)

    async def flow():
        await rt.handle({"type": "chat.agent_save", "name": "慢信箱", "kind": "bridge",
                         "timeout_s": 30, "bridge": {"type": "mcp_mailbox"}})
        cid = _msgs(out, "chat.ack")[-1]["target"]
        await rt.handle({"type": "chat.open_external", "id": cid})
        target = f"ext-{cid}"
        from datetime import datetime, timedelta, timezone
        deadline = (datetime.now(timezone.utc) + timedelta(milliseconds=120)).isoformat()
        await rt.handle({
            "type": "chat.task.create", "target": target, "title": "超时任务",
            "text": "永远不回", "deadline": deadline,
        })
        assert await _wait_for_async(lambda: any(
            m.get("kind") == "task" and m.get("task", {}).get("title") == "超时任务"
            for m in _msgs(out, "chat.msg")
        ))
        task_msg = next(m for m in _msgs(out, "chat.msg") if m.get("task", {}).get("title") == "超时任务")
        await asyncio.sleep(0.2)
        assert await rt._expire_comms_tasks() == 1
        updated = [m for m in _msgs(out, "chat.msg.updated")
                   if m.get("id") == task_msg["id"] and m.get("task", {}).get("status") == "timeout"]
        assert updated and updated[-1]["task"]["error"] == "超过截止时间"
        box = Mailbox(rt.agent_hub.bridge_root)
        assert box.pull(cid) == []  # 超时后信件已取消，不再投递

    asyncio.run(flow())