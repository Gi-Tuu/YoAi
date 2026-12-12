"""子代理（subagent）工具：把独立子任务委派给隔离上下文的子智能体（2026-12-12）。

对齐第一梯队的 delegate/subagent 能力：主智能体用 ``spawn_agent`` 把自成一体
的子任务（调研、独立文件处理、批量支线）派出去，子代理在全新记忆里独立完成，
只把结果文本带回来——主上下文不被子任务的中间过程污染。

边界（v1，与实现一一对应）：

- **隔离**：子代理用全新 InMemoryStore，不带主会话历史。背景信息必须写进
  ``task``（或附加的 ``context``），它看不到调用方的对话。
- **深度封顶 1**：子代理工具表里没有 ``spawn_agent``/``spawn_agents``，
  无法继续往下派，防递归失控与成本爆炸。并行派发用 ``spawn_agents``
  一次多个子任务（条数与并发上限见常量），仍是深度 1。
- **权限继承**：与主智能体共用同一个 PermissionPolicy 与审批通道——只读档下
  子代理同样只能调白名单内工具，写操作直接拒绝；它无权给自己提权。
- **记忆归属**：``remember_fact``/``remember_event`` 不进子代理工具表——子代理
  往长期记忆里写的事实算谁的、谁确认的，说不清；读类记忆工具
  （list_facts/recall_fact 等）保留。``list_tools`` 同样不进：它读的是主注册表，
  会误导子代理以为 ``spawn_agent`` 可用。
- **证据归属**：主证据记一条 ``spawn_agent`` 收据；子代理的每次运行另以
  ``subagent_completed`` 事件进事件流（前端过程面板可见），collector 采集进
  证据的 ``subagent_runs``（内部任务/工具清单/终稿预览）；仍不单独生成一条
  执行证据，结果未经主流程验收。
- **开关/超时/上限**：``YOAI_SUBAGENT=0`` 关闭（注册表根本不出现该工具）；
  ``YOAI_SUBAGENT_TIMEOUT`` 秒（默认 600）；单轮派发上限
  ``YOAI_SUBAGENT_MAX_PER_TURN``（默认 16，防一轮里无限派发烧钱）。
  失败以结果文本说明、不抛异常，主模型可据此改派或自己处理。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

#: 子代理工具表排除集：递归入口、长期记忆写入、以及读主注册表的自省工具。
SUBAGENT_EXCLUDED_TOOLS = frozenset({
    "spawn_agent", "spawn_agents", "remember_fact", "remember_event", "list_tools",
})

#: 并行派发单次条数上限与默认并发上限（环境变量可调，钳制在 1..条数上限）。
MAX_PARALLEL_TASKS = 8
DEFAULT_CONCURRENCY = 3

#: 单轮（单次 astream）子代理派发次数上限（spawn_agent 与
#: spawn_agents 的每项都计一次），防一轮内无限派发。
DEFAULT_MAX_PER_TURN = 16

DEFAULT_TIMEOUT_SECONDS = 600.0


def subagent_enabled() -> bool:
    return os.environ.get("YOAI_SUBAGENT", "1").strip().lower() not in ("0", "off", "false", "no")


def subagent_max_per_turn() -> int:
    try:
        value = int(os.environ.get("YOAI_SUBAGENT_MAX_PER_TURN", "").strip())
        return max(0, value)
    except ValueError:
        return DEFAULT_MAX_PER_TURN


def _claim_slots(agent, count: int) -> str:
    """占用本轮派发额度；超限返回说明文本（不抛异常），未超限返回空串。"""
    claim = getattr(agent, "claim_subagent_slots", None)
    if callable(claim) and not claim(count):
        return (f"本轮子代理派发已达上限（{subagent_max_per_turn()} 次），"
                "请直接处理剩余工作，或把未完事项留到下一轮再派。")
    return ""


def subagent_timeout() -> float:
    try:
        value = float(os.environ.get("YOAI_SUBAGENT_TIMEOUT", "").strip())
        return value if value > 0 else DEFAULT_TIMEOUT_SECONDS
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS


def subagent_concurrency() -> int:
    try:
        value = int(os.environ.get("YOAI_SUBAGENT_CONCURRENCY", "").strip())
    except ValueError:
        value = DEFAULT_CONCURRENCY
    return max(1, min(value, MAX_PARALLEL_TASKS))


def filter_subagent_specs(specs) -> list[Any]:
    return [s for s in specs if getattr(s, "name", "") not in SUBAGENT_EXCLUDED_TOOLS]


def _record_run(agent, *, task: str, status: str, tool_calls=(), final_text: str = "",
                errors: int = 0) -> None:
    """把内部运行记进证据/事件流（宿主无此能力时跳过，不影响执行）。"""
    recorder = getattr(agent, "record_subagent_run", None)
    if not callable(recorder):
        return
    try:
        recorder({
            "task": str(task)[:200], "status": str(status),
            "tool_calls": [str(t) for t in tool_calls],
            "final_preview": str(final_text).strip()[:500],
            "errors": int(errors),
        })
    except Exception:  # noqa: BLE001 - 记账失败不拖垮子任务结果
        pass


async def run_subagent_task(model, specs, task: str, *, policy=None, channel=None,
                            router=None, context_max_chars=None) -> dict[str, Any]:
    """在隔离上下文里跑完子任务，收集终稿/内部工具调用/错误（无嵌套证据）。"""
    from yai_core import AgentCore, EventType
    from yai_core.discovery import StaticCatalog
    from yai_core.memory.inmemory import InMemoryStore

    kwargs: dict[str, Any] = {
        "memory": InMemoryStore(),
        "discovery": StaticCatalog([]),
        "context_compaction": False,   # 全新短上下文，不需要压缩背包
    }
    # 子任务可能要读大文件/多轮工具往返：继承宿主的上下文预算（新 Core 才有
    # 此参数，旧 Core 跳过、回退其默认）。
    if context_max_chars:
        try:
            import inspect as _inspect
            if "context_max_chars" in _inspect.signature(AgentCore.__init__).parameters:
                kwargs["context_max_chars"] = int(context_max_chars)
        except (TypeError, ValueError):
            pass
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
        refusal = _claim_slots(agent, 1)
        if refusal:
            return refusal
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
                    context_max_chars=getattr(agent, "_context_max_chars", None),
                ),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            _record_run(agent, task=full_task, status="timeout")
            return (f"子代理超时（{timeout:g}s 内未完成），子任务可能未做完；"
                    "请缩短任务、拆小后重试，或改由主智能体直接处理。")
        except Exception as exc:  # noqa: BLE001 - 结果文本说明，不抛给执行器判失败
            _record_run(agent, task=full_task, status="error", final_text=str(exc))
            return f"子代理执行失败：{type(exc).__name__}: {exc}"
        _record_run(agent, task=full_task, status=result["status"],
                    tool_calls=result["tool_calls"], final_text=result["final_text"],
                    errors=len(result["errors"]))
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


async def _delegate(agent, full_task: str, timeout: float) -> dict[str, Any]:
    return await asyncio.wait_for(
        run_subagent_task(
            agent.model,
            getattr(agent, "_all_tool_specs", []) or [],
            full_task,
            policy=getattr(agent, "_policy", None),
            channel=getattr(agent, "_channel", None),
            router=getattr(agent, "_router", None),
            context_max_chars=getattr(agent, "_context_max_chars", None),
        ),
        timeout=timeout,
    )


def _normalize_parallel_tasks(tasks) -> tuple[list[tuple[str, str]] | None, str]:
    if not isinstance(tasks, list) or not tasks:
        return None, "spawn_agents 的 tasks 必须是非空数组：每项是一个子任务。"
    if len(tasks) > MAX_PARALLEL_TASKS:
        return None, f"一次最多派 {MAX_PARALLEL_TASKS} 个子任务（收到 {len(tasks)} 个），请分批。"
    items: list[tuple[str, str]] = []
    for i, item in enumerate(tasks, 1):
        if isinstance(item, str):
            task, context = item.strip(), ""
        elif isinstance(item, dict):
            task = str(item.get("task") or "").strip()
            context = str(item.get("context") or "").strip()
        else:
            return None, f"第 {i} 项类型不对：应为字符串或 {{task, context}} 对象。"
        if not task:
            return None, f"第 {i} 项缺少 task：一句话说清要独立完成的子任务。"
        items.append((task, context))
    return items, ""


def build_spawn_agents_spec(get_agent) -> Any:
    """并行派发规格：一次多个独立子任务，信号量限并发，逐项回结果。"""
    from yai_core import ToolSpec

    async def spawn_agents(tasks: list) -> str:
        items, error = _normalize_parallel_tasks(tasks)
        if error:
            return error
        assert items is not None
        agent = get_agent()
        if agent is None:
            return "子代理不可用：宿主智能体未就绪。"
        refusal = _claim_slots(agent, len(items))
        if refusal:
            return refusal
        timeout = subagent_timeout()
        concurrency = subagent_concurrency()
        semaphore = asyncio.Semaphore(concurrency)

        async def one(index: int, task: str, context: str) -> str:
            full_task = f"{context}\n\n{task}" if context else task
            async with semaphore:
                try:
                    result = await _delegate(agent, full_task, timeout)
                except asyncio.TimeoutError:
                    _record_run(agent, task=full_task, status="timeout")
                    return f"[{index}] ✗ 子代理超时（{timeout:g}s 内未完成），该子任务可能未做完。"
                except Exception as exc:  # noqa: BLE001 - 逐项说明，不拖累其余项
                    _record_run(agent, task=full_task, status="error", final_text=str(exc))
                    return f"[{index}] ✗ 子代理失败：{type(exc).__name__}: {exc}"
            _record_run(agent, task=full_task, status=result["status"],
                        tool_calls=result["tool_calls"], final_text=result["final_text"],
                        errors=len(result["errors"]))
            tools_line = "、".join(result["tool_calls"]) or "无"
            final_text = result["final_text"].strip()
            if result["status"] == "ok":
                return f"[{index}] ✓ 完成（内部工具：{tools_line}）：\n{final_text}"
            return (f"[{index}] ✗ 未正常完成（状态 {result['status']}，"
                    f"内部工具：{tools_line}，错误 {len(result['errors'])} 条）：\n{final_text}")

        parts = await asyncio.gather(*(
            one(i, task, context) for i, (task, context) in enumerate(items, 1)))
        return (f"已并行派发 {len(items)} 个子代理（并发上限 {concurrency}）：\n\n"
                + "\n\n".join(parts)
                + "\n\n以上结果未经主流程验收，请核对编号再汇总使用。")

    return ToolSpec(
        name="spawn_agents",
        description=(
            "并行派发多个互不依赖的子任务给独立子代理（spawn_agent 的批量版）。"
            "tasks 是数组，每项为子任务字符串或 {task, context} 对象（背景写 context）。"
            "一次最多 8 项、并发上限默认 3；无依赖的子任务优先用这个，比逐个派发快。"
            "有先后依赖的不要并行（后一步需要前一步结果时先派一步）。"),
        input_schema={
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "description": "子任务数组：每项为字符串，或含 task/context 的对象",
                    "items": {"type": ["string", "object"]},
                },
            },
            "required": ["tasks"],
        },
        handler=spawn_agents,
    )
