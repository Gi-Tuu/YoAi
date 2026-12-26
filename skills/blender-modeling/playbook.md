# Blender 代码驱动建模手册（Blender 5.3 实测）

这份手册配合 `blender_info / blender_inspect / blender_run / blender_render / preview_file` 使用。

## 0. 有机角色/卡通动物建模（核心方法论：放样 Loft + 细分曲面 + 视觉自检）

> **血泪教训**：用一堆独立 UV 球 + 圆柱拼小猫/小狗/小人，出来的永远是「球体积木」，衔接生硬、关节露缝、颜值低。有机角色必须用**连续轮廓环放样（Loft）+ Catmull-Clark 细分曲面（SUBSURF）**做出无接缝曲面身体，五官只做精致点缀。

### 0.1 造型三件套
1. **躯干 + 头颈一体放样**：沿 Z 轴从臀底到头顶放 12~20 个椭圆截面环 `(cx, cy, cz, rx, ry)`（**颈部要微收，臀部/双腮要饱满**，首尾各加密 4 层按 sqrt 递减的小半径环收圆极点，不要直接大环接尖点——会出头顶尖角折痕！）。连接相邻环成四边面，加 `SUBSURF`（`levels=2, render_levels=2`）后 `bpy.ops.object.shade_smooth()`。
2. **斜向细长器官（尾巴/角/触手/弯曲手臂）用三维样条线扫掠放样**：沿 Catmull-Rom 中心线采样 50 个点，每点以切线 `tangent` 叉乘参考方向构造局部 `u, v` 正交基生成圆截面环——不要水平叠椭圆环（斜线处会被压扁！），尾巴粗细用 `radius_fn(t)` 渐缩。
3. **圆润曲线点缀用 Curve bevel**：胡须、嘴线、装饰线用 `CURVE` 的 `BEZIER` 样条（`handle_left_type='AUTO'`）+ `bevel_depth`，胡须用 `bp.radius` 从 1 渐变到 0.2 收尖。

### 0.2 材质与配色（拒绝方块锯齿硬边）
- 橘白肚皮、手套袜口、内耳粉橘过渡**禁止按多边形面硬分配材质索引**（Subsurf 后会呈马赛克方块边）。正确做法二选一：
  - **顶点属性渐变**：建 `me.attributes.new('cream_mask', 'FLOAT', 'POINT')`，每个顶点按位置写 0~1 权重（配合 smoothstep），材质里 `ShaderNodeAttribute` 的 `Fac` 接 `ShaderNodeMix`（RGBA）混合两种颜色——边界自然渐变。
  - 或单材质节点用 Geometry Position 分离坐标做 smoothstep 遮罩。
- **内耳粉**：直接在同一耳朵放样 mesh 里给朝向内前侧的扇面分面 `material_index=1`（内耳粉色材质），不要另外摆粉色椭球——位置稍偏就会像两颗珠子飘在头顶！
- **毛发/绒感质感**：Principled BSDF 设 `Subsurface Weight=0.14`（次表面透光显软嫩）、`Roughness=0.52`、`Coat Weight=0.06`，再用 `Noise Texture (Scale=65)` → `Bump (Strength=0.06, Distance=0.015)` 接 `Normal` 做细微绒感。
- **眼睛有神三件套**：虹膜球（Roughness 0.12, Coat Weight 0.8）+ 略凸出的深色瞳孔球 + 左上角白色自发光小高光球（`Emission Strength=2.0`）；眼睛要**嵌进头骨里**（别像弹珠浮在脸上），外圈加一圈奶油色眼窝底托过渡。
- 新建材质默认已启用节点（**不要写 `m.use_nodes=True`**，5.3 会刷 DeprecationWarning）；Principled BSDF 参数用 `Base Color`/`Subsurface Weight`/`Transmission Weight`/`Coat Weight`/`Specular IOR Level` 等 5.3 实测名。

### 0.3 现成可跑通的小猫放样模板（Blender 5.3 实测通过）
直接拉取完整可运行模板脚本，改 `body_rings` 比例或耳高、配色就能衍生兔子（长耳环更高）、小狗（吻部前伸凸出）、柴犬等：
```
skill(action='resource', name='blender-modeling', path='cat_loft_example.py')
```
拿到源码后直接把整段作为 `blender_run` 的 `script` 执行（记得**从零建模时 `blend` 留空 `""`，`save_as` 填如 `cat.blend`**），然后按下面 0.4 自检迭代。

### 0.4 强制视觉自检闭环（以前盲写代码是建模丑的根源）
1. 建模保存后，必须渲染多视角总览：`blender_render(blend='cat.blend', output='cat_render.png', resolution=960, views='multi')`。
   - `views='multi'` 会返回 `sheet` 字段（自动拼好的 iso/front/side/top 2×2 四视角图路径）。
2. **立刻用 `preview_file` 真的看图**：
   ```
   preview_file(path='<返回的 sheet 路径>', question='这只猫哪里不像猫？重点检查眼睛凸出、耳朵粘连、四肢僵硬、尾巴穿模和比例失调')
   ```
   `preview_file` 会把图片交给视觉模型看真实像素，返回具体缺陷清单（这一步最多花几秒，不花用户闲聊 token，免费 Dots 视觉即可跑）。
3. **根据视觉反馈改 1~2 轮**：每次只修视觉模型指出的前 2~3 个最影响颜值的问题（比如「眼球太凸」就调眼球中心 y 坐标，「腿是直圆柱」就把腿改成上粗下细或带袜口渐变），改完重新 `blender_render` + `preview_file` 确认，再交付！
4. 交付时给出 `.blend` 路径、最终预览图路径，并提示用户在聊天卡片里直接点「预览」查看大图。

### 0.5 Metaball 与布尔避坑（真机踩过）
- **慎用 Metaball 做精细小部件**：MetaBall 元素 `radius`/`stiffness` 或场景 `threshold` 不合适时，转网格后小部件会**完全消失（0 顶点）**（真机出现过 4 个脚趾 0 顶点）。若必须用，`bpy.ops.object.convert(target='MESH')` 后务必 `assert len(obj.data.vertices) > 50` 检查，或干脆改用放样肉柱。
- 布尔 `BOOLEAN` 前先 `transform_apply(scale=True)`，布尔后重算法线防黑面，硬边再用 Bevel + `shade_smooth_by_angle`。

---


## 附：工业/产品硬表面建模进阶（杯子/耳机/3C 外壳）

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

## 5. 渲染回看自查清单（每次改完必须过一遍，配合 views='multi' + preview_file 自动看图）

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