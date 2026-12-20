"""Blender 建模能力基准（P5，2026-12-16）：用真模型跑「一句话→建模→渲染」并客观判分。

跑法：
    python tools/modeling_bench.py --data-dir output --model-id openai
    python tools/modeling_bench.py --only mug --keep      # 保留工作区排查

每个任务在临时工作区里让 YoAiAgent（builtin_tools + blender 工具，allow_all）自主完成，
判分只看可验证的产物：.blend 场景摘要（对象/面数/材质/相机/灯光/尺寸）+ 渲染 PNG 是否有效非纯色，
不看模型自己怎么说。"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


def _find_core_src() -> str:
    env = os.environ.get("YAI_CORE_SRC", "").strip()
    candidates: list[Path] = []
    if env:
        # YAI_CORE_SRC 约定是 Core 仓库根目录（其下 src/yai_core），也兼容直接指向 src
        candidates += [Path(env) / "src", Path(env)]
    candidates += [ROOT.parent / "YAI Agent Core" / "src",
                   ROOT.parent.parent / "Competition" / "YAI Agent Core" / "src"]
    for anc in ROOT.parents:
        candidates += [anc / "YAI Agent Core" / "src"]
        try:
            for child in anc.iterdir():
                if child.is_dir() and "yai" in child.name.lower() and "core" in child.name.lower():
                    candidates.append(child / "src")
        except OSError:
            pass
    for cand in candidates:
        if (cand / "yai_core").is_dir():
            return str(cand)
    raise RuntimeError("找不到 YAI Agent Core 源码，请设置 YAI_CORE_SRC")


sys.path.insert(0, _find_core_src())

TASKS: dict[str, dict[str, Any]] = {
    "mug": {
        "prompt": (
            "用 Blender 工具建一个写实的陶瓷马克杯：杯身挖空（能看出杯口壁厚）、带把手，"
            "陶瓷釉面材质，配三点布光和相机取景。请把工程保存为工作区根目录下的 mug.blend，"
            "并渲染一张至少 480px 的预览图到工作区根目录 mug_preview.png。"
            "完成后简要说明对象清单、材质与渲染设置。"
        ),
        "blend": "mug.blend",
        "render": "mug_preview.png",
        "min_meshes": 2,
        "min_polygons": 300,
        "min_materials": 2,
        "min_lights": 2,
        "size_range": (0.05, 0.35),   # 米：整体最大边尺寸合理区间
        "want_parts": ("body", "handle", "杯", "把", "mug"),
    },
    "earbuds_case": {
        "prompt": (
            "用 Blender 工具建一个极简无品牌耳机充电盒：圆角壳体 + 上盖分缝、倒角细腻，"
            "磨砂塑料材质，配三点布光和相机取景。请把工程保存为工作区根目录下的 earbuds_case.blend，"
            "并渲染一张至少 480px 的预览图到工作区根目录 earbuds_preview.png。"
            "完成后简要说明对象清单、材质与渲染设置。"
        ),
        "blend": "earbuds_case.blend",
        "render": "earbuds_preview.png",
        "min_meshes": 2,
        "min_polygons": 200,
        "min_materials": 2,
        "min_lights": 2,
        "size_range": (0.03, 0.25),
        "want_parts": ("case", "lid", "盒", "盖"),
    },
}


# ---------------------------------------------------------------------------
# 判分（纯逻辑，可离线测）
# ---------------------------------------------------------------------------

def _check(checks: list[dict[str, Any]], name: str, ok: bool, detail: str) -> None:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})


def grade_scene(task: str, info: dict[str, Any] | None, work_dir: Path) -> list[dict[str, Any]]:
    """按任务规格检查 .blend 摘要与渲染图。info=None 表示场景读取失败/文件不存在。"""
    spec = TASKS[task]
    checks: list[dict[str, Any]] = []
    if not isinstance(info, dict) or not info.get("ok"):
        err = (info or {}).get("error", "读取失败") if isinstance(info, dict) else "读取失败"
        _check(checks, "blend_exists", False, f"场景不可读：{str(err)[:120]}")
        return checks
    _check(checks, "blend_exists", True, str(info.get("path", "")))
    objs = info.get("objects") or []
    meshes = [o for o in objs if o.get("type") == "MESH"]
    polygons = sum(int(o.get("polygons", 0) or 0) for o in meshes)
    _check(checks, "meshes", len(meshes) >= spec["min_meshes"],
           f"{len(meshes)} 个网格（要求≥{spec['min_meshes']}）")
    _check(checks, "polygons", polygons >= spec["min_polygons"],
           f"{polygons} 面（要求≥{spec['min_polygons']}）")

    mats = info.get("materials") or []
    node_mats = [m for m in mats if m.get("use_nodes")]
    _check(checks, "materials", len(mats) >= spec["min_materials"] and len(node_mats) >= 1,
           f"{len(mats)} 个材质 / {len(node_mats)} 个节点材质（要求≥{spec['min_materials']}）")

    cams = [o for o in objs if o.get("type") == "CAMERA"]
    _check(checks, "camera", bool(info.get("camera")) and bool(cams),
           f"active camera={info.get('camera')!r}, 相机对象={len(cams)}")

    lights = [o for o in objs if o.get("type") == "LIGHT"]
    _check(checks, "lights", len(lights) >= spec["min_lights"],
           f"{len(lights)} 盏灯（要求≥{spec['min_lights']}）")

    # 整体尺寸合理性：网格对象联合包围盒的最大边（按 dimensions 与位置近似）
    lo, hi = spec["size_range"]
    extent = 0.0
    for o in meshes:
        dims = o.get("dimensions") or [0, 0, 0]
        loc = o.get("location") or [0, 0, 0]
        try:
            extent = max(extent, max(abs(float(loc[i])) + abs(float(dims[i])) / 2 for i in range(3)) * 2)
        except Exception:  # noqa: BLE001
            continue
    _check(checks, "scale", lo <= extent <= hi,
           f"整体最大边约 {extent:.3f}m（要求 {lo}–{hi}m）")

    # 至少命名/形状里能看出任务要求的关键部件之一（对象名宽松匹配）
    names = " ".join(str(o.get("name", "")).lower() for o in meshes)
    hit = [w for w in spec["want_parts"] if w.lower() in names]
    _check(checks, "parts", bool(hit), f"对象名命中部件词 {hit or '无'}")

    # 渲染图：存在、尺寸够、不是纯色空白
    render_path = work_dir / spec["render"]
    if not render_path.is_file():
        # 允许模型把图渲到 blender/renders 或子目录，找同名/任意 png 兜底
        candidates = sorted(work_dir.rglob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
        pngs = [p for p in candidates if "capture" not in p.name.lower()]
        render_path = pngs[0] if pngs else render_path
    if not render_path.is_file():
        _check(checks, "render", False, f"找不到渲染图 {spec['render']}")
    else:
        try:
            from PIL import Image, ImageStat
            with Image.open(render_path) as img:
                w, h = img.size
                std = float(ImageStat.Stat(img.convert("L")).stddev[0])
            ok = min(w, h) >= 320 and std > 6.0 and render_path.stat().st_size > 4000
            _check(checks, "render", ok,
                   f"{render_path.name} {w}x{h}, {render_path.stat().st_size}B, 灰度标准差={std:.1f}"
                   f"（要求≥320px、>6、>4KB）")
        except Exception as exc:  # noqa: BLE001
            _check(checks, "render", False, f"渲染图打不开：{type(exc).__name__}: {exc}")
    return checks


# ---------------------------------------------------------------------------
# 运行单个任务
# ---------------------------------------------------------------------------

async def _run_agent(agent, prompt: str, timeout_s: float) -> tuple[str, list[str]]:
    final_text, tools_seen = "", []

    async def _collect() -> None:
        nonlocal final_text
        async for ev in agent.astream(prompt):
            data = getattr(ev, "data", None) or {}
            if isinstance(data, dict):
                if data.get("final_text"):
                    final_text = str(data["final_text"])
                tool = data.get("tool") or data.get("name")
                if tool and str(tool).startswith("blender_"):
                    tools_seen.append(str(tool))

    await asyncio.wait_for(_collect(), timeout=timeout_s)
    return final_text, tools_seen


def run_one(name: str, data_dir: Path, model_id: str, keep: bool, timeout_s: float) -> dict[str, Any]:
    from yai_core.policy import AllowlistPolicy
    from yoai import blender_tools as bt
    from yoai.agent import YoAiAgent
    from yoai.bootstrap import build_main_model

    spec = TASKS[name]
    base = Path(tempfile.mkdtemp(prefix=f"yoai-modeling-{name}-"))
    try:
        work = base / "work"
        work.mkdir(parents=True, exist_ok=True)
        model, _archive = build_main_model(base / "data", model_id=model_id)
        agent = YoAiAgent(
            model=model, data_dir=base / "data", temporal_memory=False,
            builtin_tools=True, workspace_root=work,
            policy=AllowlistPolicy(mode="allow_all"), max_iters=14)
        t0 = time.time()
        error = ""
        try:
            final_text, tools_seen = asyncio.run(_run_agent(agent, spec["prompt"], timeout_s))
        except Exception as exc:  # noqa: BLE001
            final_text, tools_seen, error = "", [], f"{type(exc).__name__}: {exc}"
        secs = round(time.time() - t0, 1)

        blend_path = work / spec["blend"]
        info: dict[str, Any] | None = None
        if blend_path.is_file():
            bt.set_output_dir(work / "blender")
            bt._ROOT = work.resolve()
            try:
                info = json.loads(bt.blender_inspect(spec["blend"]))
            except Exception as exc:  # noqa: BLE001
                info = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        else:
            info = {"ok": False, "error": f"找不到 {spec['blend']}"}
        checks = grade_scene(name, info, work)
        passed = sum(1 for c in checks if c["ok"])
        ok = passed == len(checks)
        used = sorted(set(tools_seen))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}  ({secs:.0f}s, {passed}/{len(checks)} 项, tools={used})")
        for c in checks:
            print(f"    {'✓' if c['ok'] else '✗'} {c['name']}: {c['detail']}")
        if error:
            print(f"    error: {error[:200]}")
        print(f"    final: {final_text[:160].replace(chr(10), ' ')}")
        return {"task": name, "ok": ok, "passed": passed, "total": len(checks),
                "secs": secs, "tools": used, "checks": checks,
                "final_text": final_text[:500], "error": error,
                "dir": str(base) if keep else ""}
    finally:
        if not keep:
            shutil.rmtree(base, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Blender 建模能力基准（一句话→建模→渲染，客观判分）")
    ap.add_argument("--data-dir", default=str(ROOT / "output"), help="模型配置所在 data_dir（默认 output）")
    ap.add_argument("--model-id", default="openai", help="openai=讯飞线（默认），anthropic=DeepSeek 线")
    ap.add_argument("--only", default="", help="只跑某个任务：mug / earbuds_case")
    ap.add_argument("--keep", action="store_true", help="保留临时工作区便于排查")
    ap.add_argument("--timeout", type=float, default=420.0, help="单任务超时秒数")
    args = ap.parse_args()

    cfg_dir = Path(args.data_dir)
    if (cfg_dir / "model_config.json").exists():
        from yoai.model_config import ModelConfig
        ModelConfig(cfg_dir).apply_to_env()

    names = [args.only] if args.only else list(TASKS)
    if any(n not in TASKS for n in names):
        print(f"未知任务：{names}（可选 {list(TASKS)}）", file=sys.stderr)
        return 2
    results = [run_one(n, cfg_dir, args.model_id, args.keep, args.timeout) for n in names]
    passed = sum(1 for r in results if r["ok"])
    print(f"\n== {passed}/{len(results)} passed (model_id={args.model_id}) ==")
    for r in results:
        if r["dir"]:
            print(f"  {r['task']}: {r['dir']}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())