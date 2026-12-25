"""桌面/移动 InteropClient 通过本地中继的真实端到端会话测试。"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.interop.client import InteropClient, InteropConfig
from yoai.interop.crypto import b64d, generate_pair_secret, generate_pid

_spec = importlib.util.spec_from_file_location(
    "interop_relay_server_for_client", ROOT / "services" / "interop-relay" / "server.py")
relay_mod = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
sys.modules[_spec.name] = relay_mod
_spec.loader.exec_module(relay_mod)


async def _start_server():
    from aiohttp import web
    app = relay_mod.create_app(relay_mod.RelayConfig())
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    return runner, f"ws://127.0.0.1:{port}/ws"


async def _wait_until(pred, timeout=5.0):
    end = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < end:
        if pred():
            return True
        await asyncio.sleep(0.05)
    raise AssertionError("condition timed out")


def _make_pair(url: str):
    pid = generate_pid()
    secret = generate_pair_secret()
    desk = InteropClient(InteropConfig(
        pid=pid, secret=secret, ws_url=url, role="desktop",
        device_id="desktop-main", device_name="桌面电脑",
        peer_device_id="mobile-main", auto_accept_offers=False))
    mob = InteropClient(InteropConfig(
        pid=pid, secret=secret, ws_url=url, role="mobile",
        device_id="mobile-main", device_name="安卓手机",
        peer_device_id="desktop-main"))
    return desk, mob


def test_desktop_confirm_gate_and_small_vs_large_artifact():
    async def scenario():
        runner, url = await _start_server()
        desk, mob = _make_pair(url)
        await desk.start()
        await mob.start()
        try:
            await _wait_until(lambda: desk.peer_online and mob.peer_online)

            # 手机给电脑派任务：电脑默认不自动执行，只进 pending_offers
            tid = await mob.send_task_offer("整理桌面周报", "把本周周报整理成要点")
            await _wait_until(lambda: tid in desk.pending_offers)
            assert tid not in desk.accepted_tasks
            # 手机端收到「等待电脑端确认」进度回执
            await _wait_until(lambda: any(
                m.get("type") == "task_progress" and m.get("task_id") == tid
                and m.get("status") == "waiting_approval" for m in mob.inbox))

            # 本机确认接受 → 手机收到 accept 与 running
            offer = await desk.accept_offer(tid)
            assert offer is not None and offer["goal"].startswith("把本周周报")
            assert tid not in desk.pending_offers and tid in desk.accepted_tasks
            await _wait_until(lambda: any(
                m.get("type") == "task_response" and m.get("action") == "accept" for m in mob.inbox))

            # 完成后回传结果：含一个小产物（内联）+ 一个大产物 50KB（剥离内联走 needs_lan）
            await desk.report_result(tid, True, "已整理成 5 点摘要", [
                {"name": "summary.txt", "mime": "text/plain", "data_bytes": b"hello report"},
                {"name": "video.mp4", "mime": "video/mp4", "data_bytes": b"v" * (50 * 1024)},
            ])
            await _wait_until(lambda: any(
                m.get("type") == "task_result" and m.get("task_id") == tid for m in mob.inbox))
            res = next(m for m in mob.inbox if m.get("type") == "task_result" and m.get("task_id") == tid)
            arts = res["artifacts"]
            assert b64d(arts[0]["inline_b64"]) == b"hello report"
            assert arts[0]["sha256"] and arts[1]["inline_b64"] is None
            assert arts[1]["delivery"] == "needs_lan" and arts[1]["size"] == 50 * 1024

            # 拒绝另一个任务：对方收到 reject
            tid2 = await mob.send_task_offer("删除系统文件", "危险测试任务")
            await _wait_until(lambda: tid2 in desk.pending_offers)
            assert await desk.reject_offer(tid2, "危险操作不批准") is True
            await _wait_until(lambda: any(
                m.get("type") == "task_response" and m.get("action") == "reject" for m in mob.inbox))
        finally:
            await desk.stop()
            await mob.stop()
            await runner.cleanup()
    asyncio.run(scenario())


def test_offline_queue_delivery_after_mobile_joins_late_and_wrong_device_rejected():
    async def scenario():
        runner, url = await _start_server()
        # desktop 先上线，mobile 尚未连接 → 发的任务进入离线缓存
        desk = InteropClient(InteropConfig(
            pid="0" * 16, secret=generate_pair_secret(), ws_url=url, role="desktop",
            device_id="desktop-main", device_name="桌面电脑", peer_device_id="mobile-main"))
        # 重新生成合法 pid
        pid = generate_pid()
        desk.config.pid = pid
        secret = generate_pair_secret()
        desk.config.secret = secret
        await desk.start()
        try:
            await asyncio.sleep(0.3)  # 等 desktop 完成 join（此时无 peer，session_key 为 None）
            tid = await desk.send_task_offer("离线期间派给手机的任务", "等手机上线再执行")
            assert len(desk._ws.offline_outbox) >= 1

            mob = InteropClient(InteropConfig(
                pid=pid, secret=secret, ws_url=url, role="mobile",
                device_id="mobile-main", device_name="手机", peer_device_id="desktop-main"))
            await mob.start()
            try:
                # 即使 mobile 刚上线时 desktop 离线缓存的任务早于 mobile 收到 desktop 的 presence 到达，
                # 也应被 mobile 暂存并在身份核验后成功投递，绝不丢失
                await _wait_until(lambda: any(
                    m.get("type") == "task_offer" and m.get("task_id") == tid for m in mob.inbox), timeout=6.0)
            finally:
                await mob.stop()

            # 错误 peer_device_id 的第三方拿到相同 pid 进入 → desktop 核验不匹配并关闭连接、不收任务
            evil = InteropClient(InteropConfig(
                pid=pid, secret=secret, ws_url=url, role="mobile",
                device_id="stranger-device", device_name="陌生人设备"))
            await evil.start()
            try:
                # evil 即使发出加密任务卡，desktop 也不会放进 pending_offers
                evil_tid = await evil.send_task_offer("冒充手机", "恶意任务")
                await asyncio.sleep(0.6)
                assert evil_tid not in desk.pending_offers
            finally:
                await evil.stop()
        finally:
            await desk.stop()
            await runner.cleanup()
    asyncio.run(scenario())
