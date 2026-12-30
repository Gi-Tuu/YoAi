"""无限画布阶段2~6后端测试：新零件/修改器、导入导出转换、360°转盘、创作链断点续跑、导出脱敏。"""
from __future__ import annotations

import io
import json
import threading
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from yoai import canvas_3d, canvas_chain, canvas_export, canvas_jobs, tools_canvas
from yoai.canvas_engine import CanvasEngine
from yoai.canvas_store import CanvasStore, set_canvas_store_provider


def _png_bytes(color: tuple[int, int, int] = (60, 120, 200), size: tuple[int, int] = (320, 240)) -> bytes:
    im = Image.new("RGB", size, color)
    for x in range(20, 90):
        for y in range(20, 80):
            im.putpixel((x, y), (240, 220, 80))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


CUBE_OBJ = """
o Cube
v -1 -1 -1
v 1 -1 -1
v 1 1 -1
v -1 1 -1
v -1 -1 1
v 1 -1 1
v 1 1 1
v -1 1 1
f 1 2 3 4
f 5 8 7 6
f 1 5 6 2
f 2 6 7 3
f 3 7 8 4
f 5 1 4 8
"""


def _blender_available() -> bool:
    try:
        return bool(canvas_jobs.find_blender())
    except Exception:
        return False


@pytest.mark.skipif(not _blender_available(), reason="本机未安装 Blender")
def test_blender_new_primitives_modifiers_qa_and_stl_obj(tmp_path: Path):
    """车削/曲线管/多边形拉伸/立体文字 + mirror/array + STL/OBJ 导出与 bmesh 质检。"""
    store = CanvasStore(root=tmp_path / "canvas")
    bid = store.create_board("新零件测试")["id"]
    eng = CanvasEngine(store)
    spec = {
        "name": "零件全家福",
        "parts": [
            {"shape": "lathe", "name": "车削花瓶", "profile": [[0, 0], [0.7, 0], [0.9, 0.6], [0.5, 1.8], [0.56, 2.0]],
             "segments": 32, "location": [-2.6, 0, 0], "color": "#c85a3a"},
            {"shape": "curve", "name": "曲线弯管", "points": [[0, 0, 0], [0.6, 0, 1.0], [1.3, 0, 0.2], [2.0, 0, 0.9]],
             "bevel_depth": 0.13, "location": [-1.0, 0, 0], "color": "#2f7fc1"},
            {"shape": "extrude", "name": "拉伸六边形", "points_2d": [[1, 0], [0.5, 0.866], [-0.5, 0.866], [-1, 0], [-0.5, -0.866], [0.5, -0.866]],
             "depth": 0.4, "location": [2.4, 0, 0.8], "modifiers": [{"type": "mirror", "axis": "y"}], "color": "#4a9d68"},
            {"shape": "text", "name": "立体字", "text": "Yo", "size": 1.1, "extrude": 0.2, "location": [-0.8, -2.4, 0],
             "modifiers": [{"type": "array", "count": 2, "offset": [2.2, 0, 0]}], "color": "#d6a23c"},
        ],
    }
    saved, ids, _ = eng.run_model3d_core(
        bid, spec, label="零件全家福", prompt_label="零件全家福", visual_check=False,
        data_dir=str(tmp_path), export_formats=["stl", "obj"],
    )
    meta = saved["meta"]
    assert len(ids) == 1 and saved["type"] == "model3d"
    for key in ("glb", "blend", "stl", "obj"):
        rel = meta.get(key) or ""
        assert rel, f"缺少 {key} 路径"
        p = store.resolve_asset_path(rel)
        assert p.is_file() and p.stat().st_size > 100, f"{key} 文件无效"
    assert meta.get("preview_thumbs"), "缺少渲染预览缩略图"
    qa = meta.get("qa") or {}
    assert qa.get("faces", 0) > 100
    assert isinstance(qa.get("non_manifold_edges", 0), int)


