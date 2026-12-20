"""无人值守权限（方案第 6 节）：定时任务没有人能点审批弹窗，所以 fail closed。

拍板（2026-11-27）：默认 = 只读 + 记忆/目标内部写。
白名单外的工具**直接拒绝、不弹窗**，并记录到运行结果里。

本模块不依赖 Core；S2 接入 runtime 时，用 ``UnattendedGate`` 作为审批回调
（替代会弹窗的 ``_request_host``），并按 ``allowed_set`` 构造 AllowlistPolicy。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlsplit

# 只读：查记忆 / 查文件 / 联网读
READ_ONLY_TOOLS = frozenset({
    "all_topics", "events_between", "facts_by_tag", "list_facts", "list_goals",
    "recall_fact", "related_events", "summarize_theme",
    "kb_search", "kb_get",
    "file_list", "file_read", "file_ro_list", "file_ro_read",
    "proj_list", "proj_read",
    "web_search", "web_fetch",
    "now", "recent_events", "list_tools",
    "schedule_list", "schedule_runs",
    "business_list", "business_get", "business_templates",
})

# 记忆 / 目标内部写（只改 YoAi 自己的状态，不碰用户文件和系统）
MEMORY_WRITE_TOOLS = frozenset({
    "remember_event", "remember_fact", "create_goal", "complete_goal",
    # 只写定时任务专属产物目录（<data_dir>/scheduler/artifacts），用于随 IM 通知发回
    "schedule_write_artifact",
    # 只写业务任务专属产物目录（<data_dir>/business/artifacts），且仅在业务任务运行期生效
    "business_write_artifact",
})

# 永远不允许无人值守——即使用户在 allowed_tools 里勾了也不放行
NEVER_UNATTENDED = frozenset({
    "shell_run",                   # 执行命令
    "forget_fact", "forget_event", # 删除记忆
    "proj_write", "proj_patch",    # 改项目文件
    "file_create", "file_patch",   # 写工作区文件
    "open_url",                    # 无人时弹系统浏览器没有意义，也可被注入利用
    "schedule_create", "schedule_cancel", "schedule_run_now",  # 定时任务不能自我繁殖
    "skill_run", "ct_anchor",      # 执行技能脚本 / 向外提交
    # 电脑操作执行类 / Blender 执行：无人值守绝不动用户桌面或跑建模脚本
    "mouse_action", "key_action", "window_action", "computer_batch", "computer_task",
    "blender_run", "blender_render",
})

DEFAULT_UNATTENDED = READ_ONLY_TOOLS | MEMORY_WRITE_TOOLS


def is_never_allowed(tool: str) -> bool:
    """黑名单 + 所有外部扩展工具（MCP/Skill 以前缀区分）默认不放行。"""
    if tool in NEVER_UNATTENDED:
        return True
    if tool.startswith("schedule_") and tool not in READ_ONLY_TOOLS:
        return True                # 定时任务不能自我繁殖 / 自我改写
    if tool.startswith("business_") and tool not in READ_ONLY_TOOLS and tool != "business_write_artifact":
        return True                # 无人值守不能自行创建/启动/审批业务任务
    return tool.startswith(("mcp__", "mcp.", "skill__", "skill."))


def allowed_set(extra: list[str] | tuple[str, ...] = ()) -> set[str]:
    """默认白名单 ∪ 用户额外勾选，再剔除永不放行的。"""
    return {t for t in (DEFAULT_UNATTENDED | set(extra)) if not is_never_allowed(t)}


def unattended_fetch_reason(arguments: object) -> str:
    """无人值守下 web_fetch 的额外约束：禁止把数据拼进查询串 / 超长路径外带。

    网页内容是不可信输入，模型可能被注入后把个人记忆拼进 URL 发出去。
    定时/业务任务仍允许抓取普通文章，但只接受无 query、无 fragment、
    路径短且不含长令牌（base64/hex 等）的 https 地址；不满足返回原因。
    """
    args = arguments if isinstance(arguments, dict) else {}
    url = args.get("url")
    if not isinstance(url, str) or not url.strip():
        return "缺少 URL"
    raw = url.strip()
    try:
        parts = urlsplit(raw)
    except ValueError:
        return "URL 无法解析"
    if parts.scheme.lower() != "https":
        return "仅允许 https"
    if not parts.hostname:
        return "缺少主机名"
    if parts.username or parts.password:
        return "禁止在 URL 中携带凭据"
    if parts.query or parts.fragment:
        return "无人值守禁止带查询参数或锚点的 URL（防止把数据拼进 URL 外发）"
    path = parts.path or "/"
    if len(path) > 120:
        return "URL 路径过长（可能夹带外发数据）"
    for seg in path.split("/"):
        # 长且不含常见分词符的连续串（hex/base64 载荷）一律视为可疑
        if len(seg) >= 32 and ("-" not in seg and "_" not in seg and "." not in seg):
            return "URL 路径含可疑长令牌"
    return ""


@dataclass
class UnattendedGate:
    """审批回调替身：不弹窗，按白名单立即给出 allow/deny，并记账。"""

    extra: list[str] = field(default_factory=list)
    denied: list[str] = field(default_factory=list)
    denied_reasons: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._allowed = allowed_set(self.extra)

    def note_denied(self, tool: str, reason: str = "") -> None:
        if tool and tool not in self.denied:
            self.denied.append(tool)
        if reason:
            self.denied_reasons.append(f"{tool}: {reason}")

    def decide(self, tool: str, arguments: object = None) -> bool:
        if tool in self._allowed:
            if tool == "web_fetch":
                why = unattended_fetch_reason(arguments)
                if why:
                    self.note_denied(tool, why)
                    return False
            return True
        self.note_denied(tool)
        return False


class UnattendedPolicy:
    """无人值守权限策略：白名单内放行，白名单外交给 gate 审批（必拒）。

    额外在策略层检查 web_fetch 参数——允许名单里的工具 Core 不会走审批回调，
    所以参数级限制必须在这里生效。
    """

    def __init__(self, allowed: set[str], gate: UnattendedGate | None = None) -> None:
        self.allowed = set(allowed)
        self.mode = "auto"
        self.gate = gate

    async def check(self, tool_name: str, arguments: dict) -> object:
        from yai_core.spi import PermissionDecision

        if tool_name not in self.allowed:
            return PermissionDecision.ASK
        if tool_name == "web_fetch":
            why = unattended_fetch_reason(arguments)
            if why:
                if self.gate is not None:
                    self.gate.note_denied(tool_name, why)
                return PermissionDecision.DENY
        return PermissionDecision.ALLOW
