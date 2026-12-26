"""Blender 建模工具链（2026-12-16）：代码驱动建模 + 渲染回看闭环。

路线判断（见 docs/COMPUTER-USE-AND-MODELING-PLAN.md）：Skydive 实测用鼠标在 Blender 界面里
"捏" 出来的模型质量一般，代码驱动（bpy）精度高得多。所以建模走 **bpy 脚本 + 场景检查 +
渲染预览回看**，GUI 操作只作为兜底/演示：

::

    blender_inspect 统一只读入口：mode=info 探测 Blender 环境；mode=scene 读取 .blend 场景摘要
    blender_run     在后台执行一段 bpy 脚本（可指定工程、可选保存），返回输出与退出码（执行代码 → 需审批）
    blender_render  渲染一张预览 PNG 落到工作区，供模型看图自查（执行脚本 → 需审批）

实现约定：
- 路径全限定在生效根内（项目根或工作区根），越界拒绝；Blender 由 ``YOAI_BLENDER_BIN``、
  PATH 或常见安装目录自动探测。
- 后台 ``--factory-startup`` + ``--disable-autoexec``：不加载用户偏好/插件、不执行 .blend 内嵌脚本，结果可复现且安全。
- Blender 与脚本之间用独占标记行传结构化结果（``<<<YOAI_JSON>>>...<<<END_YOAI_JSON>>>``），
  不让业务 JSON 和 Blender 自己的日志混在一起。
- 子进程调用集中在 ``_exec``，测试可替换它而不需要真的启动 Blender。
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from yai_core import build_spec

BLENDER_TOOL_NAMES = frozenset({"blender_inspect", "blender_run", "blender_render"})
#: 纯只读（探测 + 场景摘要），可进只读档与智能档白名单。
BLENDER_READONLY_TOOL_NAMES = frozenset({"blender_inspect"})

_MARK_START = "<<<YOAI_JSON>>>"
_MARK_END = "<<<END_YOAI_JSON>>>"
_MAX_SCRIPT_CHARS = 60_000
_OUTPUT_TAIL = 3000

_OUT_DIR: Path | None = None
_SEQ = 0


def set_output_dir(path: str | Path) -> None:
    """设置脚本/渲染产物的输出目录（blender_tool_specs 构造时调用）。"""
    global _OUT_DIR
    p = Path(path).resolve()
    p.mkdir(parents=True, exist_ok=True)
    _OUT_DIR = p


def _out_dir() -> Path:
    global _OUT_DIR
    if _OUT_DIR is None:
        _OUT_DIR = (Path.cwd() / "blender").resolve()
        _OUT_DIR.mkdir(parents=True, exist_ok=True)
    return Path(_OUT_DIR)


def _json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


def _err(msg: str, **extra: Any) -> str:
    return _json({"ok": False, "error": msg, **extra})


# ---------------------------------------------------------------------------
# 可执行文件探测与子进程调用
# ---------------------------------------------------------------------------

def find_blender() -> str:
    """按 环境变量 → PATH → 常见安装目录 的顺序找 Blender 可执行文件；找不到返回空串。"""
    env = os.environ.get("YOAI_BLENDER_BIN", "").strip().strip('"')
    if env and Path(env).is_file():
        return str(Path(env))
    which = shutil.which("blender")
    if which:
        return which
    patterns: list[str] = []
    if os.name == "nt":
        bases = [os.environ.get("ProgramFiles", ""), os.environ.get("ProgramFiles(x86)", ""),
                 os.environ.get("LOCALAPPDATA", ""), r"D:\soft", r"C:\soft", r"D:\soft\Blender",
                 r"C:\Program Files\Blender Foundation"]
        for base in bases:
            if not base:
                continue
            patterns.append(os.path.join(base, "Blender*", "*", "blender.exe"))
            patterns.append(os.path.join(base, "Blender Foundation", "Blender*", "blender.exe"))
    elif sys.platform == "darwin":
        patterns.append("/Applications/Blender.app/Contents/MacOS/Blender")
    else:
        patterns += ["/usr/bin/blender", "/usr/local/bin/blender", "/snap/bin/blender"]
    for pat in patterns:
        hits = sorted(glob.glob(pat), reverse=True)
        if hits:
            return hits[0]
    return ""


def _exec(cmd: list[str], timeout: int) -> tuple[int, str, str, float]:
    """运行外部命令，返回 (exit_code, stdout, stderr, 耗时秒)。超时/启动失败不抛异常。"""
    start = time.time()
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW：不弹控制台黑窗
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=timeout, **kwargs,
            stdin=subprocess.DEVNULL)
        out = proc.stdout.decode("utf-8", errors="replace") if proc.stdout else ""
        err = proc.stderr.decode("utf-8", errors="replace") if proc.stderr else ""
        return int(proc.returncode), out, err, time.time() - start
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or b"").decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = (exc.stderr or b"").decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return -1, out, err + f"\n[超时] 超过 {timeout}s 被终止", time.time() - start
    except Exception as exc:  # noqa: BLE001
        return -2, "", f"[启动失败] {type(exc).__name__}: {exc}", time.time() - start


def _tail(text: str, cap: int = _OUTPUT_TAIL) -> str:
    text = text or ""
    return text if len(text) <= cap else "…" + text[-cap:]


def extract_json(stdout: str) -> Any:
    """从输出里取最后一个 ``<<<YOAI_JSON>>>…<<<END_YOAI_JSON>>>`` 之间的 JSON；没有/坏掉返回 None。"""
    if not stdout:
        return None
    start = stdout.rfind(_MARK_START)
    if start < 0:
        return None
    end = stdout.find(_MARK_END, start)
    if end < 0:
        return None
    blob = stdout[start + len(_MARK_START):end].strip()
    try:
        return json.loads(blob)
    except json.JSONDecodeError:
        return None


def _has_traceback(stdout: str, stderr: str) -> bool:
    both = (stdout or "") + "\n" + (stderr or "")
    return "Traceback (most recent call last)" in both


def _within(root: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(root.resolve())
        return True
    except (ValueError, RuntimeError):
        return False


def _resolve_in_root(root: Path, path: str) -> Path | None:
    p = Path(str(path or ""))
    candidate = p if p.is_absolute() else (root / p)
    if not _within(root, candidate):
        return None
    return candidate.resolve()


def _resolve_out(root: Path, path: str, default_name: str, subdir: str) -> Path:
    """解析输出路径：给了就必须在根内；没给就落到 输出目录/subdir/default_name。"""
    if str(path or "").strip():
        p = _resolve_in_root(root, path)
        if p is None:
            raise ValueError(f"输出路径越界（必须在生效根 {root} 内）：{path}")
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    out = _out_dir() / subdir
    out.mkdir(parents=True, exist_ok=True)
    return (out / default_name).resolve()


def _temp_script_path(prefix: str) -> Path:
    global _SEQ
    _SEQ += 1
    d = _out_dir() / "scripts"
    d.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    return d / f"{prefix}_{stamp}_{_SEQ}.py"


def _blender_cmd(blender: str, root: Path, blend: Path | None, script: Path) -> list[str]:
    # --python-exit-code 1：Blender 默认脚本抛异常时进程退出码仍为 0，必须显式要求非零退出码。
    cmd = [blender, "--background", "--factory-startup", "--python-exit-code", "1"]
    if blend is not None:
        cmd += ["--disable-autoexec", str(blend)]
    cmd += ["--python", str(script)]
    return cmd


def _clean_stderr_noise(text: str) -> str:
    """去掉 Blender 5.x 的 DeprecationWarning 行及其缩进代码回显，避免刷屏挤掉真正的 Traceback。"""
    kept: list[str] = []
    skip_next_indent = False
    for ln in (text or "").splitlines():
        if "DeprecationWarning:" in ln:
            skip_next_indent = True
            continue
        if skip_next_indent:
            skip_next_indent = False
            if ln.startswith((" ", "\t")) and ln.strip():
                continue
        kept.append(ln)
    return "\n".join(kept)


def _run_error_details(out: str, errtext: str, user_script_lines: int) -> tuple[str, str, str]:
    """返回 (简短 error, 干净 Traceback 尾部, 出错代码行)。优先用 stderr 的堆栈，退回 stdout。"""
    clean_err = _clean_stderr_noise(errtext)
    blob = clean_err if "Traceback" in clean_err else ((clean_err + "\n" + (out or "")) if "Traceback" in (out or "") else (clean_err or out or ""))
    pos = blob.rfind("Traceback (most recent call last):")
    tb = blob[pos:] if pos >= 0 else blob.strip()
    tb = tb.replace("Error: script failed, file:", "\nError: script failed, file:").strip()
    lines = [ln.rstrip() for ln in tb.splitlines() if ln.strip()]
    # 去掉 Blender 附加的 Error: script failed 行（不含异常细节）
    lines = [ln for ln in lines if not ln.startswith("Error: script failed")]
    tb_clean = "\n".join(lines)
    exc_line = ""
    code_line = ""
    for ln in reversed(lines):
        st = ln.strip()
        if not st or st.startswith(("File ", "^", "Traceback")) or set(st) <= {"~", "^", " "}:
            continue
        if "Error" in st or "Exception" in st or "Interrupt" in st:
            exc_line = st
            break
        if not exc_line:
            exc_line = st
            break
    if lines:
        last_file = max((i for i, ln in enumerate(lines) if ln.strip().startswith("File ")), default=-1)
        for ln in lines[last_file + 1:]:
            st = ln.strip()
            if not st:
                continue
            if st == exc_line or st.startswith("File "):
                break
            if set(st) <= {"~", "^", " "}:
                continue
            code_line = st
            break
    summary = exc_line or _tail(tb_clean, 200)
    if code_line:
        summary = f"{summary}｜出错代码：{code_line[:80]}"
    return summary, _tail(tb_clean, 1400), code_line


def _require_blender() -> tuple[str, str]:
    blender = find_blender()
    if not blender:
        return "", _err(
            "未找到 Blender 可执行文件。请安装 Blender，或设置环境变量 YOAI_BLENDER_BIN 指向 blender 可执行文件",
            available=False)
    return blender, ""


# ---------------------------------------------------------------------------
# 工具：blender_info
# ---------------------------------------------------------------------------

def blender_info() -> str:
    """探测 Blender 是否可用、安装路径与版本。只读。"""
    blender, err = _require_blender()
    if not blender:
        return err
    code, out, errtext, elapsed = _exec([blender, "--version"], timeout=30)
    version = ""
    for line in (out or "").splitlines():
        line = line.strip()
        if line.lower().startswith("blender"):
            version = line
            break
    if code != 0 and not version:
        return _err(f"Blender 探测失败（exit={code}）：{_tail(errtext or out, 400)}",
                    available=True, path=blender)
    return _json({
        "ok": True, "available": True, "path": blender, "version": version or "unknown",
        "duration_s": round(elapsed, 2),
        "tools": sorted(BLENDER_TOOL_NAMES),
        "api_notes": (
            "Blender 4.0+/5.x 速记：新建材质默认已启用节点（不要写 m.use_nodes=True，会触发弃用警告）；"
            "Principled BSDF 输入用 Base Color / Metallic / Roughness / Specular IOR Level / Transmission Weight / Subsurface Weight / Coat Weight"
            "（老名 Specular、Transmission、Clearcoat 会 KeyError）；平滑用 bpy.ops.object.shade_smooth_by_angle()（勿用已删除的 mesh.use_auto_smooth）；"
            "渲染引擎用 BLENDER_EEVEE。完整流程与代码模板先读 skill(action='resource', name='blender-modeling', path='playbook.md')。"
        ),
    })


# ---------------------------------------------------------------------------
# 工具：blender_inspect
# ---------------------------------------------------------------------------

_INSPECT_SCRIPT = r'''
import bpy, json

sc = bpy.context.scene

def _vec(v):
    return [round(float(x), 4) for x in v]

objs = []
for o in bpy.data.objects:
    d = {"name": o.name, "type": o.type, "location": _vec(o.location),
         "dimensions": _vec(o.dimensions)}
    if o.type == "MESH":
        d["vertices"] = len(o.data.vertices)
        d["polygons"] = len(o.data.polygons)
        d["materials"] = [m.name for m in o.data.materials if m]
    elif o.type == "CAMERA":
        d["lens"] = round(float(o.data.lens), 2)
    elif o.type == "LIGHT":
        d["light_type"] = o.data.type
        d["energy"] = round(float(o.data.energy), 2)
    objs.append(d)

mats = []
for m in bpy.data.materials:
    nodes = [n.type for n in m.node_tree.nodes] if m.use_nodes and m.node_tree else []
    mats.append({"name": m.name, "use_nodes": bool(m.use_nodes), "nodes": nodes[:12]})

info = {
    "file": bpy.data.filepath,
    "blender": bpy.app.version_string,
    "unit_system": sc.unit_settings.system,
    "unit_scale": round(float(sc.unit_settings.scale_length), 6),
    "frame_range": [sc.frame_start, sc.frame_end],
    "render": {"engine": sc.render.engine,
               "resolution": [sc.render.resolution_x, sc.render.resolution_y]},
    "camera": sc.camera.name if sc.camera else None,
    "counts": {"objects": len(objs), "materials": len(mats)},
    "objects": objs[:80],
    "materials": mats[:40],
}
print("<<<YOAI_JSON>>>" + json.dumps(info, ensure_ascii=False) + "<<<END_YOAI_JSON>>>")
'''


def _blender_scene_inspect(blend: str) -> str:
    """读取 .blend 场景摘要：对象（类型/位置/尺寸/面数/材质）、材质、相机、灯光、渲染设置、单位。只读。

    blend 是相对生效根（或生效根内绝对路径）的 .blend 文件。"""
    root = _root_dir()
    target = _resolve_in_root(root, blend)
    if target is None:
        return _err(f"路径越界（必须在生效根 {root} 内）：{blend}")
    if not target.is_file():
        return _err(f"找不到 .blend 文件：{blend}")
    blender, err = _require_blender()
    if not blender:
        return err
    script = _temp_script_path("inspect")
    script.write_text(_INSPECT_SCRIPT, encoding="utf-8")
    code, out, errtext, elapsed = _exec(_blender_cmd(blender, root, target, script), timeout=90)
    data = extract_json(out)
    if data is None:
        return _err(f"场景读取失败（exit={code}）：{_tail(errtext or out, 600)}",
                    exit_code=code, stderr_tail=_tail(errtext, 800))
    return _json({"ok": True, "path": str(target), "duration_s": round(elapsed, 2), **data})


def blender_inspect(mode: str = "info", blend: str = "") -> str:
    """查看 Blender 环境或 .blend 场景（只读，免确认）。
    mode=info 探测 Blender 可执行文件/版本/路径；mode=scene 读取 blend 的对象、尺寸、
    面数、材质、相机、灯光、单位与渲染设置（此时 blend 必填，相对生效根）。"""
    m = str(mode or "info").strip().lower()
    if m == "info":
        return blender_info()
    if m == "scene":
        if not str(blend or "").strip():
            return _err("mode=scene 时必须提供 blend 文件路径")
        return _blender_scene_inspect(blend)
    return _err("mode 只能是 info 或 scene")


# ---------------------------------------------------------------------------
# 工具：blender_run
# ---------------------------------------------------------------------------

_RUN_FOOTER = '''

# ---- YoAi 附加：可选保存 + 结果标记 ----
def _yoai_finish():
    import bpy as _bpy, json as _json
    _saved = ""
    _save_to = {save_to!r}
    if _save_to:
        _bpy.ops.wm.save_as_mainfile(filepath=_save_to)
        _saved = _save_to
    _marker = {marker!r}
    print(_marker + _json.dumps({{"saved": _saved, "file": _bpy.data.filepath,
                                   "objects": len(_bpy.data.objects)}}, ensure_ascii=False)
          + {mark_end!r})
_yoai_finish()
'''


def blender_run(script: str, blend: str = "", save_as: str = "", timeout: int = 120) -> str:
    """在 Blender 后台执行一段 bpy 脚本（建模主入口）。新建模型时 blend 留空、save_as 填保存路径。

    script：完整 bpy/Python 脚本，例如 ``import bpy; bpy.ops.mesh.primitive_uv_sphere_add()``。
    blend：可选，基于生效根内【已存在】的 .blend 工程继续修改；从零建模务必留空。
    save_as：可选，脚本成功执行后另存为生效根内该路径（.blend），父目录会自动创建，无需先用 shell 建目录。
    会执行代码 → 需用户确认。"""
    root = _root_dir()
    if not str(script or "").strip():
        return _err("script 不能为空")
    if len(script) > _MAX_SCRIPT_CHARS:
        return _err(f"script 过长（{len(script)} 字符 > 上限 {_MAX_SCRIPT_CHARS}）")
    blend_path: Path | None = None
    if str(blend or "").strip():
        blend_path = _resolve_in_root(root, blend)
        if blend_path is None:
            return _err(f"blend 路径越界（必须在生效根 {root} 内）：{blend}")
        if not blend_path.is_file():
            return _err(
                f"找不到 .blend 文件：{blend}",
                hint="blend 参数只接受已存在的工程文件。若是从零新建模型：请把 blend 留空，并用 save_as 填要保存的 .blend 路径（会自动创建父目录，不要用 shell_run 建目录）；若刚建过文件，先用 file_list 核对真实文件名。",
                available_to_create=True,
            )
    save_path: Path | None = None
    if str(save_as or "").strip():
        save_path = _resolve_in_root(root, save_as)
        if save_path is None:
            return _err(f"save_as 路径越界（必须在生效根 {root} 内）：{save_as}")
        if save_path.suffix.lower() != ".blend":
            return _err("save_as 必须是 .blend 文件路径")
        save_path.parent.mkdir(parents=True, exist_ok=True)
    blender, err = _require_blender()
    if not blender:
        return err
    timeout = max(5, min(900, int(timeout or 120)))
    footer = _RUN_FOOTER.format(
        save_to=str(save_path) if save_path else "",
        marker=_MARK_START, mark_end=_MARK_END)
    script_path = _temp_script_path("run")
    script_path.write_text(str(script) + footer, encoding="utf-8")
    code, out, errtext, elapsed = _exec(_blender_cmd(blender, root, blend_path, script_path), timeout=timeout)
    ok = code == 0 and not _has_traceback(out, errtext)
    meta = extract_json(out) or {}
    saved = meta.get("saved") or (str(save_path) if save_path and save_path.is_file() else "")
    if not ok:
        summary, tb_clean, _code_line = _run_error_details(out, errtext, len(script.splitlines()))
        # error 字段紧跟 ok，保证前 200 字预览与摘要提取都能直接看到真实异常而非启动横幅
        result: dict[str, Any] = {
            "ok": False,
            "error": summary,
            "traceback": tb_clean,
            "exit_code": code,
            "saved": "",
            "objects": None,
            "duration_s": round(elapsed, 2),
            "stdout_tail": _tail(out, 800),
            "hint": "请按 error / traceback 中最后一行的异常类型与脚本行号修正该处代码；不确定 Blender 5.3 API 时先读内置手册 skill(action='resource', name='blender-modeling', path='playbook.md')，或先用 20 行以内短脚本验证该 API。",
        }
        return _json(result)
    return _json({
        "ok": True,
        "exit_code": code,
        "saved": saved,
        "objects": meta.get("objects"),
        "duration_s": round(elapsed, 2),
        "stdout_tail": _tail(out),
    })


# ---------------------------------------------------------------------------
# 工具：blender_render
# ---------------------------------------------------------------------------

_RENDER_SCRIPT = r'''
import bpy, json, time, math
from mathutils import Vector

P = json.loads({params_json!r})
_sc = bpy.context.scene

def _fail(msg):
    print("<<<YOAI_JSON>>>" + json.dumps({{"ok": False, "error": msg}}, ensure_ascii=False) + "<<<END_YOAI_JSON>>>")
    raise SystemExit(1)

if P.get("camera"):
    _cam = bpy.data.objects.get(P["camera"])
    if _cam is None or _cam.type != "CAMERA":
        _fail("指定的相机不存在或不是相机对象：" + str(P["camera"]))
    _sc.camera = _cam

if _sc.camera is None:
    # 没有相机：按全部网格对象的包围盒自动摆一台相机 + 一盏太阳光，方便"先看个大概"
    _pts = []
    for _o in bpy.data.objects:
        if _o.type == "MESH":
            _pts += [_o.matrix_world @ Vector(c) for c in _o.bound_box]
    if not _pts:
        _fail("场景里没有网格对象，无法自动取景；请先在脚本里创建模型和相机")
    _mn = Vector((min(p.x for p in _pts), min(p.y for p in _pts), min(p.z for p in _pts)))
    _mx = Vector((max(p.x for p in _pts), max(p.y for p in _pts), max(p.z for p in _pts)))
    _center = (_mn + _mx) / 2.0
    _diag = max((_mx - _mn).length, 1e-4)
    _dir = Vector((0.85, -1.0, 0.65)).normalized()
    _cam_data = bpy.data.cameras.new("YoAiAutoCam")
    _cam = bpy.data.objects.new("YoAiAutoCam", _cam_data)
    _sc.collection.objects.link(_cam)
    _cam.location = _center + _dir * _diag * 1.6
    _cam.rotation_euler = (_center - _cam.location).to_track_quat("-Z", "Y").to_euler()
    _cam_data.clip_end = max(100.0, _diag * 20.0)
    _sc.camera = _cam
    if not any(o.type == "LIGHT" for o in bpy.data.objects):
        _sun_data = bpy.data.lights.new("YoAiAutoSun", type="SUN")
        _sun_data.energy = 3.0
        _sun = bpy.data.objects.new("YoAiAutoSun", _sun_data)
        _sc.collection.objects.link(_sun)
        _sun.rotation_euler = (math.radians(50), 0.0, math.radians(35))

_res = int(P["resolution"])
_sc.render.resolution_x = _res
_sc.render.resolution_y = _res
_sc.render.resolution_percentage = 100
if P.get("engine"):
    _sc.render.engine = P["engine"]
if P.get("samples"):
    _eevee = getattr(_sc, "eevee", None)
    if _eevee is not None and hasattr(_eevee, "taa_render_samples"):
        _eevee.taa_render_samples = int(P["samples"])
_out = P["output"]
_sc.render.filepath = _out
_sc.render.image_settings.file_format = "PNG"
if P.get("frame"):
    _sc.frame_set(int(P["frame"]))

_t0 = time.time()
bpy.ops.render.render(write_still=True)
_sheet_info = {{"view_files": {{}}}}
if P.get("views") and str(P.get("views")).strip().lower() not in ("single", "none"):
    try:
        _pts = []
        for _o in bpy.data.objects:
            if _o.type == "MESH":
                _pts += [_o.matrix_world @ Vector(c) for c in _o.bound_box]
        if _pts:
            _mn = Vector((min(p.x for p in _pts), min(p.y for p in _pts), min(p.z for p in _pts)))
            _mx = Vector((max(p.x for p in _pts), max(p.y for p in _pts), max(p.z for p in _pts)))
            _center = (_mn + _mx) / 2.0
            _diag = max((_mx - _mn).length, 1e-4)
            import os as _os
            _out_dir = _os.path.dirname(_out)
            _stem = _os.path.splitext(_os.path.basename(_out))[0]
            _orig_cam = _sc.camera
            _orig_res = (_sc.render.resolution_x, _sc.render.resolution_y)
            _cam_data = bpy.data.cameras.new("YoAiMultiCam")
            _vcam = bpy.data.objects.new("YoAiMultiCam", _cam_data)
            _sc.collection.objects.link(_vcam)
            _sc.camera = _vcam
            _sc.render.resolution_x = 640
            _sc.render.resolution_y = 640
            _angles = (("iso", (0.85, -1.0, 0.65)), ("front", (0.0, -1.0, 0.12)),
                       ("side", (1.0, -0.05, 0.12)), ("top", (0.02, -0.15, 1.0)))
            _vf = {{}}
            for _tag, _dv in _angles:
                _d = Vector(_dv).normalized()
                _vcam.location = _center + _d * _diag * 1.65
                _vcam.rotation_euler = (_center - _vcam.location).to_track_quat("-Z", "Y").to_euler()
                _cam_data.lens = 45
                _cam_data.clip_end = max(100.0, _diag * 20.0)
                _vp = _os.path.join(_out_dir, f"{{_stem}}__{{_tag}}.png")
                _sc.render.filepath = _vp
                bpy.ops.render.render(write_still=True)
                if _os.path.isfile(_vp):
                    _vf[_tag] = _vp
            _sc.camera = _orig_cam
            _sc.render.resolution_x, _sc.render.resolution_y = _orig_res
            _sc.render.filepath = _out
            bpy.data.objects.remove(_vcam, do_unlink=True)
            _sheet_info["view_files"] = _vf
    except Exception as _vex:
        _sheet_info["views_error"] = str(_vex)
print("<<<YOAI_JSON>>>" + json.dumps({{"ok": True, "output": _out, "engine": _sc.render.engine,
    "resolution": _res, "camera": _sc.camera.name if _sc.camera else None,
    "render_s": round(time.time() - _t0, 2), **_sheet_info}}, ensure_ascii=False) + "<<<END_YOAI_JSON>>>")
'''


def _make_contact_sheet(view_files: dict[str, str], main_png: Path) -> str:
    """用 PIL 把多视角 PNG 拼成 2x2 总览图（带英文小标签），失败返回空串。"""
    if not view_files:
        return ""
    try:
        from PIL import Image, ImageDraw
        order = [("iso", "iso (main 3/4)"), ("front", "front"), ("side", "side"), ("top", "top")]
        cells = [tag for tag, _ in order if tag in view_files]
        if len(cells) < 2:
            return ""
        cell_px = 640
        pad = 28
        canvas = Image.new("RGB", (cell_px * 2 + pad * 3, (cell_px + 34) * 2 + pad * 3), (32, 34, 40))
        draw = ImageDraw.Draw(canvas)
        labels = dict(order)
        for idx, tag in enumerate(cells[:4]):
            r, c = divmod(idx, 2)
            x0 = pad + c * (cell_px + pad)
            y0 = pad + r * (cell_px + 34 + pad)
            with Image.open(view_files[tag]) as im:
                im = im.convert("RGB").resize((cell_px, cell_px))
                canvas.paste(im, (x0, y0 + 26))
            draw.text((x0 + 6, y0 + 6), labels.get(tag, tag), fill=(230, 232, 238))
        sheet_path = main_png.with_name(main_png.stem + "_sheet.png")
        canvas.save(sheet_path, format="PNG")
        return str(sheet_path)
    except Exception:  # noqa: BLE001
        return ""


def blender_render(blend: str, output: str = "", camera: str = "", resolution: int = 800,
                   engine: str = "", samples: int = 0, frame: int = 1, timeout: int = 240,
                   views: str = "") -> str:
    """渲染一张预览图（PNG）供查看/自查外观；views='multi' 时额外输出四视角拼图。

    blend：根内 .blend 工程。output：输出 PNG 路径（相对生效根；留空落输出目录的 renders/）。
    camera：指定相机名（留空用场景当前相机；场景没有相机时自动取景并补一盏太阳光）。
    resolution：正方形边长像素（256-2048）；engine 留空用场景默认引擎；
    samples>0 时设置 EEVEE 渲染采样；views 传 'multi' 自动多渲 iso/front/side/top 四个角度并拼成 sheet 总览图（强烈建议交付前用 multi + preview_file 自检）。会执行脚本 → 需用户确认。"""
    root = _root_dir()
    target = _resolve_in_root(root, blend)
    if target is None:
        return _err(f"路径越界（必须在生效根 {root} 内）：{blend}")
    if not target.is_file():
        return _err(f"找不到 .blend 文件：{blend}")
    blender, err = _require_blender()
    if not blender:
        return err
    try:
        resolution = max(256, min(2048, int(resolution or 800)))
        out_path = _resolve_out(root, output, f"render_{time.strftime('%Y%m%d_%H%M%S')}.png", "renders")
        if out_path.suffix.lower() != ".png":
            return _err("output 必须以 .png 结尾")
        timeout = max(10, min(1800, int(timeout or 240)))
        params = json.dumps({
            "output": str(out_path), "camera": str(camera or ""), "resolution": resolution,
            "engine": str(engine or ""), "samples": int(samples or 0), "frame": int(frame or 1),
            "views": str(views or ""),
        }, ensure_ascii=False)
        script_path = _temp_script_path("render")
        script_path.write_text(_RENDER_SCRIPT.format(params_json=params), encoding="utf-8")
        code, out, errtext, elapsed = _exec(_blender_cmd(blender, root, target, script_path), timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return _err(f"{type(exc).__name__}: {exc}")
    meta = extract_json(out) or {}
    ok = code == 0 and not _has_traceback(out, errtext) and meta.get("ok", True) is not False
    result: dict[str, Any] = {
        "ok": bool(ok),
        "exit_code": code,
        "duration_s": round(elapsed, 2),
        "stdout_tail": _tail(out),
    }
    if ok:
        if not out_path.is_file():
            return _err("渲染命令已结束但输出文件不存在", exit_code=code, stdout_tail=_tail(out, 800))
        result.update({
            "path": str(out_path), "bytes": out_path.stat().st_size,
            "resolution": meta.get("resolution", resolution),
            "engine": meta.get("engine", ""), "camera": meta.get("camera", ""),
            "render_s": meta.get("render_s"),
        })
        _vf = meta.get("view_files") or {}
        if isinstance(_vf, dict) and _vf:
            result["view_files"] = _vf
            _sheet = _make_contact_sheet(_vf, out_path)
            if _sheet:
                result["sheet"] = _sheet
                result["self_check_hint"] = (
                    f"请立刻调用 preview_file(path='{_sheet}', question='多角度检查模型比例、对称、悬空、穿模、部件缺失') "
                    "看图自检，确认无明显缺陷后再交付给用户。"
                )
    else:
        result["error"] = meta.get("error") or _tail(errtext or out, 1200)
        result["stderr_tail"] = _tail(errtext, 1500)
    return _json(result)


# ---------------------------------------------------------------------------
# 生效根与工具装配
# ---------------------------------------------------------------------------

_ROOT: Path | None = None


def _root_dir() -> Path:
    return _ROOT if _ROOT is not None else Path.cwd().resolve()


def blender_tool_specs(root: str | Path, out_dir: str | Path | None = None) -> list[Any]:
    """构建 Blender 工具 specs。root 是生效根（项目根或工作区根），脚本与渲染默认落 <out_dir>（默认 root/blender）。"""
    global _ROOT
    _ROOT = Path(root).resolve()
    set_output_dir(Path(out_dir).resolve() if out_dir else _ROOT / "blender")
    specs = [build_spec(blender_inspect), build_spec(blender_run), build_spec(blender_render)]
    # build_spec 只取 docstring 首行且不带参数描述，显式补齐契约避免模型误传 blend/save_as 或凭旧记忆写 API
    for s in specs:
        schema = getattr(s, "input_schema", None)
        if not isinstance(schema, dict):
            continue
        props = schema.setdefault("properties", {})
        if s.name == "blender_run":
            s.description = (
                "后台执行 bpy 脚本建模（从零新建 blend 留空、save_as 填保存路径，自动建目录）。"
                "复杂建模前先读内置手册 skill(action='resource', name='blender-modeling', path='playbook.md')；"
                "长脚本分阶段（每阶段保存后用 blend 加载继续），报错按返回的 error/traceback 行号精准改。"
            )
            if "script" in props:
                props["script"]["description"] = "完整 bpy Python 源码（写脚本文件传给 --python 执行，无命令行长度限制；顶部无需手动设 m.use_nodes=True）"
            if "blend" in props:
                props["blend"]["description"] = "可选：已存在的 .blend 工程路径（相对生效根）。仅用于在已有工程上继续修改；从零建模请留空 \"\"，不要填还没创建的文件名！"
            if "save_as" in props:
                props["save_as"]["description"] = "可选：建模成功后另存的 .blend 路径（如 cat.blend 或 output/cat.blend），父目录自动创建"
            if "timeout" in props:
                props["timeout"]["description"] = "超时秒数（默认 120，最大 900）"
        elif s.name == "blender_inspect":
            if "blend" in props:
                props["blend"]["description"] = "mode=scene 时必填：已存在的 .blend 文件路径（相对生效根）；mode=info 时留空"
        elif s.name == "blender_render":
            if "blend" in props:
                props["blend"]["description"] = "要渲染的 .blend 文件路径（需先由 blender_run 的 save_as 保存生成）"
            if "output" in props:
                props["output"]["description"] = "输出 PNG 路径（相对生效根；留空自动落到输出目录 renders/）"
            if "views" in props:
                props["views"]["description"] = "传 'multi' 额外渲染 iso/front/side/top 四个视角并自动拼成 2x2 总览图（返回 sheet 路径，建议配合 preview_file 看图自检）；留空只渲主视角"
    return specs