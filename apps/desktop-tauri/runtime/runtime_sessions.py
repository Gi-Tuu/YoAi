"""Desktop runtime 会话、权限同步、模式与聊天历史状态。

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


class RuntimeSessionMixin:
    def _session_id(self) -> str:
        current = getattr(self.sessions, "current", None) if self.sessions else None
        return str(current.id) if current else ""

    def _file_root(self) -> tuple[Path, str]:
        """文件面板根目录：项目会话=项目文件夹；聊天会话=data_dir/workspace。

        与项目工具同一套越界防护（resolve_in_project），面板只读，不发放写能力。
        """
        current = getattr(self.sessions, "current", None) if self.sessions else None
        if current is not None and getattr(current, "mode", "chat") == "project":
            proj = self.projects.get(getattr(current, "project_id", "")) if self.projects else None
            if proj is not None:
                return Path(proj.path).resolve(), f"项目 · {proj.name}"
        root = runtime_data_dir() / "workspace"
        root.mkdir(parents=True, exist_ok=True)
        return root.resolve(), "工作区"

    def _agents_clear(self) -> None:
        """清空会话 agent 缓存（项目变更/删除后必须重建，否则工具集是旧的）。"""
        if self.sessions is not None and hasattr(self.sessions, "_agents"):
            self.sessions._agents.clear()

    def _sync_permission_for_session(self, agent: Any = None, *, is_new: bool = False) -> str:
        """把指定 agent 的 policy 设为「该会话自己的」档位，返回档位名。

        按会话独立：每个 session 首次使用时把初始档位固化为自己的，
        之后各会话改档互不影响。is_new=True 时初始值取全局默认（不继承上一会话）。
        """
        from yoai.bootstrap import apply_permission_level, permission_level_of
        from yoai.user_config import UserConfig

        target = agent if agent is not None else self.agent
        setter = getattr(target, "set_host_write_enabled", None)
        if self.scheduler is not None and self.scheduler.owns(target):
            if callable(setter):
                setter(False)
            return "smart"   # 定时任务会话的权限由调度器在每次运行前锁定，不跟随档位
        if getattr(self, "business", None) is not None and getattr(self, "business", None).owns(target):
            if callable(setter):
                setter(False)
            return "smart"   # 业务任务会话固定无人值守白名单，由 BusinessHost 每次运行前锁定
        ch_host = getattr(self, "channel_host", None)
        if ch_host is not None and ch_host.owns(target):
            if callable(setter):
                setter(False)
            return "smart"   # 消息通道会话固定 smart，写操作发到对应 IM 聊天审批
        policy = getattr(getattr(target, "core", None), "policy", None)
        if policy is None:
            return ""
        # 防止改到 SessionManager 共享的 policy 模板（新会话会继承）
        import copy as _copy
        policy = _copy.copy(policy)
        target.core.policy = policy
        executor = getattr(target.core, "executor", None)
        if executor is not None:
            executor.policy = policy
        cfg = UserConfig(runtime_data_dir())
        sid = self._session_id()
        if not sid:
            return permission_level_of(policy)
        level = cfg.permission_level(sid)
        if not level:
            # 未存过：优先全局默认；没有全局默认时用当前 policy（由环境变量/
            # 构造参数决定）作为初始值。create 时 agent 是全新的，policy 本就
            # 是环境默认，不会继承另一个会话改过的档位。
            level = cfg.default_level() or permission_level_of(policy) or "smart"
            cfg.apply_default_to(sid, level)
        apply_permission_level(policy, level)
        if callable(setter):
            try:
                setter(cfg.host_write_enabled(sid))
            except Exception as exc:  # noqa: BLE001
                _log(f"sync host_write failed: {exc}")
        return level

    # ---- 会话工作模式（normal / plan / goal，2026-12-16）----
    def _current_agent_mode(self) -> str:
        from yoai.agent_modes import normalize_mode
        cur = self.sessions.current if self.sessions is not None else None
        return normalize_mode(getattr(cur, "agent_mode", "normal") if cur else "normal")

    def _apply_agent_mode(self, agent: Any = None) -> None:
        """把当前会话模式落到 agent：Plan 强制只读策略；Goal 提高迭代上限；退出时恢复。"""
        from yoai.agent_modes import normalize_mode
        target = agent if agent is not None else self.agent
        if target is None:
            return
        if self.scheduler is not None and self.scheduler.owns(target):
            return
        if getattr(self, "business", None) is not None and getattr(self, "business", None).owns(target):
            return
        ch_host = getattr(self, "channel_host", None)
        if ch_host is not None and ch_host.owns(target):
            return
        mode = normalize_mode(self._current_agent_mode())
        core = getattr(target, "core", None)
        loop = getattr(core, "loop", None) or getattr(core, "_loop", None)
        saved = getattr(target, "_goal_saved_max_iters", None)
        if mode != "goal" and saved is not None and loop is not None:
            loop.max_iters = saved
            target._goal_saved_max_iters = None
        if mode == "plan":
            from yoai.bootstrap import apply_permission_level
            policy = getattr(core, "policy", None)
            if policy is not None:
                import copy as _copy
                policy = _copy.copy(policy)
                core.policy = policy
                executor = getattr(core, "executor", None)
                if executor is not None:
                    executor.policy = policy
                apply_permission_level(policy, "readonly")
                target._plan_policy_active = True
        elif getattr(target, "_plan_policy_active", False):
            target._plan_policy_active = False
            # 退出 Plan：恢复该会话自己保存的权限档位
            self._sync_permission_for_session(target)
        if mode == "goal" and loop is not None:
            if saved is None:
                target._goal_saved_max_iters = int(getattr(loop, "max_iters", 0) or 0)
                saved = target._goal_saved_max_iters
            loop.max_iters = max(int(saved or 0), 24)

    def _set_agent_mode(self, mode: str) -> bool:
        from yoai.agent_modes import normalize_mode
        mode = normalize_mode(mode)
        sid = self._session_id()
        if not sid or self.sessions is None:
            return False
        if not self.sessions.set_agent_mode(sid, mode):
            return False
        self._apply_agent_mode(self.agent)
        return True

    def _mode_prompt_input(self, agent: Any, text: str) -> str:
        from yoai.agent_modes import build_mode_input
        mode = self._current_agent_mode()
        if mode == "normal":
            return text
        active_goals: list[dict[str, Any]] = []
        try:
            active_goals = [dict(g) for g in agent.goals.list_goals()
                            if str(g.get("status", "")) == "active"]
        except Exception:  # noqa: BLE001
            pass
        return build_mode_input(text, mode, active_goals=active_goals)

    async def _push_permission_state(self) -> None:
        """推当前会话的权限档位给前端（UI 控件显示）。"""
        from yoai.bootstrap import permission_level_of
        from yoai.user_config import UserConfig
        level = self._sync_permission_for_session()
        try:
            self._apply_agent_mode(self.agent)
        except Exception as exc:  # noqa: BLE001
            _log(f"apply agent mode failed: {exc}")
        mode = self._current_agent_mode()
        if not level:
            level = permission_level_of(
                getattr(getattr(self.agent, "core", None), "policy", None)) or \
                UserConfig(runtime_data_dir()).default_level() or "smart"
        descriptions = {
            "full": "允许完全访问：所有工具自动执行，不弹窗",
            "smart": "智能访问：只读/记忆类自动放行，写操作弹窗确认",
            "manual": "手批访问：每个工具调用都弹窗确认",
            "readonly": "只读访问：只放行只读工具，写操作直接拒绝（不弹窗）",
        }
        env_mode = os.environ.get("YOAI_PERMISSION_MODE", "").strip().lower()
        default_level = UserConfig(runtime_data_dir()).default_level() or (
            "full" if env_mode == "allow_all" else "smart")
        host_write = bool(getattr(self.agent, "host_write_enabled", False))
        if self.scheduler is not None and self.scheduler.is_session(self._session_id()):
            await self.send(permission_state(
                level="smart", default_level=default_level, host_write=False,
                description="定时任务会话：固定为无人值守白名单（只读 + 记忆类），其他工具需要你手动确认"))
            return
        if getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(self._session_id()):
            await self.send(permission_state(
                level="smart", default_level=default_level, host_write=False,
                description="业务任务会话：按步骤无人值守白名单运行；人工确认由业务任务页处理"))
            return
        ch_host = getattr(self, "channel_host", None)
        if ch_host is not None and ch_host.is_session(self._session_id()):
            await self.send(permission_state(
                level="smart", default_level=default_level, host_write=False,
                description="消息通道会话：只读自动放行，其余操作发到对应聊天里审批"))
            return
        if mode == "plan":
            level = "readonly"
            descriptions = {**descriptions, "readonly": "Plan 模式：本轮强制只读（只调研并输出计划），退出 Plan 后恢复原权限档位"}
        await self.send(permission_state(
            level=level, description=descriptions.get(level, ""), default_level=default_level,
            host_write=host_write))

    async def _push_snapshot(self) -> None:
        if self.sessions is None:
            return
        await self.send(self._snapshot())

    # ---- 通讯页 ----
    EXTERNAL_PEER_PREFIX = "ext-"

    def _chat_state(self) -> dict[str, Any]:
        conversations: list[dict[str, Any]] = []
        try:
            for peer in self.channel.peers.values():
                is_external = getattr(peer, "adapter", None) is not None
                conversations.append({
                    "id": peer.id, "name": peer.name, "kind": "peer",
                    "members": 1, "external": is_external,
                })
            for group in self.channel.groups():
                conversations.append({
                    "id": group.id, "name": group.name, "kind": "group",
                    "members": len(group.members),
                    "member_ids": list(group.members),
                })
        except Exception as exc:  # noqa: BLE001
            _log(f"chat state failed: {exc}")
        external: list[dict[str, Any]] = []
        hidden = 0
        hub = getattr(self, "agent_hub", None)
        if hub is not None:
            try:
                external = hub.list_agents()
                hidden = hub.hidden_count()
            except Exception as exc:  # noqa: BLE001
                _log(f"external agents state failed: {exc}")
        return chat_state(conversations=conversations, external=external,
                          hidden_builtin=hidden)

    def _chat_entry_payload(self, m: Any) -> dict[str, Any]:
        own = m.sender == "user"
        meta = m.meta if isinstance(m.meta, dict) else {}
        task = meta.get("task") if isinstance(meta.get("task"), dict) else None
        files = meta.get("files") if isinstance(meta.get("files"), list) else None
        if task:
            files = task.get("files") or []
        entry: dict[str, Any] = {
            "id": str(getattr(m, "id", "")),
            "sender": str(m.sender),
            "name": "我" if own else str(meta.get("peer_name", m.sender)),
            "content": str(m.content),
            "own": own,
            "at": str(getattr(m, "timestamp", "")),
            "kind": str(getattr(m, "kind", "chat") or "chat"),
        }
        if task:
            entry["task"] = task
            entry["files"] = files or []
        elif files:
            entry["files"] = files
        return entry

    def _chat_history(self, target: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        try:
            for m in self.channel.history(target):
                out.append(self._chat_entry_payload(m))
        except Exception as exc:  # noqa: BLE001
            _log(f"chat history failed: {exc}")
        return out
