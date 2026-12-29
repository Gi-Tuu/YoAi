"""消息通道配置模型：归一化、合并更新、公开视图（密钥脱敏）。"""

from __future__ import annotations

import copy
from typing import Any

PLATFORMS: tuple[str, ...] = ("telegram", "feishu", "dingtalk", "wecom", "discord")
# 支持双向对话（收消息 + 发消息）的平台；其余目前只做出站推送。
INTERACTIVE_PLATFORMS = frozenset({"telegram"})
WEBHOOK_PLATFORMS = frozenset({"feishu", "dingtalk", "wecom", "discord"})
LABELS: dict[str, str] = {
    "telegram": "Telegram",
    "feishu": "飞书",
    "dingtalk": "钉钉",
    "wecom": "企业微信",
    "discord": "Discord",
}
# 各平台配置字段与默认值（白名单式，未知字段一律丢弃）
PLATFORM_FIELDS: dict[str, dict[str, Any]] = {
    "telegram": {
        "enabled": False,
        "bot_token": "",
        "allowed_users": [],
        "notify_chat_id": "",
        # 完成通知仅推送运行时长达到该秒数的任务，避免几秒的闲聊也刷屏；失败与审批不受限制
        "min_done_seconds": 0,
    },
    "feishu": {"enabled": False, "webhook_url": "", "secret": ""},
    "dingtalk": {"enabled": False, "webhook_url": "", "secret": ""},
    "wecom": {"enabled": False, "webhook_url": ""},
    "discord": {"enabled": False, "webhook_url": ""},
}
# 敏感字段：不通过 IPC 回显；更新时空字符串表示「保持不变」、null 表示清除。
SECRET_FIELDS: dict[str, tuple[str, ...]] = {
    "telegram": ("bot_token",),
    "feishu": ("webhook_url", "secret"),
    "dingtalk": ("webhook_url", "secret"),
    "wecom": ("webhook_url",),
    "discord": ("webhook_url",),
}
REQUIRED_FIELD: dict[str, str] = {
    "telegram": "bot_token",
    "feishu": "webhook_url",
    "dingtalk": "webhook_url",
    "wecom": "webhook_url",
    "discord": "webhook_url",
}
NOTIFY_KINDS: tuple[str, ...] = ("done", "failed", "approval")

_MAX_STR = 4096
_MAX_BINDINGS = 100


def _clean_str(value: Any, limit: int = _MAX_STR) -> str:
    if value is None:
        return ""
    return str(value).strip()[:limit]


def _clean_users(value: Any) -> list[str]:
    if isinstance(value, str):
        items = [part.strip() for part in value.replace("\n", ",").split(",")]
    elif isinstance(value, (list, tuple, set)):
        items = [_clean_str(item, 64) for item in value]
    else:
        return []
    out: list[str] = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out[:50]


def default_config() -> dict[str, Any]:
    return {
        "v": 1,
        "enabled": True,
        "notify": {kind: True for kind in NOTIFY_KINDS},
        "platforms": {
            name: copy.deepcopy(fields) for name, fields in PLATFORM_FIELDS.items()
        },
        "bindings": {},
    }


