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
    "shell_run", "computer_action", "computer_batch", "computer_task",
    "blender_run", "blender_render", "model_compose_blender", "model_compose_web3d",
    "file_create", "file_patch", "proj_write", "proj_patch",
    "forget_fact", "forget_event",
})

SELF_CHECK_CAVEAT = "（自检未执行额外验证工具，以上结论未经过独立核查。）"

# 纯查看类命令首词白名单（cmd / PowerShell / Unix 常见只读命令）。策略：宁漏勿滥——
# 只豁免一眼能确定不改文件/系统状态的形式，拿不准的一律保留收尾自检。
_READONLY_SHELL_CMDS = frozenset({
    "ls", "dir", "pwd", "cat", "type", "echo", "printf", "wc", "head", "tail",
    "findstr", "where", "which", "whoami", "hostname", "uname", "stat", "file",
    "tree", "ps", "get-childitem", "gci", "get-content", "gc", "get-location",
    "gl", "get-item", "gi", "get-itemproperty", "get-process", "get-service",
    "get-command", "get-module", "get-variable", "select-object", "select",
    "format-list", "fl", "format-table", "ft", "select-string", "sls",
    "measure-object", "measure", "sort-object", "sort", "where-object",
    "test-path", "resolve-path", "split-path", "join-path", "out-string",
})

def _unwrap_readonly_call(cleaned: str) -> str | None:
    """识别 ``cmd /c ...`` 与简单 ``powershell ... -Command "..."`` 只读包装的内层文本。

    只允许最简外层参数（防止用 ``-ExecutionPolicy``/编码参数藏命令），内层不得含
    ``$``（变量/子表达式）、脚本块 ``{ }`` 或重定向。无法安全确认时返回 ``None``。
    """
    import shlex as _shlex
    try:
        toks = _shlex.split(cleaned, posix=False)
    except ValueError:
        return None
    if not toks:
        return None
    exe = toks[0].lower().strip("\"'")
    if exe in ("cmd", "cmd.exe"):
        if len(toks) < 3 or toks[1].lower() not in ("/c", "/k"):
            return None
        rest = cleaned[cleaned.lower().index(toks[1].lower()) + len(toks[1]):].strip()
        if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in "\"'":
            rest = rest[1:-1]
        return rest
    if exe in ("powershell", "powershell.exe", "pwsh", "pwsh.exe"):
        i = 1
        while i < len(toks) and toks[i].lower() in ("-noprofile", "-noninteractive"):
            i += 1
        if i >= len(toks) or toks[i].lower() not in ("-command", "-c"):
            return None
        rest = cleaned
        # 从原始字符串里按大小写不敏感定位 -Command / -c 后的内容
        import re as _re
        m = _re.search(r"(?i)(?:^|\s)-(?:command|c)\s+", rest)
        if not m:
            return None
        rest = rest[m.end():].strip()
        if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] == '"':
            rest = rest[1:-1]
        elif '"' in rest or "'" in rest:
            return None
        return rest
    return None


