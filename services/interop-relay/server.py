"""YoAi 互联公网中继服务（零信任、无状态转发密文，独立部署到 Fly.io 等任意容器平台）。

不 import 任何 yoai 业务代码，只依赖 aiohttp。只转发外层路由/连接管理字段和标准加密信封
（v/type/pid/n/d），绝不接触 pair_secret 或明文业务内容，也不落盘任何消息。
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

from aiohttp import WSMsgType, web

_log = logging.getLogger("interop-relay")

PID_RE = re.compile(r"^[0-9a-f]{16}$")
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
ROLES = ("desktop", "mobile")


@dataclass
class RelayConfig:
    max_connections: int = 500
    max_per_ip: int = 20
    max_frame_bytes: int = 65536
    rate_per_sec: float = 15.0
    rate_burst: float = 30.0
    join_timeout_s: float = 20.0
    heartbeat_s: float = 25.0

    @classmethod
    def from_env(cls) -> "RelayConfig":
        def num(name: str, default: float) -> float:
            raw = os.environ.get(name, "").strip()
            try:
                return float(raw) if raw else default
            except ValueError:
                return default

        return cls(
            max_connections=int(num("RELAY_MAX_CONNECTIONS", 500)),
            max_per_ip=int(num("RELAY_MAX_PER_IP", 20)),
            max_frame_bytes=int(num("RELAY_MAX_FRAME_BYTES", 65536)),
            rate_per_sec=num("RELAY_RATE_PER_SEC", 15.0),
            rate_burst=num("RELAY_RATE_BURST", 30.0),
        )


@dataclass
class ClientConn:
    ws: Any
    ip: str
    pid: str = ""
    role: str = ""
    client_id: str = ""
    c_nonce: str = ""
    joined: bool = False
    tokens: float = 30.0
    last_refill: float = field(default_factory=time.monotonic)

    def allow_one(self, rate: float, burst: float) -> bool:
        now = time.monotonic()
        self.tokens = min(burst, self.tokens + max(0.0, now - self.last_refill) * rate)
        self.last_refill = now
        if self.tokens < 1.0:
            return False
        self.tokens -= 1.0
        return True


class RelayState:
    def __init__(self, cfg: RelayConfig) -> None:
        self.cfg = cfg
        # rooms[pid][role] -> ClientConn（每个房间 desktop / mobile 各最多 1 个活跃连接）
        self.rooms: dict[str, dict[str, ClientConn]] = {}
        self.ip_counts: dict[str, int] = {}
        self.total_connections = 0
        self._lock = asyncio.Lock()

    def other_role(self, role: str) -> str:
        return "mobile" if role == "desktop" else "desktop"


def client_ip(request: web.Request) -> str:
    # Fly.io 边缘代理注入 Fly-Client-IP；通用反向代理看 X-Forwarded-For 首段
    fly_ip = (request.headers.get("Fly-Client-IP") or "").strip()
    if fly_ip:
        return fly_ip
    xff = (request.headers.get("X-Forwarded-For") or "").strip()
    if xff:
        return xff.split(",", 1)[0].strip()
    return request.remote or "unknown"


def _valid_nonce_b64(value: Any) -> bool:
    if not isinstance(value, str) or not (16 <= len(value) <= 32):
        return False
    try:
        raw = base64.urlsafe_b64decode(value + "=" * ((-len(value)) % 4))
        return len(raw) == 16
    except Exception:
        return False


async def _safe_close(ws: Any, code: int, message: str) -> None:
    try:
        if not ws.closed:
            await ws.close(code=code, message=message.encode("utf-8")[:120])
    except Exception:
        pass


async def _safe_send(ws: Any, obj: dict[str, Any]) -> bool:
    try:
        if ws.closed:
            return False
        await ws.send_str(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
        return True
    except Exception:
        return False


STATE_KEY = web.AppKey("state", RelayState)


async def _healthz(request: web.Request) -> web.Response:
    state: RelayState = request.app[STATE_KEY]
    active = sum(len(r) for r in state.rooms.values())
    return web.json_response({"ok": True, "active_connections": active})


async def _ws_handler(request: web.Request) -> web.WebSocketResponse:
    state: RelayState = request.app[STATE_KEY]
    cfg = state.cfg
    ip = client_ip(request)

    async with state._lock:
        if state.total_connections >= cfg.max_connections:
            raise web.HTTPServiceUnavailable(text="relay capacity reached")
        if state.ip_counts.get(ip, 0) >= cfg.max_per_ip:
            raise web.HTTPServiceUnavailable(text="too many connections from this IP")
        state.ip_counts[ip] = state.ip_counts.get(ip, 0) + 1
        state.total_connections += 1

    ws = web.WebSocketResponse(
        max_msg_size=cfg.max_frame_bytes,
        heartbeat=cfg.heartbeat_s,
    )
    await ws.prepare(request)
    conn = ClientConn(ws=ws, ip=ip, tokens=cfg.rate_burst, last_refill=time.monotonic())
    try:
        # 1) 等待 join（带超时）
        try:
            msg = await asyncio.wait_for(ws.receive(), timeout=cfg.join_timeout_s)
        except asyncio.TimeoutError:
            await _safe_close(ws, 4408, "join timeout")
            return ws
        if msg.type != WSMsgType.TEXT:
            await _safe_close(ws, 4400, "expected join text frame")
            return ws
        try:
            data = json.loads(msg.data)
        except json.JSONDecodeError:
            await _safe_close(ws, 4400, "invalid JSON")
            return ws
        if not isinstance(data, dict):
            await _safe_close(ws, 4400, "invalid join object")
            return ws
        pid = str(data.get("pid") or "")
        role = str(data.get("role") or "")
        client_id = str(data.get("client_id") or "")
        c_nonce = data.get("c_nonce")
        if (data.get("type") != "join" or data.get("v") != 1
                or not PID_RE.match(pid) or role not in ROLES
                or not CLIENT_ID_RE.match(client_id) or not _valid_nonce_b64(c_nonce)):
            await _safe_close(ws, 4401, "invalid join fields")
            return ws

        conn.pid, conn.role, conn.client_id, conn.c_nonce = pid, role, client_id, c_nonce
        conn.joined = True

        async with state._lock:
            room = state.rooms.setdefault(pid, {})
            old = room.get(role)
            room[role] = conn
            peers_snapshot = [
                {"role": r, "client_id": c.client_id, "c_nonce": c.c_nonce}
                for r, c in room.items() if c is not conn
            ]
        # 锁外做网络发送，避免阻塞全局锁
        if old is not None and old is not conn:
            await _safe_close(old.ws, 4000, "replaced by newer connection")
            other_conn = state.rooms.get(pid, {}).get(state.other_role(role))
            if other_conn is not None and other_conn.ws is not old.ws:
                await _safe_send(other_conn.ws, {"v": 1, "type": "peer_left", "role": role, "client_id": old.client_id})

        await _safe_send(ws, {"v": 1, "type": "joined", "client_id": client_id, "peers": peers_snapshot})

        other = state.rooms.get(pid, {}).get(state.other_role(role))
        if other is not None and other.ws is not ws:
            await _safe_send(other.ws, {
                "v": 1, "type": "peer_joined", "role": role,
                "client_id": client_id, "c_nonce": c_nonce,
            })

        # 2) 主循环：只转发标准加密信封
        async for msg in ws:
            if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                break
            if msg.type != WSMsgType.TEXT:
                continue
            if not conn.allow_one(cfg.rate_per_sec, cfg.rate_burst):
                await _safe_close(ws, 4029, "rate limited")
                break
            try:
                frame = json.loads(msg.data)
            except json.JSONDecodeError:
                continue
            if not isinstance(frame, dict) or frame.get("type") != "enc":
                # 业务帧一律走加密信封，其他明文帧不转发（防止用户数据裸奔过中继）
                await _safe_send(ws, {"v": 1, "type": "error", "code": "expect_enc"})
                continue
            if str(frame.get("pid") or "") != pid:
                await _safe_close(ws, 4401, "pid mismatch")
                break
            n_val, d_val = frame.get("n"), frame.get("d")
            if not isinstance(n_val, str) or not isinstance(d_val, str):
                await _safe_send(ws, {"v": 1, "type": "error", "code": "bad_envelope"})
                continue

            clean_envelope = {
                "v": 1, "type": "enc", "pid": pid, "n": n_val, "d": d_val,
            }
            target = state.rooms.get(pid, {}).get(state.other_role(role))
            if target is None or target.ws is ws:
                await _safe_send(ws, {"v": 1, "type": "peer_offline"})
            else:
                await _safe_send(target.ws, clean_envelope)
        return ws
    finally:
        if conn.joined and conn.pid and conn.role:
            peer_to_notify: ClientConn | None = None
            async with state._lock:
                room = state.rooms.get(conn.pid)
                if room is not None and room.get(conn.role) is conn:
                    del room[conn.role]
                    peer_to_notify = room.get(state.other_role(conn.role))
                    if not room:
                        state.rooms.pop(conn.pid, None)
            if peer_to_notify is not None:
                await _safe_send(peer_to_notify.ws, {
                    "v": 1, "type": "peer_left", "role": conn.role, "client_id": conn.client_id,
                })
        async with state._lock:
            state.ip_counts[ip] = max(0, state.ip_counts.get(ip, 1) - 1)
            if state.ip_counts.get(ip) == 0:
                state.ip_counts.pop(ip, None)
            state.total_connections = max(0, state.total_connections - 1)


def create_app(config: RelayConfig | None = None) -> web.Application:
    cfg = config or RelayConfig.from_env()
    app = web.Application(client_max_size=cfg.max_frame_bytes * 2)
    app[STATE_KEY] = RelayState(cfg)
    app.router.add_get("/healthz", _healthz)
    app.router.add_get("/ws", _ws_handler)
    return app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="YoAi interop zero-knowledge relay")
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    args = parser.parse_args()
    web.run_app(create_app(), host=args.host, port=args.port, access_log=None)


if __name__ == "__main__":
    main()
