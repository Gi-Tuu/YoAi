"""3D 后处理机制层：Blender 格式转换 / 导入转换 GLB / 360° 转盘渲染 MP4 / bmesh 几何检查。

子进程全部走 canvas_jobs._run_cmd_cancellable（支持取消杀进程、无黑窗）。
"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from yoai.canvas_jobs import _run_cmd_cancellable, check_cancel, find_blender

_CONVERT_SCRIPT = r'''
import bpy, sys, json, math
from pathlib import Path
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:]
cfg = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
out_dir = Path(argv[1])
out_dir.mkdir(parents=True, exist_ok=True)
warnings = []

# 干净起步，避免 factory startup 默认 cube 残留
bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.delete(use_global=False)

kind = cfg.get("input_kind") or "file"
src = str(cfg.get("input_path") or "")
try:
    if kind == "blend":
        bpy.ops.wm.open_mainfile(filepath=src)
    else:
        ext = Path(src).suffix.lower()
        before = set(bpy.data.objects)
        if ext in (".glb", ".gltf"):
            bpy.ops.import_scene.gltf(filepath=src)
        elif ext == ".stl":
            bpy.ops.wm.stl_import(filepath=src)
        elif ext == ".obj":
            bpy.ops.wm.obj_import(filepath=src)
        else:
            raise RuntimeError(f"暂不支持的模型导入格式：{ext}")
        news = [o for o in bpy.data.objects if o not in before]
        for o in list(news):
            if o.type != 'MESH' and len(o.children) == 0 and o.type in ('LIGHT', 'CAMERA', 'EMPTY'):
                pass
except Exception as e:
    print("__YOAI_CANVAS_JSON__" + json.dumps({"error": f"打开/导入模型失败：{e}"}, ensure_ascii=False))
    sys.exit(2)

model_objs = [o for o in bpy.data.objects if o.type == 'MESH' and not o.hide_render and not o.name.startswith("ground_plane")]
if not model_objs:
    print("__YOAI_CANVAS_JSON__" + json.dumps({"error": "模型内没有网格（MESH）物体"}, ensure_ascii=False))
    sys.exit(3)

# 几何质量检查（bmesh 非流形边 / 零面积面 / 孤立点）
qa = {"mesh_count": len(model_objs), "verts": 0, "faces": 0, "non_manifold_edges": 0, "zero_area_faces": 0}
try:
    import bmesh
    for o in model_objs:
        bm = bmesh.new()
        try:
            bm.from_mesh(o.data)
            qa["verts"] += len(bm.verts)
            qa["faces"] += len(bm.faces)
            qa["non_manifold_edges"] += sum(1 for e in bm.edges if not e.is_manifold)
            qa["zero_area_faces"] += sum(1 for f in bm.faces if f.calc_area() < 1e-10)
        finally:
            bm.free()
except Exception as e:
    warnings.append(f"几何检查提示：{e}")

bpy.context.view_layer.update()
min_v = Vector((1e18, 1e18, 1e18))
max_v = Vector((-1e18, -1e18, -1e18))
for o in model_objs:
    for corner in o.bound_box:
        w = o.matrix_world @ Vector(corner)
        for i in range(3):
            min_v[i] = min(min_v[i], w[i])
            max_v[i] = max(max_v[i], w[i])
center = (min_v + max_v) * 0.5
size = max_v - min_v
R = max(float(size.length) * 0.5, 0.5)
qa["bbox_size"] = [round(float(size.x), 4), round(float(size.y), 4), round(float(size.z), 4)]
qa["warnings"] = []
mx = max(qa["bbox_size"]) or 1.0
if min(qa["bbox_size"]) < mx * 0.002:
    qa["warnings"].append("模型极薄接近平面，若预期是立体件请检查厚度参数")

scene = bpy.context.scene
world = bpy.data.worlds.get("PreviewWorld") or bpy.data.worlds.new("PreviewWorld")
scene.world = world
world.use_nodes = True
bg = world.node_tree.nodes.get("Background")
if bg:
    bg.inputs["Color"].default_value = (0.055, 0.062, 0.08, 1.0)
    bg.inputs["Strength"].default_value = 0.85

try:
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = int(cfg.get("samples") or 12)
    scene.cycles.use_denoising = False
except Exception as e:
    warnings.append(str(e))

# 移除导入工程自带的相机/灯光干扰，统一由机制层灯光相机渲染
for o in list(bpy.data.objects):
    if o.type in ('LIGHT', 'CAMERA'):
        try:
            bpy.data.objects.remove(o, do_unlink=True)
        except Exception:
            pass

bpy.ops.mesh.primitive_plane_add(size=R * 20, location=(center.x, center.y, float(min_v.z) - 0.01))
ground = bpy.context.active_object
ground.name = "ground_plane_preview"
gmat = bpy.data.materials.new("ground_mat_c3d")
gmat.use_nodes = True
bsdf_g = gmat.node_tree.nodes.get("Principled BSDF")
if bsdf_g:
    bsdf_g.inputs["Base Color"].default_value = (0.15, 0.165, 0.2, 1.0)
    bsdf_g.inputs["Roughness"].default_value = 0.78
ground.data.materials.append(gmat)

bpy.ops.object.light_add(type='SUN', location=(center.x, center.y, center.z + R * 5))
sun1 = bpy.context.active_object
sun1.data.energy = 3.2
sun1.rotation_euler = (math.radians(38), math.radians(-18), math.radians(35))
bpy.ops.object.light_add(type='SUN', location=(center.x, center.y, center.z + R * 5))
sun2 = bpy.context.active_object
sun2.data.energy = 1.3
sun2.rotation_euler = (math.radians(55), math.radians(20), math.radians(-125))

cam_data = bpy.data.cameras.new("ConvertCam")
cam_data.lens = 50
cam_data.clip_start = 0.01
cam_data.clip_end = R * 200
cam = bpy.data.objects.new("ConvertCam", cam_data)
scene.collection.objects.link(cam)
scene.camera = cam
cam.location = center + Vector((1.35, -1.55, 1.05)).normalized() * (R * 3.3)
cam.rotation_euler = (center - cam.location).to_track_quat('-Z', 'Y').to_euler()

# 导出格式（不含地面与相机灯光）
bpy.ops.object.select_all(action='DESELECT')
for o in model_objs:
    try:
        o.select_set(True)
    except Exception:
        pass
bpy.context.view_layer.objects.active = model_objs[0]
slug = str(cfg.get("slug") or "model")

result = {"qa": qa, "warnings": warnings, "glb": "", "stl": "", "obj": "", "blend": "", "preview": "", "frames": []}
formats = [str(x).lower() for x in (cfg.get("formats") or ["glb"])]
if "glb" in formats:
    p = out_dir / f"{slug}.glb"
    try:
        bpy.ops.export_scene.gltf(filepath=str(p), export_format='GLB', use_selection=True, export_apply=True)
        result["glb"] = str(p)
    except TypeError:
        bpy.ops.export_scene.gltf(filepath=str(p), export_format='GLB', use_selection=True)
        result["glb"] = str(p)
if "stl" in formats:
    p = out_dir / f"{slug}.stl"
    try:
        bpy.ops.wm.stl_export(filepath=str(p), export_selected_objects=True)
        result["stl"] = str(p)
    except Exception as e:
        warnings.append(f"STL 导出失败：{e}")
if "obj" in formats:
    p = out_dir / f"{slug}.obj"
    try:
        bpy.ops.wm.obj_export(filepath=str(p), export_selected_objects=True)
        result["obj"] = str(p)
    except Exception as e:
        warnings.append(f"OBJ 导出失败：{e}")

if cfg.get("render_preview"):
    scene.render.resolution_x = int(cfg.get("width") or 800)
    scene.render.resolution_y = int(cfg.get("height") or 600)
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'PNG'
    p = out_dir / f"{slug}_preview.png"
    scene.render.filepath = str(p)
    bpy.ops.render.render(write_still=True)
    result["preview"] = str(p)

n_frames = int(cfg.get("frames") or 0)
if n_frames > 0:
    scene.render.resolution_x = int(cfg.get("width") or 560)
    scene.render.resolution_y = int(cfg.get("height") or 420)
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = 'PNG'
    orbit_dir = out_dir / "turntable_frames"
    orbit_dir.mkdir(parents=True, exist_ok=True)
    for i in range(n_frames):
        ang = (2.0 * math.pi * i) / n_frames
        el = float(cfg.get("elevation_deg") or 22)
        horiz = math.cos(math.radians(el)) * R * 3.1
        pos = Vector((center.x + horiz * math.cos(ang), center.y + horiz * math.sin(ang), center.z + math.sin(math.radians(el)) * R * 3.1))
        cam.location = pos
        cam.rotation_euler = (center - cam.location).to_track_quat('-Z', 'Y').to_euler()
        fp = orbit_dir / f"frame_{i:04d}.png"
        scene.render.filepath = str(fp)
        bpy.ops.render.render(write_still=True)
        result["frames"].append(str(fp))

print("__YOAI_CANVAS_JSON__" + json.dumps(result, ensure_ascii=False))
'''


def _parse_marker(stdout_s: str, stderr_s: str) -> dict[str, Any]:
    marker = "__YOAI_CANVAS_JSON__"
    rep: dict[str, Any] | None = None
    for line in (stdout_s + "\n" + stderr_s).splitlines():
        if marker in line:
            try:
                rep = json.loads(line.split(marker, 1)[1].strip())
            except json.JSONDecodeError:
                pass
    return rep or {}


def _clean_own_temp(work: Path) -> None:
    try:
        p = work.resolve()
        if p.name.startswith("yoai_canvas_c3d_") and p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass


def convert_model_file(
    input_path: str,
    dest_dir: str | Path,
    *,
    input_kind: str = "file",
    formats: list[str] | None = None,
    render_preview: bool = True,
    slug: str = "model",
    timeout: float = 240.0,
    cancel_event: Any = None,
    on_proc: Any = None,
) -> dict[str, Any]:
    """导入 OBJ/STL/GLB 或打开 .blend，导出指定格式并渲染预览图。返回已复制到 dest_dir 的路径。"""
    blender = find_blender()
    work = Path(tempfile.mkdtemp(prefix="yoai_canvas_c3d_"))
    try:
        script_file = work / "yoai_c3d.py"
        script_file.write_text(_CONVERT_SCRIPT, encoding="utf-8")
        cfg = {
            "input_kind": input_kind, "input_path": str(input_path),
            "formats": formats or ["glb"], "render_preview": render_preview,
            "slug": slug or "model", "samples": 16,
        }
        cfg_path = work / "cfg.json"
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        out_dir = work / "out"
        cmd = [blender, "-b", "--factory-startup", "--python-exit-code", "1", "--python", str(script_file), "--", str(cfg_path), str(out_dir)]
        rc, so, se = _run_cmd_cancellable(cmd, timeout, cancel_event, on_proc)
        check_cancel(cancel_event)
        rep = _parse_marker(so, se)
        if rc != 0 or rep.get("error") or not rep:
            raise RuntimeError(rep.get("error") or f"Blender 模型转换失败（退出码 {rc}）：{(so + se)[-500:]}")

        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        uid = __import__("uuid").uuid4().hex[:8]
        copied: dict[str, Any] = {"renders": [], "qa": rep.get("qa") or {}, "warnings": rep.get("warnings") or []}
        for k in ("glb", "stl", "obj"):
            sp = Path(rep[k]) if rep.get(k) else None
            if sp and sp.is_file():
                dst = dest / f"{sp.stem}_{uid}{sp.suffix}"
                shutil.copy2(sp, dst)
                copied[k] = str(dst)
        if rep.get("preview") and Path(rep["preview"]).is_file():
            src_p = Path(rep["preview"])
            dst = dest / f"{src_p.stem}_{uid}.png"
            shutil.copy2(src_p, dst)
            copied["preview"] = str(dst)
            copied["renders"] = [str(dst)]
        return copied
    finally:
        _clean_own_temp(work)


def render_turntable_3d(
    blend_path: str,
    dest_dir: str | Path,
    *,
    frames: int = 36,
    fps: int = 12,
    width: int = 560,
    height: int = 420,
    timeout: float = 420.0,
    cancel_event: Any = None,
    on_proc: Any = None,
) -> dict[str, Any]:
    """绕模型轨道渲染一圈 PNG 帧，再用本机 FFmpeg 合成 MP4（零 API 费用）。"""
    blender = find_blender()
    work = Path(tempfile.mkdtemp(prefix="yoai_canvas_c3d_"))
    try:
        script_file = work / "yoai_turntable.py"
        script_file.write_text(_CONVERT_SCRIPT, encoding="utf-8")
        frames = max(8, min(int(frames or 36), 120))
        src_p = str(blend_path)
        kind_in = "blend" if src_p.lower().endswith(".blend") else "file"
        cfg = {
            "input_kind": kind_in, "input_path": src_p,
            "formats": [], "render_preview": False, "frames": frames,
            "width": width, "height": height, "samples": 6, "slug": "turntable",
        }
        cfg_path = work / "cfg.json"
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        out_dir = work / "out"
        cmd = [blender, "-b", "--factory-startup", "--python-exit-code", "1", "--python", str(script_file), "--", str(cfg_path), str(out_dir)]
        rc, so, se = _run_cmd_cancellable(cmd, timeout, cancel_event, on_proc)
        check_cancel(cancel_event)
        rep = _parse_marker(so, se)
        frame_paths = [str(p) for p in (rep.get("frames") or []) if Path(p).is_file()]
        if rc != 0 or not frame_paths:
            raise RuntimeError(f"Blender 转盘渲染失败（退出码 {rc}）：{(so + se)[-500:]}")

        from yoai.canvas_jobs import find_ffmpeg
        dest = Path(dest_dir)
        dest.mkdir(parents=True, exist_ok=True)
        out_mp4 = dest / f"turntable_{__import__('uuid').uuid4().hex[:8]}.mp4"
        seq_pattern = str(Path(frame_paths[0]).parent / "frame_%04d.png")
        ffmpeg = find_ffmpeg()
        cmd_ff = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                  "-framerate", str(max(4, min(int(fps), 60))), "-i", seq_pattern,
                  "-vf", f"scale={width}:{height},format=yuv420p",
                  "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_mp4)]
        rc_ff, so_ff, se_ff = _run_cmd_cancellable(cmd_ff, 120.0, cancel_event, on_proc)
        if rc_ff != 0 or not out_mp4.is_file():
            raise RuntimeError(f"FFmpeg 转盘合成失败：{(se_ff or so_ff)[-300:]}")
        return {"mp4": str(out_mp4), "frame_count": len(frame_paths), "qa": rep.get("qa") or {}}
    finally:
        _clean_own_temp(work)
