"""回归测试：防止模型在缺工具幻觉下空口说「做不到」，并验证 find_tools 意图召回与本地预览能力。

背景（2026-12-26 真机 badcase）：用户让 YoAi 删除项目根目录残留的 SVG、再让它「看看这个 SVG 的效果」，
模型两轮均零工具调用，直接声称「我没有删除文件的工具」「工具里只有 file_create 和 file_read，没有 open_url」。
根因：find_tools 搜「删除文件」只召回 file_create；shell_run 描述未提删除/移动；open_url/browser_ctl 不支持本地预览。
"""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from yoai.agent import YoAiAgent, _FIXED_CATALOG_NOTE
from yoai.tool_resilience import search_tool_specs
from yoai.tools_browser import _safe_url, browser_tool_specs
from yoai.tools_office import office_tool_specs
from yoai.tools_shell import _model_visible_shell_texts, open_url


@pytest.fixture()
def agent(tmp_path):
    return YoAiAgent(
        data_dir=tmp_path / "d",
        workspace_root=tmp_path / "ws",
        temporal_memory=False,
        builtin_tools=True,
    )


def test_find_tools_delete_and_move_rank_shell_run_first(agent) -> None:
    for q in ("删除文件", "删掉这个文件", "delete file", "移动文件", "重命名文件"):
        matches = search_tool_specs(agent, q, limit=5)
        assert matches, f"find_tools 对 {q} 不应无结果"
        assert matches[0]["name"] == "shell_run", (q, matches[:3])


def test_find_tools_preview_ranks_preview_capable_tools(agent) -> None:
    for q in ("预览文件", "打开文件", "看看这个SVG的效果", "看一下预览效果"):
        names = [m["name"] for m in search_tool_specs(agent, q, limit=3)]
        assert names and names[0] in ("open_url", "browser_ctl"), (q, names)
        assert "open_url" in names or "browser_ctl" in names


def test_find_tools_office_and_browser_intents(agent) -> None:
    assert search_tool_specs(agent, "生成Excel", limit=1)[0]["name"] == "office_doc"
    assert search_tool_specs(agent, "合并PDF", limit=1)[0]["name"] == "office_doc"
    assert search_tool_specs(agent, "浏览器自动化", limit=1)[0]["name"] == "browser_ctl"


def test_find_tools_description_and_hint_guide_model(agent) -> None:
    spec = agent.core.registry.get("find_tools")
    assert "不要直接对用户说没有该工具" in (spec.description or "")
    out = json.loads(spec.handler("预览文件", 3))
    assert out["matches"]
    assert "hint" in out


def test_fixed_catalog_note_forbids_unverified_missing_tool_claim() -> None:
    assert "必须先调 find_tools 搜索" in _FIXED_CATALOG_NOTE
    assert "禁止不查就断言" in _FIXED_CATALOG_NOTE
    assert "open_url" in _FIXED_CATALOG_NOTE


def test_open_url_supports_local_svg_and_rejects_non_preview(tmp_path) -> None:
    svg = tmp_path / "pelican-bike.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
    with patch("yoai.tools_shell.webbrowser.open", return_value=True) as mock_open:
        out = open_url(str(svg))
        assert "已请求" in out
        called_url = mock_open.call_args.args[0]
        assert called_url.startswith("file:///") and called_url.endswith(".svg")

        # file:// URI 形式同样支持
        out2 = open_url(svg.resolve().as_uri())
        assert "已请求" in out2

        # 非预览后缀与不存在文件仍拒绝且不调用浏览器
        ini = tmp_path / "config.ini"
        ini.write_text("x=1", encoding="utf-8")
        assert "仅支持" in open_url(str(ini))
        assert "不存在" in open_url(str(tmp_path / "missing.svg"))
        assert mock_open.call_count == 2


def test_browser_safe_url_local_file_preview(tmp_path) -> None:
    svg = tmp_path / "a.svg"
    svg.write_text("<svg/>", encoding="utf-8")
    uri = _safe_url(svg.resolve().as_uri())
    assert uri.startswith("file:///")
    with pytest.raises(ValueError):
        _safe_url((tmp_path / "nope.svg").as_uri() if False else (tmp_path / "nope.svg").resolve().as_uri())


def test_shell_and_composite_tool_schemas_are_self_describing() -> None:
    short_desc, cmd_desc = _model_visible_shell_texts(is_nt=True)
    assert "删除" in short_desc
    assert "cmd /c del" in cmd_desc and len(cmd_desc) < 220

    b_spec = browser_tool_specs()[0]
    assert "open" in b_spec.input_schema["properties"]["action"]["description"]
    assert "本地" in b_spec.description or "本地" in b_spec.input_schema["properties"]["url"]["description"]

    import pathlib
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        os_specs = office_tool_specs(root, root)
        assert os_specs and "create_docx" in os_specs[0].input_schema["properties"]["action"]["description"]