def is_readonly_shell_command(command: str, _depth: int = 0) -> bool:
    """保守判断一条 shell 命令是否纯只读（无文件写入、无删除、无任意代码执行）。

    规则：拒绝重定向（仅允许 ``2>&1`` 流合并）、后台/调用运算符 ``&``、脚本块
    ``{ }`` 与 .NET 方法调用；按 ``;`` 或管道 ``|`` 切分后要求每段首词都在纯只读
    白名单内（``git`` 仅放行 status/diff/log/show）。对简单的 ``cmd /c`` 与
    ``powershell -Command`` 只读包装可解包识别（深度限 2 层）。
    """
    text = str(command or "").strip()
    if not text or len(text) > 600 or _depth > 2:
        return False
    cleaned = text.replace("2>&1", " ").replace("*>&1", " ")
    if any(tok in cleaned for tok in (">", "<", "`", "\n", "\r", "::", "{", "}", "&")):
        return False
    lowered = cleaned.lower()
    if "[system." in lowered or "xargs" in lowered or "eval " in lowered:
        return False

    unwrapped = _unwrap_readonly_call(cleaned)
    if unwrapped is not None:
        if any(bad in unwrapped for bad in ("$", "{", "}", "%", "`")):
            return False
        return is_readonly_shell_command(unwrapped, _depth + 1)

    import re as _re
    parts = [seg.strip() for seg in _re.split(r"[|;]", lowered)]
    if not parts:
        return False
    for i, seg in enumerate(parts):
        if not seg:
            return False
        first = seg.split()[0]
        if first == "git":
            rest = seg[3:].strip().split()
            if not rest or rest[0] not in ("status", "diff", "log", "show"):
                return False
            continue
        if i > 0 and seg == "out-null":
            continue
        if first not in _READONLY_SHELL_CMDS:
            return False
    return True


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
    shell_commands: Sequence[str] | None = None,
) -> bool:
    """高风险操作后是否需要触发一轮收尾自检。

    ``shell_commands`` 为 runtime 记录的本轮全部 ``shell_run`` 命令原文：当本轮
    唯一的高风险工具是 ``shell_run``，且每次命令记录齐全、经保守白名单确认纯
    只读（如 ``ls -laR``、``Get-ChildItem``）时，不触发收尾自检。传入 ``None``
    或缺记录时维持原有行为，保证安全默认不放松。
    """
    if str(mode or "").lower() == "plan":
        return False
    if not str(final_text or "").strip():
        return False
    if isinstance(verification, Mapping):
        # verified_failure 交给 repair 返工；避免同一轮既返工又自检浪费两次调用。
        if str(verification.get("status") or "") == "verified_failure":
            return False
    high = high_risk_tools_used(tools_used, high_risk=high_risk)
    if high == ["shell_run"] and shell_commands is not None:
        shell_count = list(tools_used or []).count("shell_run")
        if shell_count > 0 and len(shell_commands) == shell_count and all(
            is_readonly_shell_command(c) for c in shell_commands
        ):
            return False
    return bool(high)


def _check_hints(high: list[str]) -> list[str]:
    hints: list[str] = []
    if any(t in {"file_create", "file_patch", "proj_write", "proj_patch"} for t in high):
        hints.append("- 重新读取被改写的文件（file_read / proj_inspect(action='read')），必要时看 git_inspect(action='diff')，确认内容真的落盘且符合要求。")
    if any(t == "shell_run" for t in high):
        hints.append("- 核对命令的真实退出码与输出（列目录/读文件请直接用免审批的 file_list / file_read 查看），不要盲目重跑命令或测试。")
    if any(t in {"computer_action", "computer_batch", "computer_task"} for t in high):
        hints.append("- 用 computer_inspect(action='capture' / 'tree' / 'windows') 查看当前桌面，确认动作产生的界面状态符合预期。")
    if any(t in {"blender_run", "blender_render"} for t in high):
        hints.append("- 若主回答宣称『渲染图/预览图已生成』，必须确认对应 PNG 文件真实存在（用 shell_run(Test-Path) 或 file_list 查目录），严禁只查 .blend 存在就声称渲染图已生成。确有需要再用 blender_render 重渲。")
    if any(t in {"model_compose_blender", "model_compose_web3d"} for t in high):
        hints.append("- model_compose_blender / model_compose_web3d 返回 ok=true 且 render_path/sheet/screenshot 非空即代表模型与图已真实落盘；若其 vision_ok=true 且 analysis 非空，说明已在工具内完成视觉模型看图检查。只需核对文件路径真实存在即可，不要重复建模渲染；回复正文保持干净，绝不粘贴代码脚本或工具标签。")
    if any(t in {"forget_fact", "forget_event"} for t in high):
        hints.append("- 用 memory_query(mode='facts' / 'recent') 确认要删的内容确实不在了。")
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
    lines.append(
        "规模约束：若现有结果已足够说明状态可直接简要汇报；确需核实时最多只调 1 个只读工具"
        "（优先 file_read / file_list / git_inspect），拿到该工具结果后立即简短汇报（不超过 150 字），"
        "不要再调第 2 个工具、不要全量重跑上一轮检查。"
    )
    return "\n".join(lines)