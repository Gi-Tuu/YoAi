"""Telegram 消息主动触达与远程审批单元测试（全程 mock 网络，不真实发送）。"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "apps" / "desktop-tauri" / "runtime"))

from yoai.connectors import ConnectorError, ConnectorStore  # noqa: E402
from yoai.notify import NotifyCenter, _in_quiet_hours  # noqa: E402


@pytest.fixture()
def center(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> NotifyCenter:
    # 隔离单例缓存与加密文件位置
    monkeypatch.setenv("YOAI_DATA_DIR", str(tmp_path))
    c = NotifyCenter(tmp_path)
    # 用临时独立 store，避免命中测试机真实凭据
    st = ConnectorStore(tmp_path)
    monkeypatch.setattr(c, "store", st)
    st.save_token("telegram", "123456789:AAFakeTokenForUnitTest0000000000", meta={"login": "@TestBot"})
    cfg = c.cfg_store.load()
    cfg["chat_id"] = "555001"
    cfg["chat_label"] = "@tester"
    c.cfg_store.save(cfg)
    return c


class _FakeClient:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict | None]] = []
        self.updates: list[dict] = []

    def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append((str(chat_id), str(text), reply_markup))
        return {"message_id": len(self.sent)}

    def get_updates(self, offset=None, limit=50):
        return list(self.updates)


def test_token_sanitized_in_push(center: NotifyCenter, monkeypatch):
    fake = _FakeClient()
    monkeypatch.setattr(center, "_client", lambda: fake)
    ok = center.send("完成，Key=ghp_abcdefghijklmnopqrstuvwxyz123456 与 123456789:AAFakeTokenForUnitTest0000000000")
    assert ok is True
    _, body, _ = fake.sent[-1]
    assert "ghp_" not in body and "AAFakeToken" not in body and "***" in body


def test_approval_callback_data_size_and_whitelist(center: NotifyCenter):
    loop = asyncio.new_event_loop()
    try:
        fut = loop.create_future()
        key = 'approval/request:["task-very-long-identifier-123456", "run-very-long-identifier-789012", 42]'
        pending = {key: fut}
        text, markup, ticket = center.build_approval_message(key, "bash_exec", "执行 rm -rf build")
        for row in markup["inline_keyboard"]:
            for btn in row:
                assert len(btn["callback_data"].encode("utf-8")) <= 64

        # 1. 他人私聊按钮点击：拒绝
        other_cq = {"id": "cb1", "from": {"id": 999}, "message": {"message_id": 1, "chat": {"id": 999, "type": "private"}}, "data": f"ap|{ticket}|1"}
        toast, _t, _d = center.resolve_callback(other_cq, pending)
        assert "未授权" in toast and not fut.done()

        # 2. 把 bot 拉进群聊点击：拒绝（chat.id 不等于私聊白名单）
        group_cq = {"id": "cb2", "from": {"id": 555001}, "message": {"message_id": 2, "chat": {"id": -100555001, "type": "supergroup"}}, "data": f"ap|{ticket}|1"}
        center.resolve_callback(group_cq, pending)
        assert not fut.done()

        # 3. 本人私聊点击拒绝
        own_deny = {"id": "cb3", "from": {"id": 555001}, "message": {"message_id": 3, "chat": {"id": 555001, "type": "private"}}, "data": f"ap|{ticket}|0"}
        toast, _, dec = center.resolve_callback(own_deny, pending)
        assert dec is False and fut.done() and fut.result() is False

        # 4. 重复点击同一按钮不会覆盖已处理结果
        toast2, _, dec2 = center.resolve_callback(own_deny, pending)
        assert dec2 is None and fut.result() is False
    finally:
        loop.close()


def test_quiet_hours_cross_midnight():
    assert _in_quiet_hours("23:50", "23:30", "08:00") is True
    assert _in_quiet_hours("00:10", "23:30", "08:00") is True
    assert _in_quiet_hours("12:00", "23:30", "08:00") is False


def test_task_duration_and_status_filter(center: NotifyCenter):
    assert center.task_finished_text("帮我跑测试", "done", "全部通过", 5.0) is None
    msg = center.task_finished_text("帮我跑测试", "done", "全部通过", 65.0)
    assert "任务已完成" in msg and "1 分 5 秒" in msg
    # 失败不受 30 秒阈值限制
    err = center.task_finished_text("帮我部署", "failed", "Render 超时", 2.0)
    assert "任务执行失败" in err
    # 用户取消不推送
    assert center.task_finished_text("取消的任务", "cancelled", "", 40.0) is None


def test_bind_chat_from_updates(center: NotifyCenter, monkeypatch):
    fake = _FakeClient()
    fake.updates = [
        {"update_id": 101, "message": {"chat": {"id": -100999, "type": "supergroup"}, "from": {"id": 1}}},
        {"update_id": 102, "message": {"text": "/start", "chat": {"id": 777888, "type": "private", "username": "Gituu"}, "from": {"id": 777888}}},
    ]
    monkeypatch.setattr(center, "_client", lambda: fake)
    res = center.bind_chat_from_updates()
    assert res["ok"] and center.cfg_store.load()["chat_id"] == "777888"
    assert center.cfg_store.load()["tg_offset"] == 103
    assert center.cfg_store.load()["chat_label"] == "@Gitiu" or center.cfg_store.load()["chat_label"] == "@Gitiu" or "Git" in center.cfg_store.load()["chat_label"]


def test_notify_ipc_and_runtime_mixin_loop(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("YOAI_DATA_DIR", str(tmp_path))
    from runtime_notify import RuntimeNotifyMixin, dispatch_notify_ipc

    class DummyRt(RuntimeNotifyMixin):
        def __init__(self):
            self.pending_approvals = {}
            self._notify_center = None

    rt = DummyRt()
    fake = _FakeClient()
    # 预存 token 并构造 center 覆盖 client
    from yoai.notify import NotifyCenter
    c = NotifyCenter(tmp_path)
    st = ConnectorStore(tmp_path)
    monkeypatch.setattr(c, "store", st)
    st.save_token("telegram", "123456789:AAFakeTokenForUnitTest0000000000", meta={"login": "@TestBot"})
    cfg = c.cfg_store.load()
    cfg["chat_id"] = "555001"
    c.cfg_store.save(cfg)
    monkeypatch.setattr(c, "_client", lambda: fake)
    rt._notify_center = c

    async def run():
        res = await dispatch_notify_ipc(rt, "notify.get", {})
        assert res["chat_bound"] is True and res["token_masked"].startswith("****")

        # 发起审批 -> 后台推送按钮 -> 模拟手机点击批准 -> 原 Future 被 resolve
        fut = asyncio.get_running_loop().create_future()
        key = 'approval/request:["t1", "r1", 3]'
        rt.pending_approvals[key] = fut
        rt._notify_approval_requested(key, "git_push", "推送到远端仓库")
        for _ in range(30):
            if fake.sent:
                break
            await asyncio.sleep(0.02)
        assert len(fake.sent) == 1
        _, msg_text, markup = fake.sent[0]
        assert "git_push" in msg_text and markup["inline_keyboard"][0][0]["text"].startswith("✅")
        cb_data = markup["inline_keyboard"][0][0]["callback_data"]

        cq = {"id": "cb-ok", "from": {"id": 555001}, "message": {"message_id": 1, "chat": {"id": 555001, "type": "private"}}, "data": cb_data}
        c.resolve_callback(cq, rt.pending_approvals)
        assert await asyncio.wait_for(fut, 1.0) is True

        # 后台轮询协程 cancel 后正常退出，不向调用方抛出 CancelledError
        rt2 = DummyRt()
        rt2._notify_poll_task = None
        rt2._start_notify_poll()
        await asyncio.sleep(0.05)
        await rt2._stop_notify_poll()
        assert rt2._notify_poll_task is None

        # 任务完成推送（超过阈值）
        txt = c.task_finished_text("重构记忆模块", "done", "已重构完成并通过测试", 95.0)
        assert "任务已完成" in txt and "1 分 35 秒" in txt

    asyncio.run(run())
