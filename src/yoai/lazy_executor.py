"""工具执行入口增强（YoAi 侧包装，不改 Core 源码）：

1. 透明按需装载（lazy tool load）：模型若直接点名调用了「真实存在但本轮未预载」的工具，
   在执行前自动把该 spec 注册进当前 registry 并继续走 Core 原执行流程。
   - 审批、权限策略、gate、input_schema 参数校验、审计收据全部照常执行，绝不绕过；
   - 高危/破坏类工具（如 kb_delete、GUI 动作）仍需先 find_tools/load_tools 查看 schema；
   - 显式 tool_filter / Skill 白名单 / 无人值守严格白名单不被穿透。
   这样漏预载的代价从「find_tools → load_tools → 重调目标」2~3 轮降为直接调用 0 额外轮次。

2. 错误高密度摘要：对失败返回（ok=False）或超长代码 traceback 先本地诊断压缩成短摘要，
   原文存 tool_output_store 句柄供 read_tool_output 按需读取。UI/审计事件流保留原始详情。
"""
from __future__ import annotations

import os
from typing import Any

# 参数结构敏感或副作用大、要求模型先看完整 schema 的工具，不享受盲点名直达
_LAZY_EXPLICIT_ONLY: frozenset[str] = frozenset({
    "kb_delete", "computer_action", "computer_task", "forget_fact",
})


def _env_on(name: str, default: str = "1") -> bool:
    return os.environ.get(name, default).strip().lower() not in ("0", "off", "false", "no", "关")


def lazy_tool_load_enabled() -> bool:
    """透明按需装载默认开启；``YOAI_LAZY_TOOL_LOAD=0`` 可关闭。"""
    return _env_on("YOAI_LAZY_TOOL_LOAD", "1")


def error_digest_enabled() -> bool:
    """错误摘要压缩默认开启；``YOAI_ERROR_DIGEST=0`` 可关闭。"""
    return _env_on("YOAI_ERROR_DIGEST", "1")


def _can_lazy_load(agent: Any, name: str) -> bool:
    if not lazy_tool_load_enabled():
        return False
    if not name or name in _LAZY_EXPLICIT_ONLY:
        return False
    try:
        from yoai.tool_router import NEVER_PRELOAD, _hard_policy_allowed
        if name in NEVER_PRELOAD:
            return False
        allowed = _hard_policy_allowed(agent)
        if allowed is not None and name not in allowed:
            return False
    except Exception:  # noqa: BLE001
        pass
    # 显式 tool_filter / Skill 白名单场景不偷塞白名单外工具
    if getattr(agent, "tool_filter", None) is not None:
        return False
    skill_wl = getattr(agent, "_skill_whitelist", None)
    if skill_wl is not None and name not in skill_wl:
        return False
    specs = list(getattr(agent, "_all_tool_specs", None) or [])
    return any(str(getattr(s, "name", "")) == name for s in specs)


def _lazy_register(agent: Any, name: str) -> bool:
    reg = getattr(getattr(agent, "core", None), "registry", None)
    if reg is None:
        return False
    for s in list(getattr(agent, "_all_tool_specs", None) or []):
        if str(getattr(s, "name", "")) == name:
            try:
                reg.register(s)
            except ValueError:
                # 已存在则忽略
                pass
            except Exception:  # noqa: BLE001
                return False
            dyn = getattr(agent, "_dynamic_tools", None)
            if dyn is None:
                dyn = set()
                try:
                    setattr(agent, "_dynamic_tools", dyn)
                except Exception:  # noqa: BLE001
                    pass
            if isinstance(dyn, set):
                dyn.add(name)
            return True
    return False


