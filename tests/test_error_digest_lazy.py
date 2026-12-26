"""错误高密度摘要与透明按需装载单测（离线）。"""
from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path

import pytest

from yai_core import ScriptedModel

from yoai.error_digest import compact_error_text
from yoai.lazy_executor import install_lazy_executor


def test_short_error_passthrough():
    s = "错误：未获得用户批准，操作未执行。"
    assert compact_error_text("file_write", s) == s


def test_429_ip_rate_limit_distinguished_from_quota(tmp_path):
    raw = '网关服务错误（429）：{"error":{"message":"Too many requests from this IP. ip_rate_limit_exceeded","type":"rate_limit_error","code":"ip_rate_limit_exceeded"}}' + "x" * 400
    out = compact_error_text("web_search", raw, session_id="s1", data_dir=tmp_path)
    assert "IP 级限流" in out and "换 key 无效" in out
    assert len(out) < 280
    assert "read_tool_output" in out


def test_model_maintenance_503_classified(tmp_path):
    raw = '网关服务错误（503）：{"error":{"message":"This model is undergoing maintenance. Please try again later. (request id: abc)","type":"server_error","code":"model_maintenance"}}'
    out = compact_error_text("web_search", raw, session_id="s1", data_dir=tmp_path)
    assert "维护" in out and "model_maintenance" in out and "网关服务错误" not in out
    assert len(out) < 300


def test_traceback_extracts_exception_and_location(tmp_path):
    raw = (
        "Traceback (most recent call last):\n"
        + "".join(f'  File "C:\\pkg\\mod{i}.py", line {10+i}, in f\n    f()\n' for i in range(8))
        + "KeyError: 'project_id'"
    )
    out = compact_error_text("proj_query", raw, session_id="s1", data_dir=tmp_path, force=True)
    assert "KeyError: 'project_id'" in out and "mod7.py:17" in out
    assert len(out) < 320


def test_handle_readback_roundtrip(tmp_path):
    from yoai.tool_output_store import read_tool_output_slice
    raw = "ValueError: bad config " + ("detail line " * 120)
    out = compact_error_text("x_tool", raw, session_id="abc", data_dir=tmp_path, force=True)
    import re
    m = re.search(r'handle="([0-9a-f_]+)"', out)
    assert m, out
    back = read_tool_output_slice(m.group(1), "abc", 0, 4000, data_dir=tmp_path)
    content = back.get("content") or back.get("text") or str(back)
    assert "ValueError: bad config" in content


class _ScriptedSubclass(ScriptedModel):
    """子类化避免 agent.py 对裸 ScriptedModel 的路由豁免（模拟真实模型走 V2）。"""


def test_lazy_executor_loads_hidden_and_keeps_ui_full_error(tmp_path, monkeypatch):
    from yai_core import ScriptedModel
    from yai_core.types import ModelResponse, ToolSpec
    from yoai.agent import YoAiAgent

    monkeypatch.delenv("YOAI_TOOL_FILTER", raising=False)
    agent = YoAiAgent(
        _ScriptedSubclass([ModelResponse(content="ok")]),
        data_dir=tmp_path, builtin_tools=True,
    )
    calls = []

    def hidden_tool(x: int = 1) -> str:
        """内部测试隐藏工具"""
        calls.append(x)
        if x == 13:
            raise RuntimeError("boom detail " + "stack context " * 80)
        return f"ok {x}"

    spec = ToolSpec(name="my_hidden_tool", description="内部测试隐藏工具", input_schema={"type":"object","properties":{"x":{"type":"integer"}}}, handler=hidden_tool)
    agent._all_tool_specs.append(spec)
    agent._apply_tool_filter("hi")
    assert not agent.core.registry.has("my_hidden_tool")

    # 1) 透明装载 + 执行成功
    ev, ok, text = asyncio.run(agent.core.executor.execute("my_hidden_tool", {"x": 3}))
    assert ok and "ok 3" in text and calls == [3]
    assert agent.core.registry.has("my_hidden_tool")
    assert "my_hidden_tool" in agent._route_used_tools

    # 2) 失败压缩返回模型，但 tool_events 仍保留原始详细错误供 UI 展示
    ev2, ok2, text2 = asyncio.run(agent.core.executor.execute("my_hidden_tool", {"x": 13}))
    assert not ok2
    assert len(text2) < 450 and "RuntimeError" in text2
    ui_raw = str([getattr(e, "data", getattr(e, "payload", e.__dict__)) for e in ev2])
    assert "stack context stack context" in ui_raw


def test_soft_error_return_also_compressed(tmp_path):
    import json
    from yai_core.types import ModelResponse, ToolSpec
    from yoai.agent import YoAiAgent

    agent = YoAiAgent(
        _ScriptedSubclass([ModelResponse(content="ok")]),
        data_dir=tmp_path, builtin_tools=True,
    )
    def soft_fail():
        # 返回长 JSON 软失败（不抛异常，Core ok=True）
        return json.dumps({"ok": False, "error": "HTTP 429 ip_rate_limit_exceeded " + "detail " * 60}, ensure_ascii=False)

    agent._all_tool_specs.append(ToolSpec(name="soft_fail_tool", description="软失败", input_schema={"type": "object", "properties": {}}, handler=soft_fail))
    agent._apply_tool_filter("hi")
    _ev, ok, text = asyncio.run(agent.core.executor.execute("soft_fail_tool", {}))
    assert "IP 级限流" in text and "read_tool_output" in text
    assert len(text) < 320


def test_lazy_executor_respects_never_preload_and_filters(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_TOOL_FILTER", "file_read")
    from yai_core.types import ModelResponse, ToolSpec
    from yoai.agent import YoAiAgent
    agent = YoAiAgent(
        _ScriptedSubclass([ModelResponse(content="ok")]),
        data_dir=tmp_path, builtin_tools=True,
    )
    def kb_delete():
        return "no"
    agent._all_tool_specs.append(ToolSpec(name="kb_delete", description="删库", input_schema={"type":"object","properties":{}}, handler=kb_delete))
    agent._apply_tool_filter("hi")
    assert not agent.core.registry.has("kb_delete")
    asyncio.run(agent.core.executor.execute("kb_delete", {}))
    # 显式白名单 + NEVER_PRELOAD 双重保护：不得被懒装载
    assert not agent.core.registry.has("kb_delete")



def test_json_wrapped_blender_traceback_keeps_exception_and_code(tmp_path):
    import json as _json
    inner_tb = (
        "E:\\ws\\m.py:4: DeprecationWarning: 'Material.use_nodes' is expected to be removed\n"
        "  m.use_nodes = True\n"
        "Traceback (most recent call last):\n"
        "  File \"E:\\ws\\run_x.py\", line 7, in <module>\n"
        "    bsdf.inputs['Specular'].default_value = 0.5\n"
        "KeyError: 'bpy_prop_collection[key]: key \"Specular\" not found'\n"
    )
    raw = _json.dumps({
        "ok": False, "exit_code": 0, "saved": "", "objects": None, "duration_s": 1.2,
        "stdout_tail": "Blender 5.3.0 (hash 02f0899d78e3)\n\nBlender quit\n",
        "error": inner_tb, "stderr_tail": inner_tb,
    }, ensure_ascii=False)
    out = compact_error_text("blender_run", raw, session_id="s_bl", data_dir=tmp_path)
    assert "KeyError" in out and "Specular" in out
    assert "脚本第 7 行" in out
    assert "bsdf.inputs" in out
    assert "read_tool_output" in out
    # 根因不能退化成 JSON 开头的 exit_code / 启动横幅
    assert "exit_code" not in out
    assert len(out) < 380, out
