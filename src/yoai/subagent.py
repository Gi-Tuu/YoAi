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
- **工作区隔离（可选）**：派发时带 ``isolated=true`` 且生效根是 git 仓库、
  非只读档时，子代理在基于 HEAD 的临时 git worktree 里执行（文件/测试工具
  根都指向副本），完成后以补丁应用回主工作区；应用失败保留副本并报告路径，
  绝不强行覆盖。基于 HEAD 意味着主工作区未提交改动不在副本内，结果文本会
  如实说明。``YOAI_SUBAGENT_WORKTREE=0`` 可整体关闭。
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

#: 子代理工具表排除集：递归入口、长期记忆写入、以及读主注册表的自省工具。
SUBAGENT_EXCLUDED_TOOLS = frozenset({
    "spawn_agent", "spawn_agents", "remember_fact", "remember_event",
    "kb_remember", "kb_update", "kb_link", "kb_delete", "list_tools",
    # 工具发现/按需装载绑定主会话注册表：子代理用自己的注册表，避免互相污染
    "find_tools", "load_tools",
    # 任务工作台是主会话的计划状态：子代理不能改写/读取后误当自己的进度
    "set_task_plan", "update_task_step", "get_task_plan",
    # 电脑操作执行类不进子代理：动用户桌面的动作只在主对话链、经用户审批后执行
    "mouse_action", "key_action", "window_action", "computer_batch", "computer_task",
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


def subagent_retry_enabled() -> bool:
    """子代理「零副作用失败」（一次工具都没调过，多为瞬时网络/模型错误）自动重试一次；默认开。"""
    return os.environ.get("YOAI_SUBAGENT_RETRY", "1").strip().lower() not in ("0", "off", "false", "no")


def partial_progress_note(progress: dict[str, Any] | None) -> str:
    """超时/取消时把已经发生的事告诉主智能体：调过哪些工具、出了多少文本，避免重复副作用。"""
    if not isinstance(progress, dict):
        return ""
    tools = [str(t) for t in (progress.get("tool_calls") or [])]
    text = str(progress.get("final_text") or "").strip()
    lines: list[str] = []
    if tools:
        shown = "、".join(tools[-12:])
        more = f"（共 {len(tools)} 次）" if len(tools) > 12 else ""
        lines.append(f"超时/中断前已调用工具：{shown}{more}；已执行过的写操作可能已生效，重试前请先核对。")
    if text:
        lines.append("中断前已输出的部分结果：\n" + text[:1500])
    return ("\n" + "\n".join(lines)) if lines else ""


def filter_subagent_specs(specs) -> list[Any]:
    return [s for s in specs if getattr(s, "name", "") not in SUBAGENT_EXCLUDED_TOOLS]


def _record_run(agent, *, task: str, status: str, tool_calls=(), final_text: str = "",
                errors: int = 0, extra: dict | None = None) -> None:
    """把内部运行记进证据/事件流（宿主无此能力时跳过，不影响执行）。"""
    recorder = getattr(agent, "record_subagent_run", None)
    if not callable(recorder):
        return
    data: dict[str, Any] = {
        "task": str(task)[:200], "status": str(status),
        "tool_calls": [str(t) for t in tool_calls],
        "final_preview": str(final_text).strip()[:500],
        "errors": int(errors),
    }
    if extra:
        data.update(extra)
    try:
        recorder(data)
    except Exception:  # noqa: BLE001 - 记账失败不拖垮子任务结果
        pass


def worktree_enabled() -> bool:
    return os.environ.get("YOAI_SUBAGENT_WORKTREE", "1").strip().lower() not in ("0", "off", "false", "no")


def _git_bytes(root: Path, args: list[str], *, input_bytes: bytes | None = None,
               timeout: float = 60.0) -> tuple[int | None, bytes, str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args], input=input_bytes,
            capture_output=True, timeout=timeout)
        return proc.returncode, proc.stdout or b"", (proc.stderr or b"").decode("utf-8", "replace")
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None, b"", "git 不可用或超时"


def _git_text(root: Path, args: list[str], timeout: float = 60.0) -> tuple[int | None, str, str]:
    code, out, err = _git_bytes(root, args, timeout=timeout)
    return code, out.decode("utf-8", "replace"), err


def _changed_files(wt: Path) -> list[str]:
    code, out, _err = _git_text(wt, ["status", "--porcelain=v1", "-uall"])
    if code != 0:
        return []
    files: list[str] = []
    for line in out.splitlines():
        path = line[3:].strip() if len(line) > 3 else line.strip()
        if " -> " in path:
            path = path.split(" -> ", 1)[1].strip()
        files.append(path.strip('"'))
    return files


def _remove_worktree(root: Path, wt: Path, tmpdir: Path) -> None:
    _git_text(root, ["worktree", "remove", "--force", str(wt)])
    shutil.rmtree(tmpdir, ignore_errors=True)


def _apply_worktree_patch(root: Path, wt: Path, changed: list[str]) -> tuple[list[str], str]:
    """把副本改动以补丁应用回主工作区；先 --check，冲突就整体放弃（不部分应用）。"""
    _git_text(wt, ["add", "-A"])
    code, patch, err = _git_bytes(wt, ["diff", "--cached", "HEAD", "--binary"])
    if code is None:
        return [], err
    if not patch.strip():
        return [], "副本没有实际 diff（改动可能为空文件等无内容变更）"
    code, _out, err = _git_bytes(root, ["apply", "--check", "-"], input_bytes=patch)
    if code != 0:
        return [], f"应用前检查未通过：{err.strip()[:300]}"
    code, _out, err = _git_bytes(root, ["apply", "-"], input_bytes=patch)
    if code != 0:
        return [], f"补丁应用失败：{err.strip()[:300]}"
    return list(changed), ""


async def _run_isolated_flow(agent, full_task: str, timeout: float,
                             progress: dict[str, Any] | None = None):
    """隔离执行：建 worktree → 按根重建工具跑子任务 → 补丁合并回主工作区。

    返回 (result, extra, suffix)。隔离不可用时回退普通执行，extra 如实标注。"""
    async def fallback(note: str):
        result = await asyncio.wait_for(run_subagent_task(
            _role_model(agent, "subagent"), getattr(agent, "_all_tool_specs", []) or [], full_task,
            policy=getattr(agent, "_policy", None),
            channel=getattr(agent, "_channel", None),
            router=getattr(agent, "_router", None),
            context_max_chars=getattr(agent, "_context_max_chars", None),
            context_max_tokens=getattr(agent, "_context_max_tokens", None),
            full_schema_budget=getattr(agent, "_full_schema_budget", None),
            progress=progress), timeout)
        return result, {"isolated": False, "isolation_note": note}, \
            f"\n\n[隔离不可用：{note}已在主工作区直接执行，请注意核对改动归属。]"

    if not worktree_enabled():
        return await fallback("YOAI_SUBAGENT_WORKTREE=0 已关闭隔离；")
    policy = getattr(agent, "_policy", None)
    if getattr(policy, "mode", "") == "deny_all":
        return await fallback("只读权限档下不创建工作副本；")
    root = getattr(agent, "_code_root", None) or getattr(agent, "_project_root_path", None)
    if root is None:
        return await fallback("宿主无生效根；")
    root = Path(root)
    code, _out, _err = _git_text(root, ["rev-parse", "--git-dir"])
    if code != 0:
        return await fallback("生效根不是 git 仓库（隔离需要 git worktree）；")
    builder = getattr(agent, "subagent_specs_for_root", None)
    if not callable(builder):
        return await fallback("宿主不支持按根重建工具；")
    tmpdir = Path(tempfile.mkdtemp(prefix="yoai-wt-"))
    wt = tmpdir / "wt"
    code, _out, err = _git_text(root, ["worktree", "add", "--detach", str(wt), "HEAD"])
    if code != 0:
        shutil.rmtree(tmpdir, ignore_errors=True)
        return await fallback(f"创建工作副本失败（{err.strip()[:200]}）；")
    extra: dict[str, Any] = {"isolated": True, "merged_files": []}
    suffix = ""
    try:
        host_specs = filter_subagent_specs(getattr(agent, "_all_tool_specs", []) or [])
        rebuilt = {getattr(s, "name", ""): s for s in builder(wt)}
        specs = [rebuilt.get(getattr(s, "name", ""), s) for s in host_specs]
        present = {getattr(s, "name", "") for s in specs}
        specs += [s for name, s in rebuilt.items() if name and name not in present]
        note_task = full_task + (
            "\n\n[隔离工作副本] 你当前在一个基于主仓库 HEAD 的临时 git 工作副本中"
            "工作，主工作区未提交的改动不在这里。文件/测试工具都作用于该副本，"
            "路径仍写相对路径。完成时在结果中列出改过的文件；宿主会把改动以"
            "补丁方式应用回主工作区（冲突时保留副本并报告路径，不强行覆盖）。")
        result = await run_subagent_task(
            _role_model(agent, "subagent"), specs, note_task,
            policy=getattr(agent, "_policy", None),
            channel=getattr(agent, "_channel", None),
            router=getattr(agent, "_router", None),
            context_max_chars=getattr(agent, "_context_max_chars", None),
            context_max_tokens=getattr(agent, "_context_max_tokens", None),
            full_schema_budget=getattr(agent, "_full_schema_budget", None),
            progress=progress)
    except BaseException:
        _remove_worktree(root, wt, tmpdir)
        raise
    changed = _changed_files(wt)
    if changed:
        lock = getattr(agent, "_worktree_apply_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            try:
                agent._worktree_apply_lock = lock
            except Exception:  # noqa: BLE001 - 宿主对象拒绝设属性时退化为本次锁
                pass
        async with lock:
            merged, merge_note = _apply_worktree_patch(root, wt, changed)
        extra["merged_files"] = merged
        if merged:
            suffix += ("\n\n[隔离] 已把副本改动以补丁应用回主工作区："
                       + "、".join(changed))
        else:
            extra["worktree"] = str(wt)
            suffix += (f"\n\n[隔离] 改动未能应用回主工作区（{merge_note}），"
                       f"副本保留在 {wt}；改过的文件：" + "、".join(changed)
                       + "。请把该子任务视为未合并，人工处理副本。")
    else:
        suffix += "\n\n[隔离] 副本里没有文件改动，未应用任何补丁。"
    if not extra.get("worktree"):
        _remove_worktree(root, wt, tmpdir)
    return result, extra, suffix


def _role_model(agent: Any, role: str) -> Any:
    """取该角色绑定的模型（多模型编排）；普通单模型路径退回 agent.model。"""
    fn = getattr(agent, "model_for_role", None)
    if callable(fn):
        try:
            bound = fn(role)
            if bound is not None:
                return bound
        except Exception:  # noqa: BLE001
            pass
    return agent.model


async def run_subagent_task(model, specs, task: str, *, policy=None, channel=None,
                            router=None, context_max_chars=None,
                            full_schema_budget=None, context_max_tokens=None,
                            progress: dict[str, Any] | None = None) -> dict[str, Any]:
    """在隔离上下文里跑完子任务，收集终稿/内部工具调用/错误（无嵌套证据）。

    progress: 可选的可变字典；事件到达时同步写入已调用的工具/已产出的文本/错误，
    超时或取消后调用方仍能读到"中断前做到哪了"。"""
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
    if context_max_tokens:
        try:
            import inspect as _inspect_t
            if "context_max_tokens" in _inspect_t.signature(AgentCore.__init__).parameters:
                kwargs["context_max_tokens"] = int(context_max_tokens)
        except (TypeError, ValueError):
            pass
    # 工具数超过 Core 默认聚焦预算（24）时，模型每轮要先做一次「只输出工具名」
    # 的聚焦调用——推理模型常把这步误当主任务（宿主侧 2026-11-25 实测）。
    # 子代理工具表与宿主同量级，必须继承宿主预算（默认 64）整表注入。
    if full_schema_budget:
        try:
            import inspect as _inspect2
            if "full_schema_budget" in _inspect2.signature(AgentCore.__init__).parameters:
                kwargs["full_schema_budget"] = int(full_schema_budget)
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
    if progress is not None:
        progress["status"] = "running"
        progress["tool_calls"] = []
        progress["errors"] = []
        progress["final_text"] = ""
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
        if progress is not None:
            # 复制快照，避免超时后调用方看到的是同一对象被后续清空
            progress["tool_calls"] = list(result["tool_calls"])
            progress["errors"] = list(result["errors"])
            progress["final_text"] = str(result["final_text"])
            progress["status"] = "running" if etype != EventType.DONE else result["status"]
    return result


def build_spawn_agent_spec(get_agent) -> Any:
    """构造 spawn_agent 工具规格；get_agent 惰性返回宿主 YoAiAgent。"""
    from yai_core import ToolSpec

    async def spawn_agent(task: str, context: str = "", isolated: bool = False) -> str:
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
        progress: dict[str, Any] = {}
        try:
            result, extra, suffix = await _delegate_with_retry(
                agent, full_task, timeout, isolated=bool(isolated), progress=progress)
        except asyncio.TimeoutError:
            _record_run(agent, task=full_task, status="timeout",
                        tool_calls=progress.get("tool_calls") or [],
                        final_text=str(progress.get("final_text") or ""))
            return (f"子代理超时（{timeout:g}s 内未完成），子任务可能未做完；"
                    "请缩短任务、拆小后重试，或改由主智能体直接处理。"
                    + partial_progress_note(progress))
        except asyncio.CancelledError:
            _record_run(agent, task=full_task, status="cancelled",
                        tool_calls=progress.get("tool_calls") or [],
                        final_text=str(progress.get("final_text") or ""))
            raise
        except Exception as exc:  # noqa: BLE001 - 结果文本说明，不抛给执行器判失败
            _record_run(agent, task=full_task, status="error", final_text=str(exc))
            return f"子代理执行失败：{type(exc).__name__}: {exc}"
        _record_run(agent, task=full_task, status=result["status"],
                    tool_calls=result["tool_calls"], final_text=result["final_text"],
                    errors=len(result["errors"]), extra=extra or None)
        tools_line = "、".join(result["tool_calls"]) or "无"
        final_text = result["final_text"].strip()
        if result["status"] == "ok":
            return (f"子代理已完成（内部工具调用：{tools_line}）。"
                    "以下结果未经主流程验收，请核对后使用：\n" + final_text + suffix)
        return (f"子代理未正常完成（状态 {result['status']}，"
                f"内部工具调用：{tools_line}，错误 {len(result['errors'])} 条）。"
                "已获得的部分结果如下：\n" + final_text + suffix)

    return ToolSpec(
        name="spawn_agent",
        description=(
            "把自成一体的子任务派给独立运行的子代理并取回结果。适合：批量调研、"
            "与当前话题无关的支线任务、独立的文件处理。子代理看不到本会话历史，"
            "背景必须写进 task 或 context；它不能再派子代理、不能写长期记忆，"
            "权限与你相同（只读档下同样只能读）。一次派一个子任务；其结果未经"
            "验收，拿到后请核对关键结论再回复用户。"
            "会写文件的任务可带 isolated=true：子代理在临时 git 工作副本里改，"
            "完成后补丁自动应用回主工作区（需 git 仓库、非只读档；多子任务"
            "同时写文件时务必用它，防互相踩文件）。"),
        input_schema={
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "要子代理独立完成的子任务，一句话说清目标"},
                "context": {"type": "string", "description": "可选背景：子代理看不到本会话，所需背景都写这里"},
                "isolated": {"type": "boolean", "description": "可选：true 时在临时 git 工作副本中隔离执行，改动以补丁合并回主工作区（并行写文件任务用）"},
            },
            "required": ["task"],
        },
        handler=spawn_agent,
    )


