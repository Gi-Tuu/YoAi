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


class CanvasTaskCancelled(Exception):
    """画布任务被用户主动取消。"""


def check_cancel(cancel_event: Any) -> None:
    if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
        raise CanvasTaskCancelled("任务已取消")


def _terminate_proc(proc: Any) -> None:
    try:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
    except Exception:
        pass


def _run_cmd_cancellable(cmd: list[str], timeout: float, cancel_event: Any = None,
                         on_proc: Callable[[Any], None] | None = None) -> tuple[int, str, str]:
    """运行命令行子进程（不弹窗），轮询期间支持取消事件即时中断。"""
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        creationflags=_no_window_flags(),
    )
    if on_proc:
        try:
            on_proc(proc)
        except Exception:
            pass
    try:
        check_cancel(cancel_event)
        deadline = time.time() + max(1.0, float(timeout))
        while True:
            try:
                out, err = proc.communicate(timeout=0.25)
                check_cancel(cancel_event)
                return proc.returncode, out or "", err or ""
            except subprocess.TimeoutExpired:
                if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
                    raise CanvasTaskCancelled("任务已取消")
                if time.time() > deadline:
                    raise TimeoutError(f"子进程执行超过 {int(timeout)} 秒被中止")
    finally:
        _terminate_proc(proc)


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

def extract_video_frame(video_path: str | Path, out_png: str | Path, at_sec: float = 0.0, width: int = 1280,
                        cancel_event: Any = None, on_proc: Any = None) -> Path:
    ffmpeg = find_ffmpeg()
    out = Path(out_png)
    out.parent.mkdir(parents=True, exist_ok=True)
    t = max(0.0, float(at_sec or 0.0))
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{t:.3f}", "-i", str(video_path),
        "-frames:v", "1", "-vf", f"scale={int(width)}:-2", str(out),
    ]
    rc, out_s, err_s = _run_cmd_cancellable(cmd, 90, cancel_event, on_proc)
    if rc != 0 or not out.is_file():
        raise RuntimeError(f"视频抽帧失败：{(err_s or out_s).strip()[:300]}")
    return out


