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
import base64
import hashlib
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
        ) if k in cfg}
        if "mobile_push" in cfg or True:
            clean["mobile_push"] = bool(cfg.get("mobile_push", True))
        clean["auto_accept_mobile"] = bool(cfg.get("auto_accept_mobile", False))
        # 清理值为 None 的可选键，保留原有非空字段
        clean = {k: v for k, v in clean.items() if v is not None}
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
            "mobile_push": bool(cfg.get("mobile_push", True)),
            "auto_accept_mobile": bool(cfg.get("auto_accept_mobile", False)),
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

    # ---- 手机系统通知推送桥（桌面任务 / 守望定时 / 业务任务 → 手机 App 横幅） ----

    async def _interop_auto_connect(self) -> None:
        """桌面启动后若已配对手机，自动拉起加密长连接（无需先打开互联面板）。"""
        try:
            cfg = self._interop_config()
            if cfg.get("pid") and cfg.get("secret"):
                await self._interop_get_client(create=True)
                await self._interop_push_state()
        except Exception as exc:  # noqa: BLE001
            _log(f"interop auto connect failed: {exc}")

    async def _interop_send_mobile_notify(self, title: str, body: str, kind: str = "info",
                                          force: bool = False,
                                          approval: dict[str, Any] | None = None) -> bool:
        cfg = self._interop_config()
        if not force and not bool(cfg.get("mobile_push", True)):
            return False
        if not (cfg.get("pid") and cfg.get("secret")):
            return False
        try:
            client = await self._interop_get_client(create=True)
            if client is None:
                return False
            return await client.send_system_notify(title, body, kind, approval=approval)
        except Exception as exc:  # noqa: BLE001
            _log(f"interop mobile notify failed: {exc}")
            return False

    def _interop_is_background_session(self, session_id: str) -> bool:
        """定时/业务/互联任务已有各自的汇总推送桥，桌面事件旁路不重复推。"""
        sid = str(session_id or "")
        if not sid:
            return False
        for attr in ("scheduler", "business"):
            host = getattr(self, attr, None)
            if host is not None and getattr(host, "session_id", None) == sid:
                return True
        interop_sid = str(self._interop_config().get("session_id") or "")
        if interop_sid and interop_sid == sid:
            return True
        cached = getattr(self, "_interop_known_session_ids", None)
        if isinstance(cached, (set, list, tuple)) and sid in cached:
            return True
        return False

    def note_mobile_run_input(self, run_id: str, text: str) -> None:
        if not run_id:
            return
        store = getattr(self, "_mob_run_inputs", None)
        if store is None:
            store = self._mob_run_inputs = {}
        store[str(run_id)] = {"text": str(text or "").strip()[:120], "ts": time.monotonic()}
        while len(store) > 200:
            store.pop(next(iter(store)), None)

    def observe_mobile_runtime_message(self, msg: dict[str, Any]) -> None:
        """runtime.send 同步旁路：桌面主会话完成/失败/审批时异步推送到手机系统通知。"""
        if not isinstance(msg, dict):
            return
        cfg = self._interop_config()
        if not bool(cfg.get("mobile_push", True)):
            return
        if not (cfg.get("pid") and cfg.get("secret")):
            return
        typ = str(msg.get("type") or "")
        run_id = str(msg.get("run_id") or "")
        sid = str(msg.get("session_id") or "")
        if self._interop_is_background_session(sid):
            return

        loop = None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        if typ == "final" and run_id:
            finals = getattr(self, "_mob_run_finals", None)
            if finals is None:
                finals = self._mob_run_finals = {}
            finals[run_id] = str(msg.get("text") or "")[:900]
            while len(finals) > 100:
                finals.pop(next(iter(finals)), None)
            return

        title, body, kind, approval_info = "", "", "", None
        if typ == "status" and run_id:
            state = str(msg.get("state") or "")
            if state not in ("done", "failed"):
                return
            pushed = getattr(self, "_mob_pushed_runs", None)
            if pushed is None:
                pushed = self._mob_pushed_runs = set()
            dedup_key = f"{run_id}:{state}"
            if dedup_key in pushed:
                return
            pushed.add(dedup_key)
            if len(pushed) > 500:
                pushed.clear()
            raw_preview = (getattr(self, "_mob_run_inputs", {}) or {}).pop(run_id, None)
            preview = str(raw_preview.get("text") or "") if isinstance(raw_preview, dict) else str(raw_preview or "")
            elapsed = (time.monotonic() - float(raw_preview.get("ts") or 0)) if isinstance(raw_preview, dict) and raw_preview.get("ts") else 1e9
            final_text = (getattr(self, "_mob_run_finals", {}) or {}).pop(run_id, "")
            if state == "done":
                min_done = float(cfg.get("mobile_min_done_seconds") or 20)
                if elapsed < min_done or (not preview and not final_text):
                    return
                title = "✅ 电脑任务完成"
                body = (f"任务：{preview}\n\n" if preview else "") + (final_text[:600] or "已完成，打开电脑查看详情。")
                kind = "done"
            else:
                detail = str(msg.get("detail") or "").strip()[:400]
                title = "❌ 电脑任务失败"
                body = (f"任务：{preview}\n" if preview else "") + (detail or "执行未成功完成。")
                kind = "failed"
        elif typ == "approval.request":
            seq = msg.get("seq")
            req_seq = int(seq) if type(seq) is int else 0
            tid_str = str(msg.get("task_id") or "")
            apv_id = f"{run_id}:{req_seq}"
            seen = getattr(self, "_mob_seen_approvals", None)
            if seen is None:
                seen = self._mob_seen_approvals = set()
            if apv_id in seen:
                return
            seen.add(apv_id)
            if len(seen) > 300:
                seen.clear()
            tool = str(msg.get("tool") or "")
            question = str(msg.get("question") or "")[:300]
            detail_raw = msg.get("detail")
            detail = (detail_raw if isinstance(detail_raw, str) else json.dumps(detail_raw, ensure_ascii=False)[:400]) if detail_raw else ""
            title = "⚠️ 电脑需要审批"
            body = (f"工具：{tool}\n" if tool else "") + (question or "有一项操作等待你确认。")
            if detail:
                body += f"\n参数摘要：{detail[:260]}"
            body += "\n可直接点下方「允许」或「拒绝」按钮远程处理。"
            kind = "approval"
            approval_info = {"run_id": run_id, "task_id": tid_str, "request_seq": req_seq}

        if title and body:
            task = loop.create_task(self._interop_send_mobile_notify(title, body, kind, approval=approval_info))
            tasks = getattr(self, "_mob_notify_tasks", None)
            if tasks is None:
                tasks = self._mob_notify_tasks = set()
            tasks.add(task)
            task.add_done_callback(tasks.discard)

    # ---- InteropClient 事件回调 ----------------------------------------

    async def _interop_on_event(self, inner: dict[str, Any]) -> None:
        client = getattr(self, "_interop_client", None)
        if client is not None:
            self._interop_sync_peer_binding(client)
        kind = inner.get("type")
        if kind == "_state":
            await self._interop_push_state()
            return
        if kind == "file_chunk":
            self._handle_mobile_file_chunk(inner)
            return
        if kind == "approval_decision":
            self._handle_mobile_approval_decision(inner)
            await self._interop_push_state()
            return
        if kind == "scheduler_cmd":
            await self._handle_mobile_scheduler_cmd(inner)
            return
        if kind == "task_offer":
            await self._interop_push_state()
            cfg = self._interop_config()
            tid = str(inner.get("task_id") or "")
            if tid and bool(cfg.get("auto_accept_mobile", False)):
                asyncio.create_task(self._interop_auto_accept_and_run(tid))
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

    # ---- 手机遥控定时任务（无状态一次性指令，绝不离线补发）----

    @staticmethod
    def _remote_scheduler_jobs(sched: Any) -> list[dict[str, Any]]:
        engine = getattr(sched, "engine", None)
        if engine is None:
            return []
        out: list[dict[str, Any]] = []
        try:
            raw_items = engine.state()
        except Exception:  # noqa: BLE001
            raw_items = []
        for item in list(raw_items or [])[:50]:
            st = item.get("state") if isinstance(item.get("state"), dict) else {}
            pl = st.get("probe_last") if isinstance(st.get("probe_last"), dict) else {}
            summary = str(pl.get("summary") or st.get("last_summary") or item.get("disabled_reason") or "")[:120]
            out.append({
                "id": str(item.get("id") or "")[:64],
                "name": str(item.get("name") or "")[:80],
                "enabled": bool(item.get("enabled", True)),
                "schedule_text": str(item.get("schedule_text") or "")[:80],
                "next_fire_at": str(item.get("next_fire_at") or "")[:32],
                "running": bool(item.get("running") or item.get("waiting")),
                "summary": summary,
            })
        return out

    async def _handle_mobile_scheduler_cmd(self, inner: dict[str, Any]) -> None:
        req_id = str(inner.get("req_id") or "")[:64]
        action = str(inner.get("action") or "list").strip()
        job_id = str(inner.get("job_id") or "")[:64]
        ok, message = True, ""
        sched = getattr(self, "scheduler", None)
        engine = getattr(sched, "engine", None) if sched is not None else None
        if engine is None:
            ok, message = False, "电脑定时调度器尚未开启或未就绪，请在电脑「定时任务」页确认已开启。"
            jobs: list[dict[str, Any]] = []
        else:
            jobs = self._remote_scheduler_jobs(sched)
            try:
                if action == "list":
                    message = f"共 {len(jobs)} 个定时任务"
                elif action == "run_now":
                    target = next((j for j in jobs if j["id"] == job_id), None)
                    if target is None:
                        ok, message = False, "找不到这个定时任务（可能已被删除）"
                    elif not target["enabled"]:
                        ok, message = False, f"任务「{target['name']}」当前处于暂停状态，请先开启再运行"
                    else:
                        run_id = await engine.run_now(job_id)
                        message = f"已开始运行：{target['name']}" if run_id else f"已加入待运行队列：{target['name']}（当前有任务在执行，空闲后马上运行）"
                elif action == "toggle":
                    target = next((j for j in jobs if j["id"] == job_id), None)
                    if target is None:
                        ok, message = False, "找不到这个定时任务（可能已被删除）"
                    else:
                        enabled = bool(inner.get("enabled", True))
                        job = engine.set_enabled(job_id, enabled)
                        message = f"{'已开启' if enabled else '已暂停'}：{job.name}"
                else:
                    ok, message = False, f"不支持的操作：{action[:20]}"
            except Exception as exc:  # noqa: BLE001
                ok = False
                message = f"操作失败：{str(exc)[:160]}"
            jobs = self._remote_scheduler_jobs(sched)

        client = getattr(self, "_interop_client", None)
        if client is not None:
            send_fn = getattr(client, "send_raw_now", None)
            if callable(send_fn):
                await send_fn({
                    "type": "scheduler_reply", "req_id": req_id, "ok": ok, "action": action,
                    "message": message, "jobs": jobs, "ts": time.time(),
                })
        try:
            await self._interop_push_state()
        except Exception:  # noqa: BLE001
            pass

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
        img_map = getattr(self, "_mob_received_images", {})
        local_images = list(dict.fromkeys(
            [str(p) for p in (offer.get("local_images") or []) if p]
            + [str(p) for p in (img_map.pop(task_id, None) or []) if p]
        ))
        img_block = ""
        if local_images:
            parts = []
            for p in local_images:
                parts.append(f"[图片附件：{Path(p).name}]\n本地路径：{p}")
            img_block = (
                "\n\n" + "\n\n".join(parts)
                + "\n\n【看图要求】以上图片是手机主人刚发来的真实截图/照片，已保存在电脑本地。请先调用 "
                  "preview_file(path=本地路径, question=\"请看清图中所有文字、报错信息和界面细节\") 逐张查看图片实际画面，"
                  "再结合用户目标干活。最终回复里先说明你从图片里实际看到了什么，再给出处理结论（若涉及改代码/修 bug，在本机对应项目里完成修复并说明改了什么）。"
            )
        prompt = (
            f"【来自手机端主人的远程任务（已获主人授权执行）】\n"
            f"标题：{title}\n目标：{goal}"
            + (f"\n补充背景：{context}" if context else "")
            + img_block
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

    # ---- 手机远程审批 / 图片分片接收 / 自动接受派单 -----------------------

    def _resolve_mobile_approval(self, task_id: str, run_id: str, request_seq: int, allow: bool) -> bool:
        """按与 runtime_handle_core approval.reply 完全一致的规则 resolve 待审批 future。"""
        pend = getattr(self, "pending_approvals", None)
        if not isinstance(pend, dict):
            return False
        for key, fut in list(pend.items()):
            if fut.done() or not str(key).startswith("approval/request:"):
                continue
            try:
                expected_task, expected_run, expected_seq = json.loads(str(key).split(":", 1)[1])
            except Exception:
                continue
            if (task_id, run_id) != (expected_task, expected_run):
                continue
            if request_seq != expected_seq:
                continue
            fut.set_result(bool(allow))
            return True
        return False

    def _handle_mobile_approval_decision(self, inner: dict[str, Any]) -> None:
        approved = inner.get("approved")
        req_seq = inner.get("request_seq")
        if type(approved) is not bool or type(req_seq) is not int:
            return
        task_id = str(inner.get("task_id") or "")
        run_id = str(inner.get("run_id") or "")
        dedup = f"{task_id}:{run_id}:{req_seq}"
        seen = getattr(self, "_mob_processed_apv", None)
        if seen is None:
            seen = self._mob_processed_apv = {}
        if dedup in seen:
            return
        seen[dedup] = time.time()
        ok = self._resolve_mobile_approval(task_id, run_id, req_seq, approved)
        label = "批准（允许）" if approved else "拒绝"
        note = f"手机远程{label}审批 (run={run_id[:8]} seq={req_seq})：" + ("已生效" if ok else "该审批已处理或超时")
        self._interop_record_chat("mobile", "手机远程审批", note, False)

    def _handle_mobile_file_chunk(self, inner: dict[str, Any]) -> None:
        """重组手机发来的图片分片并落盘（WebSocket 有序，task_offer 到达前已完成）。"""
        import re as _re
        tid = str(inner.get("task_id") or "")[:64]
        name_raw = str(inner.get("name") or "image.jpg")
        safe_name = _re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fff()（）\[\]]+", "_", Path(name_raw.replace("\\", "/")).name)[:120]
        if not safe_name or safe_name in (".", ".."):
            safe_name = f"image_{int(time.time())}.jpg"
        safe_tid = _re.sub(r"[^0-9A-Za-z_-]+", "_", tid or "unknown")[:64]
        idx, total = inner.get("idx"), inner.get("total")
        b64 = inner.get("data_b64")
        if type(idx) is not int or type(total) is not int or not isinstance(b64, str):
            return
        if total <= 0 or total > 80 or idx < 0 or idx >= total or len(b64) > 48_000:
            return
        bufs = getattr(self, "_mob_img_bufs", None)
        if bufs is None:
            bufs = self._mob_img_bufs = {}
        now = time.time()
        for k in [k for k, v in list(bufs.items()) if now - float(v.get("ts") or 0) > 180]:
            bufs.pop(k, None)
        if len(bufs) > 24:
            return
        key = f"{safe_tid}:{safe_name}"
        entry = bufs.get(key)
        if entry is None:
            entry = {"total": total, "mime": str(inner.get("mime") or "image/jpeg")[:60],
                     "sha256": str(inner.get("sha256") or "")[:64], "chunks": {}, "ts": now}
            bufs[key] = entry
        entry["chunks"][idx] = b64
        if len(entry["chunks"]) < total:
            return
        try:
            raw = b"".join(base64.b64decode(entry["chunks"][i], validate=True) for i in range(total))
        except Exception:
            bufs.pop(key, None)
            return
        bufs.pop(key, None)
        if len(raw) > 2_500_000 or not raw:
            return
        expected_sha = str(inner.get("sha256") or entry.get("sha256") or "")
        if expected_sha and hashlib.sha256(raw).hexdigest() != expected_sha:
            _log(f"interop image sha256 mismatch: {safe_name}")
            return
        inbox_dir = _interop_dir() / "inbox" / safe_tid
        inbox_dir.mkdir(parents=True, exist_ok=True)
        try:
            for d in (_interop_dir() / "inbox").iterdir():
                if d.is_dir() and now - d.stat().st_mtime > 48 * 3600:
                    import shutil
                    shutil.rmtree(d, ignore_errors=True)
        except Exception:
            pass
        dest = inbox_dir / safe_name
        n = 1
        while dest.exists():
            dest = inbox_dir / f"{dest.stem}_{n}{dest.suffix}"
            n += 1
        dest.write_bytes(raw)
        store = getattr(self, "_mob_received_images", None)
        if store is None:
            store = self._mob_received_images = {}
        lst = store.setdefault(tid, [])
        lst.append(str(dest.resolve()))
        client = getattr(self, "_interop_client", None)
        if client is not None and tid in client.pending_offers:
            offer = client.pending_offers[tid]
            offer.setdefault("local_images", []).append(str(dest.resolve()))

    async def _interop_accept_and_run(self, task_id: str) -> tuple[bool, str]:
        tid = str(task_id or "")
        client = await self._interop_get_client(create=True)
        if client is None or not tid:
            return False, "任务不存在或互联未连接"
        offer = await client.accept_offer(tid)
        if offer is None:
            return False, "该待确认任务已不存在（可能已处理过）"
        imgs = (getattr(self, "_mob_received_images", {}) or {}).get(tid)
        if imgs:
            offer["local_images"] = list(imgs)
        runs = getattr(self, "_interop_runs", None)
        if runs is None:
            runs = self._interop_runs = {}
        runs[tid] = asyncio.create_task(self._interop_run_task(tid, offer))
        return True, "已接受，电脑开始后台执行"

    async def _interop_auto_accept_and_run(self, task_id: str) -> None:
        try:
            ok, msg = await self._interop_accept_and_run(task_id)
            if ok:
                self._interop_record_chat("task", "自动接受", "已按你的设置自动接受并开始执行手机任务", True)
                await self._interop_push_state()
        except Exception as exc:  # noqa: BLE001
            _log(f"interop auto accept failed: {exc}")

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
                ok_acc, msg_acc = await self._interop_accept_and_run(tid)
                if not ok_acc:
                    raise ValueError(msg_acc)
                message = "已接受，电脑开始后台执行"
            elif typ == "interop.auto_accept_config":
                cfg["auto_accept_mobile"] = bool(cmd.get("enabled", False))
                self._interop_persist_config(cfg)
                message = ("已开启「自动接受手机任务」：之后手机派来的指令和图片无需在电脑前点确认就会直接执行"
                           if cfg["auto_accept_mobile"] else "已关闭自动接受，手机任务仍需在电脑端点击确认")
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
            elif typ == "interop.mobile_push_config":
                cfg["mobile_push"] = bool(cmd.get("enabled", True))
                self._interop_persist_config(cfg)
                if cfg["mobile_push"] and cfg.get("pid") and cfg.get("secret"):
                    await self._interop_get_client(create=True)
                message = "已开启推送到手机" if cfg["mobile_push"] else "已关闭推送到手机"
            elif typ == "interop.test_notify":
                if not (cfg.get("pid") and cfg.get("secret")):
                    raise ValueError("请先扫码配对手机")
                sent_now = await self._interop_send_mobile_notify(
                    "🔔 YoAi 测试通知",
                    "电脑 → 手机原生系统推送已打通。收到这条横幅就说明链路正常！",
                    "info", force=True,
                )
                message = "测试推送已发出，看手机通知栏" if sent_now else "手机暂未连接，通知已暂存，30 分钟内上线会自动补发"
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
