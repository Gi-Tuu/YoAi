"""消息通道宿主：把 IM 消息接进 YoAi 的独立会话。

- 每个聊天绑定一个专用会话；同一聊天串行处理、不同聊天可并行；
- 审批/澄清路由到对应 IM 聊天（内联按钮或带短码的文字回复「允许 AB12CD」），超时按拒绝/无人回答处理；
- 桌面端任务的关键节点（完成/失败/需审批）可推送到已启用的推送通道；
- 未授权用户一律拒绝并回复自己的用户 ID，方便加入白名单（fail closed）；
- 通道会话的权限固定为 smart（只读自动放行，其余走审批），不跟随桌面档位。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable

from yoai.channels.base import BaseChannel, ChannelAction, InboundMessage
from yoai.channels.models import (
    INTERACTIVE_PLATFORMS,
    LABELS,
    NOTIFY_KINDS,
    PLATFORMS,
    WEBHOOK_PLATFORMS,
    platform_configured,
    public_config,
)
from yoai.channels.store import ChannelStore

PROTOCOL_VERSION = 1
APPROVAL_TIMEOUT_S = 600.0
#: 文字回复审批必须带消息里的 6 位短码（只认按钮或「允许 AB12CD」），
#: 避免群聊里随口一句「可以/ok」误批最新的待审批请求。
APPROVAL_CODE_LEN = 6
_APPROVAL_REPLY_RE = re.compile(
    r"^\s*(允许|批准|approve|yes|拒绝|驳回|deny|reject|no)\s+([0-9a-fA-F]{6})\s*$",
    re.IGNORECASE,
)
CLARIFY_TIMEOUT_S = 600.0
CLARIFY_TIMEOUT_REPLY = "（没有人能回答这个问题。请按最合理的假设继续，并在结果里说明你做了哪些假设。）"
MAX_CHAT_QUEUE = 5
MAX_BINDINGS = 100
#: 文字审批必须带短码；不带短码的「可以/ok」一律不当作批准。
APPROVE_WORDS = frozenset({"允许", "批准", "approve", "yes"})
DENY_WORDS = frozenset({"拒绝", "驳回", "deny", "reject", "no"})
HELP_TEXT = (
    "YoAi 消息通道可用指令：\n"
    "/task 任务内容  让 YoAi 立即执行一个任务\n"
    "/schedule 规则 任务内容  创建定时任务，例如：\n"
    "  /schedule daily 09:00 汇总今天的目标\n"
    "  /schedule every 30m 检查项目状态\n"
    "  /schedule cron 30 9 * * 1-5 整理本周工作\n"
    "  /schedule once 2026-12-20 09:00 提醒我交作业\n"
    "/jobs 查看定时任务\n"
    "/job run|off|on|delete <id>  运行 / 暂停 / 恢复 / 删除定时任务\n"
    "/retry <id>  立即重试一次定时任务\n"
    "/biz 查看业务任务；/biz show|run|approve|reject|retry|cancel <id> 管理业务任务\n"
    "/new 开启新会话\n"
    "/stop 停止当前任务并清空排队\n"
    "/status 查看当前会话与运行状态\n"
    "/whoami 查看你的用户 ID 和聊天 ID\n"
    "/help 显示这条帮助\n\n"
    "直接发文字就是给 YoAi 派任务；审批请求会带按钮或提示回复「允许」/「拒绝」。"
)
UNAUTH_REPLY = (
    "⛔ 未授权。你的用户 ID：{user_id}\n"
    "请在 YoAi 桌面端「设置 → 消息通道」把这个 ID 加入{label}白名单后再发消息。"
)


def default_adapter_factory(platform: str, config: dict[str, Any]) -> BaseChannel:
    # 按需导入具体适配器：未启用任何通道时启动路径不必加载 urllib/SSL 传输栈
    if platform == "telegram":
        from yoai.channels.telegram import TelegramChannel
        return TelegramChannel(platform, config)
    from yoai.channels.webhook import WEBHOOK_CHANNEL_TYPES
    cls = WEBHOOK_CHANNEL_TYPES.get(platform)
    if cls is None:
        raise ValueError(f"未知平台：{platform}")
    return cls(platform, config)


def _event_name(ev: Any) -> str:
    typ = getattr(ev, "type", "")
    return str(getattr(typ, "value", typ))


class ChannelHost:
    def __init__(
        self,
        data_dir: str | Path,
        sessions: Any,
        send: Callable[[dict[str, Any]], Awaitable[Any]],
        *,
        on_history_changed: Callable[[], Any] | None = None,
        model_provider: Callable[[], str] | None = None,
        adapter_factory: Callable[[str, dict[str, Any]], BaseChannel] | None = None,
        log: Callable[[str], None] | None = None,
        approval_timeout_s: float = APPROVAL_TIMEOUT_S,
        clarify_timeout_s: float = CLARIFY_TIMEOUT_S,
        clean_text: Callable[[str], str] | None = None,
        scheduler: Any = None,
        business: Any = None,
        on_inbound: Callable[[InboundMessage, str], Any] | None = None,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.store = ChannelStore(self.data_dir)
        self.sessions = sessions
        self._send = send
        self._on_history = on_history_changed
        self._model_provider = model_provider
        self._factory = adapter_factory or default_adapter_factory
        self._log = log or (lambda _msg: None)
        self._clean_text = clean_text
        self.scheduler = scheduler
        self.business = business
        self._on_inbound = on_inbound
        self.approval_timeout_s = float(approval_timeout_s)
        self.clarify_timeout_s = float(clarify_timeout_s)

        self._config: dict[str, Any] = self.store.load()
        self._bindings: dict[str, dict[str, Any]] = dict(self._config.get("bindings") or {})
        self._channels: dict[str, BaseChannel] = {}
        self._session_channels: dict[str, tuple[str, Any]] = {}
        self._chat_tasks: dict[str, asyncio.Task] = {}
        self._chat_queue: dict[str, deque[tuple[InboundMessage, str]]] = {}
        self._pending_approvals: dict[str, asyncio.Future] = {}
        self._pending_meta: dict[str, dict[str, Any]] = {}
        self._pending_by_chat: dict[str, list[str]] = {}
        self._pending_clarify: dict[str, list[asyncio.Future]] = {}
        self._unauth_seen: dict[str, float] = {}
        self._run_inputs: dict[str, str] = {}
        self._run_started: dict[str, float] = {}
        self._run_finals: dict[str, str] = {}
        self._bg_tasks: set[asyncio.Task] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.started = False

    # ================= 生命周期 =================
    async def start(self) -> None:
        if self.started:
            return
        self.started = True
        self._loop = asyncio.get_running_loop()
        self._apply_runtime_state()
        await self.push_state()

    async def shutdown(self) -> None:
        self.started = False
        for task in list(self._chat_tasks.values()):
            if not task.done():
                task.cancel()
        tasks = [t for t in self._chat_tasks.values() if not t.done()]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for task in list(self._bg_tasks):
            if not task.done():
                task.cancel()
        self._stop_channels()

    def _stop_channels(self) -> None:
        for ch in list(self._channels.values()):
            try:
                ch.stop()
            except Exception as exc:  # noqa: BLE001
                self._log(f"channel stop failed ({ch.platform}): {exc}")
        self._channels = {}

    def _apply_runtime_state(self) -> None:
        self._stop_channels()
        self._session_channels.clear()
        if not self._config.get("enabled", True):
            return
        for name in PLATFORMS:
            pcfg = self._config["platforms"].get(name) or {}
            if not pcfg.get("enabled"):
                continue
            try:
                channel = self._factory(name, pcfg)
            except Exception as exc:  # noqa: BLE001
                self._log(f"channel create failed ({name}): {exc}")
                continue
            self._channels[name] = channel
            try:
                channel.start(self._threadsafe_on_message, self._threadsafe_on_action)
            except Exception as exc:  # noqa: BLE001
                channel.last_error = f"启动失败：{exc}"
                channel.running = False

    # 线程 → 主循环
    def _threadsafe_on_message(self, msg: InboundMessage) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self.handle_inbound(msg), loop)

    def _threadsafe_on_action(self, action: ChannelAction) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        asyncio.run_coroutine_threadsafe(self.handle_action(action), loop)

    # ================= 配置 =================
    def public_config(self) -> dict[str, Any]:
        return public_config(self._config)

    async def update_config(self, patch: Any) -> dict[str, Any]:
        cfg = await asyncio.to_thread(self.store.update, patch or {})
        self._config = cfg
        self._bindings = dict(cfg.get("bindings") or {})
        self._apply_runtime_state()
        await self.push_state()
        if self.scheduler is not None:
            try:
                await self.scheduler.push_state()
            except Exception as exc:  # noqa: BLE001 - 通道重载后推送失败不影响配置返回
                self._log(f"channel state push failed: {exc}")
        return cfg

    def _persist_bindings(self) -> None:
        self._config["bindings"] = self._bindings
        try:
            self.store.save(self._config)
        except Exception as exc:  # noqa: BLE001
            self._log(f"channel bindings save failed: {exc}")

    # ================= 状态 =================
    def _platform_status(self) -> dict[str, Any]:
        bindings = list(self._bindings.values())
        out: dict[str, Any] = {}
        for name in PLATFORMS:
            pcfg = self._config["platforms"].get(name) or {}
            channel = self._channels.get(name)
            live = channel.status() if channel is not None else {}
            out[name] = {
                "platform": name,
                "label": LABELS[name],
                "interactive": name in INTERACTIVE_PLATFORMS,
                "enabled": bool(pcfg.get("enabled")),
                "configured": platform_configured(name, pcfg),
                "running": bool(live.get("running")),
                "ok": bool(live.get("ok")),
                "error": str(live.get("error") or ""),
                "detail": str(live.get("detail") or ""),
                "username": str(live.get("username") or ""),
                "bound_chats": sum(1 for b in bindings if b.get("platform") == name),
            }
        return out

    def status_payload(self) -> dict[str, Any]:
        pub = public_config(self._config)
        return {
            "type": "channel.state",
            "enabled": bool(self._config.get("enabled", True)),
            "started": self.started,
            "notify": dict(self._config.get("notify") or {}),
            "platforms": self._platform_status(),
            "bindings": pub["bindings"],
            "running_chats": sum(1 for t in self._chat_tasks.values() if not t.done()),
            "pending_approvals": len(self._pending_approvals),
        }

    async def _emit(self, msg: dict[str, Any]) -> None:
        try:
            await self._send({"v": PROTOCOL_VERSION, **msg})
        except Exception as exc:  # noqa: BLE001
            self._log(f"channel send failed: {exc}")

    async def push_state(self) -> None:
        await self._emit(self.status_payload())

    async def _ack(self, command: str, ok: bool, message: str = "") -> None:
        await self._emit({"type": "channel.ack", "command": command, "ok": ok, "message": message})

    async def handle(self, typ: str, cmd: dict[str, Any]) -> None:
        """runtime 侧 channel.* 命令入口。"""
        if typ in ("channel.state", "channel.list"):
            await self.push_state()
            return
        if typ == "channel.config_get":
            await self._emit({"type": "channel.config", "config": self.public_config()})
            return
        if typ in ("channel.config_set", "channel.reload"):
            patch = cmd.get("patch") if isinstance(cmd.get("patch"), dict) else {}
            try:
                await self.update_config(patch)
            except Exception as exc:  # noqa: BLE001
                await self._ack(typ, False, f"保存失败：{exc}")
                return
            await self._emit({"type": "channel.config", "config": self.public_config()})
            await self._ack(typ, True, "已保存并重载" if typ == "channel.config_set" else "已重新加载")
            return
        if typ == "channel.test":
            platform = str(cmd.get("platform") or "")
            ok, message = await self.test_platform(platform)
            await self._ack("channel.test", ok, message)
            await self.push_state()
            return
        await self._ack(typ, False, f"未知命令：{typ}")

    async def test_platform(self, platform: str) -> tuple[bool, str]:
        if platform not in PLATFORMS:
            return False, f"未知平台：{platform}"
        pcfg = self._config["platforms"].get(platform) or {}
        if pcfg.get("enabled"):
            channel = self._channels.get(platform)
            if channel is None:
                return False, "平台已启用但尚未加载，请先保存并重载"
            ok, message = await asyncio.to_thread(channel.test)
            return bool(ok), str(message)
        # 未启用时也可测试凭证：临时构造适配器（只读，不改配置）
        if not platform_configured(platform, pcfg):
            return False, "还没有填写凭证"
        try:
            temp = self._factory(platform, pcfg)
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)
        ok, message = await asyncio.to_thread(temp.test)
        return bool(ok), str(message)

    # ================= 出站推送（定时 / 事件任务结果） =================
    def notify_target_options(self) -> list[dict[str, Any]]:
        """给定时任务页选择用的推送目标列表（只列已配置的平台/聊天）。"""
        out: list[dict[str, Any]] = []
        ready_any = False
        for name in PLATFORMS:
            pcfg = self._config["platforms"].get(name) or {}
            if not platform_configured(name, pcfg):
                continue
            ch = self._channels.get(name)
            ready = bool(self._config.get("enabled", True) and pcfg.get("enabled")
                         and ch is not None and ch.running)
            if name == "telegram":
                chats: dict[str, str] = {}
                default_chat = str(pcfg.get("notify_chat_id") or "").strip()
                if default_chat:
                    chats[default_chat] = "Telegram · 通知聊天"
                for binding in self._bindings.values():
                    if binding.get("platform") != "telegram":
                        continue
                    cid = str(binding.get("chat_id") or "").strip()
                    if not cid:
                        continue
                    title = str(binding.get("title") or "").replace("📱 ", "")
                    chats.setdefault(cid, f"Telegram · {title or cid}")
                for cid, label in chats.items():
                    out.append({
                        "id": f"telegram:{cid}", "label": label,
                        "platform": "telegram", "ready": ready,
                    })
                    ready_any = ready_any or ready
                if not chats:
                    out.append({
                        "id": "telegram", "label": "Telegram（未填通知聊天，先与机器人对话）",
                        "platform": "telegram", "ready": False,
                    })
            else:
                out.append({
                    "id": name, "label": f"{LABELS.get(name, name)} 群机器人",
                    "platform": name, "ready": ready,
                })
                ready_any = ready_any or ready
        if out:
            out.insert(0, {
                "id": "all", "label": "全部已启用推送通道",
                "platform": "all", "ready": ready_any,
            })
        return out

    def _resolve_push_targets(self, specs: list[str] | tuple[str, ...] | None
                              ) -> tuple[list[tuple[str, BaseChannel, str]], list[str]]:
        """把目标字符串解析成 (target_id, channel, chat_id)；返回可用列表与失败说明。"""
        targets: list[tuple[str, BaseChannel, str]] = []
        errors: list[str] = []
        if not self._config.get("enabled", True):
            return [], ["消息通道总开关已关闭"]
        seen: set[tuple[str, str]] = set()
        for raw in specs or []:
            spec = str(raw or "").strip()
            if not spec:
                continue
            if spec == "all":
                tg = self._channels.get("telegram")
                if tg is not None and tg.running:
                    cid = str((self._config["platforms"].get("telegram") or {}).get("notify_chat_id") or "").strip()
                    if cid:
                        key = ("telegram", cid)
                        if key not in seen:
                            seen.add(key)
                            targets.append((f"telegram:{cid}", tg, cid))
                for name in WEBHOOK_PLATFORMS:
                    ch = self._channels.get(name)
                    if ch is not None and ch.running:
                        key = (name, "")
                        if key not in seen:
                            seen.add(key)
                            targets.append((name, ch, ""))
                continue
            platform, _, chat_id = spec.partition(":")
            ch = self._channels.get(platform)
            if ch is None or not ch.running:
                errors.append(f"{spec}：通道未启用或未连接")
                continue
            if platform == "telegram" and not chat_id.strip():
                chat_id = str((self._config["platforms"].get("telegram") or {}).get("notify_chat_id") or "").strip()
                if not chat_id:
                    errors.append(f"{spec}：没有可用的 Telegram 通知聊天 ID")
                    continue
            key = (platform, chat_id.strip())
            if key in seen:
                continue
            seen.add(key)
            targets.append((spec, ch, chat_id.strip()))
        if not targets and not errors:
            errors.append("没有可用的推送目标")
        return targets, errors

    @staticmethod
    def _inline_artifact_preview(files: list[dict[str, Any]]) -> str:
        """不支持文件直传的群机器人：文本类小文件内联预览，其余列出文件名。"""
        blocks: list[str] = []
        exts = {".txt", ".md", ".py", ".js", ".ts", ".json", ".csv", ".html", ".log"}
        for item in files[:3]:
            path = Path(str(item.get("path") or ""))
            name = str(item.get("name") or path.name or "文件")
            try:
                if path.suffix.lower() in exts and path.is_file() and path.stat().st_size <= 50_000:
                    text = path.read_text(encoding="utf-8", errors="replace")
                    if len(text) > 700:
                        text = text[:700] + "\n…（已截断）"
                    blocks.append(f"--- 产物 {name} ---\n{text}")
                else:
                    blocks.append(f"（当前平台不支持文件直传，产物：{name}，请在 YoAi 本地查看）")
            except OSError:
                blocks.append(f"（产物读取失败：{name}）")
        if not files or len(files) > 3:
            if len(files) > 3:
                blocks.append(f"…另有 {len(files) - 3} 个产物文件")
        note = "\n\n".join(blocks)
        return f"\n\n{note[:2200]}" if note else ""

    async def push(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        """统一出站：按目标发送文本，必要时附带本地文件；返回每个目标的结果。"""
        text = str(payload.get("text") or "")
        if not text.strip():
            return []
        raw_files = payload.get("files") if isinstance(payload.get("files"), list) else []
        files = [f for f in raw_files if isinstance(f, dict) and f.get("path")][:5]
        retry_job_id = str(payload.get("retry_job_id") or "")
        approval = payload.get("approval") if isinstance(payload.get("approval"), dict) else None
        approval_task_id = str((approval or {}).get("task_id") or "")
        targets, errors = self._resolve_push_targets(payload.get("targets"))
        results: list[dict[str, Any]] = [{"target": "?", "ok": False, "error": e} for e in errors]

        async def _one(target_id: str, ch: BaseChannel, chat_id: str) -> dict[str, Any]:
            send_text = text
            if files and not ch.supports_files:
                send_text += self._inline_artifact_preview(files)
            buttons = None
            if approval_task_id and ch.interactive:
                buttons = [[
                    {"text": "✅ 批准继续", "callback_data": f"bab:{approval_task_id}:1"},
                    {"text": "❌ 驳回停止", "callback_data": f"bab:{approval_task_id}:0"},
                ]]
            elif retry_job_id and ch.interactive:
                buttons = [[{"text": "🔁 重试", "callback_data": f"jbr:{retry_job_id}"}]]
            try:
                sent = await asyncio.to_thread(ch.send_text, chat_id, send_text, buttons=buttons)
            except Exception as exc:  # noqa: BLE001
                return {"target": target_id, "ok": False, "error": f"发送失败：{exc}"}
            if sent is None:
                return {"target": target_id, "ok": False,
                        "error": ch.last_error or "发送失败"}
            result: dict[str, Any] = {"target": target_id, "ok": True}
            if files and ch.supports_files:
                paths = [str(f.get("path") or "") for f in files]
                try:
                    count, err = await asyncio.to_thread(
                        ch.send_files, chat_id, paths, caption="📎 产物文件")
                except Exception as exc:  # noqa: BLE001
                    count, err = 0, str(exc)
                result["files_sent"] = count
                if count < len(paths):
                    result["ok"] = False
                    result["error"] = err or f"仅发送了 {count}/{len(paths)} 个产物文件"
            return result

        if targets:
            results.extend(await asyncio.gather(*(_one(t, ch, cid) for t, ch, cid in targets)))
        for item in results:
            if not item.get("ok"):
                self._log(f"channel push failed ({item.get('target')}): {item.get('error')}")
        return results

    # ================= 会话绑定 =================
    def is_session(self, session_id: str) -> bool:
        sid = str(session_id or "")
        return bool(sid) and any(
            str(b.get("session_id") or "") == sid for b in self._bindings.values()
        )

    def owns(self, agent: Any) -> bool:
        agents = getattr(self.sessions, "_agents", {}) or {}
        return agent is not None and any(
            agents.get(str(b.get("session_id") or "")) is agent
            for b in self._bindings.values()
        )

    def _key_for_session(self, session_id: str) -> str:
        sid = str(session_id or "")
        for key, binding in self._bindings.items():
            if str(binding.get("session_id") or "") == sid:
                return key
        return ""

    def _smart_policy(self) -> Any:
        try:
            from yai_core.policy import AllowlistPolicy
            from yoai import bootstrap
            allowed = set(getattr(bootstrap, "_SMART_ALLOWED", set()))
            return AllowlistPolicy(mode="auto", allowed=allowed)
        except Exception as exc:  # noqa: BLE001
            self._log(f"channel policy build failed: {exc}")
            return None

    def channel_for_session(self, session_id: str) -> Any:
        key = self._key_for_session(session_id)
        if not key:
            return None
        cached = self._session_channels.get(session_id)
        if cached is not None and cached[0] == key:
            return cached[1]
        from yai_core.sidecar.channel import SidecarChannel
        channel = SidecarChannel(self._request_host_for(key))
        self._session_channels[session_id] = (key, channel)
        return channel

    def agent_overrides(self, session_id: str) -> dict[str, Any]:
        overrides: dict[str, Any] = {}
        channel = self.channel_for_session(session_id)
        if channel is not None:
            overrides["channel"] = channel
        policy = self._smart_policy()
        if policy is not None:
            overrides["policy"] = policy
        return overrides

    def _session_title(self, platform: str, msg: InboundMessage) -> str:
        who = msg.chat_title or msg.user_name or msg.chat_id
        prefix = "群" if msg.chat_type != "private" else ""
        return f"📱 {LABELS.get(platform, platform)}{prefix} · {who}"[:48]

    def _create_bound_session(self, title: str) -> Any:
        current = getattr(self.sessions, "current", None)
        previous = getattr(current, "id", None) if current is not None else None
        session = self.sessions.create(title)
        if previous and previous != session.id and self.sessions.get(previous) is not None:
            try:
                self.sessions.switch(previous)
            except Exception as exc:  # noqa: BLE001 - 切回旧会话失败只记录
                self._log(f"channel session restore failed ({previous}): {exc}")
        return session

    def _ensure_binding(self, key: str, platform: str, msg: InboundMessage) -> dict[str, Any]:
        binding = self._bindings.get(key)
        sid = str((binding or {}).get("session_id") or "")
        if binding is not None and sid and self.sessions.get(sid) is not None:
            return binding
        title = self._session_title(platform, msg)
        session = self._create_bound_session(title)
        binding = {
            "platform": platform,
            "chat_id": msg.chat_id,
            "session_id": session.id,
            "title": title,
            "user_name": msg.user_name or msg.chat_title,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        self._bindings[key] = binding
        if len(self._bindings) > MAX_BINDINGS:
            oldest = min(self._bindings, key=lambda k: self._bindings[k].get("created_at") or "")
            if oldest != key:
                self._bindings.pop(oldest, None)
        self._persist_bindings()
        return binding

    # ================= 入站 =================
    def _is_user_authorized(self, platform: str, user_id: str) -> bool:
        if platform != "telegram":
            return False
        pcfg = self._config["platforms"].get(platform) or {}
        allowed = {str(x) for x in (pcfg.get("allowed_users") or [])}
        return bool(allowed) and str(user_id) in allowed

    async def _send_plain(self, ch: BaseChannel | None, chat_id: str, text: str) -> None:
        if ch is None or not text:
            return
        try:
            await asyncio.to_thread(ch.send_text, chat_id, text)
        except Exception as exc:  # noqa: BLE001
            self._log(f"channel reply failed: {exc}")

    async def handle_inbound(self, msg: InboundMessage) -> None:
        platform = msg.platform
        ch = self._channels.get(platform)
        if ch is None:
            return
        text = (msg.text or "").strip()
        if not text:
            if self._is_user_authorized(platform, msg.user_id):
                await self._send_plain(ch, msg.chat_id, "目前只支持文字消息，请直接发文字。")
            return
        # 群聊：只响应 @机器人 或斜杠指令，避免在群里乱插话
        if msg.chat_type != "private":
            username = str(getattr(ch, "username", "") or "")
            mentioned = False
            if username:
                pattern = re.compile(rf"@{re.escape(username)}\b", re.IGNORECASE)
                if pattern.search(text):
                    mentioned = True
                    text = pattern.sub("", text).strip()
            if not mentioned and not text.startswith("/"):
                return
            if not text:
                return
        if not self._is_user_authorized(platform, msg.user_id):
            await self._reply_unauthorized(ch, platform, msg)
            return
        key = f"{platform}:{msg.chat_id}"

        # 有待审批：只认按钮或带短码的文字回复（「允许 AB12CD」/「拒绝 AB12CD」）
        pending_tokens = [t for t in self._pending_by_chat.get(key, [])
                          if t in self._pending_approvals]
        if pending_tokens and not text.startswith("/"):
            match = _APPROVAL_REPLY_RE.match(text.strip())
            codes = [f"{t[:APPROVAL_CODE_LEN].upper()}" for t in pending_tokens]
            if match:
                word, code = match.group(1).lower(), match.group(2).upper()
                token = next(
                    (t for t in pending_tokens
                     if t[:APPROVAL_CODE_LEN].upper() == code),
                    None,
                )
                if token is not None:
                    fut = self._pending_approvals.get(token)
                    if fut is not None and not fut.done():
                        fut.set_result(word in APPROVE_WORDS)
                    return
                await self._send_plain(
                    ch, msg.chat_id,
                    f"审批短码 {code} 不匹配当前待审批（{', '.join(codes)}）；"
                    "请点消息上的按钮，或回复「允许 短码」/「拒绝 短码」。")
                return
            await self._send_plain(
                ch, msg.chat_id,
                "当前有待确认的审批（短码：" + ", ".join(codes) + "）：请点消息上的按钮，"
                "或回复「允许 短码」/「拒绝 短码」；发送 /stop 可取消任务。")
            return

        # 有待回答的澄清问题：下一条消息就是回答
        clarify = self._pending_clarify.get(key)
        if clarify and not text.startswith("/"):
            for fut in list(clarify):
                if not fut.done():
                    fut.set_result(text)
            self._pending_clarify.pop(key, None)
            await self._send_plain(ch, msg.chat_id, "✅ 已收到回答，继续处理。")
            return

        if text.startswith("/"):
            if await self._handle_command(key, ch, msg, text):
                return

        await self._emit_inbound_event(msg, text)
        await self._enqueue(key, ch, msg, text)

    async def _reply_unauthorized(self, ch: BaseChannel, platform: str, msg: InboundMessage) -> None:
        seen_key = f"{platform}:{msg.user_id}"
        now = time.monotonic()
        last = self._unauth_seen.get(seen_key)
        # 不能拿 0.0 当"从未回复"：新开机机器 monotonic 可能小于 60 秒
        if last is not None and now - last < 60.0:
            return
        self._unauth_seen[seen_key] = now
        reply = UNAUTH_REPLY.format(
            user_id=msg.user_id, label=LABELS.get(platform, platform))
        if len(self._unauth_seen) > 200:
            self._unauth_seen.clear()
        await self._send_plain(ch, msg.chat_id, reply)

    # ================= 指令 =================
    async def _handle_command(self, key: str, ch: BaseChannel,
                              msg: InboundMessage, text: str) -> bool:
        parts = text.split(None, 1)
        cmd = parts[0].split("@")[0].lower()
        platform = msg.platform
        if cmd == "/start" or cmd == "/help":
            await self._send_plain(ch, msg.chat_id, HELP_TEXT)
            return True
        if cmd == "/task":
            body = text.split(None, 1)[1].strip() if len(text.split(None, 1)) > 1 else ""
            if not body:
                await self._send_plain(ch, msg.chat_id, "用法：/task 任务内容")
                return True
            await self._enqueue(key, ch, msg, body)
            return True
        if cmd in ("/schedule", "/jobs", "/job", "/retry"):
            handled = await self._handle_scheduler_command(cmd, ch, msg, text)
            if handled:
                return True
        if cmd == "/biz":
            return await self._handle_business_command(ch, msg, text)
        if cmd == "/whoami":
            await self._send_plain(
                ch, msg.chat_id,
                f"平台：{LABELS.get(platform, platform)}\n"
                f"用户 ID：{msg.user_id}\n聊天 ID：{msg.chat_id}\n"
                f"聊天类型：{'私聊' if msg.chat_type == 'private' else '群聊'}")
            return True
        if cmd == "/new":
            self._chat_queue.pop(key, None)
            # 强制新建绑定会话（替换旧绑定，旧会话历史仍保留在会话列表里）
            title = self._session_title(platform, msg)
            session = self._create_bound_session(title)
            self._bindings[key] = {
                "platform": platform,
                "chat_id": msg.chat_id,
                "session_id": session.id,
                "title": title,
                "user_name": msg.user_name or msg.chat_title,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            self._persist_bindings()
            await self._on_history_changed()
            running = self._chat_tasks.get(key)
            note = "（当前任务仍在旧会话里运行）" if running is not None and not running.done() else ""
            await self._send_plain(ch, msg.chat_id, f"🆕 已开启新会话：{title}{note}")
            return True
        if cmd == "/stop":
            queue = self._chat_queue.get(key)
            cleared = 0
            if queue:
                cleared = len(queue)
                queue.clear()
            task = self._chat_tasks.get(key)
            if task is not None and not task.done():
                task.cancel()
                await self._send_plain(ch, msg.chat_id, "⏹ 已停止当前任务。")
            else:
                await self._send_plain(ch, msg.chat_id, "当前没有正在运行的任务。")
            if cleared:
                await self._send_plain(ch, msg.chat_id, f"已清空 {cleared} 条排队消息。")
            return True
        if cmd == "/status":
            binding = self._bindings.get(key) or {}
            sid = str(binding.get("session_id") or "")
            session = self.sessions.get(sid) if sid else None
            title = getattr(session, "name", "") or binding.get("title") or "（未绑定）"
            task = self._chat_tasks.get(key)
            running = task is not None and not task.done()
            queue_len = len(self._chat_queue.get(key) or [])
            model = ""
            if self._model_provider is not None:
                try:
                    model = str(self._model_provider() or "")
                except Exception:  # noqa: BLE001
                    model = ""
            lines = [
                f"平台：{LABELS.get(platform, platform)}",
                f"会话：{title}",
                f"状态：{'运行中' if running else '空闲'}",
                f"排队：{queue_len} 条",
            ]
            if model:
                lines.append(f"模型：{model}")
            await self._send_plain(ch, msg.chat_id, "\n".join(lines))
            return True
        await self._send_plain(ch, msg.chat_id, f"未知指令 {cmd}。发送 /help 查看可用指令。")
        return True

    async def _emit_inbound_event(self, msg: InboundMessage, text: str) -> None:
        if self._on_inbound is None:
            return
        try:
            res = self._on_inbound(msg, text)
            if inspect.isawaitable(res):
                await res
        except Exception as exc:  # noqa: BLE001
            self._log(f"inbound event callback failed: {exc}")

    def _find_business_task(self, query: str) -> tuple[Any, str]:
        business = self.business
        if business is None:
            return None, "业务任务中心未开启（YOAI_BUSINESS=0 或初始化失败）。"
        q = query.strip()
        if not q:
            return None, "请带上业务任务 id。"
        tasks = business.store.list()
        exact = next((t for t in tasks if t.id == q), None)
        if exact is not None:
            return exact, ""
        matches = [t for t in tasks if t.id.startswith(q) or q.lower() in t.title.lower()]
        if len(matches) == 1:
            return matches[0], ""
        if not matches:
            return None, f"找不到业务任务 {q}，发送 /biz 查看列表。"
        ids = "、".join(t.id for t in matches[:5])
        return None, f"匹配到多个业务任务：{ids}，请写完整 id。"

    async def _handle_business_command(self, ch: BaseChannel,
                                       msg: InboundMessage, text: str) -> bool:
        business = self.business
        if business is None:
            await self._send_plain(ch, msg.chat_id, "业务任务中心未开启（YOAI_BUSINESS=0 或初始化失败）。")
            return True
        parts = text.split(None, 2)
        sub = parts[1].lower() if len(parts) > 1 else "list"
        arg = parts[2].strip() if len(parts) > 2 else ""
        if sub in ("list", "ls", "列表"):
            tasks = business.store.list()
            if not tasks:
                await self._send_plain(ch, msg.chat_id, "还没有业务任务，请在 YoAi 业务任务页新建。")
                return True
            lines = [f"业务任务（{len(tasks)}）："]
            for task in tasks[:20]:
                status = {"draft": "草稿", "queued": "排队", "running": "运行中",
                          "waiting_approval": "待确认", "completed": "已完成",
                          "failed": "失败", "cancelled": "已取消"}.get(task.status, task.status)
                extra = ""
                if task.status == "waiting_approval" and isinstance(task.pending_approval, dict):
                    extra = f"｜待确认：{task.pending_approval.get('title', '')}"
                else:
                    retry_state = getattr(task, "retry_state", None)
                    if isinstance(retry_state, dict) and retry_state.get("next_retry_at"):
                        extra = (f"｜自动重试第 {retry_state.get('attempt', 1)}/"
                                 f"{retry_state.get('max', getattr(task, 'retry_max', 0))} 次：{retry_state.get('next_retry_at')}")
                lines.append(f"· {task.id}｜{task.title}｜{status}｜{task.trigger_text()}{extra}")
            if len(tasks) > 20:
                lines.append(f"…还有 {len(tasks) - 20} 个，请在 YoAi 业务任务页查看。")
            await self._send_plain(ch, msg.chat_id, "\n".join(lines))
            return True
        if sub in ("show", "detail", "详情", "查看"):
            task, err = self._find_business_task(arg)
            if task is None:
                await self._send_plain(ch, msg.chat_id, err or "找不到业务任务。")
                return True
            status = {"draft": "草稿", "queued": "排队", "running": "运行中",
                      "waiting_approval": "待确认", "completed": "已完成",
                      "failed": "失败", "cancelled": "已取消"}.get(task.status, task.status)
            lines = [
                f"业务任务「{task.title}」",
                f"id：{task.id}",
                f"状态：{status}｜进度：{task.completed_step_count()}/{len(task.steps)} 步",
                f"触发：{task.trigger_text()}",
            ]
            if task.description:
                lines.append(f"说明：{task.description[:200]}")
            if task.status == "waiting_approval" and isinstance(task.pending_approval, dict):
                lines.extend([
                    f"待确认：{task.pending_approval.get('title', '')}",
                    f"摘要：{str(task.pending_approval.get('summary') or '')[:500]}",
                    f"处理：/biz approve {task.id} 或 /biz reject {task.id}",
                ])
            retry_state = getattr(task, "retry_state", None)
            if isinstance(retry_state, dict) and retry_state.get("next_retry_at"):
                lines.append(
                    f"自动重试：第 {retry_state.get('attempt', 1)}/"
                    f"{retry_state.get('max', getattr(task, 'retry_max', 0))} 次，"
                    f"预计 {retry_state.get('next_retry_at')}")
            if task.last_error:
                lines.append(f"原因：{task.last_error[:300]}")
            if task.artifacts:
                names = "、".join(str(a.get("name") or "") for a in task.artifacts[:8] if isinstance(a, dict))
                lines.append(f"产物（{len(task.artifacts)}）：{names}")
            lines.append("可用指令：/biz run|approve|reject|retry|cancel " + task.id)
            await self._send_plain(ch, msg.chat_id, "\n".join(lines))
            return True
        if sub in ("run", "执行"):
            task, err = self._find_business_task(arg)
            if task is None:
                await self._send_plain(ch, msg.chat_id, err or "找不到业务任务。")
                return True
            try:
                note = business.enqueue(task.id, trigger="im")
            except Exception as exc:  # noqa: BLE001
                await self._send_plain(ch, msg.chat_id, f"无法启动：{exc}")
                return True
            await self._send_plain(ch, msg.chat_id, f"▶️ 「{task.title}」{note}；完成后按任务配置的 IM 目标推送。")
            return True
        if sub in ("approve", "ok", "批准", "允许", "reject", "驳回", "拒绝"):
            task, err = self._find_business_task(arg)
            if task is None:
                await self._send_plain(ch, msg.chat_id, err or "找不到业务任务。")
                return True
            approved = sub in ("approve", "ok", "批准", "允许")
            try:
                note = business.approve(
                    task.id, "", approved, note="IM 指令",
                    by=msg.user_name or msg.user_id or "IM 用户")
            except Exception as exc:  # noqa: BLE001
                await self._send_plain(ch, msg.chat_id, f"无法处理：{exc}")
                return True
            await self._send_plain(ch, msg.chat_id, f"{'✅' if approved else '❌'} 「{task.title}」：{note}")
            return True
        if sub in ("retry", "重试"):
            task, err = self._find_business_task(arg)
            if task is None:
                await self._send_plain(ch, msg.chat_id, err or "找不到业务任务。")
                return True
            try:
                note = business.enqueue(task.id, resume=True, trigger="im")
            except Exception as exc:  # noqa: BLE001
                await self._send_plain(ch, msg.chat_id, f"无法重试：{exc}")
                return True
            await self._send_plain(ch, msg.chat_id, f"🔁 「{task.title}」：{note}")
            return True
        if sub in ("cancel", "取消"):
            task, err = self._find_business_task(arg)
            if task is None:
                await self._send_plain(ch, msg.chat_id, err or "找不到业务任务。")
                return True
            try:
                note = await business.cancel_task(task.id)
            except Exception as exc:  # noqa: BLE001
                await self._send_plain(ch, msg.chat_id, f"无法取消：{exc}")
                return True
            await self._send_plain(ch, msg.chat_id, f"⏹ 「{task.title}」：{note}")
            return True
        await self._send_plain(
            ch, msg.chat_id,
            "用法：/biz [list]｜/biz show <id>｜/biz run <id>｜/biz approve|reject <id>｜/biz retry <id>｜/biz cancel <id>")
        return True

    async def _handle_scheduler_command(self, cmd: str, ch: BaseChannel,
                                        msg: InboundMessage, text: str) -> bool:
        scheduler = self.scheduler
        if scheduler is None or getattr(scheduler, "engine", None) is None:
            await self._send_plain(ch, msg.chat_id, "定时任务未开启（YOAI_SCHEDULER=0 或初始化失败）。")
            return True
        from yoai.scheduler.im_commands import job_name_from_prompt, parse_schedule_command
        from yoai.scheduler.models import Job, SchedulerError
        from yoai.scheduler.tools import _fmt
        from yoai.scheduler.triggers import describe

        parts = text.split(None, 1)
        rest = parts[1].strip() if len(parts) > 1 else ""
        if cmd == "/schedule":
            try:
                trigger, prompt = parse_schedule_command(rest)
                job = scheduler.engine.add_job(Job(
                    name=job_name_from_prompt(prompt), prompt=prompt, trigger=trigger,
                    notify_targets=[f"{msg.platform}:{msg.chat_id}"],
                    notify_on=["ok", "failed"], created_by="im",
                ))
            except SchedulerError as exc:
                await self._send_plain(ch, msg.chat_id, f"没有创建：{exc}")
                return True
            except Exception as exc:  # noqa: BLE001
                await self._send_plain(ch, msg.chat_id, f"创建失败：{type(exc).__name__}: {exc}")
                return True
            await scheduler.push_state()
            next_text = _fmt(job.next_fire_at, job.trigger.tz) if job.next_fire_at else "—"
            await self._send_plain(
                ch, msg.chat_id,
                f"🆕 已创建定时任务「{job.name}」（id {job.id}）\n"
                f"规则：{describe(job.trigger)}\n下次：{next_text}\n"
                f"结果会推送到当前聊天；失败时可直接点重试或发送 /retry {job.id}。")
            return True
        if cmd == "/jobs":
            jobs = scheduler.store.list_jobs()
            if not jobs:
                await self._send_plain(ch, msg.chat_id, "还没有定时任务。用 /schedule 规则 任务内容 创建。")
                return True
            lines = [f"定时任务（{len(jobs)}）："]
            for job in jobs[:20]:
                state = "开启" if job.enabled else "暂停"
                nxt = _fmt(job.next_fire_at, job.trigger.tz) if job.enabled and job.next_fire_at else "—"
                lines.append(f"· {job.id}｜{job.name}｜{describe(job.trigger)}｜{state}｜下次 {nxt}")
            if len(jobs) > 20:
                lines.append(f"…还有 {len(jobs) - 20} 个，请在 YoAi 定时任务页查看。")
            await self._send_plain(ch, msg.chat_id, "\n".join(lines))
            return True
        if cmd == "/retry":
            job_id = rest.split()[0] if rest else ""
            if not job_id:
                await self._send_plain(ch, msg.chat_id, "用法：/retry <任务 id>")
                return True
            return await self._im_run_job(ch, msg, job_id, retry=True)
        # /job run|off|on|delete <id>
        sub = rest.split()
        if len(sub) < 2:
            await self._send_plain(ch, msg.chat_id, "用法：/job run|off|on|delete <任务 id>")
            return True
        action, job_id = sub[0].lower(), sub[1]
        if action in ("run", "retry"):
            return await self._im_run_job(ch, msg, job_id, retry=action == "retry")
        job = scheduler.store.get(job_id)
        if job is None:
            await self._send_plain(ch, msg.chat_id, f"找不到定时任务 {job_id}，发送 /jobs 查看 id。")
            return True
        try:
            if action in ("off", "pause"):
                scheduler.engine.set_enabled(job_id, False)
                reply = f"⏸ 已暂停「{job.name}」。"
            elif action in ("on", "resume"):
                scheduler.engine.set_enabled(job_id, True)
                reply = f"▶️ 已恢复「{job.name}」。"
            elif action in ("delete", "del", "remove"):
                scheduler.engine.cancel_run(job_id)
                scheduler.engine.remove_job(job_id)
                reply = f"🗑 已删除「{job.name}」。"
            else:
                await self._send_plain(ch, msg.chat_id, "用法：/job run|off|on|delete <任务 id>")
                return True
        except SchedulerError as exc:
            await self._send_plain(ch, msg.chat_id, f"没有修改：{exc}")
            return True
        await scheduler.push_state()
        await self._send_plain(ch, msg.chat_id, reply)
        return True

    async def _im_run_job(self, ch: BaseChannel, msg: InboundMessage,
                          job_id: str, *, retry: bool = False) -> bool:
        scheduler = self.scheduler
        job = scheduler.store.get(job_id) if scheduler is not None else None
        if job is None:
            await self._send_plain(ch, msg.chat_id, f"找不到定时任务 {job_id}，发送 /jobs 查看 id。")
            return True
        try:
            run_id = await scheduler.engine.run_now(job_id)
        except Exception as exc:  # noqa: BLE001
            await self._send_plain(ch, msg.chat_id, f"运行失败：{exc}")
            return True
        note = "已重新开始运行" if retry else "已开始运行"
        if not run_id:
            note = "已排队，等当前任务结束后马上运行"
        await self._send_plain(ch, msg.chat_id, f"🔁 「{job.name}」{note}，结果会推送到这个聊天。")
        return True

    # ================= 任务队列（按聊天串行） =================
    async def _enqueue(self, key: str, ch: BaseChannel, msg: InboundMessage, text: str) -> None:
        task = self._chat_tasks.get(key)
        if task is not None and not task.done():
            queue = self._chat_queue.setdefault(key, deque())
            if len(queue) >= MAX_CHAT_QUEUE:
                await self._send_plain(
                    ch, msg.chat_id,
                    f"排队已满（最多 {MAX_CHAT_QUEUE} 条），等前面的任务跑完或发送 /stop 再发。")
                return
            queue.append((msg, text))
            await self._send_plain(
                ch, msg.chat_id, f"已排队（前面还有 {len(queue)} 条）。")
            return
        self._start_chat_task(key, ch, msg, text)

    def _start_chat_task(self, key: str, ch: BaseChannel,
                         msg: InboundMessage, text: str) -> None:
        task = asyncio.create_task(self._run_chat(key, ch, msg, text))
        self._chat_tasks[key] = task

        def _done(_t: asyncio.Task) -> None:
            if self._chat_tasks.get(key) is task:
                self._chat_tasks.pop(key, None)
            queue = self._chat_queue.get(key)
            if queue and self.started:
                next_msg, next_text = queue.popleft()
                if not queue:
                    self._chat_queue.pop(key, None)
                self._start_chat_task(key, ch, next_msg, next_text)

        task.add_done_callback(_done)

    async def _typing_loop(self, ch: BaseChannel, chat_id: str, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await asyncio.to_thread(ch.send_typing, chat_id)
            except Exception:  # noqa: BLE001
                pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=4.0)
            except asyncio.TimeoutError:
                continue

    def _channel_prompt(self, platform: str, msg: InboundMessage, text: str) -> str:
        label = LABELS.get(platform, platform)
        if msg.chat_type != "private":
            who = msg.chat_title or "群聊"
            return f"[消息通道 · {label} · {who} · {msg.user_name or msg.user_id}]\n{text}"
        return f"[消息通道 · {label}]\n{text}"

    async def _run_chat(self, key: str, ch: BaseChannel,
                        msg: InboundMessage, text: str) -> None:
        typing_stop = asyncio.Event()
        typing_task: asyncio.Task | None = None
        if ch.interactive:
            typing_task = asyncio.create_task(self._typing_loop(ch, msg.chat_id, typing_stop))
        sid = ""
        try:
            binding = self._ensure_binding(key, msg.platform, msg)
            sid = str(binding.get("session_id") or "")
            if not sid or self.sessions.get(sid) is None:
                await self._send_plain(ch, msg.chat_id, "⚠️ 会话不可用，请发送 /new 重试。")
                return
            agent = self.sessions.agent_for(sid)
            prompt = self._channel_prompt(msg.platform, msg, text)
            final_text, stream, status, errors = "", "", "", []
            try:
                async for ev in agent.astream(prompt):
                    name = _event_name(ev)
                    data = dict(getattr(ev, "data", {}) or {})
                    if name == "delta":
                        stream += str(data.get("text", "") or "")
                    elif name == "error":
                        errors.append(str(data.get("message") or data.get("error") or data)[:300])
                    elif name == "done":
                        final_text = str(data.get("final_text", "") or "")
                        status = str(data.get("status", "ok") or "ok")
            except asyncio.CancelledError:
                raise
            out = final_text if final_text.strip() else stream
            if self._clean_text is not None:
                try:
                    out = self._clean_text(out)
                except Exception:  # noqa: BLE001
                    pass
            out = out.strip()
            if not out:
                out = "；".join(errors) if errors else "（没有输出）"
            elif status not in ("", "ok") and errors:
                out = f"{out}\n（错误：{'；'.join(errors)}）"
            elif status not in ("", "ok"):
                out = f"{out}\n（状态：{status}）"
            await self._send_plain(ch, msg.chat_id, out)
            try:
                self.sessions.touch(sid, delta=2)
            except Exception as exc:  # noqa: BLE001 - 会话计数更新失败不影响回复
                self._log(f"channel session touch failed ({sid}): {exc}")
            await self._on_history_changed()
        except Exception as exc:  # noqa: BLE001
            self._log(f"channel run failed ({key}): {exc}")
            await self._send_plain(ch, msg.chat_id, f"⚠️ 处理失败：{type(exc).__name__}: {str(exc)[:200]}")
        finally:
            typing_stop.set()
            if typing_task is not None:
                typing_task.cancel()
                try:
                    await typing_task
                except BaseException:  # noqa: BLE001
                    pass

    async def _on_history_changed(self) -> None:
        if self._on_history is None:
            return
        try:
            res = self._on_history()
            if inspect.isawaitable(res):
                await res
        except Exception as exc:  # noqa: BLE001
            self._log(f"channel history refresh failed: {exc}")

    # ================= 审批 / 澄清 =================
    def _request_host_for(self, key: str):
        async def request_host(kind: str, payload: dict[str, Any]) -> Any:
            binding = self._bindings.get(key) or {}
            platform = str(binding.get("platform") or "")
            chat_id = str(binding.get("chat_id") or "")
            ch = self._channels.get(platform)
            if not chat_id or ch is None:
                return False if kind == "approval/request" else ""
            if kind == "approval/request":
                return await self._ask_approval(key, ch, chat_id, payload)
            if kind == "clarify/request":
                return await self._ask_clarify(key, ch, chat_id, payload)
            return False if kind == "approval/request" else ""
        return request_host

    async def _ask_approval(self, key: str, ch: BaseChannel, chat_id: str,
                            payload: dict[str, Any]) -> bool:
        loop = asyncio.get_running_loop()
        tool = str(payload.get("tool") or payload.get("name") or "")
        question = str(payload.get("prompt") or payload.get("reason") or "")
        try:
            args_text = json.dumps(payload.get("arguments") or {}, ensure_ascii=False)
        except Exception:  # noqa: BLE001
            args_text = str(payload.get("arguments") or "")
        if len(args_text) > 500:
            args_text = args_text[:500] + "…"
        text = f"⚠️ 需要你的审批\n工具：{tool}\n参数：{args_text}"
        if question:
            text += f"\n说明：{question[:300]}"
        token = uuid.uuid4().hex[:16]
        code = token[:APPROVAL_CODE_LEN].upper()
        text += f"\n短码：{code}\n请点下方按钮，或回复「允许 {code}」/「拒绝 {code}」"
        fut: asyncio.Future = loop.create_future()
        self._pending_approvals[token] = fut
        meta: dict[str, Any] = {
            "key": key, "platform": ch.platform, "chat_id": chat_id,
            "message_id": "", "text": text, "tool": tool,
        }
        self._pending_meta[token] = meta
        self._pending_by_chat.setdefault(key, []).append(token)
        try:
            try:
                msg_id = await asyncio.to_thread(ch.send_approval, chat_id, text, token)
                meta["message_id"] = str(msg_id or "")
            except Exception as exc:  # noqa: BLE001
                self._log(f"channel approval send failed: {exc}")
            try:
                result = await asyncio.wait_for(fut, timeout=self.approval_timeout_s)
                approved = bool(result)
                label = "✅ 已允许" if approved else "❌ 已拒绝"
            except asyncio.TimeoutError:
                approved = False
                label = "⌛ 审批超时，已按拒绝处理"
            await self._finalize_approval(meta, label)
            return approved
        except asyncio.CancelledError:
            await self._finalize_approval(meta, "⏹ 任务已取消，审批失效")
            raise
        finally:
            self._pending_approvals.pop(token, None)
            self._pending_meta.pop(token, None)
            tokens = self._pending_by_chat.get(key)
            if tokens and token in tokens:
                tokens.remove(token)
            if tokens is not None and not tokens:
                self._pending_by_chat.pop(key, None)

    async def _finalize_approval(self, meta: dict[str, Any], label: str) -> None:
        message_id = str(meta.get("message_id") or "")
        ch = self._channels.get(str(meta.get("platform") or ""))
        if ch is None or not message_id:
            return
        try:
            await asyncio.to_thread(
                ch.edit_text, str(meta.get("chat_id") or ""), message_id,
                f"{meta.get('text') or ''}\n\n{label}")
        except Exception as exc:  # noqa: BLE001
            self._log(f"channel approval edit failed: {exc}")

    async def _ask_clarify(self, key: str, ch: BaseChannel, chat_id: str,
                           payload: dict[str, Any]) -> str:
        question = str(payload.get("question") or "需要你补充信息")
        await self._send_plain(ch, chat_id, f"❓ {question}\n（直接回复消息即可回答）")
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        bucket = self._pending_clarify.setdefault(key, [])
        bucket.append(fut)
        try:
            answer = await asyncio.wait_for(fut, timeout=self.clarify_timeout_s)
            return str(answer or "")
        except asyncio.TimeoutError:
            return CLARIFY_TIMEOUT_REPLY
        finally:
            bucket = self._pending_clarify.get(key, [])
            if fut in bucket:
                bucket.remove(fut)
            if not bucket:
                self._pending_clarify.pop(key, None)

    async def handle_action(self, action: ChannelAction) -> None:
        if action.kind == "business_approval":
            if not self._is_user_authorized(action.platform, action.user_id):
                return
            ch = self._channels.get(action.platform)
            if ch is None or not action.chat_id:
                return
            task_id, _, flag = str(action.value or "").partition(":")
            approved = flag == "1"
            if self.business is None:
                note = "业务任务中心未开启。"
            elif not task_id:
                note = "审批按钮已失效。"
            else:
                try:
                    note = self.business.approve(
                        task_id, "", approved, note="IM 按钮确认",
                        by=f"IM 用户 {action.user_id}".strip())
                except Exception as exc:  # noqa: BLE001
                    note = f"操作失败：{exc}"
            await self._send_plain(ch, action.chat_id, note)
            return
        if action.kind == "retry":
            if not self._is_user_authorized(action.platform, action.user_id):
                return
            ch = self._channels.get(action.platform)
            if ch is None or not action.chat_id or not action.value:
                return
            msg = InboundMessage(
                platform=action.platform, chat_id=action.chat_id,
                user_id=action.user_id, text="")
            await self._im_run_job(ch, msg, action.value, retry=True)
            return
        token = str(action.token or "")
        meta = self._pending_meta.get(token)
        if meta is None:
            return
        if not self._is_user_authorized(meta.get("platform", ""), action.user_id):
            return
        fut = self._pending_approvals.get(token)
        if fut is None or fut.done():
            return
        fut.set_result(bool(action.approved))

    # ================= 桌面任务通知推送 =================
    def note_run_input(self, run_id: str, text: str) -> None:
        if not run_id:
            return
        self._run_inputs[run_id] = str(text or "").strip()[:160]
        self._run_started[run_id] = time.monotonic()
        while len(self._run_inputs) > 200:
            key = next(iter(self._run_inputs))
            self._run_inputs.pop(key, None)
            self._run_started.pop(key, None)

    def observe_runtime_message(self, msg: dict[str, Any]) -> None:
        """runtime.send 旁路：把桌面任务的关键节点推送到已启用的推送通道。"""
        if not self.started or not self._config.get("enabled", True):
            return
        typ = str(msg.get("type") or "")
        run_id = str(msg.get("run_id") or "")
        if typ == "final":
            self._run_finals[run_id] = str(msg.get("text") or "")[:900]
            while len(self._run_finals) > 100:
                self._run_finals.pop(next(iter(self._run_finals)), None)
            return
        if typ == "status":
            state = str(msg.get("state") or "")
            if state == "done":
                text = self._run_finals.pop(run_id, "")
                preview = self._run_inputs.pop(run_id, "")
                started = self._run_started.pop(run_id, None)
                elapsed = (time.monotonic() - started) if started is not None else 1e9
                min_s = int((self._config["platforms"].get("telegram") or {}).get("min_done_seconds", 0) or 0)
                if elapsed >= min_s:
                    self.notify("done", input=preview, text=text)
            elif state == "failed":
                self._run_finals.pop(run_id, None)
                preview = self._run_inputs.pop(run_id, "")
                self.notify("failed", input=preview, detail=str(msg.get("detail") or ""))
            return
        if typ == "approval.request":
            self.notify("approval", input=self._run_inputs.get(run_id, ""),
                        tool=str(msg.get("tool") or ""),
                        question=str(msg.get("question") or ""))

    def _build_notification(self, kind: str, fields: dict[str, Any]) -> str:
        preview = str(fields.get("input") or "").strip()[:120]
        if kind == "done":
            text = str(fields.get("text") or "").strip()
            out = "✅ YoAi 任务完成"
            if preview:
                out += f"\n任务：{preview}"
            if text:
                out += f"\n\n{text[:900]}"
            return out
        if kind == "failed":
            detail = str(fields.get("detail") or fields.get("message") or "").strip()
            out = "❌ YoAi 任务失败"
            if preview:
                out += f"\n任务：{preview}"
            if detail:
                out += f"\n\n{detail[:500]}"
            return out
        if kind == "approval":
            tool = str(fields.get("tool") or "")
            question = str(fields.get("question") or "")
            out = "⚠️ YoAi 需要审批"
            if tool:
                out += f"\n工具：{tool}"
            if question:
                out += f"\n{question[:400]}"
            return out
        return ""

    def _notify_targets(self, kind: str) -> list[tuple[BaseChannel, str]]:
        if kind not in NOTIFY_KINDS or not self._config.get("notify", {}).get(kind, False):
            return []
        targets: list[tuple[BaseChannel, str]] = []
        tg = self._channels.get("telegram")
        if tg is not None and tg.running:
            chat_id = str((self._config["platforms"].get("telegram") or {}).get("notify_chat_id") or "").strip()
            if chat_id:
                targets.append((tg, chat_id))
        for name in WEBHOOK_PLATFORMS:
            ch = self._channels.get(name)
            if ch is not None and ch.running:
                targets.append((ch, ""))
        return targets

    def notify(self, kind: str, **fields: Any) -> None:
        text = self._build_notification(kind, fields)
        if not text:
            return
        targets = self._notify_targets(kind)
        if not targets:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._push_notification(targets, text))
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _push_notification(self, targets: list[tuple[BaseChannel, str]], text: str) -> None:
        async def _one(ch: BaseChannel, chat_id: str) -> None:
            try:
                await asyncio.to_thread(ch.send_text, chat_id, text)
            except Exception as exc:  # noqa: BLE001
                self._log(f"channel notify failed ({ch.platform}): {exc}")
        await asyncio.gather(*(_one(ch, chat_id) for ch, chat_id in targets))