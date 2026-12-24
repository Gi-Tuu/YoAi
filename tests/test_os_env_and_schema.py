"""OS 前置环境卡 + 首轮工具 schema 精简测试（2026-12-25）。"""
from __future__ import annotations

import json

from yai_core import ScriptedModel
from yai_core.types import ModelResponse

from yoai.agent import YoAiAgent
from yoai.os_env_prompt import install_os_env_provider, os_env_card
from yoai.tool_router import TASK_COORD_TOOLS, route_tool_names
from yoai.tools_shell import shell_tool_specs


def test_os_env_card_windows_vs_posix() -> None:
    # 状态卡保持精简（<=130 字符），只放 OS 与语言习惯信号；详细规则契约由 shell_run description 保证
    win = os_env_card("nt", "win32")
    assert len(win) <= 130
    assert "Windows" in win and "非 Linux" in win and "PowerShell" in win
    assert "file_list" in win and "shell_run" in win

    mac = os_env_card("posix", "darwin")
    assert len(mac) <= 130 and "macOS" in mac and "file_list" in mac
    lin = os_env_card("posix", "linux")
    assert len(lin) <= 130 and "Linux" in lin and "POSIX" in lin


import pytest


@pytest.mark.asyncio
async def test_os_env_provider_registered_and_stable(tmp_path) -> None:
    agent = YoAiAgent(
        ScriptedModel([ModelResponse(content="ok")]),
        data_dir=tmp_path, builtin_tools=True,
    )
    assert install_os_env_provider(agent) is True  # 幂等重复注册不报错
    assert "os_env" in agent.core.host_state.names()

    body1, info1 = await agent.core.host_state.render()
    body2, info2 = await agent.core.host_state.render()
    assert body1 == body2 and body1
    assert info1 and info2 and info1["fingerprint"] == info2["fingerprint"]
    # 瞬态机制不写入对话历史
    hist_texts = [str(getattr(m, "content", "")) for m in agent.core.memory.history()]
    assert all(body1 not in t for t in hist_texts)


def test_shell_run_schema_exposes_os_rules_and_param_examples(tmp_path, monkeypatch) -> None:
    import yoai.tools_shell as ts

    monkeypatch.setattr(ts.os, "name", "nt")
    spec = shell_tool_specs(tmp_path)[0]
    assert "Windows" in spec.description
    assert "file_list" in spec.description
    # os_env 状态卡不再重复承载详细规则后，详细禁令必须完整留在 shell_run 顶层描述中
    assert "ls" in spec.description and "管道" in spec.description
    cmd_schema = spec.llm_schema()["function"]["parameters"]["properties"]["command"]
    desc = cmd_schema.get("description") or ""
    assert "cmd /c dir" in desc and "Get-ChildItem" in desc
    assert len(desc) < 220  # 参数描述精简有效，不撑爆 schema

    _p_desc, p_cmd_desc = ts._model_visible_shell_texts(is_nt=False)
    assert "sh -c" in p_cmd_desc


def test_task_coord_tools_keep_memory_gate_interceptable(tmp_path) -> None:
    # 安全契约：写记忆工具保持可见，记忆门禁拦截时返回规范拒绝原因而非“工具不存在”
    assert "memory_query" in TASK_COORD_TOOLS
    assert "remember_fact" in TASK_COORD_TOOLS
    assert "remember_event" in TASK_COORD_TOOLS

    agent = YoAiAgent(
        ScriptedModel([ModelResponse(content="ok")]),
        data_dir=tmp_path, builtin_tools=True,
    )
    plain_names = route_tool_names(agent, "搜一下蜜雪冰城主题曲叫什么")
    assert "memory_query" in plain_names and "remember_fact" in plain_names


def test_weak_match_fallback_ignores_generic_tokens(tmp_path) -> None:
    """首轮预载不受“文件/命令/查看”通用词污染，同时保留领域词弱匹配召回。"""
    def names_for(text: str) -> set[str]:
        agent = YoAiAgent(
            ScriptedModel([ModelResponse(content="ok")]),
            data_dir=tmp_path, builtin_tools=True,
        )
        return route_tool_names(agent, text)

    shell_names = names_for("请用 shell_run 工具执行只读命令 ls 查看当前工作区目录里有哪些文件")
    assert "shell_run" in shell_names and "file_list" in shell_names
    assert "lsp" not in shell_names
    assert "blender_inspect" not in shell_names
    assert "spawn_agent" not in shell_names

    fetch_names = names_for("帮我抓一下这篇博客的正文内容")
    assert "web_fetch" in fetch_names
