"""桌面 runtime RuntimeInteropMixin 全链路集成测试（真实本地 WebSocket 中继）。"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
RUNTIME_DIR = ROOT / "apps" / "desktop-tauri" / "runtime"
if str(RUNTIME_DIR) not in sys.path:
    sys.path.insert(0, str(RUNTIME_DIR))

from yoai.interop.client import InteropClient, InteropConfig  # noqa: E402

import runtime_interop as ri_mod  # noqa: E402


def _load_relay():
    spec = importlib.util.spec_from_file_location(
        "interop_relay_for_runtime_test", ROOT / "services" / "interop-relay" / "server.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


relay_mod = _load_relay()


async def _start_server():
    from aiohttp import web
    app = relay_mod.create_app(relay_mod.RelayConfig())
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    return runner, f"ws://127.0.0.1:{port}/ws"


async def _wait_until(pred, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.05)
    raise AssertionError("wait_until timed out")


class _FakeAgent:
    def __init__(self):
        self.prompts: list[str] = []

    async def astream(self, prompt):
        self.prompts.append(prompt)
        yield SimpleNamespace(type="tool_call", data={"tool": "echo_tool"})
        await asyncio.sleep(0.05)
        yield SimpleNamespace(type="done", data={"final_text": "手机任务执行完成：已生成摘要", "status": "ok"})


class _FakeSessions:
    def __init__(self):
        self.agent = _FakeAgent()
        self.items: dict[str, SimpleNamespace] = {"main": SimpleNamespace(id="main", name="默认会话")}
        self.current = self.items["main"]
        self.switched: list[str] = []

    def get(self, sid):
        return self.items.get(sid)

    def list_sessions(self):
        return list(self.items.values())

    def create(self, name):
        sid = f"s-{len(self.items)}"
        self.items[sid] = SimpleNamespace(id=sid, name=name)
        self.current = self.items[sid]
        return self.items[sid]

    def switch(self, sid):
        self.current = self.items[sid]
        self.switched.append(sid)

    def agent_for(self, sid):
        return self.agent


class _FakeHost(ri_mod.RuntimeInteropMixin):
    def __init__(self, tmp_dir: Path):
        self._tmp = tmp_dir
        self.sent_msgs: list[dict] = []
        self.sessions = _FakeSessions()

    async def send(self, msg):
        self.sent_msgs.append(msg)

    def last_state(self):
        states = [m for m in self.sent_msgs if m.get("type") == "interop.state"]
        return states[-1] if states else None


def test_desktop_interop_full_flow(tmp_path, monkeypatch):
    monkeypatch.setattr(ri_mod, "runtime_data_dir", lambda: tmp_path)

    async def scenario():
        runner, url = await _start_server()
        host = _FakeHost(tmp_path)
        mob: InteropClient | None = None
        try:
            # 1. 未配对时请求 state：paired=False，不建立连接
            assert await host._handle_interop("interop.state", {}) is True
            st = host.last_state()
            assert st["paired"] is False

            # 2. 生成配对二维码串
            assert await host._handle_interop("interop.qr", {"ws_url": url}) is True
            ack = [m for m in host.sent_msgs if m.get("type") == "interop.ack"][-1]
            assert ack["ok"] is True
            qr = json.loads(ack["qr_payload"])
            assert qr["t"] == "yoai-interop-pair" and qr["ws"] == url

            # 常规 state 推送绝不泄漏 pair_secret
            raw_state = json.dumps(host.last_state(), ensure_ascii=False)
            assert qr["secret"] not in raw_state

            # 3. 模拟手机扫码连接（state.json 里存有 secret 供中继路由，测试直接读 state.json）
            saved_cfg = json.loads((tmp_path / "interop" / "state.json").read_text(encoding="utf-8"))
            assert saved_cfg["secret"] == qr["secret"]
            mob = InteropClient(InteropConfig(
                pid=qr["pid"], secret=qr["secret"], ws_url=url, role="mobile",
                device_id="phone-real-1", device_name="子轩的手机",
                peer_device_id=qr["dd"]))
            await mob.start()
            await _wait_until(lambda: host.last_state()["peer_online"] is True, 8)

            # 电脑自动锁定手机 device_id 并写回磁盘
            st = host.last_state()
            assert st["peer_device_id"] == "phone-real-1"
            saved2 = json.loads((tmp_path / "interop" / "state.json").read_text(encoding="utf-8"))
            assert saved2["peer_device_id"] == "phone-real-1"

            # 4. 手机发任务 → 未批准绝不执行
            tid = await mob.send_task_offer("整理会议纪要", "把今天的会议录音整理成三点结论")
            await _wait_until(lambda: any(o["task_id"] == tid for o in host.last_state()["pending_offers"]))
            await asyncio.sleep(0.2)
            assert host.sessions.agent.prompts == [], "未点击接受前绝不可调用智能体执行"
            assert any(
                m.get("type") == "task_progress" and m.get("status") == "waiting_approval"
                for m in mob.inbox)

            # 5. 本机点击接受 → 后台独立会话执行 → 结果回传手机，且不切换桌面当前会话
            assert await host._handle_interop("interop.task_accept", {"task_id": tid}) is True
            await _wait_until(
                lambda: any(m.get("type") == "task_result" and m.get("task_id") == tid for m in mob.inbox), 10)
            result = [m for m in mob.inbox if m.get("type") == "task_result"][-1]
            assert result["ok"] is True and "手机任务执行完成" in result["summary"]
            assert host.sessions.agent.prompts and "整理会议纪要" in host.sessions.agent.prompts[0]
            assert host.sessions.current.id == "main", "手机任务在独立会话执行，不得切走用户当前会话"
            assert any(t["task_id"] == tid and t["state"] == "done" for t in host.last_state()["accepted_tasks"])

            # 6. 双向加密聊天 + 本地落盘持久化
            await mob._send_inner({"type": "chat", "text": "今晚帮我看看服务器日志", "from_name": "子轩的手机"})
            await _wait_until(lambda: any(c["text"] == "今晚帮我看看服务器日志" for c in host.last_state()["chat"]))
            await host._handle_interop("interop.chat_send", {"text": "收到，我马上处理"})
            await _wait_until(lambda: any(m.get("type") == "chat" and m.get("text") == "收到，我马上处理" for m in mob.inbox))
            chat_disk = json.loads((tmp_path / "interop" / "chat_log.json").read_text(encoding="utf-8"))
            assert [c["text"] for c in chat_disk[-2:]] == ["今晚帮我看看服务器日志", "收到，我马上处理"]

            # 7. 解绑后清空配对密钥并断开
            await host._handle_interop("interop.unpair", {})
            st = host.last_state()
            assert st["paired"] is False and st["peer_device_id"] == ""
        finally:
            await host._interop_shutdown()
            if mob is not None:
                await mob.stop()
            await runner.cleanup()

    asyncio.run(scenario())
