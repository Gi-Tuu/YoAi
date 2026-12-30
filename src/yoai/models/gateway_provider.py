"""GatewayModelProvider — 把真实模型适配器桥接成 Core 的 ModelProvider。

Core 契约：async achat(messages, tools, tier) -> ModelResponse。
适配器契约：send(message, *, tools, messages, system_prompt) -> AdapterResult。

两种模式（按适配器声明的 capabilities 自动判断）：
- 工具模式：适配器 capabilities 含 "tool_calls" → 透传完整 OpenAI messages + tools，
  把返回的 tool_calls 转成 Core 的 ToolCallRequest。Core 执行工具后把结果放回 messages，
  下一轮再调，形成完整工具循环。
- 纯文本模式：旧适配器/简单网关 → 渲染成文本 prompt，只返回 content（无工具调用）。

usage 如实透传（拿不到就 None）；同步 HTTP 放 asyncio.to_thread 不阻塞事件循环。
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from yai_core.types import ModelResponse, TokenUsage, ToolCallRequest

from yoai.adapters.base import PeerAdapter
from yoai.models.call_ledger import (
    current_provider_id,
    extract_usage_details,
    record_call,
    resolve_ledger_file,
    resolve_purpose,
)
from yoai.models.stall import (
    SEARCH_HESITATION_NUDGE,
    STALL_NUDGE,
    is_overcautious_clarification,
    is_stall_text,
    last_user_text,
)


def clean_outbound_tools(tools: Any) -> Any:
    """出站 tool schema 清洗：去掉非必填参数里无信息量的空默认值（``""`` / ``None``）。

    纯函数、不修改 registry 原对象；执行侧函数签名默认值不变，数值/布尔/非空字符串
    默认值保留以便模型判断参数含义。输出确定性，不影响前缀缓存稳定。
    """
    if not isinstance(tools, list) or not tools:
        return tools
    out: list[Any] = []
    changed_any = False
    for t in tools:
        if not isinstance(t, dict):
            out.append(t)
            continue
        fn = t.get("function")
        params = fn.get("parameters") if isinstance(fn, dict) else None
        props = params.get("properties") if isinstance(params, dict) else None
        if not isinstance(props, dict) or not props:
            out.append(t)
            continue
        req = set(params.get("required") or [])
        new_props: dict[str, Any] = {}
        touched = False
        for pname, spec in props.items():
            if (
                isinstance(spec, dict)
                and pname not in req
                and "default" in spec
                and (spec["default"] is None or spec["default"] == "")
            ):
                new_props[pname] = {k: v for k, v in spec.items() if k != "default"}
                touched = True
            else:
                new_props[pname] = spec
        if touched:
            changed_any = True
            out.append({
                **t,
                "function": {
                    **fn,
                    "parameters": {**params, "properties": new_props},
                },
            })
        else:
            out.append(t)
    return out if changed_any else tools


class GatewayModelProvider:
    """把 PeerAdapter 包装成 Core ModelProvider（工具模式优先，纯文本降级）。"""

    yai_multimodal = False   # 纯文本接口，不声明多模态

    def __init__(self, adapter: PeerAdapter, *, include_system: bool = True,
                 reask_on_stall: bool = True) -> None:
        self.adapter = adapter
        self.include_system = include_system
        self.reask_on_stall = bool(reask_on_stall)
        self._last_finish_reason = ""
        self.calls = 0
        self.tool_mode = "tool_calls" in adapter.capabilities()
        # 最近一次 achat 的失败信息（供多模型故障转移判断是否换供应商）。
        # 只在最终返回失败响应时非空；stall 重试失败仍回原成功响应时保持 None。
        self.last_error: dict[str, Any] | None = None
        self._attempt_error: dict[str, Any] | None = None
        # 最近一次底层适配器调用的指标（耗时/尝试次数/首 token），供路由写健康记录。
        self.last_call_meta: dict[str, Any] = {}
        # 最近一次出站上下文治理统计（截断/折叠/丢弃条数、节省 token），供 trace 观测。
        self.last_governance: dict[str, Any] = {}
        self._context_governor: Any = None
        self._tools_chars_src: Any = None
        self._tools_chars_len: int = -1
        self._tools_chars_val: int = 0
        # 真实 token 用量累计：Core 的 DONE 只在配置 Budget 时带 usage，
        # 未配置时宿主可从这里读（来自真实 ModelResponse.usage，不臆造）。
        self.total_usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        # 逐次调用账本（call_ledger）元信息：由 ModelRouter/bootstrap 注入或 contextvar 覆盖。
        self.ledger_path: Path | None = None
        self.provider_id: str = ""
        self.provider_label: str = ""
        self.model_name_hint: str = ""
        self._model_name_cache: str | None = None

    def _govern_outbound(self, messages: list[dict[str, Any]],
                         tools: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """模型调用前做工具输出/上下文预算治理；治理异常不阻断主调用。"""
        if not isinstance(messages, list) or not messages:
            self.last_governance = {}
            return messages
        try:
            if self._context_governor is None:
                from yoai.context_governor import ContextGovernor
                from yoai.model_context import provider_model_name
                try:
                    model_name = provider_model_name(self.adapter)
                except Exception:  # noqa: BLE001
                    model_name = ""
                self._context_governor = ContextGovernor(model_name=model_name)
            governed, stats = self._context_governor.govern(messages, tools=tools)
            self.last_governance = stats
            return governed
        except Exception:  # noqa: BLE001 - 治理失败不能拖垮模型请求
            self.last_governance = {}
            return messages

    def accumulate_usage(self, usage: TokenUsage | None) -> None:
        if usage is None:
            return
        self.total_usage["prompt_tokens"] += usage.prompt_tokens
        self.total_usage["completion_tokens"] += usage.completion_tokens
        self.total_usage["total_tokens"] += usage.total_tokens

    async def _ask_once(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        *,
        max_tokens: int | None = None,
    ) -> tuple[ModelResponse, bool]:
        """发一次请求。返回 (响应, 网关是否出错)。max_tokens 可选单次预算覆盖（用于截断恢复）。"""
        import inspect as _inspect

        self.calls += 1
        self._attempt_error = None
        self.last_call_meta = {}
        self.last_governance = {}
        self._last_finish_reason = ""
        raw_tools = tools
        tools = clean_outbound_tools(raw_tools)
        messages = self._govern_outbound(messages, tools=tools)
        started = time.monotonic()
        tools_chars = 0
        if tools:
            if (isinstance(raw_tools, list) and self._tools_chars_src is raw_tools
                    and self._tools_chars_len == len(raw_tools)):
                tools_chars = self._tools_chars_val
            else:
                try:
                    tools_chars = len(json.dumps(tools, ensure_ascii=False, default=str))
                except (TypeError, ValueError):
                    tools_chars = 0
                if isinstance(raw_tools, list):
                    self._tools_chars_src = raw_tools
                    self._tools_chars_len = len(raw_tools)
                    self._tools_chars_val = tools_chars
        try:
            if self.tool_mode:
                # 工具模式：透传完整对话与工具 schema，保留 tool 结果轮次
                send_kwargs: dict[str, Any] = {"tools": tools, "messages": messages}
                if max_tokens is not None:
                    try:
                        params = _inspect.signature(self.adapter.send).parameters
                        if "max_tokens" in params or any(
                            p.kind == _inspect.Parameter.VAR_KEYWORD for p in params.values()
                        ):
                            send_kwargs["max_tokens"] = max_tokens
                    except (TypeError, ValueError):
                        pass
                result = await asyncio.to_thread(
                    self.adapter.send, "", **send_kwargs,
                )
            else:
                prompt = self._render(messages)
                result = await asyncio.to_thread(self.adapter.send, prompt)
        except Exception as exc:
            latency_ms = max(0, int((time.monotonic() - started) * 1000))
            self._record_ledger_entry(
                tools_chars=tools_chars, latency_ms=latency_ms, ok=False,
                status=f"exception:{type(exc).__name__}", http_status=None,
                usage_info=extract_usage_details(None), error_detail=str(exc)[:200],
            )
            raise
        latency_ms = max(0, int((time.monotonic() - started) * 1000))
        raw_call = getattr(self.adapter, "last_call", None)
        if isinstance(raw_call, dict):
            self.last_call_meta = dict(raw_call)
        if self.last_governance.get("changed"):
            self.last_call_meta["context"] = {
                k: self.last_governance.get(k) for k in (
                    "saved_tokens", "messages_in", "messages_out",
                    "messages_dropped", "messages_shrunk",
                    "tool_results_truncated", "tool_results_folded",
                    "tool_args_folded", "over_budget",
                    "old_assistant_summarized", "old_error_replies_compact",
                )
            }

        usage: TokenUsage | None = None
        raw_usage = result.meta.get("usage") if isinstance(result.meta, dict) else None
        if isinstance(raw_usage, dict) and raw_usage:
            usage = TokenUsage(
                prompt_tokens=int(raw_usage.get("prompt_tokens", 0)),
                completion_tokens=int(raw_usage.get("completion_tokens", 0)),
                total_tokens=int(raw_usage.get("total_tokens", 0)),
            )
        self.accumulate_usage(usage)

        if not result.ok:
            detail = str(result.detail or "")
            meta = result.meta if isinstance(result.meta, dict) else {}
            raw_status = meta.get("http_status")
            try:
                http_status = int(raw_status) if raw_status is not None else None
            except (TypeError, ValueError):
                http_status = None
            adapter_status = str(getattr(self.adapter, "last_status", "") or "")
            if http_status is None and adapter_status.startswith("http_"):
                try:
                    http_status = int(adapter_status.split("_", 1)[1])
                except (TypeError, ValueError):
                    http_status = None
            if http_status is not None:
                status = f"http_{http_status}"
                kind = "http"
            elif adapter_status:
                status = adapter_status
                kind = "transport" if ("transport" in adapter_status or "timeout" in adapter_status) else "error"
            else:
                low = detail.lower()
                if any(w in low for w in ("连接失败", "传输失败", "超时", "timeout",
                                           "transport", "timed out", "connection")):
                    status, kind = "transport", "transport"
                elif "空文本" in detail or "empty" in low:
                    status, kind = "empty", "empty"
                else:
                    status, kind = "error", "error"
            self._attempt_error = {
                "detail": detail[:300],
                "status": status,
                "http_status": http_status,
                "kind": kind,
            }
            self._record_ledger_entry(
                tools_chars=tools_chars, latency_ms=latency_ms, ok=False,
                status=status, http_status=http_status,
                usage_info=extract_usage_details(raw_usage if isinstance(raw_usage, dict) else None),
                error_detail=detail[:200],
            )
            return ModelResponse(content=f"[模型网关错误] {detail}", usage=usage), True

        tool_calls = [
            ToolCallRequest(
                id=str(tc.get("id", "")),
                name=str(tc.get("name", "")),
                arguments=tc.get("arguments", {}) if isinstance(tc.get("arguments"), dict) else {},
            )
            for tc in result.tool_calls
            if isinstance(tc, dict) and tc.get("name")
        ]
        if isinstance(result.meta, dict):
            self._last_finish_reason = str(result.meta.get("finish_reason") or "")
        self._record_ledger_entry(
            tools_chars=tools_chars, latency_ms=latency_ms, ok=True,
            status="ok", http_status=None,
            usage_info=extract_usage_details(raw_usage if isinstance(raw_usage, dict) else None),
            error_detail="",
        )
        return ModelResponse(content=result.text, tool_calls=tool_calls, usage=usage), False

    def _model_label(self) -> str:
        if self.model_name_hint:
            return self.model_name_hint
        if self._model_name_cache is None:
            try:
                from yoai.model_context import provider_model_name
                self._model_name_cache = str(provider_model_name(self.adapter) or "")
            except Exception:  # noqa: BLE001
                self._model_name_cache = str(getattr(self.adapter, "model", "") or "")
        return self._model_name_cache

    def _record_ledger_entry(
        self, *, tools_chars: int, latency_ms: int, ok: bool, status: str,
        http_status: int | None, usage_info: dict[str, Any], error_detail: str,
    ) -> None:
        try:
            from yoai.models.call_ledger import current_run_id, current_session_id
            purpose, role = resolve_purpose()
            meta = self.last_call_meta if isinstance(self.last_call_meta, dict) else {}
            raw_attempts = meta.get("attempts", 1)
            try:
                attempts = max(1, int(raw_attempts or 1))
            except (TypeError, ValueError):
                attempts = 1
            governance: dict[str, Any] = {}
            if isinstance(self.last_governance, dict) and self.last_governance.get("changed"):
                governance = {
                    k: self.last_governance.get(k) for k in (
                        "saved_tokens", "messages_dropped", "messages_shrunk",
                        "tool_results_truncated", "tool_results_folded", "over_budget",
                        "old_assistant_summarized", "old_error_replies_compact",
                    ) if k in self.last_governance
                }
            row = {
                "run_id": current_run_id.get(),
                "session_id": current_session_id.get(),
                "purpose": purpose,
                "role": role,
                "provider_id": current_provider_id.get() or self.provider_id,
                "provider_name": self.provider_label or str(getattr(self.adapter, "name", "") or ""),
                "model": self._model_label(),
                "ok": bool(ok),
                "status": str(status or ("ok" if ok else "error")),
                "http_status": http_status,
                "prompt_tokens": int(usage_info.get("prompt_tokens") or 0),
                "completion_tokens": int(usage_info.get("completion_tokens") or 0),
                "total_tokens": int(usage_info.get("total_tokens") or 0),
                "cached_tokens": usage_info.get("cached_tokens"),
                "cached_reported": bool(usage_info.get("cached_reported")),
                "reasoning_tokens": usage_info.get("reasoning_tokens"),
                "reasoning_reported": bool(usage_info.get("reasoning_reported")),
                "attempts": attempts,
                "latency_ms": int(latency_ms),
                "ttft_ms": meta.get("ttft_ms"),
                "tools_chars": int(tools_chars),
                "governance": governance,
            }
            if error_detail:
                # 不落 key / 长报错全文，只留 120 字摘要（adapter detail 已过 _safe_error 同层处理）
                row["error"] = str(error_detail)[:120]
            record_call(row, path=resolve_ledger_file(self))
        except Exception:  # noqa: BLE001 - 账本异常绝不阻断模型调用
            pass

    async def achat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        tier: str = "standard",
    ) -> ModelResponse:
        self.last_error = None
        response, failed = await self._ask_once(messages, tools)
        if failed:
            self.last_error = dict(self._attempt_error or {
                "detail": "网关调用失败", "status": "error", "http_status": None, "kind": "error",
            })
            return response

        # 输出撞 max_tokens 被截断（finish_reason=length）：
        # 有些模型把推理直接写进 content 消耗预算，导致只发出 1 个残缺的 tool_call 或纯思考草稿
        # 就被 length 砍断（并行少发典型根因）。被砍断的输出都不完整，提预算恢复一次。
        if self._last_finish_reason == "length":
            try:
                cur_max = int(getattr(self.adapter, "max_tokens", 2048) or 2048)
            except (TypeError, ValueError):
                cur_max = 2048
            boost_max = min(max(cur_max * 2, 4096), max(cur_max, 32768))
            nudge_messages = list(messages) + [{
                "role": "user",
                "content": (
                    "上一轮回复因长度上限被截断（思考过程过长导致内容/工具调用未完整输出）。"
                    "请不要再输出推理草稿，直接一次性完整输出所有所需的工具调用（tool_calls）或简洁的最终答复。"
                ),
            }]
            recovered, rec_failed = await self._ask_once(nudge_messages, tools, max_tokens=boost_max)
            if not rec_failed and (recovered.tool_calls or (recovered.content or "").strip()):
                return recovered
            # 恢复失败时保留原响应（若原响应至少有部分 tool_calls 比空响应更有用）

        # 网关偶发返回空正文且无 tool_calls：若不重试，Core 会把空串当最终答案提前终止整轮任务。
        if not response.tool_calls and not (response.content or "").strip():
            retried_empty, failed_empty = await self._ask_once(messages, tools)
            if not failed_empty and ((retried_empty.content or "").strip() or retried_empty.tool_calls):
                response = retried_empty

        if not self.reask_on_stall or not tools or response.tool_calls:
            return response

        # 纯文本 + 有工具 + 是"我去查一下"这类过渡语 → Core 会当最终答案结束，
        # 任务还没执行。追加一次明确指令重试（最多一次，防循环）。
        # 另覆盖「低门槛搜索工具可直调，模型却只反问索要信息」的过度谨慎场景。
        content = response.content or ""
        stall_hit = is_stall_text(content)
        overcautious_hit = (not stall_hit) and is_overcautious_clarification(
            content, tools, last_user_text(messages))
        if not stall_hit and not overcautious_hit:
            return response
        nudge_text = STALL_NUDGE if stall_hit else SEARCH_HESITATION_NUDGE
        nudge_messages = list(messages) + [
            {"role": "assistant", "content": response.content},
            {"role": "user", "content": nudge_text},
        ]
        retried, failed2 = await self._ask_once(nudge_messages, tools)
        # 重试仍失败/仍无行动（过渡语或继续过度反问）→ 返回原响应，不无限纠缠
        if failed2 or (not retried.tool_calls
                       and (is_stall_text(retried.content or "")
                            or is_overcautious_clarification(retried.content or "", tools, last_user_text(messages)))):
            return response
        return retried

    def _render(self, messages: list[dict[str, Any]]) -> str:
        """纯文本降级：把 OpenAI 线格式消息渲染成文本 prompt。"""
        parts: list[str] = []
        for msg in messages:
            role = msg.get("role", "")
            content = msg.get("content", "")
            if isinstance(content, list):
                content = " ".join(
                    str(p.get("text", "")) for p in content
                    if isinstance(p, dict)
                )
            if not isinstance(content, str) or not content.strip():
                continue
            if role == "system" and not self.include_system:
                continue
            label = {"system": "系统", "user": "用户", "assistant": "助手"}.get(role, role)
            parts.append(f"[{label}] {content.strip()}")
        return "\n".join(parts) if parts else "你好"

    def describe(self) -> dict[str, Any]:
        return {
            "provider": self.adapter.name,
            "level": self.adapter.level,
            "mode": "tool_calls" if self.tool_mode else "text_only",
            "tool_calls": self.tool_mode,
        }
