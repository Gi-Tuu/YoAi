"""Desktop runtime 对话任务队列、执行循环与取消。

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
    snapshot, status, budget_notice,
    trial_report, trial_state, usage_state,
)
from runtime_helpers import (
    _HIGH_RISK_TOOLS,
    _append_run_usage,
    _claim_guard_enabled,
    _first_line,
    _gate_blocked_tools,
    _log,
    _looks_like_tool_error_preview,
    _task_timeout_s,
    _usage_snapshot,
    runtime_claim_guard_enabled,
    runtime_action_guard_enabled,
    runtime_data_dir,
    runtime_self_check_enabled,
    runtime_task_timeout_s,
    runtime_verify_repair_enabled,
    search_local,
)


class _LoopGuardStop(Exception):
    """防死循环保险丝触发：由 runtime 消费循环主动抛出，立即终止本轮任务（不喂回模型）。"""

    def __init__(self, tool_name: str, repeat: int) -> None:
        self.tool_name = str(tool_name or "tool")
        self.repeat = int(repeat)
        super().__init__(f"{self.tool_name} repeated {self.repeat} times with identical args")


def _tool_call_signature(tool_name: str, args: Any) -> str:
    """生成工具名 + 规范化参数的签名（键顺序无关，同一调用稳定同签名）。"""
    if not isinstance(args, (dict, list)):
        args = {} if args is None else str(args)
    try:
        arg_key = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        arg_key = repr(args)
    return f"{tool_name}:{arg_key}"


class RuntimeTaskMixin:
    # ---- 任务执行 ----
    _MAX_TASK_QUEUE = 20

    async def _persist_ui_error(self, session_id: str, err_msg: str) -> None:
        """把网关/模型报错持久化为「仅 UI 可见」的 assistant 行，供重启后历史回放。

        - 模型侧：立即写 context_cleanup 隐藏记录，Core memory.history() 不会读到它；
        - UI 侧：ui_history_with_indices() 忽略该类隐藏记录，重启后仍能显示报错气泡。
        旁路操作，任何失败只记日志，不影响任务失败状态回报。
        """
        try:
            if not session_id:
                return
            text = str(err_msg or "").strip()
            if not text:
                return
            from yoai.conversation_actions import CONTEXT_CLEANUP_NOTE_PREFIX
            from yoai.models.fail_closed import is_gateway_error_text
            from yai_core.types import ChatMessage

            display = text if is_gateway_error_text(text) else f"[模型网关错误] {text}"
            agent = None
            agent_for = getattr(getattr(self, "sessions", None), "agent_for", None)
            if callable(agent_for):
                try:
                    agent = agent_for(session_id)
                except Exception:  # noqa: BLE001
                    agent = None
            if agent is None:
                agent = getattr(self, "agent", None)
            mem = getattr(getattr(agent, "core", None), "memory", None)
            note = CONTEXT_CLEANUP_NOTE_PREFIX + " hide gateway error (ui kept)"

            target = mem
            for _ in range(4):
                if target is None or hasattr(target, "append_ui_only_message"):
                    break
                nxt = (getattr(target, "_inner", None) or getattr(target, "_memory", None)
                       or getattr(target, "_wrapped", None))
                if nxt is target:
                    break
                target = nxt

            if target is not None and hasattr(target, "append_ui_only_message"):
                full = target.history_full()
                last = full[-1] if full else None
                last_text = str(getattr(last, "content", "") or "") if last is not None else ""
                if (last is not None and getattr(last, "role", "") == "assistant"
                        and is_gateway_error_text(last_text)):
                    target.ensure_model_hidden(len(full) - 1, note=note)
                    return
                await target.append_ui_only_message(
                    ChatMessage(role="assistant", content=display), note=note)
                return

            # 兜底：未包装成 ConversationMemory 时直接写底层 store 并用 actions 隐藏
            store = getattr(target, "_store", target) if target is not None else None
            actions = getattr(self, "actions", None)
            if store is None or actions is None:
                return
            await store.append_history(ChatMessage(role="assistant", content=display))
            full = store.history()
            idx = len(full) - 1
            from yoai.conversation_actions import content_hash
            actions.add(session_id=session_id, kind="retract", hide_from=idx,
                        hide_until=idx + 1, text_hash=content_hash(display), note=note)
        except Exception as exc:  # noqa: BLE001
            _log(f"persist ui error failed: {exc}")

    def _persist_task_queue(self) -> None:
        """把当前排队中的消息写盘（失败只记日志，不影响对话）。"""
        store = getattr(self, "_queue_store", None)
        if store is None:
            return
        try:
            store.save([
                {"task_id": tid, "run_id": rid, "input": inp, "session_id": sid}
                for tid, rid, inp, sid in self.task_queue
            ])
        except Exception as exc:  # noqa: BLE001
            _log(f"task queue persist failed: {exc}")

    def _queue_session_id(self) -> str:
        try:
            return self._session_id()
        except Exception:  # noqa: BLE001
            return ""

    async def _switch_for_queued(self, session_id: str) -> None:
        """排队任务属于发它时的会话：出队时若已切到别的会话，先切回原会话再执行。"""
        if not session_id or self.sessions is None:
            return
        current = getattr(self.sessions, "current", None)
        if current is not None and str(getattr(current, "id", "")) == session_id:
            return
        if self.sessions.get(session_id) is None:
            return
        try:
            self.sessions.switch(session_id)
            self.agent = self.sessions.current_agent()
            self._sync_permission_for_session(self.agent)
            await self._push_snapshot()
            await self._push_permission_state()
        except Exception as exc:  # noqa: BLE001
            _log(f"queued session switch failed: {exc}")

    async def _restore_task_queue(self) -> None:
        """启动时恢复上次退出/崩溃前还没跑到的排队消息，并继续串行消费。"""
        store = getattr(self, "_queue_store", None)
        if store is None or self.task_queue:
            return
        try:
            rows = store.load()
        except Exception as exc:  # noqa: BLE001
            _log(f"task queue restore failed: {exc}")
            return
        restored: list[tuple[str, str, str, str]] = []
        for row in rows:
            session_id = str(row.get("session_id") or "")
            if session_id and self.sessions is not None and self.sessions.get(session_id) is None:
                continue  # 原会话已删除：丢弃
            restored.append((str(row["task_id"]), str(row["run_id"]),
                             str(row["input"]), session_id))
        if not restored:
            store.clear()
            return
        self.task_queue.extend(restored)
        self._persist_task_queue()
        for task_id, run_id, _text, _sid in restored:
            await self.send(status(task_id, run_id, 0, "queued"))
        if self._active_chat_run is None and not self._queue_pumping:
            asyncio.create_task(self._pump_task_queue())

    async def start_task(self, task_id: str, run_id: str, user_input: str) -> None:
        """入口：空闲就直接跑，否则排进对话队列，等当前轮结束后自动出队。"""
        if self._active_chat_run is not None or self._queue_pumping or self.task_queue:
            if len(self.task_queue) >= self._MAX_TASK_QUEUE:
                msg = (f"排队已满（最多 {self._MAX_TASK_QUEUE} 条），"
                       "请等前面的任务跑完或先取消几条再发")
                await self.send(error("runtime", msg, task_id=task_id, run_id=run_id))
                await self.send(status(task_id, run_id, -1, "failed", msg))
                return
            self.task_queue.append((task_id, run_id, user_input, self._queue_session_id()))
            self._persist_task_queue()
            await self.send(status(task_id, run_id, 0, "queued"))
            if self._active_chat_run is None and not self._queue_pumping:
                asyncio.create_task(self._pump_task_queue())
            return
        await self._start_task_now(task_id, run_id, user_input)
        if self._active_chat_run is None and self.task_queue and not self._queue_pumping:
            asyncio.create_task(self._pump_task_queue())

    async def _pump_task_queue(self) -> None:
        """串行消费对话队列：前一轮完全结束后才启动下一轮。"""
        if self._queue_pumping or self._active_chat_run is not None:
            return
        self._queue_pumping = True
        try:
            while self._active_chat_run is None and self.task_queue:
                task_id, run_id, user_input, session_id = self.task_queue.popleft()
                self._persist_task_queue()
                await self._switch_for_queued(session_id)
                await self._start_task_now(task_id, run_id, user_input)
        finally:
            self._queue_pumping = False

    async def _start_task_now(self, task_id: str, run_id: str, user_input: str) -> None:
        try:
            self._ensure_agent()
        except Exception as exc:  # noqa: BLE001
            await self.send(error("startup", f"{type(exc).__name__}: {exc}",
                                  task_id=task_id, run_id=run_id))
            await self.send(status(task_id, run_id, -1, "failed", str(exc)))
            return

        # 桌面任务完成/失败的推送通知需要知道这轮的任务内容
        ch_host = getattr(self, "channel_host", None)
        if ch_host is not None:
            try:
                ch_host.note_run_input(run_id, user_input)
            except Exception as exc:  # noqa: BLE001
                _log(f"channel note input failed: {exc}")

        if (self.scheduler is not None and self.scheduler.is_session(self._session_id())
                and self.scheduler.busy()):
            msg = "定时任务正在这个会话里运行，请稍后再发，或换到其他会话"
            await self.send(error("runtime", msg, task_id=task_id, run_id=run_id))
            await self.send(status(task_id, run_id, -1, "failed", msg))
            return
        if (getattr(self, "business", None) is not None and getattr(self, "business", None).is_session(self._session_id())
                and getattr(self, "business", None).busy()):
            msg = "业务任务正在这个会话里运行，请等待完成，或到其他会话继续对话"
            await self.send(error("runtime", msg, task_id=task_id, run_id=run_id))
            await self.send(status(task_id, run_id, -1, "failed", msg))
            return

        if self.inflight is not None:
            try:
                current = self.sessions.current if self.sessions is not None else None
                self.inflight.start(run_id, task_id=task_id, session_id=self._session_id(),
                                    session_name=getattr(current, "name", ""), user_input=user_input)
            except Exception as exc:  # noqa: BLE001
                _log(f"inflight start failed: {exc}")

        # 斜杠指令：不进对话历史、不调主模型，直接执行并返回文本
        from yoai.commands import parse_command
        parsed = parse_command(user_input)
        if parsed is not None:
            if self.inflight is not None:
                self.inflight.finish(run_id)
            await self._run_slash_command(task_id, run_id, parsed, user_input)
            return

        self._active_task_id, self._active_run_id = task_id, run_id
        self.seq.reset_run(task_id, run_id)
        self.stream_text[run_id] = ""
        await self.send(status(task_id, run_id, self.seq.for_run(task_id, run_id),
                               "running"))

        async def _run() -> None:
            run_started = time.monotonic()
            task_timeout = runtime_task_timeout_s()
            deadline = (run_started + task_timeout) if task_timeout > 0 else 0.0
            keep_inflight = False   # 被关应用 / 进程退出打断时保留记录，下次启动提示
            run_status = "failed"
            run_final_text = ""
            run_events: list[dict[str, Any]] = []
            run_model_calls = 0
            run_session_id = self._session_id()
            run_session_name = ""
            from yoai.models.call_ledger import (
                add_call_listener, remove_call_listener,
                current_ledger_path, current_purpose, current_run_id,
                current_session_id, summarize_run_calls,
            )
            _ledger_tok_run = current_run_id.set(run_id)
            _ledger_tok_sess = current_session_id.set(run_session_id)
            _ledger_tok_path = current_ledger_path.set(
                runtime_data_dir() / "runs" / "model_calls.jsonl"
            )
            # 预算与防死循环（2026-12-27）：默认不限硬停；超软预算只给 UI 发提醒（绝不进模型上下文）。
            _main_loop = asyncio.get_running_loop()
            try:
                from yoai.task_budget_policy import (
                    apply_budget_to_agent, load_policy,
                )
                apply_budget_to_agent(getattr(self, "agent", None), runtime_data_dir())
                _policy = load_policy(runtime_data_dir())
            except Exception:  # noqa: BLE001
                _policy = {}
            _soft_limit = int(_policy.get("task_budget_soft_limit", 200_000) or 0)
            guard_enabled = bool(_policy.get("task_loop_guard_enabled", True))
            guard_max_repeat = max(2, int(_policy.get("task_loop_guard_max_repeat", 6) or 6))
            loop_guard_state: dict[str, Any] = {"last": None, "streak": 0}
            _budget_state: dict[str, Any] = {"used": 0, "notified": False, "closed": False}
            self._budget_states = getattr(self, "_budget_states", {})
            self._budget_states[run_id] = _budget_state

            def _on_call_for_budget(row: dict[str, Any]) -> None:
                try:
                    if (_soft_limit <= 0 or _budget_state["notified"]
                            or _budget_state.get("closed")):
                        return
                    if str(row.get("run_id") or "") != run_id:
                        return
                    t = int(row.get("total_tokens") or 0)
                    if t <= 0:
                        t = (int(row.get("prompt_tokens") or 0)
                             + int(row.get("completion_tokens") or 0))
                    if t <= 0:
                        return
                    _budget_state["used"] = int(_budget_state["used"]) + t
                    if int(_budget_state["used"]) >= _soft_limit:
                        _budget_state["notified"] = True
                        used_snap = int(_budget_state["used"])
                        limit_snap = _soft_limit

                        def _emit_notice(u: int = used_snap, s: int = limit_snap) -> None:
                            try:
                                asyncio.create_task(
                                    self._send_budget_notice_safe(task_id, run_id, u, s))
                            except Exception:  # noqa: BLE001
                                pass

                        _main_loop.call_soon_threadsafe(_emit_notice)
                except Exception:  # noqa: BLE001
                    pass

            add_call_listener(_on_call_for_budget)
            try:
                if self.sessions is not None and self.sessions.current is not None:
                    run_session_name = str(getattr(self.sessions.current, "name", "") or "")
            except Exception:  # noqa: BLE001
                run_session_name = ""
            tool_timing: dict[str, Any] = {"starts": {}, "duration_ms": 0, "failures": 0}
            usage_start = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
            usage_provider: Any = None
            self._run_tools = getattr(self, "_run_tools", {})
            self._run_tools.setdefault(run_id, [])
            self._run_shell_cmds = getattr(self, "_run_shell_cmds", {})
            self._run_shell_cmds.setdefault(run_id, [])

            def _save_checkpoint(reason: str, err: str) -> None:
                if getattr(self, "checkpoints", None) is None:
                    return
                try:
                    current = self.sessions.current if self.sessions is not None else None
                    self.checkpoints.save(
                        run_id=run_id, task_id=task_id,
                        session_id=self._session_id(),
                        session_name=getattr(current, "name", ""),
                        input=user_input, reason=reason, error=err,
                        tools=self._run_tools.get(run_id, []),
                        partial_text=self.stream_text.get(run_id, ""),
                    )
                except Exception as exc:  # noqa: BLE001
                    _log(f"checkpoint save failed: {exc}")
            # 让文件操作记录带上本轮 run_id（产物/改动卡片按轮次分组）
            ctx = getattr(self.agent, "change_context", None)
            if isinstance(ctx, dict):
                ctx["run_id"] = run_id
            evidence_meta: dict[str, Any] = {}
            try:
                from yoai.evidence import ExecutionEvidenceCollector
                collector = (ExecutionEvidenceCollector()
                             if self.evidence_store is not None else None)
            except Exception:  # noqa: BLE001
                collector = None
            try:
                # 证据元数据（旧端主窗口 evidence_meta 语义）
                try:
                    from yoai.evolution.fingerprint import fingerprint
                    fp = fingerprint(user_input)
                    evidence_meta = {
                        "session_id": self.sessions.current.id if self.sessions.current else "",
                        "task_fingerprint": fp.key,
                        "fingerprint_tags": fp.tags,
                        "sample_class": "evolution",
                        "expert_id": None,
                        "parent_id": None,
                        "model_provider": getattr(self.agent, "model", None),
                    }
                except Exception:  # noqa: BLE001
                    evidence_meta = {}

                trial_for_task = self._trial_for_task(user_input)
                if trial_for_task and evidence_meta:
                    evidence_meta.update({
                        "sample_class": "trial",
                        "expert_id": trial_for_task.node_id,
                        "parent_id": trial_for_task.parent_id,
                        "trial_id": trial_for_task.id,
                        "trial_role": "child",
                    })

                # 本轮用的 agent：门控记录挂在它身上，收尾时要取出来
                agent = self.agent
                # 工作模式（Plan/Goal）落策略与迭代上限；模式提示只加给模型输入
                try:
                    self._apply_agent_mode(agent)
                except Exception as exc:  # noqa: BLE001
                    _log(f"apply agent mode failed: {exc}")
                run_input = self._mode_prompt_input(agent, user_input)
                usage_provider = getattr(agent, "model", None)
                usage_start = _usage_snapshot(usage_provider)

                kb_before: set[str] | None = None
                core_error: dict[str, Any] = {}

                async def _iter_with_write_policy(text_in: str, write_policy: Any):
                    """在同一 task 上下文里透传历史落库策略给 ConversationMemory.append_history。"""
                    from yoai.history_persistence import current_write_policy
                    tok = current_write_policy.set(write_policy)
                    try:
                        async for ev in agent.astream(text_in):
                            yield ev
                    finally:
                        try:
                            current_write_policy.reset(tok)
                        except Exception:  # noqa: BLE001
                            pass

                sent_changes: set[str] = set()

                async def push_changes() -> bool:
                    store = self.file_changes
                    sid = run_session_id
                    if store is None or not sid:
                        return False
                    sent = False
                    try:
                        records = await asyncio.to_thread(store.load, session_id=sid)
                        for rec in reversed(records):
                            if rec.get("run_id") != run_id or rec["id"] in sent_changes:
                                continue
                            await self.send(file_changed(
                                task_id, run_id, self.seq.for_run(task_id, run_id),
                                record=store._public(rec)))
                            sent_changes.add(rec["id"])
                            sent = True
                    except Exception as exc:  # noqa: BLE001
                        _log(f"file.changed push failed: {exc}")
                    return sent

                async def _consume_impl(text_in: str, write_policy: Any = None, forward_delta: bool = True) -> tuple[int, str, dict[str, Any], int]:
                    """跑一轮对话，返回 (工具收据数, 最终文本, DONE 事件数据, DONE 的 seq)。"""
                    from yoai.security import audit_security
                    receipts = 0
                    text_out = ""
                    done_data: dict[str, Any] = {}
                    done_seq = self.seq.for_run(task_id, run_id)
                    nonlocal kb_before
                    core_error.clear()
                    async for ev in _iter_with_write_policy(text_in, write_policy):
                        name = getattr(ev.type, "value", str(ev.type))
                        data = dict(getattr(ev, "data", {}) or {})
                        seq = self.seq.for_run(task_id, run_id)
                        if name not in ("delta", "thinking", "done") and len(run_events) < 120:
                            from yoai.run_trace_store import trim_event_data
                            run_events.append({
                                "seq": seq, "name": name,
                                "data": trim_event_data(data), "at": int(time.time() * 1000),
                            })
                        if name == "error":
                            core_error.update(data)
                        if name == "tool_call":
                            tool_name = str(data.get("tool") or data.get("name")
                                            or data.get("tool_name") or "")
                            if guard_enabled and tool_name:
                                _sig = _tool_call_signature(
                                    tool_name,
                                    data.get("arguments") if isinstance(data.get("arguments"), dict)
                                    else (data.get("args") if isinstance(data.get("args"), dict) else {}),
                                )
                                if _sig == loop_guard_state["last"]:
                                    loop_guard_state["streak"] = int(loop_guard_state["streak"]) + 1
                                else:
                                    loop_guard_state["last"] = _sig
                                    loop_guard_state["streak"] = 1
                                if int(loop_guard_state["streak"]) >= guard_max_repeat:
                                    raise _LoopGuardStop(tool_name, int(loop_guard_state["streak"]))
                            if tool_name == "kb_remember" and kb_before is None:
                                try:
                                    kb_before = {e["id"] for e in self.knowledge.list_entries()}
                                except Exception:
                                    _log("knowledge baseline unavailable")
                            if tool_name:
                                self._run_tools.setdefault(run_id, []).append(tool_name)
                                tool_timing["starts"].setdefault(tool_name, []).append(time.monotonic())
                            if tool_name == "shell_run":
                                sh_args = data.get("arguments") or data.get("args") or {}
                                sh_cmd = str(sh_args.get("command") or "") if isinstance(sh_args, dict) else ""
                                self._run_shell_cmds.setdefault(run_id, []).append(sh_cmd)
                            audit_security(runtime_data_dir(), "tool_call",
                                           task_id=task_id, run_id=run_id,
                                           tool=tool_name,
                                           args=data.get("arguments") or data.get("args") or {})
                        if name == "tool_result":
                            receipts += 1
                            result_tool = str(data.get("tool") or data.get("name") or data.get("tool_name") or "")
                            result_status = str(data.get("status") or "").strip().lower()
                            raw_ok = data.get("ok")
                            if not result_status and raw_ok is True:
                                result_status = "ok"
                            elif not result_status and raw_ok is False:
                                result_status = "error"
                            starts = tool_timing["starts"].get(result_tool)
                            if starts:
                                started_at = starts.pop(0)
                                tool_timing["duration_ms"] += max(
                                    0, int((time.monotonic() - started_at) * 1000))
                            failed_by_status = result_status not in {
                                "", "ok", "success", "done", "completed",
                                "succeeded", "cached",
                            }
                            failed_by_preview = False
                            if not failed_by_status and raw_ok is not False:
                                failed_by_preview = _looks_like_tool_error_preview(
                                    result_tool, data.get("preview") or data.get("error")
                                )
                            if failed_by_status or failed_by_preview:
                                tool_timing["failures"] += 1
                                if failed_by_preview:
                                    tool_timing["business_failures"] = (
                                        int(tool_timing.get("business_failures", 0)) + 1
                                    )
                            audit_security(runtime_data_dir(), "tool_result",
                                           task_id=task_id, run_id=run_id,
                                           tool=result_tool,
                                           status=result_status)
                        if collector is not None:
                            collector.observe(ev)
                        if name == "delta":
                            self.stream_text[run_id] = (
                                self.stream_text.get(run_id, "") + str(data.get("text", "")))
                        if name == "thinking":
                            self.think_buffer[run_id] = (
                                self.think_buffer.get(run_id, "") + str(data.get("text", "")))
                        if name == "done":
                            done_data = data
                            done_seq = seq
                            text_out = str(data.get("final_text", ""))
                        elif name == "delta" and not forward_delta:
                            # 自检/护栏追问的流式片段不混入主回答气泡，统一在 final 下发合并结果。
                            pass
                        else:
                            await self.send(event(task_id, run_id, seq, name, data))
                            if name == "tool_result" and result_tool in (
                                "proj_write", "proj_patch", "patch_text", "revert_file_change",
                            ):
                                await push_changes()
                    if done_data and not text_out.strip():
                        # final 空但流式有内容（异常收尾/网关差异）→ 流式兜底
                        text_out = self.stream_text.get(run_id, "")
                    return receipts, text_out, done_data, done_seq

                async def _consume(
                    text_in: str, purpose: str = "main_loop", forward_delta: bool = True
                ) -> tuple[int, str, dict[str, Any], int]:
                    from yoai.history_persistence import HistoryWritePolicy
                    wp = (
                        HistoryWritePolicy(user_override=user_input)
                        if purpose == "main_loop"
                        else HistoryWritePolicy(suppress_pair=True)
                    )
                    _p_tok = current_purpose.set(purpose)
                    try:
                        coro = _consume_impl(text_in, wp, forward_delta=forward_delta)
                        if deadline <= 0:
                            return await coro
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            coro.close()
                            raise asyncio.TimeoutError()
                        return await asyncio.wait_for(coro, timeout=remaining)
                    finally:
                        try:
                            current_purpose.reset(_p_tok)
                        except Exception:  # noqa: BLE001
                            pass

                receipts, text, done_data, done_seq = await _consume(run_input)
                try:
                    run_model_calls = max(0, int(done_data.get("model_calls", 0) or 0))
                except (TypeError, ValueError):
                    run_model_calls = 0

                def _core_failed(d: dict[str, Any] | None = None, t: str | None = None) -> bool:
                    from yoai.models.fail_closed import is_gateway_error_text
                    data = done_data if d is None else d
                    body = text if t is None else t
                    return (
                        bool(core_error)
                        or str((data or {}).get("status") or "ok") != "ok"
                        or is_gateway_error_text(body)
                    )

                turn_receipts = receipts
                # 护栏合并收口（2026-12-24 阶段 1.1）：一条用户消息最多触发 1 次额外纠偏 run。
                # 优先级：repair（验收硬失败）> self_check（高风险写后自检）> action / claim（0 收据只说不做）。
                # 护栏 nudge 与其产出通过 HistoryWritePolicy(suppress_pair=True) 成对不写长期历史。
                guard_kind = ""
                guard_prompt: str | None = None
                verification = (done_data or {}).get("verification")
                mode_name = self._current_agent_mode()

                if (not guard_prompt and not _core_failed()
                        and runtime_verify_repair_enabled() and mode_name != "plan"):
                    from yoai.verification.repair import repair_prompt, should_repair
                    if should_repair(verification):
                        guard_kind = "repair"
                        guard_prompt = repair_prompt(verification)
                        _log("guard[repair]: 验收 verified_failure，合并护栏返工一次")

                if (not guard_prompt and not _core_failed()
                        and runtime_self_check_enabled() and mode_name != "plan"):
                    from yoai.verification.self_check import self_check_prompt, should_self_check
                    tools_used = list(self._run_tools.get(run_id) or [])
                    shell_cmds = list((getattr(self, "_run_shell_cmds", None) or {}).get(run_id) or [])
                    if should_self_check(
                        tools_used, text, verification,
                        mode=mode_name, high_risk=_HIGH_RISK_TOOLS,
                        shell_commands=shell_cmds,
                    ):
                        guard_kind = "self_check"
                        guard_prompt = self_check_prompt(tools_used, high_risk=_HIGH_RISK_TOOLS)
                        _log("guard[self_check]: 高风险操作后触发收尾验证")

                if (not guard_prompt and not _core_failed()
                        and turn_receipts == 0 and mode_name != "plan"):
                    from yoai.models.stall import (
                        action_promise_prompt, honest_stall_text,
                        is_creative_user_request, is_stall_text,
                    )
                    action_hit = (
                        runtime_action_guard_enabled()
                        and is_stall_text(text)
                        and not is_creative_user_request(user_input)
                    )
                    claim_hit = False
                    if not action_hit and runtime_claim_guard_enabled():
                        from yoai.verification.unverified_claim import should_reask
                        claim_hit = should_reask(user_input, text, turn_receipts)
                    if action_hit:
                        guard_kind = "action"
                        guard_prompt = action_promise_prompt(text)
                        _log("guard[action]: 回复含未执行的行动承诺，追问一次")
                    elif claim_hit:
                        from yoai.verification.unverified_claim import CLAIM_NUDGE
                        guard_kind = "claim"
                        guard_prompt = CLAIM_NUDGE
                        _log("guard[claim]: 宣称完成但无工具收据，追问一次")

                if guard_prompt is not None and guard_kind:
                    self.stream_text[run_id] = ""
                    rg, tg, dg, sg = await _consume(
                        guard_prompt, purpose=f"guard_{guard_kind}", forward_delta=False)
                    try:
                        run_model_calls += max(0, int((dg or {}).get("model_calls", 0) or 0))
                    except (TypeError, ValueError):
                        pass
                    if guard_kind in ("self_check", "repair"):
                        receipts += rg
                        if guard_kind == "repair":
                            g_text = (tg or "").strip()
                            base_text = (text or "").strip()
                            g_status = str((dg or {}).get("status") or "ok")
                            # 返工子轮若自己失败/报错「未写入/被拒绝/部分失败」且原回答非空，
                            # 保留原主回答与原状态，不用失败解释覆盖掉用户本已拿到的成果。
                            repair_failed_claim = bool(re.search(
                                r"部分失败|失败原因|未能|无法|被拒绝|尚未写入|仍不包含|不包含.{0,12}事实|返回错误",
                                g_text,
                            ))
                            if g_text and not (base_text and (g_status != "ok" or repair_failed_claim)):
                                text, done_data, done_seq = g_text, (dg or done_data), sg
                            elif base_text:
                                _log("guard[repair]: 返工未有效达成且原回答非空，保留原主回答")
                            elif g_text:
                                text = g_text
                        else:
                            # self_check 只做核查补充，绝不覆盖主回答；
                            # 自检自身网关失败/超时时保留主回答及其成功状态，不拖累整轮判失败。
                            from yoai.models.fail_closed import is_gateway_error_text
                            from yoai.verification.self_check import SELF_CHECK_CAVEAT
                            base_text = (text or "").strip()
                            base_done_data = done_data
                            base_done_seq = done_seq
                            g_status = str((dg or {}).get("status") or "ok")
                            g_text = (tg or "").strip()
                            g_failed = (
                                g_status != "ok"
                                or bool(core_error)
                                or is_gateway_error_text(g_text)
                            )
                            done_data, done_seq = base_done_data, (sg or base_done_seq)
                            if g_failed or not g_text:
                                core_error.clear()
                                text = base_text
                                _log("guard[self_check]: 自检未完成/异常，保留原主回答")
                            else:
                                if rg <= 0:
                                    # 自检轮未调用任何工具（rg<=0）时，其结论未经独立核查，绝不以「收尾核查：」拼进正文误导用户，
                                    # 保留原主回答并仅追加未独立核查声明（与既有测试契约一致）。
                                    if not base_text:
                                        text = g_text
                                    else:
                                        text = base_text
                                    text = (text.rstrip() + "\n\n" + SELF_CHECK_CAVEAT).strip()
                                elif not base_text:
                                    text = g_text
                                elif g_text == base_text or g_text in base_text:
                                    text = base_text
                                else:
                                    text = f"{base_text}\n\n收尾核查：{g_text}"
                    else:
                        turn_receipts = rg
                        if tg:
                            text, done_data, done_seq = tg, (dg or done_data), sg
                        if guard_kind == "action":
                            from yoai.models.stall import honest_stall_text, is_stall_text
                            if turn_receipts <= 0 and is_stall_text(text):
                                text = honest_stall_text(text)

                if done_data:
                    # thinking 与用时落盘（历史消息回放也能看到思考与用时）
                    think = self.think_buffer.get(run_id, "")
                    duration_ms = max(0, int((time.monotonic() - run_started) * 1000))
                    if self.thinking_store is not None:
                        try:
                            sid = (self.sessions.current.id
                                   if self.sessions and self.sessions.current else "")
                            self.thinking_store.append(
                                session_id=sid, run_id=run_id,
                                text=think, user_input=user_input,
                                duration_ms=duration_ms)
                        except Exception as exc:  # noqa: BLE001
                            _log(f"thinking persist failed: {exc}")
                    try:
                        from yoai.bootstrap import clean_final_text
                        text = clean_final_text(text)
                    except Exception:  # noqa: BLE001
                        pass
                    # 进入收尾交付阶段：不再弹「超预算建议停止」提醒（任务即将产出最终答案）
                    _budget_state["closed"] = True
                    # Catch writes from tools that didn't emit a named result.
                    if await push_changes():
                        done_seq = self.seq.for_run(task_id, run_id)
                    from yoai.models.fail_closed import is_gateway_error_text
                    done_status = str((done_data or {}).get("status") or "ok")
                    gateway_text = is_gateway_error_text(text)
                    if done_status != "ok" or gateway_text or _core_failed():
                        # 模型/网关失败不是正常交付：不发 final、不标 done、不把失败话术写进快照当答案。
                        run_status = "failed"
                        err_msg = str(
                            (done_data or {}).get("error")
                            or core_error.get("error")
                            or text
                            or "模型调用失败"
                        )
                        run_final_text = err_msg
                        # 若自定义 agent 只发了 DONE(error) 没发 error 事件，补一条前端可见的错误卡。
                        if not core_error:
                            await self.send(event(
                                task_id, run_id, self.seq.for_run(task_id, run_id), "error",
                                {"stage": "model" if done_status != "ok" else "gateway",
                                 "error": err_msg}))
                        _save_checkpoint("model_error", err_msg)
                        await self._persist_ui_error(run_session_id, err_msg)
                        await self._push_checkpoints()
                        await self.send(status(task_id, run_id,
                                               self.seq.for_run(task_id, run_id),
                                               "failed", err_msg[:240]))
                        await self._push_snapshot()
                    else:
                        await self.send(final(task_id, run_id, done_seq, text))
                        run_final_text = text
                        run_status = "done"
                        await self.send(status(task_id, run_id,
                                               self.seq.for_run(task_id, run_id),
                                               "done"))
                        await self._capture_knowledge_after_run(
                            user_input, text, run_session_id, run_id, kb_before)
                        await self._push_snapshot()   # 刷新侧栏（记忆/事实/目标）
                        if self.checkpoints is not None:
                            self.checkpoints.remove(run_id)
            except asyncio.CancelledError:
                keep_inflight = run_id not in self._user_cancelled
                self._user_cancelled.discard(run_id)
                run_status = "cancelled"
                await self.send(status(task_id, run_id,
                                       self.seq.for_run(task_id, run_id),
                                       "cancelled"))
                return
            except _LoopGuardStop as lg:
                keep_inflight = False
                run_status = "cancelled"
                msg = (
                    f"防死循环保护：工具 {lg.tool_name} 连续以完全相同的参数调用了 {lg.repeat} 次，"
                    "已自动停止本轮任务（已生成的内容和文件均已保留）。"
                    "如需继续可换个更具体的指令；若想放宽或关闭此保护，可到「用量 → 预算与单价」调整。"
                )
                _log(f"loop guard stopped run {run_id}: {msg}")
                await self.send(event(task_id, run_id, self.seq.for_run(task_id, run_id),
                                      "error", {"stage": "loop_guard", "error": msg}))
                await self.send(status(task_id, run_id,
                                       self.seq.for_run(task_id, run_id),
                                       "cancelled", msg))
                return
            except asyncio.TimeoutError:
                run_status = "timeout"
                msg = (f"任务超过 {task_timeout:g} 秒仍未完成，已中止并保存断点；"
                       "可以点「继续执行」从当前进度接着跑。")
                _save_checkpoint("timeout", msg)
                await self._push_checkpoints()
                # 同时发一条 run 事件级 error：前端正文只渲染 event(name="error")，顶层 error 主要给非对话页。
                await self.send(event(task_id, run_id, self.seq.for_run(task_id, run_id),
                                      "error", {"stage": "runtime", "error": msg}))
                await self.send(error("runtime", msg, task_id=task_id, run_id=run_id))
                await self.send(status(task_id, run_id,
                                       self.seq.for_run(task_id, run_id),
                                       "failed", msg))
                return
            except Exception as exc:  # noqa: BLE001
                run_status = "failed"
                err_text = f"{type(exc).__name__}: {exc}"
                _save_checkpoint("failed", err_text)
                await self._push_checkpoints()
                await self.send(event(task_id, run_id, self.seq.for_run(task_id, run_id),
                                      "error", {"stage": "runtime", "error": err_text}))
                await self.send(error("runtime", err_text,
                                      task_id=task_id, run_id=run_id))
                await self.send(status(task_id, run_id,
                                       self.seq.for_run(task_id, run_id),
                                       "failed", err_text))
                return
            finally:
                try:
                    _budget_state["closed"] = True
                    self._budget_states.pop(run_id, None)
                    remove_call_listener(_on_call_for_budget)
                except Exception:  # noqa: BLE001
                    pass
                run_tool_count = len(self._run_tools.get(run_id, []))
                self.stream_text.pop(run_id, None)
                self.think_buffer.pop(run_id, None)
                self._run_tools.pop(run_id, None)
                try:
                    usage_end = _usage_snapshot(usage_provider)
                    ledger_sum = summarize_run_calls(run_id)
                    if ledger_sum["calls"] > 0:
                        prompt_delta = ledger_sum["prompt_tokens"]
                        completion_delta = ledger_sum["completion_tokens"]
                        total_delta = ledger_sum["total_tokens"]
                        model_calls_n = ledger_sum["calls"]
                        cached_tokens = ledger_sum["cached_tokens"]
                        reasoning_tokens = ledger_sum["reasoning_tokens"]
                        http_attempts = ledger_sum["http_attempts"]
                        usage_source = "call_ledger"
                    else:
                        # 非 Gateway 假模型 / DemoModel / CoreAnthropicProvider：回退到原快照差值
                        prompt_delta = usage_end["prompt_tokens"] - usage_start["prompt_tokens"]
                        completion_delta = (
                            usage_end["completion_tokens"] - usage_start["completion_tokens"]
                        )
                        total_delta = usage_end["total_tokens"] - usage_start["total_tokens"]
                        model_calls_n = run_model_calls
                        cached_tokens = None
                        reasoning_tokens = None
                        http_attempts = 0
                        usage_source = "usage_snapshot_fallback"
                    _append_run_usage({
                        "run_id": run_id, "task_id": task_id,
                        "session_id": run_session_id,
                        "session_name": run_session_name,
                        "model_id": self.model_id,
                        "status": run_status,
                        "duration_ms": max(0, int((time.monotonic() - run_started) * 1000)),
                        "prompt_tokens": prompt_delta,
                        "completion_tokens": completion_delta,
                        "total_tokens": total_delta,
                        "model_calls": model_calls_n,
                        "core_model_calls": run_model_calls,
                        "http_attempts": http_attempts,
                        "cached_tokens": cached_tokens,
                        "cached_reported": bool(ledger_sum["cached_reported"]),
                        "reasoning_tokens": reasoning_tokens,
                        "usage_source": usage_source,
                        "purpose_breakdown": ledger_sum["by_purpose"],
                        "tool_calls": run_tool_count,
                        "tool_duration_ms": tool_timing["duration_ms"],
                        "tool_failures": tool_timing["failures"],
                        "tool_business_failures": int(tool_timing.get("business_failures", 0)),
                        "final_chars": len(run_final_text),
                        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    })
                except Exception:  # noqa: BLE001
                    pass
                for _var, _tok in (
                    (current_run_id, _ledger_tok_run),
                    (current_session_id, _ledger_tok_sess),
                    (current_ledger_path, _ledger_tok_path),
                ):
                    try:
                        _var.reset(_tok)
                    except Exception:  # noqa: BLE001
                        pass
                if self.inflight is not None and not keep_inflight:
                    try:
                        self.inflight.finish(run_id)
                    except Exception as exc:  # noqa: BLE001
                        _log(f"inflight finish failed: {exc}")
                # 持久化本轮执行过程供重启后 ProcessPanel 回放（不进模型上下文）
                trace_store = getattr(self, "run_trace_store", None)
                if trace_store is not None and run_session_id:
                    try:
                        u_idx: int | None = None
                        mem = getattr(getattr(getattr(self, "agent", None), "core", None), "memory", None)
                        if mem is not None and hasattr(mem, "history_full"):
                            full = mem.history_full()
                            for i in range(len(full) - 1, -1, -1):
                                if getattr(full[i], "role", "") == "user":
                                    u_idx = i
                                    break
                        trace_store.append(
                            session_id=run_session_id, run_id=run_id, status=run_status,
                            duration_ms=max(0, int((time.monotonic() - run_started) * 1000)),
                            events=run_events, user_input=user_input, user_index=u_idx)
                    except Exception as exc:  # noqa: BLE001
                        _log(f"run trace persist failed: {exc}")
                # 消息主动触达（后台非阻塞，异常绝不影响任务收尾）
                try:
                    if hasattr(self, "_notify_task_finished"):
                        self._notify_task_finished(
                            task_id, run_id, user_input, run_status, run_final_text,
                            max(0.0, time.monotonic() - run_started), run_status == "cancelled",
                        )
                except Exception as exc:  # noqa: BLE001
                    _log(f"notify task hook failed: {exc}")
            # 证据落盘（旁路，失败不影响任务结果；旧端 worker.py 语义）
            if collector is not None and self.evidence_store is not None:
                try:
                    from yoai.evidence import AttributionEngine
                    meta = evidence_meta
                    provider = meta.get("model_provider")
                    usage_override = (getattr(provider, "total_usage", None)
                                      if provider else None)
                    expert_id = meta.get("expert_id")
                    parent_id = meta.get("parent_id")
                    decision = None
                    if provider is not None and hasattr(provider, "last_decision"):
                        decision = getattr(provider, "last_decision", None)
                        expert_id = getattr(provider, "last_expert_id", None) or expert_id
                        get_parent = getattr(provider, "last_parent_id", None)
                        parent_id = get_parent if get_parent is not None else parent_id
                    # 接话短句（"？""再试一次"）继承同会话上一条证据的标签（evidence/tags.py）
                    from yoai.evidence.tags import previous_session_tags
                    prev_tags = previous_session_tags(
                        self.evidence_store.query(), meta.get("session_id", ""))
                    evidence = collector.finish(
                        session_id=meta.get("session_id", ""),
                        task=user_input,
                        task_fingerprint=meta.get("task_fingerprint", ""),
                        fingerprint_tags=tuple(meta.get("fingerprint_tags", ())),
                        sample_class=meta.get("sample_class", "evolution"),
                        expert_id=expert_id,
                        parent_id=parent_id,
                        usage_override=usage_override,
                        route_decision=decision.to_dict() if decision else None,
                        trial_id=meta.get("trial_id", ""),
                        trial_role=meta.get("trial_role", ""),
                        previous_tags=prev_tags,
                        blocked_tools=_gate_blocked_tools(agent),
                    )
                    try:
                        self.evidence_store.add(evidence)
                    except Exception as exc:  # noqa: BLE001
                        # 落盘失败也要让前端知道（本轮未计入证据），再按原样记日志走旁路捕获。
                        try:
                            await self.send(evidence_recorded(
                                task_id, run_id, self.seq.for_run(task_id, run_id),
                                recorded=False, error=str(exc)))
                        except Exception:  # noqa: BLE001
                            pass
                        raise
                    self.run_evidence[run_id] = evidence.id
                    # 确认事件在落盘之后推（final 已先发）：前端据此标「已计入证据」。
                    try:
                        await self.send(evidence_recorded(
                            task_id, run_id, self.seq.for_run(task_id, run_id),
                            evidence_id=evidence.id))
                    except Exception as exc:  # noqa: BLE001
                        _log(f"evidence.recorded push failed: {exc}")
                    # 未打标签证据的旁路模型分类（异步补标签，不挡本轮回复）：
                    # 词典判不出的长句落盘后问一次主模型补进标签表，来源可审计。
                    self._schedule_evidence_classify(evidence)
                    if trial_for_task and trial_for_task.id == meta.get("trial_id", ""):
                        await self._run_shadow_parent(user_input, trial_for_task)

                    # R3.3：active 节点每次真实任务后做回归监控，命中则退役回退。
                    if (expert_id and self.feedback_store is not None
                            and self.evolution_reports is not None):
                        from yoai.evolution import EvolutionArchive, RollbackMonitor
                        active_archive = EvolutionArchive(
                            runtime_data_dir() / "evolution" / "evolution.json")
                        active_node = active_archive.get(expert_id)
                        if active_node and active_node.lifecycle == "active":
                            policy = self.meta_store.active() if self.meta_store else None
                            rollback = RollbackMonitor(
                                active_archive, self.evidence_store,
                                self.feedback_store, self.evolution_reports,
                                policy=policy).check(expert_id)
                            if rollback.rolled_back:
                                await self.send(rsi_rolled_back(decision=rollback.to_dict()))
                                await self.send(self._archive_state())

                    attribution = AttributionEngine(self.evidence_store).attribute(evidence)
                    self.evidence_store.add_attribution(attribution)

                    # 显式进化开关：默认关闭，避免每次对话都长分支。
                    # 开启后也只在证据落盘成功后旁路尝试，失败不影响任务结果。
                    if os.environ.get("YOAI_EVOLUTION", "0") == "1":
                        from yoai.evolution import EvolutionArchive, EvolutionEngine
                        archive = EvolutionArchive(runtime_data_dir() / "evolution" / "evolution.json")
                        engine = EvolutionEngine(archive, self.evidence_store)
                        report = engine.evolve(evidence.id)
                        payload = report.to_dict()
                        if self.evolution_reports is not None:
                            self.evolution_reports.add(payload)
                        await self.send(evolution_report(report=payload))
                        await self.send(self._archive_state())
                except Exception as exc:  # noqa: BLE001
                    _log(f"evidence record failed: {exc}")

        self._active_chat_run = run_id
        task = asyncio.create_task(_run())
        self.tasks[run_id] = task

        def _after_run(_task: asyncio.Task) -> None:
            self.tasks.pop(run_id, None)
            if self._active_chat_run == run_id:
                self._active_chat_run = None
                if self.task_queue and not self._queue_pumping:
                    asyncio.create_task(self._pump_task_queue())

        task.add_done_callback(_after_run)

    async def cancel_task(self, task_id: str, run_id: str) -> None:
        # 排队中的任务直接从队列摘掉并回 cancelled
        for index, item in enumerate(self.task_queue):
            if item[1] == run_id:
                del self.task_queue[index]
                self._persist_task_queue()
                await self.send(status(task_id, run_id, 0, "cancelled"))
                return
        task = self.tasks.get(run_id)
        if task and not task.done():
            self._user_cancelled.add(run_id)   # 用户点停止：正常结束，不算"被打断"
            task.cancel()

    async def _send_budget_notice_safe(self, task_id: str, run_id: str,
                                       used_tokens: int, soft_limit: int) -> None:
        """向 UI 推送单轮超参考预算提醒（纯旁路；任务已收尾/结束时丢弃迟到提醒）。"""
        _bs = getattr(self, "_budget_states", {}).get(run_id)
        if _bs is None or _bs.get("closed"):
            return
        try:
            await self.send(budget_notice(
                task_id, run_id, used_tokens=int(used_tokens), soft_limit=int(soft_limit)))
        except Exception as exc:  # noqa: BLE001
            _log(f"budget.notice push failed: {exc}")

