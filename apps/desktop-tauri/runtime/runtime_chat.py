"""Desktop runtime 斜杠指令与聊天管理命令。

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


class RuntimeChatMixin:
    # ---- 斜杠指令 ----
    async def _run_slash_command(self, task_id: str, run_id: str,
                                 parsed: tuple[str, str], raw: str) -> None:
        """执行 /help /compact /clear /new /model /permission /status /memory。

        指令不进入对话历史、不触发模型调用（/compact 的摘要模型除外），
        结果以普通 final 文本回复，随后刷新快照。"""
        from yoai.commands import COMMANDS, help_text

        name, arg = parsed
        self._active_task_id, self._active_run_id = task_id, run_id
        self.seq.reset_run(task_id, run_id)
        await self.send(status(task_id, run_id, self.seq.for_run(task_id, run_id), "running"))
        known = {c["name"] for c in COMMANDS}
        reply = ""
        push_snapshot = False
        push_permission = False
        try:
            if name not in known:
                reply = f"未知指令 /{name}。\n\n{help_text()}"
            elif name == "help":
                reply = help_text()
            elif name == "compact":
                result = await self.agent.compact_now(arg) if hasattr(self.agent, "compact_now") else {
                    "ok": False, "error": "当前版本不支持手工压缩"}
                if result.get("ok"):
                    preview = str(result.get("summary", ""))[:400]
                    reply = (
                        f"已压缩上下文：{result.get('compacted_messages', 0)} 条消息 / "
                        f"{result.get('compacted_chars', 0)} 字 → 摘要 {result.get('summary_chars', 0)} 字，"
                        f"当前上下文 {result.get('context_chars_after', 0)} 字。\n\n摘要预览：\n{preview}"
                    )
                    push_snapshot = True
                else:
                    reply = str(result.get("error") or "压缩失败")
            elif name == "clear":
                memory = getattr(getattr(self.agent, "core", None), "memory", None)
                if self.actions is None or memory is None:
                    reply = "消息动作尚未初始化，无法清空"
                else:
                    full = (memory.history_full() if hasattr(memory, "history_full")
                            else list(memory.history()))
                    self.actions.add_clear(self._session_id(), len(full))
                    reply = f"已清空当前会话上下文（{len(full)} 条原始历史上隐藏，仍可审计）。"
                    push_snapshot = True
            elif name == "new":
                self.sessions.create(arg or "新会话")
                self.agent = self.sessions.current_agent()
                self._sync_permission_for_session(self.agent)
                reply = f"已新建会话「{self.sessions.current.name}」。"
                push_snapshot = True
            elif name == "fork":
                memory = getattr(getattr(self.agent, "core", None), "memory", None)
                full = (memory.history_full() if hasattr(memory, "history_full")
                        else list(memory.history())) if memory is not None else []
                if not full or not hasattr(self.sessions, "fork"):
                    reply = "当前会话还没有聊天记录，先聊一句再分叉吧。" if not full else "当前不支持分叉。"
                else:
                    old_name = str(getattr(self.sessions.current, "name", "") or "会话")
                    new_sess = await self.sessions.fork(
                        self._session_id(), len(full), name=f"{old_name} · 分支", switch=True)
                    self.agent = self.sessions.current_agent()
                    if hasattr(self, "_sync_permission_for_session"):
                        self._sync_permission_for_session(self.agent)
                    push_snapshot = True
                    push_permission = True
                    if arg:
                        # 带新思路指令：切到新分支后直接以本 run 开跑
                        await self.start_task(task_id, run_id, arg)
                        return
                    reply = (f"已从「{old_name}」分叉到新会话「{new_sess.name}」："
                             f"{len(full)} 条原始记录与当前上下文摘要已带过来，"
                             f"左侧列表可随时切回原对话。")
            elif name == "sidechat":
                if hasattr(self, "_sidechat_ensure_open"):
                    await self._sidechat_ensure_open()
                    await self._sidechat_push()
                    reply = "已打开右侧「临时对话」面板：带着当前背景独立速问，默认只读、不占任务栏、关闭即销毁。"
                else:
                    reply = "当前环境不支持临时对话。"
            elif name == "model":
                if not arg:
                    lines = [f"当前模型：{self.model_id}（{self._model_name()}）", "可用模型："]
                    for key, label in self.model_options.items():
                        lines.append(f"  {key}  —  {label}")
                    lines.append("切换：/model <模型 ID>")
                    reply = "\n".join(lines)
                elif arg not in self.model_options:
                    reply = f"未找到模型 {arg}。可用：{', '.join(self.model_options)}"
                elif arg == self.model_id:
                    reply = f"当前已是 {arg}。"
                else:
                    await self._select_model(arg)
                    reply = f"已切换模型到 {arg}（{self._model_name()}）。"
                    push_snapshot = True
            elif name == "permission":
                from yoai.bootstrap import PERMISSION_LEVELS, apply_permission_level, permission_level_of
                from yoai.user_config import UserConfig
                policy = getattr(getattr(self.agent, "core", None), "policy", None)
                cur = permission_level_of(policy) if policy is not None else "smart"
                if not arg:
                    reply = ("当前权限档位：" + cur + "\n"
                             "可切换：readonly（只读）/ smart（智能）/ manual（手批）/ full（完全访问）\n"
                             "用法：/permission <档位>")
                elif self.scheduler is not None and self.scheduler.is_session(self._session_id()):
                    reply = "定时任务会话的权限固定为无人值守白名单，不能修改。"
                elif getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(self._session_id()):
                    reply = "业务任务会话的权限按步骤固定为无人值守白名单，不能修改。"
                elif arg not in PERMISSION_LEVELS:
                    reply = f"未知权限档位 {arg}。可选：readonly / smart / manual / full"
                elif policy is not None:
                    import copy as _copy
                    policy = _copy.copy(policy)
                    self.agent.core.policy = policy
                    executor = getattr(self.agent.core, "executor", None)
                    if executor is not None:
                        executor.policy = policy
                    err = apply_permission_level(policy, arg)
                    if err:
                        reply = f"切换失败：{err}"
                    else:
                        UserConfig(runtime_data_dir()).set_permission(self._session_id(), arg)
                        reply = f"已切换权限档位到 {arg}。"
                        push_permission = True
                else:
                    reply = "当前 agent 没有可调整的策略对象"
            elif name in ("plan", "goal", "mode"):
                from yoai.agent_modes import AGENT_MODES, MODE_INFO
                cur = self._current_agent_mode()
                target = ""
                if name in ("plan", "goal"):
                    off = arg.strip().lower() in ("off", "normal", "close", "exit", "退出", "关闭")
                    target = "normal" if off else name
                else:
                    if not arg:
                        lines = [f"当前工作模式：{cur}（{MODE_INFO[cur]['label']}）", "可用模式："]
                        for m in AGENT_MODES:
                            lines.append(f"  {m}  —  {MODE_INFO[m]['desc']}")
                        reply = "\n".join(lines)
                    elif arg.strip().lower() not in AGENT_MODES:
                        reply = f"未知模式 {arg}。可选：normal / plan / goal"
                    else:
                        target = arg.strip().lower()
                if target:
                    if self._set_agent_mode(target):
                        info = MODE_INFO[target]
                        reply = f"已切换到 {info['label']} 模式（{target}）。{info['desc']}。"
                        if target == "plan":
                            reply += "\nPlan 模式下权限已临时锁定为只读，输入任务开始调研规划；/plan off 退出。"
                        elif target == "goal":
                            reply += "\nGoal 模式下会持续推进目标并自动提高迭代上限；/goal off 退出。"
                        push_snapshot = True
                        push_permission = True
                    else:
                        reply = "切换模式失败：当前没有活动会话"
            elif name == "status":
                from yoai.bootstrap import permission_level_of
                memory = getattr(getattr(self.agent, "core", None), "memory", None)
                stats = (memory.context_stats() if hasattr(memory, "context_stats")
                         else {"messages": len(memory.history()) if memory is not None else 0,
                               "chars": 0, "summaries": 0})
                cur = self.sessions.current if self.sessions is not None else None
                policy = getattr(getattr(self.agent, "core", None), "policy", None)
                level = permission_level_of(policy) if policy is not None else "smart"
                max_chars = int(getattr(self.agent, "_context_max_chars", 0) or 0)
                max_tokens = int(getattr(self.agent, "_context_max_tokens", 0) or 0)
                compact_on = getattr(self.agent, "_compaction_policy", None) is not None
                window = int(getattr(self.agent, "_context_window_tokens", 0) or 0)
                budget_src = str(getattr(self.agent, "_context_budget_source", "") or "default")
                keep_recent = int(getattr(policy, "keep_recent_rounds", 3) or 3)
                from yoai.agent_modes import MODE_INFO
                cur_mode = self._current_agent_mode()
                lines = [
                    f"会话：{getattr(cur, 'name', '') or '（无）'}  [{self._session_id()}]",
                    f"模型：{self.model_id}（{self._model_name()}）· 窗口 {window or '未知'} tokens",
                    f"工作模式：{cur_mode}（{MODE_INFO[cur_mode]['label']}）",
                    f"权限：{level}",
                    f"上下文：{stats.get('messages', 0)} 条消息 / 约 {stats.get('chars', 0)} 字，"
                    f"已含摘要 {stats.get('summaries', 0)} 份",
                    f"自动压缩：{'开' if compact_on else '关'}（预算 {max_tokens or max_chars} "
                    f"{'tokens' if max_tokens else '字符'}，来源 {budget_src}，超过 85% 触发，保留最近 {keep_recent} 轮）",
                ]
                reply = "\n".join(lines)
            elif name == "memory":
                facts: dict[str, str] = {}
                goals: list[dict[str, Any]] = []
                try:
                    facts = {str(k): str(v) for k, v in self.agent.context.list_all().items()}
                except Exception:  # noqa: BLE001
                    pass
                try:
                    goals = [dict(g) for g in self.agent.goals.list_goals()]
                except Exception:  # noqa: BLE001
                    pass
                lines = ["已记住的事实："]
                if facts:
                    for k, v in list(facts.items())[:20]:
                        lines.append(f"  {k}：{v[:120]}")
                else:
                    lines.append("  （暂无）")
                lines.append("长期目标：")
                if goals:
                    for g in goals[:20]:
                        lines.append(f"  [{g.get('status', '')}] {g.get('title', '')}")
                else:
                    lines.append("  （暂无）")
                reply = "\n".join(lines)
        except Exception as exc:  # noqa: BLE001
            reply = f"指令执行失败：{type(exc).__name__}: {exc}"
        await self.send(final(task_id, run_id, self.seq.for_run(task_id, run_id), reply))
        await self.send(status(task_id, run_id, self.seq.for_run(task_id, run_id), "done"))
        if push_snapshot:
            await self._push_snapshot()
        if push_permission:
            await self._push_permission_state()

    async def _handle_chat_admin(self, typ: str, cmd: dict[str, Any]) -> None:
        """通讯页会话管理：建群/拉人/移出/改名/删除/清历史/打开外部智能体单聊。"""
        target = str(cmd.get("target", ""))
        prefix = self.EXTERNAL_PEER_PREFIX
        opened = ""
        ok, message = True, ""
        try:
            group = next((g for g in self.channel.groups() if g.id == target), None)
            if typ == "chat.new_group":
                name = str(cmd.get("name", "")).strip()
                if not name:
                    ok, message = False, "群名称不能为空"
                else:
                    members = cmd.get("members")
                    peer_ids = ([str(m) for m in members if str(m) in self.channel.peers]
                                if isinstance(members, list) else [])
                    opened = self.channel.create_group(name, peer_ids).id
            elif typ == "chat.open_external":
                ref = str(cmd.get("id") or cmd.get("name") or "")
                agent_id, adapter = self._find_agent_adapter(ref)
                if adapter is None:
                    ok, message = False, "未找到该外部智能体"
                elif not bool(getattr(adapter, "enabled", True)):
                    ok, message = False, "该外部智能体已停用，请先启用"
                else:
                    opened = self._register_external(agent_id)
                    if not opened:
                        ok, message = False, "打开单聊失败"
            elif typ in ("chat.add_member", "chat.add_external"):
                ref = str(cmd.get("peer_id") or cmd.get("id") or cmd.get("name") or "")
                if group is None:
                    ok, message = False, "请先选择一个群"
                elif not ref:
                    ok, message = False, "缺少成员"
                else:
                    pid = ref if ref in self.channel.peers else self._register_external(ref)
                    if not pid:
                        ok, message = False, "找不到该外部智能体"
                    elif not self.channel.add_member(group.id, pid):
                        ok, message = False, "该成员已在群里"
            elif typ == "chat.group_remove":
                peer_id = str(cmd.get("peer_id", ""))
                if group is None:
                    ok, message = False, "请先选择一个群"
                elif not self.channel.remove_member(group.id, peer_id):
                    ok, message = False, "该成员不在群里"
            elif typ == "chat.rename":
                name = str(cmd.get("name", "")).strip()
                if not name:
                    ok, message = False, "名称不能为空"
                elif group is not None:
                    if not self.channel.rename_group(target, name):
                        ok, message = False, "重命名失败"
                elif target in self.channel.peers and target.startswith(prefix):
                    agent_id = target[len(prefix):]
                    hub = getattr(self, "agent_hub", None)
                    if hub is None:
                        ok, message = False, "外部智能体模块未加载"
                    else:
                        from yoai.adapters import AgentConfigError
                        try:
                            if hub.store.get_custom(agent_id) is not None:
                                await asyncio.to_thread(hub.update_custom, agent_id, {"name": name})
                            else:
                                await asyncio.to_thread(hub.rename_builtin, agent_id, name)
                            self._sync_external_peers()
                        except AgentConfigError as exc:
                            ok, message = False, str(exc)
                else:
                    ok, message = False, "会话不存在"
            elif typ == "chat.delete":
                if not target:
                    ok, message = False, "缺少会话"
                else:
                    task = self.chat_tasks.pop(target, None)
                    if task is not None and not task.done():
                        task.cancel()
                    await self._cancel_target_comms_tasks(target)
                    kind = self.channel.delete_conversation(target)
                    if not kind:
                        ok, message = False, "会话不存在"
            elif typ == "chat.clear_history":
                if not target:
                    ok, message = False, "缺少会话"
                else:
                    count = self.channel.clear_history(target)
                    message = f"已清空 {count} 条消息"
        except Exception as exc:  # noqa: BLE001
            ok, message = False, f"{type(exc).__name__}: {exc}"
        if (not ok) or message:
            await self.send(chat_ack(command=typ, ok=ok,
                                     message=message or ("完成" if ok else "操作失败"),
                                     target=opened or target))
        await self._push_chat_state(opened_target=opened)

    async def _handle_chat_agents(self, typ: str, cmd: dict[str, Any]) -> None:
        """外部智能体管理：新建/编辑/删除/启停/测试/恢复内置。"""
        from yoai.adapters import AgentConfigError
        hub = getattr(self, "agent_hub", None)
        prefix = self.EXTERNAL_PEER_PREFIX
        aid = str(cmd.get("id") or "")
        ack_target = aid
        ok, message = True, ""
        if hub is None:
            ok, message = False, "外部智能体模块未加载"
        else:
            try:
                if typ == "chat.agent_save":
                    payload = {k: cmd[k] for k in ("name", "kind", "timeout_s", "enabled", "cli", "openai", "bridge")
                               if k in cmd}
                    if aid:
                        if hub.store.get_custom(aid) is None:
                            raise AgentConfigError("只能编辑自定义智能体（内置项请用重命名）")
                        item = await asyncio.to_thread(hub.update_custom, aid, payload)
                        message = f"已保存：{item['name']}"
                    else:
                        item = await asyncio.to_thread(hub.create_custom, payload)
                        ack_target = str(item["id"])
                        message = f"已新建：{item['name']}"
                    self._sync_external_peers()
                elif typ == "chat.agent_delete":
                    if not aid:
                        raise AgentConfigError("缺少要删除的智能体")
                    if hub.store.get_custom(aid) is not None:
                        name = (hub.store.get_custom(aid) or {}).get("name", aid)
                        self.channel.delete_conversation(f"{prefix}{aid}")
                        for group in self.channel.groups():
                            if f"{prefix}{aid}" in group.members:
                                self.channel.remove_member(group.id, f"{prefix}{aid}")
                        await asyncio.to_thread(hub.delete, aid)
                        message = f"已删除：{name}"
                    else:
                        await asyncio.to_thread(hub.delete, aid)
                        self._drop_external_peer(f"{prefix}{aid}", purge_history=False)
                        message = "已从列表移除（内置项可在「恢复内置」找回）"
                    self._sync_external_peers()
                elif typ == "chat.agent_test":
                    if not aid:
                        raise AgentConfigError("缺少要测试的智能体")
                    ok, message = await asyncio.to_thread(hub.test, aid)
                elif typ == "chat.agent_rename":
                    new_name = str(cmd.get("name", "")).strip()
                    if not aid:
                        raise AgentConfigError("缺少智能体")
                    if not new_name:
                        raise AgentConfigError("名称不能为空")
                    if hub.store.get_custom(aid) is not None:
                        await asyncio.to_thread(hub.update_custom, aid, {"name": new_name})
                    else:
                        await asyncio.to_thread(hub.rename_builtin, aid, new_name)
                    self._sync_external_peers()
                    message = f"已重命名为：{new_name}"
                elif typ == "chat.agent_toggle":
                    enabled = bool(cmd.get("enabled", True))
                    if not aid:
                        raise AgentConfigError("缺少智能体")
                    if hub.store.get_custom(aid) is not None:
                        await asyncio.to_thread(hub.update_custom, aid, {"enabled": enabled})
                    else:
                        await asyncio.to_thread(hub.set_builtin_enabled, aid, enabled)
                    self._sync_external_peers()
                    message = "已启用" if enabled else "已停用"
                elif typ == "chat.builtins_restore":
                    count = await asyncio.to_thread(hub.restore_builtins)
                    self._sync_external_peers()
                    message = f"已恢复 {count} 个内置智能体" if count else "没有需要恢复的内置智能体"
            except AgentConfigError as exc:
                ok, message = False, str(exc)
            except Exception as exc:  # noqa: BLE001
                ok, message = False, f"{type(exc).__name__}: {exc}"
        await self.send(chat_ack(command=typ, ok=ok,
                                 message=message or ("完成" if ok else "操作失败"),
                                 target=ack_target))
        await self._push_chat_state()
