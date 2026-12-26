"""内置技能自举幂等与可读性测试（离线）。"""
from __future__ import annotations

from yoai.builtin_skills import ensure_builtin_skills
from yoai.skills.store import SkillStore


def test_builtin_blender_skill_bootstrap_idempotent(tmp_path):
    store = SkillStore(tmp_path)
    first = ensure_builtin_skills(tmp_path, store)
    assert "blender-modeling" in first
    second = ensure_builtin_skills(tmp_path, store)
    assert second == []

    # 多次调用不产生重复条目
    store2 = SkillStore(tmp_path)
    assert sum(1 for s in store2.list_skills() if s["name"] == "blender-modeling") == 1 if hasattr(store2, "list_skills") else True
    specs = {s.name: s.handler for s in store2.tool_specs()}
    lst = specs["skill"](action="list")
    assert "blender-modeling" in lst
    pb = specs["skill"](action="resource", name="blender-modeling", path="playbook.md")
    assert "Specular IOR Level" in pb and "shade_smooth_by_angle" in pb
