"""消息主动触达（Telegram）runtime 挂载层。

- 审批请求发起时：后台协程推送到手机（带批准/拒绝内联按钮），不阻塞桌面弹窗与 Future 等待；
- 手机点击按钮：后台轮询 getUpdates 收到回调，校验 chat_id 白名单后 set_result 原 Future，
  由原有审批等待逻辑广播 approval_resolved 同步关闭桌面弹窗，并撤掉消息上的按钮防止重复点击；
- 任务完成/失败/超时：非用户主动取消且满足时长/开关阈值时后台推送摘要；
- 本模块所有推送均为异步旁路，异常全部吞掉并打日志，绝不影响任务与审批主流程。
"""
from __future__ import annotations

import asyncio
from typing import Any


def _center(self: Any) -> Any:
    c = getattr(self, "_notify_center", None)
    if c is None:
        from yoai.notify import NotifyCenter
        from runtime_helpers import runtime_data_dir
        c = NotifyCenter(runtime_data_dir())
        self._notify_center = c
    return c


def _log_rt(msg: str) -> None:
    try:
        from runtime_helpers import log as rt_log
        rt_log(f"[notify] {msg}")
    except Exception:  # noqa: BLE001
        pass


class RuntimeNotifyMixin:
    def _notify_approval_requested(self, approval_key: str, tool: str, reason: str) -> None:
        # 非阻塞触发：立即返回，桌面端照旧 await fut
        try:
            task = asyncio.get_running_loop().create_task(
                self._send_approval_and_track(approval_key, tool, reason)
            )
            tasks = getattr(self, "_notify_bg_tasks", None)
            if tasks is None:
                tasks = self._notify_bg_tasks = set()
            tasks.add(task)
            task.add_done_callback(lambda t: tasks.discard(t))
        except Exception as exc:  # noqa: BLE001
            _log_rt(f"schedule approval push failed: {exc}")

    async def _send_approval_and_track(self, approval_key: str, tool: str, reason: str) -> None:
        c = _center(self)
        cfg = c.cfg_store.load()
        if not (cfg.get("enabled") and cfg.get("notify_approval") and cfg.get("chat_id")):
            return
        chat_id = str(cfg["chat_id"])
        try:
            text, markup, ticket = c.build_approval_message(approval_key, tool, reason, chat_id=chat_id)
            # 同一审批冷却保护交给 ticket 映射本身（只建一张卡）
            res = await asyncio.to_thread(c._client().send_message, chat_id, text, markup)
            mid = int((res or {}).get("message_id") or 0)
            entry = c.approval_tickets.get(ticket)
            if entry is not None and mid:
                entry["message_id"] = mid
                entry["chat_id"] = chat_id
        except Exception as exc:  # noqa: BLE001
            _log_rt(f"approval push failed: {exc}")

    def _notify_task_finished(self, task_id: str, run_id: str, user_input: str,
                              status: str, result_text: str, duration_s: float,
                              cancelled_by_user: bool = False) -> None:
        if cancelled_by_user or status not in ("done", "failed", "timeout"):
            return
        try:
            task = asyncio.get_running_loop().create_task(
                self._send_task_finished_bg(user_input, status, result_text, duration_s)
            )
            tasks = getattr(self, "_notify_bg_tasks", None)
            if tasks is None:
                tasks = self._notify_bg_tasks = set()
            tasks.add(task)
            task.add_done_callback(lambda t: tasks.discard(t))
        except Exception as exc:  # noqa: BLE001
            _log_rt(f"schedule task notify failed: {exc}")

    async def _send_task_finished_bg(self, user_input: str, status: str,
                                     result_text: str, duration_s: float) -> None:
        c = _center(self)
        try:
            txt = c.task_finished_text(user_input, status, result_text, duration_s)
            if not txt:
                return
            # 以 10 分钟内的同类首条文本哈希做防重复兜底（同一次任务只推一次由 run_id 保证由调用方触发一次）
            await asyncio.to_thread(c.send, txt, "task", "", None, False)
        except Exception as exc:  # noqa: BLE001
            _log_rt(f"task result push failed: {exc}")

    async def _notify_poll_loop(self) -> None:
        idle_sleep = 5.0
        active_sleep = 1.8
        while True:
            try:
                c = _center(self)
                cfg = c.cfg_store.load()
                tok = c._token()
                chat_bound = bool(str(cfg.get("chat_id") or "").strip())
                if not tok:
                    await asyncio.sleep(idle_sleep)
                    continue
                offset = int(cfg.get("tg_offset") or 0)
                ups = await asyncio.to_thread(c._client().get_updates, offset or None, 50)
                if not chat_bound:
                    # 未绑定状态：响应私聊首条文本消息自动配对首个主人账号（用户点 Start 或发句话即自动完成），其它内容忽略
                    bound_msg = None
                    max_uid = 0
                    for u in (ups or []):
                        uid = int(u.get("update_id") or 0)
                        max_uid = max(max_uid, uid)
                        m = u.get("message") or {}
                        ch = m.get("chat") or {}
                        txt = str(m.get("text") or "").strip()
                        if ch.get("type") == "private" and txt and ch.get("id") is not None:
                            bound_msg = m
                    c.consume_update_offset(ups or [])
                    if bound_msg is not None:
                        cfg = c.cfg_store.load()
                        ch = bound_msg["chat"]
                        uname = ch.get("username") or (bound_msg.get("from") or {}).get("username") or ""
                        cfg["chat_id"] = str(ch["id"])
                        cfg["chat_label"] = f"@{uname}" if uname else str(ch.get("first_name") or "私聊用户")
                        c.cfg_store.save(cfg)
                        chat_bound = True
                        try:
                            await asyncio.to_thread(
                                c._client().send_message, cfg["chat_id"],
                                f"✅ YoAi 已自动绑定你的账号（{cfg['chat_label']}）\n\n"
                                "以后长任务跑完、失败或需要你审批的操作，我都会主动发到这里。\n"
                                "审批消息下方的「批准 / 拒绝」按钮可以直接在手机上放行。\n\n"
                                "小贴士：回复 /status 可查看当前运行状态。"
                            )
                        except Exception as exc:  # noqa: BLE001
                            _log_rt(f"auto-bind welcome failed: {exc}")
                    await asyncio.sleep(3.0 if chat_bound else 4.5)
                    continue
                for u in (ups or []):
                    try:
                        cq = u.get("callback_query")
                        if cq:
                            toast, ticket, _dec = c.resolve_callback(cq, self.pending_approvals)
                            client = c._client()
                            if toast:
                                try:
                                    await asyncio.to_thread(client.answer_callback_query, str(cq.get("id") or ""), toast)
                                except Exception:
                                    pass
                            # 按钮消息撤掉按钮，避免手机上重复点击
                            m = cq.get("message") or {}
                            mid = m.get("message_id")
                            cid = (m.get("chat") or {}).get("id")
                            if mid and cid and (toast or ticket):
                                try:
                                    await asyncio.to_thread(client.edit_message_reply_markup, str(cid), int(mid), None)
                                except Exception:
                                    pass
                            continue
                        m = u.get("message")
                        if not m:
                            continue
                        chat = m.get("chat") or {}
                        if str(chat.get("id")) != str(cfg.get("chat_id")) or str(chat.get("type")) != "private":
                            continue
                        txt = str(m.get("text") or "").strip()
                        if txt.startswith("/start"):
                            await asyncio.to_thread(
                                c._client().send_message, str(cfg["chat_id"]),
                                "✅ YoAi 已连接\n以后长任务跑完和需要你审批的操作，我都会发到这里。"
                            )
                        elif txt.startswith("/status"):
                            n = len(getattr(self, "running", {}) or {})
                            await asyncio.to_thread(
                                c._client().send_message, str(cfg["chat_id"]),
                                f"当前运行中的对话轮数：{n}\n模型：{getattr(self, 'model_id', '') or '未知'}"
                            )
                    except Exception as exc:  # noqa: BLE001
                        _log_rt(f"update handle failed: {exc}")
                if ups:
                    c.consume_update_offset(ups)
                await asyncio.sleep(active_sleep)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                _log_rt(f"poll loop error: {str(exc)[:160]}")
                await asyncio.sleep(8.0)

    def _start_notify_poll(self) -> None:
        t = getattr(self, "_notify_poll_task", None)
        if t is not None and not t.done():
            return
        self._notify_poll_task = asyncio.get_running_loop().create_task(self._notify_poll_loop())

    async def _stop_notify_poll(self) -> None:
        t = getattr(self, "_notify_poll_task", None)
        if t is not None:
            t.cancel()
            try:
                await t
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001
                pass
            self._notify_poll_task = None


async def dispatch_notify_ipc(rt: Any, op: str, args: dict[str, Any]) -> dict[str, Any]:
    """处理 notify.* 命令（耗时网络操作放到线程池，不阻塞 runtime 主循环）。"""
    c = _center(rt)
    op = str(op or "").lower()
    if op == "notify.get":
        return c.public_state()
    if op == "notify.save_token":
        return await asyncio.to_thread(c.save_bot_token, str(args.get("token") or ""))
    if op == "notify.bind_chat":
        return await asyncio.to_thread(c.bind_chat_from_updates)
    if op == "notify.test":
        return await asyncio.to_thread(c.send_test)
    if op == "notify.set":
        patch = args.get("patch") if isinstance(args.get("patch"), dict) else args
        c.cfg_store.patch(patch or {})
        return c.public_state()
    if op == "notify.clear":
        return c.public_state()
    raise ValueError(f"未知的消息触达操作：{op}")
