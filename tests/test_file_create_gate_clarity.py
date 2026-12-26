"""验证 file_create 写作用域：无三目录白名单；越界盘符报错不再误导模型脑补白名单。"""
from __future__ import annotations

import asyncio
from pathlib import Path

from yoai.tools_builtin import _workspace_write_gate, builtin_tool_specs


def test_gate_outside_abs_path_explains_no_whitelist_and_proj_write(tmp_path):
    gate = _workspace_write_gate(tmp_path)
    d = gate({"path": "E:\\agent\\YoAi\\pelican-bike.svg"})
    assert d.reject is not None
    assert "没有子目录白名单" in d.reject
    assert "proj_write" in d.reject
    assert "不能含冒号" not in d.reject


def test_gate_root_and_new_subdir_relative_paths_allowed(tmp_path):
    gate = _workspace_write_gate(tmp_path)
    for rel in ("pelican-bike.svg", "output/deep/pelican-bike.svg"):
        d = gate({"path": rel})
        assert not d.reject, d.reject
        assert d.target == rel


def test_gate_inside_workspace_abs_path_allowed(tmp_path):
    gate = _workspace_write_gate(tmp_path)
    abs_p = str((tmp_path / "drawings" / "bike.svg").resolve())
    d = gate({"path": abs_p})
    assert not d.reject, d.reject
    assert d.target.replace("\\", "/") == "drawings/bike.svg"


def test_file_create_actually_writes_root_and_subdir_without_prefix_limit(tmp_path):
    specs = {s.name: s for s in builtin_tool_specs(root=tmp_path)}
    fc = specs["file_create"]
    assert "无 blender/notes 等子目录白名单" in (fc.description or "")

    async def run_both():
        r1 = await fc.handler(path="root_pic.svg", content="<svg/>")
        r2 = await fc.handler(path="brand_new_dir/pic2.svg", content="<svg2/>")
        return r1, r2

    r1, r2 = asyncio.run(run_both())
    assert (tmp_path / "root_pic.svg").read_text(encoding="utf-8") == "<svg/>"
    assert (tmp_path / "brand_new_dir" / "pic2.svg").read_text(encoding="utf-8") == "<svg2/>"
    assert "error" not in str(r1).lower() and "拒绝" not in str(r1)
    assert "拒绝" not in str(r2)
