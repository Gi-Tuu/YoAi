"""会话工作模式：normal / plan / goal。

- normal：普通模式，按当前权限档位执行。
- plan：只读规划模式。runtime 会把策略临时压到只读，并在用户输入前加模式指令，
  要求模型先只读调研、输出可执行计划，不改文件、不跑有副作用的操作。
- goal：目标驱动执行模式。runtime 临时提高迭代上限（至少 24），并在输入前加
  目标/验收驱动提示，结合已有的长期目标（GoalManager）持续推进直到验收完成。
"""

from __future__ import annotations

from typing import Any, Iterable

AGENT_MODES: tuple[str, ...] = ("normal", "plan", "goal")

MODE_INFO: dict[str, dict[str, str]] = {
    "normal": {"id": "normal", "label": "普通", "desc": "按当前权限档位直接执行任务"},
    "plan": {"id": "plan", "label": "Plan", "desc": "只读调研并产出可执行计划，不改文件、不执行副作用操作"},
    "goal": {"id": "goal", "label": "Goal", "desc": "目标驱动持续执行：拆解步骤、调工具推进并验收，迭代上限提高到 24"},
}


def normalize_mode(mode: Any) -> str:
    value = str(mode or "").strip().lower()
    return value if value in AGENT_MODES else "normal"


def mode_catalog() -> list[dict[str, str]]:
    return [dict(MODE_INFO[m]) for m in AGENT_MODES]


def build_mode_input(user_input: str, mode: str, *, active_goals: Iterable[dict[str, Any]] = ()) -> str:
    """给模型的实际输入前置模式说明；普通模式原样返回。"""
    mode = normalize_mode(mode)
    text = str(user_input or "")
    if mode == "plan":
        return (
            "【当前处于 Plan 模式（只读规划）】\n"
            "本轮只能做只读调研：可以使用读取文件、搜索、列目录、查看信息等只读工具，"
            "禁止写入/修改/删除文件、执行有副作用的命令或改动系统状态（写操作会被只读策略直接拒绝）。\n"
            "请先收集足够信息，再给出可直接执行的分步计划：目标与验收标准、具体步骤、涉及的文件/命令、"
            "风险与回滚方式。不要假装已经执行；最后提醒用户切回普通模式或 Goal 模式后再开始实施。\n\n"
            "用户请求：\n" + text
        )
    if mode == "goal":
        goals = [g for g in active_goals if isinstance(g, dict)]
        goal_block = ""
        if goals:
            lines = ["当前进行中的长期目标（请同步推进，可用 update_goal_steps / complete_goal 维护）："]
            for g in goals[:5]:
                title = str(g.get("title", "") or "").strip()
                steps = g.get("steps") or []
                lines.append(f"- {title}")
                if isinstance(steps, list) and steps:
                    for step in steps[:8]:
                        if isinstance(step, dict):
                            mark = "x" if step.get("done") else " "
                            lines.append(f"  [{mark}] {step.get('text', '')}")
                else:
                    lines.append(f"  {str(steps)[:200]}")
            goal_block = "\n".join(lines) + "\n\n"
        return (
            "【当前处于 Goal 模式（目标驱动执行）】\n"
            "请把用户请求当作需要持续推进到达成的目标：先明确可验收的完成标准（必要时创建/更新长期目标），"
            "拆解步骤后直接调用工具逐步执行，每完成一步就更新进度并检查结果。\n"
            "不要只给出计划就停下：只要还有可执行的下一步，就继续执行、验证、修正，直到目标达成或确实被权限/信息阻塞；"
            "遇到失败要换方案重试并如实报告。最后按验收标准逐条确认完成情况。\n\n"
            + goal_block + "用户请求：\n" + text
        )
    return text