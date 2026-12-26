"""本地文件渲染预览与视觉回看工具（preview_file）。

定位：模型写完 HTML / SVG / Three.js 网页、Blender 渲染图后，用它「真的看到」画面效果并自我挑错；
也支持 open_for_user=True 直接在用户默认浏览器/查看器里打开预览给用户看。
子进程一律 CREATE_NO_WINDOW 后台运行，绝不弹黑窗。
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import time
from dataclasses import replace as _dc_replace
from pathlib import Path
from typing import Any

from yai_core import build_spec

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
_RENDER_EXTS = {".html", ".htm", ".svg"}
_MAX_BYTES = 40 * 1024 * 1024

_ROOT: Path | None = None


def preview_tool_specs(root: str | Path) -> list[Any]:
    global _ROOT
    _ROOT = Path(root).resolve()
    spec = build_spec(preview_file)
    schema = dict(spec.input_schema)
    props = {k: dict(v) for k, v in (schema.get("properties") or {}).items()}
    hints = {
        "path": "本地文件路径：.html/.htm/.svg（自动无头浏览器截图渲染）、.png/.jpg/.webp 图片路径，或 Blender 渲染产物路径",
        "question": "想让视觉模型重点检查什么，例如『这只猫哪里不像猫、有没有悬空或穿模』；留空则做整体视觉描述与明显缺陷检查",
        "open_for_user": "是否同时在用户默认浏览器/查看器里打开这个文件给用户看（用户说『打开给我看/预览一下』时传 True）",
        "wait_ms": "网页渲染等待预算毫秒（默认 2500；Three.js/WebGL 动画页建议 4000-6000）",
    }
    for k, txt in hints.items():
        if k in props:
            props[k]["description"] = txt
    schema["properties"] = props
    return [_dc_replace(
        spec,
        description=(
            "查看本地文件的实际渲染画面并做视觉自检（HTML/SVG 自动无头浏览器截图，PNG/JPG 直接看图）。"
            "写完 HTML/SVG/Three.js 或 Blender 渲染图后，用它看图检查比例、悬空、穿模、布局遮挡再交付；"
            "传 open_for_user=True 可直接在用户浏览器里打开预览。"
        ),
        input_schema=schema,
    )]


def _resolve_target(path: str) -> Path | None:
    raw = str(path or "").strip().strip('"')
    if not raw:
        return None
    # 兼容 file:/// URI 传入
    if raw.lower().startswith("file://"):
        import urllib.parse
        u = raw[7:]
        if os.name == "nt" and u.startswith("/") and len(u) >= 3 and u[2] == ":":
            u = u[1:]
        raw = urllib.parse.unquote(u)
    p = Path(raw).expanduser()
    if not p.is_absolute() and _ROOT is not None:
        p = _ROOT / p
    try:
        p = p.resolve()
    except OSError:
        return None
    return p


def _render_html_svg(target: Path, wait_ms: int) -> tuple[Path | None, str]:
    from yoai.tools_browser import _find_browser_exe

    exe = _find_browser_exe()
    if not exe:
        return None, "未找到本机 Edge/Chrome 浏览器可执行文件，无法无头截图"
    out_dir = (_ROOT or Path.cwd()) / "preview_shots"
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        out_dir = Path(tempfile.gettempdir()) / "yoai_preview_shots"
        out_dir.mkdir(parents=True, exist_ok=True)
    out_png = out_dir / f"{target.stem}_shot_{int(time.time() * 1000)}.png"
    tmp_profile = tempfile.mkdtemp(prefix="yoai_headless_")
    cmd = [
        str(exe), "--headless=new", "--no-first-run", "--no-default-browser-check",
        "--hide-scrollbars", "--disable-gpu", "--window-size=1280,960",
        # 注意：不要加 --virtual-time-budget！Three.js 的无限 rAF 会让 Chromium 快进连渲数百帧软渲染导致超时卡死。
        # module 脚本本身阻塞 load 事件直到静态依赖拉完并执行完（模板已保证首帧立即 render）。
        f"--user-data-dir={tmp_profile}", f"--screenshot={out_png}",
        target.as_uri() + f"?v={int(target.stat().st_mtime_ns)}",
    ]
    proc = None
    budget_s = max(18.0, min(45.0, wait_ms / 1000.0 + 14.0))
    deadline = time.monotonic() + budget_s
    try:
        # Popen 启动后轮询等文件落盘：Windows 下浏览器启动器父进程会立即以 exit=0 返回，真实渲染在子进程完成
        # stdout/stderr 都必须 DEVNULL：若用 PIPE 不消费，Edge 刷满 WebGL 软件渲染警告日志后管道满会卡死渲染子进程。
        proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
        )
        while time.monotonic() < deadline:
            if out_png.is_file() and out_png.stat().st_size > 0:
                time.sleep(0.5)  # 等文件句柄写完关闭
                if out_png.stat().st_size > 0:
                    return out_png, ""
            time.sleep(0.25)
        return None, f"无头浏览器截图超时（{int(budget_s)}s 内未生成 PNG），页面可能有阻塞脚本或渲染失败"
    except Exception as exc:  # noqa: BLE001
        return None, f"无头截图异常：{type(exc).__name__}: {exc}"
    finally:
        if proc is not None and proc.poll() is None:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=_CREATE_NO_WINDOW, timeout=8,
                    )
                else:
                    proc.kill()
            except Exception:  # noqa: BLE001
                pass
        import shutil
        shutil.rmtree(tmp_profile, ignore_errors=True)


def _vision_analyze(image_path: Path, question: str, target_desc: str) -> tuple[bool, str]:
    from yoai.computer_agent import _image_data_uri, _vision_model_call, _vision_settings
    if _vision_settings() is None:
        return False, "未配置可用视觉模型网关（可配置 YOAI_VISION_BASE_URL/YOAI_VISION_MODEL 或 YOAI_VISION_API_KEY）"
    uri = _image_data_uri(str(image_path), max_side=1400)
    if not uri:
        return False, "图片读取/压缩失败（无法转为视觉模型输入）"
    prompt = (
        f"你是视觉验收助手。这是本地文件「{target_desc}」的实际渲染画面。\n"
        + (f"用户/建模者重点想确认：{question}\n" if question.strip() else "")
        + "请用中文简洁回答（约 150-280 字）：1) 画面里实际是什么、整体观感如何；"
        "2) 如果有明显缺陷（比例怪异、结构崩坏、缺部件、物体悬空或穿模、颜色材质脏乱、网页文字溢出/遮挡/空白、Three.js 黑屏未渲染等），"
        "具体指出位置与现象；3) 给 2-3 条最优先的修改建议。只描述你真正看到的，不要猜测看不到的内部结构。"
    )
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": uri}},
        ],
    }]
    try:
        import time as _t
        try:
            text = _vision_model_call(
                messages, deadline_monotonic=_t.monotonic() + 28.0,
                max_tokens=1200, disable_thinking=True,
            )
        except TypeError:
            # 兼容只接受 messages 的测试替身
            text = _vision_model_call(messages)
        return True, str(text or "").strip()
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def _open_for_user(target: Path) -> tuple[bool, str]:
    try:
        if os.name == "nt":
            os.startfile(str(target))  # type: ignore[attr-defined]
        elif sys_platform_darwin():
            subprocess.Popen(["open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.Popen(["xdg-open", str(target)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def sys_platform_darwin() -> bool:
    import sys
    return sys.platform == "darwin"


def preview_file(path: str, question: str = "", open_for_user: bool = False, wait_ms: int = 2500) -> str:
    """查看本地图片/HTML/SVG 的实际渲染画面并做视觉检查；open_for_user=True 时同时打开给用户看。

    path：本地 HTML、HTM、SVG 或 PNG/JPG/JPEG/WEBP 图片路径（绝对路径或相对生效根路径）。
    question：想让视觉检查重点关注的问题（如造型比例、结构缺陷、网页排版）。
    open_for_user：同时在用户默认浏览器/图片查看器中打开该文件（默认 False）。
    wait_ms：HTML/SVG 截图前的页面渲染预算毫秒数（默认 2500，Three.js 建议 4000-6000）。"""
    import json

    try:
        wait_ms = float(wait_ms or 2500)
    except (TypeError, ValueError):
        wait_ms = 2500.0
    target = _resolve_target(path)
    if target is None or not target.is_file():
        return json.dumps({"ok": False, "error": f"文件不存在：{path}"}, ensure_ascii=False)
    try:
        if target.stat().st_size > _MAX_BYTES:
            return json.dumps({"ok": False, "error": "文件超过 40MB 预览上限"}, ensure_ascii=False)
    except OSError:
        pass
    ext = target.suffix.lower()
    result: dict[str, Any] = {"ok": False, "path": str(target), "ext": ext}

    if bool(open_for_user):
        opened, open_err = _open_for_user(target)
        result["opened_for_user"] = opened
        if not opened:
            result["open_error"] = open_err

    if ext in _IMAGE_EXTS:
        shot_path = target
        result["kind"] = "image"
    elif ext in _RENDER_EXTS:
        shot_path, shot_err = _render_html_svg(target, wait_ms)
        result["kind"] = "svg" if ext == ".svg" else "html"
        if shot_path is None:
            result["error"] = shot_err
            return json.dumps(result, ensure_ascii=False)
        result["screenshot"] = str(shot_path)
    else:
        if result.get("opened_for_user"):
            result["ok"] = True
            result["note"] = "已在用户默认程序中打开该文件；该格式不支持直接视觉截图（支持 html/svg/png/jpg/webp）。"
        else:
            result["error"] = f"暂不支持直接预览 {ext} 文件（支持 html/htm/svg/png/jpg/jpeg/webp）。纯文本请用 file_read。"
        return json.dumps(result, ensure_ascii=False)

    vision_ok, analysis = _vision_analyze(shot_path, str(question or ""), target.name)
    result["ok"] = vision_ok
    result["vision_ok"] = vision_ok
    if vision_ok:
        result["analysis"] = analysis
        result["hint"] = "以上是视觉模型对该文件实际画面的观察。若指出缺陷，请先修改源码/场景再预览复查；若满意，可把本地路径告知用户或让用户在界面点「预览」。"
    else:
        result["error"] = f"截图已生成但视觉模型分析失败：{analysis}（可让用户在界面预览，或用 browser_ctl 截图）"
    return json.dumps(result, ensure_ascii=False)
