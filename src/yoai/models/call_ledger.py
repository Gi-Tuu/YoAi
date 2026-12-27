"""逐次模型调用账本（2026-12-24，阶段 0 观测改造）。

解决三类旧口径失真：
1. provider.total_usage 是跨会话/跨后台任务共享的实例计数器，用前后差值算单轮 token 会串账；
2. stall 重试、模型 HTTP 重试、旁路补标签（evidence_classify）、压缩（compaction）与护栏追问
   各自走了不同记账路径，model_calls 数与真实发出的请求对不上；
3. cached_tokens / reasoning_tokens 在组装 TokenUsage 时被丢弃，且区分不了“未上报”与“0 命中”。

设计：
- contextvars 传递 run_id / session_id / purpose / model_role / provider_id；后台 asyncio task
  必须显式覆盖 run_id（默认会拷贝父上下文），见 purpose_scope(..., run_id=None)。
- 每次真实出站（GatewayModelProvider._ask_once）写一条记录：
  内存环形缓冲（供按 run_id 实时聚合）+ 可选 JSONL 持久化（runs/model_calls.jsonl）。
- 纯观测、零调用行为改动；账本异常绝不反噬模型调用。
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterator

current_run_id: ContextVar[str | None] = ContextVar("yoai_ledger_run_id", default=None)
current_session_id: ContextVar[str | None] = ContextVar("yoai_ledger_session_id", default=None)
current_purpose: ContextVar[str] = ContextVar("yoai_ledger_purpose", default="main_loop")
current_model_role: ContextVar[str] = ContextVar("yoai_ledger_model_role", default="main")
current_provider_id: ContextVar[str] = ContextVar("yoai_ledger_provider_id", default="")
current_ledger_path: ContextVar[Path | None] = ContextVar("yoai_ledger_path", default=None)

_UNSET = object()
_MAX_MEMORY_RECORDS = 5000
_LOCK = threading.RLock()
_RECENT_CALLS: list[dict[str, Any]] = []
_LISTENERS: set[Any] = set()

_ENV_OFF = frozenset({"0", "off", "false", "no", "disable", "disabled"})


def call_ledger_enabled() -> bool:
    return os.environ.get("YOAI_CALL_LEDGER", "1").strip().lower() not in _ENV_OFF


def resolve_purpose() -> tuple[str, str]:
    """返回 (purpose, model_role)：主循环内若处于 compaction/subagent/vision 角色，purpose 取角色名。"""
    purpose = str(current_purpose.get() or "main_loop")
    role = str(current_model_role.get() or "main")
    if purpose == "main_loop" and role in ("compaction", "subagent", "vision"):
        purpose = role
    return purpose, role


@contextlib.contextmanager
def purpose_scope(
    purpose: str,
    *,
    role: str | None = None,
    run_id: Any = _UNSET,
    session_id: Any = _UNSET,
) -> Iterator[None]:
    """在 with 块内覆盖调用归属标签，退出时恢复原值。"""
    tokens = [current_purpose.set(str(purpose))]
    vars_to_reset = [current_purpose]
    if role is not None:
        tokens.append(current_model_role.set(str(role)))
        vars_to_reset.append(current_model_role)
    if run_id is not _UNSET:
        tokens.append(current_run_id.set(run_id))
        vars_to_reset.append(current_run_id)
    if session_id is not _UNSET:
        tokens.append(current_session_id.set(session_id))
        vars_to_reset.append(current_session_id)
    try:
        yield
    finally:
        for var, token in zip(reversed(vars_to_reset), reversed(tokens)):
            try:
                var.reset(token)
            except Exception:  # noqa: BLE001 - 跨上下文 reset 不致命
                pass


def resolve_ledger_file(provider: Any = None) -> Path | None:
    """解析落盘位置：显式 contextvar > provider.ledger_path > YOAI_DATA_DIR；都没有则只记内存。"""
    if not call_ledger_enabled():
        return None
    ctx_path = current_ledger_path.get()
    if ctx_path is not None:
        return Path(ctx_path)
    attr = getattr(provider, "ledger_path", None) if provider is not None else None
    if attr:
        return Path(attr)
    env_dir = os.environ.get("YOAI_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir) / "runs" / "model_calls.jsonl"
    return None


def add_call_listener(fn: Any) -> None:
    """注册模型调用账本监听器（每次 ``record_call`` 后在锁外回调 ``fn(row)``）。"""
    with _LOCK:
        _LISTENERS.add(fn)


def remove_call_listener(fn: Any) -> None:
    """注销监听器（幂等）。"""
    with _LOCK:
        _LISTENERS.discard(fn)


def record_call(record: dict[str, Any], *, path: Path | None = None) -> dict[str, Any]:
    """记录一次真实模型请求（先写内存环形缓冲，再尝试追加 JSONL；任何 IO 错误吞掉）。"""
    row = dict(record)
    row.setdefault("at", time.time())
    row.setdefault("ts", time.strftime("%Y-%m-%dT%H:%M:%S"))
    with _LOCK:
        _RECENT_CALLS.append(row)
        overflow = len(_RECENT_CALLS) - _MAX_MEMORY_RECORDS
        if overflow > 0:
            del _RECENT_CALLS[:overflow]
        if path is not None and call_ledger_enabled():
            try:
                p = Path(path)
                p.parent.mkdir(parents=True, exist_ok=True)
                with open(p, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            except OSError:
                pass
        listeners = list(_LISTENERS)
    # 监听器在锁外执行且逐个吞异常，绝不反噬模型调用或账本写入。
    for fn in listeners:
        try:
            fn(row)
        except Exception:  # noqa: BLE001
            pass
    return row


def summarize_run_calls(run_id: str) -> dict[str, Any]:
    """按 run_id 聚合内存账本中的真实调用（与 provider 实例无关，不怕共享计数器串账）。"""
    rid = str(run_id or "")
    if not rid:
        return _empty_summary()
    with _LOCK:
        rows = [r for r in _RECENT_CALLS if r.get("run_id") == rid]
    prompt = sum(int(r.get("prompt_tokens", 0) or 0) for r in rows)
    completion = sum(int(r.get("completion_tokens", 0) or 0) for r in rows)
    total = sum(int(r.get("total_tokens", 0) or 0) for r in rows)
    cached_rows = [int(r.get("cached_tokens") or 0) for r in rows if r.get("cached_reported")]
    reasoning_rows = [int(r.get("reasoning_tokens") or 0) for r in rows if r.get("reasoning_reported")]
    by_purpose: dict[str, dict[str, int]] = {}
    for r in rows:
        p = str(r.get("purpose") or "main_loop")
        bucket = by_purpose.setdefault(p, {"calls": 0, "prompt_tokens": 0})
        bucket["calls"] += 1
        bucket["prompt_tokens"] += int(r.get("prompt_tokens", 0) or 0)
    http_attempts = sum(max(1, int(r.get("attempts", 1) or 1)) for r in rows)
    return {
        "calls": len(rows),
        "ok_calls": sum(1 for r in rows if r.get("ok")),
        "failed_calls": sum(1 for r in rows if not r.get("ok")),
        "http_attempts": http_attempts,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "cached_reported": bool(cached_rows),
        "cached_tokens": (sum(cached_rows) if cached_rows else None),
        "reasoning_reported": bool(reasoning_rows),
        "reasoning_tokens": (sum(reasoning_rows) if reasoning_rows else None),
        "by_purpose": by_purpose,
    }


def _empty_summary() -> dict[str, Any]:
    return {
        "calls": 0, "ok_calls": 0, "failed_calls": 0, "http_attempts": 0,
        "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
        "cached_reported": False, "cached_tokens": None,
        "reasoning_reported": False, "reasoning_tokens": None,
        "by_purpose": {},
    }


def clear_memory_ledger() -> None:
    """仅测试用：清空进程内内存账本。"""
    with _LOCK:
        _RECENT_CALLS.clear()


def extract_usage_details(raw_usage: Any) -> dict[str, Any]:
    """从原始 usage dict 提取 token 与缓存/思考上报标记（兼容 OpenAI 与 DeepSeek 字段）。"""
    if not isinstance(raw_usage, dict):
        return {
            "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
            "cached_tokens": None, "cached_reported": False,
            "reasoning_tokens": None, "reasoning_reported": False,
        }
    p_tok = int(raw_usage.get("prompt_tokens") or 0)
    c_tok = int(raw_usage.get("completion_tokens") or 0)
    t_tok = int(raw_usage.get("total_tokens") or (p_tok + c_tok))

    details = raw_usage.get("prompt_tokens_details")
    if "cached_reported" in raw_usage:
        cached_reported = bool(raw_usage["cached_reported"])
    else:
        cached_reported = bool(
            raw_usage.get("cached_tokens") is not None
            or raw_usage.get("prompt_cache_hit_tokens") is not None
            or (isinstance(details, dict) and details.get("cached_tokens") is not None)
        )
    cached_val: int | None = None
    if cached_reported:
        if raw_usage.get("cached_tokens") is not None:
            cached_val = int(raw_usage.get("cached_tokens") or 0)
        elif isinstance(details, dict) and details.get("cached_tokens") is not None:
            cached_val = int(details.get("cached_tokens") or 0)
        else:
            cached_val = int(raw_usage.get("prompt_cache_hit_tokens") or 0)

    comp_details = raw_usage.get("completion_tokens_details")
    if "reasoning_reported" in raw_usage:
        reasoning_reported = bool(raw_usage["reasoning_reported"])
    else:
        reasoning_reported = bool(
            raw_usage.get("reasoning_tokens") is not None
            or (isinstance(comp_details, dict) and comp_details.get("reasoning_tokens") is not None)
        )
    reasoning_val: int | None = None
    if reasoning_reported:
        if raw_usage.get("reasoning_tokens") is not None:
            reasoning_val = int(raw_usage.get("reasoning_tokens") or 0)
        else:
            reasoning_val = int(comp_details.get("reasoning_tokens") or 0)  # type: ignore[union-attr]

    return {
        "prompt_tokens": p_tok, "completion_tokens": c_tok, "total_tokens": t_tok,
        "cached_tokens": cached_val, "cached_reported": cached_reported,
        "reasoning_tokens": reasoning_val, "reasoning_reported": reasoning_reported,
    }
