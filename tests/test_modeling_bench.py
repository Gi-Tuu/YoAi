"""建模基准判分测试（P5，2026-12-16）：纯逻辑判分，不调用真实模型/Blender。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import modeling_bench as mb  # noqa: E402


def _good_info():
    return {
        "ok": True, "path": "mug.blend",
        "camera": "YoAiCam",
        "materials": [
            {"name": "Ceramic", "use_nodes": True, "nodes": ["BSDF_PRINCIPLED", "OUTPUT_MATERIAL"]},
            {"name": "Glaze", "use_nodes": True, "nodes": ["BSDF_PRINCIPLED"]},
        ],
        "objects": [
            {"name": "Mug_Body", "type": "MESH", "location": [0, 0, 0.05], "dimensions": [0.08, 0.08, 0.1],
             "polygons": 900, "materials": ["Ceramic"]},
            {"name": "Mug_Handle", "type": "MESH", "location": [0.05, 0, 0.05], "dimensions": [0.05, 0.02, 0.07],
             "polygons": 500, "materials": ["Glaze"]},
            {"name": "YoAiCam", "type": "CAMERA", "location": [0.3, -0.4, 0.25], "dimensions": [0, 0, 0], "lens": 65},
            {"name": "Key", "type": "LIGHT", "location": [0.3, -0.3, 0.5], "dimensions": [0, 0, 0], "light_type": "AREA"},
            {"name": "Fill", "type": "LIGHT", "location": [-0.4, -0.2, 0.3], "dimensions": [0, 0, 0], "light_type": "AREA"},
        ],
    }


def _good_png(path: Path):
    from PIL import Image
    Image.effect_noise((480, 480), 60).convert("L").save(path)   # 噪声图：非纯色且压缩后 >4KB


def test_grade_scene_passes_complete_mug(tmp_path):
    _good_png(tmp_path / "mug_preview.png")
    checks = mb.grade_scene("mug", _good_info(), tmp_path)
    assert all(c["ok"] for c in checks), [c for c in checks if not c["ok"]]
    assert {c["name"] for c in checks} == {"blend_exists", "meshes", "polygons", "materials",
                                           "camera", "lights", "scale", "parts", "render"}


def test_grade_scene_flags_missing_scene_and_blank_render(tmp_path):
    checks = mb.grade_scene("mug", {"ok": False, "error": "找不到 mug.blend"}, tmp_path)
    assert len(checks) == 1 and checks[0]["ok"] is False

    from PIL import Image
    Image.new("L", (480, 480), 128).save(tmp_path / "mug_preview.png")   # 纯色空白图
    checks = mb.grade_scene("mug", _good_info(), tmp_path)
    render = next(c for c in checks if c["name"] == "render")
    assert render["ok"] is False and "标准差" in render["detail"]


def test_grade_scene_checks_lights_and_scale(tmp_path):
    _good_png(tmp_path / "mug_preview.png")
    info = _good_info()
    info["objects"] = [o for o in info["objects"] if o["type"] != "LIGHT"]
    for o in info["objects"]:
        if o["type"] == "MESH":
            o["dimensions"] = [0.001, 0.001, 0.001]
            o["location"] = [0, 0, 0.0005]
    checks = {c["name"]: c for c in mb.grade_scene("mug", info, tmp_path)}
    assert checks["lights"]["ok"] is False
    assert checks["scale"]["ok"] is False
    assert checks["camera"]["ok"] is True


def test_agent_max_iters_is_configurable(tmp_path, monkeypatch):
    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel

    monkeypatch.delenv("YOAI_MAX_ITERS", raising=False)
    default_agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "d0", temporal_memory=False)
    assert default_agent.core.max_iters == 6
    explicit = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "d1", temporal_memory=False, max_iters=14)
    assert explicit.core.max_iters == 14
    monkeypatch.setenv("YOAI_MAX_ITERS", "9")
    env_agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "d2", temporal_memory=False)
    assert env_agent.core.max_iters == 9
    clamped = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "d3", temporal_memory=False, max_iters=999)
    assert clamped.core.max_iters == 50


def test_earbuds_task_spec_and_fallback_png(tmp_path):
    assert "earbuds_case" in mb.TASKS and "mug" in mb.TASKS
    info = _good_info()
    info["objects"][0]["name"] = "Case_Shell"
    info["objects"][1]["name"] = "Case_Lid"
    nested = tmp_path / "blender" / "renders"
    nested.mkdir(parents=True)
    _good_png(nested / "whatever.png")   # 没按指定文件名，但目录里有有效 png 兜底
    checks = {c["name"]: c for c in mb.grade_scene("earbuds_case", info, tmp_path)}
    assert checks["render"]["ok"] is True and checks["parts"]["ok"] is True