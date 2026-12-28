"""把网关/模型供应商错误变成真正的模型异常，而不是伪装成助手最终文本。

背景（2026-12-24 复盘）：GatewayModelProvider / ModelRouterProvider 为了不在
非主循环调用里抛异常，会把失败包装成 ``ModelResponse(content="[模型网关错误] ...")``。
Core ReAct 看到「纯文本、无 tool_calls」会把它当正常最终答复：
- 错误原文写进 assistant 会话历史，下一轮模型据此「安慰用户并承诺重试」；
- ``DONE(status="ok")``，runtime 用量记录与 run 状态都显示 done。

低层 provider 的非抛错契约保留给旁路调用方；本包装器只包给 Core 主循环用的模型，
在进入 Core 前把这类失败转成 :class:`ModelGatewayError`，由 Core 统一发
``ERROR(stage="model")`` + ``DONE(status="error")``，且不写入伪 assistant 回复。
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import replace
from typing import Any

from yai_core.types import ModelResponse, ToolCallRequest

_DOTS_BLOCK_RE = re.compile(r"<dots_function_call>(.*?)</dots_function_call>", re.S)
_INVOKE_RE = re.compile(r"<invoke\s+name\s*=\s*[\"']([^\"']+)[\"']\s*>(.*?)</invoke>", re.S)
_PARAM_RE = re.compile(r"<parameter\s+name\s*=\s*[\"']([^\"']+)[\"']\s*>(.*?)</" + "parameter>", re.S)

GATEWAY_ERROR_PREFIX = "[模型网关错误]"


def _tool_names_from_schemas(tools: list[dict[str, Any]] | None) -> set[str]:
    names: set[str] = set()
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        fn = t.get("function")
        if isinstance(fn, dict) and isinstance(fn.get("name"), str):
            names.add(fn["name"])
        elif isinstance(t.get("name"), str):
            names.add(t["name"])
    return names


def _coerce_param(raw: str) -> Any:
    s = raw.strip()
    if not s:
        return ""
    try:
        return json.loads(s)
    except Exception:  # noqa: BLE001
        pass
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    return s


def _normalize_inline_args(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    """纠正模型在文本伪调用中常见的参数别名（保守白名单，仅确定等价项）。"""
    out = dict(args)
    if tool_name == "blender_render":
        if "blend" not in out and "blend_path" in out:
            out["blend"] = out.pop("blend_path")
        if "resolution" not in out:
            rx = out.get("resolution_x")
            if isinstance(rx, int) and rx > 0:
                out["resolution"] = rx
        out.pop("resolution_x", None)
        out.pop("resolution_y", None)
    return out


def _try_parse_json_block_calls(block: str, allowed: set[str]) -> list[ToolCallRequest]:
    """兼容部分模型把 JSON（而非 <invoke>）写进 <dots_function_call> 块的情况。

    安全约束不变：只提升 allowed 白名单内的工具名，参数必须是 dict（或 JSON 字符串 dict）。
    """
    import json as _json
    candidates: list[Any] = []
    # 提取块内平衡的 {...} 片段（避免嵌套参数 JSON 被贪婪/非贪婪截断）
    depth = 0
    start = -1
    for idx, ch in enumerate(block):
        if ch == "{":
            if depth == 0:
                start = idx
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                candidates.append(block[start:idx + 1])
                start = -1
    out: list[ToolCallRequest] = []
    for raw_obj in candidates:
        try:
            obj = _json.loads(raw_obj)
        except Exception:  # noqa: BLE001
            continue
        items = obj if isinstance(obj, list) else [obj]
        for it in items:
            if not isinstance(it, dict):
                continue
            name = str(it.get("name") or it.get("tool") or "").strip()
            if name not in allowed:
                continue
            args = it.get("arguments", it.get("parameters", {}))
            if isinstance(args, str):
                try:
                    args = _json.loads(args)
                except Exception:  # noqa: BLE001
                    continue
            if not isinstance(args, dict):
                continue
            args = _normalize_inline_args(name, args)
            out.append(ToolCallRequest(id="inline_" + uuid.uuid4().hex[:12], name=name, arguments=args))
    return out


def parse_inline_tool_calls(content: str, allowed: set[str]) -> tuple[str, list[ToolCallRequest]]:
    """解析 Dots 等模型漏进正文的 <dots_function_call><invoke ...> 私有标签为正式 tool_calls。

    安全与展示约束：
    - 只把当前请求 tools 白名单内的完整调用提升为正式 tool_calls；
    - 无论能否提升，凡带 <dots_function_call> 标记的块（含未闭合截断块、参数引号不规范块）
      一律从面向用户的正文剥离——绝不让内部协议标签和几 KB 代码糊在聊天正文里。
    """
    if "<dots_function_call>" not in content:
        return content, []
    calls: list[ToolCallRequest] = []

    def _handle_block(m: re.Match[str]) -> str:
        block = m.group(1)
        local_calls: list[ToolCallRequest] = []
        for inv in _INVOKE_RE.finditer(block):
            name = inv.group(1).strip()
            if name not in allowed:
                continue
            body = inv.group(2)
            args: dict[str, Any] = {}
            for pm in _PARAM_RE.finditer(body):
                args[pm.group(1).strip()] = _coerce_param(pm.group(2))
            args = _normalize_inline_args(name, args)
            local_calls.append(ToolCallRequest(id="inline_" + uuid.uuid4().hex[:12], name=name, arguments=args))
        if not local_calls:
            local_calls = _try_parse_json_block_calls(block, allowed)
        if local_calls:
            calls.extend(local_calls)
        return " "  # 无论解析成功与否，标签块本身都不进入正文

    cleaned = _DOTS_BLOCK_RE.sub(_handle_block, content)
    # 未闭合到末尾的 <dots_function_call>（超长输出被截断最常见）整段剥离
    cleaned = re.sub(r"<dots_function_call>[\s\S]*$", " ", cleaned, count=1)
    # 清理正文外残留的闭合标签碎片
    close_tag = "<" + "/" + "dots_function_call>"
    param_close = "<" + "/" + "parameter>"
    invoke_close = "<" + "/" + "invoke>"
    cleaned = cleaned.replace(close_tag, " ").replace(param_close, "").replace(invoke_close, "")
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if not calls and not cleaned:
        cleaned = "未完成：本轮工具调用格式异常未能执行（单次脚本过长或标签格式中断）。可回复「继续」让我分步写入文件执行。"
    return cleaned, calls

GATEWAY_ERROR_PREFIX = "[模型网关错误]"


class ModelGatewayError(RuntimeError):
    """所有候选模型供应商均失败或网关返回错误信封时抛出（Core 标记为 model stage）。"""

    def __init__(
        self,
        message: str,
        *,
        detail: str = "",
        status: str = "",
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.detail = detail or str(message)
        self.status = status
        self.http_status = http_status


def is_gateway_error_text(text: str | None) -> bool:
    return str(text or "").lstrip().startswith(GATEWAY_ERROR_PREFIX)


def _friendly_summary(err: dict[str, Any] | None, fallback_text: str) -> tuple[str, str, int | None]:
    info = err if isinstance(err, dict) else {}
    status = str(info.get("status") or "")
    detail = str(info.get("detail") or fallback_text or "")
    raw_http = info.get("http_status")
    try:
        http_status = int(raw_http) if raw_http is not None else None
    except (TypeError, ValueError):
        http_status = None
    lowered = detail.lower()

    if "model_maintenance" in lowered or "undergoing maintenance" in lowered:
        return "上游模型正在维护（model_maintenance）", detail, http_status
    if http_status == 503 or status == "http_503":
        return "模型服务暂时不可用（HTTP 503）", detail, http_status or 503
    if http_status == 429 or status == "http_429" or "rate_limit" in lowered:
        return "模型网关当前限流（HTTP 429）", detail, http_status or 429
    if "timeout" in status.lower() or "timeout" in lowered or "超时" in detail:
        return "模型网关请求超时", detail, http_status
    code = status or "error"
    if http_status and f"HTTP {http_status}" not in code:
        code = f"{code} / HTTP {http_status}"
    return f"模型网关调用失败（{code}）", detail, http_status


_REASK_TOOL_NUDGE = (
    "上一轮输出因工具调用标签格式异常未能被系统执行（未执行任何工具）。"
    "请不要在正文里输出 XML/脚本标签，直接通过结构化 function calling（tool_calls）重新发起刚才需要的工具调用；"
    "如果已经有足够信息直接回答，请直接给出简洁的最终答复。"
)


class FailClosedModelProvider:
    """包在 Core 主循环模型外的一层失败收口包装（仅 Core 入口使用）。"""

    def __init__(self, target: Any) -> None:
        self._target = target
        self.calls = 0

    def __getattr__(self, name: str) -> Any:
        # total_usage / last_error / last_decision / base 等宿主属性透传给底层 provider。
        return getattr(self._target, name)

    def _last_error(self) -> Any:
        try:
            return getattr(self._target, "last_error", None)
        except Exception:  # noqa: BLE001
            return None

    def _check(self, response: ModelResponse, tools: list[dict[str, Any]] | None = None) -> ModelResponse:
        content = str(getattr(response, "content", "") or "")
        has_calls = bool(getattr(response, "tool_calls", None))
        if not has_calls and is_gateway_error_text(content):
            summary, detail, http_status = _friendly_summary(self._last_error(), content)
            raise ModelGatewayError(
                f"{summary}；本轮未能完成答复（不是本地搜索或文件工具故障），恢复后可直接重试。",
                detail=detail,
                status=str((self._last_error() or {}).get("status") or "")
                if isinstance(self._last_error(), dict) else "",
                http_status=http_status,
            )
        if not has_calls and "<dots_function_call>" in content:
            allowed = _tool_names_from_schemas(tools)
            cleaned, inline_calls = parse_inline_tool_calls(content, allowed)
            return replace(response, content=cleaned, tool_calls=inline_calls)
        return response

    def _is_unresolved_allowed_markup(self, raw_resp: ModelResponse, checked: ModelResponse,
                                      tools: list[dict[str, Any]] | None) -> bool:
        """识别「模型想调用当前白名单内工具、但标签格式坏了导致一条都没解析出来」的占位回复。

        注意区分安全拦截：若块里只写了非白名单工具（不在 tools schema 中），视为外部指令/越权注入，
        不触发格式纠错重试、不抛错，保持原有静默剥离契约。
        """
        raw_content = str(getattr(raw_resp, "content", "") or "")
        if "<dots_function_call>" not in raw_content or getattr(checked, "tool_calls", None):
            return False
        allowed = _tool_names_from_schemas(tools)
        if not allowed:
            return False
        # 1) 块里明确点名了当前白名单工具，但一条都没解析出来（标签/参数格式损坏）→ 格式纠错重试
        if any(name in raw_content for name in allowed):
            return True
        # 2) 块里没有任何显式 <invoke name="..."> 工具名（纯乱码/坏 JSON），且剥离标签后只剩「未完成」占位文案
        #    也触发一次重试；但若显式点名了非白名单工具（安全拦截），绝不重试。
        explicit_names = re.findall(r"<invoke\s+name\s*=\s*[\"']([^\"']+)[\"']", raw_content)
        if explicit_names and all(n.strip() not in allowed for n in explicit_names):
            return False
        return str(getattr(checked, "content", "") or "").startswith("未完成")

    async def achat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        tier: str = "standard",
    ) -> ModelResponse:
        self.calls += 1
        raw_resp = await self._target.achat(messages, tools=tools, tier=tier)
        checked = self._check(raw_resp, tools=tools)
        if self._is_unresolved_allowed_markup(raw_resp, checked, tools):
            # 机制自愈：不把「未完成…可回复继续」当终态答案交给用户/主循环，内部纠正格式重发一次
            self.calls += 1
            nudge_msgs = list(messages) + [
                {"role": "assistant", "content": str(getattr(raw_resp, "content", "") or "")[:1200]},
                {"role": "user", "content": _REASK_TOOL_NUDGE},
            ]
            raw2 = await self._target.achat(nudge_msgs, tools=tools, tier=tier)
            checked2 = self._check(raw2, tools=tools)
            if self._is_unresolved_allowed_markup(raw2, checked2, tools):
                raise ModelGatewayError(
                    "模型连续返回格式异常的内部工具调用标签，本轮未能执行工具或给出有效答复，请重试。",
                    status="model_protocol",
                )
            return checked2
        return checked

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        tier: str = "standard",
    ) -> ModelResponse:
        self.calls += 1

        def _call_target(msgs: list[dict[str, Any]]) -> ModelResponse:
            chat = getattr(self._target, "chat", None)
            if callable(chat):
                return chat(msgs, tools=tools, tier=tier)
            import asyncio
            return asyncio.run(self._target.achat(msgs, tools=tools, tier=tier))

        raw_resp = _call_target(messages)
        checked = self._check(raw_resp, tools=tools)
        if self._is_unresolved_allowed_markup(raw_resp, checked, tools):
            self.calls += 1
            nudge_msgs = list(messages) + [
                {"role": "assistant", "content": str(getattr(raw_resp, "content", "") or "")[:1200]},
                {"role": "user", "content": _REASK_TOOL_NUDGE},
            ]
            raw2 = _call_target(nudge_msgs)
            checked2 = self._check(raw2, tools=tools)
            if self._is_unresolved_allowed_markup(raw2, checked2, tools):
                raise ModelGatewayError(
                    "模型连续返回格式异常的内部工具调用标签，本轮未能执行工具或给出有效答复，请重试。",
                    status="model_protocol",
                )
            return checked2
        return checked
