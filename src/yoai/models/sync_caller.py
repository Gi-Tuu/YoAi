"""同步模型调用韧性层：给非编排路径（如电脑操作代理）复用供应商链与剩余预算。

主对话走 Core 的异步 ModelRouterProvider；电脑操作代理是同步循环，以前直接
新建一个固定 90s 的 OpenAICompatAdapter，既不吃 model_config.json 的
fallback_ids，也不能被任务剩余时间截断。这里提供最小可复用的同步入口：

- 按 ``ModelConfig.routing()['routes'][role]`` 顺序尝试供应商，失败自动切备用；
- 将任务 deadline（monotonic）传进适配器：单次超时/退避都按剩余预算裁剪；
- 返回/抛出都带结构化调用指标（供应商、尝试次数、耗时、是否触发预算），
  供调用方写进 trace，不包含任何密钥。
"""

from __future__ import annotations

import inspect
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable

from yoai.models.openai_compat_adapter import OpenAICompatAdapter

_log = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 90.0
MIN_PROVIDER_BUDGET_S = 1.0


class ModelCallError(RuntimeError):
    """所有候选供应商都失败（或时间预算耗尽）。``meta`` 是结构化调用指标。"""

    def __init__(self, message: str, meta: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.meta = dict(meta or {})


def _resolve_data_dir(data_dir: str | Path | None) -> Path:
    if data_dir:
        return Path(data_dir)
    env_dir = os.environ.get("YOAI_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    try:
        from yoai.agent import _default_data_dir
        return Path(_default_data_dir())
    except (ImportError, OSError, RuntimeError) as exc:
        _log.debug("resolve default data dir failed, using cwd/output: %s", exc)
        return Path.cwd() / "output"


def _provider_plan(data_dir: str | Path | None, role: str) -> list[dict[str, Any]]:
    """读取路由链；没有配置时返回空列表（调用方退回环境变量单供应商）。"""
    try:
        from yoai.model_config import ModelConfig
        payload = ModelConfig(_resolve_data_dir(data_dir)).routing()
    except (OSError, ValueError, TypeError, KeyError) as exc:  # 配置损坏时退回环境变量适配器
        _log.warning("routing config unreadable for role %s, fallback to env adapter: %s", role, exc)
        return []
    providers = {
        str(p.get("id", "")): p
        for p in (payload.get("providers") or [])
        if isinstance(p, dict) and p.get("id")
    }
    route = (payload.get("routes") or {}).get(role) or []
    return [providers[str(pid)] for pid in route if str(pid) in providers]


def _call_one(adapter: Any, messages: list[dict[str, Any]],
              deadline_monotonic: float | None) -> tuple[Any, float, float]:
    """调用单个适配器；只对声明支持 deadline_monotonic 的适配器传递预算。"""
    started = time.monotonic()
    send = adapter.send
    kwargs: dict[str, Any] = {"messages": messages}
    try:
        params = inspect.signature(send).parameters
        if "deadline_monotonic" in params:
            kwargs["deadline_monotonic"] = deadline_monotonic
    except (TypeError, ValueError):
        pass
    res = send("", **kwargs)
    return res, started, time.monotonic() - started


def call_chat_with_failover(
    messages: list[dict[str, Any]],
    *,
    deadline_monotonic: float | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_tokens: int = 3000,
    data_dir: str | Path | None = None,
    role: str = "main",
    adapter_factory: Callable[[dict[str, Any]], Any] | None = None,
    govern: bool = True,
) -> tuple[str, dict[str, Any]]:
    """同步调用聊天模型；成功返回 ``(text, meta)``，全部失败抛 ModelCallError。"""
    started_all = time.monotonic()
    attempts: list[dict[str, Any]] = []
    gov_stats: dict[str, Any] = {}
    last_error = ""

    def _remaining() -> float | None:
        if deadline_monotonic is None:
            return None
        return float(deadline_monotonic) - time.monotonic()

    def _fail_meta() -> dict[str, Any]:
        return {
            "ok": False,
            "source": "failover_sync",
            "role": role,
            "attempts": attempts,
            "providers_tried": len(attempts),
            "elapsed_ms": int(round((time.monotonic() - started_all) * 1000)),
            "call": attempts[-1] if attempts else {},
            "governance": gov_stats,
        }

    plan = _provider_plan(data_dir, role)
    candidates: list[tuple[str, dict[str, Any] | None]] = [
        (str(p.get("id") or "provider"), p) for p in plan
    ]
    if not candidates:
        candidates = [("env", None)]

    if govern:
        try:
            from yoai.context_governor import ContextGovernor
            model_hint = str(plan[0].get("model") or "") if plan else ""
            messages, gov_stats = ContextGovernor(model_name=model_hint).govern(messages)
        except Exception as exc:  # noqa: BLE001 - 治理失败不阻断调用
            _log.warning("context governor failed, sending messages ungovened: %s", exc, exc_info=True)
            gov_stats = {}

    for pid, provider in candidates:
        remaining = _remaining()
        if remaining is not None and remaining <= MIN_PROVIDER_BUDGET_S:
            last_error = last_error or "deadline exceeded"
            break
        adapter: Any = None
        model_name = ""
        try:
            if adapter_factory is not None:
                adapter = adapter_factory(provider or {})
            elif provider is not None:
                backend = str(provider.get("backend", "openai") or "openai").strip().lower()
                model_name = str(provider.get("model") or "")
                if backend == "responses":
                    from yoai.models.responses_adapter import ResponsesAdapter
                    adapter = ResponsesAdapter(
                        name=str(provider.get("name") or "Responses API"),
                        provider_config=provider,
                    )
                elif backend in ("", "openai"):
                    effective_timeout = float(timeout_s)
                    if remaining is not None:
                        effective_timeout = max(MIN_PROVIDER_BUDGET_S, min(effective_timeout, remaining))
                    retries = 1 if (remaining is None or remaining > 12.0) else 0
                    adapter = OpenAICompatAdapter(
                        name=str(provider.get("name") or "OpenAI 兼容网关"),
                        provider_config=provider,
                        timeout_s=effective_timeout,
                        max_tokens=max_tokens,
                        transport_retries=retries,
                    )
                else:
                    adapter = None
            else:
                effective_timeout = float(timeout_s)
                if remaining is not None:
                    effective_timeout = max(MIN_PROVIDER_BUDGET_S, min(effective_timeout, remaining))
                retries = 1 if (remaining is None or remaining > 12.0) else 0
                adapter = OpenAICompatAdapter(
                    timeout_s=effective_timeout,
                    max_tokens=max_tokens,
                    transport_retries=retries,
                )
                try:
                    model_name = str(adapter._config()[2] or "")  # noqa: SLF001 - 同包用途
                except (AttributeError, IndexError, TypeError, ValueError) as exc:
                    _log.debug("adapter model name unavailable for %s: %s", pid, exc)
                    model_name = ""
            if isinstance(adapter, OpenAICompatAdapter):
                adapter.stream = False   # 非流式，避免污染主对话 outbox
            if adapter is None or not adapter.available():
                last_error = "供应商不可用或配置不完整"
                continue
        except Exception as exc:  # noqa: BLE001 - 单个坏供应商不影响后续
            _log.warning("provider %s init failed, trying next: %s", pid, exc, exc_info=True)
            last_error = f"初始化失败：{type(exc).__name__}: {exc}"
            continue

        elapsed_s = 0.0
        try:
            res, _t0, elapsed_s = _call_one(adapter, messages, deadline_monotonic)
        except Exception as exc:  # noqa: BLE001 - 适配器约定不抛，但兜底
            _log.warning("provider %s call raised %s: %s", pid, type(exc).__name__, exc, exc_info=True)
            last_error = f"{type(exc).__name__}: {exc}"
            attempts.append({
                "provider": pid, "model": model_name, "ok": False,
                "status": "exception", "elapsed_ms": int(round(elapsed_s * 1000)),
                "attempts": 0, "error": last_error[:200],
            })
            continue

        call_meta = {}
        if isinstance(getattr(res, "meta", None), dict):
            cm = res.meta.get("call")
            if isinstance(cm, dict):
                call_meta = dict(cm)
        attempt_rec = {
            "provider": pid,
            "model": model_name or (str(provider.get("model") or "") if provider else ""),
            "ok": bool(res.ok),
            "status": str(getattr(adapter, "last_status", "") or call_meta.get("status") or ""),
            "elapsed_ms": int(round(elapsed_s * 1000)),
            "attempts": int(call_meta.get("attempts", 0) or 0),
            "timeout_s": call_meta.get("timeout_s"),
            "ttft_ms": call_meta.get("ttft_ms"),
            "deadline_hit": bool(call_meta.get("deadline_hit")),
            "error": "" if res.ok else str(res.detail or "")[:200],
        }
        attempts.append(attempt_rec)
        if res.ok:
            meta = {
                "ok": True,
                "source": "failover_sync",
                "role": role,
                "provider": pid,
                "model": attempt_rec["model"],
                "elapsed_ms": int(round((time.monotonic() - started_all) * 1000)),
                "providers_tried": len(attempts),
                "attempts": attempts,
                "call": {**call_meta, **attempt_rec},
                "governance": gov_stats,
            }
            return str(res.text or ""), meta
        last_error = str(res.detail or "模型调用失败")

    remaining = _remaining()
    if deadline_monotonic is not None and (remaining is None or remaining <= 0 or not attempts):
        message = "模型调用超时：剩余时间预算不足"
        if last_error and last_error not in message:
            message += f"（{last_error[:160]}）"
    else:
        message = f"模型调用失败：{last_error or '未知错误'}"
    raise ModelCallError(message, _fail_meta())