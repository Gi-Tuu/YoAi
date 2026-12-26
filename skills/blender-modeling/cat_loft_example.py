import bpy
import math
import os
from mathutils import Vector

bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)
for block in list(bpy.data.meshes):
    if block.users == 0:
        bpy.data.meshes.remove(block)

sc = bpy.context.scene
sc.render.engine = "BLENDER_EEVEE"
sc.render.resolution_x = 960
sc.render.resolution_y = 960
sc.render.resolution_percentage = 100
sc.render.image_settings.file_format = "PNG"
sc.render.film_transparent = False

def make_mat(name, rgba, rough=0.5, sss=0.0, coat=0.0):
    m = bpy.data.materials.new(name)
    bsdf = m.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = rgba
    bsdf.inputs["Roughness"].default_value = rough
    bsdf.inputs["Subsurface Weight"].default_value = sss
    bsdf.inputs["Coat Weight"].default_value = coat
    return m, bsdf

# 主体双色材质：用网格自定义属性 cream_mask (0~1) 平滑插值混合橘色与奶白，绝无硬边锯齿
fur_body, bsdf_b = make_mat("Fur_BodyGradient", (0.88, 0.58, 0.30, 1.0), rough=0.52, sss=0.14, coat=0.06)
nt = fur_body.node_tree
attr = nt.nodes.new("ShaderNodeAttribute")
attr.attribute_name = "cream_mask"
mix_col = nt.nodes.new("ShaderNodeMix")
mix_col.data_type = "RGBA"
mix_col.inputs["A"].default_value = (0.86, 0.55, 0.27, 1.0)   # 奶油橘
mix_col.inputs["B"].default_value = (0.97, 0.93, 0.86, 1.0)   # 奶白
nt.links.new(attr.outputs["Fac"], mix_col.inputs["Factor"])
nt.links.new(mix_col.outputs["Result"], bsdf_b.inputs["Base Color"])
noise = nt.nodes.new("ShaderNodeTexNoise")
noise.inputs["Scale"].default_value = 65.0
noise.inputs["Detail"].default_value = 3.0
bump = nt.nodes.new("ShaderNodeBump")
bump.inputs["Strength"].default_value = 0.06
bump.inputs["Distance"].default_value = 0.015
nt.links.new(noise.outputs["Fac"], bump.inputs["Height"])
nt.links.new(bump.outputs["Normal"], bsdf_b.inputs["Normal"])

fur_orange, _ = make_mat("Fur_OrangePlain", (0.86, 0.55, 0.27, 1.0), rough=0.52, sss=0.14, coat=0.06)
fur_cream, _ = make_mat("Fur_MilkCream", (0.97, 0.93, 0.86, 1.0), rough=0.55, sss=0.12)
ear_inner_mat, _ = make_mat("EarInner_SoftPink", (0.92, 0.60, 0.58, 1.0), rough=0.62, sss=0.15)
pink_nose, _ = make_mat("Nose_Rose", (0.86, 0.34, 0.38, 1.0), rough=0.28, coat=0.4)
eye_mat, _ = make_mat("Iris_JadeAmber", (0.22, 0.48, 0.26, 1.0), rough=0.10, coat=1.0)
pupil_mat, _ = make_mat("Pupil_Black", (0.015, 0.015, 0.02, 1.0), rough=0.08, coat=1.0)
spark_mat, _ = make_mat("Eye_Spark", (1, 1, 1, 1), rough=0.1)
spark_mat.node_tree.nodes["Principled BSDF"].inputs["Emission Color"].default_value = (1, 1, 1, 1)
spark_mat.node_tree.nodes["Principled BSDF"].inputs["Emission Strength"].default_value = 2.0
line_mat, _ = make_mat("Line_Choco", (0.25, 0.12, 0.08, 1.0), rough=0.6)
stripe_mat, _ = make_mat("Stripe_Ginger", (0.66, 0.36, 0.13, 1.0), rough=0.55)
floor_mat, _ = make_mat("Stage_Slate", (0.26, 0.28, 0.31, 1.0), rough=0.8)

