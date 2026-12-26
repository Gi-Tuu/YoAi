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
    if is_js and "blender" not in t:
        return (
            "网页 3D 建模指引：优先调用 model_compose_web3d(name=..., blueprint={...}) 填语义蓝图（四足萌宠 blueprint={'type':'quadruped','animal':'柴犬'}，汽车跑车 blueprint={'type':'car','car_kind':'supercar','body_color':'red'}），"
            "工具自动算好五官/车轮/对称坐标与离线 HTML、自动四视角截图并返回视觉点评 analysis。只需按 analysis 改 blueprint 里 1~2 个数值（如 roof_height/leg_height）再调 1~2 次即可交付真实 html 路径，不要手写几百个坐标或把 HTML 代码贴进正文。"
        )
    if is_blender:
        return (
            "3D 建模指引：优先调用 model_compose_blender(name=..., blueprint={...}) 填语义蓝图（四足萌宠 blueprint={'type':'quadruped','animal':'柴犬'}，汽车 blueprint={'type':'car','car_kind':'supercar'}），"
            "工具自动算好五官贴合/四肢对称/卷尾朝向/材质灯光并一次返回 .blend + 渲染图 + 四视角拼图 + 视觉点评 analysis。只需按 analysis 调整 blueprint 里 1~2 个数值参数（如 leg_height/snout_length/head_radius）迭代 1~2 轮即可交付，不要把代码或工具标签写进正文。"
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
