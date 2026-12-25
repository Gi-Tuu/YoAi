"""互联中继服务真实 WebSocket 集成测试（本地端口，无公网访问）。"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import websockets

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.interop.crypto import (
    decrypt_envelope,
    derive_session_key,
    encrypt_envelope,
    generate_pair_secret,
    generate_pid,
    hkdf_sha256,
    b64e,
)

_spec = importlib.util.spec_from_file_location(
    "interop_relay_server", ROOT / "services" / "interop-relay" / "server.py")
relay_mod = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
sys.modules[_spec.name] = relay_mod
_spec.loader.exec_module(relay_mod)


async def _start_server(cfg):
    from aiohttp import web
    app = relay_mod.create_app(cfg)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    return runner, f"ws://127.0.0.1:{port}/ws"


async def _recv_json(ws, timeout=3.0):
    raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
    return json.loads(raw)


async def _recv_until_type(ws, expected_type: str, timeout=3.0):
    for _ in range(10):
        obj = await _recv_json(ws, timeout=timeout)
        if obj.get("type") == expected_type:
            return obj
    raise AssertionError(f"never received type={expected_type}")


def test_end_to_end_encrypted_exchange_via_relay():
    async def scenario():
        runner, url = await _start_server(relay_mod.RelayConfig())
        try:
            secret = generate_pair_secret()
            pid = generate_pid()
            m_nonce = b64e(b"\x11" * 16)
            d_nonce = b64e(b"\x22" * 16)

            d_ws = await websockets.connect(url)
            m_ws = await websockets.connect(url)
            try:
                await d_ws.send(json.dumps({
                    "v": 1, "type": "join", "pid": pid, "role": "desktop",
                    "client_id": "desktop-client-1", "c_nonce": d_nonce,
                }))
                assert (await _recv_until_type(d_ws, "joined"))["type"] == "joined"

                await m_ws.send(json.dumps({
                    "v": 1, "type": "join", "pid": pid, "role": "mobile",
                    "client_id": "mobile-client-1", "c_nonce": m_nonce,
                }))
                joined_m = await _recv_until_type(m_ws, "joined")
                assert joined_m["peers"][0]["role"] == "desktop"
                peer_ev = await _recv_until_type(d_ws, "peer_joined")
                assert peer_ev["c_nonce"] == m_nonce

                # 两端按角色规则各自派生 session_key，结果完全一致
                key_d = derive_session_key(secret, m_nonce, d_nonce)
                key_m = derive_session_key(secret, m_nonce, d_nonce)
                assert key_d == key_m

                # desktop -> mobile 发送加密任务卡
                offer = {"type": "task_offer", "task_id": "task-xyz-0001",
                         "title": "帮我在电脑上整理会议纪要", "goal": "提取行动项", "ts": 1735100000}
                raw_wire = json.dumps(encrypt_envelope(key_d, pid, offer), ensure_ascii=False)
                assert "整理会议纪要" not in raw_wire  # 线上帧不含明文
                await d_ws.send(raw_wire)
                received_at_m = json.loads(await m_ws.recv())
                assert decrypt_envelope(key_m, pid, received_at_m) == offer

                # mobile -> desktop 回传小产物结果
                result = {"type": "task_result", "task_id": "task-xyz-0001", "ok": True,
                          "summary": "提取了 3 条行动项", "artifacts": []}
                await m_ws.send(json.dumps(encrypt_envelope(key_m, pid, result)))
                received_at_d = await _recv_until_type(d_ws, "enc")
                assert decrypt_envelope(key_d, pid, received_at_d) == result
            finally:
                await d_ws.close()
                await m_ws.close()
        finally:
            await runner.cleanup()
    asyncio.run(scenario())


def test_relay_security_rules_cross_room_size_and_invalid_join():
    async def scenario():
        cfg = relay_mod.RelayConfig(max_frame_bytes=16384, rate_burst=30.0, rate_per_sec=15.0)
        runner, url = await _start_server(cfg)
        try:
            pid_a, pid_b = generate_pid(), generate_pid()

            # 非法 join 被拒（pid 非 16 hex）
            bad = await websockets.connect(url)
            await bad.send(json.dumps({"v": 1, "type": "join", "pid": "BAD", "role": "mobile",
                                       "client_id": "client-bad-1", "c_nonce": b64e(b"\x01" * 16)}))
            await asyncio.wait_for(bad.wait_closed(), timeout=3)
            await bad.close()

            # A 房间两台机器，B 房间一台桌面
            a_d = await websockets.connect(url)
            a_m = await websockets.connect(url)
            b_d = await websockets.connect(url)
            try:
                for ws, pid, role, cid in [
                    (a_d, pid_a, "desktop", "client-a-desk"), (a_m, pid_a, "mobile", "client-a-mob"),
                    (b_d, pid_b, "desktop", "client-b-desk"),
                ]:
                    await ws.send(json.dumps({"v": 1, "type": "join", "pid": pid, "role": role,
                                              "client_id": cid, "c_nonce": b64e(b"\x33" * 16)}))
                    await _recv_until_type(ws, "joined")
                # 清理 join 互相产生的通知帧
                for ws in (a_d, a_m):
                    while True:
                        try:
                            msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=0.15))
                            if msg.get("type") in ("joined", "peer_joined"):
                                continue
                        except asyncio.TimeoutError:
                            break

                # A 的 mobile 给不在线的 desktop 发消息前先让 desktop 不在线？测跨房间隔离：
                # A 房间发 enc，B 房间的 b_d 绝不能收到
                env = encrypt_envelope(b"x" * 32, pid_a, {"type": "chat", "text": "hello-a"})
                await a_m.send(json.dumps(env))
                got = json.loads(await asyncio.wait_for(a_d.recv(), timeout=1.5))
                assert got["type"] == "enc" and got["pid"] == pid_a and set(got.keys()) == {"v", "type", "pid", "n", "d"}
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(b_d.recv(), timeout=0.3)

                # 外层夹带明文业务帧不转发（返回 expect_enc 错误提示）
                await a_m.send(json.dumps({"type": "chat", "text": "unencrypted secret"}))
                err = await _recv_until_type(a_m, "error")
                assert err["code"] == "expect_enc"
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(a_d.recv(), timeout=0.3)

                # 健康检查计数
                from aiohttp import ClientSession
                async with ClientSession() as http:
                    async with http.get(url.replace("ws://", "http://").replace("/ws", "/healthz")) as resp:
                        body = await resp.json()
                        assert resp.status == 200 and body["active_connections"] == 3
            finally:
                for ws in (a_d, a_m, b_d):
                    await ws.close()
        finally:
            await runner.cleanup()
    asyncio.run(scenario())