def loft(name, rings, seg=48, mats=None, mask_fn=None, seg_mat_fn=None, subsurf=2):
    """轮廓环放样（含密排收口环平滑极点）。rings: [(cx, cy, cz, rx, ry), ...]"""
    verts, faces = [], []
    n = len(rings)
    for (cx, cy, cz, rx, ry) in rings:
        for j in range(seg):
            a = 2.0 * math.pi * j / seg
            verts.append((cx + rx * math.cos(a), cy + ry * math.sin(a), cz))
    bot_idx = len(verts)
    verts.append((rings[0][0], rings[0][1], rings[0][2] - 0.04))
    top_idx = len(verts)
    verts.append((rings[-1][0], rings[-1][1], rings[-1][2] + 0.04))
    face_seg_idx = []
    for i in range(n - 1):
        for j in range(seg):
            jn = (j + 1) % seg
            faces.append((i * seg + j, i * seg + jn, (i + 1) * seg + jn, (i + 1) * seg + j))
            face_seg_idx.append((i, j))
    for j in range(seg):
        jn = (j + 1) % seg
        faces.append((bot_idx, jn, j)); face_seg_idx.append((0, j))
        faces.append((top_idx, (n - 1) * seg + j, (n - 1) * seg + jn)); face_seg_idx.append((n - 2, j))
    me = bpy.data.meshes.new(name + "_Mesh")
    me.from_pydata(verts, [], faces)
    me.update()
    # 顶点法线外朝（确保面朝向正确）
    for poly in me.polygons:
        poly.use_smooth = True
    obj = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(obj)
    if mats:
        for m in mats:
            obj.data.materials.append(m)
    if mask_fn is not None:
        # 顶点级 FLOAT 属性（按顶点坐标计算连续 0~1 权重，Subsurf 自动平滑插值）
        vg = me.attributes.new(name="cream_mask", type="FLOAT", domain="POINT")
        for v in me.vertices:
            vg.data[v.index].value = float(mask_fn(v.co))
    if seg_mat_fn is not None:
        for poly, (i, j) in zip(me.polygons, face_seg_idx):
            mi = seg_mat_fn(i, j)
            if mi is not None:
                poly.material_index = mi
    mod = obj.modifiers.new("Subsurf", "SUBSURF")
    mod.levels = subsurf
    mod.render_levels = subsurf
    return obj

def smooth_mask(val, lo, hi):
    t = max(0.0, min(1.0, (val - lo) / (hi - lo)))
    return t * t * (3 - 2 * t)

def curve_tube(name, pts, bevel=0.05, radii=None, mat=None):
    cu = bpy.data.curves.new(name + "_Curve", "CURVE")
    cu.dimensions = "3D"
    cu.resolution_u = 16
    cu.bevel_depth = bevel
    cu.bevel_resolution = 5
    cu.use_fill_caps = True
    sp = cu.splines.new("BEZIER")
    sp.bezier_points.add(len(pts) - 1)
    for i, p in enumerate(pts):
        bp = sp.bezier_points[i]
        bp.co = p
        bp.handle_left_type = "AUTO"; bp.handle_right_type = "AUTO"
        bp.radius = radii[i] if radii else 1.0
    obj = bpy.data.objects.new(name, cu)
    bpy.context.collection.objects.link(obj)
    if mat:
        obj.data.materials.append(mat)
    return obj

def uv_ellipsoid(name, loc, scale, mat, seg=32, rings=20):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=seg, ring_count=rings, radius=1.0, location=loc)
    o = bpy.context.active_object
    o.name = name; o.scale = scale
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    o.data.materials.append(mat)
    for p in o.data.polygons:
        p.use_smooth = True
    return o

