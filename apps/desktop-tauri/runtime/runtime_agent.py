"""Desktop runtime 构造 Agent、记忆包装与宿主审批等待。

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


class RuntimeAgentMixin:
    # ---- 构造 agent（复用桌面生产语义，不改内核）----
    def _ensure_agent(self) -> None:
        if self.agent is not None:
            return
        from yoai.bootstrap import agent_kwargs, available_main_models
        from yoai.user_config import UserConfig
        from yoai.session import SessionManager
        from yoai.project import ProjectStore
        from yoai.file_changes import FileChangeStore
        from yoai.conversation_actions import ConversationActions, ConversationMemory
        from yai_core_sidecar_channel import make_sidecar_channel  # 本目录辅助

        data_dir = runtime_data_dir()
        self.projects = ProjectStore(data_dir / "projects")
        from yoai.knowledge import KnowledgeStore
        self.knowledge = KnowledgeStore(data_dir / "knowledge")
        self.file_changes = FileChangeStore(data_dir)
        from yoai.run_trace_store import RunTraceStore
        self.run_trace_store = RunTraceStore(data_dir)
        self.actions = ConversationActions(data_dir)
        self.attachments = data_dir / "attachments"
        from yoai.evolution import (
            EvolutionReportStore, MetaEvolution, MetaPolicyStore, TrialStore,
        )
        from yoai.evidence import FeedbackStore
        self.evolution_reports = EvolutionReportStore(data_dir)
        self.meta_store = MetaPolicyStore(data_dir)
        self.meta_evolution = MetaEvolution(self.meta_store, self.evolution_reports)
        self.feedback_store = FeedbackStore(data_dir)
        self.trial_store = TrialStore(data_dir)
        from yoai.mcp import McpManager
        from yoai.skills import SkillMarket, SkillStore
        self.mcp_manager = McpManager(data_dir)
        self.skill_store = SkillStore(data_dir)
        try:
            from yoai.builtin_skills import ensure_builtin_skills
            ensure_builtin_skills(data_dir, self.skill_store)
        except Exception as _bs_exc:  # noqa: BLE001
            _log(f"builtin skills bootstrap failed: {_bs_exc}")
        self.skill_market = SkillMarket(data_dir, self.skill_store)
        channel_cb = make_sidecar_channel(self._request_host)
        # 用户在配置页保存的模型网关 → 注入环境变量（仅内存），再枚举可用模型
        from yoai.model_config import ModelConfig
        ModelConfig(data_dir).apply_to_env()
        self.model_options = available_main_models()
        preferred = UserConfig(data_dir).load().get("desktop_model")
        self.model_id = preferred if isinstance(preferred, str) and preferred in self.model_options else next(iter(self.model_options))
        provider, _archive = self._build_model_provider(data_dir, self.model_id)
        self.router = getattr(provider, "router", None)
        agent_kwargs_base = agent_kwargs(data_dir, channel=channel_cb)
        agent_kwargs_base["mcp_manager"] = self.mcp_manager
        agent_kwargs_base["skill_store"] = self.skill_store
        agent_kwargs_base["knowledge"] = self.knowledge
        agent_kwargs_base["knowledge_scope"] = "global"
        # S3：对话里管理定时任务。callable 在 agent 构造时求值；调度器未开启 → 不注册任何工具
        agent_kwargs_base["extra_tool_specs"] = (
            lambda: ((self.scheduler.tool_specs() if self.scheduler is not None else [])
                     + (getattr(self, "business", None).tool_specs() if getattr(self, "business", None) is not None else [])))
        def kwargs_for_session(session: Any) -> dict[str, Any] | None:
            """项目模式：给该会话的 agent 挂项目读写工具；聊天模式返回 None 用默认。"""
            # 定时任务专用会话：独立 channel + 无人值守白名单（不弹窗、fail closed）
            if self.scheduler is not None and self.scheduler.is_session(getattr(session, "id", "")):
                return self.scheduler.agent_overrides()
            # 业务任务专用会话：同样独立、无人值守白名单，由 BusinessHost 每次运行前锁定
            if getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(getattr(session, "id", "")):
                return getattr(self, "business", None).agent_overrides()
            # 消息通道会话：独立 channel（审批/澄清发到对应 IM 聊天）+ smart 权限
            host = getattr(self, "channel_host", None)
            if host is not None and host.is_session(getattr(session, "id", "")):
                return host.agent_overrides(getattr(session, "id", ""))
            if getattr(session, "mode", "chat") != "project":
                return None
            proj = self.projects.get(getattr(session, "project_id", ""))
            if proj is None:
                return None
            return {
                "project_root": proj.path,
                "project_name": proj.name,
                "file_change_store": self.file_changes,
                "knowledge_scope": proj.id,
                "change_context": {"session_id": session.id, "project_id": proj.id},
            }

        def memory_dir_for_session(session: Any) -> Path | None:
            """项目模式：记忆按项目隔离；聊天模式用全局共享目录。"""
            if getattr(session, "mode", "chat") != "project":
                return None
            pid = getattr(session, "project_id", "")
            return data_dir / "projects" / pid / "memory" if pid else None

        self.sessions = SessionManager(
            data_dir / "sessions",
            model_factory=lambda: provider,
            agent_kwargs=agent_kwargs_base,
            agent_kwargs_for_session=kwargs_for_session,
            memory_dir_for_session=memory_dir_for_session,
            memory_for_session=lambda sid, store: self._wrap_memory(
                sid, ConversationMemory(store, self.actions, sid)),
            actions=self.actions,
        )
        # 首次启动（数据目录为空）必须建初始会话——旧端 app.py main() 语义，
        # 否则 current_agent() 会 KeyError，新用户第一句话就失败。
        if not self.sessions.list_sessions():
            self.sessions.create("新会话")
        # 定时任务：默认开启（开箱即食）；设 YOAI_SCHEDULER=0 可显式关闭。
        # 预置心跳任务默认关闭，所以默认开启不会自动跑任何任务。失败只记日志，不影响对话。
        if os.environ.get("YOAI_SCHEDULER", "1").strip() != "0":
            try:
                from yoai.scheduler.host import SchedulerHost

                async def _push_scheduler_notice(payload: dict[str, Any]) -> None:
                    host = getattr(self, "channel_host", None)
                    if host is not None:
                        await host.push(payload)
                    # 同步推一条到手机系统通知（守望告警/恢复/失败与定时结果）
                    text = str(payload.get("text") or "").strip()
                    if text:
                        kind = str(payload.get("watch_kind") or "schedule")
                        lines = text.splitlines()
                        first_line = lines[0][:120] or "🔔 YoAi 守望与定时提醒"
                        rest = "\n".join(lines[1:]).strip() or text
                        try:
                            await self._interop_send_mobile_notify(first_line, rest, kind)
                        except Exception:  # noqa: BLE001
                            pass

                def _schedule_push_targets() -> list[dict[str, Any]]:
                    host = getattr(self, "channel_host", None)
                    return host.notify_target_options() if host is not None else []

                self.scheduler = SchedulerHost(
                    data_dir, self.sessions, self.send,
                    is_busy=lambda: any(not t.done() for t in self.tasks.values()),
                    channel_factory=make_sidecar_channel,
                    fallback_request=self._request_host,
                    on_history_changed=self._push_snapshot,
                    log=_log,
                    evidence_store=lambda: self.evidence_store,
                    notify_push=_push_scheduler_notice,
                    targets_provider=_schedule_push_targets,
                    file_change_store=lambda: self.file_changes,
                    artifact_resolver=self._scheduler_artifacts,
                )
            except Exception as exc:  # noqa: BLE001
                _log(f"scheduler init failed: {exc}")
                self.scheduler = None

        # 业务任务中心：独立会话 + 无人值守白名单 + 人工确认门 + 产物/知识库/IM 闭环
        if os.environ.get("YOAI_BUSINESS", "1").strip() != "0":
            try:
                from yoai.business.host import BusinessHost

                async def _push_business_notice(payload: dict[str, Any]) -> list[dict[str, Any]]:
                    host = getattr(self, "channel_host", None)
                    results = await host.push(payload) if host is not None else []
                    text = str(payload.get("text") or "").strip()
                    if text:
                        lines = text.splitlines()
                        first_line = lines[0][:120] or "YoAi 业务任务提醒"
                        rest = "\n".join(lines[1:]).strip() or text
                        try:
                            await self._interop_send_mobile_notify(first_line, rest, "business")
                        except Exception:  # noqa: BLE001
                            pass
                    return results

                def _business_push_targets() -> list[dict[str, Any]]:
                    host = getattr(self, "channel_host", None)
                    return host.notify_target_options() if host is not None else []

                self.business = BusinessHost(
                    data_dir, self.sessions, self.send,
                    is_busy=lambda: any(not t.done() for t in self.tasks.values()),
                    channel_factory=make_sidecar_channel,
                    fallback_request=self._request_host,
                    on_history_changed=self._push_snapshot,
                    notify_push=_push_business_notice,
                    targets_provider=_business_push_targets,
                    archive_provider=self._archive_business_task,
                    file_change_store=lambda: self.file_changes,
                    log=_log,
                )
            except Exception as exc:  # noqa: BLE001
                _log(f"business init failed: {exc}")
                self.business = None

        # 消息通道：IM ↔ YoAi 独立会话（Telegram 收发 + 群机器人出站推送）
        # 必须在 self.agent = current_agent() 之前建好：当前会话若恰是通道会话，
        # kwargs_for_session 会向 channel_host 取独立 channel。
        try:
            from yoai.channels import ChannelHost

            def _clean_channel_text(text: str) -> str:
                try:
                    from yoai.bootstrap import clean_final_text
                    return clean_final_text(text)
                except Exception:  # noqa: BLE001
                    return text

            async def _on_channel_inbound(msg: Any, text: str) -> None:
                biz = getattr(self, "business", None)
                if biz is None:
                    return
                try:
                    await biz.emit_event(
                        "im_message",
                        platform=str(getattr(msg, "platform", "") or ""),
                        chat_id=str(getattr(msg, "chat_id", "") or ""),
                        chat_type=str(getattr(msg, "chat_type", "private") or "private"),
                        user_id=str(getattr(msg, "user_id", "") or ""),
                        user_name=str(getattr(msg, "user_name", "") or ""),
                        chat_title=str(getattr(msg, "chat_title", "") or ""),
                        text=str(text or "")[:2000],
                    )
                except Exception as exc:  # noqa: BLE001
                    _log(f"business inbound event failed: {exc}")

            self.channel_host = ChannelHost(
                data_dir, self.sessions, self.send,
                on_history_changed=self._push_snapshot,
                model_provider=lambda: self.model_id,
                log=_log,
                clean_text=_clean_channel_text,
                scheduler=self.scheduler,
                business=getattr(self, "business", None),
                on_inbound=_on_channel_inbound,
            )
        except Exception as exc:  # noqa: BLE001
            _log(f"channel host init failed: {exc}")
            self.channel_host = None
        self.agent = self.sessions.current_agent()
        if getattr(self.agent, "context", None) is not None:
            self.knowledge.recover_facts(self.agent.context)

        # thinking 持久化（YoAi 侧，内核零改动）：历史消息也能看思考过程
        try:
            from yoai.thinking_store import ThinkingStore
            self.thinking_store = ThinkingStore(data_dir)
        except Exception as exc:  # noqa: BLE001
            _log(f"thinking store init failed: {exc}")
            self.thinking_store = None

        # 通讯基础设施：不再预置演示 peer / 演示群；旧存档里的演示数据做一次性清理
        from yoai.adapters import ExternalAgentHub
        from yoai.chat import Channel, ChatStore
        self.channel = Channel(ChatStore(data_dir / "chat" / "chat.json"))
        try:
            removed = self.channel.store.purge_demo({"p1", "p2", "p3"}, "YoAi 工作台")
            if removed["groups"] or removed["messages"]:
                _log(f"purged demo chat data: {removed}")
        except Exception as exc:  # noqa: BLE001
            _log(f"demo chat purge failed: {exc}")
        try:
            self.agent_hub: Any = ExternalAgentHub(data_dir, drop_dir=data_dir / "drops")
        except Exception as exc:  # noqa: BLE001
            _log(f"external agent hub init failed: {exc}")
            self.agent_hub = None
        try:
            from yoai.comms_tasks import CommsTaskStore
            self.comms_task_store: Any = CommsTaskStore(data_dir / "comms_tasks")
        except Exception as exc:  # noqa: BLE001
            _log(f"comms task store init failed: {exc}")
            self.comms_task_store = None

        # 证据落盘（旧端 worker.py 旁路语义：失败不影响任务）
        try:
            from yoai.evidence import EvidenceStore
            self.evidence_store = EvidenceStore(data_dir / "evidence" / "evidence.json")
        except Exception as exc:  # noqa: BLE001
            _log(f"evidence store init failed: {exc}")
            self.evidence_store = None

        # 被打断的对话轮次（S5-2）：上次进程没来得及收尾的轮次在这里变成"被打断"
        try:
            from yoai.inflight import InflightTurns
            self.inflight = InflightTurns(data_dir)
        except Exception as exc:  # noqa: BLE001
            _log(f"inflight init failed: {exc}")
            self.inflight = None
        try:
            from yoai.run_checkpoints import RunCheckpoints
            self.checkpoints = RunCheckpoints(data_dir)
        except Exception as exc:  # noqa: BLE001
            _log(f"checkpoints init failed: {exc}")
            self.checkpoints = None
        # 对话队列落盘（任务队列可靠性）：崩溃/重启后还能把排队中的消息接着跑
        try:
            from yoai.task_queue_store import TaskQueueStore
            self._queue_store = TaskQueueStore(data_dir)
        except Exception as exc:  # noqa: BLE001
            _log(f"task queue store init failed: {exc}")
            self._queue_store = None

    def _wrap_memory(self, session_id: str, memory: Any) -> Any:
        if self.scheduler is not None:
            try:
                wrapped = self.scheduler.wrap_memory(session_id, memory)
                if wrapped is not memory:
                    return wrapped
            except Exception as exc:  # noqa: BLE001
                _log(f"scheduler wrap_memory failed: {exc}")
        if getattr(self, "business", None) is not None:
            try:
                wrapped = getattr(self, "business", None).wrap_memory(session_id, memory)
                if wrapped is not memory:
                    return wrapped
            except Exception as exc:  # noqa: BLE001
                _log(f"business wrap_memory failed: {exc}")
        return memory

    async def _push_interrupted(self) -> None:
        items = self.inflight.interrupted() if self.inflight is not None else []
        await self.send({"v": PROTOCOL_VERSION, "type": "task.interrupted", "items": items})

    def _public_checkpoint(self, cp: dict[str, Any]) -> dict[str, Any]:
        inp = str(cp.get("input") or "")
        return {
            "run_id": str(cp.get("run_id", "")),
            "task_id": str(cp.get("task_id", "")),
            "session_id": str(cp.get("session_id", "")),
            "session_name": str(cp.get("session_name", "")),
            "reason": str(cp.get("reason", "")),
            "error": str(cp.get("error", ""))[:240],
            "input_preview": inp[:160],
            "input_truncated": len(inp) > 160,
            "tools": list(cp.get("tools") or [])[-12:],
            "created_at": str(cp.get("created_at", "")),
        }

    async def _push_checkpoints(self) -> None:
        items = ([self._public_checkpoint(c) for c in self.checkpoints.list()]
                 if self.checkpoints is not None else [])
        await self.send({"v": PROTOCOL_VERSION, "type": "task.checkpoints", "items": items})

    async def _request_host(self, kind: str, payload: dict[str, Any]) -> Any:
        if kind == "approval/request":
            # 只展示一个待签请求，后续请求等待本次决定。
            async with self._approval_lock:
                return await self._wait_for_host(kind, payload)
        return await self._wait_for_host(kind, payload)

    async def _wait_for_host(self, kind: str, payload: dict[str, Any]) -> Any:
        """SidecarChannel 回调：把审批/澄清发到前端并等待回答。"""
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        key = f"{kind}:{id(fut)}"
        if kind == "approval/request":
            task_id = self._current_task_id()
            run_id = self._current_run_id()
            seq = self.seq.for_run(task_id, run_id)
            tool = str(payload.get("tool", ""))
            reason = str(payload.get("prompt", "") or payload.get("reason", ""))
            if (tool in _HIGH_RISK_TOOLS or tool.startswith("mcp__")) and not reason.startswith("⚠"):
                reason = ("⚠ 高风险操作：可能执行代码、控制系统或访问外部服务，请核对参数。"
                          + (reason or "确认执行？"))
            key = f"{kind}:" + json.dumps([task_id, run_id, seq])
            self.pending_approvals[key] = fut
            await self.send(approval_request(
                task_id, run_id, seq, tool,
                reason or "确认执行该操作？",
                json.dumps(payload, ensure_ascii=False)[:800],
            ))
        # clarify 走通用 event，前端用输入框回 reply
        elif kind == "clarify/request":
            self.pending_approvals[key] = fut
            await self.send(event(
                self._current_task_id(), self._current_run_id(),
                self.seq.for_run(self._current_task_id(), self._current_run_id()),
                "clarify_requested", payload,
            ))
        try:
            result = await fut
            if kind == "approval/request":
                await self.send(event(task_id, run_id, self.seq.for_run(task_id, run_id),
                                      "approval_resolved", {"request_seq": seq, "allow": result is True,
                                                            "tool": tool}))
                try:
                    from yoai.security import audit_security
                    audit_security(runtime_data_dir(), "approval",
                                   tool=str(payload.get("tool", "")),
                                   args=payload.get("arguments") or payload.get("args") or {},
                                   decision=bool(result),
                                   task_id=self._current_task_id(),
                                   run_id=self._current_run_id())
                except Exception:  # noqa: BLE001
                    pass
            return result
        finally:
            self.pending_approvals.pop(key, None)

