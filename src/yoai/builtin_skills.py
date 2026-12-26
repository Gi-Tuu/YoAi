"""内置技能自举：把仓库预装技能（如 blender-modeling）随 Python 包分发并在桌面启动时幂等安装。

背景：仓库 skills/ 目录不会自动进入 site-packages 与 NSIS 安装包，导致模型有 blender_run 工具
却读不到 blender-modeling 的 5.3 手册。这里将清单与资源文本内嵌为纯 Python 数据，随 setuptools
和 build-release.ps1 的 site-packages 同步自动进包；启动时幂等写入 <data_dir>/skills/ 下。

不调用 SkillMarket.install（避免每次生成 RSI 候选节点与 .bak 目录），只直接维护 skills.json 与资源目录。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

BUILTIN_SKILL_PACKAGES: list[dict[str, Any]] = [
    {
        "manifest": {'name': 'blender-modeling', 'version': '0.1.1', 'description': 'Blender 代码驱动建模流程：需求拆解→灰模→细节→材质灯光→渲染回看→迭代修正→导出。用 blender_inspect/blender_run/blender_render + skill 技能入口，不靠鼠标捏。', 'prompt': "你在 Blender 里完成建模任务时严格按这个流程走：\n1) 先读需求并写清单：成品尺寸（用真实单位，米/毫米换算清楚）、由哪几个部件组成、各部件材质、灯光与镜头需求。调用 blender_inspect(mode='info') 确认 Blender 可用，已有工程先用 blender_inspect(mode='scene', blend='...') 看现状。\n2) 先调用 skill(action='resource', name='blender-modeling', path='playbook.md') 获取 bpy 写法、材质参数、灯光相机和避坑清单，再动手写脚本。\n3) 灰模：只用基本体 + 修改器（Bevel/Subdivision/Array/Solidify/Mirror）搭出正确比例与轮廓，部件分开命名、落地 Z=0、正面朝 -Y 或 +Y 保持一致。不要一上来堆细节。\n4) 结构：倒角宽度按真实工艺给（塑料 1–2mm、金属 0.5–1mm），细分曲面配支撑环，布尔后检查法线/穿插，最后 shade_smooth_by_angle。\n5) 材质：每个部件都给 Principled BSDF 具体参数（Base Color/Metallic/Roughness/Transmission Weight/Coat 等），不要留默认灰；金属度与粗糙度要有区分，必要时加程序化纹理。\n6) 灯光与相机：三点布光（大面积主光 + 弱补光 + 轮廓光），相机 50–85mm，产品居中留边，背景不要纯白死板。\n7) 渲染回看：用 blender_render 出预览图，看结果并至少自查一轮：比例对不对、有没有悬浮/穿插/穿模、曝光和阴影是否正常、材质是否像真实材质；有问题改脚本重渲，最多迭代 2–3 轮。\n8) 交付：把脚本与 .blend 存到工作区（blender_run 的 save_as），命名清晰；需要时导出 glb，并在最终回答里说明文件路径、对象清单、用了什么材质与灯光。\n参数契约：从零新建模型时 blender_run 的 blend 留空、save_as 填保存路径（相对生效根，父目录自动创建，不要用 shell_run 建目录）；只有基于已存在的 .blend 继续修改才传 blend。\n约束：所有建模改动都通过 blender_run 脚本完成（可重复、可回溯），不要用鼠标在界面里拖；每次脚本都要打印结果摘要；改动前先想清楚要改哪个对象，避免每次清空重来。", 'tools': ['blender_inspect', 'blender_run', 'blender_render'], 'enforce_tools': False, 'scripts': [], 'resources': ['playbook.md'], 'requirements': []},
        "files": {"playbook.md": '# Blender 代码驱动建模手册（Blender 5.3 实测）\n\n这份手册配合 `blender_info / blender_inspect / blender_run / blender_render` 使用。\n目标不是「跑通一个脚本」，而是**渲出一张看起来像真实产品、结构站得住的图**。\n\n## 0. 工具契约\n\n- `blender_run(script, blend="", save_as="", timeout=120)`：在后台跑一段完整 bpy 脚本；`blend` 给已有工程路径则在其上继续改，`save_as` 填相对路径就存到生效根下该相对路径（如 `cat.blend` → `<生效根>/cat.blend`，父目录自动创建，无需 shell 建目录）；`blend` 仅在基于已存在工程继续修改时填，填不存在的路径会直接报错。返回值里带脚本 stdout 和错误。\n- `blender_render(blend, output="", camera="", resolution=800, engine="", samples=0)`：渲染预览 PNG（800px 起步检查，定稿可 1200）。没有相机/灯光时会自动补一个，但**自动布光只够看形状，不够交付**，正式出图请自己摆灯和相机。\n- `blender_inspect(blend)`：核对对象清单、尺寸、面数、材质、相机、灯光。\n- 每次只改一个主题（比例 → 细节 → 材质 → 灯光），保存后再改下一步，方便回退。\n\n## 1. 尺寸与落地（先做对，再做好）\n\n- 一律用**米**做内部单位：1 mm = 0.001。写脚本前先换算好真实尺寸，别用 1、2 这种无语义数字。\n- 一切物件底部落地：包围盒 `min_z = 0`；组合体标注每个部件中心与高。\n- 常用实物参考：马克杯 φ80×95mm、壁厚 4mm、把手截面 φ8–10mm；耳机盒 60×45×22mm；手机 71×148×8mm；桌面厚度 20mm。\n- 部件独立命名（`Mug_Body`、`Mug_Handle`、`Lid`…），不要留一堆 `Cube.001`。\n\n## 2. 灰模：基本体 + 修改器\n\n```python\nimport bpy, math\n\ndef clear_scene():\n    bpy.ops.object.select_all(action="SELECT")\n    bpy.ops.object.delete(use_global=False)\n\ndef add_box(name, size, loc=(0, 0, 0), bevel=0.002, segments=3, material=None):\n    bpy.ops.mesh.primitive_cube_add(size=1, location=loc)\n    o = bpy.context.active_object\n    o.name = name\n    o.scale = size\n    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)\n    if bevel > 0:\n        m = o.modifiers.new("Bevel", "BEVEL")\n        m.width = bevel\n        m.segments = segments\n        m.limit_method = "ANGLE"\n    if material:\n        o.data.materials.append(material)\n    bpy.ops.object.shade_smooth_by_angle(angle=math.radians(35))  # 5.3 实测可用\n    return o\n\ndef add_cyl(name, radius, depth, loc=(0, 0, 0), vertices=48, rot=(0, 0, 0),\n            bevel=0.001, material=None):\n    bpy.ops.mesh.primitive_cylinder_add(vertices=vertices, radius=radius, depth=depth,\n                                        location=loc, rotation=rot)\n    o = bpy.context.active_object\n    o.name = name\n    if bevel > 0:\n        m = o.modifiers.new("Bevel", "BEVEL")\n        m.width = bevel\n        m.segments = 2\n        m.limit_method = "ANGLE"\n    if material:\n        o.data.materials.append(material)\n    bpy.ops.object.shade_smooth_by_angle(angle=math.radians(35))\n    return o\n```\n\n- 倒角：硬表面塑料 1–2mm / 金属件 0.5–1mm；倒角段数 2–3，太小像刀片、太大像橡皮。\n- 圆孔/凹槽：先做布尔（`BOOLEAN` 修改器，`operation=\'DIFFERENCE\'`）再倒角；布尔完用 edit 模式 `bpy.ops.mesh.normals_make_consistent(inside=False)` 重算法线。\n- 布尔容易留破面/闪烁：参与布尔的物体最好都是闭合流形，倒角放到布尔之后。\n- 细分曲面（`SUBSURF`）前先加支撑环，或干脆用倒角 + `shade_smooth_by_angle`，不要裸细分一个方块。\n\n### 马克杯示例骨架\n\n```python\ndef make_mug(body_mat, handle_mat):\n    # 杯身：外圆柱 r=0.040 h=0.095，中心 z=0.0475，底部倒角\n    body = add_cyl("Mug_Body", 0.040, 0.095, loc=(0, 0, 0.0475), bevel=0.004, material=body_mat)\n    # 内腔：r=0.036 h=0.092，顶面高 0.090，布尔差集挖空\n    bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=0.036, depth=0.092,\n                                        location=(0, 0, 0.092 - 0.046 + 0.001))\n    cutter = bpy.context.active_object\n    cutter.name = "Mug_Cavity"\n    mod = body.modifiers.new("Cavity", "BOOLEAN")\n    mod.operation = "DIFFERENCE"\n    mod.solver = "EXACT"\n    mod.object = cutter\n    bpy.context.view_layer.objects.active = body\n    bpy.ops.object.modifier_apply(modifier=mod.name)\n    bpy.data.objects.remove(cutter, do_unlink=True)\n    # 把手：贝塞尔曲线倒圆角 + bevel_depth\n    curve = bpy.data.curves.new("Mug_HandleCurve", "CURVE")\n    curve.dimensions = "3D"\n    curve.bevel_depth = 0.006\n    curve.bevel_resolution = 6\n    spline = curve.splines.new("BEZIER")\n    spline.bezier_points.add(1)\n    p0, p1 = spline.bezier_points[0], spline.bezier_points[1]\n    p0.co = (0.038, 0, 0.072)\n    p1.co = (0.038, 0, 0.026)\n    p0.handle_right = (0.078, 0, 0.072)\n    p1.handle_left = (0.078, 0, 0.026)\n    handle = bpy.data.objects.new("Mug_Handle", curve)\n    bpy.context.collection.objects.link(handle)\n    handle.data.materials.append(handle_mat)\n    return body, handle\n```\n\n把手与杯身如需布尔合并，先转网格（`bpy.ops.object.convert(target=\'MESH\')`）再布尔；不合并也能渲，但交界处要检查有没有悬空缝。\n\n## 3. 材质：Principled BSDF 参数给具体数值\n\nBlender 5.3 的 Principled BSDF 输入名已实测：`Base Color / Metallic / Roughness / IOR / Alpha / Normal / Subsurface Weight / Specular IOR Level / Transmission Weight / Coat Weight / Coat Roughness / Sheen Weight / Emission Color / Emission Strength`。**不要写 4.x 之前的老名字**（如 `Transmission`、`Specular`、`Clearcoat` 会直接 KeyError）。\n\n```python\ndef make_mat(name, color, metallic=0.0, roughness=0.5, transmission=0.0,\n             coat=0.0, emission=None, emission_strength=0.0):\n    m = bpy.data.materials.get(name) or bpy.data.materials.new(name)\n    # Blender 5.3 新建材质默认 use_nodes=True 且 node_tree 已存在，不要再赋值 m.use_nodes=True（会刷弃用警告）\n    b = m.node_tree.nodes.get("Principled BSDF")\n    b.inputs["Base Color"].default_value = (*color, 1.0)\n    b.inputs["Metallic"].default_value = metallic\n    b.inputs["Roughness"].default_value = roughness\n    b.inputs["Transmission Weight"].default_value = transmission\n    b.inputs["Coat Weight"].default_value = coat\n    if emission:\n        b.inputs["Emission Color"].default_value = (*emission, 1.0)\n        b.inputs["Emission Strength"].default_value = emission_strength\n    return m\n```\n\n常用材质参考：\n\n| 材质 | Base Color | Metallic | Roughness | 其他 |\n|---|---|---|---|---|\n| 陶瓷（哑光釉） | (0.86, 0.84, 0.80) | 0.0 | 0.18 | Coat Weight 0.35, Coat Roughness 0.05 |\n| 拉丝铝 | (0.78, 0.79, 0.81) | 1.0 | 0.32 | 可用 Noise 贴图扰动 Roughness |\n| 阳极氧化黑铝 | (0.035, 0.035, 0.04) | 1.0 | 0.28 | — |\n| 磨砂塑料 | (0.08, 0.32, 0.62) | 0.0 | 0.55 | — |\n| 高光玻璃 | (0.95, 0.97, 0.98) | 0.0 | 0.03 | Transmission Weight 0.95, IOR 1.45 |\n| 皮革 | (0.18, 0.09, 0.05) | 0.0 | 0.6 | Noise→Bump 强度 0.15，细节 6 |\n\n程序化微表面（材质细节的关键）：\n\n```python\ndef add_noise_bump(mat, scale=80.0, strength=0.12):\n    nt = mat.node_tree\n    bsdf = nt.nodes.get("Principled BSDF")\n    tex = nt.nodes.new("ShaderNodeTexNoise")\n    tex.inputs["Scale"].default_value = scale\n    tex.inputs["Detail"].default_value = 6.0\n    bump = nt.nodes.new("ShaderNodeBump")\n    bump.inputs["Strength"].default_value = strength\n    nt.links.new(tex.outputs["Fac"], bump.inputs["Height"])\n    nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])\n```\n\n不要所有材质都同一个粗糙度；没有高光和粗糙度对比，渲出来就是塑料玩具感。\n\n## 4. 灯光与相机\n\n- 三点布光：主光（Area，大而亮，45° 侧上方）、补光（Area，弱，另一侧）、轮廓光（Area 或 Spot，背后打边缘）。产品摄影用主光 300–600W、面积 1–2m，补光约主光 1/4–1/3。\n- 相机：50–85mm，主体占画面 60–75%，略俯 10–20°；别用 18mm 广角怼脸，透视会变形。\n- 背景：`world` 背景色别用纯白，用浅灰/暖灰（0.05–0.2 线性），或在物体下加一个倒角平面做台面 + 接影。\n- 脚本里设置相机朝向：\n\n```python\nfrom mathutils import Vector\n\ndef look_at(obj, target):\n    direction = Vector(target) - obj.location\n    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()\n\ndef setup_studio(target=(0, 0, 0.05), dist=0.45):\n    bpy.ops.object.camera_add(location=(dist * 0.75, -dist, dist * 0.55))\n    cam = bpy.context.active_object\n    cam.name = "YoAiCam"\n    cam.data.lens = 65\n    look_at(cam, target)\n    bpy.context.scene.camera = cam\n    for name, loc, energy, size in [\n        ("Key", (0.35, -0.35, 0.55), 180, 0.6),\n        ("Fill", (-0.45, -0.25, 0.30), 60, 0.8),\n        ("Rim", (0.05, 0.45, 0.40), 140, 0.5),\n    ]:\n        bpy.ops.object.light_add(type="AREA", location=loc)\n        l = bpy.context.active_object\n        l.name = name\n        l.data.energy = energy\n        l.data.size = size\n        look_at(l, target)\n```\n\n- 渲染引擎：本机 5.3 `--factory-startup` 下枚举只有 `BLENDER_EEVEE`（实测），直接用默认引擎即可；EEVEE 出图快，足够做造型/材质迭代。\n- 色彩管理保持默认 AgX/Filmic 类，别把曝光拉到过曝；渲染后看高光是否死白、暗部是否死黑。\n\n## 5. 渲染回看自查清单（每次改完必须过一遍）\n\n1. 轮廓：剪影是否能一眼认出是什么？比例是否接近真实物体？\n2. 落地与接触：所有部件是否贴地/贴合，有没有悬浮 1–2mm 的缝？\n3. 穿插/破面：布尔口、把手接合处、倒角重叠处有没有黑面、闪烁、漏光？\n4. 材质：金属有没有反射环境、陶瓷有没有高光带、玻璃有没有透射折射；粗糙度是否有层次？\n5. 灯光：高光位置是否合理，有没有死白/死黑；背景是否干净但不单调。\n6. 相机：主体是否居中不切边、构图是否留白舒服。\n7. 发现问题的修法：改参数或加一个局部修改器即可，尽量别推倒重写。\n\n## 6. 常见坑\n\n- **老 API 名字**：4.x 早期与 5.x 的 BSDF 输入名不同，用 `inputs["Transmission Weight"]` 这类 5.3 实测名字；写之前可以先在脚本里 `print([i.name for i in bsdf.inputs])`。\n- **单位与缩放没应用**：`transform_apply(scale=True)` 后再加 Bevel，否则倒角宽度会被缩放系数搞乱。\n- **法线朝里**：布尔/镜像后表面发黑，用 edit 模式重算法线。\n- **自动相机的局限**：`blender_render` 没相机时会自动取景，但只是「能看清」，交付图必须自己布光。\n- **保存位置**：`save_as` 用相对路径（如 `cat.blend` 或 `output/cat.blend`），落在生效根下对应相对路径并自动建父目录；只有 `blender_render` 的 `output` 留空时才自动落到输出目录 `renders/`；不要写生效根之外的绝对路径。\n- **迭代节奏**：第一轮只求形状对，第二轮加材质灯光，第三轮只修最明显的 1–2 个问题；每轮都 `blender_render` 留图对比。'},
    }
]


def _ver_tuple(v: str) -> tuple[int, ...]:
    parts = []
    for seg in str(v or "0").split("."):
        num = "".join(ch for ch in seg if ch.isdigit())
        parts.append(int(num or 0))
    return tuple(parts)


def ensure_builtin_skills(data_dir: str | Path, store: Any = None) -> list[str]:
    """幂等安装内置技能，返回本次新装或升级的技能名列表。异常由调用方兜底。"""
    skills_dir = Path(data_dir) / "skills"
    cfg_path = skills_dir / "skills.json"
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {"skills": []}
    except (OSError, ValueError):
        data = {"skills": []}
    if not isinstance(data, dict) or not isinstance(data.get("skills"), list):
        data = {"skills": []}
    skills: list[dict[str, Any]] = [s for s in data["skills"] if isinstance(s, dict)]
    changed = False
    installed_now: list[str] = []

    for pkg in BUILTIN_SKILL_PACKAGES:
        manifest = dict(pkg["manifest"])
        name = str(manifest["name"])
        ver = str(manifest.get("version") or "0.1.0")
        bundle = skills_dir / name
        # 写资源文件（仅缺失或内容变化时写，避免刷新 mtime）
        bundle.mkdir(parents=True, exist_ok=True)
        for rel, content in (pkg.get("files") or {}).items():
            fp = bundle / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            if not fp.exists() or fp.read_text(encoding="utf-8", errors="replace") != content:
                fp.write_text(content, encoding="utf-8")
                changed = True
        (bundle / "skill.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8") if not (bundle / "skill.json").exists() else None

        existing = next((s for s in skills if s.get("name") == name), None)
        if existing is not None and _ver_tuple(str(existing.get("version") or "0")) >= _ver_tuple(ver):
            continue
        entry = {
            "name": name,
            "version": ver,
            "description": manifest.get("description", ""),
            "prompt": manifest.get("prompt", ""),
            "tools": list(manifest.get("tools") or []),
            "enforce_tools": bool(manifest.get("enforce_tools", False)),
            "scripts": [],
            "resources": list(manifest.get("resources") or []),
            "requirements": [],
            "enabled": True,
        }
        skills = [s for s in skills if s.get("name") != name]
        skills.append(entry)
        installed_now.append(name)
        changed = True

    if changed:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps({"skills": skills}, ensure_ascii=False, indent=2), encoding="utf-8")
    if store is not None and installed_now:
        store.refresh()
    return installed_now
