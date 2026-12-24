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

from typing import Any

from yai_core.types import ModelResponse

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

    def _check(self, response: ModelResponse) -> ModelResponse:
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
        return response

    async def achat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        tier: str = "standard",
    ) -> ModelResponse:
        self.calls += 1
        response = await self._target.achat(messages, tools=tools, tier=tier)
        return self._check(response)

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        tier: str = "standard",
    ) -> ModelResponse:
        self.calls += 1
        chat = getattr(self._target, "chat", None)
        if callable(chat):
            response = chat(messages, tools=tools, tier=tier)
        else:
            import asyncio
            response = asyncio.run(self._target.achat(messages, tools=tools, tier=tier))
        return self._check(response)