def concat_images_to_video(image_paths: list[str | Path], durations: list[float] | None,
                           out_mp4: str | Path, width: int = 1280, height: int = 720, fps: int = 24,
                           cancel_event: Any = None, on_proc: Any = None) -> Path:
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
    rc, out_s, err_s = _run_cmd_cancellable(cmd, 180, cancel_event, on_proc)
    if rc != 0 or not out.is_file():
        raise RuntimeError(f"图片拼接视频失败：{(err_s or out_s).strip()[:400]}")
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
    timeout: float = 420.0,
    cancel_event: Any = None,
) -> list[bytes]:
    """调用 OpenAI 兼容生图接口，返回生成图片的二进制列表。支持 b64_json 与 url 两种返回。"""
    check_cancel(cancel_event)
    base = (base_url or "").strip().rstrip("/")
    if not base:
        raise ValueError("请填写生图接口 Base URL")
    if not api_key:
        raise ValueError("未找到对应 API Key（请选择钥匙库里的钥匙或先保存钥匙）")
    # 魔搭旧版 Qwen/Qwen-Image 已实测失效（排队约 5 分钟后返回 image_generation internal error），
    # 旧画布卡 meta 里若仍存该模型名，统一改走实测可用的 Qwen-Image-2.1
    if "modelscope" in base and model.strip() in ("Qwen/Qwen-Image", "Qwen/Qwen-Image:auto"):
        model = "Qwen/Qwen-Image-2.1"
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
    raw_bytes_out: list[bytes] = []

    def _sleep_cancelable(seconds: float) -> None:
        if cancel_event is not None and callable(getattr(cancel_event, "wait", None)):
            cancel_event.wait(seconds)
        else:
            import time as _t
            _t.sleep(seconds)

    def _ms_image_urls(info: dict[str, Any]) -> list[str]:
        urls = info.get("output_images")
        if not urls:
            out_obj = info.get("outputs")
            if isinstance(out_obj, dict):
                urls = out_obj.get("output_images") or out_obj.get("images") or out_obj.get("results")
            elif isinstance(out_obj, list):
                urls = out_obj
        out_urls: list[str] = []
        for it in (urls or []):
            if isinstance(it, str) and it:
                out_urls.append(it)
            elif isinstance(it, dict):
                u = it.get("url") or it.get("image") or ""
                if u:
                    out_urls.append(str(u))
        return out_urls

    def _poll_modelscope_task(task_id: str) -> list[bytes]:
        import time as _t
        poll_url = base.replace("/images/generations", "") + f"/tasks/{task_id}"
        deadline = _t.time() + max(60.0, float(timeout or 420.0))
        poll_errs = 0
        unknown_cnt = 0
        while _t.time() < deadline:
            check_cancel(cancel_event)
            _sleep_cancelable(4.0)
            check_cancel(cancel_event)
            try:
                info = _http_json("GET", poll_url, None, api_key,
                                  extra_headers={"X-ModelScope-Task-Type": "image_generation"}, timeout=60)
            except (RuntimeError, OSError) as e:
                # 轮询期间单次 429/5xx/网络超时抖动不直接杀掉整条创作链，连续失败 4 次才报错
                poll_errs += 1
                if poll_errs < 4 and _t.time() < deadline:
                    continue
                raise RuntimeError(f"魔搭任务状态查询连续失败（task_id={task_id}）：{str(e)[:200]}") from None
            poll_errs = 0
            st_s = str(info.get("task_status") or info.get("status") or "").upper()
            if st_s in ("SUCCEED", "SUCCEEDED", "SUCCESS", "COMPLETED"):
                urls = _ms_image_urls(info)
                imgs = [_download_bytes(str(u), timeout=180) for u in urls if u]
                if imgs:
                    return imgs
                raise RuntimeError(f"魔搭任务成功但 output_images 为空：{str(info)[:300]}")
            if st_s in ("FAILED", "FAILURE", "CANCELED", "CANCELLED", "ERROR"):
                raise RuntimeError(f"魔搭生图任务失败（{st_s}）：{str(info.get('errors') or info.get('message') or info)[:400]}")
            if st_s == "UNKNOWN":
                unknown_cnt += 1
                if unknown_cnt >= 5:
                    raise RuntimeError(f"魔搭任务不存在或状态 UNKNOWN（task_id={task_id}）")
        raise TimeoutError(f"魔搭生图任务超时（task_id={task_id}）")

    def _apply_res(res: dict[str, Any]) -> bool:
        nonlocal data_list, raw_bytes_out
        # 注意：魔搭异步提交回执的 task_status=SUCCEED 只代表“已受理”，无 data 时必须拿 task_id 去轮询
        if res.get("task_id") and not res.get("data"):
            raw_bytes_out = _poll_modelscope_task(str(res["task_id"]))
            return True
        data_list = res.get("data")
        return False

    def _ms_post(p_dict: dict[str, Any]) -> None:
        ms_hdr = {"X-ModelScope-Async-Mode": "true"}
        transient_marks = ("Dequeued", "image_generation internal error", "unknown FC status", "HTTP 429", "HTTP 502", "HTTP 503", "HTTP 504")
        for attempt in range(2):
            check_cancel(cancel_event)
            try:
                res = _http_json("POST", gen_url, p_dict, api_key, extra_headers=ms_hdr, timeout=timeout)
                _apply_res(res)
                return
            except RuntimeError as e:
                # 魔搭免费通道偶发 Dequeued / internal error / 限流与网关错误，重新提交一次可恢复；模型已下线（长期 RUNNING 后超时）不在这里硬扛
                if attempt == 0 and any(mk in str(e) for mk in transient_marks):
                    _sleep_cancelable(3.0)
                    continue
                raise

    if refs and "modelscope" in base:
        last_400: RuntimeError | None = None
        done_ms = False
        for img_list in (
            [_b64_data_url(b) for b in refs[:3]],
            [base64.b64encode(b).decode("ascii") for b in refs[:3]],
        ):
            p_ms = dict(payload)
            p_ms["image_url"] = img_list
            try:
                _ms_post(p_ms)
                done_ms = True
                break
            except RuntimeError as e:
                if "HTTP 400" not in str(e):
                    raise
                last_400 = e
        if not done_ms and last_400 is not None:
            raise last_400
    elif refs:
        p2 = dict(payload)
        p2["image"] = [_b64_data_url(b) for b in refs] if len(refs) > 1 else _b64_data_url(refs[0])
        try:
            res = _http_json("POST", gen_url, p2, api_key, timeout=timeout)
            _apply_res(res)
        except RuntimeError:
            data_list = None
            raw_bytes_out = []
        check_cancel(cancel_event)
        if not data_list and not raw_bytes_out:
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
        if "modelscope" in base:
            _ms_post(dict(payload))
        else:
            res = _http_json("POST", gen_url, payload, api_key, timeout=timeout)
            _apply_res(res)

    check_cancel(cancel_event)
    if raw_bytes_out:
        return raw_bytes_out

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
    cancel_event: Any = None,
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
    check_cancel(cancel_event)
    task_id = str(created.get("id") or "")
    if not task_id:
        raise RuntimeError(f"视频任务创建失败，未返回任务 id：{str(created)[:200]}")

    deadline = time.time() + timeout
    while time.time() < deadline:
        check_cancel(cancel_event)
        if cancel_event is not None and callable(getattr(cancel_event, "wait", None)):
            cancel_event.wait(poll_interval)
        else:
            time.sleep(poll_interval)
        check_cancel(cancel_event)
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


