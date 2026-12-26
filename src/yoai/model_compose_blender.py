"""Blender 结构化建模执行器：模型只给部件参数 JSON，工具保证几何法线、材质、灯光与取景正确。"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


# 在 Blender 内执行的预置建模引擎（不依赖模型手写 bpy 细节）
BLENDER_ENGINE_PY = r'''
import bpy, bmesh, json, math
from pathlib import Path
from mathutils import Vector, Matrix
from mathutils.bvhtree import BVHTree

P = json.loads({params_json!r})

def out(obj):
    print("<<<YOAI_JSON>>>" + json.dumps(obj, ensure_ascii=False) + "<<<END_YOAI_JSON>>>")

def fail(msg):
    out({"ok": False, "error": str(msg)})
    raise SystemExit(1)

try:
    bpy.ops.wm.read_factory_settings(use_empty=True)
except Exception:
    pass

# ---------------- 材质预设 ----------------
_MAT_CACHE = {}

def _hex_to_linear(c):
    def f(x):
        x = max(0.0, min(1.0, float(x)))
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4
    return (f(c[0]), f(c[1]), f(c[2]), 1.0)

def make_mat(name, spec):
    if name in _MAT_CACHE:
        return _MAT_CACHE[name]
    spec = spec or {}
    kind = str(spec.get("kind", "matte")).lower()
    col = spec.get("color", [0.8, 0.6, 0.4])
    m = bpy.data.materials.new(name=name)
    try:
        m.use_nodes = True
    except Exception:
        pass
    bsdf = m.node_tree.nodes.get("Principled BSDF") if m.node_tree else None
    if bsdf:
        bsdf.inputs["Base Color"].default_value = _hex_to_linear(col)
        def seti(k, v):
            if k in bsdf.inputs:
                bsdf.inputs[k].default_value = v
        seti("Roughness", float(spec.get("roughness", 0.5)))
        if kind == "fur":
            seti("Roughness", float(spec.get("roughness", 0.8)))
            seti("Subsurface Weight", 0.03)
            seti("Subsurface Scale", 0.02)
            seti("Sheen Weight", 0.1)
            seti("Sheen Roughness", 0.6)
        elif kind == "skin":
            seti("Roughness", 0.45)
            seti("Subsurface Weight", 0.25)
            seti("Subsurface Scale", 0.05)
        elif kind == "car_paint":
            seti("Metallic", 0.6)
            seti("Roughness", float(spec.get("roughness", 0.22)))
            seti("Coat Weight", 1.0)
            seti("Coat Roughness", 0.05)
        elif kind == "metal":
            seti("Metallic", 0.92)
            seti("Roughness", float(spec.get("roughness", 0.26)))
        elif kind == "plastic":
            seti("Roughness", 0.3)
            seti("Coat Weight", 0.6)
            seti("Coat Roughness", 0.2)
        elif kind == "glass":
            seti("Roughness", 0.06)
            seti("Transmission Weight", 0.88)
            seti("IOR", 1.45)
            seti("Base Color", _hex_to_linear(spec.get("color", [0.18, 0.22, 0.28])))
        elif kind == "eye":
            seti("Roughness", 0.06)
            seti("Coat Weight", 1.0)
            seti("Coat Roughness", 0.02)
            seti("Specular IOR Level", 0.6)
        elif kind == "rubber":
            seti("Roughness", 0.85)
        elif kind == "emissive":
            seti("Emission Color", _hex_to_linear(col))
            seti("Emission Strength", float(spec.get("emission", spec.get("strength", 4.0))))
            seti("Roughness", 0.3)
    _MAT_CACHE[name] = m
    return m

DEFAULT_MATS = {
    "_rubber": {"kind": "rubber", "color": [0.07, 0.07, 0.08]},
    "_hub": {"kind": "metal", "color": [0.78, 0.8, 0.84], "roughness": 0.25},
    "_dark": {"kind": "matte", "color": [0.12, 0.12, 0.14]},
}

user_mats = P.get("materials") or {}
all_mats = dict(DEFAULT_MATS)
for k, v in user_mats.items():
    all_mats[str(k)] = v
# 若材质 spec 是颜色数组简写，自动补 kind=matte
for k in list(all_mats.keys()):
    if isinstance(all_mats[k], list):
        all_mats[k] = {"kind": "matte", "color": all_mats[k]}

def get_mat(ref, default_spec=None):
    if isinstance(ref, dict):
        return make_mat("_inline_" + str(abs(hash(json.dumps(ref, sort_keys=True)))), ref)
    key = str(ref or "")
    if key and key in all_mats:
        return make_mat(key, all_mats[key])
    if default_spec:
        return make_mat("_def_" + str(len(_MAT_CACHE)), default_spec)
    return make_mat("_fallback", {"kind": "matte", "color": [0.72, 0.55, 0.38]})

def link_obj(obj, collection=None):
    (collection or bpy.context.scene.collection).objects.link(obj)
    return obj

# 平滑工具：兼容 5.3
def smooth_mesh(obj, angle_deg=60):
    if obj.type != "MESH":
        return
    for p in obj.data.polygons:
        p.use_smooth = True
    try:
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.shade_smooth_by_angle(angle=math.radians(angle_deg))
    except Exception:
        try:
            for mod in list(obj.modifiers):
                if mod.type == "NODES":
                    obj.modifiers.remove(mod)
        except Exception:
            pass

# ---------------- 自适应截面放样（模型只给环中心与半宽/半高） ----------------
def _catmull_vec(p0, p1, p2, p3, t):
    t2, t3 = t * t, t * t * t
    return 0.5 * ((2 * p1) + (-p0 + p2) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t2 + (-p0 + 3 * p1 - 3 * p2 + p3) * t3)

def _catmull_f(p0, p1, p2, p3, t):
    t2, t3 = t * t, t * t * t
    return 0.5 * ((2 * p1) + (-p0 + p2) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t2 + (-p0 + 3 * p1 - 3 * p2 + p3) * t3)

def _interp_rings(raw_rings, subdiv=5):
    # 中心与半径均用分段线性插值加密：绝不过冲自交，圆滑交给 Subsurf 修饰器（鲁棒无帽檐）
    centers = [Vector((float(r[0]), float(r[1]), float(r[2]))) for r in raw_rings]
    rads = [(max(0.005, float(r[3])), max(0.005, float(r[4]))) for r in raw_rings]
    n = len(centers)
    if n < 2:
        fail("loft 至少需要 2 个截面环")
    out_c, out_r = [], []
    for i in range(n - 1):
        c1, c2 = centers[i], centers[i + 1]
        r1, r2 = rads[i], rads[i + 1]
        for s in range(subdiv):
            t = s / float(subdiv)
            out_c.append(c1.lerp(c2, t))
            out_r.append((max(0.005, r1[0] + (r2[0] - r1[0]) * t), max(0.005, r1[1] + (r2[1] - r1[1]) * t)))
    out_c.append(centers[-1])
    out_r.append(rads[-1])
    return out_c, out_r

def build_loft(name, part):
    rings = part.get("rings") or []
    if len(rings) < 2:
        fail(f"loft {name} 的 rings 至少需要 2 项")
    seg = max(12, min(48, int(part.get("segments", 28))))
    roundness = float(part.get("roundness", 0.85))
    centers, rads = _interp_rings(rings, subdiv=4)
    # 首尾自动插入渐缩小环，避免大半径平切扇形盖形成「帽檐/面饼」棱线
    t0 = (centers[1] - centers[0])
    t1 = (centers[-1] - centers[-2])
    d0 = max(0.02, t0.length * 0.28)
    d1 = max(0.02, t1.length * 0.28)
    t0_dir = t0.normalized() if t0.length > 1e-6 else Vector((0, 0, -1))
    t1_dir = t1.normalized() if t1.length > 1e-6 else Vector((0, 0, 1))
    c_start = centers[0] - t0_dir * d0 * 0.8
    c_end = centers[-1] + t1_dir * d1 * 0.8
    r_start = (max(0.006, rads[0][0] * 0.32), max(0.006, rads[0][1] * 0.32))
    r_end = (max(0.006, rads[-1][0] * 0.32), max(0.006, rads[-1][1] * 0.32))
    centers = [c_start, centers[0].lerp(c_start, 0.35)] + centers[1:-1] + [centers[-1].lerp(c_end, 0.35), c_end]
    rads = [r_start, (rads[0][0] * 0.78, rads[0][1] * 0.78)] + rads[1:-1] + [(rads[-1][0] * 0.78, rads[-1][1] * 0.78), r_end]
    m = len(centers)
    tangents = []
    for i in range(m):
        p_prev = centers[max(0, i - 1)]
        p_next = centers[min(m - 1, i + 1)]
        T = (p_next - p_prev)
        if T.length < 1e-6:
            T = tangents[-1].copy() if tangents else Vector((0, 0, 1))
        tangents.append(T.normalized())
    t_first = tangents[0]
    up_seed = Vector((0, 0, 1)) if abs(t_first.z) < 0.98 else Vector((0, 1, 0))
    u0 = t_first.cross(up_seed)
    if u0.length < 1e-5:
        u0 = Vector((1, 0, 0))
    u0.normalize()
    # 平行传输标架：U_i 由 U_{i-1} 沿切向最小旋转传递并正交化，绝不跳轴扭转
    us = [u0]
    for i in range(1, m):
        tp, tc = tangents[i - 1], tangents[i]
        axis = tp.cross(tc)
        if axis.length < 1e-6:
            u_cur = us[-1].copy()
        else:
            rot_m = Matrix.Rotation(math.atan2(axis.length, max(-1.0, min(1.0, tp.dot(tc)))), 3, axis.normalized())
            u_cur = rot_m @ us[-1]
        u_cur = u_cur - tc * u_cur.dot(tc)
        if u_cur.length < 1e-5:
            u_cur = us[-1].copy()
        u_cur.normalize()
        us.append(u_cur)

    verts = []
    for i in range(m):
        T = tangents[i]
        U = us[i]
        V = T.cross(U).normalized()
        rx, ry = rads[i]
        for j in range(seg):
            theta = 2.0 * math.pi * j / seg
            ct, st = math.cos(theta), math.sin(theta)
            k_exp = 0.18 + 0.82 * max(0.0, min(1.0, roundness))  # 0->方肩竖直侧壁(超椭圆)，1->正圆椭圆
            sx = math.copysign(abs(ct) ** k_exp, ct)
            sy = math.copysign(abs(st) ** k_exp, st)
            verts.append(centers[i] + U * (rx * sx) + V * (ry * sy))

    faces = []
    for i in range(m - 1):
        for j in range(seg):
            a = i * seg + j
            b = i * seg + (j + 1) % seg
            c = (i + 1) * seg + (j + 1) % seg
            d = (i + 1) * seg + j
            faces.append((a, b, c, d))
    # 首尾收口：加极短过渡小环+封口面，避免大平面扇形折痕
    cap0 = len(verts)
    verts.append(centers[0])
    cap1 = len(verts)
    verts.append(centers[-1])
    for j in range(seg):
        faces.append((cap0, (j + 1) % seg, j))
        base = (m - 1) * seg
        faces.append((cap1, base + j, base + (j + 1) % seg))

    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata([tuple(v) for v in verts], [], faces)
    mesh.update()
    # bmesh 强制重算法线朝外（封闭体绝不受模型参数绕序影响）
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=0.0002)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    obj = link_obj(bpy.data.objects.new(name, mesh))
    if part.get("location"):
        obj.location = Vector(part["location"])
    obj.rotation_mode = "XYZ"
    if part.get("rotation_deg"):
        obj.rotation_euler = [math.radians(float(x)) for x in part["rotation_deg"]]

    # 每个带 belly 渐变的部件用独立克隆材质，避免多部件共享材质互相覆盖节点树
    src_mat = get_mat(part.get("mat"), part.get("material_spec"))
    mat = src_mat.copy() if part.get("belly") else src_mat
    if part.get("belly"):
        mat.name = (src_mat.name + "_belly_" + name)[:60]
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    # 可选肚皮/底部柔和渐变混色（belly: {"color":[r,g,b], "axis":"z", "min":0.0, "max":0.5}）
    belly = part.get("belly")
    if isinstance(belly, dict) and mat.node_tree:
        nt = mat.node_tree
        bsdf = nt.nodes.get("Principled BSDF")
        if bsdf:
            attr = nt.nodes.new("ShaderNodeAttribute")
            attr.attribute_name = "cream_mask"
            mix = nt.nodes.new("ShaderNodeMix")
            mix.data_type = "RGBA"
            base_c = list(bsdf.inputs["Base Color"].default_value)
            bc = _hex_to_linear(belly.get("color", [0.97, 0.93, 0.85]))
            mix.inputs[6].default_value = base_c
            mix.inputs[7].default_value = bc
            nt.links.new(attr.outputs["Fac"], mix.inputs[0])
            nt.links.new(mix.outputs[2], bsdf.inputs["Base Color"])
            # 写顶点属性：按世界 Z（或指定 axis 的世界坐标）归一化渐晕
            axis = str(belly.get("axis", "z")).lower()
            coords = []
            for v in obj.data.vertices:
                w = obj.matrix_world @ v.co
                coords.append(w.z if axis == "z" else (w.x if axis == "x" else w.y))
            lo = float(belly.get("min", min(coords) + 0.1 * (max(coords) - min(coords) + 1e-6)))
            hi = float(belly.get("max", min(coords) + 0.55 * (max(coords) - min(coords) + 1e-6)))
            attr_layer = obj.data.attributes.new(name="cream_mask", type="FLOAT", domain="POINT")
            for idx, val in enumerate(coords):
                t = (val - lo) / max(1e-5, hi - lo)
                t = max(0.0, min(1.0, 1.0 - t))
                # smoothstep 柔化
                val_m = t * t * (3.0 - 2.0 * t)
                attr_layer.data[idx].value = val_m

    smooth_mesh(obj)
    if part.get("subsurf", True) is not False:
        mod = obj.modifiers.new("subsurf", "SUBSURF")
        mod.levels = 1
        mod.render_levels = int(part.get("subsurf_levels", 2))
    return [obj]

# ---------------- 轮廓挤出（模型给 2D 侧轮廓点） ----------------
def build_extrude(name, part):
    pts = part.get("points") or []
    if len(pts) < 3:
        fail(f"extrude {name} 的 points 至少 3 个点")
    depth = float(part.get("depth", 1.0))
    bevel = max(0.0, float(part.get("bevel", 0.08)))
    axis = str(part.get("axis", "y")).lower()
    # 将 2D 点 (u,v) 映射到垂直于 axis 的平面
    bm = bmesh.new()
    verts2d = []
    for u, v in pts:
        u, v = float(u), float(v)
        if axis == "y":
            co = (u, -depth / 2.0, v)  # 侧面轮廓 (x, z)，沿 Y 厚度挤出，中心在 y=0
        elif axis == "z":
            co = (u, v, -depth / 2.0)
        else:  # axis == x
            co = (-depth / 2.0, u, v)
        verts2d.append(bm.verts.new(co))
    face = bm.faces.new(verts2d)
    bmesh.ops.recalc_face_normals(bm, faces=[face])
    res = bmesh.ops.extrude_face_region(bm, geom=[face])
    ext_verts = [g for g in res["geom"] if isinstance(g, bmesh.types.BMVert)]
    # 沿法向推 depth
    n = face.normal.copy()
    bmesh.ops.translate(bm, vec=n * depth, verts=ext_verts)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    if bevel > 0:
        try:
            edges = [e for e in bm.edges if all(isinstance(v, bmesh.types.BMVert) for v in e.verts)]
            bmesh.ops.bevel(bm, geom=edges, offset=bevel, offset_type="OFFSET", segments=3, profile=0.5, affect="EDGES")
        except Exception:
            pass
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = link_obj(bpy.data.objects.new(name, mesh))
    if part.get("location"):
        obj.location = Vector(part["location"])
    if part.get("rotation_deg"):
        obj.rotation_mode = "XYZ"
        obj.rotation_euler = [math.radians(float(x)) for x in part["rotation_deg"]]
    obj.data.materials.append(get_mat(part.get("mat")))
    smooth_mesh(obj, angle_deg=35)
    sub_lv = int(part.get("subsurf", 0) or 0)
    if sub_lv > 0:
        mod = obj.modifiers.new("subsurf", "SUBSURF")
        mod.levels = min(2, sub_lv)
        mod.render_levels = min(3, sub_lv + 1)
    return [obj]

# ---------------- 标准部件：车轮/椭球/圆管 ----------------
def build_wheel(name, part):
    r = float(part.get("radius", 0.34))
    w = float(part.get("width", 0.24))
    axis = str(part.get("axis", "y")).lower()
    loc = Vector(part.get("location") or [0, 0, 0])
    rot = (0.0, 0.0, 0.0)
    # Blender 圆柱默认沿 Z 轴；让轮轴指向目标 axis
    if axis == "y":
        rot = (math.radians(90), 0.0, 0.0)  # Z -> Y（绕 X 转 90）
    elif axis == "x":
        rot = (0.0, math.radians(90), 0.0)  # Z -> X
    else:
        rot = (0.0, 0.0, 0.0)
    created = []
    tire_mat = get_mat(part.get("tire_mat"), DEFAULT_MATS["_rubber"])
    hub_mat = get_mat(part.get("hub_mat"), DEFAULT_MATS["_hub"])
    # 轮胎（略圆润倒角圆柱）
    bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=r, depth=w, location=(0, 0, 0))
    tire = bpy.context.object
    tire.name = name + "_tire"
    # 转移到我们的 scene collection
    for c in list(tire.users_collection):
        c.objects.unlink(tire)
    link_obj(tire)
    tire.data.materials.append(tire_mat)
    mod = tire.modifiers.new("bev", "BEVEL")
    mod.width = min(0.05, r * 0.14)
    mod.segments = 3
    smooth_mesh(tire, 45)
    created.append(tire)

    # 轮毂圆盘（嵌在外侧一点，双侧可见）
    bpy.ops.mesh.primitive_cylinder_add(vertices=36, radius=r * 0.62, depth=w * 1.02, location=(0, 0, 0))
    hub = bpy.context.object
    hub.name = name + "_hub"
    for c in list(hub.users_collection):
        c.objects.unlink(hub)
    link_obj(hub)
    hub.data.materials.append(hub_mat)
    smooth_mesh(hub, 45)
    created.append(hub)

    # 5 辐条
    spokes = max(3, min(8, int(part.get("spokes", 5))))
    for s in range(spokes):
        ang = 2.0 * math.pi * s / spokes
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 0, 0))
        sp = bpy.context.object
        sp.name = f"{name}_spoke_{s}"
        for c in list(sp.users_collection):
            c.objects.unlink(sp)
        link_obj(sp)
        # 在圆柱未旋转的局部坐标系里：沿 XY 平面辐条，厚沿 Z
        sp.scale = (r * 0.52, r * 0.11, w * 1.06)
        sp.location = (math.cos(ang) * r * 0.36, math.sin(ang) * r * 0.36, 0)
        sp.rotation_euler = (0, 0, ang)
        sp.data.materials.append(hub_mat)
        created.append(sp)

    # 统一挂到 Empty 上做朝向和位移，辐条相对中心正确
    root_empty = link_obj(bpy.data.objects.new(name, None))
    root_empty.location = loc
    root_empty.rotation_euler = rot
    for o in created:
        o.parent = root_empty
    return [root_empty] + created

def build_ellipsoid(name, part):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=36, ring_count=24, radius=1.0, location=(0, 0, 0))
    obj = bpy.context.object
    obj.name = name
    for c in list(obj.users_collection):
        c.objects.unlink(obj)
    link_obj(obj)
    sc = part.get("scale") or [0.2, 0.2, 0.2]
    if isinstance(sc, (int, float)):
        sc = [float(sc)] * 3
    obj.scale = (float(sc[0]), float(sc[1]), float(sc[2]))
    if part.get("location"):
        obj.location = Vector(part["location"])
    if part.get("rotation_deg"):
        obj.rotation_mode = "XYZ"
        obj.rotation_euler = [math.radians(float(x)) for x in part["rotation_deg"]]
    obj.data.materials.append(get_mat(part.get("mat")))
    smooth_mesh(obj, 60)
    return [obj]

def build_tube(name, part):
    pts = [Vector(p) for p in (part.get("points") or [])]
    if len(pts) < 2:
        fail(f"tube {name} 需要至少 2 个点")
    r = float(part.get("radius", 0.05))
    tip_r = float(part.get("tip_radius", r * 0.6))
    cu = bpy.data.curves.new(name, "CURVE")
    cu.dimensions = "3D"
    cu.resolution_u = 12
    cu.bevel_depth = r
    cu.bevel_resolution = 5
    cu.use_fill_caps = True
    sp = cu.splines.new("NURBS")
    sp.points.add(len(pts) - 1)
    n = len(pts)
    for i, p in enumerate(pts):
        sp.points[i].co = (p.x, p.y, p.z, 1.0)
        # 末端渐细
        frac = i / max(1, n - 1)
        sp.points[i].radius = 1.0 + (tip_r / max(1e-4, r) - 1.0) * frac
    sp.use_endpoint_u = True
    sp.order_u = min(4, len(pts))
    obj = link_obj(bpy.data.objects.new(name, cu))
    if part.get("location"):
        obj.location = Vector(part["location"])
    obj.data.materials.append(get_mat(part.get("mat")))
    # 端头圆润封口小球
    tip1 = build_ellipsoid(name + "_capA", {"scale": [r * 0.95] * 3, "location": list(pts[0]), "mat": part.get("mat")})
    end_local = pts[-1]
    tip2 = build_ellipsoid(name + "_capB", {"scale": [tip_r * 0.95] * 3, "location": list(end_local), "mat": part.get("mat")})
    return [obj] + tip1 + tip2

# ---------------- 搭建部件（支持 mirror='x' 自动对称） ----------------
created_top = []
mirror_axis = str(P.get("mirror_default", "")).lower()

def spawn_part(idx, part, suffix=""):
    if not isinstance(part, dict):
        return
    t = str(part.get("type", "ellipsoid")).lower()
    nm = str(part.get("name") or f"{t}_{idx}{suffix}")
    if t == "loft":
        build_loft(nm, part)
    elif t == "extrude":
        build_extrude(nm, part)
    elif t == "wheel":
        build_wheel(nm, part)
    elif t == "ellipsoid" or t == "ball":
        build_ellipsoid(nm, part)
    elif t == "tube":
        build_tube(nm, part)
    else:
        fail(f"未知部件类型 {t}（支持 loft / extrude / wheel / ellipsoid / tube）")

for idx, pt in enumerate(P.get("parts") or []):
    spawn_part(idx, pt, "")
    mir = str(pt.get("mirror", "")).lower()
    if mir in ("x", "y"):
        axis_idx = 0 if mir == "x" else 1
        p2 = json.loads(json.dumps(pt))
        if p2.get("location"):
            p2["location"][axis_idx] = -float(p2["location"][axis_idx])
        if p2.get("rings"):
            for r in p2["rings"]:
                r[axis_idx] = -float(r[axis_idx])
        if p2.get("points") and p2.get("type") == "tube":
            for p in p2["points"]:
                p[axis_idx] = -float(p[axis_idx])
        if p2.get("points") and p2.get("type") == "extrude" and axis_idx == 0:
            for p in p2["points"]:
                p[0] = -float(p[0])
        if p2.get("rotation_deg"):
            rd = p2["rotation_deg"]
            # 镜像旋转近似：翻转相应轴角
            if axis_idx == 0:
                rd[1] = -float(rd[1]); rd[2] = -float(rd[2])
            else:
                rd[0] = -float(rd[0]); rd[2] = -float(rd[2])
        # 对 loft 镜像后绕序由 bmesh.recalc_face_normals 自动纠正
        spawn_part(idx, p2, "_mir")

# ---------------- 更新矩阵，计算场景包围盒 ----------------
bpy.context.view_layer.update()
depsgraph = bpy.context.evaluated_depsgraph_get()
meshes = []
bmin = Vector((1e9, 1e9, 1e9))
bmax = Vector((-1e9, -1e9, -1e9))
for o in bpy.context.scene.objects:
    if o.type == "MESH":
        oe = o.evaluated_get(depsgraph)
        me = oe.to_mesh()
        for v in me.vertices:
            w = oe.matrix_world @ v.co
            for k in range(3):
                bmin[k] = min(bmin[k], w[k])
                bmax[k] = max(bmax[k], w[k])
        oe.to_mesh_clear()
        meshes.append(o)
if not meshes:
    fail("没有生成任何网格部件")

center = (bmin + bmax) * 0.5
size_vec = bmax - bmin
radius = max(size_vec.x, size_vec.y, size_vec.z, 0.2) * 0.5

# ---------------- 材质+地面+摄影棚灯光预设 ----------------
studio = str(P.get("studio", "auto")).lower()
if studio == "auto":
    kinds = [str((m or {}).get("kind", "")) if isinstance(m, dict) else "" for m in all_mats.values()]
    studio = "product" if ("car_paint" in kinds or "metal" in kinds) else "character"

world = bpy.data.worlds.new("StudioWorld")
bpy.context.scene.world = world
try:
    world.use_nodes = True
except Exception:
    pass
bg_node = world.node_tree.nodes.get("Background") if world.node_tree else None
if bg_node and world.node_tree:
    if studio == "product":
        bg_node.inputs["Color"].default_value = (0.035, 0.04, 0.052, 1.0)
        bg_node.inputs["Strength"].default_value = 0.65
    elif studio == "clean":
        bg_node.inputs["Color"].default_value = (0.7, 0.71, 0.74, 1.0)
        bg_node.inputs["Strength"].default_value = 0.9
    else:
        bg_node.inputs["Color"].default_value = (0.11, 0.115, 0.13, 1.0)
        bg_node.inputs["Strength"].default_value = 0.75
    try:
        ntw = world.node_tree
        bg_cam = ntw.nodes.new("ShaderNodeBackground")
        if studio == "clean":
            bg_cam.inputs[0].default_value = (0.3825, 0.387, 0.396, 1)
        elif studio == "product":
            bg_cam.inputs[0].default_value = (0.063, 0.0675, 0.081, 1)
        else:
            bg_cam.inputs[0].default_value = (0.099, 0.0945, 0.1035, 1)
        bg_cam.inputs[1].default_value = 1.0
        lp = ntw.nodes.new("ShaderNodeLightPath")
        mix_sh = ntw.nodes.new("ShaderNodeMixShader")
        out_n = ntw.nodes.get("World Output")
        ntw.links.new(lp.outputs["Is Camera Ray"], mix_sh.inputs[0])
        ntw.links.new(bg_node.outputs[0], mix_sh.inputs[1])
        ntw.links.new(bg_cam.outputs[0], mix_sh.inputs[2])
        ntw.links.new(mix_sh.outputs[0], out_n.inputs[0])
    except Exception:
        pass

# 地面圆盘（带厚度的圆台/平面接阴影）
floor_z = float(bmin.z) - 0.004
ground_mat = make_mat("_ground", {"kind": "matte", "color": [0.14, 0.15, 0.18] if studio == "product" else ([0.22, 0.21, 0.23] if studio == "character" else [0.85, 0.86, 0.88]), "roughness": 0.85})
# 超大圆盘地面（半径足够大，相机略俯视时画面全落在地面内，四视角背景都干净均匀无地平线）
bpy.ops.mesh.primitive_circle_add(vertices=96, radius=radius * 120.0, fill_type="NGON", location=(center.x, center.y, floor_z))
plane = bpy.context.object
plane.name = "Ground"
for c in list(plane.users_collection):
    c.objects.unlink(plane)
link_obj(plane)
plane.data.materials.append(ground_mat)
try:
    gbsdf = ground_mat.node_tree.nodes.get("Principled BSDF")
    gc = gbsdf.inputs["Base Color"].default_value
    gbsdf.inputs["Emission Color"].default_value = (gc[0], gc[1], gc[2], 1)
    gbsdf.inputs["Emission Strength"].default_value = 0.45
except Exception:
    pass

def add_area(name, loc, target, energy, size_x, size_y, color=(1, 1, 1)):
    ld = bpy.data.lights.new(name=name, type="AREA")
    ld.energy = energy
    ld.shape = "RECTANGLE" if abs(size_x - size_y) > 1e-3 else "SQUARE"
    ld.size = size_x
    if hasattr(ld, "size_y"):
        ld.size_y = size_y
    ld.color = color
    lo = link_obj(bpy.data.objects.new(name, ld))
    lo.location = Vector(loc)
    direction = Vector(target) - Vector(loc)
    lo.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return lo

sc = bpy.context.scene
sc.render.engine = "BLENDER_EEVEE"
try:
    sc.eevee.taa_render_samples = 32
except Exception:
    pass
sc.render.resolution_x = int(P.get("resolution", 800))
sc.render.resolution_y = int(P.get("resolution", 800))
sc.render.resolution_percentage = 100
sc.render.image_settings.file_format = "PNG"
try:
    sc.view_settings.view_transform = "AgX"
    sc.view_settings.look = "AgX - Medium High Contrast"
except Exception:
    pass

scale_e = (radius * 2.0) ** 2
# 三点柔光（按尺寸给适中能量，避免过曝洗白材质本色）
add_area("KeyLight", center + Vector((radius * 3.2, -radius * 3.5, radius * 4.5)), center, 52.0 * scale_e + 25, radius * 3.0, radius * 3.0)
add_area("FillLight", center + Vector((-radius * 4.0, -radius * 2.2, radius * 2.2)), center, 22.0 * scale_e + 12, radius * 4.0, radius * 4.0, (0.92, 0.95, 1.0))
add_area("RimLight", center + Vector((0.5 * radius, radius * 4.5, radius * 3.5)), center, 45.0 * scale_e + 20, radius * 3.2, radius * 2.0)
if studio == "product":
    # 顶部两侧长条柔光箱：车漆修长高光带
    add_area("StripTopL", center + Vector((radius * 2.4, 0, radius * 5.0)), center, 40.0 * scale_e + 20, radius * 1.2, radius * 8.0)
    add_area("StripTopR", center + Vector((-radius * 2.4, radius * 1.5, radius * 5.2)), center, 36.0 * scale_e + 18, radius * 1.2, radius * 8.0)

# ---------------- 自动 3/4 斜前相机（按包围盒取景） ----------------
cam_data = bpy.data.cameras.new("AutoCam")
cam_data.lens = 48
cam = link_obj(bpy.data.objects.new("AutoCam", cam_data))
sc.camera = cam

def place_cam(angle_dir):
    d = Vector(angle_dir).normalized()
    dist = radius * 3.3 + max(size_vec) * 0.46
    target = center + Vector((0, 0, -size_vec.z * 0.06))
    horizontal = Vector((d.x, d.y, 0))
    if horizontal.length < 1e-4:
        horizontal = Vector((0, -1, 0))
    horizontal.normalize()
    # 俯角 >= 25°，大于 48mm 镜头垂直半视角(19°)，画面所有光线都落在地面圆盘内，彻底不露地平线
    elev = 0.47 * dist if abs(d.z) < 0.9 else dist * 1.6
    pos = target + Vector((horizontal.x * dist, horizontal.y * dist, elev))
    cam.location = pos
    cam.rotation_euler = (target - pos).to_track_quat("-Z", "Y").to_euler()

out_dir = Path(P["out_dir"])
out_dir.mkdir(parents=True, exist_ok=True)
stem = P["stem"]
blend_path = out_dir / (stem + ".blend")
main_png = out_dir / (stem + "_render.png")

place_cam(P.get("camera_dir") or [-0.72, -1.0, 0.42])
bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))

# 主图渲染
sc.render.filepath = str(main_png)
bpy.ops.render.render(write_still=True)

sheet = ""
view_files = {}
if str(P.get("views", "multi")).lower() == "multi":
    # 四视角：iso / front / side / top
    vdefs = [("iso", [0.8, -1.0, 0.55]), ("front", [0.0, -1.0, 0.12]), ("side", [1.0, 0.0, 0.12]), ("top", [0.01, -0.02, 1.0])]
    sc.render.resolution_x = 560
    sc.render.resolution_y = 560
    for tag, dvec in vdefs:
        place_cam(dvec)
        vp = out_dir / f"{stem}__{tag}.png"
        sc.render.filepath = str(vp)
        bpy.ops.render.render(write_still=True)
        view_files[tag] = str(vp)
    # 恢复主视角保存 blend（带主相机角度与四视角设置）
    place_cam(P.get("camera_dir") or [-0.72, -1.0, 0.42])
    bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))

out({
    "ok": True,
    "blend": str(blend_path),
    "render_path": str(main_png),
    "main_png": str(main_png),
    "view_files": view_files,
    "bbox_size": [round(size_vec.x, 3), round(size_vec.y, 3), round(size_vec.z, 3)],
    "object_count": len(meshes),
    "studio": studio,
})
'''

def run_blender_compose(root: Path, params: dict[str, Any]) -> dict[str, Any]:
    from yoai.blender_tools import (
        _require_blender, _exec, _blender_cmd, _temp_script_path,
        _make_contact_sheet, extract_json, _resolve_out,
    )
    root = Path(root)
    parts = params.get("parts")
    if not isinstance(parts, list) or not parts:
        return {"ok": False, "error": "parts 不能为空：请给至少一个部件参数（或直接传 blueprint）"}
    blender, err = _require_blender()
    if not blender:
        return {"ok": False, "error": str(err)}
    stem_raw = str(params.get("name") or "model").strip()
    stem = "".join(ch for ch in stem_raw if ch.isalnum() or ch in ("_", "-"))[:40] or "model"
    out_rel = str(params.get("output_dir") or "").strip().strip("/\\")
    if out_rel:
        target_dir = (root / out_rel).resolve()
        if not str(target_dir).startswith(str(root.resolve())):
            return {"ok": False, "error": "output_dir 必须在生效根目录内"}
    else:
        target_dir = (root / "blender").resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    payload = dict(params)
    payload["out_dir"] = str(target_dir)
    payload["stem"] = stem
    script = BLENDER_ENGINE_PY.replace("{params_json!r}", repr(json.dumps(payload, ensure_ascii=False)))
    script_path = _temp_script_path("compose")
    script_path.write_text(script, encoding="utf-8")
    timeout = max(30, min(600, int(params.get("timeout", 240) or 240)))
    code, out, errtext, elapsed = _exec(_blender_cmd(blender, root, None, script_path), timeout=timeout)
    meta = extract_json(out) or {}
    if code != 0 or not meta.get("ok"):
        tail_lines = (errtext or out or "").strip().splitlines()[-12:]
        return {
            "ok": False,
            "error": meta.get("error") or "Blender 建模/渲染失败",
            "stderr_tail": "\n".join(tail_lines)[:1200],
            "duration_s": round(elapsed, 2),
        }
    sheet = ""
    vf = meta.get("view_files") or {}
    main_png = meta.get("render_path") or meta.get("main_png")
    if vf and main_png and Path(main_png).is_file():
        sheet = _make_contact_sheet(vf, Path(main_png)) or ""
        meta["sheet"] = sheet
    meta["duration_s"] = round(elapsed, 2)
    return meta

import os
import json as _json
from yai_core import build_spec

COMPOSE_TOOL_NAMES = frozenset({"model_compose_blender", "model_compose_web3d"})


def _parse_json_arg(val: Any, default: Any) -> Any:
    """模型偶发把 list/dict 参数以 JSON 字符串传入，这里宽容解析，避免无谓报错重试。"""
    if val is None or val == "":
        return default
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return default
        try:
            return _json.loads(s)
        except Exception:
            return val
    return val


def model_compose_blender(
    name: str,
    blueprint: dict | None = None,
    parts: list | None = None,
    materials: dict | None = None,
    studio: str = "auto",
    views: str = "multi",
    resolution: int = 800,
    check_focus: str = "",
    output_dir: str = "",
    timeout: int = 240,
    auto_vision: bool = True,
) -> str:
    """用结构化部件参数直接生成 3D 模型（.blend）+ 棚拍渲染图 + 四视角拼图 + 自动视觉检查反馈，不需要手写 bpy 代码。

    parts：部件数组（坐标约定 Z 向上、正面朝 -Y、X 左右对称，mirror='x' 自动镜像左右部件）。每个部件支持五种 type：
    - loft（圆润躯干/头部/车身/腿等任意流线体，推荐主力用）：{"type":"loft","name":"Body","mat":"fur1","rings":[[x,y,z,半宽rx,半高ry],...],"mirror":"x","belly":{"color":[0.97,0.92,0.82],"axis":"z","min":0.4,"max":0.8}}
      rings 按从尾部到头部或从下到上的顺序给 4~7 个截面（工具自动首尾圆润收口、平行传输防扭转、线性加密+细分曲面防自交帽檐）；belly 可选，做肚皮/下巴/白袜口奶油色渐变（axis 可选 x/y/z，min/max 为该轴混色起止坐标）。
    - ellipsoid（圆润球块，眼睛/鼻头/腮部/轮毂盖）：{"type":"ellipsoid","location":[x,y,z],"scale":[rx,ry,rz],"rotation_deg":[0,0,0],"mat":"eye"}
    - extrude（多边形轮廓挤出，耳朵/尾翼/叶片/车身侧板）：{"type":"extrude","points":[[u,v],...],"depth":0.15,"bevel":0.05,"subsurf":1,"axis":"y","location":[x,y,z],"rotation_deg":[0,0,0],"mat":"m1"}
      axis='y' 时 points 的 [u,v] 对应 (x,z)，沿 Y 挤出 depth（做正立面/耳朵最直观）；axis='z' 时 [u,v] 对应 (x,y)，沿 Z 挤出（做水平翼面/底座）；subsurf 传 2 可得肉嘟嘟圆角块。
    - wheel（标准车轮/圆盘，自动正确轴向、胎圈轮毂分离、左右镜像）：{"type":"wheel","location":[x,y,z],"radius":0.35,"width":0.26,"axis":"x","tire_mat":"rubber","rim_mat":"metal","mirror":"x"}
    - tube（弯曲圆管，尾巴/排气管/把手/弯曲管线，自动圆头收口）：{"type":"tube","points":[[x,y,z],...],"radius":0.08,"tip_radius":0.05,"mat":"m1","mirror":"x"}
    公共字段：location:[x,y,z]、rotation_deg:[rx,ry,rz]（角度制）、mirror:"x"（只写一侧 x 坐标自动复制对称另一侧，切勿给中间对称件加 mirror）。
    materials：材质字典 {名字: {"kind":..., "color":[r,g,b](0~1)}}，kind 支持 fur(哑光毛绒)/matte(哑光)/plastic(塑料)/car_paint(金属清漆车漆)/metal(金属)/glass(玻璃)/eye(高亮黑眼珠)/rubber(轮胎橡胶)/emissive(自发光)；材质不写时会用默认灰塑料。
    studio：灯光背景预设，"auto"(按材质自动选) / "character"(角色萌物暖灰棚) / "product"(产品车漆金属暗色棚) / "clean"(浅亮棚)。
    views：默认 "multi" 额外渲染 iso/front/side/top 四视角拼图 sheet（便于一次看清正侧顶造型）。
    check_focus：传给自动视觉检查的关注点（如 "这是一只柴犬，看五官比例、腿是否太短/太长、有没有像猫的尖下巴"）；留空则检查整体比例、穿插、对称与材质。
    返回真实生成的 blend / render_path / sheet 文件路径与 vision_ok / analysis（视觉模型看图后的真实点评）。若 analysis 指出造型问题，直接改对应 parts 参数再调一次本工具迭代，一般 1~2 次即可收敛。只有需要高度定制几何脚本时才回退 blender_run。
    """
    from yoai.blender_tools import _root_dir

    root = _root_dir()
    from yoai.model_blueprints import resolve_compose_inputs
    resolved = resolve_compose_inputs(parts, materials, studio, blueprint)
    if not resolved.get("ok"):
        return _json.dumps(resolved, ensure_ascii=False)
    params: dict[str, Any] = {
        "name": str(name or "model"),
        "parts": resolved["parts"],
        "materials": resolved["materials"],
        "studio": resolved["studio"],
        "views": str(views or ""),
        "resolution": int(resolution or 800),
        "output_dir": str(output_dir or ""),
        "timeout": int(timeout or 240),
    }
    res = run_blender_compose(root, params)
    res = dict(res or {})
    if not res.get("ok"):
        return _json.dumps(res, ensure_ascii=False)

    sheet = str(res.get("sheet") or "")
    render_path = str(res.get("render_path") or "")
    # 大图四视角拼图优先给视觉模型，覆盖更全面
    look_img = Path(sheet or render_path)
    q = str(check_focus or "").strip() or "柴犬/目标对象像不像、比例哪里最出戏、部件有无悬空或缺失"
    target_desc = str(params.get("name") or "3D模型") + "（目标：用户想要的模型）"
    if bool(auto_vision) and look_img.is_file():
        from yoai.model_blueprints import fast_vision_feedback
        vok, vtext = fast_vision_feedback(look_img, q, target_desc, budget_s=22.0)
        got_text = bool(vok and str(vtext or "").strip())
        vok = got_text
        res["vision_ok"] = bool(vok)
        if vok:
            res["analysis"] = vtext
            res["hint"] = "本工具已内置视觉看图验收（analysis 即真实点评），请勿再调用 preview_file 复查同一截图。若 analysis 无【缺部件/部件悬空/严重穿模】等硬伤（仅风格或细节建议），请直接把 blend 和 render_path 路径交付给用户，不要为追求完美反复修改；确需微调时只改 blueprint 里的数值旋钮（如 head_r 头身比、leg_h 腿长、body_len 身长），不要手写额外 parts，最多再迭代 1~2 轮就必须交付。交付时路径必须原样复制本返回 JSON 中 blend 与 render_path 字段的完整绝对路径字符串，禁止根据相对路径自行拼接目录前缀。"
        else:
            res["analysis"] = ""
            res["error_vision"] = vtext
            res["hint"] = f"模型与渲染图已真实生成落盘（render_path/sheet 均有效），本次内嵌视觉检查未返回（{vtext}）。你可以调用 preview_file 并传 sheet 字段的值（四视图拼图路径）看图，或直接把 blend 与 render_path 路径交付给用户。"
    else:
        res["vision_ok"] = False
        res["hint"] = "已生成并渲染（本次未开启自动视觉分析）；建议 preview_file 查看 render_path 或 sheet 后再交付。"
    return _json.dumps(res, ensure_ascii=False)


def blender_compose_tool_spec(root: str | Path, out_dir: str | Path | None = None) -> Any:
    from yoai.blender_tools import set_output_dir, _ROOT
    import yoai.blender_tools as _bt
    _bt._ROOT = Path(root).resolve()
    if out_dir is not None:
        set_output_dir(Path(out_dir).resolve())
    else:
        # 保持与 blender_tools 同一根目录默认输出位置
        pass
    s = build_spec(model_compose_blender)
    s.description = (
        "参数化结构化 3D 建模（Blender 首选，无需写 bpy 代码）：优先传 blueprint 语义参数——四足动物/萌宠（柴犬/猫/狗/狐狸/兔子/熊等）传 blueprint={'type':'quadruped','animal':'柴犬'}，（本工具自带视觉点评 analysis，无需另调 preview_file 复查；微调最多 2 轮无硬伤即交付。）"
        "汽车/跑车传 blueprint={'type':'car','car_kind':'supercar'}，工具代码用数学精确算好五官贴合、四肢对称落地、尾巴方向、材质灯光并自动渲染 .blend + 主图 + 四视角拼图，"
        "并自动调用视觉模型看图返回真实点评 analysis。只需根据 analysis 改 blueprint 内 1~2 个数值旋钮再调一次即可迭代（不要传 schema 外的参数名，不必手写额外 parts）。"
    )
    props = s.input_schema.setdefault("properties", {})
    desc_map = {
        "blueprint": (
            "语义蓝图（强烈推荐首选）：四足动物/萌宠传 {'type':'quadruped','animal':'柴犬'}（animal 支持 柴犬/狗/猫/橘猫/狐狸/兔子/熊/仓鼠；"
            "可调旋钮：fur_color 毛色如 '橘棕'/RGB、belly_color 肚皮色、head_radius 头半径默认0.43、body_length 身长、body_radius 身宽、"
            "leg_height 腿长默认0.4、leg_radius 腿粗、snout_length 吻长、snout_radius 吻宽、ear_type 'triangle'/'round'/'long'、tail_style 'curl'/'up'/'bushy'/'stub'、eye_size 眼睛大小倍率）；"
            "汽车/跑车传 {'type':'car','car_kind':'supercar'}（car_kind: supercar/sedan/suv；可调：body_color 'red'/RGB、length、width、roof_height 车顶高默认1.08、wheel_radius 轮半径默认0.34、spoiler 是否尾翼布尔值）。"
            "传了 blueprint 后无需再写复杂 parts（也可在 parts 里追加少量自定义小部件）。"
        ),
        "name": "模型名（英文/拼音下划线），用于命名 .blend 与渲染文件，如 shiba_dog、sports_car",
        "parts": "可选：额外自定义部件数组（用于在 blueprint 上追加细节，或自由造型时使用；传 blueprint 时留空 [] 即可）",
        "materials": "材质字典，如 {'fur':{'kind':'fur','color':[0.85,0.48,0.2]},'rubber':{'kind':'rubber','color':[0.05,0.05,0.06]},'car_paint':{'kind':'car_paint','color':[0.7,0.05,0.05]}}",
        "studio": "灯光棚预设：auto / character(角色萌物) / product(车漆产品) / clean(浅亮)",
        "views": "传 'multi'（默认）同时渲 iso/front/side/top 四视角拼图供全面自检；传 '' 只渲主视角更快",
        "resolution": "正方形渲染分辨率像素（建议 640~900，默认 800）",
        "check_focus": "可选：视觉检查时重点回答的问题（如 '车头是否够低趴流线、轮子有没有嵌进车身'）",
        "output_dir": "可选：生效根内输出子目录，默认落到 Blender 输出目录（如 blender/models 或默认 renders 所在目录）",
        "timeout": "建模渲染超时秒数（默认 240）",
        "auto_vision": "默认 True：工具内部自动调视觉模型看图并把真实点评 analysis 放在返回值里",
    }
    for k, desc in desc_map.items():
        if k in props:
            props[k]["description"] = desc
    return s
