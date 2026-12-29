"""无限画布底层执行器（媒体与模型生成/处理管线）。

与上层 canvas_engine / tools_canvas 解耦：
- Blender：参数化几何部件拼装 + 布尔差集 + 自动包围盒对准相机 + Cycles CPU 无头渲染 + 导出 GLB，
  用 CREATE_NO_WINDOW 后台执行，不弹窗、不抢前台，也不依赖把 Blender API 写进 prompt 手册；
- 生图：OpenAI 兼容 /images/generations（兼容 b64_json 与 url，参考图支持 image data URL 或 multipart edits 回退）；
- 视频：火山方舟 Seedance 兼容的异步任务（/contents/generations/tasks 提交+轮询），以及本地 ffmpeg 拼接与抽帧。
"""
from __future__ import annotations

import base64
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable


def _no_window_flags() -> int:
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return 0


def find_blender() -> str:
    env = os.environ.get("YOAI_BLENDER_PATH", "").strip()
    candidates: list[Path] = []
    if env:
        p = Path(env)
        if p.is_file():
            return str(p.resolve())
    which = shutil.which("blender")
    if which:
        candidates.append(Path(which))
    for root in (Path("D:/soft/Blender"), Path("C:/Program Files/Blender Foundation")):
        if root.is_dir():
            for exe in root.glob("*/blender.exe"):
                candidates.append(exe)
            if (root / "blender.exe").is_file():
                candidates.append(root / "blender.exe")

    def _ver_key(p: Path) -> tuple:
        parts = []
        for seg in p.parent.name.split("."):
            try:
                parts.append(int(seg))
            except ValueError:
                parts.append(0)
        return tuple(parts)

    if candidates:
        candidates = sorted(set(c.resolve() for c in candidates if c.is_file()), key=_ver_key, reverse=True)
        if candidates:
            return str(candidates[0])
    raise FileNotFoundError("未找到本机 Blender。请确认已安装 Blender，或设置环境变量 YOAI_BLENDER_PATH 指向 blender.exe")


def find_ffmpeg() -> str:
    env = os.environ.get("YOAI_FFMPEG", "").strip()
    if env and Path(env).is_file():
        return str(Path(env).resolve())
    which = shutil.which("ffmpeg")
    if which:
        return which
    raise FileNotFoundError("未找到本机 ffmpeg。请确认 ffmpeg 在 PATH 中，或设置环境变量 YOAI_FFMPEG")


# =====================================================================
# FFmpeg 本地视频工具（零 API 成本）
# =====================================================================

def extract_video_frame(video_path: str | Path, out_png: str | Path, at_sec: float = 0.0, width: int = 1280) -> Path:
    ffmpeg = find_ffmpeg()
    out = Path(out_png)
    out.parent.mkdir(parents=True, exist_ok=True)
    t = max(0.0, float(at_sec or 0.0))
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{t:.3f}", "-i", str(video_path),
        "-frames:v", "1", "-vf", f"scale={int(width)}:-2", str(out),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=90, creationflags=_no_window_flags())
    if r.returncode != 0 or not out.is_file():
        raise RuntimeError(f"视频抽帧失败：{(r.stderr or r.stdout).strip()[:300]}")
    return out


def concat_images_to_video(image_paths: list[str | Path], durations: list[float] | None,
                           out_mp4: str | Path, width: int = 1280, height: int = 720, fps: int = 24) -> Path:
    """把多张图片按各自时长拼接为 mp4（H.264 yuv420p 兼容播放器）。"""
    imgs = [Path(p) for p in image_paths]
    if not imgs:
        raise ValueError("拼接视频至少需要一张图片")
    ffmpeg = find_ffmpeg()
    out = Path(out_mp4)
    out.parent.mkdir(parents=True, exist_ok=True)
    durs = list(durations or [])
    while len(durs) < len(imgs):
        durs.append(2.0)
    cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
    for p, d in zip(imgs, durs):
        cmd += ["-loop", "1", "-t", f"{max(0.2, min(60.0, float(d))):.2f}", "-i", str(p)]
    parts = []
    for i in range(len(imgs)):
        parts.append(
            f"[{i}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p[v{i}]"
        )
    concat_inputs = "".join(f"[v{i}]" for i in range(len(imgs)))
    fc = ";".join(parts) + f";{concat_inputs}concat=n={len(imgs)}:v=1:a=0[outv]"
    cmd += ["-filter_complex", fc, "-map", "[outv]", "-c:v", "libx264", "-preset", "veryfast",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=180, creationflags=_no_window_flags())
    if r.returncode != 0 or not out.is_file():
        raise RuntimeError(f"图片拼接视频失败：{(r.stderr or r.stdout).strip()[:400]}")
    return out


