"""消息通道测试（2026-12-18）：配置/存储/Telegram/webhook/ChannelHost/runtime 钩子。

全部离线：网络层用 monkeypatch 替换 post_json 或适配器；不连接真实平台。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "apps" / "desktop-tauri" / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from yoai.channels import (  # noqa: E402
    BaseChannel,
    ChannelAction,
    ChannelHost,
    ChannelStore,
    DingTalkBotChannel,
    DiscordWebhookChannel,
    FeishuBotChannel,
    InboundMessage,
    TelegramChannel,
    WecomBotChannel,
    merge_config,
    normalize_config,
    public_config,
)
from yoai.channels.telegram import validate_token  # noqa: E402
from yoai.channels.webhook import validate_webhook_url  # noqa: E402

TG_TOKEN = "123456:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi"
FEISHU_URL = "https://open.feishu.cn/open-apis/bot/v2/hook/abc123"
DING_URL = "https://oapi.dingtalk.com/robot/send?access_token=abc"
WECOM_URL = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc"
DISCORD_URL = "https://discord.com/api/webhooks/1/token"


# ---------------------------------------------------------------------------
# 配置模型 & 存储
# ---------------------------------------------------------------------------

def test_normalize_and_public_config_redacts_secrets():
    cfg = normalize_config(None)
    assert cfg["v"] == 1 and cfg["enabled"] is True
    assert cfg["notify"] == {"done": True, "failed": True, "approval": True}
    assert cfg["platforms"]["telegram"]["allowed_users"] == []

    merged = merge_config(cfg, {
        "enabled": True,
        "notify": {"done": False},
        "platforms": {
            "telegram": {
                "enabled": True, "bot_token": TG_TOKEN,
                "allowed_users": "42, 7 ,42", "notify_chat_id": "99",
                "hack": "ignored",
            },
            "feishu": {"enabled": True, "webhook_url": FEISHU_URL, "secret": "s3"},
        },
        "bindings": {"telegram:1": {"platform": "telegram"}},  # 不可经补丁改
    })
    assert merged["notify"]["done"] is False
    assert merged["platforms"]["telegram"]["allowed_users"] == ["42", "7"]
    assert "hack" not in merged["platforms"]["telegram"]
    assert merged["bindings"] == {}

    pub = public_config(merged)
    tg = pub["platforms"]["telegram"]
    assert tg["bot_token_set"] is True and "bot_token" not in tg
    assert TG_TOKEN not in json.dumps(pub)
    assert tg["allowed_users"] == ["42", "7"] and tg["configured"] is True
    fs = pub["platforms"]["feishu"]
    assert fs["webhook_url_set"] is True and fs["secret_set"] is True
    assert "webhook_url" not in fs and "secret" not in fs
    assert FEISHU_URL not in json.dumps(pub)
    # 未知平台 / 深拷贝隔离
    assert public_config(merged)["platforms"]["feishu"]["secret_set"] is True
    merged["platforms"]["feishu"]["secret"] = "changed"
    assert public_config(merged)["platforms"]["feishu"]["secret_set"] is True


def test_merge_keeps_secret_on_empty_and_clears_on_null():
    base = merge_config(normalize_config(None), {
        "platforms": {"telegram": {"bot_token": TG_TOKEN, "allowed_users": ["1"]}},
    })
    # 空字符串 = 不修改
    kept = merge_config(base, {"platforms": {"telegram": {"bot_token": "", "enabled": True}}})
    assert kept["platforms"]["telegram"]["bot_token"] == TG_TOKEN
    assert kept["platforms"]["telegram"]["enabled"] is True
    assert kept["platforms"]["telegram"]["allowed_users"] == ["1"]
    # null = 清除
    cleared = merge_config(kept, {"platforms": {"telegram": {"bot_token": None}}})
    assert cleared["platforms"]["telegram"]["bot_token"] == ""
    # 非空 = 替换
    replaced = merge_config(cleared, {"platforms": {"telegram": {"bot_token": "999:newtokennewtokennewtokennew"}}})
    assert replaced["platforms"]["telegram"]["bot_token"].startswith("999:")


def test_store_roundtrip_and_corrupt_file(tmp_path):
    store = ChannelStore(tmp_path)
    assert store.load()["platforms"]["telegram"]["enabled"] is False
    cfg = store.update({"platforms": {"discord": {"enabled": True, "webhook_url": DISCORD_URL}}})
    assert cfg["platforms"]["discord"]["enabled"] is True
    assert store.path.exists()
    again = store.load()
    assert again["platforms"]["discord"]["webhook_url"] == DISCORD_URL
    assert DISCORD_URL not in json.dumps(store.public())
    store.path.write_text("{broken", encoding="utf-8")
    assert store.load()["platforms"]["discord"]["webhook_url"] == ""


# ---------------------------------------------------------------------------
# Webhook 群机器人
# ---------------------------------------------------------------------------

def test_validate_webhook_url_blocks_ssrf():
    assert validate_webhook_url("feishu", FEISHU_URL) == ""
    assert validate_webhook_url("dingtalk", DING_URL) == ""
    assert validate_webhook_url("wecom", WECOM_URL) == ""
    assert validate_webhook_url("discord", DISCORD_URL) == ""
    assert validate_webhook_url("telegram", "http://127.0.0.1:9/x") == ""
    assert "https" in validate_webhook_url("feishu", "http://open.feishu.cn/hook")
    assert "官方" in validate_webhook_url("feishu", "https://evil.example.com/hook")
    assert "合法" in validate_webhook_url("feishu", "not a url")
    assert "官方" in validate_webhook_url("discord", "https://open.feishu.cn/hook")


def test_webhook_payloads_and_signatures(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_post(url, payload=None, *, timeout=15.0, method="POST"):
        calls.append((url, payload))
        return 200, json.dumps({"code": 0, "errcode": 0, "StatusCode": 0})

    monkeypatch.setattr("yoai.channels.webhook.post_json", fake_post)

    # 飞书：加签 HMAC(key="ts\nsecret", msg="") base64
    fs = FeishuBotChannel("feishu", {"enabled": True, "webhook_url": FEISHU_URL, "secret": "s3"})
    fs.start()
    assert fs.running
    assert fs.send_text("", "你好") is not None
    url, payload = calls[-1]
    assert url == FEISHU_URL and payload["msg_type"] == "text"
    assert payload["content"]["text"] == "你好"
    ts = payload["timestamp"]
    expect = base64.b64encode(
        hmac.new(f"{ts}\ns3".encode(), b"", hashlib.sha256).digest()).decode()
    assert payload["sign"] == expect

    # 钉钉：URL 追加 timestamp + sign（HMAC(key=secret, msg="ts\nsecret")）
    calls.clear()
    dd = DingTalkBotChannel("dingtalk", {"enabled": True, "webhook_url": DING_URL, "secret": "dsec"})
    dd.start()
    assert dd.send_text("", "钉钉你好") is not None
    url, payload = calls[-1]
    query = parse_qs(urlparse(url).query)
    assert query["access_token"] == ["abc"]
    ts_ms = query["timestamp"][0]
    sign = hmac.new(b"dsec", f"{ts_ms}\ndsec".encode(), hashlib.sha256).digest()
    assert query["sign"] == [base64.b64encode(sign).decode()]
    assert payload == {"msgtype": "text", "text": {"content": "钉钉你好"}}

    # 企微
    calls.clear()
    wc = WecomBotChannel("wecom", {"enabled": True, "webhook_url": WECOM_URL})
    wc.start()
    assert wc.send_text("", "企微你好") is not None
    assert calls[-1] == (WECOM_URL, {"msgtype": "text", "text": {"content": "企微你好"}})

    # Discord
    calls.clear()
    monkeypatch.setattr("yoai.channels.webhook.post_json",
                        lambda url, payload=None, **kw: (calls.append((url, payload)) or (204, "")))
    dc = DiscordWebhookChannel("discord", {"enabled": True, "webhook_url": DISCORD_URL})
    dc.start()
    assert dc.send_text("", "discord 你好") is not None
    assert calls[-1][1]["content"] == "discord 你好"

    # 长文本切分（Discord 上限 2000 → 单条 ≤1800）
    calls.clear()
    assert dc.send_text("", "a" * 4000) is not None
    assert len(calls) >= 3 and all(len(c[1]["content"]) <= 1800 for c in calls)

    # 平台报错反饋到 last_error 且返回 None（未发出去）
    monkeypatch.setattr("yoai.channels.webhook.post_json",
                        lambda url, payload=None, **kw: (200, json.dumps({"errcode": 310000, "errmsg": "sign not match"})))
    dd2 = DingTalkBotChannel("dingtalk", {"enabled": True, "webhook_url": DING_URL, "secret": "bad"})
    dd2.start()
    assert dd2.send_text("", "x") is None
    assert "310000" in dd2.last_error


def test_webhook_test_method_and_invalid_url(monkeypatch):
    monkeypatch.setattr("yoai.channels.webhook.post_json",
                        lambda url, payload=None, **kw: (200, json.dumps({"code": 0})))
    ok, _ = FeishuBotChannel("feishu", {"enabled": True, "webhook_url": FEISHU_URL}).test()
    assert ok is True
    bad = FeishuBotChannel("feishu", {"enabled": True, "webhook_url": "https://evil.com/x"})
    bad.start()
    assert bad.running is False and "官方" in bad.last_error
    ok2, msg = bad.test()
    assert ok2 is False and "官方" in msg


# ---------------------------------------------------------------------------
# Telegram 适配器（注入假 _api）
# ---------------------------------------------------------------------------

class _FakeTelegram(TelegramChannel):
    def __init__(self, config):
        super().__init__("telegram", config)
        self.api_calls: list[tuple[str, dict]] = []
        self.responder = None

    def _api(self, method, payload=None, *, timeout=15.0):
        self.api_calls.append((method, dict(payload or {})))
        if self.responder is not None:
            return self.responder(method, payload or {})
        if method == "sendMessage":
            return {"message_id": len(self.api_calls) + 100}
        if method == "getMe":
            return {"username": "yoai_test_bot"}
        if method == "getUpdates":
            return []
        return True


def test_telegram_send_chunks_buttons_and_edits():
    ch = _FakeTelegram({"enabled": True, "bot_token": TG_TOKEN})
    assert validate_token(TG_TOKEN) == ""
    assert "格式" in validate_token("bad-token")
    # 长消息切分
    mid = ch.send_text("42", "x" * 9000)
    calls = [c for c in ch.api_calls if c[0] == "sendMessage"]
    assert len(calls) == 3 and all(len(c[1]["text"]) <= 4000 for c in calls)
    assert all(c[1]["chat_id"] == "42" for c in calls)
    assert mid is not None
    # 审批按钮
    ch.api_calls.clear()
    mid = ch.send_approval("42", "⚠️ 需要审批\n工具：file_write", "tok123")
    method, payload = ch.api_calls[-1]
    assert method == "sendMessage" and mid is not None
    kb = payload["reply_markup"]["inline_keyboard"][0]
    assert [b["callback_data"] for b in kb] == ["apv:tok123:1", "apv:tok123:0"]
    assert [b["text"] for b in kb] == ["✅ 允许", "❌ 拒绝"]
    # 编辑
    assert ch.edit_text("42", "101", "已处理") is True
    assert ch.api_calls[-1][0] == "editMessageText"
    # 测试：getMe + 通知聊天 ID
    ch2 = _FakeTelegram({"enabled": True, "bot_token": TG_TOKEN, "notify_chat_id": "99"})
    ok, msg = ch2.test()
    assert ok is True and "@yoai_test_bot" in msg and "99" in msg
    ch3 = _FakeTelegram({"enabled": True, "bot_token": TG_TOKEN})
    ok3, msg3 = ch3.test()
    assert ok3 is True and "token 有效" in msg3


def test_telegram_dispatch_message_and_callback():
    ch = _FakeTelegram({"enabled": True, "bot_token": TG_TOKEN})
    got_msgs, got_actions = [], []
    ch._on_message = got_msgs.append
    ch._on_action = got_actions.append
    ch._dispatch({"update_id": 1, "message": {
        "message_id": 7, "text": "帮我查天气",
        "chat": {"id": -100123, "type": "supergroup", "title": "测试群"},
        "from": {"id": 42, "first_name": "子轩", "last_name": ""},
    }})
    msg = got_msgs[-1]
    assert isinstance(msg, InboundMessage)
    assert (msg.platform, msg.chat_id, msg.user_id, msg.chat_type) == ("telegram", "-100123", "42", "group")
    assert msg.chat_title == "测试群" and msg.user_name == "子轩" and msg.text == "帮我查天气"
    # 非文字消息也传（text 空）由 host 决定忽略
    ch._dispatch({"update_id": 2, "message": {
        "message_id": 8, "photo": [], "chat": {"id": 42, "type": "private"},
        "from": {"id": 42, "first_name": "A"},
    }})
    assert got_msgs[-1].text == "" and got_msgs[-1].chat_type == "private"
    # 回调按钮
    ch.api_calls.clear()
    ch._dispatch({"update_id": 3, "callback_query": {
        "id": "cb1", "data": "apv:tok123:1",
        "from": {"id": 42}, "message": {"message_id": 55, "chat": {"id": 42, "type": "private"}},
    }})
    act = got_actions[-1]
    assert isinstance(act, ChannelAction)
    assert (act.token, act.approved, act.chat_id, act.message_id, act.user_id) == ("tok123", True, "42", "55", "42")
    assert ch.api_calls[0][0] == "answerCallbackQuery"
    # 无效回调：不产生动作，但仍应答
    ch._dispatch({"update_id": 4, "callback_query": {"id": "cb2", "data": "garbage", "from": {"id": 42},
                                                     "message": {"message_id": 1, "chat": {"id": 42}}}})
    assert len(got_actions) == 1
    assert ch.api_calls[-1][0] == "answerCallbackQuery"


# ---------------------------------------------------------------------------
# ChannelHost：用假会话管理器 + 假适配器 + 脚本化 agent
# ---------------------------------------------------------------------------

class _FakeChannel(BaseChannel):
    interactive = True

    def __init__(self, platform, config):
        super().__init__(platform, config)
        self.interactive = platform == "telegram"
        if platform == "telegram":
            self.username = "yoai_bot"
        self.buttons = []

    def start(self, on_message=None, on_action=None):
        self.on_message, self.on_action = on_message, on_action
        self.running = True
        self.last_error = ""

    def stop(self):
        self.running = False

    def send_text(self, chat_id, text, *, buttons=None, reply_to=""):
        self.sent.append((chat_id, text))
        if buttons is not None:
            self.buttons.append(buttons)
        return f"m{len(self.sent)}"

    def send_approval(self, chat_id, text, token):
        if not hasattr(self, "approvals"):
            self.approvals = []
        self.approvals.append((chat_id, text, token))
        return f"appr{len(self.approvals)}"

    def edit_text(self, chat_id, message_id, text):
        if not hasattr(self, "edits"):
            self.edits = []
        self.edits.append((chat_id, message_id, text))
        return True

    def send_typing(self, chat_id):
        self.typing = getattr(self, "typing", 0) + 1

    def test(self):
        return True, "fake ok"


def _mk_channel(platform, config):
    ch = _FakeChannel(platform, config)
    ch.sent = []
    return ch


class _FakeSessions:
    def __init__(self, host_holder):
        self._sessions = {}
        self._agents = {}
        self._current_id = None
        self._seq = 0
        self.host_holder = host_holder
        self.scripts = {}
        self.created = []
        self.touched = []

    @property
    def current(self):
        return self._sessions.get(self._current_id)

    def create(self, name="", **kwargs):
        self._seq += 1
        sid = f"s{self._seq}"
        s = SimpleNamespace(id=sid, name=name, last_active="")
        self._sessions[sid] = s
        self._current_id = sid
        self.created.append((sid, name))
        return s

    def get(self, sid):
        return self._sessions.get(sid)

    def switch(self, sid):
        if sid not in self._sessions:
            return False
        self._current_id = sid
        return True

    def list_sessions(self):
        return list(self._sessions.values())

    def touch(self, sid=None, *, delta=1):
        self.touched.append((sid, delta))

    def agent_for(self, sid=None):
        sid = sid or self._current_id
        if sid not in self._agents:
            self._agents[sid] = _ScriptedAgent(sid, self.host_holder, self)
        return self._agents[sid]


def _ev(name, **data):
    return SimpleNamespace(type=SimpleNamespace(value=name), data=data)


class _ScriptedAgent:
    def __init__(self, sid, host_holder, sessions):
        self.sid = sid
        self.host = host_holder.get("host")
        self.sessions = sessions
        self.prompts = []

    async def astream(self, prompt):
        self.prompts.append(prompt)
        script = self.sessions.scripts.get(self.sid) or self.sessions.scripts.get("*")
        if script is None:
            yield _ev("delta", text="处")
            yield _ev("delta", text="理中")
            yield _ev("done", final_text=f"答复：{prompt}", status="ok")
            return
        async for ev in script(self, prompt):
            yield ev


def _config_file(tmp_path, **overrides):
    platforms = {
        "telegram": {
            "enabled": True, "bot_token": TG_TOKEN,
            "allowed_users": ["42"], "notify_chat_id": "99",
        },
        "feishu": {"enabled": True, "webhook_url": FEISHU_URL},
    }
    for name, upd in overrides.get("platforms", {}).items():
        platforms.setdefault(name, {}).update(upd)
    cfg = normalize_config({"enabled": True, "platforms": platforms})
    ChannelStore(tmp_path).save(cfg)
    return cfg


def _make_host(tmp_path, approval_timeout_s=600.0, clarify_timeout_s=600.0):
    holder: dict = {}
    sessions = _FakeSessions(holder)
    sessions.create("桌面会话")
    sent_events: list[dict] = []
    history_calls = []

    async def send(msg):
        sent_events.append(msg)

    async def on_history():
        history_calls.append(1)

    host = ChannelHost(
        tmp_path, sessions, send,
        on_history_changed=on_history,
        model_provider=lambda: "test-model",
        adapter_factory=lambda p, c: _mk_channel(p, c),
        approval_timeout_s=approval_timeout_s,
        clarify_timeout_s=clarify_timeout_s,
    )
    holder["host"] = host
    return host, sessions, sent_events, history_calls


def _msg(text, user_id="42", chat_id="-1001", chat_type="private",
         user_name="子轩", chat_title="") -> InboundMessage:
    return InboundMessage(platform="telegram", chat_id=chat_id, user_id=user_id,
                          user_name=user_name, chat_title=chat_title,
                          chat_type=chat_type, text=text, message_id="1")


async def _wait(cond, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        await asyncio.sleep(0.01)
    return False


def test_host_unauthorized_is_replied_with_user_id_and_no_session(tmp_path):
    _config_file(tmp_path)

    async def main():
        host, sessions, _events, _h = _make_host(tmp_path)
        await host.start()
        ch = host._channels["telegram"]
        assert ch.running is True
        await host.handle_inbound(_msg("你好", user_id="666"))
        assert len(ch.sent) == 1 and "未授权" in ch.sent[0][1] and "666" in ch.sent[0][1]
        assert len(sessions.created) == 1   # 只有桌面会话，没为陌生人建会话
        assert not host._chat_tasks
        # 频控：60 秒内同一未授权用户不重复回复
        await host.handle_inbound(_msg("再试一次", user_id="666"))
        assert len(ch.sent) == 1
        await host.shutdown()
    asyncio.run(main())


def test_host_unauthorized_reply_works_when_monotonic_is_small(tmp_path, monkeypatch):
    """刚开机的机器 monotonic 可能小于 60 秒，不能把默认 0.0 当成刚回复过。"""
    _config_file(tmp_path)
    monkeypatch.setattr("yoai.channels.host.time.monotonic", lambda: 5.0)

    async def main():
        host, sessions, _events, _h = _make_host(tmp_path)
        await host.start()
        ch = host._channels["telegram"]
        await host.handle_inbound(_msg("你好", user_id="666"))
        assert len(ch.sent) == 1 and "未授权" in ch.sent[0][1] and "666" in ch.sent[0][1]
        assert len(sessions.created) == 1
        await host.shutdown()
    asyncio.run(main())


def test_host_authorized_message_runs_in_dedicated_session(tmp_path):
    _config_file(tmp_path)

    async def main():
        host, sessions, events, history = _make_host(tmp_path)
        await host.start()
        await host.handle_inbound(_msg("今天天气怎么样"))
        assert await _wait(lambda: not host._chat_tasks)
        ch = host._channels["telegram"]
        assert any("答复：[消息通道 · Telegram]" in text and "今天天气怎么样" in text
                   for _cid, text in ch.sent)
        # 新建了通道会话，且用户当前会话已切回桌面会话
        assert len(sessions.created) == 2
        sid, name = sessions.created[1]
        assert name.startswith("📱 Telegram")
        assert sessions.current.id == "s1"
        assert sessions.touched and sessions.touched[-1][0] == sid
        assert history  # 通知前端刷新快照
        # 绑定落盘
        saved = ChannelStore(tmp_path).load()["bindings"]
        assert saved["telegram:-1001"]["session_id"] == sid
        # 通道会话的 agent 使用独立 channel + smart 策略
        overrides = host.agent_overrides(sid)
        assert overrides["channel"] is not None
        assert getattr(overrides["policy"], "mode", "") == "auto"
        assert host.is_session(sid) and not host.is_session("s1")
        await host.shutdown()
    asyncio.run(main())


def test_host_commands_and_group_mention(tmp_path):
    _config_file(tmp_path)

    async def main():
        host, sessions, events, _h = _make_host(tmp_path)
        await host.start()
        ch = host._channels["telegram"]
        # 先发一条私聊建立绑定，再测其它指令
        await host.handle_inbound(_msg("先打个招呼"))
        assert await _wait(lambda: not host._chat_tasks)
        await host.handle_inbound(_msg("/help"))
        assert "可用指令" in ch.sent[-1][1]
        await host.handle_inbound(_msg("/whoami"))
        assert "用户 ID：42" in ch.sent[-1][1] and "聊天 ID：-1001" in ch.sent[-1][1]
        # 群聊未 @ 不响应
        before = len(ch.sent)
        await host.handle_inbound(_msg("群里闲聊", chat_id="-2002", chat_type="group", chat_title="项目群"))
        assert len(ch.sent) == before and not host._chat_tasks
        # 群聊 @ 机器人 → 去掉 mention 后执行
        await host.handle_inbound(_msg("@yoai_bot 帮我总结", chat_id="-2002",
                                       chat_type="group", chat_title="项目群"))
        assert await _wait(lambda: not host._chat_tasks)
        assert any("答复：[消息通道 · Telegram · 项目群 · 子轩]" in t and "帮我总结" in t
                   for _cid, t in ch.sent)
        # /status
        await host.handle_inbound(_msg("/status"))
        status = ch.sent[-1][1]
        assert "会话：" in status and "空闲" in status and "模型：test-model" in status
        # 未知指令
        await host.handle_inbound(_msg("/nope"))
        assert "未知指令" in ch.sent[-1][1]
        # /new 新建会话（替换绑定）
        old_sid = host._bindings["telegram:-1001"]["session_id"]
        await host.handle_inbound(_msg("/new"))
        new_sid = host._bindings["telegram:-1001"]["session_id"]
        assert new_sid != old_sid and "已开启新会话" in ch.sent[-1][1]
        assert sessions.get(old_sid) is not None
        await host.shutdown()
    asyncio.run(main())


def test_host_queue_and_stop(tmp_path):
    _config_file(tmp_path)

    async def main():
        host, sessions, events, _h = _make_host(tmp_path)
        await host.start()
        ch = host._channels["telegram"]
        gate = asyncio.Event()

        async def script(agent, prompt):
            if prompt.endswith("第一条"):
                yield _ev("delta", text="开始…")
                await gate.wait()
            yield _ev("done", final_text=f"完成 {prompt}", status="ok")

        sessions.scripts["*"] = script
        await host.handle_inbound(_msg("第一条"))
        assert await _wait(lambda: "telegram:-1001" in host._bindings)
        # 第一条还在跑：再发两条 → 排队
        await host.handle_inbound(_msg("第二条"))
        await host.handle_inbound(_msg("第三条"))
        texts = [t for _c, t in ch.sent]
        assert any("已排队（前面还有 1 条）" in t for t in texts)
        assert any("已排队（前面还有 2 条）" in t for t in texts)
        # /stop：停掉当前任务并清空排队
        await host.handle_inbound(_msg("/stop"))
        assert any("已停止当前任务" in t for _c, t in ch.sent)
        assert any("已清空 2 条排队消息" in t for _c, t in ch.sent)
        assert await _wait(lambda: not host._chat_tasks)
        await asyncio.sleep(0.05)
        # 取消后排队不再运行
        assert not any("完成" in t for _c, t in ch.sent)
        await host.shutdown()
    asyncio.run(main())


def test_host_approval_button_flow(tmp_path):
    _config_file(tmp_path)

    async def main():
        host, sessions, _events, _h = _make_host(tmp_path)
        await host.start()
        ch = host._channels["telegram"]
        verdicts: list[bool] = []

        async def script(agent, prompt):
            channel = host.channel_for_session(agent.sid)
            ok = await channel.confirm("file_write", {"path": "a.txt"})
            verdicts.append(ok)
            yield _ev("done", final_text="已允许并执行" if ok else "被拒绝不执行", status="ok")

        sessions.scripts["*"] = script
        await host.handle_inbound(_msg("写个文件"))
        assert await _wait(lambda: getattr(ch, "approvals", []))
        _chat_id, text, token = ch.approvals[-1]
        assert "file_write" in text and "a.txt" in text and "需要你的审批" in text
        assert host._pending_approvals
        # 未授权用户点按钮无效
        await host.handle_action(ChannelAction(platform="telegram", token=token, approved=False, user_id="666"))
        assert not host._pending_approvals[token].done()
        # 授权用户点允许
        await host.handle_action(ChannelAction(platform="telegram", token=token, approved=True, user_id="42"))
        assert await _wait(lambda: not host._chat_tasks)
        assert verdicts == [True]
        assert any("已允许" in t for _c, t in ch.sent)
        assert ch.edits and "✅ 已允许" in ch.edits[-1][2] and "file_write" in ch.edits[-1][2]
        await host.shutdown()
    asyncio.run(main())


def test_host_approval_text_reply_and_timeout(tmp_path):
    _config_file(tmp_path)

    async def main():
        host, sessions, _events, _h = _make_host(tmp_path, approval_timeout_s=0.08)
        await host.start()
        ch = host._channels["telegram"]
        verdicts: list[bool] = []

        async def script(agent, prompt):
            ok = await host.channel_for_session(agent.sid).confirm("shell_run", {"cmd": "ls"})
            verdicts.append(ok)
            yield _ev("done", final_text="ok", status="ok")

        sessions.scripts["*"] = script
        await host.handle_inbound(_msg("跑一下"))
        assert await _wait(lambda: getattr(ch, "approvals", []))
        _chat_id, text, token = ch.approvals[-1]
        code = token[:6].upper()
        assert f"短码：{code}" in text
        # 等待期间发别的文字：提示先处理审批，不派新任务
        await host.handle_inbound(_msg("先干别的"))
        assert any("有待确认的审批" in t for _c, t in ch.sent)
        # 不带短码的「可以/ok」不能批准，也不能解决审批
        await host.handle_inbound(_msg("可以"))
        await host.handle_inbound(_msg("ok"))
        assert not host._pending_approvals[token].done()
        assert verdicts == []
        # 短码不匹配也不能解决
        await host.handle_inbound(_msg("拒绝 000000"))
        assert not host._pending_approvals[token].done()
        # 带短码的「拒绝」才解决审批
        await host.handle_inbound(_msg(f"拒绝 {code}"))
        assert await _wait(lambda: not host._chat_tasks)
        assert verdicts == [False]
        assert any("❌ 已拒绝" in t for _c, _m, t in ch.edits)

        # 超时 → 按拒绝处理
        await host.handle_inbound(_msg("再跑一次"))
        assert await _wait(lambda: len(verdicts) == 2, timeout=2.0)
        assert verdicts[1] is False
        assert any("超时" in t for _c, _m, t in ch.edits)
        await host.shutdown()
    asyncio.run(main())


def test_host_clarify_question_waits_for_next_message(tmp_path):
    _config_file(tmp_path)

    async def main():
        host, sessions, _events, _h = _make_host(tmp_path, clarify_timeout_s=0.5)
        await host.start()
        ch = host._channels["telegram"]

        async def script(agent, prompt):
            answer = await host.channel_for_session(agent.sid).ask("几点开会？")
            yield _ev("done", final_text=f"收到：{answer}", status="ok")

        sessions.scripts["*"] = script
        await host.handle_inbound(_msg("帮我定提醒"))
        assert await _wait(lambda: any("几点开会" in t for _c, t in ch.sent))
        await host.handle_inbound(_msg("下午三点"))
        assert await _wait(lambda: not host._chat_tasks)
        assert any("收到：下午三点" in t for _c, t in ch.sent)
        assert any("已收到回答" in t for _c, t in ch.sent)
        await host.shutdown()
    asyncio.run(main())


def test_host_notifications_push_to_enabled_channels(tmp_path):
    _config_file(tmp_path)

    async def main():
        host, _sessions, events, _h = _make_host(tmp_path)
        await host.start()
        tg = host._channels["telegram"]
        fs = host._channels["feishu"]
        # 桌面任务完成
        host.note_run_input("r1", "帮我整理桌面")
        host.observe_runtime_message({"type": "final", "run_id": "r1", "text": "整理完了"})
        host.observe_runtime_message({"type": "status", "run_id": "r1", "state": "done"})
        assert await _wait(lambda: tg.sent and fs.sent)
        tg_pushes = [t for chat, t in tg.sent if chat == "99"]
        assert tg_pushes and "任务完成" in tg_pushes[0] and "整理完了" in tg_pushes[0] and "帮我整理桌面" in tg_pushes[0]
        assert fs.sent and "任务完成" in fs.sent[0][1]
        # 失败
        host.observe_runtime_message({"type": "status", "run_id": "r2", "state": "failed", "detail": "超时了"})
        assert await _wait(lambda: any("任务失败" in t for _c, t in tg.sent) and any("超时了" in t for _c, t in fs.sent))
        # 需要审批
        host.observe_runtime_message({"type": "approval.request", "run_id": "r3", "tool": "shell_run", "question": "确认？"})
        assert await _wait(lambda: any("需要审批" in t and "shell_run" in t for _c, t in fs.sent))
        # 关闭 done 推送后不再发
        await host.update_config({"notify": {"done": False}})
        fs_new = host._channels["feishu"]
        host.observe_runtime_message({"type": "final", "run_id": "r4", "text": "x"})
        host.observe_runtime_message({"type": "status", "run_id": "r4", "state": "done"})
        await asyncio.sleep(0.05)
        assert fs_new.sent == []
        await host.shutdown()
    asyncio.run(main())


def test_host_config_commands_and_test_platform(tmp_path):
    _config_file(tmp_path)

    async def main():
        host, sessions, events, _h = _make_host(tmp_path)
        await host.start()
        events.clear()
        await host.handle("channel.config_get", {})
        cfg_msg = next(m for m in events if m["type"] == "channel.config")
        assert cfg_msg["config"]["platforms"]["telegram"]["bot_token_set"] is True
        assert TG_TOKEN not in json.dumps(events, ensure_ascii=False)
        # 更新：空 token 保留
        events.clear()
        await host.handle("channel.config_set", {"patch": {
            "platforms": {"telegram": {"bot_token": "", "allowed_users": ["42", "43"]}},
        }})
        assert any(m["type"] == "channel.ack" and m["ok"] for m in events)
        assert any(m["type"] == "channel.state" for m in events)
        assert ChannelStore(tmp_path).load()["platforms"]["telegram"]["bot_token"] == TG_TOKEN
        assert host._config["platforms"]["telegram"]["allowed_users"] == ["42", "43"]
        # 测试
        events.clear()
        await host.handle("channel.test", {"platform": "telegram"})
        ack = next(m for m in events if m["type"] == "channel.ack")
        assert ack["ok"] is True
        events.clear()
        await host.handle("channel.test", {"platform": "nope"})
        assert next(m for m in events if m["type"] == "channel.ack")["ok"] is False
        # 状态载荷
        state = host.status_payload()
        assert state["platforms"]["telegram"]["running"] is True
        assert state["platforms"]["feishu"]["running"] is True
        assert state["platforms"]["discord"]["enabled"] is False
        await host.shutdown()
    asyncio.run(main())


# ---------------------------------------------------------------------------
# 定时 / 事件任务 ↔ IM 通道
# ---------------------------------------------------------------------------

def test_parse_schedule_command_formats():
    from datetime import datetime, timezone
    from yoai.scheduler.im_commands import parse_schedule_command
    from yoai.scheduler.models import SchedulerError
    tr, prompt = parse_schedule_command("daily 09:00 汇总今天的目标")
    assert tr.kind == "daily" and tr.time == "09:00" and prompt == "汇总今天的目标"
    tr, prompt = parse_schedule_command("every 30m 检查服务")
    assert tr.kind == "interval" and tr.every_s == 1800 and prompt == "检查服务"
    tr, prompt = parse_schedule_command("every 2h 写周报")
    assert tr.every_s == 7200
    tr, prompt = parse_schedule_command("cron 30 9 * * 1-5 整理本周工作")
    assert tr.kind == "cron" and tr.expr == "30 9 * * 1-5" and prompt == "整理本周工作"
    tr, prompt = parse_schedule_command("once 2030-01-02 09:00 提醒我交作业")
    assert tr.kind == "once" and prompt == "提醒我交作业"
    assert datetime.fromisoformat(tr.at).year == 2030
    tr, prompt = parse_schedule_command("weekly 一,三,五@08:30 做计划")
    assert tr.kind == "weekly" and tr.weekdays == [0, 2, 4] and tr.time == "08:30"
    with pytest.raises(SchedulerError):
        parse_schedule_command("every 1m 太快")
    with pytest.raises(SchedulerError):
        parse_schedule_command("daily 9点 中文时间")
    with pytest.raises(SchedulerError):
        parse_schedule_command("daily 09:00")


def test_host_schedule_commands_and_retry_action(tmp_path):
    _config_file(tmp_path)

    async def main():
        from datetime import datetime, timezone
        from yoai.scheduler.engine import SchedulerEngine
        from yoai.scheduler.models import RunResult
        from yoai.scheduler.store import SchedulerStore

        host, sessions, events, _h = _make_host(tmp_path)
        store = SchedulerStore(tmp_path / "scheduler")
        ran: list[tuple[str, str]] = []
        state_pushes = []

        async def runner(job, record, prompt):
            ran.append((job.id, prompt))
            return RunResult(ok=True, summary="做完了")

        async def push_state():
            state_pushes.append(1)

        engine = SchedulerEngine(
            store, runner, clock=lambda: datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc))
        host.scheduler = SimpleNamespace(engine=engine, store=store, push_state=push_state)
        await host.start()
        ch = host._channels["telegram"]
        await host.handle_inbound(_msg("/schedule daily 09:00 汇总今天的目标"))
        jobs = store.list_jobs()
        assert len(jobs) == 1
        job = jobs[0]
        assert job.created_by == "im" and job.notify_targets == ["telegram:-1001"]
        assert job.notify_on == ["ok", "failed"]
        assert "已创建定时任务" in ch.sent[-1][1] and job.id in ch.sent[-1][1]
        await host.handle_inbound(_msg("/jobs"))
        assert job.id in ch.sent[-1][1] and "汇总今天的目标" in ch.sent[-1][1]
        await host.handle_inbound(_msg(f"/job off {job.id}"))
        assert store.get(job.id).enabled is False and "已暂停" in ch.sent[-1][1]
        await host.handle_inbound(_msg(f"/job on {job.id}"))
        assert store.get(job.id).enabled is True and "已恢复" in ch.sent[-1][1]
        # /schedule 解析失败不建任务
        await host.handle_inbound(_msg("/schedule daily 25:00 错误"))
        assert "没有创建" in ch.sent[-1][1] and len(store.list_jobs()) == 1
        # /retry 指令立即运行
        await host.handle_inbound(_msg(f"/retry {job.id}"))
        assert await _wait(lambda: len(ran) == 1)
        assert ran[0][1] == "汇总今天的目标" and "已重新开始运行" in ch.sent[-1][1]
        # 失败通知内联按钮回调重试（未授权用户无效）
        ran.clear()
        await host.handle_action(ChannelAction(
            platform="telegram", token="", approved=True, user_id="666",
            kind="retry", value=job.id, chat_id="-1001"))
        await asyncio.sleep(0.05)
        assert ran == []
        await host.handle_action(ChannelAction(
            platform="telegram", token="", approved=True, user_id="42",
            kind="retry", value=job.id, chat_id="-1001"))
        assert await _wait(lambda: len(ran) == 1)
        # /task 与直接发消息一样执行
        await host.handle_inbound(_msg("/task 帮我查天气"))
        assert await _wait(lambda: not host._chat_tasks)
        assert any("答复：[消息通道 · Telegram]" in t and "帮我查天气" in t for _c, t in ch.sent)
        await host.handle_inbound(_msg(f"/job delete {job.id}"))
        assert store.get(job.id) is None and "已删除" in ch.sent[-1][1]
        assert state_pushes
        await host.shutdown()
    asyncio.run(main())


def test_host_push_targets_files_and_retry_button(tmp_path):
    _config_file(tmp_path)
    note = tmp_path / "note.txt"
    note.write_text("这是一份文本产物", encoding="utf-8")

    async def main():
        host, _sessions, _events, _h = _make_host(tmp_path)
        await host.start()
        tg = host._channels["telegram"]
        fs = host._channels["feishu"]
        opts = {o["id"]: o for o in host.notify_target_options()}
        assert {"all", "telegram:99", "feishu"} <= set(opts)
        assert opts["telegram:99"]["ready"] and opts["feishu"]["ready"]
        # 纯文本推送：Telegram 带重试按钮，群机器人不带
        res = await host.push({
            "targets": ["telegram:99", "feishu"], "text": "❌ 定时任务失败「周报」",
            "files": [{"name": "note.txt", "path": str(note)}], "retry_job_id": "job123",
        })
        assert all(r["ok"] for r in res)
        tg_text = [t for cid, t in tg.sent if cid == "99"][-1]
        fs_text = fs.sent[-1][1]
        assert "定时任务失败" in tg_text and "这是一份文本产物" in tg_text
        assert "这是一份文本产物" in fs_text
        assert tg.buttons and tg.buttons[-1][0][0]["callback_data"] == "jbr:job123"
        assert not fs.buttons
        # 不支持文件的目标失败 / 未连接目标返回错误
        res2 = await host.push({"targets": ["discord"], "text": "hello"})
        assert res2 and res2[0]["ok"] is False and "未启用" in res2[0]["error"]
        await host.shutdown()
    asyncio.run(main())


def test_telegram_discord_wecom_send_files(monkeypatch, tmp_path):
    note = tmp_path / "报告.md"
    note.write_text("# 报告\n内容", encoding="utf-8")

    # Telegram sendDocument multipart
    tg_calls = []

    def tg_post(url, fields=None, files=None, *, timeout=30):
        tg_calls.append((url, fields, files))
        return 200, json.dumps({"ok": True, "result": {"message_id": 1}})

    monkeypatch.setattr("yoai.channels.telegram.post_multipart", tg_post)
    tg = TelegramChannel("telegram", {"enabled": True, "bot_token": TG_TOKEN})
    sent, err = tg.send_files("42", [str(note)], caption="产物")
    assert sent == 1 and err == ""
    url, fields, files = tg_calls[-1]
    assert url.endswith("/sendDocument") and fields["chat_id"] == "42" and fields["caption"] == "产物"
    assert files["document"][0] == "报告.md" and files["document"][1].startswith(b"# ")

    # Discord webhook multipart
    dc_calls = []

    def dc_post(url, fields=None, files=None, *, timeout=30):
        dc_calls.append((url, fields, files))
        return 204, ""

    monkeypatch.setattr("yoai.channels.webhook.post_multipart", dc_post)
    dc = DiscordWebhookChannel("discord", {"enabled": True, "webhook_url": DISCORD_URL})
    sent, err = dc.send_files("", [str(note)], caption="完成")
    assert sent == 1 and err == ""
    _url, fields, files = dc_calls[-1]
    payload = json.loads(fields["payload_json"])
    assert payload["attachments"][0]["filename"] == "报告.md" and payload["content"] == "完成"
    assert files["files[0]"][0] == "报告.md"

    # 企微：upload_media → send file
    wc_upload = []
    wc_send = []

    def wc_post_multi(url, fields=None, files=None, *, timeout=30):
        wc_upload.append((url, files))
        return 200, json.dumps({"errcode": 0, "media_id": "m123"})

    def wc_post_json(url, payload=None, *, timeout=15):
        wc_send.append(payload)
        return 200, json.dumps({"errcode": 0})

    monkeypatch.setattr("yoai.channels.webhook.post_multipart", wc_post_multi)
    monkeypatch.setattr("yoai.channels.webhook.post_json", wc_post_json)
    wc = WecomBotChannel("wecom", {"enabled": True, "webhook_url": WECOM_URL})
    sent, err = wc.send_files("", [str(note)])
    assert sent == 1 and err == ""
    assert "upload_media" in wc_upload[-1][0] and "key=abc" in wc_upload[-1][0]
    assert wc_send[-1] == {"msgtype": "file", "file": {"media_id": "m123"}}

    # Telegram 回调解析重试按钮
    tg2 = _FakeTelegram({"enabled": True, "bot_token": TG_TOKEN})
    actions = []
    tg2._on_action = actions.append
    tg2._dispatch({"update_id": 9, "callback_query": {
        "id": "cb9", "data": "jbr:job123", "from": {"id": 42},
        "message": {"message_id": 1, "chat": {"id": 42, "type": "private"}},
    }})
    assert actions and actions[0].kind == "retry" and actions[0].value == "job123"
    assert actions[0].user_id == "42"


# ---------------------------------------------------------------------------
# runtime 钩子：send 旁路
# ---------------------------------------------------------------------------

def test_runtime_send_notifies_channel_host(tmp_path):
    import yoai_runtime

    rt = yoai_runtime.Runtime.__new__(yoai_runtime.Runtime)
    rt._write_lock = asyncio.Lock()
    seen = []

    class _Host:
        def observe_runtime_message(self, msg):
            seen.append(msg)

    rt.channel_host = _Host()

    async def main():
        await rt.send({"v": 1, "type": "final", "run_id": "r1", "text": "hi"})

    import io
    old = sys.stdout
    sys.stdout = io.StringIO()
    try:
        asyncio.run(main())
    finally:
        sys.stdout = old
    assert seen and seen[0]["type"] == "final" and seen[0]["text"] == "hi"


def test_runtime_channel_command_dispatch_and_shutdown():
    import yoai_runtime

    rt = yoai_runtime.Runtime.__new__(yoai_runtime.Runtime)
    calls: list[tuple] = []

    class _Host:
        started = True

        async def handle(self, typ, cmd):
            calls.append(("handle", typ, dict(cmd)))

        async def shutdown(self):
            calls.append(("shutdown",))

        def observe_runtime_message(self, msg):
            pass

        def note_run_input(self, run_id, text):
            calls.append(("note", run_id, text))

        def owns(self, agent):
            return getattr(agent, "_is_channel_agent", False)

        def is_session(self, sid):
            return sid == "chan-session"

    rt.channel_host = _Host()
    rt.scheduler = None
    rt._ensure_agent = lambda: None
    rt.tasks = {}
    rt.pending_approvals = {}
    rt.mcp_manager = None
    rt._persist_task_queue = lambda: None

    async def main():
        assert await rt.handle({"type": "channel.state"}) is True
        assert calls[0] == ("handle", "channel.state", {"type": "channel.state"})
        # shutdown 也会关掉通道宿主
        assert await rt.handle({"type": "shutdown"}) is False
        assert calls[-1] == ("shutdown",)

    asyncio.run(main())
    # 通道会话的权限固定 smart，不跟随桌面档位
    channel_agent = SimpleNamespace(_is_channel_agent=True)
    assert rt._sync_permission_for_session(channel_agent) == "smart"
def test_host_inbound_event_callback_and_biz_commands(tmp_path):
    _config_file(tmp_path)

    class _BizTask:
        def __init__(self, tid, title, status="draft"):
            self.id = tid
            self.title = title
            self.status = status

        def trigger_text(self):
            return "定时 · 每天 09:00"

    class _Biz:
        def __init__(self):
            self.tasks = [_BizTask("bt_abc123", "会议跟进"), _BizTask("bt_def456", "周报整理")]
            self.calls = []

            holder = self

            class _Store:
                def list(self_inner):
                    return list(holder.tasks)

            self.store = _Store()

        def enqueue(self, task_id, **kw):
            self.calls.append(("enqueue", task_id, kw))
            return "已排队"

        def approve(self, task_id, step_id, approved, **kw):
            self.calls.append(("approve", task_id, approved, kw))
            return "已确认"

        async def cancel_task(self, task_id):
            self.calls.append(("cancel", task_id))
            return "已取消"

    async def main():
        host, _sessions, _events, _h = _make_host(tmp_path)
        biz = _Biz()
        inbound = []

        async def on_inbound(msg, text):
            inbound.append((msg.platform, msg.chat_id, msg.user_id, text))

        host.business = biz
        host._on_inbound = on_inbound
        await host.start()
        ch = host._channels["telegram"]

        await host.handle_inbound(_msg("帮我总结一下", chat_type="private"))
        await _wait(lambda: len(inbound) == 1)
        assert inbound[0][0] == "telegram" and inbound[0][3] == "帮我总结一下"
        assert not any(c[0] in ("enqueue", "approve", "cancel") for c in biz.calls)

        before = len(inbound)
        await host.handle_inbound(_msg("/biz"))
        assert any("会议跟进" in s[1] and "bt_abc123" in s[1] for s in ch.sent)
        await host.handle_inbound(_msg("/biz run bt_abc"))
        assert biz.calls[-1] == ("enqueue", "bt_abc123", {"trigger": "im"})
        await host.handle_inbound(_msg("/biz approve bt_def"))
        assert biz.calls[-1][0] == "approve" and biz.calls[-1][1] == "bt_def456"
        assert biz.calls[-1][2] is True
        await host.handle_inbound(_msg("/biz reject bt_abc123"))
        assert biz.calls[-1][0] == "approve" and biz.calls[-1][2] is False
        await host.handle_inbound(_msg("/biz cancel bt_abc123"))
        assert biz.calls[-1] == ("cancel", "bt_abc123")
        await host.handle_inbound(_msg("/biz run nope"))
        assert any("找不到" in s[1] for s in ch.sent)
        await host.handle_inbound(_msg("/biz unknown"))
        assert any("用法" in s[1] for s in ch.sent)
        assert len(inbound) == before  # 斜杠指令不触发 IM 事件
        await host.shutdown()

    asyncio.run(main())



def test_business_approval_buttons_and_show_command(tmp_path):
    _config_file(tmp_path)

    class _ShowTask:
        def __init__(self):
            self.id = "bt_abc123"
            self.title = "会议跟进"
            self.status = "waiting_approval"
            self.trigger_text = lambda: "定时 · 每天 09:00"
            self.completed_step_count = lambda: 1
            self.steps = [1, 2, 3]
            self.description = "整理会议行动项"
            self.pending_approval = {"task_id": self.id, "step_id": "s1", "title": "确认行动项清单", "summary": "共 3 条行动项"}
            self.retry_state = {}
            self.retry_max = 2
            self.last_error = ""
            self.artifacts = [{"name": "行动项清单.md"}]

    class _Biz:
        def __init__(self):
            self.task = _ShowTask()
            self.calls = []
            holder = self

            class _Store:
                def list(self_inner):
                    return [holder.task]

            self.store = _Store()

        def approve(self, task_id, step_id, approved, **kw):
            self.calls.append(("approve", task_id, approved, kw))
            return "已确认，继续执行" if approved else "已驳回"

    async def main():
        host, _sessions, _events, _h = _make_host(tmp_path)
        biz = _Biz()
        host.business = biz
        await host.start()
        tg = host._channels["telegram"]
        fs = host._channels["feishu"]

        # 待确认推送：Telegram 带批准/驳回按钮，群机器人不带
        res = await host.push({
            "targets": ["telegram:99", "feishu"], "text": "⏸ 业务任务待确认「会议跟进」",
            "approval": {"task_id": "bt_abc123", "step_id": "s1", "title": "确认行动项清单"},
        })
        assert all(r["ok"] for r in res)
        assert tg.buttons and [b["callback_data"] for b in tg.buttons[-1][0]] == ["bab:bt_abc123:1", "bab:bt_abc123:0"]
        assert not fs.buttons

        # /biz show 输出详情（状态、进度、待确认、可用指令）
        await host.handle_inbound(_msg("/biz show bt_abc"))
        detail = tg.sent[-1][1]
        assert "业务任务「会议跟进」" in detail and "待确认：确认行动项清单" in detail
        assert "进度：1/3 步" in detail and "/biz approve bt_abc123" in detail
        assert "行动项清单.md" in detail
        await host.handle_inbound(_msg("/biz detail bt_abc"))
        assert "/biz reject bt_abc123" in tg.sent[-1][1]

        # 按钮回调：批准 / 驳回
        await host.handle_action(ChannelAction(
            platform="telegram", token="", approved=True, chat_id="99",
            user_id="42", kind="business_approval", value="bt_abc123:1"))
        assert biz.calls[-1][0] == "approve" and biz.calls[-1][1] == "bt_abc123" and biz.calls[-1][2] is True
        assert biz.calls[-1][3].get("note") == "IM 按钮确认" and "IM 用户 42" in biz.calls[-1][3].get("by", "")
        assert "已确认" in tg.sent[-1][1]
        await host.handle_action(ChannelAction(
            platform="telegram", token="", approved=False, chat_id="99",
            user_id="42", kind="business_approval", value="bt_abc123:0"))
        assert biz.calls[-1][2] is False and "已驳回" in tg.sent[-1][1]
        # 未授权用户不触发审批
        before = len(biz.calls)
        await host.handle_action(ChannelAction(
            platform="telegram", token="", approved=True, chat_id="99",
            user_id="666", kind="business_approval", value="bt_abc123:1"))
        assert len(biz.calls) == before
        await host.shutdown()

        # Telegram 回调解析 bab:<task>:<0|1>
        tg2 = _FakeTelegram({"enabled": True, "bot_token": TG_TOKEN})
        actions = []
        tg2._on_action = actions.append
        tg2._dispatch({"update_id": 10, "callback_query": {
            "id": "cb10", "data": "bab:bt_abc123:1", "from": {"id": 42},
            "message": {"message_id": 1, "chat": {"id": 42, "type": "private"}},
        }})
        assert actions and actions[0].kind == "business_approval"
        assert actions[0].value == "bt_abc123:1" and actions[0].chat_id == "42"
        assert actions[0].user_id == "42"

    asyncio.run(main())