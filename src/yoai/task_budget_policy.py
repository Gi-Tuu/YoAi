"""单次任务预算与防死循环策略（2026-12-27，纯标准库，可单测）。

默认语义（用户拍板方案）：
- 长任务不限预算（``task_budget_unlimited=True``，默认）：不再因累计 token 或工具/模型
  调用次数耗尽触发 Core ``BudgetExceeded`` 硬熔断；``Core.loop.budget`` 保持 ``None``。
- 超预算只给 UI 软提醒（``task_budget_soft_limit``，默认 20 万累计 token）：提醒只发给
  前端横幅展示，绝不注入模型上下文（避免模型看到提醒后主动草草收尾）。
- 防死循环保险丝（``task_loop_guard_enabled``，连续 ``task_loop_guard_max_repeat`` 次
  相同工具+相同参数）：只拦原地打转，不卡正常推进的长任务。

兼容：显式环境变量 ``YOAI_TASK_BUDGET_TOKENS`` / ``YOAI_TASK_MAX_TOOL_CALLS`` /
``YOAI_TASK_MAX_MODEL_CALLS`` 任一被设置时优先于用户配置（保留旧 CI / 脚本行为）。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from yoai.user_config import UserConfig

DEFAULT_SOFT_LIMIT_TOKENS = 200_000
DEFAULT_HARD_MAX_TOKENS = 200_000
DEFAULT_HARD_MAX_TOOL_CALLS = 80
DEFAULT_HARD_MAX_MODEL_CALLS = 60
DEFAULT_LOOP_GUARD_MAX_REPEAT = 6

DEFAULT_POLICY: dict[str, Any] = {
    "task_budget_unlimited": True,
    "task_budget_soft_limit": DEFAULT_SOFT_LIMIT_TOKENS,
    "task_loop_guard_enabled": True,
    "task_loop_guard_max_repeat": DEFAULT_LOOP_GUARD_MAX_REPEAT,
    "task_hard_max_tokens": DEFAULT_HARD_MAX_TOKENS,
    "task_hard_max_tool_calls": DEFAULT_HARD_MAX_TOOL_CALLS,
    "task_hard_max_model_calls": DEFAULT_HARD_MAX_MODEL_CALLS,
}

_ENV_BUDGET_KEYS = (
    "YOAI_TASK_BUDGET_TOKENS",
    "YOAI_TASK_MAX_TOOL_CALLS",
    "YOAI_TASK_MAX_MODEL_CALLS",
)

_TRUE_STRS = frozenset({"1", "true", "yes", "on", "y"})
_FALSE_STRS = frozenset({"0", "false", "no", "off", "n", ""})


def _as_bool(val: Any, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)) and val in (0, 1):
        return bool(val)
    if isinstance(val, str):
        s = val.strip().lower()
        if s in _TRUE_STRS:
            return True
        if s in _FALSE_STRS:
            return False
    return default


def _as_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        if isinstance(val, bool):
            return default
        n = int(str(val).strip())
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def normalize_policy(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """把任意原始配置合并默认值并做类型/范围钳制（只输出白名单键）。"""
    src = raw if isinstance(raw, Mapping) else {}
    out: dict[str, Any] = {
        "task_budget_unlimited": _as_bool(
            src.get("task_budget_unlimited"), bool(DEFAULT_POLICY["task_budget_unlimited"])),
        "task_budget_soft_limit": _as_int(
            src.get("task_budget_soft_limit"), DEFAULT_SOFT_LIMIT_TOKENS, 0, 1_000_000_000),
        "task_loop_guard_enabled": _as_bool(
            src.get("task_loop_guard_enabled"), True),
        "task_loop_guard_max_repeat": _as_int(
            src.get("task_loop_guard_max_repeat"), DEFAULT_LOOP_GUARD_MAX_REPEAT, 2, 500),
        "task_hard_max_tokens": _as_int(
            src.get("task_hard_max_tokens"), DEFAULT_HARD_MAX_TOKENS, 0, 1_000_000_000),
        "task_hard_max_tool_calls": _as_int(
            src.get("task_hard_max_tool_calls"), DEFAULT_HARD_MAX_TOOL_CALLS, 0, 1_000_000),
        "task_hard_max_model_calls": _as_int(
            src.get("task_hard_max_model_calls"), DEFAULT_HARD_MAX_MODEL_CALLS, 0, 1_000_000),
    }
    return out


def load_policy(data_dir: Path | str | None) -> dict[str, Any]:
    """读取生效策略（config.json 缺字段时用默认值）。"""
    if data_dir is None:
        return dict(DEFAULT_POLICY)
    try:
        raw = UserConfig(data_dir).load()
    except Exception:  # noqa: BLE001 - 配置读取失败回落默认，不阻断任务
        raw = {}
    return normalize_policy(raw)


def save_policy_patch(data_dir: Path | str, patch: Mapping[str, Any] | None) -> dict[str, Any]:
    """白名单合并并持久化策略，返回保存后的完整策略。"""
    current = load_policy(data_dir)
    if isinstance(patch, Mapping):
        for k in DEFAULT_POLICY:
            if k in patch:
                current[k] = patch[k]
    merged = normalize_policy(current)
    UserConfig(data_dir).save(merged)
    return merged


def _env_int(environ: Mapping[str, str], name: str, default: int) -> int:
    try:
        return max(0, int(str(environ.get(name, str(default))).strip()))
    except ValueError:
        return default


def build_hard_budget(data_dir: Path | str | None,
                      environ: Mapping[str, str] | None = None):
    """构造传给 Core 的硬预算 ``Budget``；不限硬停时返回 ``None``。"""
    env = os.environ if environ is None else environ
    if any(str(env.get(k, "")).strip() != "" for k in _ENV_BUDGET_KEYS):
        from yai_core.kernel.budget import Budget
        mt = _env_int(env, "YOAI_TASK_BUDGET_TOKENS", DEFAULT_HARD_MAX_TOKENS)
        mtc = _env_int(env, "YOAI_TASK_MAX_TOOL_CALLS", DEFAULT_HARD_MAX_TOOL_CALLS)
        mmc = _env_int(env, "YOAI_TASK_MAX_MODEL_CALLS", DEFAULT_HARD_MAX_MODEL_CALLS)
        if not (mt or mtc or mmc):
            return None
        return Budget(max_model_calls=mmc or None,
                      max_tool_calls=mtc or None,
                      max_tokens=mt or None)

    policy = load_policy(data_dir)
    if policy["task_budget_unlimited"]:
        return None

    from yai_core.kernel.budget import Budget
    mt = int(policy["task_hard_max_tokens"])
    mtc = int(policy["task_hard_max_tool_calls"])
    mmc = int(policy["task_hard_max_model_calls"])
    if not (mt or mtc or mmc):
        return None
    return Budget(max_model_calls=mmc or None,
                  max_tool_calls=mtc or None,
                  max_tokens=mt or None)


def apply_budget_to_agent(agent: Any, data_dir: Path | str | None) -> Any:
    """把当前硬预算策略热应用到已存在的 agent（Core 每次顶层 astream 开始时读取 ``loop.budget``）。

    返回应用的 ``Budget`` 或 ``None``，便于测试与诊断。绝不抛异常影响对话。
    """
    b = build_hard_budget(data_dir)
    try:
        core = getattr(agent, "core", agent)
        if core is None:
            return b
        try:
            core.budget = b
        except Exception:  # noqa: BLE001
            pass
        loop = getattr(core, "_loop", None)
        if loop is not None:
            try:
                loop.budget = b
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    return b


def loop_guard_config(data_dir: Path | str | None) -> tuple[bool, int]:
    """返回 ``(是否开启防死循环, 连续相同调用触发阈值)``。"""
    p = load_policy(data_dir)
    return bool(p["task_loop_guard_enabled"]), int(p["task_loop_guard_max_repeat"])
