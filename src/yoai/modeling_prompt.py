"""3D 建模任务手册与视觉自检前置指引卡（按需瞬态注入，不污染闲聊 token）。

背景（2026-12-27 盲测复盘）：手册和 preview_file 都已内置，但模型不知道『先读哪个技能手册』，
导致自己盲拼球体/圆柱；本卡仅在当前用户任务命中 3D 建模意图时注入一条极短可执行指引。
"""
from __future__ import annotations

from typing import Any

_BLENDER_TERMS = ("blender", ".blend", "bpy", "三维模型", "3d 模型", "3d模型")
_JS_TERMS = ("three.js", "threejs", "webgl", "3d 网页", "3d网页", "三维网页", "网页 3d", "网页3d", "用 js 建模", "用js建模")


def modeling_guide_card(text: str) -> str:
    t = str(text or "").lower()
    if not t:
        return ""
    is_blender = "blender" in t or any(k in t for k in _BLENDER_TERMS[1:]) or ("建模" in t and any(k in t for k in ("狗", "猫", "车", "角色", "产品", "雕塑", "动物", "生物")))
    is_js = any(k in t for k in _JS_TERMS)
    if is_js and not ("blender" in t):
        return (
            "网页 3D 建模规范：先调 skill(action='resource', name='js-3d-modeling', path='playbook.md') 读手册"
            "（含车身/产品比例与曲面造型方法），按手册造型而非方块圆筒乱拼；写完 HTML 必须调 preview_file(path=..., wait_ms=5000) 看图自检，"
            "按视觉意见改到满意后再交付真实文件路径，严禁把未执行的工具标签当结果交付。"
        )
    if is_blender:
        return (
            "Blender 建模规范：先调 skill(action='resource', name='blender-modeling', path='playbook.md') 读手册"
            "（角色可参考 cat_loft_example.py 轮廓环放样模板），禁止球体圆柱拼积木；"
            "交付前必须 blender_render(blend=..., views='multi') 出四视角图并用 preview_file(path=...) 看图自检改到满意，只按工具返回的真实文件路径交付。"
        )
    return ""


def install_modeling_guide_provider(agent: Any) -> bool:
    try:
        core = getattr(agent, "core", None)
        reg = getattr(core, "host_state", None) if core is not None else None
        if reg is None or not hasattr(reg, "register"):
            return False
        reg.register(
            "modeling_guide",
            lambda: modeling_guide_card(getattr(agent, "_current_task_text", "")),
            replace=True,
        )
        return True
    except Exception:  # noqa: BLE001
        return False
