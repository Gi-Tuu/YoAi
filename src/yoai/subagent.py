"""子代理（subagent）工具：把独立子任务委派给隔离上下文的子智能体（2026-12-12）。

对齐第一梯队的 delegate/subagent 能力：主智能体用 ``spawn_agent`` 把自成一体
的子任务（调研、独立文件处理、批量支线）派出去，子代理在全新记忆里独立完成，
只把结果文本带回来——主上下文不被子任务的中间过程污染。

边界（v1，与实现一一对应）：

- **隔离**：子代理用全新 InMemoryStore，不带主会话历史。背景信息必须写进
  ``task``（或附加的 ``context``），它看不到调用方的对话。
- **深度封顶 1**：子代理工具表里没有 ``spawn_agent``，无法继续往下派，
  防递归失控与成本爆炸。
- **权限继承**：与主智能体共用同一个 PermissionPolicy 与审批通道——只读档下
  子代理同样只能调白名单内工具，写操作直接拒绝；它无权给自己提权。
- **记忆归属**：``remember_fact``/``remember_event`` 不进子代理工具表——子代理
  往长期记忆里写的事实算谁的、谁确认的，说不清；读类记忆工具
  （list_facts/recall_fact 等）保留。``list_tools`` 同样不进：它读的是主注册表，
  会误导子代理以为 ``spawn_agent`` 可用。
- **证据归属**：主证据只记一条 ``spawn_agent`` 收据；子代理内部的工具调用写进
  返回文本的清单，不单独落证据（v1 不做嵌套证据，结果未经主流程验收）。
- **开关/超时**：``YOAI_SUBAGENT=0`` 关闭（注册表根本不出现该工具）；
  ``YOAI_SUBAGENT_TIMEOUT`` 秒（默认 600）。失败以结果文本说明、不抛异常，
  主模型可据此改派或自己处理。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

#: 子代理工具表排除集：递归入口、长期记忆写入、以及读主注册表的自省工具。
SUBAGENT_EXCLUDED_TOOLS = frozenset({
    "spawn_agent", "remember_fact", "remember_event", "list_tools",
})

DEFAULT_TIMEOUT_SECONDS = 600.0


def subagent_enabled() -> bool:
    return os.environ.get("YOAI_SUBAGENT", "1").strip().lower() not in ("0", "off", "false", "no")


def subagent_timeout() -> float:
    try:
        value = float(os.environ.get("YOAI_SUBAGENT_TIMEOUT", "").strip())
        return value if value > 0 else DEFAULT_TIMEOUT_SECONDS
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS


def filter_subagent_specs(specs) -> list[Any]:
    return [s for s in specs if getattr(s, "name", "") not in SUBAGENT_EXCLUDED_TOOLS]


async def run_subagent_task(model, specs, task: str, *, policy=None, channel=None,
                            router=None) -> dict[str, Any]:
    """在隔离上下文里跑完子任务，收集终稿/内部工具调用/错误（无嵌套证据）。"""
    from yai_core import AgentCore, EventType
    from yai_core.discovery import StaticCatalog
    from yai_core.memory.inmemory import InMemoryStore

    kwargs: dict[str, Any] = {
        "memory": InMemoryStore(),
        "discovery": StaticCatalog([]),
        "context_compaction": False,   # 全新短上下文，不需要压缩背包
    }
    if policy is not None:
        kwargs["policy"] = policy
    if channel is not None:
        kwargs["channel"] = channel
    if router is not None:
        kwargs["router"] = router
    inner = AgentCore(model, **kwargs)
    inner.register_tools(filter_subagent_specs(specs))

    result: dict[str, Any] = {"status": "error", "final_text": "",
                              "tool_calls": [], "errors": []}
    async for event in inner.astream(task):
        data = getattr(event, "data", None) or {}
        etype = getattr(event, "type", None)
        if etype == EventType.DONE:
            result["status"] = str(data.get("status", "ok"))
            result["final_text"] = str(data.get("final_text", "") or "")
        elif etype == EventType.TOOL_CALL:
            tool = data.get("tool", "")
            if tool:
                result["tool_calls"].append(str(tool))
        elif etype == EventType.ERROR:
            result["errors"].append(str(data.get("error", ""))[:300])
    return result


def build_spawn_agent_spec(get_agent) -> Any:
    """构造 spawn_agent 工具规格；get_agent 惰性返回宿主 YoAiAgent。"""
    from yai_core import ToolSpec

    async def spawn_agent(task: str, context: str = "") -> str:
        task = str(task or "").strip()
        if not task:
            return "子代理调用缺少 task：请用一句话说清要它独立完成的子任务。"
        agent = get_agent()
        if agent is None:
            return "子代理不可用：宿主智能体未就绪。"
        full_task = f"{str(context).strip()}\n\n{task}" if str(context or "").strip() else task
        timeout = subagent_timeout()
        try:
            result = await asyncio.wait_for(
                run_subagent_task(
                    agent.model,
                    getattr(agent, "_all_tool_specs", []) or [],
                    full_task,
                    policy=getattr(agent, "_policy", None),
                    channel=getattr(agent, "_channel", None),
                    router=getattr(agent, "_router", None),
                ),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            return (f"子代理超时（{timeout:g}s 内未完成），子任务可能未做完；"
                    "请缩短任务、拆小后重试，或改由主智能体直接处理。")
        except Exception as exc:  # noqa: BLE001 - 结果文本说明，不抛给执行器判失败
            return f"子代理执行失败：{type(exc).__name__}: {exc}"
        tools_line = "、".join(result["tool_calls"]) or "无"
        final_text = result["final_text"].strip()
        if result["status"] == "ok":
            return (f"子代理已完成（内部工具调用：{tools_line}）。"
                    "以下结果未经主流程验收，请核对后使用：\n" + final_text)
        return (f"子代理未正常完成（状态 {result['status']}，"
                f"内部工具调用：{tools_line}，错误 {len(result['errors'])} 条）。"
                "已获得的部分结果如下：\n" + final_text)

    return ToolSpec(
        name="spawn_agent",
        description=(
            "把自成一体的子任务派给独立运行的子代理并取回结果。适合：批量调研、"
            "与当前话题无关的支线任务、独立的文件处理。子代理看不到本会话历史，"
            "背景必须写进 task 或 context；它不能再派子代理、不能写长期记忆，"
            "权限与你相同（只读档下同样只能读）。一次派一个子任务；其结果未经"
            "验收，拿到后请核对关键结论再回复用户。"),
        input_schema={
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "要子代理独立完成的子任务，一句话说清目标"},
                "context": {"type": "string", "description": "可选背景：子代理看不到本会话，所需背景都写这里"},
            },
            "required": ["task"],
        },
        handler=spawn_agent,
    )