async def _delegate(agent, full_task: str, timeout: float,
                    isolated: bool = False,
                    progress: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, Any], str]:
    """统一派发入口：返回 (result, extra, suffix)。isolated 时走 worktree 流程。"""
    if isolated:
        return await asyncio.wait_for(
            _run_isolated_flow(agent, full_task, timeout, progress), timeout)
    result = await asyncio.wait_for(
        run_subagent_task(
            _role_model(agent, "subagent"),
            getattr(agent, "_all_tool_specs", []) or [],
            full_task,
            policy=getattr(agent, "_policy", None),
            channel=getattr(agent, "_channel", None),
            router=getattr(agent, "_router", None),
            context_max_chars=getattr(agent, "_context_max_chars", None),
            context_max_tokens=getattr(agent, "_context_max_tokens", None),
            full_schema_budget=getattr(agent, "_full_schema_budget", None),
            progress=progress,
        ),
        timeout=timeout,
    )
    return result, {}, ""


async def _delegate_with_retry(agent, full_task: str, timeout: float, *,
                               isolated: bool = False,
                               progress: dict[str, Any] | None = None
                               ) -> tuple[dict[str, Any], dict[str, Any], str]:
    """带「零副作用失败重试一次」的派发入口。

    只有子代理一次工具都没调用就失败（多为瞬时网络/模型错误，无副作用）才重试一次；
    超时、取消、已产生工具调用后的失败都不重试——避免重复副作用和烧 token。"""
    attempts = 2 if subagent_retry_enabled() else 1
    for attempt in range(1, attempts + 1):
        if progress is not None:
            progress.clear()
            progress["tool_calls"] = []
            progress["errors"] = []
            progress["final_text"] = ""
        try:
            result, extra, suffix = await _delegate(
                agent, full_task, timeout, isolated=isolated, progress=progress)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            raise
        except Exception:  # noqa: BLE001 - 瞬时异常（网络等）允许再试一次
            if attempt < attempts:
                if progress is not None:
                    progress["retry"] = attempt
                continue
            raise
        failed = result.get("status") != "ok"
        if (failed and not result.get("tool_calls") and result.get("errors")
                and attempt < attempts):
            if progress is not None:
                progress["retried"] = True
            continue
        if progress is not None:
            progress["attempts"] = attempt
        return result, extra, suffix
    raise RuntimeError("子代理重试次数耗尽")  # pragma: no cover - 循环内必定返回或抛出