# 1. 躯干+头颈一体：首尾各加密 4 层渐缩环（半径按平方根平滑趋近 0）→ 圆润球面收口无尖角
base_profile = [
    (0.0,  0.10, 0.24, 0.85, 0.90),
    (0.0,  0.13, 0.42, 1.16, 1.22),
    (0.0,  0.13, 0.80, 1.25, 1.31),
    (0.0,  0.11, 1.22, 1.17, 1.22),
    (0.0,  0.07, 1.65, 1.03, 1.06),
    (0.0,  0.03, 2.05, 1.05, 1.05),
    (0.0, -0.02, 2.34, 0.84, 0.82),   # 颈部微收
    (0.0, -0.05, 2.56, 0.97, 0.93),   # 腮部起势
    (0.0, -0.05, 2.84, 1.10, 1.00),   # 双腮最宽
    (0.0, -0.04, 3.12, 0.96, 0.88),   # 额头
]
# 底部密排收口环
bot_close = [(0.0, 0.10, 0.20, r, r * 1.03) for r in (0.50, 0.26, 0.10, 0.025)]
# 顶部密排收口环
top_close = [(0.0, -0.03, 3.26, 0.74, 0.66), (0.0, -0.03, 3.36, 0.50, 0.45), (0.0, -0.03, 3.42, 0.26, 0.24), (0.0, -0.03, 3.45, 0.08, 0.07)]
body_rings = bot_close + base_profile + top_close

def belly_mask(co):
    # 前侧 (y < -0.2) 且高度在 0.35~2.15 之间平滑渐变，加上嘴套小椭圆
    zband = smooth_mask(co.z, 0.30, 0.62) * (1.0 - smooth_mask(co.z, 1.85, 2.20))
    front = 1.0 - smooth_mask(co.y, -0.75, -0.15)
    width = 1.0 - smooth_mask(abs(co.x), 0.45, 0.85)
    belly = zband * front * width
    mz = ((co.z - 2.57) / 0.19) ** 2 + (co.x / 0.36) ** 2
    muzzle = max(0.0, 1.0 - mz) * 1.6 if co.y < -0.80 else 0.0
    return max(0.0, min(1.0, max(belly, muzzle)))

loft("Cat_BodyHead", body_rings, seg=64, mats=[fur_body], mask_fn=belly_mask, subsurf=2)

# 2. 圆润猫耳：单网格，内侧扇面直接给粉色材质索引（不贴外物，绝不飘珠子）
for side, sx in (("L", -1.0), ("R", 1.0)):
    ear_rings = [
        (sx * 0.60, 0.00, 3.20, 0.34, 0.23),
        (sx * 0.68, -0.01, 3.36, 0.32, 0.21),
        (sx * 0.77, -0.03, 3.55, 0.24, 0.16),
        (sx * 0.86, -0.04, 3.73, 0.15, 0.10),
        (sx * 0.92, -0.05, 3.86, 0.07, 0.05),
        (sx * 0.95, -0.05, 3.92, 0.02, 0.018),
    ]
    # 内耳扇形（j 索引对应 sin(a) < -0.35，即 -Y 前侧，中间段环）
    def ear_seg_mat(i, j, seg=32):
        a = 2.0 * math.pi * (j + 0.5) / seg
        if 1 <= i <= 3 and math.sin(a) < -0.42:
            return 1
        return 0
    loft(f"Cat_Ear_{side}", ear_rings, seg=32, mats=[fur_orange, ear_inner_mat], seg_mat_fn=ear_seg_mat, subsurf=2)

# 3. 眼睛：自然嵌入脸部表面（眼球不要凸出太多）+ 琥珀绿虹膜 + 黑瞳 + 高光
for side, sx in (("L", -1.0), ("R", 1.0)):
    ex, ey, ez = sx * 0.42, -0.77, 2.96
    uv_ellipsoid(f"EyeRim_{side}", (ex, ey + 0.06, ez), (0.26, 0.13, 0.28), fur_cream)
    uv_ellipsoid(f"Eye_{side}", (ex, ey - 0.05, ez), (0.215, 0.115, 0.245), eye_mat)
    uv_ellipsoid(f"Pupil_{side}", (ex + sx * 0.01, ey - 0.145, ez), (0.108, 0.035, 0.145), pupil_mat)
    uv_ellipsoid(f"Spark_{side}", (ex - sx * 0.055, ey - 0.18, ez + 0.08), (0.044, 0.02, 0.044), spark_mat, seg=16, rings=10)

