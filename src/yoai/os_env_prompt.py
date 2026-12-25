"""OS 与命令语言前置环境卡（2026-12-25）。

目的：让模型在**第一次生成命令或代码之前**就知道目标电脑的操作系统、shell 规则
与推荐指令写法，而不是靠执行失败后的报错再猜系统、反复试错。

实现：注册为 Core `HostStateRegistry` 的静态 provider（名称 ``os_env``）。
- 字符串在注册时算好并固定不变，fingerprint 恒定，只发一次状态事件；
- 经 Core `transient_system`（且 YoAi 默认开启 ``transient_at_tail``）注入到本次
  模型调用的尾部瞬态 system 块，**不写入持久化对话历史、不破坏前缀缓存**。
"""
from __future__ import annotations

import os
import sys
from typing import Any


def os_env_card(os_name: str | None = None, platform_name: str | None = None) -> str:
    """按目标 OS 生成简短、固定的环境状态与语言指引（纯函数，跨平台可测）。

    详细的 shell 语法规则与命令示例统一由 ``shell_run`` 工具 description 承担，
    状态卡只保留 OS 标识、默认命令语言与文件工具优先级，避免每轮重复注入同一份规则。
    """
    name = str(os_name if os_name is not None else os.name)
    plat = str(platform_name or sys.platform).lower()
    if name == "nt":
        return (
            "当前系统 Windows（非 Linux），用 PowerShell 语法；文件优先 file_list/file_read，新建用 file_create，"
            "命令规则见 shell_run。副作用工具缺关键参数先追问，禁自填默认值。"
        )
    label = "macOS" if ("darwin" in plat or "mac" in plat) else "Linux"
    return (
        f"当前系统 {label}（POSIX 路径用 /），用兼容语法；文件优先 file_list/file_read，新建用 file_create，"
        "规则见 shell_run。副作用工具缺关键参数先追问，禁自填默认值。"
    )


def install_os_env_provider(agent: Any) -> bool:
    """把固定 OS 环境卡注册到 AgentCore 的 host_state；失败返回 False 不影响主流程。"""
    try:
        core = getattr(agent, "core", None)
        reg = getattr(core, "host_state", None) if core is not None else None
        if reg is None or not hasattr(reg, "register"):
            return False
        card = os_env_card()
        reg.register("os_env", lambda: card, replace=True)
        return True
    except Exception:  # noqa: BLE001 - 环境卡属于增强提示，绝不阻断 Agent 构造
        return False
