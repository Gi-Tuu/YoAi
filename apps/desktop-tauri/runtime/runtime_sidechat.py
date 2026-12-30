"""桌面端「临时对话」运行时（不占任务栏、不进会话列表、关闭即销毁）。

设计边界：
- 独立临时 agent + 内存 SqliteStore（:memory:），绝不复用主会话的 AgentCore 实例，
  不触碰主会话的 self.agent / task_queue / _active_chat_run，主任务跑着也能问。
- 开启那一刻冻结主会话的模型可见上下文快照（含摘要、已剔除撤回/清理隐藏区间），
  关闭抽屉即取消任务、释放内存库并清空全部轮次，无法找回。
- 默认 readonly 权限档（deny_all + 只读白名单，写工具直接拒绝）；
  用户开启「允许写操作」后切到 manual（每个工具都经独立 sidechat.approval 审批，
  不污染主聊天的 runs/approval 状态机）。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from protocol import PROTOCOL_VERSION, error


class RuntimeSideChatMixin:
    # ---- 内部状态 ----
    def _sc_state_defaults(self) -> None:
        defaults = {
            "_sc_open": False, "_sc_agent": None, "_sc_store": None,
            "_sc_turns": None, "_sc_busy": False, "_sc_allow_write": False,
            "_sc_task": None, "_sc_approvals": None, "_sc_pending_approval": None,
            "_sc_source_id": "", "_sc_source_name": "", "_sc_context_chars": 0,
            "_sc_epoch": 0,
        }
        for key, val in defaults.items():
            if not hasattr(self, key):
                setattr(self, key, val)
        if self._sc_turns is None:
            self._sc_turns = []
        if self._sc_approvals is None:
            self._sc_approvals = {}

    def _sc_public_turns(self) -> list[dict[str, Any]]:
        return [dict(t) for t in (getattr(self, "_sc_turns", None) or [])]

    async def _sidechat_push(self) -> None:
        self._sc_state_defaults()
        await self.send({
            "v": PROTOCOL_VERSION, "type": "sidechat.state",
            "open": bool(self._sc_open), "busy": bool(self._sc_busy),
            "allow_write": bool(self._sc_allow_write),
            "source_session_id": str(self._sc_source_id),
            "source_session_name": str(self._sc_source_name),
            "context_chars": int(self._sc_context_chars),
            "turns": self._sc_public_turns(),
            "approval": dict(self._sc_pending_approval) if self._sc_pending_approval else None,
        })

    # ---- 独立审批回调（绑定到临时 agent 的 SidecarChannel）----
    async def _sidechat_request_host(self, kind: str, payload: dict[str, Any]) -> Any:
        if kind != "approval/request":
            # 临时对话不弹主界面澄清卡，让模型基于已有快照直接作答
            return "请根据当前已有的上下文直接给出简洁回答，不要反问用户补充信息。"
        self._sc_state_defaults()
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        ticket = uuid.uuid4().hex[:12]
        if self._sc_approvals is None:
            self._sc_approvals = {}
        self._sc_approvals[ticket] = fut
        raw_detail = json.dumps(payload, ensure_ascii=False)[:800]
        self._sc_pending_approval = {
            "ticket": ticket,
            "tool": str(payload.get("tool", "") or "unknown"),
            "reason": str(payload.get("prompt", "") or payload.get("reason", "") or "确认执行该操作？"),
            "detail": raw_detail,
        }
        await self._sidechat_push()
        try:
            result = await asyncio.wait_for(fut, timeout=180.0)
            return result is True
        except (asyncio.TimeoutError, asyncio.CancelledError):
            return False
        finally:
            self._sc_approvals.pop(ticket, None)
            self._sc_pending_approval = None
            if self._sc_open:
                try:
                    await self._sidechat_push()
                except Exception:  # noqa: BLE001
                    pass

    @staticmethod
    def _apply_policy_obj(pol: Any, allow_write: bool) -> None:
        from yoai.bootstrap import _READONLY_ALLOWED, apply_permission_level
        if pol is None:
            return
        level = "manual" if allow_write else "readonly"
        msg = apply_permission_level(pol, level)
        if msg:
            # 非标准 policy 兜底：手动落实只读/手批语义
            pol.mode = "auto" if allow_write else "deny_all"
            pol.allowed = set() if allow_write else set(_READONLY_ALLOWED)

    def _sidechat_apply_level(self, agent: Any, allow_write: bool) -> None:
        self._apply_policy_obj(getattr(getattr(agent, "core", None), "policy", None), allow_write)

    def _create_sidechat_agent(self, store: Any, policy: Any, channel: Any,
                               *, session_tag: str) -> Any:
        import copy as _copy
        from yoai.agent import YoAiAgent

        base_kwargs = dict(getattr(self.sessions, "_agent_kwargs", {}) or {})
        for k in ("memory", "policy"):
            base_kwargs.pop(k, None)
        base_kwargs["channel"] = channel
        cur = self.sessions.current if self.sessions is not None else None
        base_kwargs["change_context"] = {
            "session_id": session_tag,
            "project_id": str(getattr(cur, "project_id", "") or "") if cur else "",
        }
        bg_dir = getattr(self.agent, "_data_dir", None) or None
        factory = getattr(self.sessions, "_model_factory", None)
        model = factory() if callable(factory) else getattr(self.agent, "model", None)
        if bg_dir is not None:
            agent = YoAiAgent(model=model, data_dir=bg_dir, memory=store, policy=policy, **base_kwargs)
        else:
            base_kwargs.pop("knowledge", None)
            agent = YoAiAgent(model=model, memory=store, policy=policy, **base_kwargs)
        core = getattr(agent, "core", None)
        pol = getattr(core, "policy", None)
        if pol is not None:
            pol = _copy.copy(pol)
            core.policy = pol
            ex = getattr(core, "executor", None)
            if ex is not None:
                ex.policy = pol
        return agent

    async def _sidechat_ensure_open(self, allow_write: bool | None = None) -> None:
        self._sc_state_defaults()
        if self._sc_open and self._sc_agent is not None:
            if allow_write is not None and bool(allow_write) != self._sc_allow_write:
                self._sc_allow_write = bool(allow_write)
                self._sidechat_apply_level(self._sc_agent, self._sc_allow_write)
            return

        self._ensure_agent()
        self._sc_epoch = int(self._sc_epoch or 0) + 1
        cur = self.sessions.current if self.sessions is not None else None
        memory = getattr(getattr(self.agent, "core", None), "memory", None)
        bg = list(memory.history()) if memory is not None else []

        from yai_core.memory import SqliteStore
        from yai_core.policy import AllowlistPolicy
        from yai_core_sidecar_channel import make_sidecar_channel

        store = SqliteStore(":memory:", scope="sidechat")
        for m in bg:
            await store.append_history(m)

        self._sc_allow_write = bool(allow_write) if allow_write is not None else False
        policy = AllowlistPolicy()
        self._apply_policy_obj(policy, self._sc_allow_write)

        side_channel = make_sidecar_channel(self._sidechat_request_host, timeout=180.0)
        session_tag = f"sidechat-{uuid.uuid4().hex[:8]}"
        agent = self._create_sidechat_agent(
            store, policy, side_channel, session_tag=session_tag)
        self._sidechat_apply_level(agent, self._sc_allow_write)

        self._sc_store = store
        self._sc_agent = agent
        self._sc_open = True
        self._sc_turns = []
        self._sc_busy = False
        self._sc_task = None
        self._sc_approvals = {}
        self._sc_pending_approval = None
        self._sc_source_id = str(getattr(cur, "id", "") or "")
        self._sc_source_name = str(getattr(cur, "name", "") or "当前会话")
        chars = 0
        for m in bg:
            c = getattr(m, "content", "")
            chars += len(c if isinstance(c, str) else str(c or ""))
        self._sc_context_chars = chars

    async def _sidechat_run(self, turn_id: str, text: str, epoch: int) -> None:
        turn = next((t for t in (self._sc_turns or []) if t.get("id") == turn_id), None)
        agent = self._sc_agent
        done_text = ""
        err_text = ""
        pending_pieces: list[str] = []
        loop = asyncio.get_running_loop()
        last_delta_at = 0.0

        async def _flush_delta() -> None:
            nonlocal last_delta_at
            if not pending_pieces:
                return
            chunk = "".join(pending_pieces)
            pending_pieces.clear()
            last_delta_at = loop.time()
            await self.send({"v": PROTOCOL_VERSION, "type": "sidechat.delta",
                             "id": turn_id, "text": chunk})

        try:
            async for ev in agent.astream(text):
                if epoch != self._sc_epoch or not self._sc_open:
                    break
                name = getattr(ev.type, "value", str(ev.type))
                data = dict(getattr(ev, "data", {}) or {})
                if name == "delta":
                    piece = str(data.get("text", ""))
                    if piece and turn is not None:
                        turn["a"] = str(turn.get("a") or "") + piece
                        pending_pieces.append(piece)
                        if loop.time() - last_delta_at >= 0.04:
                            await _flush_delta()
                elif name == "tool_call":
                    tname = str(data.get("tool") or data.get("name") or "")
                    if tname and turn is not None:
                        tools = list(turn.get("tools") or [])
                        if tname not in tools:
                            tools.append(tname)
                            turn["tools"] = tools
                            await _flush_delta()
                            await self._sidechat_push()
                elif name == "done":
                    done_text = str(data.get("final_text", ""))
                elif name == "error":
                    err_text = str(data.get("message") or data.get("error") or "模型网关返回错误")[:300]
        except asyncio.CancelledError:
            if turn is not None and epoch == self._sc_epoch:
                turn["state"] = "cancelled"
                turn["error"] = "已停止"
            raise
        except Exception as exc:  # noqa: BLE001
            err_text = f"{type(exc).__name__}: {exc}"[:300]
        finally:
            if epoch == self._sc_epoch and self._sc_open:
                if turn is not None:
                    if done_text.strip():
                        turn["a"] = done_text.strip()
                    turn["state"] = "error" if (err_text and not str(turn.get("a", "")).strip()) else "done"
                    if err_text:
                        turn["error"] = err_text
                self._sc_busy = False
                await _flush_delta()
                await self._sidechat_push()

    async def _sidechat_close(self) -> None:
        self._sc_state_defaults()
        self._sc_epoch = int(self._sc_epoch or 0) + 1
        task = self._sc_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=1.5)
            except (asyncio.CancelledError, Exception):
                pass
        for fut in list((self._sc_approvals or {}).values()):
            if fut is not None and not fut.done():
                try:
                    fut.set_result(False)
                except Exception:  # noqa: BLE001
                    pass
        store = self._sc_store
        self._sc_open = False
        self._sc_agent = None
        self._sc_store = None
        self._sc_busy = False
        self._sc_task = None
        self._sc_turns = []
        self._sc_pending_approval = None
        self._sc_context_chars = 0
        if store is not None:
            try:
                store.close()
            except Exception:  # noqa: BLE001
                pass
        await self._sidechat_push()

    async def _handle_sidechat_commands(self, cmd: dict[str, Any], typ: str,
                                        task_id: str, run_id: str) -> bool | None:
        if not typ.startswith("sidechat."):
            return None
        self._sc_state_defaults()
        if typ == "sidechat.open":
            allow = cmd.get("allow_write")
            await self._sidechat_ensure_open(allow if isinstance(allow, bool) else None)
            await self._sidechat_push()
            return True
        if typ == "sidechat.send":
            text = str(cmd.get("input", "") or "").strip()
            if not text:
                return True
            await self._sidechat_ensure_open()
            if self._sc_busy:
                await self.send(error("sidechat", "上一条临时问题还在回答中，请稍等再发"))
                return True
            turn_id = uuid.uuid4().hex[:10]
            self._sc_turns.append({
                "id": turn_id, "q": text, "a": "",
                "state": "running", "tools": [], "error": "",
            })
            self._sc_busy = True
            epoch = self._sc_epoch
            self._sc_task = asyncio.create_task(self._sidechat_run(turn_id, text, epoch))
            await self._sidechat_push()
            return True
        if typ == "sidechat.set_write":
            allow = bool(cmd.get("allow"))
            if not (self._sc_open and self._sc_agent is not None):
                await self._sidechat_ensure_open(allow)
            self._sc_allow_write = allow
            self._sidechat_apply_level(self._sc_agent, allow)
            await self._sidechat_push()
            return True
        if typ == "sidechat.approve":
            ticket = str(cmd.get("ticket", "") or "")
            fut = (self._sc_approvals or {}).get(ticket)
            if fut is not None and not fut.done():
                fut.set_result(bool(cmd.get("allow")))
            return True
        if typ == "sidechat.close":
            await self._sidechat_close()
            return True
        return None