# =====================================================================
# 通用 HTTP 与生图 Provider（OpenAI 兼容 + 火山兼容）
# =====================================================================

def _b64_data_url(data: bytes, mime: str = "image/png") -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _http_json(method: str, url: str, body: dict[str, Any] | None, api_key: str,
               extra_headers: dict[str, str] | None = None, timeout: float = 180.0) -> dict[str, Any]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {api_key}")
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (extra_headers or {}).items():
        req.add_header(str(k), str(v))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read().decode("utf-8", errors="replace")[:500]
        except Exception:
            detail = str(e)
        raise RuntimeError(f"HTTP {e.code}：{detail}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络连接失败：{e.reason}") from None


def _download_bytes(url: str, api_key: str = "", timeout: float = 180.0) -> bytes:
    req = urllib.request.Request(url)
    # 部分签名下载链接不需要 Authorization；仅在非对象存储签名链接时带上
    if api_key and "?" not in url and "/api/" not in url:
        req.add_header("Authorization", f"Bearer {api_key}")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _multipart_body(fields: dict[str, str], files: list[tuple[str, str, bytes]]) -> tuple[bytes, str]:
    boundary = f"----YoAiCanvas{uuid.uuid4().hex}"
    lines: list[bytes] = []
    for k, v in fields.items():
        lines.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
    for field, filename, content in files:
        head = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
                f"filename=\"{filename}\"\r\nContent-Type: image/png\r\n\r\n")
        lines.append(head.encode("utf-8") + content + b"\r\n")
    lines.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(lines), f"multipart/form-data; boundary={boundary}"


def generate_images(
    prompt: str,
    base_url: str,
    api_key: str,
    model: str,
    size: str = "",
    ref_images: list[bytes] | None = None,
    extra: dict[str, Any] | None = None,
    timeout: float = 240.0,
) -> list[bytes]:
    """调用 OpenAI 兼容生图接口，返回生成图片的二进制列表。支持 b64_json 与 url 两种返回。"""
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("请填写生图接口 Base URL")
    if not api_key:
        raise ValueError("未找到对应 API Key（请选择钥匙库里的钥匙或先保存钥匙）")
    gen_url = base if base.endswith("/images/generations") else f"{base}/images/generations"
    payload: dict[str, Any] = {"model": model, "prompt": prompt, "n": 1}
    if size:
        payload["size"] = size
    if extra:
        for k, v in extra.items():
            if k not in ("model", "prompt") and v is not None:
                payload[k] = v

    data_list: list[Any] | None = None
    refs = list(ref_images or [])
    if refs:
        # 优先尝试 generations + image 字段（火山 Seedream / 部分中转兼容）
        p2 = dict(payload)
        p2["image"] = [_b64_data_url(b) for b in refs] if len(refs) > 1 else _b64_data_url(refs[0])
        try:
            res = _http_json("POST", gen_url, p2, api_key, timeout=timeout)
            data_list = res.get("data")
        except RuntimeError:
            data_list = None
        if not data_list:
            # 回退 multipart /images/edits（OpenAI gpt-image 兼容）
            edit_url = base if base.endswith("/images/edits") else (
                base[: -len("/generations")] + "/edits" if base.endswith("/generations") else f"{base}/images/edits"
            )
            fields = {"model": model, "prompt": prompt}
            if size:
                fields["size"] = size
            files = [("image[]", f"ref{i}.png", b) for i, b in enumerate(refs)] if len(refs) > 1 else [("image", "ref.png", refs[0])]
            body, ctype = _multipart_body(fields, files)
            req = urllib.request.Request(edit_url, data=body, method="POST")
            req.add_header("Authorization", f"Bearer {api_key}")
            req.add_header("Content-Type", ctype)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data_list = (json.loads(resp.read().decode("utf-8")) or {}).get("data")
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", errors="replace")[:400]
                raise RuntimeError(f"参考图编辑接口报错 HTTP {e.code}：{detail}") from None
    else:
        res = _http_json("POST", gen_url, payload, api_key, timeout=timeout)
        data_list = res.get("data")

    if not isinstance(data_list, list) or not data_list:
        raise RuntimeError("生图接口未返回图片数据（响应缺少 data 列表）")
    out: list[bytes] = []
    for item in data_list:
        if not isinstance(item, dict):
            continue
        b64 = item.get("b64_json")
        url = item.get("url")
        if b64:
            out.append(base64.b64decode(str(b64)))
        elif url:
            out.append(_download_bytes(str(url), api_key, timeout=timeout))
    if not out:
        raise RuntimeError("生图接口返回了空图片内容")
    return out


