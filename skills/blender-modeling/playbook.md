# Blender 代码驱动建模手册（Blender 5.3 实测）

这份手册配合 `blender_info / blender_inspect / blender_run / blender_render` 使用。
目标不是「跑通一个脚本」，而是**渲出一张看起来像真实产品、结构站得住的图**。

## 0. 工具契约

- `blender_run(script, blend="", save_as="", timeout=120)`：在后台跑一段完整 bpy 脚本；`blend` 给已有工程路径则在其上继续改，`save_as` 填相对路径就存到生效根下该相对路径（如 `cat.blend` → `<生效根>/cat.blend`，父目录自动创建，无需 shell 建目录）；`blend` 仅在基于已存在工程继续修改时填，填不存在的路径会直接报错。返回值里带脚本 stdout 和错误。
- `blender_render(blend, output="", camera="", resolution=800, engine="", samples=0)`：渲染预览 PNG（800px 起步检查，定稿可 1200）。没有相机/灯光时会自动补一个，但**自动布光只够看形状，不够交付**，正式出图请自己摆灯和相机。
- `blender_inspect(blend)`：核对对象清单、尺寸、面数、材质、相机、灯光。
- 每次只改一个主题（比例 → 细节 → 材质 → 灯光），保存后再改下一步，方便回退。

## 1. 尺寸与落地（先做对，再做好）

- 一律用**米**做内部单位：1 mm = 0.001。写脚本前先换算好真实尺寸，别用 1、2 这种无语义数字。
- 一切物件底部落地：包围盒 `min_z = 0`；组合体标注每个部件中心与高。
- 常用实物参考：马克杯 φ80×95mm、壁厚 4mm、把手截面 φ8–10mm；耳机盒 60×45×22mm；手机 71×148×8mm；桌面厚度 20mm。
- 部件独立命名（`Mug_Body`、`Mug_Handle`、`Lid`…），不要留一堆 `Cube.001`。

## 2. 灰模：基本体 + 修改器

```python
import bpy, math

def clear_scene():
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)

def add_box(name, size, loc=(0, 0, 0), bevel=0.002, segments=3, material=None):
    bpy.ops.mesh.primitive_cube_add(size=1, location=loc)
    o = bpy.context.active_object
    o.name = name
    o.scale = size
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    if bevel > 0:
        m = o.modifiers.new("Bevel", "BEVEL")
        m.width = bevel
        m.segments = segments
        m.limit_method = "ANGLE"
    if material:
        o.data.materials.append(material)
    bpy.ops.object.shade_smooth_by_angle(angle=math.radians(35))  # 5.3 实测可用
    return o

def add_cyl(name, radius, depth, loc=(0, 0, 0), vertices=48, rot=(0, 0, 0),
            bevel=0.001, material=None):
    bpy.ops.mesh.primitive_cylinder_add(vertices=vertices, radius=radius, depth=depth,
                                        location=loc, rotation=rot)
    o = bpy.context.active_object
    o.name = name
    if bevel > 0:
        m = o.modifiers.new("Bevel", "BEVEL")
        m.width = bevel
        m.segments = 2
        m.limit_method = "ANGLE"
    if material:
        o.data.materials.append(material)
    bpy.ops.object.shade_smooth_by_angle(angle=math.radians(35))
    return o
```

- 倒角：硬表面塑料 1–2mm / 金属件 0.5–1mm；倒角段数 2–3，太小像刀片、太大像橡皮。
- 圆孔/凹槽：先做布尔（`BOOLEAN` 修改器，`operation='DIFFERENCE'`）再倒角；布尔完用 edit 模式 `bpy.ops.mesh.normals_make_consistent(inside=False)` 重算法线。
- 布尔容易留破面/闪烁：参与布尔的物体最好都是闭合流形，倒角放到布尔之后。
- 细分曲面（`SUBSURF`）前先加支撑环，或干脆用倒角 + `shade_smooth_by_angle`，不要裸细分一个方块。

### 马克杯示例骨架

