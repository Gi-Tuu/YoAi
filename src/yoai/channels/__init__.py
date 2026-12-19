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

from yoai._lazy import package_dir, resolve_lazy

_LAZY_EXPORTS = {
    "BaseChannel": ("yoai.channels.base", "BaseChannel"),
    "ChannelAction": ("yoai.channels.base", "ChannelAction"),
    "InboundMessage": ("yoai.channels.base", "InboundMessage"),
    "ChannelHost": ("yoai.channels.host", "ChannelHost"),
    "INTERACTIVE_PLATFORMS": ("yoai.channels.models", "INTERACTIVE_PLATFORMS"),
    "LABELS": ("yoai.channels.models", "LABELS"),
    "PLATFORMS": ("yoai.channels.models", "PLATFORMS"),
    "WEBHOOK_PLATFORMS": ("yoai.channels.models", "WEBHOOK_PLATFORMS"),
    "merge_config": ("yoai.channels.models", "merge_config"),
    "normalize_config": ("yoai.channels.models", "normalize_config"),
    "public_config": ("yoai.channels.models", "public_config"),
    "ChannelStore": ("yoai.channels.store", "ChannelStore"),
    "TelegramChannel": ("yoai.channels.telegram", "TelegramChannel"),
    "DingTalkBotChannel": ("yoai.channels.webhook", "DingTalkBotChannel"),
    "DiscordWebhookChannel": ("yoai.channels.webhook", "DiscordWebhookChannel"),
    "FeishuBotChannel": ("yoai.channels.webhook", "FeishuBotChannel"),
    "WecomBotChannel": ("yoai.channels.webhook", "WecomBotChannel"),
}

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


def __getattr__(name: str):
    return resolve_lazy(__name__, _LAZY_EXPORTS, name)


def __dir__() -> list[str]:
    return package_dir(globals(), _LAZY_EXPORTS)