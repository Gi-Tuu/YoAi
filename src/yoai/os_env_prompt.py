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
    """按目标 OS 生成简短、固定的命令/代码编写规范文本（纯函数，跨平台可测）。"""
    name = str(os_name if os_name is not None else os.name)
    plat = str(platform_name or sys.platform).lower()
    if name == "nt":
        return (
            "当前运行系统：Windows（路径可用反斜杠 C:\\... 或正斜杠，注意区分工作区沙箱路径）。"
            "执行命令语言与规则：shell_run 不经 shell（shell=False 直接按 argv 启动 exe），"
            "不支持裸管道 |、重定向 >、&&、;；ls / dir / pwd / cat 只是 PowerShell 别名，"
            "不能作为独立程序直接调用（禁止写 ls -la）。查看目录或读文件优先用免审批的 "
            "file_list / file_read；确需命令行时用 cmd /c dir 或 "
            'powershell -NoProfile -Command "Get-ChildItem -Force" 或 python script.py。'
            "编写脚本、测试或自动化代码时默认采用 Windows 兼容语法（PowerShell/cmd/Python），"
            "不要默认写 Linux bash 命令。"
        )
    label = "macOS" if ("darwin" in plat or "mac" in plat) else "Linux"
    return (
        f"当前运行系统：{label}（POSIX 环境，路径用 /）。"
        "执行命令语言与规则：shell_run 不经 shell（shell=False 直接启动程序，"
        "不解释裸管道 |、重定向 >、&&），需要 shell 语法时显式用 sh -c \"...\"；"
        "查看目录或读文件优先用免审批的 file_list / file_read。"
        f"编写脚本与自动化代码时默认使用 {label} 兼容命令与路径。"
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