def normalize_config(raw: Any) -> dict[str, Any]:
    """把任意读入的 JSON 收敛成合法配置；缺失/非法字段回落默认值。"""
    base = default_config()
    if not isinstance(raw, dict):
        return base
    base["enabled"] = bool(raw.get("enabled", True))
    notify_raw = raw.get("notify") if isinstance(raw.get("notify"), dict) else {}
    for kind in NOTIFY_KINDS:
        base["notify"][kind] = bool(notify_raw.get(kind, True))
    platforms_raw = raw.get("platforms") if isinstance(raw.get("platforms"), dict) else {}
    for name in PLATFORMS:
        fields = PLATFORM_FIELDS[name]
        src = platforms_raw.get(name) if isinstance(platforms_raw.get(name), dict) else {}
        dst = base["platforms"][name]
        for field, default in fields.items():
            if field not in src:
                continue
            value = src.get(field)
            if field == "enabled":
                dst[field] = bool(value)
            elif field == "allowed_users":
                dst[field] = _clean_users(value)
            elif field == "min_done_seconds":
                try:
                    dst[field] = min(3600, max(0, int(value)))
                except (TypeError, ValueError):
                    dst[field] = 30
            else:
                dst[field] = _clean_str(value)
    bindings_raw = raw.get("bindings") if isinstance(raw.get("bindings"), dict) else {}
    bindings: dict[str, dict[str, Any]] = {}
    for key, item in bindings_raw.items():
        if not isinstance(item, dict):
            continue
        platform = _clean_str(item.get("platform"), 32)
        chat_id = _clean_str(item.get("chat_id"), 128)
        session_id = _clean_str(item.get("session_id"), 128)
        if platform not in PLATFORMS or not chat_id or not session_id:
            continue
        bindings[_clean_str(key, 200) or f"{platform}:{chat_id}"] = {
            "platform": platform,
            "chat_id": chat_id,
            "session_id": session_id,
            "title": _clean_str(item.get("title"), 120),
            "user_name": _clean_str(item.get("user_name"), 120),
            "created_at": _clean_str(item.get("created_at"), 40),
        }
        if len(bindings) >= _MAX_BINDINGS:
            break
    base["bindings"] = bindings
    return base


def merge_config(current: dict[str, Any], patch: Any) -> dict[str, Any]:
    """把前端提交的补丁合并进现有配置。密钥留空表示不修改，null 表示清除。"""
    cfg = normalize_config(current)
    if not isinstance(patch, dict):
        return cfg
    if "enabled" in patch:
        cfg["enabled"] = bool(patch.get("enabled"))
    notify_patch = patch.get("notify")
    if isinstance(notify_patch, dict):
        for kind in NOTIFY_KINDS:
            if kind in notify_patch:
                cfg["notify"][kind] = bool(notify_patch.get(kind))
    platforms_patch = patch.get("platforms")
    if isinstance(platforms_patch, dict):
        for name in PLATFORMS:
            upd = platforms_patch.get(name)
            if not isinstance(upd, dict):
                continue
            dst = cfg["platforms"][name]
            secrets = SECRET_FIELDS[name]
            for field in PLATFORM_FIELDS[name]:
                if field not in upd:
                    continue
                value = upd.get(field)
                if field in secrets:
                    if value is None:
                        dst[field] = ""
                    elif isinstance(value, str):
                        cleaned = value.strip()
                        if cleaned:
                            dst[field] = cleaned[:_MAX_STR]
                        # 空字符串：保持已保存的密钥不变（前端不回显密钥）
                elif field == "enabled":
                    dst[field] = bool(value)
                elif field == "allowed_users":
                    dst[field] = _clean_users(value)
                elif field == "min_done_seconds":
                    try:
                        dst[field] = min(3600, max(0, int(value)))
                    except (TypeError, ValueError):
                        pass
                else:
                    dst[field] = _clean_str(value)
    return cfg


def platform_configured(platform: str, pcfg: dict[str, Any]) -> bool:
    required = REQUIRED_FIELD.get(platform, "")
    return bool(required and str(pcfg.get(required) or "").strip())


def public_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """给前端的公开视图：敏感字段只给 *_set 布尔，不回显原文。"""
    cfg = normalize_config(cfg)
    platforms: dict[str, dict[str, Any]] = {}
    for name in PLATFORMS:
        pcfg = cfg["platforms"][name]
        pub: dict[str, Any] = {
            "enabled": bool(pcfg.get("enabled")),
            "configured": platform_configured(name, pcfg),
            "interactive": name in INTERACTIVE_PLATFORMS,
            "label": LABELS[name],
        }
        for field in PLATFORM_FIELDS[name]:
            if field in SECRET_FIELDS[name]:
                pub[f"{field}_set"] = bool(str(pcfg.get(field) or "").strip())
            else:
                pub[field] = copy.deepcopy(pcfg.get(field))
        platforms[name] = pub
    bindings = [
        {"key": key, **copy.deepcopy(item)}
        for key, item in sorted(
            cfg["bindings"].items(),
            key=lambda kv: str(kv[1].get("created_at") or ""),
        )
    ]
    return {
        "v": 1,
        "enabled": bool(cfg["enabled"]),
        "notify": copy.deepcopy(cfg["notify"]),
        "platforms": platforms,
        "bindings": bindings,
    }