# 4. 鼻头 + 清晰 ω 猫嘴（贴在嘴套表面外侧）+ 胡须
uv_ellipsoid("Cat_Nose", (0.0, -1.045, 2.71), (0.125, 0.085, 0.088), pink_nose)
for side, sx in (("L", -1.0), ("R", 1.0)):
    curve_tube(f"Mouth_{side}", [(0.0, -1.07, 2.66), (sx * 0.12, -1.065, 2.575), (sx * 0.25, -1.02, 2.60)], bevel=0.022, mat=line_mat)
    for wi, dz in enumerate((0.06, 0.0, -0.06)):
        curve_tube(f"Whisker_{side}_{wi}", [(sx * 0.44, -0.98, 2.65 + dz), (sx * 0.85, -0.92, 2.67 + dz * 1.3), (sx * 1.25, -0.82, 2.63 + dz * 2.0)], bevel=0.010, radii=[1.0, 0.7, 0.18], mat=fur_cream)

# 5. 前腿：位置略前移露出肚皮轮廓外，脚尖圆润朝前
for side, sx in (("L", -1.0), ("R", 1.0)):
    leg_rings = [
        (sx * 0.48, -1.02, 0.24, 0.27, 0.31),
        (sx * 0.48, -0.99, 0.44, 0.23, 0.25),
        (sx * 0.47, -0.92, 0.88, 0.24, 0.26),
        (sx * 0.46, -0.78, 1.38, 0.28, 0.30),
    ]
    loft(f"Foreleg_{side}", leg_rings, seg=32, mats=[fur_body], mask_fn=lambda co: 1.0 - smooth_mask(co.z, 0.34, 0.56), subsurf=2)

# 6. 尾巴：沿三维 Catmull-Rom 中心线放样一体成型（无接缝、无白球，尾尖用 cream_mask 渐变）
def sample_catmull(pts, per_seg=10):
    P = [Vector(p) for p in pts]
    ext = [P[0] * 2 - P[1]] + P + [P[-1] * 2 - P[-2]]
    out = []
    for i in range(1, len(ext) - 2):
        p0, p1, p2, p3 = ext[i - 1], ext[i], ext[i + 1], ext[i + 2]
        for k in range(per_seg):
            t = k / float(per_seg)
            v = 0.5 * ((2 * p1) + (-p0 + p2) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t * t + (-p0 + 3 * p1 - 3 * p2 + p3) * t ** 3)
            out.append(v)
    out.append(P[-1])
    return out

def loft_tube(name, ctrl_pts, radius_fn, mask_fn=None, seg=28, subsurf=2):
    centers = sample_catmull(ctrl_pts, per_seg=8)
    rings = []
    n = len(centers)
    for i, c in enumerate(centers):
        tangent = (centers[min(n - 1, i + 1)] - centers[max(0, i - 1)]).normalized()
        # 与 tangent 垂直的稳定法向平面
        up = Vector((0, 0, 1)) if abs(tangent.z) < 0.92 else Vector((1, 0, 0))
        u = tangent.cross(up).normalized()
        v = tangent.cross(u).normalized()
        r = radius_fn(i / float(n - 1))
        ring = [(c, u, v, r)]
        rings.append((c, u, v, r))
    # 自定义任意朝向环放样
    verts, faces = [], []
    for (c, u, v, r) in rings:
        for j in range(seg):
            a = 2.0 * math.pi * j / seg
            p = c + (u * math.cos(a) + v * math.sin(a)) * r
            verts.append((p.x, p.y, p.z))
    for i in range(n - 1):
        for j in range(seg):
            jn = (j + 1) % seg
            faces.append((i * seg + j, i * seg + jn, (i + 1) * seg + jn, (i + 1) * seg + j))
    b_idx = len(verts); verts.append(tuple(centers[0] * 2 - centers[1]))
    t_idx = len(verts); verts.append(tuple(centers[-1] * 2 - centers[-2]))
    for j in range(seg):
        jn = (j + 1) % seg
        faces.append((b_idx, jn, j)); faces.append((t_idx, (n - 1) * seg + j, (n - 1) * seg + jn))
    me = bpy.data.meshes.new(name + "_Mesh"); me.from_pydata(verts, [], faces); me.update()
    for p in me.polygons:
        p.use_smooth = True
    obj = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(obj)
    obj.data.materials.append(fur_body)
    if mask_fn is not None:
        vg = me.attributes.new(name="cream_mask", type="FLOAT", domain="POINT")
        # 按沿环序号比例映射遮罩
        for i in range(n):
            mval = float(mask_fn(i / float(n - 1)))
            for j in range(seg):
                vg.data[i * seg + j].value = mval
    mod = obj.modifiers.new("Subsurf", "SUBSURF"); mod.levels = subsurf; mod.render_levels = subsurf
    return obj