def _normalize_parallel_tasks(tasks) -> tuple[list[tuple[str, str, bool]] | None, str]:
    if not isinstance(tasks, list) or not tasks:
        return None, "spawn_agents 的 tasks 必须是非空数组：每项是一个子任务。"
    if len(tasks) > MAX_PARALLEL_TASKS:
        return None, f"一次最多派 {MAX_PARALLEL_TASKS} 个子任务（收到 {len(tasks)} 个），请分批。"
    items: list[tuple[str, str, bool]] = []
    for i, item in enumerate(tasks, 1):
        isolated = False
        if isinstance(item, str):
            task, context = item.strip(), ""
        elif isinstance(item, dict):
            task = str(item.get("task") or "").strip()
            context = str(item.get("context") or "").strip()
            isolated = item.get("isolated") is True
        else:
            return None, f"第 {i} 项类型不对：应为字符串或 {{task, context, isolated}} 对象。"
        if not task:
            return None, f"第 {i} 项缺少 task：一句话说清要独立完成的子任务。"
        items.append((task, context, isolated))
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

        async def one(index: int, task: str, context: str, isolated: bool) -> str:
            full_task = f"{context}\n\n{task}" if context else task
            progress: dict[str, Any] = {}
            async with semaphore:
                try:
                    result, extra, suffix = await _delegate_with_retry(
                        agent, full_task, timeout, isolated=isolated, progress=progress)
                except asyncio.TimeoutError:
                    _record_run(agent, task=full_task, status="timeout",
                                tool_calls=progress.get("tool_calls") or [],
                                final_text=str(progress.get("final_text") or ""))
                    return (f"[{index}] ✗ 子代理超时（{timeout:g}s 内未完成），该子任务可能未做完。"
                            + partial_progress_note(progress).replace("\n", "\n    "))
                except asyncio.CancelledError:
                    _record_run(agent, task=full_task, status="cancelled",
                                tool_calls=progress.get("tool_calls") or [],
                                final_text=str(progress.get("final_text") or ""))
                    raise
                except Exception as exc:  # noqa: BLE001 - 逐项说明，不拖累其余项
                    _record_run(agent, task=full_task, status="error", final_text=str(exc))
                    return f"[{index}] ✗ 子代理失败：{type(exc).__name__}: {exc}"
            _record_run(agent, task=full_task, status=result["status"],
                        tool_calls=result["tool_calls"], final_text=result["final_text"],
                        errors=len(result["errors"]), extra=extra or None)
            tools_line = "、".join(result["tool_calls"]) or "无"
            final_text = result["final_text"].strip()
            if result["status"] == "ok":
                return f"[{index}] ✓ 完成（内部工具：{tools_line}）：\n{final_text}{suffix}"
            return (f"[{index}] ✗ 未正常完成（状态 {result['status']}，"
                    f"内部工具：{tools_line}，错误 {len(result['errors'])} 条）：\n{final_text}{suffix}")

        parts = await asyncio.gather(*(
            one(i, task, context, isolated)
            for i, (task, context, isolated) in enumerate(items, 1)))
        return (f"已并行派发 {len(items)} 个子代理（并发上限 {concurrency}）：\n\n"
                + "\n\n".join(parts)
                + "\n\n以上结果未经主流程验收，请核对编号再汇总使用。")

    return ToolSpec(
        name="spawn_agents",
        description=(
            "并行派发多个互不依赖的子任务给独立子代理（spawn_agent 的批量版）。"
            "tasks 是数组，每项为子任务字符串或 {task, context, isolated} 对象"
            "（背景写 context；会写文件的任务设 isolated=true 在临时 git 工作"
            "副本里隔离执行、完成后补丁合并回主工作区，防并行踩文件）。"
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
