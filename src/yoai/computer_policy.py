"""电脑操控用户偏好（焦点模式与视觉决策模式，纯标准库，可单测）。

存储位置：``UserConfig(data_dir)`` 对应的 ``config.json``，仅写白名单字段：
- ``computer_focus_mode``：``auto``（免焦点优先，默认）/ ``strict``（严格免打扰）/ ``foreground``（传统前台）。
- ``computer_vision_mode``：``auto``（快速优先+自动深思兜底，默认）/ ``fast``（全关思考极速）/ ``thinking``（深思优先）。

优先级与即时生效语义：
- 界面保存 → 写 ``config.json`` 并清除进程内对应环境变量覆盖 → 下一次工具调用立即生效，无需重启。
- 外部脚本/启动环境显式设置 ``YOAI_COMPUTER_FOCUS_MODE`` / ``YOAI_COMPUTER_VISION_MODE``
  时优先于 ``config.json``（保留基准 A/B 与 CI 覆盖能力，``load_computer_policy`` 返回实际生效值）。
- 主对话 Agent 经 ``computer_task_specs`` 调用 ``computer_task`` 时强制采用本策略的 ``focus_mode``
  （用户界面开关优先于模型自选参数）；Python 代码直调 ``computer_task(..., focus_mode=...)`` 保留参数语义。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from yoai.user_config import UserConfig

FOCUS_MODES: tuple[str, ...] = ("auto", "strict", "foreground")
VISION_MODES: tuple[str, ...] = ("auto", "fast", "thinking")

FOCUS_ENV = "YOAI_COMPUTER_FOCUS_MODE"
VISION_ENV = "YOAI_COMPUTER_VISION_MODE"

DEFAULT_POLICY: dict[str, str] = {
    "computer_focus_mode": "auto",
    "computer_vision_mode": "auto",
}


def _valid_choice(value: Any, allowed: tuple[str, ...], fallback: str) -> str:
    s = str(value or "").strip().lower()
    return s if s in allowed else fallback


def resolve_data_dir(data_dir: str | Path | None = None) -> Path:
    """解析用户配置目录：显式参数 > YOAI_DATA_DIR > 安装版默认 AppData 目录。"""
    if data_dir is not None and str(data_dir).strip():
        return Path(data_dir)
    env = os.environ.get("YOAI_DATA_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    appdata = os.environ.get("APPDATA", "").strip()
    base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
    return base / "com.yoai.desktop" / "data"


def normalize_policy(raw: Mapping[str, Any] | None) -> dict[str, str]:
    """合并默认值并做枚举白名单钳制，只输出白名单键。"""
    src = raw if isinstance(raw, Mapping) else {}
    return {
        "computer_focus_mode": _valid_choice(
            src.get("computer_focus_mode"), FOCUS_MODES, DEFAULT_POLICY["computer_focus_mode"]),
        "computer_vision_mode": _valid_choice(
            src.get("computer_vision_mode"), VISION_MODES, DEFAULT_POLICY["computer_vision_mode"]),
    }


def load_computer_policy(data_dir: str | Path | None = None) -> dict[str, str]:
    """读取当前实际生效的电脑操控策略（config.json 叠加环境变量显式覆盖）。"""
    path = resolve_data_dir(data_dir)
    raw: dict[str, Any] = {}
    try:
        raw = UserConfig(path).load()
    except Exception:  # noqa: BLE001 - 读取失败不阻断工具调用
        raw = {}
    # 仅取本模块管理的两个键，避免整份 config 混入无关字段。
    policy = normalize_policy({k: raw.get(k) for k in DEFAULT_POLICY if k in raw})
    env_focus = os.environ.get(FOCUS_ENV, "").strip().lower()
    if env_focus in FOCUS_MODES:
        policy["computer_focus_mode"] = env_focus
    env_vision = os.environ.get(VISION_ENV, "").strip().lower()
    if env_vision in VISION_MODES:
        policy["computer_vision_mode"] = env_vision
    return policy


def save_computer_policy_patch(data_dir: str | Path | None,
                               patch: Mapping[str, Any] | None) -> dict[str, str]:
    """持久化用户修改并立即在当前进程生效，返回保存后实际生效的策略。"""
    clean_patch: dict[str, str] = {}
    if isinstance(patch, Mapping):
        if "computer_focus_mode" in patch:
            clean_patch["computer_focus_mode"] = _valid_choice(
                patch.get("computer_focus_mode"), FOCUS_MODES, DEFAULT_POLICY["computer_focus_mode"])
        if "computer_vision_mode" in patch:
            clean_patch["computer_vision_mode"] = _valid_choice(
                patch.get("computer_vision_mode"), VISION_MODES, DEFAULT_POLICY["computer_vision_mode"])
    path = resolve_data_dir(data_dir)
    if clean_patch:
        UserConfig(path).save(clean_patch)
        # 界面显式保存对应项后，清除进程内旧环境变量覆盖，让新配置立即生效。
        if "computer_focus_mode" in clean_patch:
            os.environ.pop(FOCUS_ENV, None)
        if "computer_vision_mode" in clean_patch:
            os.environ.pop(VISION_ENV, None)
    return load_computer_policy(path)
