"""桌面端/移动通用的加密会话客户端（第一期先接入桌面端，纯协议与会话层，不直接执行工具）。

安全约束：
- 收到 task_offer 一律先进入 pending_offers 待本机确认队列，自动回执 queued；
  只有上层显式调用 accept_offer(task_id) 才返回可执行任务并通知对端。
- 公网中继传输内联小产物限制在 INLINE_ARTIFACT_MAX_BYTES（默认 40KB），超限剥离 inline_b64
  并标注需局域网拉取，保护中继流量预算。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from yoai.interop.crypto import (
    FrameCryptoError,
    b64e,
    decrypt_envelope,
    derive_session_key,
    encrypt_envelope,
    generate_nonce_b64,
)

INLINE_ARTIFACT_MAX_BYTES = 40 * 1024
OFFLINE_QUEUE_MAX = 20


@dataclass
class InteropConfig:
    pid: str
    secret: str
    ws_url: str                     # 公网中继 wss://.../ws
    role: str                       # 本端角色：desktop 或 mobile（测试双向互通时可指定 mobile）
    device_id: str
    device_name: str
    peer_device_id: str = ""        # 已配对的预期对端 device_id；为空则首次 presence 绑定时记录
    peer_name: str = ""
    lan_url: str = ""
    auto_accept_offers: bool = False  # 桌面端默认 False：必须本机用户确认

    def to_qr_dict(self) -> dict[str, Any]:
        return {
            "v": 1, "pid": self.pid, "secret": self.secret,
            "device_id": self.device_id, "device_name": self.device_name,
            "ws": self.ws_url, "lan": self.lan_url,
        }


@dataclass
class _WireState:
    ws: Any = None
    my_nonce: str = ""
    peer_nonces: dict[str, str] = field(default_factory=dict)  # role -> c_nonce
    session_key: bytes | None = None
    crypto_failures: int = 0
    authenticated_peer: bool = False
    offline_outbox: list[tuple[dict[str, Any], float]] = field(default_factory=list)


class InteropClient:
    """基于 websockets 的异步端到端加密会话客户端（外部用 start()/stop() 驱动后台连接）。"""

    def __init__(self, config: InteropConfig, *,
                 on_event: Callable[[dict[str, Any]], Any] | None = None) -> None:
        self.config = config
        self.on_event = on_event
        self.state = "disconnected"
        self.peer_online = False
        self.inbox: deque[dict[str, Any]] = deque(maxlen=200)
        self.pending_offers: dict[str, dict[str, Any]] = {}
        self.accepted_tasks: dict[str, dict[str, Any]] = {}
        self._ws: _WireState = _WireState()
        self._task: asyncio.Task[Any] | None = None
        self._send_lock = asyncio.Lock()
        self._stopping = False
        self._last_inbound_ts = 0.0
        self._preauth_buffer: list[dict[str, Any]] = []
        self._last_state_sig: tuple[str, bool] | None = None

    # ---- 生命周期 -----------------------------------------------------

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        self._stopping = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        await self._close_ws()

    async def _close_ws(self) -> None:
        ws = self._ws.ws
        self._ws.ws = None
        self._ws.session_key = None
        self._ws.peer_nonces = {}
        self._ws.authenticated_peer = False
        self._preauth_buffer.clear()
        self.peer_online = False
        if self.state != "disconnected" or ws is not None:
            self.state = "disconnected"
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

    async def _emit_state(self) -> None:
        sig = (self.state, bool(self.peer_online))
        if sig == self._last_state_sig:
            return
        self._last_state_sig = sig
        if self.on_event:
            cb = self.on_event({"type": "_state", "state": self.state,
                                "peer_online": self.peer_online, "ts": time.time()})
            if isinstance(cb, Awaitable):
                await cb

    async def _run_loop(self) -> None:
        import websockets
        backoff = 1.0
        while not self._stopping:
            try:
                self.state = "connecting"
                async with websockets.connect(self.config.ws_url, max_size=65536) as ws:
                    self._ws.ws = ws
                    self._ws.my_nonce = generate_nonce_b64(16)
                    self._ws.crypto_failures = 0
                    async with self._send_lock:
                        await ws.send(json.dumps({
                            "v": 1, "type": "join", "pid": self.config.pid,
                            "role": self.config.role, "client_id": f"c-{secrets.token_hex(5)}",
                            "c_nonce": self._ws.my_nonce,
                        }))
                    backoff = 1.0
                    async for raw in ws:
                        if self._stopping:
                            break
                        await self._handle_wire(raw)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            finally:
                await self._close_ws()
            await self._emit_state()
            if not self._stopping:
                await asyncio.sleep(backoff)
                backoff = min(15.0, backoff * 2.0)

    # ---- 收发与状态机 ---------------------------------------------------

    def _derive_key_if_ready(self) -> None:
        other_role = "mobile" if self.config.role == "desktop" else "desktop"
        other_nonce = self._ws.peer_nonces.get(other_role)
        if not other_nonce or not self._ws.my_nonce:
            return
        if self.config.role == "mobile":
            m_nonce, d_nonce = self._ws.my_nonce, other_nonce
        else:
            m_nonce, d_nonce = other_nonce, self._ws.my_nonce
        self._ws.session_key = derive_session_key(self.config.secret, m_nonce, d_nonce)
        self._ws.authenticated_peer = False

    async def _handle_wire(self, raw: str | bytes) -> None:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        if len(raw) > 65536:
            return
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if kind in ("joined", "peer_joined"):
            if kind == "joined":
                self.state = "connected"
                for p in msg.get("peers") or []:
                    if isinstance(p, dict) and p.get("role") in ("desktop", "mobile") and p.get("c_nonce"):
                        self._ws.peer_nonces[p["role"]] = str(p["c_nonce"])
            else:
                role = str(msg.get("role") or "")
                if role in ("desktop", "mobile") and msg.get("c_nonce"):
                    self._ws.peer_nonces[role] = str(msg["c_nonce"])
                    if role != self.config.role:
                        self._ws.authenticated_peer = False
            self._derive_key_if_ready()
            if self._ws.session_key:
                # 发 presence 让对端核验 device_id，并补发离线期间排队的消息
                await self._send_inner({
                    "type": "presence", "device_id": self.config.device_id,
                    "device_name": self.config.device_name, "device_kind": self.config.role,
                    "state": "online", "ts": time.time(),
                })
                await self._flush_offline_outbox()
            await self._emit_state()
        elif kind == "peer_left":
            self.peer_online = False
            self._ws.session_key = None
            self._ws.peer_nonces.pop(str(msg.get("role") or ""), None)
            self._ws.authenticated_peer = False
            self._preauth_buffer.clear()
            self.state = "connected"
            await self._emit_state()
        elif kind == "peer_offline":
            self.peer_online = False
        elif kind == "enc":
            if self._ws.session_key is None:
                return
            self._last_inbound_ts = time.time()
            try:
                inner = decrypt_envelope(self._ws.session_key, self.config.pid, msg)
            except FrameCryptoError:
                self._ws.crypto_failures += 1
                if self._ws.crypto_failures >= 5 and self._ws.ws is not None:
                    await self._ws.ws.close()
                return
            await self._handle_inner(inner)

    async def _handle_inner(self, inner: dict[str, Any]) -> None:
        kind = inner["type"]
        if kind == "presence":
            dev = str(inner.get("device_id") or "")
            if not dev:
                return
            if self.config.peer_device_id and dev != self.config.peer_device_id:
                # 房间号对上了但 device_id 不是已配对设备 → 拒绝
                if self._ws.ws is not None:
                    await self._ws.ws.close()
                return
            self.config.peer_device_id = dev
            self.config.peer_name = str(inner.get("device_name") or self.config.peer_name)
            self.peer_online = True
            self._ws.authenticated_peer = True
            # 重放身份核验前暂存的少量业务帧（解决对端刚连入时业务帧先于 presence 到达的竞态）
            buffered, self._preauth_buffer = self._preauth_buffer, []
            for item in buffered:
                await self._handle_inner(item)
            # 刚收到 presence 说明对端刚上线或重连，补发离线缓存
            await self._flush_offline_outbox()
            await self._emit_state()
            return

        # 业务帧只在接受对端身份后处理（未收到 presence 前暂存，防时序竞态丢消息）
        if not self._ws.authenticated_peer:
            self._preauth_buffer.append(inner)
            while len(self._preauth_buffer) > 10:
                self._preauth_buffer.pop(0)
            return
        if kind == "task_offer":
            task_id = str(inner.get("task_id") or "")[:64]
            if not task_id:
                return
            cleaned = {
                "task_id": task_id,
                "title": str(inner.get("title") or "")[:200],
                "goal": str(inner.get("goal") or "")[:8000],
                "context": str(inner.get("context") or "")[:4000],
                "attachments": inner.get("attachments") if isinstance(inner.get("attachments"), list) else [],
                "ts": inner.get("ts") or time.time(),
            }
            if self.config.auto_accept_offers:
                self.accepted_tasks[task_id] = cleaned
                await self._safe_send_inner({"type": "task_response", "task_id": task_id, "action": "accept", "ts": time.time()})
                await self._safe_send_inner({"type": "task_progress", "task_id": task_id, "status": "running", "step": "已开始执行", "ts": time.time()})
            else:
                # 本机确认优先：默认只登记待确认，并明确告诉手机端正在等电脑主人确认
                self.pending_offers[task_id] = cleaned
                await self._safe_send_inner({
                    "type": "task_progress", "task_id": task_id,
                    "status": "waiting_approval", "step": "已送达电脑端，等待本机用户确认后执行",
                    "percent": 0, "ts": time.time(),
                })
        elif kind == "task_response":
            tid = str(inner.get("task_id") or "")
            if inner.get("action") == "reject":
                self.accepted_tasks.pop(tid, None)
        self.inbox.append(inner)
        if self.on_event:
            result = self.on_event(inner)
            if isinstance(result, Awaitable):
                await result

    async def _safe_send_inner(self, payload: dict[str, Any]) -> bool:
        if self._ws.ws is None or self._ws.session_key is None:
            self._queue_offline(payload)
            return False
        envelope = encrypt_envelope(self._ws.session_key, self.config.pid, payload)
        wire = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
        async with self._send_lock:
            try:
                await self._ws.ws.send(wire)
                return True
            except Exception:
                return False

    async def _send_inner(self, payload: dict[str, Any]) -> None:
        await self._safe_send_inner(payload)

    def _queue_offline(self, payload: dict[str, Any]) -> None:
        # 只缓存非心跳类业务消息，且避免重复堆积同一任务的状态进度（只保留最新一条进度）
        # 定时任务遥控指令/回执属于无状态一次性请求，离线补发反而会在数小时后误触发，直接排除。
        if payload.get("type") in ("presence", "file_chunk", "scheduler_cmd", "scheduler_reply"):
            return
        q = self._ws.offline_outbox
        if payload.get("type") in ("task_progress", "task_response"):
            tid = payload.get("task_id")
            q[:] = [(p, ts) for p, ts in q if not (p.get("type") == payload.get("type") and p.get("task_id") == tid)]
        elif payload.get("type") == "system_notify":
            # 同一标题的通知离线期间只保留最新一条，避免上线后连收一屏重复横幅
            title = payload.get("title")
            q[:] = [(p, ts) for p, ts in q if not (p.get("type") == "system_notify" and p.get("title") == title)]
        q.append((payload, time.time()))
        while len(q) > OFFLINE_QUEUE_MAX:
            q.pop(0)

    async def _flush_offline_outbox(self) -> None:
        if self._ws.ws is None or self._ws.session_key is None:
            return
        now = time.time()
        pending, self._ws.offline_outbox = self._ws.offline_outbox, []
        for payload, ts in pending:
            ttl = 1800.0 if payload.get("type") == "system_notify" else 120.0
            if now - ts <= ttl:  # 通知 30 分钟内上线可补收，其他状态消息 2 分钟
                await self._safe_send_inner(payload)

    # ---- 对外业务 API ---------------------------------------------------

    async def accept_offer(self, task_id: str) -> dict[str, Any] | None:
        """本机用户点击「接受执行」后调用：移出待确认队列并通知手机端。"""
        offer = self.pending_offers.pop(task_id, None)
        if offer is None:
            return None
        self.accepted_tasks[task_id] = offer
        await self._safe_send_inner({"type": "task_response", "task_id": task_id, "action": "accept", "ts": time.time()})
        await self._safe_send_inner({
            "type": "task_progress", "task_id": task_id, "status": "running",
            "step": "本机已确认，开始执行", "percent": 0, "ts": time.time(),
        })
        return offer

    async def reject_offer(self, task_id: str, reason: str = "本机用户未接受") -> bool:
        offer = self.pending_offers.pop(task_id, None)
        if offer is None:
            return False
        await self._safe_send_inner({
            "type": "task_response", "task_id": task_id, "action": "reject",
            "reason": str(reason or "")[:200], "ts": time.time(),
        })
        return True

    async def send_task_offer(self, title: str, goal: str, context: str = "",
                              task_id: str | None = None) -> str:
        tid = task_id or str(uuid.uuid4())
        payload = {
            "type": "task_offer", "task_id": tid,
            "title": str(title or "")[:200], "goal": str(goal or "")[:8000],
            "context": str(context or "")[:4000], "deadline_ts": None,
            "attachments": [], "ts": time.time(),
        }
        # 若当前对方不在线/密钥未就绪，发送会进入离线补发队列
        await self._safe_send_inner(payload)
        return tid

    async def report_progress(self, task_id: str, status: str, step: str, percent: int | None = None) -> None:
        if status not in ("queued", "running", "waiting_approval", "done", "failed", "cancelled"):
            status = "running"
        await self._safe_send_inner({
            "type": "task_progress", "task_id": str(task_id),
            "status": status, "step": str(step or "")[:300], "percent": percent, "ts": time.time(),
        })

    async def report_result(self, task_id: str, ok: bool, summary: str,
                            artifacts: list[dict[str, Any]] | None = None) -> None:
        """回传结果。artifacts 元素可含 data_bytes（bytes）或 inline_b64（str）。

        单个文件超过 INLINE_ARTIFACT_MAX_BYTES 时自动剥离内联字节并标记
        delivery="needs_lan"，只传元信息（文件名/大小/sha256），保护公网中继预算。
        """
        out_artifacts: list[dict[str, Any]] = []
        for art in (artifacts or [])[:20]:
            if not isinstance(art, dict):
                continue
            data = art.get("data_bytes")
            if isinstance(data, bytes):
                raw = data
                inline_b64 = b64e(data)
            else:
                inline_b64 = str(art.get("inline_b64") or "") or None
                import base64
                try:
                    raw = base64.urlsafe_b64decode((inline_b64 or "") + "=" * ((-len(inline_b64 or "")) % 4))
                except Exception:
                    raw = b""
            size = int(art.get("size") or len(raw))
            sha = str(art.get("sha256") or (hashlib.sha256(raw).hexdigest() if raw else ""))
            entry: dict[str, Any] = {
                "name": str(art.get("name") or "artifact")[:120],
                "mime": str(art.get("mime") or "application/octet-stream")[:80],
                "size": size, "sha256": sha, "inline_b64": inline_b64,
            }
            if size > INLINE_ARTIFACT_MAX_BYTES or (inline_b64 and len(inline_b64) > 60_000):
                entry["inline_b64"] = None
                entry["delivery"] = "needs_lan"
            out_artifacts.append(entry)
        await self._safe_send_inner({
            "type": "task_result", "task_id": str(task_id), "ok": bool(ok),
            "summary": str(summary or "")[:4000], "artifacts": out_artifacts, "ts": time.time(),
        })

    async def send_chat(self, text: str) -> bool:
        """向已配对对端发送一条端到端加密文本消息。"""
        body = str(text or "").strip()
        if not body:
            return False
        await self._safe_send_inner({
            "type": "chat", "text": body[:8000],
            "from_name": self.config.device_name, "ts": time.time(),
        })
        return True

    async def send_raw_now(self, payload: dict[str, Any]) -> bool:
        """仅在当前 WebSocket 已连接且已加密握手时立即发送内层帧；未连接直接返回 False，不进离线队列。

        供定时任务遥控（scheduler_cmd / scheduler_reply）等无状态一次性请求使用。
        """
        if self._ws.ws is None or self._ws.session_key is None:
            return False
        return await self._safe_send_inner(payload)

    async def send_system_notify(self, title: str, body: str, kind: str = "info",
                                 approval: dict[str, Any] | None = None) -> bool:
        """向手机端发送原生系统通知帧（端到端加密）。返回 True 表示已即时发出，False 表示已暂存离线补发。

        approval 可选：{"run_id":..., "task_id":..., "request_seq":int}，非空时手机横幅下方显示「允许/拒绝」按钮。
        """
        clean_title = str(title or "").strip()[:200] or "电脑通知"
        clean_body = str(body or "").strip()[:3500]
        if not clean_body:
            return False
        payload: dict[str, Any] = {
            "type": "system_notify", "title": clean_title, "body": clean_body,
            "kind": str(kind or "info")[:20], "ts": time.time(),
        }
        if isinstance(approval, dict) and type(approval.get("request_seq")) is int:
            payload["approval"] = {
                "run_id": str(approval.get("run_id") or "")[:80],
                "task_id": str(approval.get("task_id") or "")[:80],
                "request_seq": int(approval.get("request_seq")),
            }
        return await self._safe_send_inner(payload)