def _param_signature_hint(agent: Any, name: str, error_text: str) -> str:
    """参数校验失败时，直接把该工具的合法参数名与必填项压缩附上（≤110 字），减少猜参数轮次。"""
    low = error_text or ""
    if not any(k in low for k in ("参数", "argument", "required", "validation", "input_schema", "Unexpected", "unexpected")):
        return ""
    for s in list(getattr(agent, "_all_tool_specs", None) or []):
        if str(getattr(s, "name", "")) != name:
            continue
        schema = getattr(s, "input_schema", None) or {}
        props = schema.get("properties") if isinstance(schema, dict) else {}
        if not isinstance(props, dict) or not props:
            return ""
        required = set(schema.get("required") or [])
        parts = []
        for pname, pinfo in list(props.items())[:8]:
            ptype = str((pinfo or {}).get("type") or "") if isinstance(pinfo, dict) else ""
            mark = "(必填)" if pname in required else ""
            parts.append(f"{pname}{mark}" + (f":{ptype}" if ptype else ""))
        return f'｜参数签名: {", ".join(parts)}'
    return ""


def _looks_soft_error(text: str) -> bool:
    """识别未抛异常但内容明确是失败的工具返回（避免把含 error 字段的正常结果误伤）。"""
    from yoai.error_digest import _unquote_json_string
    s = _unquote_json_string(text or "")
    if not s:
        return False
    if s.startswith(("错误：", "错误:", "执行失败", "调用失败", "工具执行失败")):
        return True
    if s.startswith("{") and s.endswith("}"):
        try:
            import json
            obj = json.loads(s)
        except Exception:  # noqa: BLE001
            return False
        if isinstance(obj, dict):
            if obj.get("ok") is False:
                return True
            err = obj.get("error")
            # error 为非空字符串且没有结果列表，视为错误对象返回
            if isinstance(err, str) and err.strip() and not obj.get("results") and not obj.get("data"):
                return True
    return False


def install_lazy_executor(agent: Any) -> bool:
    """给 ``agent.core.executor.execute`` 挂懒装载与错误摘要包装（幂等）。"""
    core = getattr(agent, "core", None)
    executor = getattr(core, "executor", None) or getattr(getattr(core, "_loop", None), "executor", None)
    if executor is None or getattr(executor.execute, "_yoai_lazy_wrapped", False):
        return False
    orig_execute = executor.execute

    async def execute_wrapped(
        name: str,
        arguments: dict[str, Any],
        *args: Any,
        **kwargs: Any,
    ):
        try:
            reg = getattr(core, "registry", None)
            already = bool(reg is not None and reg.has(name))
            if not already and _can_lazy_load(agent, str(name)):
                _lazy_register(agent, str(name))
            # 记录真实被调用的工具（供诊断与跨轮分析）
            try:
                used = getattr(agent, "_route_used_tools", None)
                if used is None:
                    used = set()
                    setattr(agent, "_route_used_tools", used)
                if isinstance(used, set):
                    used.add(str(name))
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001 - 懒装载准备异常不阻断原执行
            pass

        tool_events, ok, result_text = await orig_execute(name, arguments, *args, **kwargs)

        if not error_digest_enabled():
            return tool_events, ok, result_text
        try:
            text = str(result_text or "")
            should_compress = (not ok) or (
                "Traceback (most recent call last)" in text and len(text) > 600
            ) or _looks_soft_error(text)
            if should_compress:
                from yoai.error_digest import compact_error_text
                cc = getattr(agent, "change_context", None) or {}
                sid = str(cc.get("session_id") or "") if isinstance(cc, dict) else ""
                data_dir = getattr(agent, "_data_dir", None)
                compact = compact_error_text(
                    str(name), text, session_id=sid, data_dir=data_dir
                )
                hint = _param_signature_hint(agent, str(name), text)
                if hint and hint not in compact:
                    compact += hint
                return tool_events, ok, compact
        except Exception:  # noqa: BLE001 - 压缩失败原样返回，绝不弄丢报错
            pass
        return tool_events, ok, result_text

    execute_wrapped._yoai_lazy_wrapped = True  # type: ignore[attr-defined]
    executor.execute = execute_wrapped  # type: ignore[method-assign]
    return True
