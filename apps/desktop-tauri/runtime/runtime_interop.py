"""Desktop runtime 设备互联（手机 ↔ 电脑）IPC 与后台执行桥接。

安全边界：
- pair_secret 只保存在本机数据目录 state.json，常规状态推送绝不携带 secret；
  只有前端显式请求 interop.qr（用户主动点「显示配对码」）才下发配对串用于画二维码。
- 手机派来的任务一律先进入 pending_offers（InteropClient 内部强制），
  只有本机用户在前端点击「接受」（interop.task_accept）才启动智能体执行。
- 执行在独立的「手机互联」会话中后台运行（agent_for(session_id) + astream），
  绝不切换用户当前正在看的桌面会话窗口。
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

from protocol import PROTOCOL_VERSION
from runtime_helpers import _log, runtime_data_dir

DEFAULT_RELAY_WS_URL = "wss://yoai-interop-relay.fly.dev/ws"
INTEROP_SESSION_NAME = "📱 手机互联"
TASK_TIMEOUT_S = 600.0


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def _interop_dir() -> Path:
    d = runtime_data_dir() / "interop"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read_json(path: Path, default: Any) -> Any:
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def _write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


class RuntimeInteropMixin:
    # ---- 配置与持久化 -------------------------------------------------

    def _interop_state_path(self) -> Path:
        return _interop_dir() / "state.json"

    def _interop_chat_path(self) -> Path:
        return _interop_dir() / "chat_log.json"

    def _interop_config(self) -> dict[str, Any]:
        cache = getattr(self, "_interop_cfg", None)
        if isinstance(cache, dict):
            return cache
        data = _read_json(self._interop_state_path(), {})
        if not isinstance(data, dict):
            data = {}
        if not data.get("device_id"):
            import secrets
            data["device_id"] = f"desk-{secrets.token_hex(6)}"
            data["device_name"] = data.get("device_name") or "桌面电脑"
            data["ws_url"] = data.get("ws_url") or DEFAULT_RELAY_WS_URL
            self._interop_persist_config(data)
        data.setdefault("ws_url", DEFAULT_RELAY_WS_URL)
        data.setdefault("device_name", "桌面电脑")
        data.setdefault("pid", "")
        data.setdefault("secret", "")
        data.setdefault("peer_device_id", "")
        data.setdefault("peer_name", "")
        self._interop_cfg = data
        return data

    def _interop_persist_config(self, cfg: dict[str, Any]) -> None:
        clean = {k: cfg.get(k) for k in (
            "device_id", "device_name", "ws_url", "pid", "secret",
            "peer_device_id", "peer_name", "session_id",
        )}
        _write_json(self._interop_state_path(), clean)

    def _interop_sync_peer_binding(self, client: Any) -> None:
        """首次配对后把 InteropClient 学到的手机 device_id 持久化锁定，后续拒绝陌生设备。"""
        cfg = self._interop_config()
        peer_id = str(getattr(client.config, "peer_device_id", "") or "")
        peer_name = str(getattr(client.config, "peer_name", "") or "")
        changed = False
        if peer_id and cfg.get("peer_device_id") != peer_id:
            cfg["peer_device_id"] = peer_id
            changed = True
        if peer_name and cfg.get("peer_name") != peer_name:
            cfg["peer_name"] = peer_name
            changed = True
        if changed:
            self._interop_persist_config(cfg)

    def _interop_chat_log(self) -> list[dict[str, Any]]:
        log = getattr(self, "_interop_chat_cache", None)
        if isinstance(log, list):
            return log
        data = _read_json(self._interop_chat_path(), [])
        log = data if isinstance(data, list) else []
        self._interop_chat_cache = log[-200:]
        return self._interop_chat_cache

    def _interop_record_chat(self, sender: str, name: str, text: str, own: bool, ts: float | None = None) -> None:
        log = self._interop_chat_log()
        entry = {
            "id": uuid.uuid4().hex[:12],
            "sender": sender, "name": name, "text": text,
            "own": own, "at": _now_iso(),
            "ts": float(ts or time.time()),
        }
        log.append(entry)
        del log[:-200]
        try:
            _write_json(self._interop_chat_path(), log)
        except Exception as exc:  # noqa: BLE001
            _log(f"interop chat persist failed: {exc}")

    # ---- 客户端生命周期 -----------------------------------------------

    async def _interop_get_client(self, create: bool = True) -> Any:
        client = getattr(self, "_interop_client", None)
        cfg = self._interop_config()
        if client is not None:
            cur_cfg = client.config
            if (cur_cfg.pid != cfg["pid"] or cur_cfg.secret != cfg["secret"]
                    or cur_cfg.ws_url != cfg["ws_url"]
                    or cur_cfg.peer_device_id != cfg["peer_device_id"]):
                await self._interop_stop_client()
                client = None
            else:
                return client
        if not create or not cfg.get("pid") or not cfg.get("secret"):
            return None
        from yoai.interop.client import InteropClient, InteropConfig
        client = InteropClient(
            InteropConfig(
                pid=cfg["pid"], secret=cfg["secret"], ws_url=cfg["ws_url"],
                role="desktop", device_id=cfg["device_id"],
                device_name=cfg["device_name"],
                peer_device_id=cfg.get("peer_device_id") or "",
                peer_name=cfg.get("peer_name") or "",
                auto_accept_offers=False,
            ),
            on_event=self._interop_on_event,
        )
        self._interop_client = client
        await client.start()
        return client

    async def _interop_stop_client(self) -> None:
        client = getattr(self, "_interop_client", None)
        self._interop_client = None
        if client is not None:
            try:
                await client.stop()
            except Exception:  # noqa: BLE001
                pass

    async def _interop_shutdown(self) -> None:
        for run in list(getattr(self, "_interop_runs", {}).values()):
            if not run.done():
                run.cancel()
        await self._interop_stop_client()

    # ---- 推送给前端的状态快照 -------------------------------------------

    async def _interop_push_state(self) -> None:
        cfg = self._interop_config()
        client = getattr(self, "_interop_client", None)
        pending = []
        accepted = []
        sent = []
        state = "disconnected"
        peer_online = False
        peer_name = cfg.get("peer_name") or "手机"
        if client is not None:
            state = client.state
            peer_online = bool(client.peer_online)
            peer_name = client.config.peer_name or peer_name
            for tid, offer in list(client.pending_offers.items()):
                pending.append({
                    "task_id": tid, "title": offer.get("title", ""),
                    "goal": offer.get("goal", ""), "context": offer.get("context", ""),
                    "ts": offer.get("ts", 0),
                })
            task_status_map = getattr(self, "_interop_task_status", {})
            for tid, offer in list(client.accepted_tasks.items()):
                st = task_status_map.get(tid) or {}
                accepted.append({
                    "task_id": tid, "title": offer.get("title", ""),
                    "state": st.get("state") or "running",
                    "summary": st.get("summary") or "",
                    "ts": offer.get("ts", 0),
                })
        for tid, st in (getattr(self, "_interop_sent_tasks", {}) or {}).items():
            sent.append(dict(st, task_id=tid))
        pending.sort(key=lambda x: x.get("ts") or 0, reverse=True)
        accepted.sort(key=lambda x: x.get("ts") or 0, reverse=True)
        sent.sort(key=lambda x: x.get("ts") or 0, reverse=True)
        msg = {
            "v": PROTOCOL_VERSION, "type": "interop.state",
            "paired": bool(cfg.get("pid") and cfg.get("secret")),
            "connection_state": state,
            "peer_online": peer_online,
            "device_id": cfg["device_id"], "device_name": cfg["device_name"],
            "peer_device_id": (getattr(client.config, "peer_device_id", "") if client is not None else "") or cfg.get("peer_device_id") or "",
            "peer_name": peer_name,
            "ws_url": cfg.get("ws_url") or DEFAULT_RELAY_WS_URL,
            "pending_offers": pending[:20],
            "accepted_tasks": accepted[:20],
            "sent_tasks": sent[:20],
            "chat": list(self._interop_chat_log())[-80:],
        }
        await self.send(msg)

    # ---- InteropClient 事件回调 ----------------------------------------

    async def _interop_on_event(self, inner: dict[str, Any]) -> None:
        client = getattr(self, "_interop_client", None)
        if client is not None:
            self._interop_sync_peer_binding(client)
        kind = inner.get("type")
        if kind == "_state":
            await self._interop_push_state()
            return
        if kind == "task_offer":
            await self._interop_push_state()
        elif kind == "chat":
            self._interop_record_chat(
                "mobile", str(inner.get("from_name") or "手机"),
                str(inner.get("text") or ""), False, inner.get("ts"))
            await self._interop_push_state()
        elif kind in ("task_progress", "task_response", "task_result"):
            tid = str(inner.get("task_id") or "")
            sent = getattr(self, "_interop_sent_tasks", None)
            if isinstance(sent, dict) and tid in sent:
                item = sent[tid]
                if kind == "task_progress":
                    item["state"] = str(inner.get("status") or item.get("state") or "running")
                    item["summary"] = str(inner.get("step") or "")
                elif kind == "task_response":
                    act = str(inner.get("action") or "")
                    if act == "reject":
                        item["state"] = "rejected"
                        item["summary"] = str(inner.get("reason") or "手机端未接受")
                    elif act == "accept" and item.get("state") in ("queued", "waiting_approval"):
                        item["state"] = "running"
                elif kind == "task_result":
                    item["state"] = "done" if inner.get("ok") else "failed"
                    item["summary"] = str(inner.get("summary") or "")
                item["ts"] = float(inner.get("ts") or time.time())
            await self._interop_push_state()

    # ---- 手机任务的本地执行（必须经本机用户 accept_offer 后才进入）----

    def _interop_ensure_session(self) -> str:
        cfg = self._interop_config()
        sessions = getattr(self, "sessions", None)
        if sessions is None:
            raise RuntimeError("桌面会话系统尚未就绪")
        sid = str(cfg.get("session_id") or "")
        if sid and sessions.get(sid) is not None:
            return sid
        for sess in sessions.list_sessions():
            if getattr(sess, "name", "") == INTEROP_SESSION_NAME:
                cfg["session_id"] = sess.id
                self._interop_persist_config(cfg)
                return sess.id
        current = getattr(sessions, "current", None)
        previous = getattr(current, "id", None)
        sid = sessions.create(INTEROP_SESSION_NAME).id
        if previous:
            sessions.switch(previous)
        cfg["session_id"] = sid
        self._interop_persist_config(cfg)
        return sid

    async def _interop_run_task(self, task_id: str, offer: dict[str, Any]) -> None:
        from yoai.business.host import _event_name
        client = getattr(self, "_interop_client", None)
        status_map = getattr(self, "_interop_task_status", None)
        if status_map is None:
            status_map = self._interop_task_status = {}
        title = str(offer.get("title") or "来自手机的任务")
        goal = str(offer.get("goal") or "")
        context = str(offer.get("context") or "")
        prompt = (
            f"【来自手机端主人的远程任务（已在电脑端经本人点击确认接受）】\n"
            f"标题：{title}\n目标：{goal}"
            + (f"\n补充背景：{context}" if context else "")
            + "\n请直接执行并在最后给出清晰的结果总结，你的最终回复会原样回传到手机端。"
        )
        try:
            sid = self._interop_ensure_session()
            agent = self.sessions.agent_for(sid)
            status_map[task_id] = {"state": "running", "summary": "正在执行", "title": title}
            await self._interop_push_state()
            final_text, stream, done_status = "", "", ""
            errors: list[str] = []

            async def _consume() -> None:
                nonlocal final_text, stream, done_status
                async for ev in agent.astream(prompt):
                    name = _event_name(ev)
                    data = dict(getattr(ev, "data", {}) or {})
                    if name == "delta":
                        stream += str(data.get("text", ""))
                    elif name == "tool_call":
                        tool = str(data.get("tool") or data.get("name") or "")
                        if tool and client is not None:
                            try:
                                await asyncio.wait_for(
                                    client.report_progress(task_id, "running", f"正在调用工具：{tool}"),
                                    timeout=10)
                            except Exception:
                                pass
                    elif name == "error":
                        errors.append(str(data.get("message") or data.get("error") or "")[:300])
                    elif name == "done":
                        final_text = str(data.get("final_text", "") or "")
                        done_status = str(data.get("status", "ok") or "ok")

            await asyncio.wait_for(_consume(), timeout=TASK_TIMEOUT_S)
            summary = (final_text or stream or "").strip()
            ok = done_status not in ("failed", "error", "cancelled") and not (
                errors and not summary)
            if not summary:
                summary = ("；".join(errors) if errors else "任务已结束（未产生文本回复）")
            summary = summary[:4000]
            status_map[task_id] = {"state": "done" if ok else "failed", "summary": summary, "title": title}
            if client is not None:
                await client.report_result(task_id, ok, summary)
                await client.report_progress(task_id, "done" if ok else "failed", "已回传结果", 100)
            self._interop_record_chat("task", f"任务「{title}」", summary, True)
        except asyncio.TimeoutError:
            summary = f"执行超过 {int(TASK_TIMEOUT_S)} 秒未完成，请到电脑端「{INTEROP_SESSION_NAME}」会话查看。"
            status_map[task_id] = {"state": "failed", "summary": summary, "title": title}
            if client is not None:
                await client.report_result(task_id, False, summary)
        except asyncio.CancelledError:
            status_map[task_id] = {"state": "cancelled", "summary": "已取消", "title": title}
            if client is not None:
                try:
                    await client.report_progress(task_id, "cancelled", "电脑端已取消该任务")
                except Exception:
                    pass
            raise
        except Exception as exc:  # noqa: BLE001
            summary = f"{type(exc).__name__}: {exc}"
            status_map[task_id] = {"state": "failed", "summary": summary, "title": title}
            if client is not None:
                try:
                    await client.report_result(task_id, False, summary)
                except Exception:
                    pass
        finally:
            try:
                await self._interop_push_state()
            except Exception:
                pass

    # ---- IPC 命令入口 ---------------------------------------------------

    async def _handle_interop(self, typ: str, cmd: dict[str, Any]) -> bool:
        cfg = self._interop_config()
        ok, message, extra = True, "", None
        try:
            if typ == "interop.state":
                # 已有配对关系时，首次查询自动拉起后台连接
                if cfg.get("pid") and cfg.get("secret"):
                    await self._interop_get_client(create=True)
                await self._interop_push_state()
                return True
            elif typ == "interop.qr":
                from yoai.interop.crypto import generate_pair_secret, generate_pid
                ws_url = str(cmd.get("ws_url") or cfg.get("ws_url") or DEFAULT_RELAY_WS_URL).strip()
                if ws_url.startswith("http://"):
                    ws_url = "ws://" + ws_url[len("http://"):]
                elif ws_url.startswith("https://"):
                    ws_url = "wss://" + ws_url[len("https://"):]
                if not ws_url.startswith(("ws://", "wss://")):
                    raise ValueError("中继地址必须是 ws:// 或 wss:// 开头")
                regen = bool(cmd.get("regenerate", False))
                if regen or not cfg.get("pid") or not cfg.get("secret"):
                    await self._interop_stop_client()
                    cfg["pid"] = generate_pid()
                    cfg["secret"] = generate_pair_secret()
                    # 重新生成配对码视为重新配对，解绑旧手机 ID
                    cfg["peer_device_id"] = ""
                    cfg["peer_name"] = ""
                cfg["ws_url"] = ws_url
                self._interop_persist_config(cfg)
                qr_payload = json.dumps({
                    "t": "yoai-interop-pair", "v": 1,
                    "pid": cfg["pid"], "secret": cfg["secret"], "ws": cfg["ws_url"],
                    "dd": cfg["device_id"], "dn": cfg["device_name"],
                }, ensure_ascii=False, separators=(",", ":"))
                await self._interop_get_client(create=True)
                extra = {"qr_payload": qr_payload}
            elif typ == "interop.relay_config":
                ws_url = str(cmd.get("ws_url") or "").strip()
                if not ws_url:
                    raise ValueError("缺少中继地址")
                cfg["ws_url"] = ws_url
                self._interop_persist_config(cfg)
                await self._interop_get_client(create=True)
            elif typ == "interop.unpair":
                await self._interop_stop_client()
                cfg["pid"] = ""
                cfg["secret"] = ""
                cfg["peer_device_id"] = ""
                cfg["peer_name"] = ""
                self._interop_persist_config(cfg)
            elif typ == "interop.task_accept":
                tid = str(cmd.get("task_id") or "")
                client = await self._interop_get_client(create=True)
                if client is None or not tid:
                    raise ValueError("任务不存在或互联未连接")
                offer = await client.accept_offer(tid)
                if offer is None:
                    raise ValueError("该待确认任务已不存在（可能已处理过）")
                runs = getattr(self, "_interop_runs", None)
                if runs is None:
                    runs = self._interop_runs = {}
                runs[tid] = asyncio.create_task(self._interop_run_task(tid, offer))
                message = "已接受，电脑开始后台执行"
            elif typ == "interop.task_reject":
                tid = str(cmd.get("task_id") or "")
                reason = str(cmd.get("reason") or "电脑主人暂未接受")[:200]
                client = await self._interop_get_client(create=True)
                if client is None or not await client.reject_offer(tid, reason):
                    raise ValueError("该待确认任务已不存在")
            elif typ == "interop.task_send":
                title = str(cmd.get("title") or "").strip() or "手机任务"
                goal = str(cmd.get("goal") or cmd.get("text") or "").strip()
                if not goal:
                    raise ValueError("请填写要派给手机的任务内容")
                client = await self._interop_get_client(create=True)
                if client is None:
                    raise ValueError("请先完成配对并连接后再派任务")
                tid = await client.send_task_offer(title, goal)
                sent = getattr(self, "_interop_sent_tasks", None)
                if sent is None:
                    sent = self._interop_sent_tasks = {}
                sent[tid] = {"title": title, "state": "queued",
                             "summary": "已发送给手机（若手机不在线将暂存补发）",
                             "ts": time.time()}
                message = "任务已发往手机"
            elif typ == "interop.chat_send":
                text = str(cmd.get("text") or "").strip()
                if not text:
                    raise ValueError("消息不能为空")
                client = await self._interop_get_client(create=True)
                if client is None:
                    raise ValueError("请先完成配对")
                await client.send_chat(text)
                self._interop_record_chat("desktop", cfg.get("device_name") or "桌面电脑", text, True)
            elif typ == "interop.task_cancel":
                tid = str(cmd.get("task_id") or "")
                runs = getattr(self, "_interop_runs", {})
                run = runs.pop(tid, None)
                if run is not None and not run.done():
                    run.cancel()
                    message = "已请求取消任务"
                else:
                    raise ValueError("该任务当前未在运行")
            else:
                raise ValueError(f"未知互联指令：{typ}")
        except Exception as exc:  # noqa: BLE001
            ok, message = False, f"{type(exc).__name__}: {exc}"

        payload: dict[str, Any] = {
            "v": PROTOCOL_VERSION, "type": "interop.ack",
            "command": typ, "ok": ok, "message": message,
        }
        if extra:
            payload.update(extra)
        await self.send(payload)
        await self._interop_push_state()
        return True