loft_tube("Cat_Tail",
          [(0.05, 0.95, 0.45), (0.35, 1.45, 0.30), (1.02, 1.50, 0.20), (1.56, 1.05, 0.26), (1.72, 0.58, 0.62), (1.60, 0.44, 1.10), (1.42, 0.46, 1.38)],
          radius_fn=lambda t: 0.23 * (1.0 - 0.55 * t) * (1.0 - 0.35 * smooth_mask(t, 0.92, 1.0)),
          mask_fn=lambda t: smooth_mask(t, 0.62, 0.80))

# 7. 额头保持干净渐晕（不画生硬贴线，避免视觉像折痕）

# 8. 圆角展台 + 三点柔光 + 背景
bpy.ops.mesh.primitive_cylinder_add(vertices=96, radius=3.3, depth=0.24, location=(0.0, 0.0, -0.03))
stage = bpy.context.active_object
stage.name = "Stage"
stage.data.materials.append(floor_mat)
bev = stage.modifiers.new("Bevel", "BEVEL"); bev.width = 0.11; bev.segments = 5
bpy.ops.object.shade_smooth_by_angle()

world = bpy.data.worlds.new("StudioWorld")
sc.world = world
world.use_nodes = True
bg = world.node_tree.nodes.get("Background")
bg.inputs["Color"].default_value = (0.30, 0.32, 0.35, 1.0)
bg.inputs["Strength"].default_value = 0.5

def area_light(name, loc, energy, size, color):
    ld = bpy.data.lights.new(name, type="AREA")
    ld.energy = energy; ld.shape = "DISK"; ld.size = size; ld.color = color
    lo = bpy.data.objects.new(name, ld)
    bpy.context.collection.objects.link(lo)
    lo.location = loc
    lo.rotation_euler = (Vector((0, 0, 1.85)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()

area_light("Key", (-4.2, -5.0, 6.2), 780, 5.0, (1.0, 0.95, 0.88))
area_light("Fill", (4.8, -3.8, 3.8), 360, 6.0, (0.86, 0.92, 1.0))
area_light("Rim", (2.5, 4.5, 5.2), 680, 4.0, (1.0, 0.88, 0.72))

cam_data = bpy.data.cameras.new("HeroCam"); cam_data.lens = 52
cam = bpy.data.objects.new("HeroCam", cam_data)
bpy.context.collection.objects.link(cam)
cam.location = (4.6, -8.4, 4.2)
cam.rotation_euler = (Vector((0.1, 0.0, 1.85)) - cam.location).to_track_quat("-Z", "Y").to_euler()
sc.camera = cam

out_dir = os.environ.get("YOAI_MODEL_OUT") or os.getcwd()
os.makedirs(out_dir, exist_ok=True)
out_png = os.path.join(out_dir, "cat_loft_example.png")
sc.render.filepath = out_png
bpy.ops.render.render(write_still=True)
# 保存 blend 供后续多视角测试
bpy.ops.wm.save_as_mainfile(filepath=os.path.join(out_dir, "cat_loft_example.blend"))
print("YOAI_LOFT_V2_OK", out_png)
