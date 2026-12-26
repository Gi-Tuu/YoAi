"""结构化 3D 建模工具（model_compose_blender / model_compose_web3d）单测与真机冒烟。"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.blender_tools import BLENDER_TOOL_NAMES
from yoai.model_compose_blender import _parse_json_arg
from yoai.model_compose_web3d import compose_tool_specs, render_web3d_html
from yoai.modeling_prompt import modeling_guide_card
from yoai.scheduler.policy import is_never_allowed
from yoai.verification.self_check import DEFAULT_HIGH_RISK_TOOLS
from yoai.tool_router import score_task_tools


def test_parse_json_arg_tolerant():
    assert _parse_json_arg('[{"type":"ellipsoid"}]', None) == [{"type": "ellipsoid"}]
    assert _parse_json_arg([{"a": 1}], None) == [{"a": 1}]
    assert _parse_json_arg("", {"x": 1}) == {"x": 1}
    assert _parse_json_arg(None, [1]) == [1]


def test_compose_tool_specs_schema():
    specs = compose_tool_specs(ROOT)
    by_name = {s.name: s for s in specs}
    assert set(by_name) == {"model_compose_blender", "model_compose_web3d"}
    for name, s in by_name.items():
        assert s.input_schema["type"] == "object"
        assert "name" in s.input_schema["required"]
        assert "parts" not in s.input_schema["required"]
        assert "blueprint" in s.input_schema["properties"]
        assert "materials" in s.input_schema["properties"]
        assert "手册" not in s.description
        # 非闲聊工具描述应明确自动渲染/视觉检查闭环
        assert "视觉" in s.description


def test_modeling_guide_card_prefers_compose_not_manual():
    bl = modeling_guide_card("用 Blender 建一只柴犬 3D 模型")
    assert "model_compose_blender" in bl
    assert "playbook" not in bl
    js = modeling_guide_card("用 Three.js 做个跑车 3D 网页")
    assert "model_compose_web3d" in js
    assert "playbook" not in js
    assert modeling_guide_card("今天天气怎么样") == ""


def test_router_preloads_compose_first():
    specs = compose_tool_specs(ROOT)
    agent = SimpleNamespace(_all_tool_specs=specs, _external_tool_names=set())
    scores_b, _ = score_task_tools("用 Blender 建一只柴犬 3D 模型", agent)
    assert scores_b.get("model_compose_blender", 0) >= 4.5
    scores_j, _ = score_task_tools("用 Three.js 做一个 3D 网页跑车", agent)
    assert scores_j.get("model_compose_web3d", 0) >= 4.5


def test_compose_high_risk_and_not_auto_allowed():
    from yoai.bootstrap import _SMART_ALLOWED
    for name in ("model_compose_blender", "model_compose_web3d"):
        assert name in DEFAULT_HIGH_RISK_TOOLS
        assert is_never_allowed(name) is True
        assert name not in _SMART_ALLOWED  # 执行子进程建模，智能档也必须弹窗用户确认


def test_render_web3d_html_self_contained_offline(tmp_path):
    res = render_web3d_html(tmp_path, {
        "name": "test_car",
        "studio": "product",
        "parts": [
            {"type": "loft", "name": "B", "rings": [[0, 1, 0.5, 0.4, 0.2], [0, -1, 0.5, 0.5, 0.2]]},
            {"type": "wheel", "location": [-0.4, -0.6, 0.25], "radius": 0.25, "mirror": "x"},
        ],
    })
    assert res["ok"] is True
    html = Path(res["html"]).read_text(encoding="utf-8")
    assert "cdn.jsdelivr.net" not in html and "unpkg.com" not in html
    assert "<script type=\"importmap\">" in html and "data:text/javascript;base64," in html
    assert "await import(\"three\")" not in html  # 必须静态 import 阻塞 load，防无头截图抢跑
    assert "切换单视图交互" in html
    assert ">front</div>" in html and ">side</div>" in html and ">top</div>" in html
    # 内嵌 Three.js 核心源码已注入（压缩包解压后长度 > 600k 字符，json 内包含 three 键）
    assert '"three": "' in html and len(html) > 600_000
    assert res["out_dir"].startswith(str(tmp_path.resolve()))


def test_render_web3d_html_rejects_outside_root(tmp_path):
    res = render_web3d_html(tmp_path, {
        "name": "evil", "output_dir": "..\\..\\outside",
        "parts": [{"type": "ellipsoid"}],
    })
    assert res["ok"] is False
    assert "越界" in res["error"] or "生效根目录内" in res["error"]


def test_web3d_tool_vision_empty_not_marked_true(tmp_path, monkeypatch):
    from PIL import Image
    import yoai.model_compose_web3d as m
    import yoai.blender_tools as bt
    import yoai.tools_preview as tp

    fake_png = tmp_path / "shot.png"
    Image.new("RGB", (8, 8), (30, 30, 30)).save(fake_png)
    monkeypatch.setattr(bt, "_ROOT", tmp_path)
    monkeypatch.setattr(tp, "_ROOT", tmp_path)
    monkeypatch.setattr(tp, "_render_html_svg", lambda target, wait: (fake_png, ""))
    import yoai.model_blueprints as mbp
    monkeypatch.setattr(mbp, "fast_vision_feedback", lambda p, q, d, budget_s=22.0: (False, "视觉模型返回空内容"))

    raw = m.model_compose_web3d(
        name="t1", parts=[{"type": "ellipsoid"}], output_dir="out", auto_vision=True
    )
    data = json.loads(raw)
    assert data["ok"] is True
    assert Path(data["screenshot"]).is_file()
    assert data["vision_ok"] is False  # 空回复重试两次仍空，绝不能假标 true


def test_blender_tool_vision_empty_not_marked_true(tmp_path, monkeypatch):
    import yoai.model_compose_blender as mb
    import yoai.blender_tools as bt
    import yoai.tools_preview as tp

    fake_png = tmp_path / "r.png"
    fake_png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
    monkeypatch.setattr(bt, "_ROOT", tmp_path)
    monkeypatch.setattr(mb, "run_blender_compose", lambda root, params: {
        "ok": True, "blend": str(tmp_path / "a.blend"),
        "render_path": str(fake_png), "sheet": "",
    })
    import yoai.model_blueprints as mbp
    monkeypatch.setattr(mbp, "fast_vision_feedback", lambda p, q, d, budget_s=22.0: (False, "视觉模型返回空内容"))

    raw = mb.model_compose_blender(name="t2", parts=[{"type": "ellipsoid"}], auto_vision=True)
    data = json.loads(raw)
    assert data["ok"] is True
    assert data["vision_ok"] is False
    assert "error_vision" in data


def test_blender_compose_real_smoke(tmp_path):
    """有 Blender 时真跑一次 loft 圆柱体生成 .blend + 渲染图（验证平行传输标架下法线/几何不崩）。"""
    from yoai.blender_tools import find_blender
    if not find_blender():
        pytest.skip("本机未安装 Blender")
    from yoai.model_compose_blender import run_blender_compose
    res = run_blender_compose(tmp_path, {
        "name": "smoke_loft",
        "views": "",
        "resolution": 400,
        "parts": [
            {"type": "loft", "name": "Body", "rings": [[0, -0.8, 0.5, 0.2, 0.2], [0, 0, 0.5, 0.4, 0.35], [0, 0.8, 0.5, 0.25, 0.25]]},
        ],
    })
    assert res["ok"] is True, res
    assert Path(res["blend"]).is_file() and Path(res["blend"]).stat().st_size > 10_000
    assert Path(res["render_path"]).is_file() and Path(res["render_path"]).stat().st_size > 5_000


def test_blueprint_quadruped_geometry_invariants():
    from yoai.model_blueprints import build_blueprint, resolve_compose_inputs
    r = build_blueprint({"type": "quadruped", "animal": "柴犬"})
    assert r["ok"] is True
    parts = r["parts"]
    # 每个带 mirror 的左右部件（耳朵内外、四肢、眼）都必须确实写了 mirror='x'（防蓝图漏写导致单耳）
    names = [p["name"] for p in parts]
    for expected in ("EarOuter", "EarInner", "Eye", "LegF", "LegB", "Tail"):
        assert expected in names
    for p in parts:
        if p["name"] in ("EarOuter", "EarInner", "Eye", "LegF", "LegB"):
            assert p.get("mirror") == "x", f"{p['name']} missing mirror:x"
    # 尾巴在 +Y 后方（正脸朝 -Y，尾巴绝不能在负 Y 前脸侧）
    tail = next(p for p in parts if p["name"] == "Tail")
    assert all(pt[1] > 0.2 for pt in tail["points"])
    # 五官 z 高于吻部，鼻头 y 在吻部前方（更负）
    eye = next(p for p in parts if p["name"] == "Eye")
    nose = next(p for p in parts if p["name"] == "Nose")
    snout = next(p for p in parts if p["name"] == "Snout")
    assert eye["location"][2] > snout["location"][2] > 0
    assert nose["location"][1] < snout["location"][1]
    # 别名与色卡容错归一
    res = resolve_compose_inputs(
        [{"type": "loft", "material": "fur_main", "sections": [[0, 0, 0, 0.2], [0, 1, 0, 0.3]]}],
        {"m1": {"kind": "matte", "color": "red"}}, "auto", None,
    )
    assert res["ok"] is True
    assert len(res["parts"][0]["rings"][0]) == 5  # 4元环自动补成 5 元
    assert res["parts"][0]["mat"] == "fur_main"  # material 别名归一
    assert res["materials"]["m1"]["color"] == [0.78, 0.04, 0.05]


def test_blueprint_car_wheels_touch_ground():
    from yoai.model_blueprints import build_blueprint
    r = build_blueprint({"type": "car", "car_kind": "supercar", "body_color": "blue"})
    assert r["ok"] is True
    assert r["materials"]["body_paint"]["color"] == [0.08, 0.24, 0.78]
    wheels = [p for p in r["parts"] if p["type"] == "wheel"]
    assert len(wheels) == 2 and all(w.get("mirror") == "x" for w in wheels)
    for w in wheels:
        assert abs(w["location"][2] - w["radius"]) < 1e-6  # 轮心高度 = 半径，严格触地
        assert w["location"][0] < 0  # 只写左侧负 x，mirror 自动对称出右侧


def test_blueprint_type_inferred_when_missing():
    from yoai.model_blueprints import build_blueprint
    # 漏写 type 但含 car_kind 自动判为 car
    rc = build_blueprint({"car_kind": "supercar", "body_color": "red"})
    assert rc["ok"] is True and any(p["type"] == "wheel" for p in rc["parts"])
    # 漏写 type 但含 animal/tail_style 自动判为 quadruped
    ra = build_blueprint({"animal": "柴犬", "tail_style": "curl", "fur_color": "橘棕"})
    assert ra["ok"] is True and any(p["name"] == "Tail" for p in ra["parts"])