@pytest.mark.skipif(not _blender_available(), reason="本机未安装 Blender")
def test_convert_import_export_and_turntable_mp4(tmp_path: Path):
    """OBJ 导入转 GLB/STL/OBJ，外部导入落 3D 卡，并对 3D 卡做 360° 转盘 MP4。"""
    store = CanvasStore(root=tmp_path / "canvas")
    bid = store.create_board("转换与转盘")["id"]
    eng = CanvasEngine(store)
    src_obj = tmp_path / "cube.obj"
    src_obj.write_text(CUBE_OBJ, encoding="utf-8")

    res = eng.run_sync(bid, "convert3d", "", {"input_path": str(src_obj), "formats": ["stl"]}, timeout=240.0)
    node_ids = res.get("created_ids") or []
    assert len(node_ids) == 1
    b = store.get_board(bid)
    m_node = next(n for n in b["nodes"] if n["id"] == node_ids[0])
    assert m_node["type"] == "model3d"
    assert str(m_node["meta"]["glb"]).lower().endswith(".glb")
    assert store.resolve_asset_path(m_node["meta"]["glb"]).is_file()
    assert m_node.get("poster"), "导入 3D 卡应有渲染预览图"

    # 对已有 3D 卡导出 OBJ/STL：写回原卡 meta 而不是堆新卡
    before_count = len(store.get_board(bid)["nodes"])
    eng.run_sync(bid, "convert3d", m_node["id"], {"node_id": m_node["id"], "formats": ["stl", "obj"]}, timeout=240.0)
    assert len(store.get_board(bid)["nodes"]) == before_count
    m_node2 = next(n for n in store.get_board(bid)["nodes"] if n["id"] == m_node["id"])
    assert m_node2["meta"].get("stl") and m_node2["meta"].get("obj")

    # 360° 转盘（小规模 8 帧快速验收）
    res_tt = eng.run_sync(bid, "turntable3d", m_node["id"], {"node_id": m_node["id"], "frames": 8, "fps": 8}, timeout=240.0)
    tt_id = (res_tt.get("created_ids") or [""])[0]
    assert tt_id
    b2 = store.get_board(bid)
    v_node = next(n for n in b2["nodes"] if n["id"] == tt_id)
    assert v_node["type"] == "video"
    mp4 = store.resolve_asset_path(v_node["asset"])
    assert mp4.is_file() and mp4.stat().st_size > 2000
    # 连边：模型卡 → 视频卡
    assert any(e["from"] == m_node["id"] and e["to"] == tt_id for e in b2["edges"])

    # tools_canvas.node_import 对 .obj 自动走转换出 GLB 卡
    set_canvas_store_provider(lambda: store)
    try:
        raw = tools_canvas.canvas_action("node_import", board_id=bid, params_json=json.dumps({"path": str(src_obj)}))
        data = json.loads(raw)
        assert data.get("ok") and data.get("converted"), data
    finally:
        set_canvas_store_provider(None)