```python
def make_mug(body_mat, handle_mat):
    # 杯身：外圆柱 r=0.040 h=0.095，中心 z=0.0475，底部倒角
    body = add_cyl("Mug_Body", 0.040, 0.095, loc=(0, 0, 0.0475), bevel=0.004, material=body_mat)
    # 内腔：r=0.036 h=0.092，顶面高 0.090，布尔差集挖空
    bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=0.036, depth=0.092,
                                        location=(0, 0, 0.092 - 0.046 + 0.001))
    cutter = bpy.context.active_object
    cutter.name = "Mug_Cavity"
    mod = body.modifiers.new("Cavity", "BOOLEAN")
    mod.operation = "DIFFERENCE"
    mod.solver = "EXACT"
    mod.object = cutter
    bpy.context.view_layer.objects.active = body
    bpy.ops.object.modifier_apply(modifier=mod.name)
    bpy.data.objects.remove(cutter, do_unlink=True)
    # 把手：贝塞尔曲线倒圆角 + bevel_depth
    curve = bpy.data.curves.new("Mug_HandleCurve", "CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = 0.006
    curve.bevel_resolution = 6
    spline = curve.splines.new("BEZIER")
    spline.bezier_points.add(1)
    p0, p1 = spline.bezier_points[0], spline.bezier_points[1]
    p0.co = (0.038, 0, 0.072)
    p1.co = (0.038, 0, 0.026)
    p0.handle_right = (0.078, 0, 0.072)
    p1.handle_left = (0.078, 0, 0.026)
    handle = bpy.data.objects.new("Mug_Handle", curve)
    bpy.context.collection.objects.link(handle)
    handle.data.materials.append(handle_mat)
    return body, handle
```

把手与杯身如需布尔合并，先转网格（`bpy.ops.object.convert(target='MESH')`）再布尔；不合并也能渲，但交界处要检查有没有悬空缝。

## 3. 材质：Principled BSDF 参数给具体数值

Blender 5.3 的 Principled BSDF 输入名已实测：`Base Color / Metallic / Roughness / IOR / Alpha / Normal / Subsurface Weight / Specular IOR Level / Transmission Weight / Coat Weight / Coat Roughness / Sheen Weight / Emission Color / Emission Strength`。**不要写 4.x 之前的老名字**（如 `Transmission`、`Specular`、`Clearcoat` 会直接 KeyError）。

```python
def make_mat(name, color, metallic=0.0, roughness=0.5, transmission=0.0,
             coat=0.0, emission=None, emission_strength=0.0):
    m = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    # Blender 5.3 新建材质默认 use_nodes=True 且 node_tree 已存在，不要再赋值 m.use_nodes=True（会刷弃用警告）
    b = m.node_tree.nodes.get("Principled BSDF")
    b.inputs["Base Color"].default_value = (*color, 1.0)
    b.inputs["Metallic"].default_value = metallic
    b.inputs["Roughness"].default_value = roughness
    b.inputs["Transmission Weight"].default_value = transmission
    b.inputs["Coat Weight"].default_value = coat
    if emission:
        b.inputs["Emission Color"].default_value = (*emission, 1.0)
        b.inputs["Emission Strength"].default_value = emission_strength
    return m
```

常用材质参考：

| 材质 | Base Color | Metallic | Roughness | 其他 |
|---|---|---|---|---|
| 陶瓷（哑光釉） | (0.86, 0.84, 0.80) | 0.0 | 0.18 | Coat Weight 0.35, Coat Roughness 0.05 |
| 拉丝铝 | (0.78, 0.79, 0.81) | 1.0 | 0.32 | 可用 Noise 贴图扰动 Roughness |
| 阳极氧化黑铝 | (0.035, 0.035, 0.04) | 1.0 | 0.28 | — |
| 磨砂塑料 | (0.08, 0.32, 0.62) | 0.0 | 0.55 | — |
| 高光玻璃 | (0.95, 0.97, 0.98) | 0.0 | 0.03 | Transmission Weight 0.95, IOR 1.45 |
| 皮革 | (0.18, 0.09, 0.05) | 0.0 | 0.6 | Noise→Bump 强度 0.15，细节 6 |

程序化微表面（材质细节的关键）：

