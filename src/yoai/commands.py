"""桌面端斜杠指令：解析与帮助文案（纯函数，便于测试与前端对齐）。

只识别以 `/` 开头的单条指令；普通文本（包括路径 `/etc/hosts` 以外带中文的句子）
照常交给模型。指令本身不进入对话历史，由 runtime 直接执行并返回一段文本回复。
"""

from __future__ import annotations

import re
from typing import Any

COMMANDS: list[dict[str, Any]] = [
    {"name": "help", "aliases": ["?", "h"], "usage": "/help",
     "desc": "列出所有可用指令"},
    {"name": "compact", "aliases": ["compress"], "usage": "/compact [重点提示]",
     "desc": "立即把当前上下文压缩成摘要（可加一句额外保留要求）"},
    {"name": "clear", "aliases": ["reset"], "usage": "/clear",
     "desc": "清空当前会话的上下文（会话本身保留，重新开始）"},
    {"name": "new", "aliases": [], "usage": "/new [会话名]",
     "desc": "新建一条会话"},
    {"name": "fork", "aliases": ["branch"], "usage": "/fork [新思路指令]",
     "desc": "从当前节点分叉一条新分支会话（原对话保留），可附带第一句新指令"},
    {"name": "sidechat", "aliases": ["tempchat"], "usage": "/sidechat",
     "desc": "打开右侧临时对话（默认只读、不占任务栏、关闭即销毁）"},
    {"name": "model", "aliases": [], "usage": "/model [模型 ID]",
     "desc": "查看可用模型，或切换到指定模型"},
    {"name": "permission", "aliases": ["perm"], "usage": "/permission [readonly|smart|manual|full]",
     "desc": "查看或切换当前会话的权限档位"},
    {"name": "status", "aliases": [], "usage": "/status",
     "desc": "查看会话、模型、权限与上下文占用情况"},
    {"name": "memory", "aliases": ["mem"], "usage": "/memory",
     "desc": "查看已记住的个人事实与长期目标"},
    {"name": "plan", "aliases": [], "usage": "/plan [off]",
     "desc": "切换到 Plan 模式（只读调研并输出可执行计划），/plan off 退出"},
    {"name": "goal", "aliases": [], "usage": "/goal [off]",
     "desc": "切换到 Goal 模式（目标驱动持续执行直到验收），/goal off 退出"},
    {"name": "mode", "aliases": [], "usage": "/mode [normal|plan|goal]",
     "desc": "查看或切换当前会话的工作模式"},
]

_ALIAS: dict[str, str] = {}
for _c in COMMANDS:
    _ALIAS[_c["name"]] = _c["name"]
    for _a in _c.get("aliases", []):
        _ALIAS[_a] = _c["name"]

_CMD_RE = re.compile(r"^/([A-Za-z?][A-Za-z0-9_-]{0,20})(?:\s+([\s\S]*))?$")


def parse_command(text: str) -> tuple[str, str] | None:
    """`/compact 保留建模细节` → ("compact", "保留建模细节")；非指令返回 None。"""
    raw = str(text or "").strip()
    m = _CMD_RE.match(raw)
    if not m:
        return None
    token = m.group(1).lower()
    name = _ALIAS.get(token, token)   # 未知指令原样返回，由调用方提示
    arg = (m.group(2) or "").strip()
    return name, arg


def help_text() -> str:
    lines = ["可用指令（输入指令直接回车，指令不会进入对话上下文）："]
    for c in COMMANDS:
        lines.append(f"  {c['usage']}  —  {c['desc']}")
    lines.append("提示：输入 / 会弹出指令菜单；Ctrl/上下文满时也会自动压缩早期对话。")
    return "\n".join(lines)