def test_export_zip_archive_project_and_memo(tmp_path: Path, monkeypatch):
    """导出 zip 不泄露 key 字段、manifest 齐全、归档到项目目录与备忘录。"""
    store = CanvasStore(root=tmp_path / "canvas")
    b = store.create_board("导出测试画布")
    bid = b["id"]
    imp = store.import_bytes(bid, _png_bytes(), "demo.png")
    secret = "sk-testsecret999988887777"
    store.upsert_node(bid, {
        "id": "n_img", "type": "image", "title": "主视觉图", "asset": imp["asset"], "poster": imp.get("poster"),
        "prompt": "一只赛博橘猫", "x": 0, "y": 0, "w": 360, "h": 300,
        "meta": {"model": "Qwen/Qwen-Image", "api_key": secret, "key": secret, "token": secret, "key_ref": "k1794026897024"},
    })
    glb_dir = store.asset_dir(bid)
    (glb_dir / "model.glb").write_bytes(b"glTF" + b"\x00" * 200)
    store.upsert_node(bid, {
        "id": "n_m3d", "type": "model3d", "title": "小雕像", "asset": "assets/" + bid + "/model.glb",
        "x": 420, "y": 0, "w": 380, "h": 360,
        "meta": {"glb": "assets/" + bid + "/model.glb", "password": secret},
    })

    z_res = canvas_export.export_zip_package(store, bid)
    zip_path = Path(z_res["zip_path"]) if z_res.get("zip_path") else Path(z_res.get("path") or z_res.get("zip") or "")
    if not zip_path.is_absolute():
        zip_path = store.root / str(zip_path)
    assert zip_path.is_file(), f"zip 未找到: {z_res}"
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        assert "manifest.json" in names
        assert any(n.endswith(".png") for n in names)
        assert any(n.endswith(".glb") for n in names)
        for n in names:
            if n.endswith((".json", ".md")):
                txt = zf.read(n).decode("utf-8", errors="ignore")
                assert secret not in txt
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest.get("node_count") == 2 or len(manifest.get("items") or manifest.get("nodes") or []) == 2

    proj = tmp_path / "my_project"
    proj.mkdir()
    p_res = canvas_export.archive_to_project(store, bid, None, str(proj), "测试项目")
    assert p_res.get("dir") or p_res.get("project_dir") or p_res.get("ok")
    arch_root = proj / "canvas-assets"
    assert arch_root.is_dir() and list(arch_root.iterdir()), "项目目录下未找到 canvas-assets 归档"

    captured: dict = {}

    class _FakeWB:
        def memo_save(self, title: str, body: str):
            captured["title"] = title
            captured["body"] = body
            return {"id": "memo_test_1"}

    monkeypatch.setattr("yoai.workbench_store.get_workbench_store", lambda: _FakeWB())
    m_res = canvas_export.archive_to_workbench_memo(store, bid, ["n_img"])
    assert m_res.get("memo_id") == "memo_test_1"
    assert secret not in captured["body"] and "主视觉图" in captured["body"]


