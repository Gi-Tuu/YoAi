"""模型正文 <dots_function_call> 伪工具调用兜底解析与建模工具路由/搜索测试（纯离线）。"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.agent import YoAiAgent
from yoai.models.fail_closed import FailClosedModelProvider, parse_inline_tool_calls
from yoai.tool_router import route_tool_names
from yai_core.types import ModelResponse

OPEN_P = "<parameter name="
CLOSE_P = "<" + "/" + "parameter>"
CLOSE_INVOKE = "<" + "/invoke>"
CLOSE_BLOCK = "<" + "/dots_function_call>"


def _sample_xml(tool: str = "blender_render") -> str:
    return (
        '<dots_function_call>\n<invoke name="' + tool + '">\n'
        + OPEN_P + '"blend_path">' + " E:\\out\\dog.blend \n" + CLOSE_P + "\n"
        + OPEN_P + '"resolution_x">900' + CLOSE_P + "\n"
        + OPEN_P + '"resolution_y">700' + CLOSE_P + "\n"
        + OPEN_P + '"views">multi' + CLOSE_P + "\n"
        + CLOSE_INVOKE + "\n" + CLOSE_BLOCK
    )


def test_parse_inline_tool_calls_types_and_alias():
    cleaned, calls = parse_inline_tool_calls("先渲染一下。\n" + _sample_xml() + "\n稍后发你", {"blender_render"})
    assert "<dots_function_call>" not in cleaned and "先渲染一下" in cleaned
    assert len(calls) == 1
    c = calls[0]
    assert c.name == "blender_render" and c.id
    assert c.arguments["blend"] == "E:\\out\\dog.blend"
    assert "blend_path" not in c.arguments and "resolution_x" not in c.arguments and "resolution_y" not in c.arguments
    assert c.arguments["resolution"] == 900 and c.arguments["views"] == "multi"


def test_inline_calls_reject_unknown_or_outside_whitelist():
    xml = _sample_xml("evil_tool")
    cleaned, calls = parse_inline_tool_calls(xml, {"blender_render"})
    assert calls == [] and "evil_tool" not in cleaned and "dots_function_call" not in cleaned
    # 没有 <dots_function_call> 包裹时即使出现 invoke 也不解析（防误伤 markdown 代码示例）
    raw_invoke = '<invoke name="blender_render">' + OPEN_P + '"blend">a.blend' + CLOSE_P + CLOSE_INVOKE
    cleaned2, calls2 = parse_inline_tool_calls(raw_invoke, {"blender_render"})
    assert calls2 == [] and cleaned2 == raw_invoke


def test_unclosed_huge_markup_never_pollutes_body():
    huge_html = "<html>" + ("<div>box</div>\n" * 2000)
    dirty = '<dots_function_call>\n<invoke name="file_create">\n' + OPEN_P + '"content">' + huge_html
    cleaned, calls = parse_inline_tool_calls(dirty, {"file_create"})
    assert calls == []
    assert "dots_function_call" not in cleaned and "box" not in cleaned
    assert "未完成" in cleaned


def test_fail_closed_provider_promotes_inline_calls():
    xml_text = "马上渲染。" + _sample_xml()
    fake_resp = ModelResponse(content=xml_text, tool_calls=[])

    class _FakeTarget:
        last_error = None
        def chat(self, messages, tools=None, tier="standard"):
            return fake_resp

    provider = FailClosedModelProvider(_FakeTarget())
    tools_schema = [{"type": "function", "function": {"name": "blender_render"}}]
    out = provider.chat([{"role": "user", "content": "渲染"}], tools=tools_schema)
    assert len(out.tool_calls) == 1 and out.tool_calls[0].name == "blender_render"
    assert out.tool_calls[0].arguments["blend"].endswith("dog.blend")
    assert "<dots_function_call>" not in out.content and "马上渲染。" in out.content

    # tools 白名单里不含该工具时不提升（防止执行未下发工具）
    out_blocked = provider.chat([{"role": "user", "content": "渲染"}], tools=[{"type": "function", "function": {"name": "other_tool"}}])
    assert out_blocked.tool_calls == []

    # 正式 tool_calls 已存在时不重复解析
    formal = ModelResponse(content=xml_text, tool_calls=[type("T", (), {"id": "1", "name": "blender_render", "arguments": {}})()])
    class _FormalTarget:
        last_error = None
        def chat(self, messages, tools=None, tier="standard"):
            return formal
    out_formal = FailClosedModelProvider(_FormalTarget()).chat([], tools=tools_schema)
    assert out_formal.tool_calls is formal.tool_calls


def test_blender_route_includes_skill_and_find_tools_can_find_skill(tmp_path):
    agent = YoAiAgent(workspace_root=tmp_path, data_dir=tmp_path / "data", builtin_tools=True)
    selected = route_tool_names(agent, "请用 Blender 建一只卡通柴犬小狗的 3D 模型并渲染图片")
    assert {"skill", "blender_run", "blender_render"} <= selected, selected

    from yoai.skills.store import SkillStore
    store = SkillStore(tmp_path / "data")
    specs = {s.name: s for s in store.tool_specs(None)}
    assert "blender-modeling" in specs["skill"].description and "playbook.md" in specs["skill"].description
