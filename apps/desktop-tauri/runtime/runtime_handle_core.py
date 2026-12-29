"""Desktop runtime 目标、任务控制、审批、会话、权限、项目与浏览器命令。

由 ``yoai_runtime.py`` 的命令分发器按协议域拆出；保持不变的行为语义。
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


class RuntimeHandleCoreMixin:
    async def _handle_core_commands(self, cmd: dict[str, Any], typ: str,
                           task_id: str, run_id: str) -> bool | None:
        """目标、任务控制、审批、会话、权限、项目与浏览器命令。返回 None 表示不属于本组。"""
        if typ == "goal.propose":
            from yoai.goals import propose_routes
            ticket = str(cmd.get("ticket", ""))
            reply = {"v": PROTOCOL_VERSION, "type": "goal.proposals", "ticket": ticket}
            if getattr(self, "_planning", None) and not self._planning.done():
                await self.send(dict(reply, error="已有路线正在生成，请稍后再试"))
                return True
            self._ensure_agent()
            agent = self.agent
            goal = agent.goals.get_goal(str(cmd.get("id", "")))
            if not goal or goal.get("updated_at") != cmd.get("updated_at"):
                await self.send(dict(reply, error="目标已更新，请重新打开路线规划"))
                return True

            async def propose():
                try:
                    options = await asyncio.wait_for(propose_routes(
                        agent.model, goal, cmd.get("prompt"), cmd.get("drafts", [])), timeout=75)
                    await self.send(dict(reply, options=options))
                except ValueError as exc:
                    await self.send(dict(reply, error=str(exc)[:160]))
                except Exception:
                    await self.send(dict(reply, error="规划模型未响应，请检查当前模型或手动调整路线"))
            self._planning = asyncio.create_task(propose())
            return True
        if typ == "goal.save":
            ticket = str(cmd.get("ticket", ""))
            try:
                self._ensure_agent()
                gid = self.agent.goals.save_plan(cmd["plan"])
            except (ValueError, TypeError, KeyError, OSError) as exc:
                await self.send({"v": PROTOCOL_VERSION, "type": "goal.saved", "ticket": ticket,
                                 "error": str(exc)})
            else:
                await self.send({"v": PROTOCOL_VERSION, "type": "goal.saved", "ticket": ticket, "id": gid})
            await self._push_snapshot()
            return True
        if typ == "search.local":
            import threading
            previous = getattr(self, "_search_stop", None)
            if previous:
                previous.set()
            query = str(cmd.get("query", "")).strip()[:120]
            if not query:
                return True
            stop = self._search_stop = threading.Event()
            ticket = str(cmd.get("ticket", ""))
            sid = self._session_id()
            scope = cmd.get("scope")
            ids = [s.id for s in self.sessions.list_sessions() if s.id != sid and scope != "files"]
            root = None if scope == "messages" else self._file_root()[0]

            async def lookup():
                try:
                    data = await asyncio.to_thread(search_local, query, self.sessions.data_dir / "history",
                                                   ids, self.actions, root, stop)
                except Exception as exc:
                    _log(f"search failed: {type(exc).__name__}")
                    data = dict(files=[], hits=[], partial=True)
                if not stop.is_set() and self._session_id() == sid:
                    await self.send(search_results(ticket, **data))
            self._search_task = asyncio.create_task(lookup())
            return True
        if typ == "hello":
            self._ensure_agent()
            await self.send(ready(tools=[], sessions=[], config={},
                                  python=sys.version.split()[0]))
            await self._push_snapshot()
            await self._push_chat_state()
            await self._push_permission_state()
            if self.scheduler is not None and not self.scheduler.started:
                try:
                    await self.scheduler.start()
                except Exception as exc:  # noqa: BLE001
                    _log(f"scheduler start failed: {exc}")
            if getattr(self, "business", None) is not None and not getattr(self, "business", None).started:
                try:
                    await getattr(self, "business", None).start()
                except Exception as exc:  # noqa: BLE001
                    _log(f"business start failed: {exc}")
            if self.channel_host is not None and not self.channel_host.started:
                try:
                    await self.channel_host.start()
                except Exception as exc:  # noqa: BLE001
                    _log(f"channel host start failed: {exc}")
            # 已配对手机时自动拉起加密长连接，后台即可接收电脑推送与远程派单
            try:
                asyncio.create_task(self._interop_auto_connect())
            except Exception as exc:  # noqa: BLE001
                _log(f"interop auto connect schedule failed: {exc}")
            self._ensure_fingerprint_monitor()
            await self._push_interrupted()
            await self._push_checkpoints()
            await self._restore_task_queue()
        elif typ == "task.interrupted_list":
            self._ensure_agent()
            await self._push_interrupted()
        elif typ == "task.checkpoints_list":
            self._ensure_agent()
            await self._push_checkpoints()
        elif typ == "task.checkpoints_dismiss":
            self._ensure_agent()
            if self.checkpoints is not None:
                self.checkpoints.remove(str(cmd.get("checkpoint_id")
                                            or cmd.get("run_id") or ""))
            await self._push_checkpoints()
        elif typ == "task.checkpoints_resume":
            self._ensure_agent()
            cp_id = str(cmd.get("checkpoint_id") or cmd.get("run_id") or "")
            cp = self.checkpoints.get(cp_id) if self.checkpoints is not None else None
            if cp is None:
                await self.send(status(task_id, run_id, -1, "failed", "断点不存在或已被清理"))
                await self._push_checkpoints()
            else:
                target_sid = str(cp.get("session_id") or "")
                if target_sid and target_sid != self._session_id():
                    try:
                        self.sessions.switch(target_sid)
                        self.agent = self.sessions.current_agent()
                        self._sync_permission_for_session(self.agent)
                        await self._push_snapshot()
                        await self._push_permission_state()
                    except Exception as exc:  # noqa: BLE001
                        await self.send(status(task_id, run_id, -1, "failed", f"切回原会话失败：{exc}"))
                        await self._push_checkpoints()
                        return True
                from yoai.run_checkpoints import build_resume_input
                resume_prompt = build_resume_input(cp)
                await self.start_task(task_id, run_id, resume_prompt)
                # 启动失败或队列已满时，保留原断点供下次尝试。
                if self._active_chat_run == run_id or any(row[1] == run_id for row in self.task_queue):
                    self.checkpoints.remove(cp_id)
                    await self._push_checkpoints()
        elif typ == "task.interrupted_dismiss":
            self._ensure_agent()
            if self.inflight is not None:
                self.inflight.dismiss(str(cmd.get("run_id", "")))
            await self._push_interrupted()
        elif typ == "task.start":
            await self.start_task(task_id, run_id, str(cmd.get("input", "")))
        elif typ == "task.cancel":
            await self.cancel_task(task_id, run_id)
        elif typ == "approval.reply" or typ == "clarify.reply":
            approval = typ == "approval.reply"
            if approval and type(cmd.get("allow")) is not bool:
                return True
            for key, fut in list(self.pending_approvals.items()):
                if fut.done():
                    continue
                if approval:
                    if not key.startswith("approval/request:"):
                        continue
                    # 无任务标识的旧版调用只匹配无任务的请求。
                    expected_task, expected_run, expected_seq = json.loads(key.split(":", 1)[1])
                    if (task_id, run_id) != (expected_task, expected_run):
                        continue
                    if task_id or run_id or "request_seq" in cmd:
                        if type(cmd.get("request_seq")) is not int or cmd["request_seq"] != expected_seq:
                            continue
                    fut.set_result(cmd["allow"])
                elif key.startswith("clarify/request:"):
                    fut.set_result(cmd.get("answer", ""))
                else:
                    continue
                break
        elif typ in ("session.list", "session.state"):
            await self._push_snapshot()
        elif typ == "session.create":
            self._ensure_agent()
            self.sessions.create(str(cmd.get("name", "")) or "新会话")
            self.agent = self.sessions.current_agent()
            self._sync_permission_for_session(self.agent)   # 新会话固化自己的初始档位
            await self._push_snapshot()
            await self._push_permission_state()
        elif typ == "model.select":
            await self._select_model(str(cmd.get("model_id", "")))
        elif typ == "session.switch":
            self._ensure_agent()
            self.sessions.switch(str(cmd.get("session_id", "")))
            self.agent = self.sessions.current_agent()
            # 档位按会话独立：切换到目标会话时应用它自己的档位
            try:
                self._sync_permission_for_session(self.agent)
            except Exception as exc:  # noqa: BLE001
                _log(f"permission sync on switch failed: {exc}")
            await self._push_snapshot()
            await self._push_permission_state()
        elif typ == "session.fork":
            self._ensure_agent()
            if self.sessions is None or not hasattr(self.sessions, "fork"):
                await self.send(error("protocol", "当前不支持会话分叉"))
                return True
            memory = getattr(getattr(self.agent, "core", None), "memory", None)
            full = ((memory.history_full() if hasattr(memory, "history_full")
                     else list(memory.history())) if memory is not None else [])
            total = len(full)
            if total == 0:
                await self.send(error("protocol", "当前会话还没有聊天记录，先聊一句再分叉吧"))
                return True
            raw_index = cmd.get("index")
            if raw_index is None or raw_index == "":
                upto = total
            else:
                try:
                    idx_val = int(raw_index)
                except (TypeError, ValueError):
                    idx_val = total - 1
                upto = max(1, min(total, idx_val + 1))
            cur_name = str(getattr(self.sessions.current, "name", "") or "会话")
            parent_sid = self._session_id()
            try:
                await self.sessions.fork(
                    parent_sid, upto,
                    name=str(cmd.get("name", "") or f"{cur_name} · 分支"),
                    switch=True)
            except ValueError as exc:
                await self.send(error("protocol", str(exc)))
                return True
            self.agent = self.sessions.current_agent()
            if hasattr(self, "_sync_permission_for_session"):
                self._sync_permission_for_session(self.agent)
            await self._push_snapshot()
            if hasattr(self, "_push_permission_state"):
                await self._push_permission_state()
            fork_input = str(cmd.get("input", "") or "").strip()
            if fork_input:
                await self.start_task(task_id, run_id, fork_input)
            return True
        elif typ == "session.rename":
            ok = self.sessions.rename(str(cmd.get("session_id", "")),
                                      str(cmd.get("name", "")))
            if not ok:
                await self.send(error("protocol", "会话名称不能为空"))
            await self._push_snapshot()
        elif typ == "session.set_mode":
            self._ensure_agent()
            from yoai.agent_modes import AGENT_MODES
            mode = str(cmd.get("mode", "")).strip().lower()
            if mode not in AGENT_MODES:
                await self.send(error("protocol", f"未知工作模式: {mode}"))
            elif self._set_agent_mode(mode):
                await self._push_snapshot()
                await self._push_permission_state()
            else:
                await self.send(error("protocol", "切换工作模式失败：没有活动会话"))
        elif typ == "session.delete":
            self._ensure_agent()
            previous = self._session_id()
            self.sessions.delete(str(cmd.get("session_id", "")))
            if self.sessions.current is None:
                self.sessions.create("新会话")
            if self._session_id() != previous:
                self.agent = self.sessions.current_agent()
                self._sync_permission_for_session()
            await self._push_snapshot()
            await self._push_permission_state()
        elif typ == "chat.state":
            self._ensure_agent()
            await self._push_chat_state()
        elif typ == "chat.history":
            self._ensure_agent()
            state = self._chat_state()
            state["history_target"] = str(cmd.get("target", ""))
            state["history"] = self._chat_history(str(cmd.get("target", "")))
            await self.send(state)
        elif typ == "chat.send":
            self._ensure_agent()
            target = str(cmd.get("target", ""))
            text = str(cmd.get("text", ""))
            if target and text:
                prev = self.chat_tasks.get(target)
                if prev is not None and not prev.done():
                    await self.send(chat_msg(
                        target=target, sender="system", name="系统",
                        content="上一条消息仍在投递，请稍候", own=False))
                else:
                    await self.send(chat_msg(
                        target=target, sender="user", name="我",
                        content=text, own=True))
                    self.chat_tasks[target] = asyncio.create_task(
                        self._chat_send(target, text))
        elif typ in ("chat.task.create", "chat.task.cancel", "chat.task.retry", "chat.file.open"):
            self._ensure_agent()
            await self._handle_chat_task(typ, cmd)
        elif typ in ("chat.new_group", "chat.add_member", "chat.add_external", "chat.group_remove",
                     "chat.rename", "chat.delete", "chat.clear_history", "chat.open_external"):
            self._ensure_agent()
            await self._handle_chat_admin(typ, cmd)
        elif typ in ("chat.agent_save", "chat.agent_delete", "chat.agent_test",
                     "chat.agent_toggle", "chat.builtins_restore", "chat.agent_rename"):
            self._ensure_agent()
            await self._handle_chat_agents(typ, cmd)
        elif typ == "archive.get":
            self._ensure_agent()
            await self.send(self._archive_state())
        elif typ == "permission.get":
            self._ensure_agent()
            await self._push_permission_state()
        elif typ == "permission.set":
            self._ensure_agent()
            if self.scheduler is not None and self.scheduler.is_session(self._session_id()):
                await self.send(error("protocol", "定时任务会话的权限固定为无人值守白名单，不能修改"))
                await self._push_permission_state()
                return True
            if getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(self._session_id()):
                await self.send(error("protocol", "业务任务会话的权限固定为无人值守白名单，不能修改"))
                await self._push_permission_state()
                return True
            level = str(cmd.get("level", "")).strip().lower()
            from yoai.bootstrap import PERMISSION_LEVELS, apply_permission_level
            from yoai.user_config import UserConfig
            if level not in PERMISSION_LEVELS:
                await self.send(error("protocol", f"未知权限档位: {level}"))
            else:
                policy = getattr(getattr(self.agent, "core", None), "policy", None)
                # SessionManager 的 agent_kwargs 里 policy 是所有会话共享的引用——
                # 必须先复制，否则改当前会话会污染模板、新会话继承旧档位。
                if policy is not None:
                    import copy as _copy
                    policy = _copy.copy(policy)
                    self.agent.core.policy = policy
                    executor = getattr(self.agent.core, "executor", None)
                    if executor is not None:
                        executor.policy = policy
                err = apply_permission_level(policy, level) if policy is not None else "agent 无策略对象"
                if err:
                    await self.send(error("protocol", err))
                else:
                    from yoai.user_config import UserConfig
                    cfg = UserConfig(runtime_data_dir())
                    sid = self._session_id()
                    # 只改当前会话；全局默认不变（新会话仍沿用原默认）
                    cfg.set_permission(sid, level)
                    await self._push_permission_state()
        elif typ == "permission.set_default":
            level = str(cmd.get("level", "")).strip().lower()
            from yoai.bootstrap import PERMISSION_LEVELS
            from yoai.user_config import UserConfig
            if level not in PERMISSION_LEVELS:
                await self.send(error("protocol", f"未知权限档位: {level}"))
            else:
                # 只改新会话初始档位，不改当前已有会话的档位
                UserConfig(runtime_data_dir()).set_permission("", level)
                await self._push_permission_state()
        elif typ == "host_write.set":
            # 「放开写入」独立开关：按会话独立持久化，开启后 file_* 支持宿主机盘符绝对路径直通。
            self._ensure_agent()
            if self.scheduler is not None and self.scheduler.is_session(self._session_id()):
                await self.send(error("protocol", "定时任务会话固定沙盒边界，不能开启放开写入"))
                await self._push_permission_state()
                return True
            if getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(self._session_id()):
                await self.send(error("protocol", "业务任务会话固定沙盒边界，不能开启放开写入"))
                await self._push_permission_state()
                return True
            from yoai.user_config import UserConfig
            enabled = bool(cmd.get("enabled", False))
            sid = self._session_id()
            if not sid:
                await self.send(error("protocol", "当前没有有效会话，无法设置放开写入开关"))
                return True
            UserConfig(runtime_data_dir()).set_host_write(sid, enabled)
            setter = getattr(self.agent, "set_host_write_enabled", None)
            if callable(setter):
                setter(enabled)
            await self._push_permission_state()
        elif typ == "project.create":
            # 建项目（绑定宿主机文件夹）+ 在该项目内建一条项目模式会话。
            # 聊天模式会话不受影响；已有会话不自动归类。
            self._ensure_agent()
            from yoai.project import ProjectError
            try:
                proj = self.projects.create(
                    str(cmd.get("name", "")), str(cmd.get("path", "")))
            except ProjectError as exc:
                await self.send(error("project", str(exc)))
            else:
                sess = self.sessions.create(
                    str(cmd.get("session_name", "")) or f"{proj.name} · 会话",
                    mode="project", project_id=proj.id)
                self.agent = self.sessions.current_agent()
                self._sync_permission_for_session(self.agent)
                await self._push_snapshot()
                await self._push_permission_state()
        elif typ in ("project.list", "project.state"):
            self._ensure_agent()
            await self._push_snapshot()
        elif typ == "project.delete":
            self._ensure_agent()
            # 只删项目定义，不删项目内的会话（它们退回聊天模式语义，历史保留）。
            pid = str(cmd.get("project_id", ""))
            self.projects.delete(pid)
            for sess in self.sessions.list_sessions():
                if getattr(sess, "project_id", "") == pid:
                    sess.project_id = ""
                    sess.mode = "chat"
            self.sessions._save_index()
            self._agents_clear()
            self.agent = self.sessions.current_agent() if self.sessions.current() else None
            await self._push_snapshot()
        elif typ == "session.move":
            self._ensure_agent()
            sid = str(cmd.get("session_id", ""))
            pid = str(cmd.get("project_id", ""))
            session = self.sessions.get(sid)
            if not session or not pid or self.projects.get(pid) is None:
                await self.send(error("project", "会话或目标项目不存在"))
            elif any(not t.done() for t in self.tasks.values()):
                await self.send(error("project", "请等当前任务结束后再移动会话"))
            elif self.scheduler is not None and self.scheduler.is_session(sid):
                await self.send(error("project", "定时任务专用会话不能移入项目"))
            elif getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(sid):
                await self.send(error("project", "业务任务专用会话不能移入项目"))
            elif (getattr(self, "channel_host", None) is not None
                  and self.channel_host.is_session(sid)):
                await self.send(error("project", "消息通道会话不能移入项目"))
            elif session.project_id != pid or session.mode != "project":
                # 保持会话 ID 和历史库不变；仅失效此会话的工作目录、工具与记忆绑定。
                old = session.mode, session.project_id
                cached = self.sessions._agents.pop(sid, None)
                session.mode, session.project_id = "project", pid
                try:
                    if session is self.sessions.current:
                        agent = self.sessions.current_agent()
                        self._sync_permission_for_session(agent)
                        self.agent = agent
                    else:
                        self.sessions._save_index()
                except Exception as exc:
                    session.mode, session.project_id = old
                    self.sessions._agents.pop(sid, None)
                    if cached is not None:
                        self.sessions._agents[sid] = cached
                    self.sessions._save_index()
                    await self.send(error("project", f"移动会话失败：{exc}"))
            await self._push_snapshot()
            await self._push_permission_state()
        elif typ == "session.new_in_project":
            # 在项目内新建会话（项目模式下复用项目工具，记忆按项目隔离）
            self._ensure_agent()
            pid = str(cmd.get("project_id", ""))
            if self.projects.get(pid) is None:
                await self.send(error("project", f"项目不存在：{pid}"))
            else:
                sess = self.sessions.create(
                    str(cmd.get("name", "")) or "新会话", mode="project", project_id=pid)
                self.agent = self.sessions.current_agent()
                self._sync_permission_for_session(self.agent)
                await self._push_snapshot()
                await self._push_permission_state()
        elif typ == "browser.open":
            # 内嵌 iframe 被站点 X-Frame-Options 拒绝时的兜底：只放 http/https，
            # 复用标准库 webbrowser，不给 shell 能力、不回显 key。
            from urllib.parse import urlparse
            url = str(cmd.get("url", "")).strip()
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                await self.send(error("browser", "只支持 http/https 网址"))
            else:
                import webbrowser
                try:
                    webbrowser.open(url)
                    await self.send(browser_opened(url=url))
                except Exception as exc:  # noqa: BLE001
                    await self.send(error("browser", f"打开系统浏览器失败：{type(exc).__name__}: {exc}"))
        else:
            return None
        return True