def generate_video_volc(
    prompt: str,
    base_url: str,
    api_key: str,
    model: str,
    first_frame: bytes | None = None,
    duration: int = 5,
    ratio: str = "16:9",
    poll_interval: float = 5.0,
    timeout: float = 600.0,
    progress_cb: Callable[[str], None] | None = None,
) -> bytes:
    """火山方舟视频生成（Seedance 等）异步任务：提交 + 轮询 + 下载 mp4。

    用户钥匙库中火山地址若写的是 /api/coding/v3，自动改用标准 /api/v3（coding 专线不含视频任务接口）。
    """
    base = (base_url or "https://ark.cn-beijing.volces.com/api/v3").strip().rstrip("/")
    if "/api/coding" in base:
        base = base.replace("/api/coding", "/api")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    if not base.endswith("/api/v3") and not base.endswith("/v3"):
        base = f"{base}/api/v3" if "volces.com" in base else base
    if not api_key:
        raise ValueError("未找到视频接口 API Key")

    task_url = f"{base}/contents/generations/tasks"
    text = f"{prompt} --ratio {ratio} --dur {int(duration)}"
    content: list[dict[str, Any]] = [{"type": "text", "text": text}]
    if first_frame:
        content.append({"type": "image_url", "image_url": {"url": _b64_data_url(first_frame)}})
    created = _http_json("POST", task_url, {"model": model, "content": content}, api_key, timeout=60)
    task_id = str(created.get("id") or "")
    if not task_id:
        raise RuntimeError(f"视频任务创建失败，未返回任务 id：{str(created)[:200]}")

    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(poll_interval)
        info = _http_json("GET", f"{task_url}/{task_id}", None, api_key, timeout=60)
        status = str(info.get("status") or "").lower()
        if progress_cb:
            progress_cb(status or "queued")
        if status in ("succeeded", "success", "completed"):
            vurl = ""
            c = info.get("content")
            if isinstance(c, dict):
                vurl = str(c.get("video_url") or "")
            if not vurl:
                raise RuntimeError("视频任务完成但响应中缺少 video_url")
            return _download_bytes(vurl, timeout=300)
        if status in ("failed", "cancelled", "canceled", "error"):
            raise RuntimeError(f"视频生成失败（{status}）：{str(info.get('error') or info)[:300]}")
    raise TimeoutError(f"视频生成超过 {int(timeout)} 秒未完成（任务 id={task_id}，可稍后重试查询）")


# =====================================================================
# Blender 参数化建模与无头渲染（机制层托管相机/灯光/导出，杜绝拍空与路径错误）
# =====================================================================

