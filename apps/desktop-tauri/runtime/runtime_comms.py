"""Desktop runtime 通讯任务、外部智能体、信箱桥与消息发送。

本文件由 ``yoai_runtime.py`` 按职责拆出，保持原有 Runtime 方法语义不变。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any

from protocol import (
    PROTOCOL_VERSION, Seq, approval_recorded, approval_request, archive_state,
    search_results, attachment_ready, boundary_state, browser_opened, chat_ack, chat_msg, chat_msg_updated, chat_state,
    encode, error, event, evidence_recorded, file_changed, file_content, file_tree, final,
    evolution_report, feedback_recorded, mcp_ack, mcp_config, mcp_state,
    message_updated, model_config, model_config_ack, model_fingerprint_event,
    search_config, search_config_ack,
    permission_state, ready, rsi_meta_ack, rsi_meta_state,
    rsi_promoted, rsi_rolled_back, rsi_triggered, rsi_validated, share_exported,
    skill_ack, skill_config, skill_ct_result, skill_market_state, skill_state,
    snapshot, status,
    trial_report, trial_state, usage_state,
)
from runtime_helpers import (
    _HIGH_RISK_TOOLS,
    _append_run_usage,
    _claim_guard_enabled,
    _first_line,
    _gate_blocked_tools,
    _log,
    _task_timeout_s,
    _usage_snapshot,
    runtime_claim_guard_enabled,
    runtime_data_dir,
    runtime_task_timeout_s,
    search_local,
)


class RuntimeCommsMixin:

    # ---- 通讯任务（外部智能体任务化 + 文件/产物）----
    @staticmethod
    def _comms_now() -> str:
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _parse_deadline(value: str) -> float | None:
        from datetime import datetime, timezone
        raw = str(value or "").strip()
        if not raw:
            return None
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()

    def _comms_task_store(self):
        store = getattr(self, "comms_task_store", None)
        if store is None:
            try:
                from yoai.comms_tasks import CommsTaskStore
                store = CommsTaskStore(runtime_data_dir() / "comms_tasks")
                self.comms_task_store = store
            except Exception as exc:  # noqa: BLE001
                _log(f"comms task store init failed: {exc}")
                return None
        return store

    async def _update_comms_task(self, message_id: str, patch: dict[str, Any], *,
                                 push: bool = True) -> Any:
        updated = self.channel.store.update_message_meta(message_id, {"task": patch})
        if updated is not None and push:
            task = (updated.meta or {}).get("task") or {}
            await self.send(chat_msg_updated(
                target=str(updated.recipient), id=str(updated.id),
                task=task, at=self._comms_now()))
        return updated

    async def _cancel_task_letter(self, message: Any) -> None:
        task = (message.meta or {}).get("task") if isinstance(message.meta, dict) else None
        if not isinstance(task, dict):
            return
        letter_id = str(task.get("letter_id") or "")
        if not letter_id:
            return
        peer = self.channel.peers.get(str(message.recipient))
        adapter = getattr(peer, "adapter", None)
        cancel = getattr(adapter, "cancel", None)
        if callable(cancel):
            try:
                await asyncio.to_thread(cancel, letter_id)
            except Exception as exc:  # noqa: BLE001
                _log(f"cancel bridge letter failed: {exc}")

    async def _start_comms_task(
        self, target: str, title: str, text: str, *,
        deadline: str = "", file_payloads: list[dict[str, Any]] | None = None,
        retry_inputs: list[dict[str, Any]] | None = None,
        retry_of: str = "", task_id: str = "",
    ) -> tuple[str, str]:
        """创建并启动一条任务消息。返回 (task_id, error)；error 非空表示未创建。"""
        from yoai.chat import Message
        from yoai.comms_tasks import TaskFileError
        peer = self.channel.peers.get(target)
        if peer is None or getattr(peer, "adapter", None) is None:
            return "", "请选择一个外部智能体单聊"
        adapter = getattr(peer, "adapter", None)
        if not bool(getattr(adapter, "enabled", True)):
            return "", "该外部智能体已停用，请先启用"
        goal = str(text or "").strip()
        if not goal:
            return "", "任务目标不能为空"
        deadline_raw = str(deadline or "").strip()
        deadline_ts = self._parse_deadline(deadline_raw)
        if deadline_raw and deadline_ts is None:
            return "", "截止时间格式无效"
        if deadline_ts is not None and deadline_ts <= time.time():
            return "", "截止时间必须晚于当前时间"
        store = self._comms_task_store()
        if store is None:
            return "", "任务文件存储未初始化"
        tid = task_id or ("t_" + __import__("uuid").uuid4().hex[:12])
        try:
            if retry_inputs is not None:
                inputs = store.copy_inputs(tid, retry_inputs)
            else:
                inputs = store.save_inputs(tid, file_payloads)
        except TaskFileError as exc:
            return "", str(exc)
        now = self._comms_now()
        task = {
            "id": tid,
            "title": str(title or "").strip() or "任务",
            "status": "queued",
            "deadline": deadline_raw,
            "created_at": now,
            "updated_at": now,
            "files": inputs,
            "artifacts": [],
            "warnings": [],
            "letter_id": "",
            "error": "",
            "result": "",
            "retry_of": str(retry_of or ""),
        }
        message = Message.create("user", target, goal, kind="task", meta={"task": task})
        await self.send(chat_msg(
            target=target, sender="user", name="我", content=goal, own=True,
            at=message.timestamp, id=message.id, kind="task", task=task,
            files=inputs or None,
        ))
        try:
            self.channel._emit(message)  # noqa: SLF001 - 与 channel 内部落盘同一路径
        except Exception as exc:  # noqa: BLE001
            return "", f"任务消息落盘失败：{exc}"
        run = asyncio.create_task(self._run_comms_task(message, target))
        self.comms_task_runs[message.id] = run
        return tid, ""

    async def _run_comms_task(self, message: Any, target: str) -> None:
        from yoai.chat import Message
        task = (message.meta or {}).get("task") or {}
        task_id = str(task.get("id") or "")
        try:
            await self._update_comms_task(message.id, {
                "status": "running", "updated_at": self._comms_now()})
            peer = self.channel.peers.get(target)
            if peer is None or getattr(peer, "adapter", None) is None:
                await self._update_comms_task(message.id, {
                    "status": "failed", "error": "外部智能体已不可用",
                    "updated_at": self._comms_now()})
                return
            loop = asyncio.get_running_loop()

            def on_letter(letter_id: str) -> None:
                def apply() -> None:
                    current = self.channel.store.get_message(message.id)
                    status = str((((current.meta or {}).get("task") or {})
                                  if current is not None else {}).get("status") or "")
                    if status in ("cancelled", "timeout"):
                        # 取消/超时发生在信件投递途中：拿到 letter_id 后立刻撤回，避免外部再取到
                        async def cancel_late() -> None:
                            peer = self.channel.peers.get(target)
                            cancel = getattr(getattr(peer, "adapter", None), "cancel", None)
                            if callable(cancel):
                                try:
                                    await asyncio.to_thread(cancel, letter_id)
                                except Exception as exc:  # noqa: BLE001
                                    _log(f"cancel late letter failed: {exc}")
                        asyncio.ensure_future(cancel_late())
                        return
                    asyncio.ensure_future(self._update_comms_task(
                        message.id, {"letter_id": letter_id, "updated_at": self._comms_now()},
                        push=False))
                try:
                    loop.call_soon_threadsafe(apply)
                except RuntimeError:
                    pass

            try:
                res = await peer.handle_result(message, on_letter)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                await self._update_comms_task(message.id, {
                    "status": "failed", "error": f"{type(exc).__name__}: {exc}",
                    "updated_at": self._comms_now()})
                return
            current = self.channel.store.get_message(message.id)
            cur_task = ((current.meta or {}).get("task") if current is not None else {}) or {}
            if str(cur_task.get("status") or "") in ("cancelled", "timeout"):
                return  # 已取消/超时：迟到结果不再覆盖终态
            meta = res.meta if isinstance(res.meta, dict) else {}
            letter_id = str(meta.get("letter_id") or "")
            patch: dict[str, Any] = {"updated_at": self._comms_now()}
            if letter_id:
                patch["letter_id"] = letter_id
            if res.ok and res.text:
                store = self._comms_task_store()
                artifacts: list[dict[str, Any]] = []
                warnings: list[str] = []
                if store is not None and meta.get("files"):
                    artifacts, warnings = await asyncio.to_thread(
                        store.save_artifacts, task_id, meta.get("files"))
                patch.update(status="done", result=str(res.text)[:2000],
                             artifacts=artifacts, warnings=warnings, error="")
                await self._update_comms_task(message.id, patch)
                reply = Message.create(
                    target, "user", str(res.text), kind="reply",
                    meta={"in_reply_to": message.id, "peer_name": peer.name,
                          "task_id": task_id, "files": artifacts},
                )
                self.channel._emit(reply)  # noqa: SLF001
                await self.send(chat_msg(
                    target=target, sender=target, name=str(peer.name),
                    content=str(reply.content), own=False, at=reply.timestamp,
                    id=reply.id, kind="reply", files=artifacts or None,
                ))
            elif meta.get("bridge") and meta.get("pending") and not meta.get("cancelled"):
                patch.update(status="waiting", error="", result=str(res.detail)[:300])
                await self._update_comms_task(message.id, patch)
            else:
                patch.update(status="failed", error=str(res.detail or "调用失败")[:500])
                await self._update_comms_task(message.id, patch)
        finally:
            self.comms_task_runs.pop(str(message.id), None)

    async def _handle_chat_task(self, typ: str, cmd: dict[str, Any]) -> None:
        """任务命令：创建（带附件/截止时间）、取消、重试、打开产物文件。"""
        from yoai.comms_tasks import TaskFileError
        target = str(cmd.get("target", ""))
        task_id = str(cmd.get("task_id") or "")
        ok, message = True, ""
        if typ == "chat.task.create":
            title = str(cmd.get("title") or "").strip() or "任务"
            text = str(cmd.get("text") or "")
            deadline = str(cmd.get("deadline") or "")
            raw_files = cmd.get("files")
            files = raw_files if isinstance(raw_files, list) else []
            if len(files) > 5:
                ok, message = False, "一次最多附带 5 个附件"
            else:
                _, err = await self._start_comms_task(
                    target, title, text, deadline=deadline, file_payloads=files)
                if err:
                    ok, message = False, err
        elif typ == "chat.task.cancel":
            if not task_id:
                ok, message = False, "缺少任务编号"
            else:
                msg = self.channel.store.get_message(task_id)
                task = ((msg.meta or {}).get("task") if msg is not None else None)
                if msg is None or not isinstance(task, dict):
                    ok, message = False, "任务不存在"
                elif str(task.get("status") or "") in ("done", "failed", "cancelled", "timeout"):
                    ok, message = False, "任务已结束，无法取消"
                else:
                    await self._update_comms_task(msg.id, {
                        "status": "cancelled", "updated_at": self._comms_now()})
                    run = self.comms_task_runs.pop(msg.id, None)
                    if run is not None and not run.done():
                        run.cancel()
                    await self._cancel_task_letter(msg)
                    ok, message = True, "任务已取消"
        elif typ == "chat.task.retry":
            orig = self.channel.store.get_message(task_id)
            task = ((orig.meta or {}).get("task") if orig is not None else None)
            if orig is None or not isinstance(task, dict):
                ok, message = False, "原任务不存在"
            elif str(orig.recipient) not in self.channel.peers:
                ok, message = False, "外部智能体会话已不存在"
            else:
                new_tid = "t_" + __import__("uuid").uuid4().hex[:12]
                _, err = await self._start_comms_task(
                    target=str(orig.recipient), title=str(task.get("title") or "任务"),
                    text=str(orig.content), deadline="",
                    retry_inputs=list(task.get("files") or []),
                    retry_of=str(task.get("id") or task_id), task_id=new_tid)
                if err:
                    ok, message = False, err
                else:
                    ok, message = True, "已重新发起任务"
        elif typ == "chat.file.open":
            path = str(cmd.get("path") or "").strip()
            store = self._comms_task_store()
            if not path or store is None or not store.owns_path(path):
                ok, message = False, "只能打开 YoAi 任务目录内的文件"
            elif not Path(path).is_file():
                ok, message = False, "文件不存在或已被移动"
            else:
                try:
                    if sys.platform.startswith("win"):
                        os.startfile(path)  # type: ignore[attr-defined]
                    else:
                        import subprocess
                        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])
                    message = "已打开文件"
                except Exception as exc:  # noqa: BLE001
                    ok, message = False, f"打开失败：{exc}"
        else:
            ok, message = False, "未知任务操作"
        if (not ok) or message:
            await self.send(chat_ack(command=typ, ok=ok, message=message, target=target))

    async def _expire_comms_tasks(self) -> int:
        """检查并关闭超过截止时间的活动任务；由桥轮询循环周期调用。"""
        expired = 0
        try:
            all_messages = self.channel.store.messages()
        except Exception:  # noqa: BLE001
            return 0
        for msg in all_messages:
            task = (msg.meta or {}).get("task") if isinstance(msg.meta, dict) else None
            if not isinstance(task, dict):
                continue
            if str(task.get("status") or "") not in ("queued", "running", "waiting"):
                continue
            deadline_ts = self._parse_deadline(str(task.get("deadline") or ""))
            if deadline_ts is None or deadline_ts > time.time():
                continue
            await self._update_comms_task(msg.id, {
                "status": "timeout", "error": "超过截止时间",
                "updated_at": self._comms_now()})
            run = self.comms_task_runs.pop(msg.id, None)
            if run is not None and not run.done():
                run.cancel()
            await self._cancel_task_letter(msg)
            expired += 1
        return expired

    async def _cancel_target_comms_tasks(self, target: str) -> None:
        for mid, run in list(self.comms_task_runs.items()):
            msg = self.channel.store.get_message(mid)
            if msg is None or str(msg.recipient) != target:
                continue
            task = (msg.meta or {}).get("task") or {}
            if str(task.get("status") or "") in ("queued", "running", "waiting"):
                await self._update_comms_task(mid, {
                    "status": "cancelled", "error": "会话已删除",
                    "updated_at": self._comms_now()})
                await self._cancel_task_letter(msg)
            if not run.done():
                run.cancel()
            self.comms_task_runs.pop(mid, None)

    async def _push_chat_state(self, opened_target: str = "") -> None:
        state = self._chat_state()
        state["history_target"] = ""
        if opened_target:
            state["opened_target"] = opened_target
        await self.send(state)

    def _find_agent_adapter(self, ref: str) -> tuple[str, Any]:
        """按 id 或当前显示名查找外部智能体，返回 (agent_id, adapter)。"""
        hub = getattr(self, "agent_hub", None)
        if hub is None or not ref:
            return "", None
        adapter = hub.get_adapter(ref)
        if adapter is not None:
            return ref, adapter
        for item in hub.list_agents():
            if item.get("name") == ref:
                found = hub.get_adapter(str(item["id"]))
                if found is not None:
                    return str(item["id"]), found
        return "", None

    def _register_external(self, ref: str) -> str:
        """把外部智能体注册为通讯 peer（幂等），返回 peer_id。ref 可为 id 或显示名。"""
        from yoai.adapters import ExternalPeer
        agent_id, adapter = self._find_agent_adapter(ref)
        if adapter is None:
            return ""
        peer_id = f"{self.EXTERNAL_PEER_PREFIX}{agent_id}"
        existing = self.channel.peers.get(peer_id)
        if existing is None:
            self.channel.register(ExternalPeer(peer_id, adapter))
        else:
            existing.adapter = adapter
        return peer_id

    def _drop_external_peer(self, peer_id: str, *, purge_history: bool) -> None:
        """让某个外部 peer 退出通讯：移出所有群；按需清掉会话与历史。"""
        if purge_history:
            self.channel.delete_conversation(peer_id)
        else:
            self.channel.unregister(peer_id)
        for group in self.channel.groups():
            if peer_id in group.members:
                self.channel.remove_member(group.id, peer_id)

    def _sync_external_peers(self) -> None:
        """智能体配置变化后同步已注册的 peer：重命名/停用生效，被删除或隐藏的退出通讯。"""
        hub = getattr(self, "agent_hub", None)
        if hub is None:
            return
        prefix = self.EXTERNAL_PEER_PREFIX
        for peer_id in [pid for pid in list(self.channel.peers) if pid.startswith(prefix)]:
            agent_id = peer_id[len(prefix):]
            adapter = hub.get_adapter(agent_id)
            peer = self.channel.peers.get(peer_id)
            if peer is None:
                continue
            if adapter is None:
                self._drop_external_peer(peer_id, purge_history=False)
            else:
                peer.adapter = adapter

    # ---- 传信桥：迟到回信轮询（信箱桥投递超时后，对方回的信自动落回会话） ----
    def _ensure_bridge_poller(self) -> None:
        task = getattr(self, "_bridge_poll_task", None)
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._bridge_poll_task = loop.create_task(
            self._bridge_poll_loop(), name="yoai-bridge-poller")

    async def _stop_bridge_poller(self) -> None:
        task = getattr(self, "_bridge_poll_task", None)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._bridge_poll_task = None

    async def _bridge_poll_loop(self) -> None:
        while True:
            try:
                await self._flush_bridge_replies()
                await self._expire_comms_tasks()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 轮询异常不能拖垮 runtime
                _log(f"bridge poll error: {exc}")
            await asyncio.sleep(1.5)

    async def _flush_bridge_replies(self) -> int:
        """领取信箱桥里尚未送回会话的回信，写回任务卡/消息并推给前端。返回处理条数。"""
        from yoai.chat import Message
        hub = getattr(self, "agent_hub", None)
        channel = getattr(self, "channel", None)
        if hub is None or channel is None:
            return 0
        try:
            items = await asyncio.to_thread(hub.claim_bridge_replies)
        except Exception as exc:  # noqa: BLE001
            _log(f"bridge claim failed: {exc}")
            return 0
        handled = 0
        for item in items or []:
            agent_id = str(item.get("agent_id") or "")
            text = str(item.get("text") or "")
            if not agent_id or not text:
                continue
            letter_id = str(item.get("letter_id") or "")
            peer_id = f"{self.EXTERNAL_PEER_PREFIX}{agent_id}"
            peer = channel.peers.get(peer_id)
            if peer is None:
                peer_id = self._register_external(agent_id) or peer_id
                peer = channel.peers.get(peer_id)
            if peer is None:
                continue  # 智能体已删除或隐藏：回信无人领取
            name = str(getattr(peer, "name", agent_id))
            store = self._comms_task_store()
            task_msg = channel.store.find_task_by_letter(letter_id)
            task_id = ""
            artifacts: list[dict[str, Any]] = []
            warnings: list[str] = []
            if task_msg is not None:
                task = ((task_msg.meta or {}).get("task") or {})
                task_id = str(task.get("id") or "")
                if store is not None and item.get("files"):
                    artifacts, warnings = await asyncio.to_thread(
                        store.save_artifacts, task_id, item.get("files"))
                if task_id and str(task.get("status") or "") not in ("cancelled", "timeout"):
                    await self._update_comms_task(task_msg.id, {
                        "status": "done", "letter_id": letter_id,
                        "result": text[:2000], "artifacts": artifacts,
                        "warnings": warnings, "error": "",
                        "updated_at": self._comms_now()})
            elif store is not None and item.get("files"):
                artifacts, warnings = await asyncio.to_thread(
                    store.save_artifacts, f"mail_{letter_id}", item.get("files"))
            meta: dict[str, Any] = {
                "in_reply_to": letter_id, "peer_name": name, "bridge": True,
            }
            if task_id:
                meta["task_id"] = task_id
                if task_msg is not None and str(
                        ((task_msg.meta or {}).get("task") or {}).get("status") or "") in ("cancelled", "timeout"):
                    meta["late_for_terminal"] = True
            if artifacts:
                meta["files"] = artifacts
            msg = Message.create(peer_id, "user", text, kind="reply", meta=meta)
            try:
                channel._emit(msg)  # noqa: SLF001 - 与 channel 内部落盘/回调同一路径
            except Exception as exc:  # noqa: BLE001
                _log(f"bridge emit failed: {exc}")
                continue
            await self.send(chat_msg(
                target=peer_id, sender=peer_id, name=name, content=text, own=False,
                at=msg.timestamp, id=msg.id, kind="reply", files=artifacts or None,
            ))
            handled += 1
        return handled

    async def _chat_send(self, target: str, text: str) -> None:
        """群/单聊投递：复用 channel.send，回复逐条推给前端。"""
        from yoai.chat import Message
        try:
            message = Message.create("user", target, text)
            produced = await self.channel.send(message)
            for m in produced or []:
                if m.sender == "user":
                    continue
                await self.send(chat_msg(
                    target=target, sender=str(m.sender),
                    name=str(m.meta.get("peer_name", m.sender)),
                    content=str(m.content), own=False, at=str(getattr(m, "timestamp", "")),
                    id=str(getattr(m, "id", "")), kind=str(getattr(m, "kind", "reply") or "reply"),
                ))
        except Exception as exc:  # noqa: BLE001
            await self.send(chat_msg(
                target=target, sender="system", name="系统",
                content=f"发送失败：{type(exc).__name__}: {exc}", own=False,
            ))
        finally:
            self.chat_tasks.pop(target, None)

    # ---- 星图 ----
    def _archive_state(self) -> dict[str, Any]:
        from yoai.evolution import EvolutionArchive

        archive = EvolutionArchive(
            runtime_data_dir() / "evolution" / "evolution.json")
        nodes: list[dict[str, Any]] = []
        by_id: dict[str, Any] = {}
        for node in archive.list_nodes():
            by_id[node.id] = node
        for node in archive.list_nodes():
            depth, cur, seen = 0, node, set()
            while cur.parent_id and cur.id not in seen:
                seen.add(cur.id)
                parent = by_id.get(cur.parent_id)
                if parent is None:
                    break
                depth += 1
                cur = parent
            nodes.append({
                "id": node.id, "name": node.name,
                "lifecycle": str(node.lifecycle),
                "version": int(getattr(node, "version", 1)),
                "parent_id": node.parent_id or "",
                "depth": depth,
                "traits": {key: getattr(node.spec, key, None) for key in
                           ("method", "tool_preference", "verify", "memory_policy", "budget")},
                "capability_tags": list(getattr(node.spec, "capability_tags", []) or []),
                "tools": list(getattr(node.spec, "tools", []) or []),
                "strategy_bias": str(getattr(node.spec, "strategy_bias", "") or ""),
                "model_tier": str(getattr(node.spec, "model_tier", "") or ""),
                "diff": str(getattr(node, "diff", "") or ""),
                "evidence_count": len(getattr(node, "evidence", []) or []),
                "evidence": [e.to_dict() if hasattr(e, "to_dict") else dict(e)
                             for e in (getattr(node, "evidence", []) or [])],
                "reports": (self.evolution_reports.list(node.id)
                            if self.evolution_reports is not None else []),
                "created_at": str(getattr(node, "created_at", "")),
                "prompt_suffix": str(getattr(node.spec, "prompt_suffix", "") or ""),
            })
        return archive_state(nodes=nodes)