def _rgb01(c):
    named = {"red": [0.8, 0.12, 0.12], "blue": [0.12, 0.32, 0.85], "green": [0.16, 0.65, 0.25],
             "white": [0.92, 0.92, 0.92], "black": [0.03, 0.03, 0.035], "gray": [0.5, 0.5, 0.5],
             "grey": [0.5, 0.5, 0.5], "yellow": [0.92, 0.78, 0.15], "orange": [0.9, 0.45, 0.12],
             "purple": [0.55, 0.25, 0.8], "pink": [0.9, 0.4, 0.6], "gold": [0.85, 0.62, 0.2]}
    if isinstance(c, str):
        s = c.strip().lstrip("#")
        if len(s) == 3 and all(ch in "0123456789abcdefABCDEF" for ch in s):
            s = "".join(ch * 2 for ch in s)
        if len(s) == 6 and all(ch in "0123456789abcdefABCDEF" for ch in s):
            c = [int(s[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
        elif s.lower() in named:
            c = named[s.lower()]
        else:
            c = [0.5, 0.5, 0.5]
    if not isinstance(c, (list, tuple)) or len(c) < 3:
        c = [0.5, 0.5, 0.5]
    vals = [float(c[0]), float(c[1]), float(c[2])]
    if max(vals) > 1.5:
        vals = [v / 255.0 for v in vals]
    return tuple(max(0.0, min(1.0, v)) for v in vals)


def make_mat(name, color, metallic=0.1, roughness=0.45):
    m = bpy.data.materials.new(name=name)
    m.use_nodes = True
    rgb = _rgb01(color)
    bsdf = m.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (rgb[0], rgb[1], rgb[2], 1.0)
        bsdf.inputs["Metallic"].default_value = float(metallic)
        bsdf.inputs["Roughness"].default_value = float(roughness)
    m.diffuse_color = (rgb[0], rgb[1], rgb[2], 1.0)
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
    if p.get("emission") is not None or p.get("emission_strength"):
        try:
            bsdf_m = mat.node_tree.nodes.get("Principled BSDF") if mat.use_nodes else None
            ec = p.get("emission") or col
            if bsdf_m and ec:
                ec_rgb = _rgb01(ec)
                bsdf_m.inputs["Emission Color"].default_value = (ec_rgb[0], ec_rgb[1], ec_rgb[2], 1.0)
                bsdf_m.inputs["Emission Strength"].default_value = float(p.get("emission_strength") or 1.5)
        except Exception:
            pass

    custom_mesh = False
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
    elif shape in ("lathe", "revolve", "vase", "cup"):
        prof = p.get("profile") or []
        if not isinstance(prof, list) or len(prof) < 2:
            # 默认花瓶剖面（底心→外底→外壁→内沿→内壁→底内）
            prof = [[0.0, 0.0], [0.7, 0.0], [1.05, 0.35], [0.95, 1.6], [0.75, 2.6], [0.8, 2.75],
                    [0.68, 2.75], [0.62, 1.6], [0.6, 0.4], [0.0, 0.4]]
        segs = int(p.get("segments") or 64)
        verts_l, faces_l = [], []
        for k in range(segs):
            a = 2.0 * math.pi * k / segs
            ca, sa = math.cos(a), math.sin(a)
            for pt in prof:
                r = max(float(pt[0]), 0.0)
                z = float(pt[1])
                verts_l.append((r * ca, r * sa, z))
        plen = len(prof)
        for k in range(segs):
            kn = (k + 1) % segs
            for j in range(plen - 1):
                i0 = k * plen + j
                i1 = kn * plen + j
                faces_l.append((i0, i1, i1 + 1, i0 + 1))
        mesh_l = bpy.data.meshes.new(f"lathe_mesh_{idx}")
        mesh_l.from_pydata(verts_l, [], faces_l)
        mesh_l.update()
        import bmesh as _bm
        bm_l = _bm.new()
        bm_l.from_mesh(mesh_l)
        _bm.ops.remove_doubles(bm_l, verts=list(bm_l.verts), dist=1e-4)
        _bm.ops.recalc_face_normals(bm_l, faces=list(bm_l.faces))
        bm_l.to_mesh(mesh_l)
        bm_l.free()
        obj = bpy.data.objects.new(f"lathe_{idx}", mesh_l)
        scene.collection.objects.link(obj)
        obj.location = loc
        obj.rotation_euler = tuple(math.radians(float(a)) for a in (rot[0], rot[1], rot[2]))
        obj.scale = (float(scl[0]), float(scl[1]), float(scl[2]))
        custom_mesh = True
        wall = float(p.get("wall_thickness") or 0.0)
        if wall > 0:
            sm = obj.modifiers.new(name="Solidify", type='SOLIDIFY')
            sm.thickness = wall
            sm.use_even_offset = True
        for poly in mesh_l.polygons:
            poly.use_smooth = True
    elif shape in ("curve", "tube", "pipe"):
        pts = p.get("points") or [[0, 0, 0], [1, 0, 1], [2, 0, 0]]
        crv_data = bpy.data.curves.new(f"curve_{idx}", type='CURVE')
        crv_data.dimensions = '3D'
        crv_data.resolution_u = 12
        sp_c = crv_data.splines.new('NURBS')
        sp_c.points.add(len(pts) - 1)
        for i, pt in enumerate(pts):
            sp_c.points[i].co = (float(pt[0]), float(pt[1]), float(pt[2]), 1.0)
        sp_c.use_endpoint_u = True
        sp_c.order_u = min(4, len(pts))
        crv_data.bevel_depth = float(p.get("bevel_depth") or p.get("radius") or 0.18)
        crv_data.bevel_resolution = 6
        crv_data.use_fill_caps = True
        obj = bpy.data.objects.new(f"tube_{idx}", crv_data)
        scene.collection.objects.link(obj)
        obj.location = loc
        obj.rotation_euler = tuple(math.radians(float(a)) for a in (rot[0], rot[1], rot[2]))
        obj.scale = (float(scl[0]), float(scl[1]), float(scl[2]))
        activate_only(obj)
        bpy.ops.object.convert(target='MESH')
        obj = bpy.context.active_object
        custom_mesh = True
    elif shape in ("extrude", "polygon", "poly"):
        pts2 = p.get("points_2d") or p.get("points") or [[-1, -1], [1, -1], [1, 1], [-1, 1]]
        depth_e = float(p.get("depth") or p.get("height") or 0.5)
        c2 = bpy.data.curves.new(f"extrude_curve_{idx}", type='CURVE')
        c2.dimensions = '2D'
        c2.fill_mode = 'BOTH'
        c2.extrude = max(depth_e * 0.5, 0.001)
        c2.resolution_u = int(p.get("curve_res") or 4)
        sp2 = c2.splines.new('POLY')
        sp2.points.add(len(pts2) - 1)
        for i, pt in enumerate(pts2):
            sp2.points[i].co = (float(pt[0]), float(pt[1]), 0.0, 1.0)
        sp2.use_cyclic_u = True
        obj = bpy.data.objects.new(f"extrude_{idx}", c2)
        scene.collection.objects.link(obj)
        activate_only(obj)
        bpy.ops.object.convert(target='MESH')
        obj = bpy.context.active_object
        obj.location = loc
        obj.rotation_euler = tuple(math.radians(float(a)) for a in (rot[0], rot[1], rot[2]))
        obj.scale = (float(scl[0]), float(scl[1]), float(scl[2]))
        custom_mesh = True
    elif shape == "text":
        txt = str(p.get("text") or p.get("label") or p.get("content") or "YoAi")
        c3 = bpy.data.curves.new(f"text_curve_{idx}", type='FONT')
        c3.body = txt
        c3.size = float(p.get("size") or 1.0)
        c3.extrude = float(p.get("extrude") if p.get("extrude") is not None else p.get("depth", 0.2))
        c3.align_x = 'CENTER'
        c3.align_y = 'CENTER'
        if any(ord(ch) > 127 for ch in txt):
            import os as _os
            for fp in ["C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/simsun.ttc"]:
                if _os.path.exists(fp):
                    try:
                        c3.font = bpy.data.fonts.load(fp, check_existing=True)
                        break
                    except Exception:
                        pass
        obj = bpy.data.objects.new(f"text_{idx}", c3)
        scene.collection.objects.link(obj)
        activate_only(obj)
        bpy.ops.object.convert(target='MESH')
        obj = bpy.context.active_object
        obj.location = loc
        r_use = rot
        if not p.get("rotation_deg") and not p.get("rotation"):
            r_use = [90, 0, 0]
        obj.rotation_euler = tuple(math.radians(float(a)) for a in (r_use[0], r_use[1], r_use[2]))
        obj.scale = (float(scl[0]), float(scl[1]), float(scl[2]))
        custom_mesh = True
    elif shape in ("import_model", "import"):
        import os as _os
        ipath = str(p.get("path") or "")
        if not _os.path.isfile(ipath):
            raise RuntimeError(f"导入模型文件不存在：{ipath}")
        before_ids = {o.name for o in bpy.data.objects}
        ext_i = _os.path.splitext(ipath)[1].lower()
        if ext_i in (".glb", ".gltf"):
            bpy.ops.import_scene.gltf(filepath=ipath)
        elif ext_i == ".stl":
            bpy.ops.wm.stl_import(filepath=ipath)
        elif ext_i == ".obj":
            bpy.ops.wm.obj_import(filepath=ipath)
        else:
            raise RuntimeError(f"import_model 不支持的格式：{ext_i}")
        added_objs = [o for o in bpy.data.objects if o.name not in before_ids and o.type == 'MESH']
        if not added_objs:
            raise RuntimeError(f"导入文件内没有网格：{ipath}")
        for o in added_objs:
            o.select_set(False)
        if len(added_objs) > 1:
            bpy.ops.object.select_all(action='DESELECT')
            for o in added_objs:
                o.select_set(True)
            bpy.context.view_layer.objects.active = added_objs[0]
            bpy.ops.object.join()
            obj = bpy.context.active_object
        else:
            obj = added_objs[0]
        obj.location = (obj.location.x + float(loc[0]), obj.location.y + float(loc[1]), obj.location.z + float(loc[2]))
        obj.rotation_euler = (float(obj.rotation_euler[0]) + math.radians(float(rot[0])),
                              float(obj.rotation_euler[1]) + math.radians(float(rot[1])),
                              float(obj.rotation_euler[2]) + math.radians(float(rot[2])))
        obj.scale = (obj.scale.x * float(scl[0]), obj.scale.y * float(scl[1]), obj.scale.z * float(scl[2]))
        custom_mesh = True
    else:
        warnings.append(f"未知部件形状 {shape}，已跳过")
        continue

    if not custom_mesh:
        obj.rotation_euler = tuple(math.radians(float(a)) for a in (rot[0], rot[1], rot[2]))
    activate_only(obj)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    obj.name = str(p.get("name") or f"{shape}_{idx}")
    obj.data.materials.clear()
    obj.data.materials.append(mat)

    # 通用修改器：mirror / array / solidify（先于 bevel 应用，使倒角作用在镜像与阵列后的棱上）
    mlist = p.get("modifiers") or []
    if isinstance(mlist, list):
        for mspec in mlist:
            try:
                if not isinstance(mspec, dict):
                    continue
                mt = str(mspec.get("type") or "").lower()
                if mt == "mirror":
                    mm = obj.modifiers.new(name="MirrorMod", type='MIRROR')
                    ax = str(mspec.get("axis") or mspec.get("axis_char") or "x").lower()
                    mm.use_axis = (ax == "x", ax == "y", ax == "z")
                    mm.use_clip = True
                    # 镜像参考以模型中心为轴，避免绕世界原点偏离
                    mm.use_mirror_merge = True
                elif mt == "array":
                    ma = obj.modifiers.new(name="ArrayMod", type='ARRAY')
                    cnt = int(mspec.get("count") or 3)
                    off = mspec.get("offset") or [2.0, 0, 0]
                    ma.count = max(1, min(cnt, 64))
                    ma.use_relative_offset = False
                    ma.use_constant_offset = True
                    ma.constant_offset_displace = (float(off[0]), float(off[1]), float(off[2]))
                elif mt == "solidify":
                    ms = obj.modifiers.new(name="SolidifyMod", type='SOLIDIFY')
                    ms.thickness = float(mspec.get("thickness") or 0.06)
                    ms.use_even_offset = True
            except Exception as e:
                warnings.append(f"修改器 {mspec} 应用失败已跳过：{e}")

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

# 导出额外请求格式（STL / OBJ，用于 3D 打印或外部建模软件）
extra_exports = {}
bpy.ops.object.select_all(action='DESELECT')
for o_exp in model_objs:
    try:
        o_exp.select_set(True)
    except Exception:
        pass
for fmt_e in [str(x).lower() for x in (spec.get("export_formats") or [])]:
    try:
        if fmt_e == "stl":
            pe = out_dir / f"{spec.get('slug') or 'model'}.stl"
            bpy.ops.wm.stl_export(filepath=str(pe), export_selected_objects=True)
            extra_exports["stl"] = str(pe)
        elif fmt_e == "obj":
            pe = out_dir / f"{spec.get('slug') or 'model'}.obj"
            bpy.ops.wm.obj_export(filepath=str(pe), export_selected_objects=True)
            extra_exports["obj"] = str(pe)
    except Exception as e:
        warnings.append(f"{fmt_e.upper()} 导出失败：{e}")

# bmesh 几何质检（非流形边、零面积面、面数与包围盒）
qa_info = {"non_manifold_edges": 0, "zero_area_faces": 0, "faces": 0, "verts": 0, "warnings": []}
try:
    import bmesh as _b
    for o_q in model_objs:
        bm_q = _b.new()
        try:
            bm_q.from_mesh(o_q.data)
            qa_info["verts"] += len(bm_q.verts)
            qa_info["faces"] += len(bm_q.faces)
            qa_info["non_manifold_edges"] += sum(1 for ed in bm_q.edges if not ed.is_manifold)
            qa_info["zero_area_faces"] += sum(1 for fc in bm_q.faces if fc.calc_area() < 1e-10)
        finally:
            bm_q.free()
    dims = [float(size.x), float(size.y), float(size.z)]
    mx_d = max(dims) if max(dims) > 0 else 1.0
    if min(dims) < mx_d * 0.002:
        qa_info["warnings"].append("模型整体极薄接近平面，如非薄片造型请检查厚度")
    if qa_info["zero_area_faces"] > 0:
        qa_info["warnings"].append(f"存在 {qa_info['zero_area_faces']} 个零面积退化面")
    if qa_info["faces"] > 600000:
        qa_info["warnings"].append(f"面数偏多（{qa_info['faces']}），导入外部引擎前建议减面")
except Exception as e:
    qa_info["warnings"].append(f"几何质检跳过：{e}")

report = {
    "blend": str(blend_path),
    "glb": str(glb_path) if glb_path.exists() else "",
    "extra_exports": extra_exports,
    "qa": qa_info,
    "renders": renders,
    "parts": len(model_objs),
    "bbox_size": [round(float(size.x), 3), round(float(size.y), 3), round(float(size.z), 3)],
    "center": [round(float(center.x), 3), round(float(center.y), 3), round(float(center.z), 3)],
    "warnings": warnings,
}
print("__YOAI_CANVAS_JSON__" + json.dumps(report, ensure_ascii=False))
'''


def run_blender_scene(spec: dict[str, Any], timeout: float = 240.0, cancel_event: Any = None,
                      on_proc: Any = None) -> dict[str, Any]:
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

        cmd = [blender, "-b", "--factory-startup", "--python-exit-code", "1", "--python", str(script_file), "--",
               str(spec_path), str(work / "out")]
        rc, stdout_s, stderr_s = _run_cmd_cancellable(cmd, timeout, cancel_event, on_proc)
        out_text = stdout_s + "\n" + stderr_s
        marker = "__YOAI_CANVAS_JSON__"
        report: dict[str, Any] | None = None
        for line in out_text.splitlines():
            if marker in line:
                payload = line.split(marker, 1)[1].strip()
                try:
                    report = json.loads(payload)
                except json.JSONDecodeError:
                    pass
        check_cancel(cancel_event)
        if rc != 0 or report is None:
            raise RuntimeError(f"Blender 建模失败（退出码 {rc}）：{out_text[-600:]}")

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
        copied["extra_exports"] = {}
        for k_e, sp_e in (report.get("extra_exports") or {}).items():
            src_p = Path(sp_e)
            if src_p.is_file():
                dst_e = dest_dir / f"{src_p.stem}_{uid}{src_p.suffix}"
                shutil.copy2(src_p, dst_e)
                copied["extra_exports"][k_e] = str(dst_e)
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