_BLENDER_SCRIPT = r'''
import bpy
import json
import math
import sys
from pathlib import Path
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
spec_path, out_dir = argv[0], Path(argv[1])
spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
out_dir.mkdir(parents=True, exist_ok=True)

# 1. 清理场景
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene

warnings = []
model_objs = []


def make_mat(name, color, metallic=0.1, roughness=0.45):
    m = bpy.data.materials.new(name=name)
    m.use_nodes = True
    bsdf = m.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (float(color[0]), float(color[1]), float(color[2]), 1.0)
        bsdf.inputs["Metallic"].default_value = float(metallic)
        bsdf.inputs["Roughness"].default_value = float(roughness)
    m.diffuse_color = (float(color[0]), float(color[1]), float(color[2]), 1.0)
    return m


def activate_only(obj):
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


DEFAULT_COLORS = [
    [0.36, 0.58, 0.86], [0.92, 0.56, 0.28], [0.86, 0.34, 0.34],
    [0.34, 0.76, 0.56], [0.68, 0.48, 0.88], [0.92, 0.78, 0.30],
]

parts = spec.get("parts") or []
if not isinstance(parts, list) or not parts:
    parts = [{"shape": "box", "size": [2, 2, 2], "location": [0, 0, 1]}]

created_named = {}
last_solid = None

for idx, p in enumerate(parts):
    shape = str(p.get("shape") or p.get("type") or "box").lower()
    loc = p.get("location") or [0, 0, 0]
    rot = p.get("rotation_deg") or p.get("rotation") or [0, 0, 0]
    scl = p.get("scale") or [1, 1, 1]
    bevel = float(p.get("bevel") or 0.0)
    op = str(p.get("op") or "add").lower()
    col = p.get("color") or DEFAULT_COLORS[idx % len(DEFAULT_COLORS)]
    mat = make_mat(f"mat_{idx}", col, p.get("metallic", 0.15), p.get("roughness", 0.42))

    if shape in ("box", "cube"):
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc)
        sz = p.get("size") or [2, 2, 2]
        obj = bpy.context.active_object
        obj.scale = (float(sz[0]), float(sz[1]), float(sz[2]))
    elif shape == "cylinder":
        bpy.ops.mesh.primitive_cylinder_add(vertices=64, radius=float(p.get("radius", 1.0)),
                                            depth=float(p.get("depth", 2.0)), location=loc)
        obj = bpy.context.active_object
        obj.scale = (float(scl[0]), float(scl[1]), float(scl[2]))
    elif shape in ("sphere", "ball"):
        bpy.ops.mesh.primitive_uv_sphere_add(segments=48, ring_count=24, radius=float(p.get("radius", 1.0)), location=loc)
        obj = bpy.context.active_object
        obj.scale = (float(scl[0]), float(scl[1]), float(scl[2]))
    elif shape == "cone":
        bpy.ops.mesh.primitive_cone_add(vertices=64, radius1=float(p.get("radius", p.get("radius1", 1.0))),
                                        radius2=float(p.get("radius2", 0.0)), depth=float(p.get("depth", 2.0)), location=loc)
        obj = bpy.context.active_object
        obj.scale = (float(scl[0]), float(scl[1]), float(scl[2]))
    elif shape == "torus":
        bpy.ops.mesh.primitive_torus_add(major_radius=float(p.get("major_radius", p.get("radius", 1.2))),
                                         minor_radius=float(p.get("minor_radius", 0.35)),
                                         major_segments=64, minor_segments=24, location=loc)
        obj = bpy.context.active_object
        obj.scale = (float(scl[0]), float(scl[1]), float(scl[2]))
    else:
        warnings.append(f"未知部件形状 {shape}，已跳过")
        continue

    obj.rotation_euler = tuple(math.radians(float(a)) for a in (rot[0], rot[1], rot[2]))
    activate_only(obj)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    obj.name = str(p.get("name") or f"{shape}_{idx}")
    obj.data.materials.append(mat)

    if bevel > 0:
        mod = obj.modifiers.new(name="Bevel", type='BEVEL')
        mod.width = bevel
        mod.segments = 3
        mod.limit_method = 'ANGLE'
    if shape in ("sphere", "ball", "cylinder", "torus", "cone"):
        for poly in obj.data.polygons:
            poly.use_smooth = True

    if op == "subtract":
        target = created_named.get(str(p.get("target") or "")) or last_solid
        if target is not None:
            try:
                if target.modifiers:
                    # 先把目标已有 bevel 应用掉，保证布尔结果稳定
                    for tm in list(target.modifiers):
                        activate_only(target)
                        bpy.ops.object.modifier_apply(modifier=tm.name)
                activate_only(target)
                bmod = target.modifiers.new(name="BoolCut", type='BOOLEAN')
                bmod.operation = 'DIFFERENCE'
                try:
                    bmod.solver = 'EXACT'
                except Exception:
                    pass
                bmod.object = obj
                bpy.ops.object.modifier_apply(modifier=bmod.name)
                bpy.data.objects.remove(obj, do_unlink=True)
                continue
            except Exception as e:
                warnings.append(f"布尔差集失败已跳过挖除：{e}")
                try:
                    bpy.data.objects.remove(obj, do_unlink=True)
                except Exception:
                    pass
                continue
        else:
            bpy.data.objects.remove(obj, do_unlink=True)
            continue

    created_named[obj.name] = obj
    last_solid = obj
    model_objs.append(obj)

# 可选：任意自定义 bpy 代码（高级扩展口，相机/灯光/渲染仍由下面机制层统一托管）
extra_code = spec.get("extra_bpy") or ""
if extra_code.strip():
    try:
        exec(extra_code, {"bpy": bpy, "math": math, "Vector": Vector, "model_objs": model_objs})
    except Exception as e:
        warnings.append(f"附加 bpy 片段执行异常：{e}")

# 重新收集所有可见网格模型物体（排除 extra 代码可能生成的隐藏物）
model_objs = [o for o in bpy.data.objects if o.type == 'MESH' and not o.hide_render and not o.name.startswith("ground_plane")]
if not model_objs:
    bpy.ops.mesh.primitive_cube_add(size=1.5, location=(0, 0, 0.75))
    model_objs = [bpy.context.active_object]

# 2. 计算精确世界包围盒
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

# 3. 世界环境与渲染设置（Cycles CPU 无头渲染最稳，不依赖 OpenGL 上下文）
world = bpy.data.worlds.new("PreviewWorld")
scene.world = world
world.use_nodes = True
bg = world.node_tree.nodes.get("Background")
if bg:
    bg.inputs["Color"].default_value = (0.055, 0.062, 0.08, 1.0)
    bg.inputs["Strength"].default_value = 0.85

try:
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = int(spec.get("samples") or 20)
    scene.cycles.use_denoising = False
except Exception as e:
    warnings.append(f"Cycles 初始化提示：{e}")

scene.render.resolution_x = int(spec.get("width") or 800)
scene.render.resolution_y = int(spec.get("height") or 600)
scene.render.resolution_percentage = 100
scene.render.image_settings.file_format = 'PNG'
scene.render.film_transparent = False

# 地面仅用于渲染预览，不导出进 GLB
ground_z = float(min_v.z)
bpy.ops.mesh.primitive_plane_add(size=R * 16, location=(center.x, center.y, ground_z - 0.01))
ground = bpy.context.active_object
ground.name = "ground_plane_preview"
gmat = make_mat("ground_mat", [0.15, 0.165, 0.2], metallic=0.05, roughness=0.75)
ground.data.materials.append(gmat)

# 两盏太阳灯：光强与模型尺度无关，任何大小模型曝光稳定
bpy.ops.object.light_add(type='SUN', location=(center.x, center.y, center.z + R * 5))
sun1 = bpy.context.active_object
sun1.data.energy = 3.2
sun1.rotation_euler = (math.radians(38), math.radians(-18), math.radians(35))
bpy.ops.object.light_add(type='SUN', location=(center.x, center.y, center.z + R * 5))
sun2 = bpy.context.active_object
sun2.data.energy = 1.4
sun2.rotation_euler = (math.radians(55), math.radians(20), math.radians(-125))

# 保存 .blend（包含模型、灯光、预览相机完整工程）
blend_path = out_dir / f"{spec.get('slug') or 'model'}.blend"
bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))

# 导出干净 GLB（只选模型物体，导出时自动应用修改器）
bpy.ops.object.select_all(action='DESELECT')
for o in model_objs:
    o.select_set(True)
bpy.context.view_layer.objects.active = model_objs[0]
glb_path = out_dir / f"{spec.get('slug') or 'model'}.glb"
try:
    bpy.ops.export_scene.gltf(filepath=str(glb_path), export_format='GLB', use_selection=True, export_apply=True)
except TypeError:
    bpy.ops.export_scene.gltf(filepath=str(glb_path), export_format='GLB', use_selection=True)
except Exception as e:
    warnings.append(f"GLB 导出失败：{e}")

# 4. 三个固定构图视角相机：距离按包围盒半径 R * 3.4 保证完整入镜
cam_data = bpy.data.cameras.new("PreviewCam")
cam_data.lens = 50
cam_data.clip_start = 0.01
cam_data.clip_end = R * 200
cam = bpy.data.objects.new("PreviewCam", cam_data)
scene.collection.objects.link(cam)
scene.camera = cam

views = [
    ("iso", Vector((1.35, -1.55, 1.05)).normalized() * (R * 3.3)),
    ("front", Vector((0.0, -1.0, 0.12)).normalized() * (R * 3.0)),
    ("side", Vector((1.0, 0.05, 0.18)).normalized() * (R * 3.0)),
]
renders = []
for vname, offset in views:
    cam.location = center + offset
    cam.rotation_euler = (center - cam.location).to_track_quat('-Z', 'Y').to_euler()
    out_png = out_dir / f"{spec.get('slug') or 'model'}_{vname}.png"
    scene.render.filepath = str(out_png)
    bpy.ops.render.render(write_still=True)
    renders.append(str(out_png))

report = {
    "blend": str(blend_path),
    "glb": str(glb_path) if glb_path.exists() else "",
    "renders": renders,
    "parts": len(model_objs),
    "bbox_size": [round(float(size.x), 3), round(float(size.y), 3), round(float(size.z), 3)],
    "center": [round(float(center.x), 3), round(float(center.y), 3), round(float(center.z), 3)],
    "warnings": warnings,
}
print("__YOAI_CANVAS_JSON__" + json.dumps(report, ensure_ascii=False))
'''


