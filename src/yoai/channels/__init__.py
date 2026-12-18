"""外部消息通道：把微信/QQ/飞书/钉钉/TG/企微/Discord 接到 YoAi。

对外入口：
- ChannelHost：宿主（runtime 构造），管理适配器生命周期、聊天↔会话绑定、
  审批/澄清路由、桌面任务通知推送；
- ChannelStore：channels.json 配置读写（密钥只写不读回）；
- TelegramChannel：长轮询收发 + 内联按钮审批；
- 群机器人 webhook（飞书/钉钉/企微/Discord）：出站通知推送。

设计原则：未授权用户一律拒绝（fail closed）；密钥不回显；webhook URL 仅允许
官方域名（防 SSRF）。
"""

from __future__ import annotations

from yoai.channels.base import BaseChannel, ChannelAction, InboundMessage
from yoai.channels.host import ChannelHost
from yoai.channels.models import (
    INTERACTIVE_PLATFORMS,
    LABELS,
    PLATFORMS,
    WEBHOOK_PLATFORMS,
    merge_config,
    normalize_config,
    public_config,
)
from yoai.channels.store import ChannelStore
from yoai.channels.telegram import TelegramChannel
from yoai.channels.webhook import (
    DingTalkBotChannel,
    DiscordWebhookChannel,
    FeishuBotChannel,
    WecomBotChannel,
)

__all__ = [
    "BaseChannel",
    "ChannelAction",
    "ChannelHost",
    "ChannelStore",
    "DingTalkBotChannel",
    "DiscordWebhookChannel",
    "FeishuBotChannel",
    "INTERACTIVE_PLATFORMS",
    "InboundMessage",
    "LABELS",
    "PLATFORMS",
    "TelegramChannel",
    "WEBHOOK_PLATFORMS",
    "WecomBotChannel",
    "merge_config",
    "normalize_config",
    "public_config",
]