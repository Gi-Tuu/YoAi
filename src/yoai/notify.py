"""消息主动触达通知中心（Telegram 通道）。

设计要点：
- Token 从 ConnectorStore（DPAPI 加密）读取，本模块的 notify_settings.json 只存非敏感开关与 chat_id；
- 严格校验绑定私聊 chat_id：按钮回调和非本人会话指令一律忽略，防止他人拉 bot 进群后远程点批准；
- 按钮 callback_data 使用 8 位短票据（<64 字节限制），映射到内存中的真实审批 Future；
- 防骚扰：长任务阈值过滤、同源冷却、夜间静默时段、正文长度截断与 token 正则脱敏。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from yoai.connectors import ConnectorError, ConnectorStore
from yoai.notify_telegram import TgClient

_SECRET_PATTERNS = [
    re.compile(r"(ghp_[A-Za-z0-9]{12,})"),
    re.compile(r"(github_pat_[A-Za-z0-9_]{12,})"),
    re.compile(r"(sk-[A-Za-z0-9_-]{14,})"),
    re.compile(r"(rnd_[A-Za-z0-9]{12,})"),
    re.compile(r"(\d{8,12}:AA[A-Za-z0-9_-]{30,})"),  # Telegram bot token 本身
    re.compile(r"(Bearer\s+[A-Za-z0-9._-]{12,})", re.I),
]

_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "chat_id": "",
    "chat_label": "",
    "tg_offset": 0,
    "notify_task_done": True,
    "task_min_duration_s": 30,
    "notify_task_error": True,
    "notify_approval": True,
    "quiet_enabled": False,
    "quiet_start": "23:30",
    "quiet_end": "08:00",
}

_PATCHABLE = {
    "enabled", "notify_task_done", "task_min_duration_s", "notify_task_error",
    "notify_approval", "quiet_enabled", "quiet_start", "quiet_end",
}


def _sanitize(text: str) -> str:
    out = str(text or "")
    for pat in _SECRET_PATTERNS:
        out = pat.sub("***", out)
    return out


def _fmt_duration(seconds: float) -> str:
    s = max(0, int(seconds))
    if s < 60:
        return f"{s} 秒"
    m, r = divmod(s, 60)
    if m < 60:
        return f"{m} 分 {r} 秒"
    h, m = divmod(m, 60)
    return f"{h} 小时 {m} 分"


def _in_quiet_hours(now_hm: str, start: str, end: str) -> bool:
    try:
        sh, sm = [int(x) for x in start.split(":")[:2]]
        eh, em = [int(x) for x in end.split(":")[:2]]
        ch, cm = [int(x) for x in now_hm.split(":")[:2]]
    except Exception:  # noqa: BLE001
        return False
    cur, s, e = ch * 60 + cm, sh * 60 + sm, eh * 60 + em
    if s == e:
        return False
    return (cur >= s or cur < e) if s > e else (s <= cur < e)


class NotifySettingsStore:
    def __init__(self, data_dir: str | Path) -> None:
        self.path = Path(data_dir) / "notify_settings.json"
        self._lock = threading.RLock()

    def load(self) -> dict[str, Any]:
        with self._lock:
            cfg = dict(_DEFAULTS)
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        for k in _DEFAULTS:
                            if k in raw:
                                cfg[k] = raw[k]
                except Exception:  # noqa: BLE001
                    pass
            return cfg

    def save(self, cfg: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            clean = dict(_DEFAULTS)
            for k in _DEFAULTS:
                if k in cfg:
                    clean[k] = cfg[k]
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
            return clean

    def patch(self, patch: dict[str, Any]) -> dict[str, Any]:
        cfg = self.load()
        for k, v in (patch or {}).items():
            if k not in _PATCHABLE:
                continue
            if k in ("task_min_duration_s",):
                cfg[k] = min(3600, max(0, int(v or 0)))
            elif k in ("quiet_start", "quiet_end"):
                s = str(v or "").strip()
                if re.fullmatch(r"\d{1,2}:\d{2}", s):
                    cfg[k] = s
            else:
                cfg[k] = bool(v)
        return self.save(cfg)


class NotifyCenter:
    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir)
        self.cfg_store = NotifySettingsStore(self.data_dir)
        self.store = ConnectorStore.shared(self.data_dir)
        self._lock = threading.RLock()
        self._last_dedup: dict[str, float] = {}
        # ticket(8位) -> {"key": 完整pending_approvals key, "message_id": int, "chat_id": str, "ts": float}
        self.approval_tickets: dict[str, dict[str, Any]] = {}
        self._ticket_by_key: dict[str, str] = {}
        self._client_cache: tuple[str, TgClient] | None = None

    def _token(self) -> str:
        return self.store.get_token("telegram")

    def _client(self) -> TgClient:
        tok = self._token()
        if not tok:
            raise ConnectorError("尚未配置 Telegram Bot Token。", code="config")
        with self._lock:
            if self._client_cache and self._client_cache[0] == tok:
                return self._client_cache[1]
            c = TgClient(tok)
            self._client_cache = (tok, c)
            return c

    def public_state(self) -> dict[str, Any]:
        info = self.store.get_token_info("telegram")
        cfg = self.cfg_store.load()
        bot_login = str(info.get("login") or "")
        chat_id = str(cfg.get("chat_id") or "")
        masked_chat = f"{chat_id[:2]}****{chat_id[-2:]}" if len(chat_id) >= 6 else chat_id
        return {
            "bot_configured": bool(info.get("configured")),
            "token_masked": info.get("token_masked") or "",
            "bot_username": bot_login.lstrip("@"),
            "chat_bound": bool(chat_id),
            "chat_label": str(cfg.get("chat_label") or "") or masked_chat,
            "settings": {k: cfg[k] for k in _PATCHABLE},
        }

    def save_bot_token(self, token: str) -> dict[str, Any]:
        t = str(token or "").strip()
        if not t:
            raise ConnectorError("请输入 Telegram Bot Token。", code="config")
        client = TgClient(t)
        me = client.get_me()
        uname = str(me.get("username") or "bot")
        info = self.store.save_token("telegram", t, meta={"login": f"@{uname}", "scopes": ["sendMessage"]})
        # 更换 token 后清理旧绑定（避免新 bot 无权限向旧会话发消息）并重置 offset
        cfg = self.cfg_store.load()
        cfg["chat_id"] = ""
        cfg["chat_label"] = ""
        cfg["tg_offset"] = 0
        self.cfg_store.save(cfg)
        return {"info": info, "state": self.public_state()}

    def bind_chat_from_updates(self) -> dict[str, Any]:
        ups = self._client().get_updates(limit=50)
        best: dict[str, Any] | None = None
        max_uid = 0
        for u in ups:
            uid = int(u.get("update_id") or 0)
            max_uid = max(max_uid, uid)
            m = u.get("message") or (u.get("callback_query") or {}).get("message") or {}
            chat = m.get("chat") or {}
            if str(chat.get("type") or "") != "private":
                continue
            cid = chat.get("id")
            if cid is None:
                continue
            frm = (u.get("message") or {}).get("from") or (u.get("callback_query") or {}).get("from") or {}
            uname = chat.get("username") or frm.get("username") or ""
            fname = chat.get("first_name") or frm.get("first_name") or ""
            best = {"chat_id": str(cid), "label": (f"@{uname}" if uname else str(fname or "私聊用户"))}
        if not best:
            raise ConnectorError(
                "还没有收到你发给机器人的消息。请先在 Telegram 打开你的机器人点击底部的「Start」（或发一句话），然后再点「自动绑定」。",
                code="not_found",
            )
        cfg = self.cfg_store.load()
        cfg["chat_id"] = best["chat_id"]
        cfg["chat_label"] = best["label"]
        if max_uid:
            cfg["tg_offset"] = max_uid + 1
        self.cfg_store.save(cfg)
        return {"ok": True, "chat_label": best["label"], "state": self.public_state()}

    def send_test(self) -> dict[str, Any]:
        cfg = self.cfg_store.load()
        if not str(cfg.get("chat_id") or ""):
            self.bind_chat_from_updates()
            cfg = self.cfg_store.load()
        txt = (
            "✅ YoAi 手机消息触达测试成功\n\n"
            "你的 Telegram 已与这台电脑上的 YoAi 绑定。\n"
            "接下来你可以在这里收到：\n"
            "· 长任务跑完或异常失败的提醒\n"
            "· 需要你审批的操作（可直接点下方按钮在手机上批准或拒绝）\n\n"
            f"绑定时间：{time.strftime('%Y-%m-%d %H:%M:%S')}"
        )
        client = self._client()
        client.send_message(str(cfg["chat_id"]), txt)
        return {"ok": True, "detail": "测试消息已发送，请查看手机 Telegram。", "state": self.public_state()}

    def send(self, text: str, kind: str = "info", dedup_key: str = "",
             reply_markup: dict[str, Any] | None = None, ignore_quiet: bool = False) -> bool:
        cfg = self.cfg_store.load()
        chat_id = str(cfg.get("chat_id") or "").strip()
        if not cfg.get("enabled") or not chat_id:
            return False
        if not ignore_quiet and kind != "urgent" and cfg.get("quiet_enabled"):
            now_hm = time.strftime("%H:%M")
            if _in_quiet_hours(now_hm, str(cfg.get("quiet_start")), str(cfg.get("quiet_end"))):
                return False
        if dedup_key:
            now = time.time()
            with self._lock:
                last = self._last_dedup.get(dedup_key, 0.0)
                if now - last < 600:
                    return False
                self._last_dedup[dedup_key] = now
        self._client().send_message(chat_id, _sanitize(text), reply_markup=reply_markup)
        return True

    # ---- 任务与审批事件 ----
    def task_finished_text(self, user_input: str, status: str, result_text: str, duration_s: float) -> str | None:
        cfg = self.cfg_store.load()
        if status == "done":
            if not cfg.get("notify_task_done") or duration_s < float(cfg.get("task_min_duration_s") or 0):
                return None
        elif status in ("failed", "timeout"):
            if not cfg.get("notify_task_error"):
                return None
        else:
            return None
        icon = "✅" if status == "done" else ("⚠️" if status == "timeout" else "❌")
        label = {"done": "任务已完成", "timeout": "任务超时中止", "failed": "任务执行失败"}.get(status, status)
        q = _sanitize(" ".join(str(user_input or "").split()))[:120]
        body = _sanitize(str(result_text or "")).strip()
        if status == "done" and len(body) > 900:
            body = body[:900] + "\n…（内容较长，回电脑查看完整结果）"
        elif len(body) > 700:
            body = body[:700] + "…"
        return (
            f"{icon} {label}（用时 {_fmt_duration(duration_s)}）\n\n"
            f"指令：{q or '(空)'}\n\n{body or '(无文本结果)'}"
        )

    def build_approval_message(self, approval_key: str, tool: str, reason: str,
                               chat_id: str | None = None) -> tuple[str, dict[str, Any], str]:
        with self._lock:
            ticket = self._ticket_by_key.get(approval_key)
            if not ticket or ticket not in self.approval_tickets:
                ticket = uuid.uuid4().hex[:8]
                self.approval_tickets[ticket] = {
                    "key": approval_key, "chat_id": str(chat_id or self.cfg_store.load().get("chat_id") or ""),
                    "ts": time.time(), "message_id": 0,
                }
                self._ticket_by_key[approval_key] = ticket
            else:
                self.approval_tickets[ticket]["ts"] = time.time()
        markup = {
            "inline_keyboard": [[
                {"text": "✅ 批准执行", "callback_data": f"ap|{ticket}|1"},
                {"text": "❌ 拒绝", "callback_data": f"ap|{ticket}|0"},
            ]]
        }
        text = (
            f"🔔 YoAi 请求审批\n\n"
            f"工具：{tool}\n\n"
            f"{_sanitize(reason or '确认执行该操作？')[:900]}\n\n"
            f"请在手机上选择（仅限已绑定本人账号有效）："
        )
        return text, markup, ticket

    def resolve_callback(self, cq: dict[str, Any], pending_approvals: dict[str, Any]) -> tuple[str, str | None, bool | None]:
        """解析回调并直接 set_result（本方法仅由 runtime asyncio 事件循环线程调用）。

        返回 (toast_text, ticket_or_None, decision_bool_or_None)。
        """
        cfg = self.cfg_store.load()
        allowed_chat = str(cfg.get("chat_id") or "")
        msg = cq.get("message") or {}
        chat = msg.get("chat") or {}
        from_id = str((cq.get("from") or {}).get("id") or "")
        cb_chat = str(chat.get("id") or "")

        # 严格白名单：必须来自配置的私聊会话、chat.type == private 且点击者本人为绑定账号
        if (not allowed_chat or cb_chat != allowed_chat
                or str(chat.get("type") or "private") != "private"
                or (from_id and from_id != allowed_chat)):
            return "未授权的操作者，已忽略", None, None
        data = str(cq.get("data") or "")
        parts = data.split("|")
        if len(parts) != 3 or parts[0] != "ap" or parts[2] not in ("0", "1"):
            return "", None, None
        ticket = parts[1]
        with self._lock:
            entry = self.approval_tickets.get(ticket)
        if not entry:
            return "该审批已结束或已处理", ticket, None
        key = str(entry.get("key") or "")
        fut = pending_approvals.get(key)
        if fut is None or fut.done():
            return "该审批已被处理或已超时", ticket, None
        decision = parts[2] == "1"
        fut.set_result(decision)
        with self._lock:
            self.approval_tickets.pop(ticket, None)
            self._ticket_by_key.pop(key, None)
        return ("已批准 ✅，YoAi 继续执行" if decision else "已拒绝 ❌"), ticket, decision

    def consume_update_offset(self, updates: list[dict[str, Any]]) -> None:
        max_uid = 0
        for u in updates:
            max_uid = max(max_uid, int(u.get("update_id") or 0))
        if not max_uid:
            return
        cfg = self.cfg_store.load()
        new_off = max_uid + 1
        if new_off != int(cfg.get("tg_offset") or 0):
            cfg["tg_offset"] = new_off
            self.cfg_store.save(cfg)