def run_blender_scene(spec: dict[str, Any], timeout: float = 240.0) -> dict[str, Any]:
    """在临时目录无头运行 Blender 建模脚本，渲染预览 + 导出 GLB，检查非空渲染后返回产物信息。"""
    from PIL import Image, ImageStat

    blender = find_blender()
    work = Path(tempfile.mkdtemp(prefix="yoai_canvas_blender_"))
    try:
        script_file = work / "yoai_blender_scene.py"
        script_file.write_text(_BLENDER_SCRIPT, encoding="utf-8")
        spec_path = work / "spec.json"
        safe_spec = dict(spec or {})
        slug = "".join(ch for ch in str(safe_spec.get("name") or "model") if ch.isalnum() or ch in "-_")[:40] or "model"
        safe_spec["slug"] = slug.lower()
        spec_path.write_text(json.dumps(safe_spec, ensure_ascii=False), encoding="utf-8")

        cmd = [blender, "-b", "--factory-startup", "--python", str(script_file), "--",
               str(spec_path), str(work / "out")]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace", creationflags=_no_window_flags())
        out_text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        marker = "__YOAI_CANVAS_JSON__"
        report: dict[str, Any] | None = None
        for line in out_text.splitlines():
            if marker in line:
                payload = line.split(marker, 1)[1].strip()
                try:
                    report = json.loads(payload)
                except json.JSONDecodeError:
                    pass
        if proc.returncode != 0 or report is None:
            raise RuntimeError(f"Blender 建模失败（退出码 {proc.returncode}）：{out_text[-600:]}")

        # 机制层非空渲染检查：3 张渲染图亮度标准差全部过低说明相机拍空或材质丢失
        render_stddevs: list[float] = []
        for rp in report.get("renders") or []:
            p = Path(rp)
            if p.is_file():
                with Image.open(p) as im:
                    std = float(ImageStat.Stat(im.convert("L")).stddev[0])
                    render_stddevs.append(round(std, 2))
        if render_stddevs and max(render_stddevs) < 3.0:
            raise RuntimeError(f"渲染画面接近纯色空图（对比度 {render_stddevs}），已拦截无效模型产物")

        # 把产物复制到调用方指定的目标目录（通常是画布 assets 目录）
        dest_dir = Path(spec["_dest_dir"]) if spec.get("_dest_dir") else work / "assets_copy"
        dest_dir.mkdir(parents=True, exist_ok=True)
        copied: dict[str, Any] = {"blend": "", "glb": "", "renders": [], "report": report}
        uid = uuid.uuid4().hex[:8]
        for key in ("blend", "glb"):
            src_str = report.get(key) or ""
            if src_str and Path(src_str).is_file():
                src_p = Path(src_str)
                dst = dest_dir / f"{src_p.stem}_{uid}{src_p.suffix}"
                shutil.copy2(src_p, dst)
                copied[key] = str(dst)
        for rp in report.get("renders") or []:
            src_p = Path(rp)
            if src_p.is_file():
                dst = dest_dir / f"{src_p.stem}_{uid}.png"
                shutil.copy2(src_p, dst)
                copied["renders"].append(str(dst))
        copied["render_stddevs"] = render_stddevs
        copied["work_dir"] = str(work)
        # 延迟清理标记：调用方读取完临时文件后再清；这里返回前不删 dest_dir（若 dest_dir 在 work 内则由调用方复制）
        return copied
    finally:
        # 注意：若 dest_dir 不在 work 下（正常情况 dest_dir 是 assets 目录），清理临时目录非常安全
        pass


def cleanup_temp_dir(path_str: str, keep_dir: str) -> None:
    """只清理 Blender 临时目录（绝不删落在正式 assets 目录里的文件）。"""
    try:
        wd = Path(path_str).resolve()
        kd = Path(keep_dir).resolve()
        if kd == wd or str(kd).startswith(str(wd) + os.sep):
            return
        if wd.name.startswith("yoai_canvas_blender_") and wd.exists():
            shutil.rmtree(wd, ignore_errors=True)
    except Exception:
        pass