```python
def add_noise_bump(mat, scale=80.0, strength=0.12):
    nt = mat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    tex = nt.nodes.new("ShaderNodeTexNoise")
    tex.inputs["Scale"].default_value = scale
    tex.inputs["Detail"].default_value = 6.0
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = strength
    nt.links.new(tex.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
```

不要所有材质都同一个粗糙度；没有高光和粗糙度对比，渲出来就是塑料玩具感。

## 4. 灯光与相机

- 三点布光：主光（Area，大而亮，45° 侧上方）、补光（Area，弱，另一侧）、轮廓光（Area 或 Spot，背后打边缘）。产品摄影用主光 300–600W、面积 1–2m，补光约主光 1/4–1/3。
- 相机：50–85mm，主体占画面 60–75%，略俯 10–20°；别用 18mm 广角怼脸，透视会变形。
- 背景：`world` 背景色别用纯白，用浅灰/暖灰（0.05–0.2 线性），或在物体下加一个倒角平面做台面 + 接影。
- 脚本里设置相机朝向：

```python
from mathutils import Vector

def look_at(obj, target):
    direction = Vector(target) - obj.location
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

def setup_studio(target=(0, 0, 0.05), dist=0.45):
    bpy.ops.object.camera_add(location=(dist * 0.75, -dist, dist * 0.55))
    cam = bpy.context.active_object
    cam.name = "YoAiCam"
    cam.data.lens = 65
    look_at(cam, target)
    bpy.context.scene.camera = cam
    for name, loc, energy, size in [
        ("Key", (0.35, -0.35, 0.55), 180, 0.6),
        ("Fill", (-0.45, -0.25, 0.30), 60, 0.8),
        ("Rim", (0.05, 0.45, 0.40), 140, 0.5),
    ]:
        bpy.ops.object.light_add(type="AREA", location=loc)
        l = bpy.context.active_object
        l.name = name
        l.data.energy = energy
        l.data.size = size
        look_at(l, target)
```

- 渲染引擎：本机 5.3 `--factory-startup` 下枚举只有 `BLENDER_EEVEE`（实测），直接用默认引擎即可；EEVEE 出图快，足够做造型/材质迭代。
- 色彩管理保持默认 AgX/Filmic 类，别把曝光拉到过曝；渲染后看高光是否死白、暗部是否死黑。

## 5. 渲染回看自查清单（每次改完必须过一遍）

1. 轮廓：剪影是否能一眼认出是什么？比例是否接近真实物体？
2. 落地与接触：所有部件是否贴地/贴合，有没有悬浮 1–2mm 的缝？
3. 穿插/破面：布尔口、把手接合处、倒角重叠处有没有黑面、闪烁、漏光？
4. 材质：金属有没有反射环境、陶瓷有没有高光带、玻璃有没有透射折射；粗糙度是否有层次？
5. 灯光：高光位置是否合理，有没有死白/死黑；背景是否干净但不单调。
6. 相机：主体是否居中不切边、构图是否留白舒服。
7. 发现问题的修法：改参数或加一个局部修改器即可，尽量别推倒重写。

## 6. 常见坑

- **老 API 名字**：4.x 早期与 5.x 的 BSDF 输入名不同，用 `inputs["Transmission Weight"]` 这类 5.3 实测名字；写之前可以先在脚本里 `print([i.name for i in bsdf.inputs])`。
- **单位与缩放没应用**：`transform_apply(scale=True)` 后再加 Bevel，否则倒角宽度会被缩放系数搞乱。
- **法线朝里**：布尔/镜像后表面发黑，用 edit 模式重算法线。
- **自动相机的局限**：`blender_render` 没相机时会自动取景，但只是「能看清」，交付图必须自己布光。
- **保存位置**：`save_as` 用相对路径（如 `cat.blend` 或 `output/cat.blend`），落在生效根下对应相对路径并自动建父目录；只有 `blender_render` 的 `output` 留空时才自动落到输出目录 `renders/`；不要写生效根之外的绝对路径。
- **迭代节奏**：第一轮只求形状对，第二轮加材质灯光，第三轮只修最明显的 1–2 个问题；每轮都 `blender_render` 留图对比。