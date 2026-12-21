"""高风险任务收尾前的可验证自检（runtime 用）。

与两个已有护栏的分工：
- ``unverified_claim``：模型宣称完成但本轮**没有任何工具收据**；
- ``repair``：自动验收给出 ``verified_failure``（明确失败收据）；
- 这里管：本轮确实执行了高风险操作（写文件、跑 shell、动电脑/Blender、删记忆、
  调 MCP 等），但工具收据成功只代表调用没报错，不代表目标真的达成。

做法不是再问模型「你觉得完成了吗」，而是强制它先调用只读/检查类工具核实
真实状态（重读文件、看 git diff、跑检查、截屏确认等），再按实际结果汇报。
自检轮如果没有产生任何新的工具收据，会在最终答复后追加一句如实说明，防止
模型只凭记忆假装已经验证。
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

# 与 runtime_helpers._HIGH_RISK_TOOLS 保持同一口径（runtime 会显式传入自己的集合，
# 这里保留一份默认值，便于 Core 侧单测直接调用）。
DEFAULT_HIGH_RISK_TOOLS: frozenset[str] = frozenset({
    "shell_run", "computer_batch", "computer_task",
    "mouse_action", "key_action", "window_action",
    "blender_run", "blender_render",
    "file_create", "file_patch", "proj_write", "proj_patch",
    "forget_fact", "forget_event",
})

SELF_CHECK_CAVEAT = "（自检未执行额外验证工具，以上结论未经过独立核查。）"


def high_risk_tools_used(
    tools_used: Sequence[str] | None,
    *,
    high_risk: frozenset[str] | set[str] | None = None,
) -> list[str]:
    """按出现顺序返回本轮用过的高风险工具（去重，含 mcp__ 前缀工具）。"""
    risk = high_risk if high_risk is not None else DEFAULT_HIGH_RISK_TOOLS
    out: list[str] = []
    for raw in tools_used or ():
        name = str(raw or "").strip()
        if not name or name in out:
            continue
        if name in risk or name.startswith("mcp__"):
            out.append(name)
    return out


def should_self_check(
    tools_used: Sequence[str] | None,
    final_text: str,
    verification: Mapping[str, Any] | None = None,
    *,
    mode: str = "",
    high_risk: frozenset[str] | set[str] | None = None,
) -> bool:
    """高风险操作后是否需要触发一轮收尾自检。"""
    if str(mode or "").lower() == "plan":
        return False
    if not str(final_text or "").strip():
        return False
    if isinstance(verification, Mapping):
        # verified_failure 交给 repair 返工；避免同一轮既返工又自检浪费两次调用。
        if str(verification.get("status") or "") == "verified_failure":
            return False
    return bool(high_risk_tools_used(tools_used, high_risk=high_risk))


def _check_hints(high: list[str]) -> list[str]:
    hints: list[str] = []
    if any(t in {"file_create", "file_patch", "proj_write", "proj_patch"} for t in high):
        hints.append("- 重新读取被改写的文件（file_read / proj_inspect(action='read')），必要时看 git_inspect(action='diff')，确认内容真的落盘且符合要求。")
    if any(t == "shell_run" for t in high):
        hints.append("- 检查命令的真实退出码与输出，必要时重跑关键检查命令或测试，而不是相信记忆里的结果。")
    if any(t in {"computer_batch", "computer_task", "mouse_action", "key_action", "window_action"} for t in high):
        hints.append("- 用 computer_inspect(action='capture' / 'tree' / 'windows') 查看当前桌面，确认动作产生的界面状态符合预期。")
    if any(t in {"blender_run", "blender_render"} for t in high):
        hints.append("- 用 blender_inspect 检查场景对象/变换，必要时重新渲染预览确认输出。")
    if any(t in {"forget_fact", "forget_event"} for t in high):
        hints.append("- 用 memory_query(mode='facts') / recent_events 确认要删的内容确实不在了。")
    if any(t.startswith("mcp__") for t in high):
        hints.append("- 通过对应的只读查询工具回读外部系统状态，确认修改真实生效。")
    if not hints:
        hints.append("- 调用相应的只读查询工具或检查命令，确认目标状态真的达成。")
    hints.append("- 只根据实际检查结果汇报：已达成要说明检查依据；未达成请继续修复；确实无法验证就如实说明未验证，不要声称完成。")
    return hints


def self_check_prompt(
    tools_used: Sequence[str] | None,
    *,
    high_risk: frozenset[str] | set[str] | None = None,
) -> str:
    """生成收尾自检追问：点名高风险工具，要求先做实际检查再汇报。"""
    high = high_risk_tools_used(tools_used, high_risk=high_risk)
    names = "、".join(high) if high else "高风险操作"
    lines = [
        f"收尾自检：本轮执行了高风险操作（{names}）。",
        "不要只凭记忆回答「已完成」。请先调用只读/检查类工具核实目标是否真的达成：",
    ]
    lines.extend(_check_hints(high))
    return "\n".join(lines)