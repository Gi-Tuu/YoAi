"""OpenAI Responses API 适配器（YoAi 侧，内核零改动）。

用途：接开放 `responses` wire API 的 OpenAI 兼容服务（含只支持 Codex/Claude/Gemini
CLI 协议的中转）。这类服务**不支持** `chat/completions`（实测返回 404
`unsupported_endpoint`），所以不能复用 OpenAICompatAdapter，需要单独适配。

配置（全部走环境变量，key 不落盘、不回显、不进仓库）：
- ``YOAI_RESPONSES_BASE_URL``：如 https://openminds.one/v1
- ``YOAI_RESPONSES_API_KEY``：bearer token
- ``YOAI_RESPONSES_MODEL``：模型名，如 gpt-6.1-sol
- ``YOAI_RESPONSES_HEADERS``：可选，额外请求头，``k=v,k2=v2`` 逗号分隔
  （Cloudflare 站点可能需要传 ``x-openai-actor-authorization``）
- ``YOAI_RESPONSES_STORE``：默认 0（``store=false``，不保留响应存储）
- ``YOAI_RESPONSES_TIMEOUT``：单次 HTTP 读超时秒数，默认 240（带 tools 的请求实测可慢到 90s）
- ``YOAI_RESPONSES_RETRIES``：重试次数，默认 2（仅 transport 错误 + 瞬态网关 524/502/503/504/408）

协议转换：
- OpenAI messages → responses ``instructions`` + ``input``
  （tool 结果消息 → ``function_call_output``）
- OpenAI tools → responses ``tools``（function 形状一致）
- responses ``output[]`` → 文本 + ``function_call`` 工具调用 → AdapterResult

只做非流式（一次 POST）；响应流式（SSE）暂不支持，不影响功能正确性。
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

from yoai.adapters.base import AdapterResult, PeerAdapter
from yoai.models.http_base import (
    ModelHTTPError,
    ModelTransportError,
    friendly_http_error,
    post_json,
    retry_delay,
)


class ResponsesAdapter(PeerAdapter):
    """走 OpenAI Responses API 的模型适配器（L2 真接入）。"""

    level = "L2"

    usage_stats: dict[str, int] = {
        "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
    }

    @classmethod
    def reset_usage_stats(cls) -> None:
        cls.usage_stats = {k: 0 for k in cls.usage_stats}

    # 瞬态网关错误：429 限流、524/500/502/503/504、408 请求超时都值得退避重试；
    # 401/402/403 等认证/额度问题绝不重试。
    RETRYABLE_HTTP = frozenset({408, 429, 500, 502, 503, 504, 524})

    def __init__(
        self,
        name: str = "Responses API",
        *,
        enabled: bool = True,
        timeout_s: float | None = None,
        store: bool | None = None,
        retries: int | None = None,
        provider_config: dict[str, Any] | None = None,
    ) -> None:
        if timeout_s is None:
            try:
                timeout_s = float(os.environ.get("YOAI_RESPONSES_TIMEOUT", "240").strip())
            except ValueError:
                timeout_s = 240.0
        if retries is None:
            try:
                retries = int(os.environ.get("YOAI_RESPONSES_RETRIES", "2").strip())
            except ValueError:
                retries = 2
        super().__init__(name, enabled=enabled, timeout_s=timeout_s)
        if store is None:
            store = os.environ.get("YOAI_RESPONSES_STORE", "0").strip() == "1"
        self.store = store
        self.retries = max(0, retries)
        # 多模型编排：传入 provider_config 时绑定这一份供应商档案，不读共享环境变量。
        self._provider_config = dict(provider_config) if isinstance(provider_config, dict) else None

    # --- 配置 ---
    def _config(self) -> tuple[str, str, str, dict[str, str]]:
        if self._provider_config is not None:
            raw_headers = self._provider_config.get("headers")
            headers = ({str(k): str(v) for k, v in raw_headers.items()}
                       if isinstance(raw_headers, dict) else {})
            return (
                str(self._provider_config.get("base_url", "") or "").strip().rstrip("/"),
                str(self._provider_config.get("api_key", "") or "").strip(),
                str(self._provider_config.get("model", "") or "").strip(),
                headers,
            )
        base = os.environ.get("YOAI_RESPONSES_BASE_URL", "").strip().rstrip("/")
        key = os.environ.get("YOAI_RESPONSES_API_KEY", "").strip()
        model = os.environ.get("YOAI_RESPONSES_MODEL", "").strip()
        headers: dict[str, str] = {}
        raw = os.environ.get("YOAI_RESPONSES_HEADERS", "").strip()
        if raw:
            for pair in raw.split(","):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    headers[k.strip()] = v.strip()
        return base, key, model, headers

    def available(self) -> bool:
        base, key, model, _ = self._config()
        return bool(self.enabled and base and key and model)

    def capabilities(self) -> list[str]:
        return ["tool_calls"]

    def describe(self) -> dict[str, Any]:
        d = super().describe()
        base, _, model, _ = self._config()
        d.update({"base_url": base, "model": model})  # 不含 key
        return d

    # --- 协议转换 ---
    @staticmethod
    def _to_responses_input(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
        """OpenAI messages → (instructions, responses input items)。"""
        instructions: list[str] = []
        items: list[dict[str, Any]] = []
        for msg in messages or []:
            role = str(msg.get("role", ""))
            content = msg.get("content", "")
            if role == "system" or role == "developer":
                if isinstance(content, str) and content.strip():
                    instructions.append(content.strip())
                continue
            if role == "tool":
                items.append({
                    "type": "function_call_output",
                    "call_id": str(msg.get("tool_call_id", "")),
                    "output": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False),
                })
                continue
            if role == "assistant":
                text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
                if text:
                    items.append({"type": "message", "role": "assistant",
                                  "content": [{"type": "output_text", "text": text}]})
                for tc in msg.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    items.append({
                        "type": "function_call",
                        "call_id": str(tc.get("id", "")),
                        "name": str(fn.get("name", "")),
                        "arguments": fn.get("arguments", "{}") if isinstance(fn.get("arguments"), str)
                        else json.dumps(fn.get("arguments", {}), ensure_ascii=False),
                    })
                continue
            # user 及其它角色
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            items.append({"type": "message", "role": "user",
                          "content": [{"type": "input_text", "text": text}]})
        return "\n\n".join(instructions), items

    @staticmethod
    def _to_responses_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
        """OpenAI tools → responses tools（function 形状基本一致）。"""
        out: list[dict[str, Any]] = []
        for tool in tools or []:
            fn = tool.get("function") or {}
            if tool.get("type") == "function" and fn.get("name"):
                out.append({
                    "type": "function",
                    "name": str(fn["name"]),
                    "description": str(fn.get("description", "")),
                    "parameters": fn.get("parameters") or {},
                })
        return out

    @staticmethod
    def _from_responses_output(data: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        """responses output[] → (文本, tool_calls)。"""
        texts: list[str] = []
        calls: list[dict[str, Any]] = []
        for item in data.get("output") or []:
            if item.get("type") == "message":
                for part in item.get("content") or []:
                    if part.get("type") in ("output_text", "text") and part.get("text"):
                        texts.append(str(part["text"]))
            elif item.get("type") == "function_call":
                args = item.get("arguments", "{}")
                try:
                    parsed = json.loads(args) if isinstance(args, str) else args
                except (ValueError, TypeError):
                    parsed = {}
                calls.append({
                    "id": str(item.get("call_id", "")),
                    "name": str(item.get("name", "")),
                    "arguments": parsed if isinstance(parsed, dict) else {},
                })
        return "\n".join(texts), calls

    @staticmethod
    def _usage(data: dict[str, Any]) -> dict[str, int]:
        u = data.get("usage") or {}
        return {
            "prompt_tokens": int(u.get("input_tokens", 0) or 0),
            "completion_tokens": int(u.get("output_tokens", 0) or 0),
            "total_tokens": int(u.get("total_tokens", 0) or 0)
            or (int(u.get("input_tokens", 0) or 0) + int(u.get("output_tokens", 0) or 0)),
        }

    # --- 发送 ---
    def send(
        self,
        message: str,
        *,
        messages: list[dict[str, Any]] | None = None,
        tools: list[dict[str, Any]] | None = None,
    ) -> AdapterResult:
        """投递到 responses API。GatewayModelProvider 会传 messages/tools。"""
        if not self.available():
            return AdapterResult(ok=False, detail="Responses API 未配置（环境变量缺失）")

        base, key, model, extra_headers = self._config()
        instructions, items = self._to_responses_input(messages or [
            {"role": "user", "content": message},
        ])
        payload: dict[str, Any] = {
            "model": model,
            "input": items,
            "store": bool(self.store),
        }
        if instructions:
            payload["instructions"] = instructions
        rtools = self._to_responses_tools(tools)
        if rtools:
            payload["tools"] = rtools
        headers = {
            "Authorization": f"Bearer {key}",
            **extra_headers,
        }
        # 重试：transport 错误 + 瞬态网关错误（524/502/503/504/408）；
        # 认证/额度类 HTTP 错误不重试，避免放大问题。指数退避 0.5s/1s。
        data: dict[str, Any] | None = None
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                data = post_json(base + "/responses", payload, headers, self.timeout_s)
                break
            except ModelHTTPError as exc:
                last_error = exc
                if exc.status not in self.RETRYABLE_HTTP or attempt >= self.retries:
                    return AdapterResult(
                        ok=False,
                        detail=friendly_http_error(exc.status, exc.message),
                        meta={"http_status": exc.status, "attempts": attempt + 1},
                    )
            except ModelTransportError as exc:
                last_error = exc
                if attempt >= self.retries:
                    return AdapterResult(
                        ok=False,
                        detail=f"Responses API 传输失败：{exc}",
                        meta={"attempts": attempt + 1},
                    )
            time.sleep(retry_delay(last_error, attempt))
        if data is None:
            return AdapterResult(ok=False, detail=f"Responses API 请求失败：{last_error}")

        text, calls = self._from_responses_output(data)
        usage = self._usage(data)
        self.usage_stats["calls"] += 1
        for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
            self.usage_stats[k] += usage.get(k, 0)
        return AdapterResult(
            ok=True, text=text, tool_calls=calls,
            detail=f"responses/{model}",
            meta={"usage": usage, "response_id": data.get("id", ""),
                  "status": data.get("status", ""), "attempts": attempt + 1},
        )