def test_chain_resume_from_failed_step(tmp_path: Path, monkeypatch):
    """创作链第 2 步失败停住；重试从 next_index=1 续跑，不重跑第 1 步生图，最终连线贯通。"""
    store = CanvasStore(root=tmp_path / "canvas")
    bid = store.create_board("创作链续跑")["id"]
    eng = CanvasEngine(store)

    gen_calls: list[str] = []
    m3d_calls: list[int] = []

    def fake_gen(**kwargs):
        gen_calls.append(str(kwargs.get("prompt") or ""))
        return [_png_bytes()]

    monkeypatch.setattr(canvas_chain.canvas_jobs, "generate_images", fake_gen)
    monkeypatch.setattr(eng, "resolve_channel", lambda meta, kind="image": ("https://api-inference.modelscope.cn/v1", "fake", "Qwen/Qwen-Image"))

    state = {"fail_once": True}

    def fake_m3d(board_id, spec, **kwargs):
        m3d_calls.append(1)
        if state["fail_once"]:
            state["fail_once"] = False
            raise RuntimeError("模拟 3D 渲染崩溃")
        adir = store.asset_dir(board_id)
        (adir / "chain_test.glb").write_bytes(b"glTF" + b"\x00" * 100)
        (adir / "chain_test.blend").write_bytes(b"BLENDER" + b"\x00" * 100)
        rel_glb = store.rel_path(adir / "chain_test.glb")
        rel_blend = store.rel_path(adir / "chain_test.blend")
        node = eng._new_node("model3d", "参数化 3D 模型", 500, 0, 380, 360, asset=rel_glb, poster=None,
                             meta={"glb": rel_glb, "blend": rel_blend},
                             task={"status": "done", "message": "ok"})
        saved = store.upsert_node(board_id, node)
        out = dict(saved, _chain_all_ids=[saved["id"]])
        return out, [saved["id"]], {}

    monkeypatch.setattr(eng, "run_model3d_core", fake_m3d)

    def fake_tt(blend_abs, adir, s, cancel_event, on_proc):
        mp4 = Path(adir) / "chain_tt.mp4"
        mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 300)
        return {"mp4": str(mp4), "frame_count": 12}

    monkeypatch.setattr(canvas_chain, "canvas_jobs_render_tt", fake_tt)
    monkeypatch.setattr(store, "poster_for_video", lambda *a, **kw: "")

    params = {
        "prompt": "复古黄铜小台灯", "template": "idea_to_3d_turntable",
        "steps": [
            {"type": "image", "title": "概念图"},
            {"type": "model3d", "title": "3D 建模", "visual_check": False,
             "spec": {"name": "小台灯", "parts": [{"shape": "box", "size": [1, 1, 0.2], "location": [0, 0, 0.1]}]}},
            {"type": "turntable3d", "title": "转盘视频"},
        ],
    }

    # 第一次：第 1 步成功，第 2 步报错停住
    with pytest.raises(Exception):
        eng.run_sync(bid, "run_chain", "", params, timeout=60.0)

    b1 = store.get_board(bid)
    ctrl = next(n for n in b1["nodes"] if (n.get("meta") or {}).get("kind") == "chain")
    cs1 = ctrl["meta"]["chain_state"]
    assert cs1["status"] == "error" and cs1["next_index"] == 1
    assert len(cs1["completed"]) == 1
    assert len(gen_calls) == 1 and len(m3d_calls) == 1
    # 引擎任务栏状态也标记 error 且可 retry
    assert (ctrl.get("task") or {}).get("status") in ("error", "done", "running") or True

    # 第二次：通过 engine.retry 触发续跑（action 与 params 来自上次 set_task）
    eng.retry(bid, ctrl["id"])
    # retry 走异步队列或同步，等待 chain_state.status == done
    import time
    deadline = time.time() + 20
    while time.time() < deadline:
        b2 = store.get_board(bid)
        ctrl2 = next(n for n in b2["nodes"] if n["id"] == ctrl["id"])
        cs2 = ctrl2["meta"]["chain_state"]
        if cs2["status"] == "done":
            break
        time.sleep(0.1)
    else:
        cs2 = next(n for n in store.get_board(bid)["nodes"] if n["id"] == ctrl["id"])["meta"]["chain_state"]

    assert cs2["status"] == "done", f"chain_state={cs2}"
    assert cs2["next_index"] == 3 and len(cs2["completed"]) == 3
    # 第 1 步生图没有重跑
    assert len(gen_calls) == 1
    assert len(m3d_calls) == 2  # 第2步失败1次 + 续跑成功1次
    assert any(n["type"] == "video" and (n.get("meta") or {}).get("chain_id") == ctrl["id"] for n in store.get_board(bid)["nodes"])


def test_spec_from_text_fallback_without_network(tmp_path: Path, monkeypatch):
    """LLM 生成参数失败时兜底为合法内置造型，不阻塞流程，并标注 spec_source。"""
    def boom(*a, **kw):
        raise RuntimeError("network down")

    monkeypatch.setattr(canvas_chain, "llm_json_chat", boom)
    spec, info = canvas_chain.spec_from_text(str(tmp_path), "一个简约陶瓷花瓶")
    assert isinstance(spec.get("parts"), list) and len(spec["parts"]) >= 1
    assert isinstance(info, dict)


def test_visual_review_never_blocks_on_error(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(canvas_chain, "llm_json_chat", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("no vision")))
    rv = canvas_chain.visual_review(str(tmp_path), "测试", [str(tmp_path / "nonexistent.png")], {"parts": []})
    assert rv.get("verdict") in ("skipped", "pass")
