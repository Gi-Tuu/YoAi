"""原生无限画布测试：存储 / FFmpeg / 生图接口兼容 / Blender 无头建模 / 本体工具 / IPC。"""
from __future__ import annotations

import base64
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from PIL import Image

from yoai.canvas_store import CanvasStore, set_canvas_store_provider
from yoai.canvas_engine import CanvasEngine
from yoai import canvas_jobs, tools_canvas


def _make_png(path: Path, color: tuple[int, int, int], size: tuple[int, int] = (480, 320)) -> bytes:
    im = Image.new("RGB", size, color)
    # 加一些几何对比让标准差明显
    for x in range(40, 140):
        for y in range(40, 120):
            im.putpixel((x, y), (min(255, color[0] + 70), min(255, color[1] + 40), color[2]))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format="PNG")
    return path.read_bytes()


@pytest.fixture()
def env(tmp_path: Path, monkeypatch):
    store = CanvasStore(root=tmp_path / "canvas_store")
    set_canvas_store_provider(lambda: store)
    import yoai.canvas_engine as ce
    monkeypatch.setattr(ce, "_ENGINE_SINGLETON", CanvasEngine(store))
    yield store, CanvasEngine(store)
    set_canvas_store_provider(None)


def test_store_crud_thumb_and_path_guard(env):
    store, _ = env
    b = store.create_board("测试画布")
    bid = b["id"]
    tmp = Path(str(store.root)).parent / "src.png"
    raw = _make_png(tmp, (40, 120, 220))
    imp = store.import_bytes(bid, raw, "src.png")
    assert imp["poster"] and imp["width"] == 480

    node = store.upsert_node(bid, {"type": "image", "x": 10, "y": 20, "w": 300, "h": 240,
                                   "asset": imp["asset"], "poster": imp["poster"], "task": {"status": "running", "message": "跑图"}})
    store.upsert_node(bid, {"id": "n_note1", "type": "note", "x": 400, "y": 20, "text": "你好画布"})
    e = store.add_edge(bid, "n_note1", node["id"], label="参考")
    assert e["from"] == "n_note1"
    # 重复连线不重复建
    e2 = store.add_edge(bid, "n_note1", node["id"])
    assert e2["id"] == e["id"]

    # 前端旧快照保存不应覆盖后台 running 状态
    b_snap = store.get_board(bid)
    for n in b_snap["nodes"]:
        n["task"] = None
    store.save_board(bid, b_snap)
    cur = store.get_board(bid)
    assert next(n for n in cur["nodes"] if n["id"] == node["id"])["task"]["status"] == "running"

    # 并发保护：外部（agent）刚建的卡不会被前端旧快照 save_board 覆盖掉
    stale = store.get_board(bid)
    store.upsert_node(bid, {"id": "agent_new", "type": "note", "text": "agent 新加的卡"})
    store.save_board(bid, stale)
    assert any(n["id"] == "agent_new" for n in store.get_board(bid)["nodes"])
    # 而用户主动删除（走 remove_node）后不会再复活
    store.remove_node(bid, "agent_new")
    store.save_board(bid, stale)
    assert not any(n["id"] == "agent_new" for n in store.get_board(bid)["nodes"])

    # 目录穿越拦截
    with pytest.raises(ValueError):
        store.resolve_asset_path("../../config.json")
    # data URL 读取
    d = store.media_data_url(imp["asset"], kind="thumb")
    assert d["data_url"].startswith("data:image/jpeg;base64,")


def test_ffmpeg_concat_and_extract(env):
    store, eng = env
    bid = store.create_board("视频测试")["id"]
    p1 = _make_png(Path(str(store.root)).parent / "r.png", (220, 40, 40))
    p2 = _make_png(Path(str(store.root)).parent / "b.png", (40, 40, 220))
    i1 = store.import_bytes(bid, p1, "1.png")
    i2 = store.import_bytes(bid, p2, "2.png")
    n1 = store.upsert_node(bid, {"id": "img1", "type": "image", "asset": i1["asset"], "poster": i1["poster"]})
    n2 = store.upsert_node(bid, {"id": "img2", "type": "image", "asset": i2["asset"], "poster": i2["poster"]})

    res = eng.run_sync(bid, "concat_video", "img1", {"node_ids": ["img1", "img2"], "duration": 1.0})
    vid = store.get_board(bid)["nodes"] and next(n for n in store.get_board(bid)["nodes"] if n["id"] == res["created_ids"][0])
    assert vid["type"] == "video" and vid["poster"]
    vp = store.resolve_asset_path(vid["asset"])
    assert vp.stat().st_size > 5000

    res2 = eng.run_sync(bid, "extract_frame", vid["id"], {"at_sec": 1.2})
    frame_node = next(n for n in store.get_board(bid)["nodes"] if n["id"] == res2["created_ids"][0])
    assert frame_node["type"] == "image"
    assert store.resolve_asset_path(frame_node["asset"]).stat().st_size > 2000


def test_generate_images_mock_and_fallback(env):
    store, eng = env
    png_bytes = _make_png(Path(str(store.root)).parent / "mock.png", (90, 180, 120))
    seen = {"gen": 0, "edit": 0, "bearer_ok": True}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # 静默
            pass

        def _send_json(self, code: int, obj: dict):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/pic.png":
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png_bytes)))
                self.end_headers()
                self.wfile.write(png_bytes)
            else:
                self._send_json(404, {})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            if self.headers.get("Authorization") != "Bearer test-secret-key":
                seen["bearer_ok"] = False
            if self.path == "/v1/images/generations":
                seen["gen"] += 1
                payload = json.loads(body.decode("utf-8"))
                if payload.get("image"):
                    # 模拟不支持 generations 带参考图字段，迫使回退 multipart edits
                    self._send_json(400, {"error": "image not supported in generations"})
                    return
                self._send_json(200, {"data": [{"b64_json": base64.b64encode(png_bytes).decode()}]})
            elif self.path == "/v1/images/edits":
                seen["edit"] += 1
                assert b"multipart/form-data" in self.headers.get("Content-Type", "").encode()
                self._send_json(200, {"data": [{"url": f"http://127.0.0.1:{self.server.server_port}/pic.png"}]})
            else:
                self._send_json(404, {})

    srv = HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}/v1"
        bid = store.create_board("生图测试")["id"]
        # 参考图卡
        imp = store.import_bytes(bid, png_bytes, "ref.png")
        ref_node = store.upsert_node(bid, {"id": "refimg", "type": "image", "asset": imp["asset"], "x": 50, "y": 50, "w": 360, "h": 300})
        # 文生图 prompt 卡（把参考图连线进去也应生效）
        pnode = store.upsert_node(bid, {"id": "p1", "type": "prompt", "prompt": "一只戴墨镜的猫",
                                        "x": 50, "y": 400, "w": 360, "h": 260,
                                        "meta": {"base_url": base, "model": "mock-img", "key_ref": ""}})
        # 1) 纯文生图 prompt 卡（无参考连线，验证 b64_json 直通 generations）
        p_txt = store.upsert_node(bid, {"id": "p_txt", "type": "prompt", "prompt": "落日海面",
                                        "x": 500, "y": 50, "w": 360, "h": 260,
                                        "meta": {"base_url": base, "model": "mock-img"}})
        store.add_edge(bid, "refimg", "p1", label="参考图")

        orig_resolve = eng.resolve_channel
        eng.resolve_channel = lambda meta, kind="image": (base, "test-secret-key", "mock-img")  # type: ignore
        try:
            r0 = eng.run_sync(bid, "generate_image", "p_txt", {})
            assert len(r0["created_ids"]) == 1
            # 2) 带参考图连线的 prompt 卡：连线自动带入参考图 → generations 400 → 回退 edits multipart
            r2 = eng.run_sync(bid, "generate_image", "p1", {})
            assert len(r2["created_ids"]) == 1
        finally:
            eng.resolve_channel = orig_resolve  # type: ignore

        assert seen["bearer_ok"] is True
        assert seen["gen"] == 2 and seen["edit"] == 1
        b = store.get_board(bid)
        edges = b["edges"]
        assert any(e["from"] == "p1" and e["to"] == r2["created_ids"][0] for e in edges)
        # 新卡自动避开源卡位置（无重叠）
        n_new = next(n for n in b["nodes"] if n["id"] == r2["created_ids"][0])
        n_src = next(n for n in b["nodes"] if n["id"] == "p1")
        assert n_new["x"] > n_src["x"] + n_src["w"]
    finally:
        srv.shutdown()
        srv.server_close()


def test_tools_canvas_flow(env):
    store, eng = env
    r1 = json.loads(tools_canvas.canvas_action("node_note", title="想法", text="做一台复古相机", x=100, y=100))
    assert r1["ok"]
    nid = r1["node"]["id"]
    r2 = json.loads(tools_canvas.canvas_action("node_prompt", kind="image", prompt="复古相机海报", x=500, y=100))
    assert r2["ok"]
    pid = r2["node"]["id"]
    rc = json.loads(tools_canvas.canvas_action("node_connect", node_id=nid, target_id=pid))
    assert rc["ok"]
    q = json.loads(tools_canvas.canvas_query(scope="nodes", node_id=nid))
    assert q["node"]["outgoing_to"][0]["id"] == pid
    # 无 node_id 的删除 gate 返回 reject
    g = tools_canvas._canvas_gate({"action": "node_delete", "node_id": ""})
    assert getattr(g, "reject", None)
    g2 = tools_canvas._canvas_gate({"action": "node_delete", "node_id": nid})
    assert getattr(g2, "require_approval", False) is True


@pytest.mark.skipif(not Path("D:/soft/Blender").exists() and not canvas_jobs.shutil.which("blender"),
                    reason="本机无 Blender")
def test_blender_model3d_real_render(env):
    store, eng = env
    bid = store.create_board("建模测试")["id"]
    task_card = store.upsert_node(bid, {
        "id": "p3d", "type": "prompt", "title": "机械表摆件", "prompt": "机械表摆件",
        "x": 100, "y": 100, "w": 380, "h": 280, "meta": {"kind": "model3d"},
    })
    spec = {
        "name": "机械表摆件",
        "parts": [
            {"shape": "box", "name": "base", "size": [4.0, 4.0, 0.5], "location": [0, 0, 0.25], "bevel": 0.08, "color": [0.2, 0.22, 0.28]},
            {"shape": "cylinder", "name": "hole_cutter", "radius": 0.7, "depth": 2.0, "location": [1.2, 1.2, 0.25], "op": "subtract", "target": "base"},
            {"shape": "torus", "name": "ring", "major_radius": 1.1, "minor_radius": 0.22, "location": [0, 0, 1.6], "color": [0.85, 0.62, 0.22], "metallic": 0.7, "roughness": 0.3},
            {"shape": "cylinder", "name": "pillar", "radius": 0.22, "depth": 1.3, "location": [0, 0, 0.9], "color": [0.3, 0.65, 0.85]},
            {"shape": "sphere", "name": "ball", "radius": 0.5, "location": [0, 0, 2.9], "color": [0.88, 0.35, 0.32]},
        ],
    }
    t0 = time.time()
    res = eng.run_sync(bid, "model3d", "p3d", {"spec": spec}, timeout=240)
    elapsed = round(time.time() - t0, 1)
    print(f"\n[BLENDER_REAL] elapsed={elapsed}s summary={res['summary']}")
    cid = res["created_ids"][0]
    b = store.get_board(bid)
    card = next(n for n in b["nodes"] if n["id"] == cid)
    assert card["type"] == "model3d"
    assert card["asset"] and card["asset"].endswith(".glb")
    glb_path = store.resolve_asset_path(card["asset"])
    assert glb_path.stat().st_size > 10000
    # GLB magic 头校验：前 4 字节必须是 glTF
    assert glb_path.read_bytes()[:4] == b"glTF"
    assert len(card["meta"]["preview_thumbs"]) == 3
    assert card["poster"]
    # 自动血缘连线
    assert any(e["from"] == "p3d" and e["to"] == cid for e in b["edges"])


def test_tool_specs_and_runtime_ipc(env):
    import asyncio

    specs = tools_canvas.canvas_tool_specs()
    assert [s.name for s in specs] == ["canvas_query", "canvas_action"]
    from yoai.tool_router import score_task_tools
    scores, _ = score_task_tools("帮我在无限画布上画一张星空猫")
    assert scores.get("canvas_action", 0) >= 4.0 and scores.get("canvas_query", 0) >= 4.0
    for s in specs:
        for req in s.input_schema.get("required") or []:
            assert req in (s.input_schema.get("properties") or {})

    runtime_dir = str(Path(__file__).resolve().parents[1] / "apps" / "desktop-tauri" / "runtime")
    old_path = list(sys.path)
    try:
        sys.path.insert(0, runtime_dir)
        for m in ("protocol", "runtime_canvas"):
            sys.modules.pop(m, None)
        from runtime_canvas import RuntimeCanvasMixin
    finally:
        sys.path[:] = old_path

    class Host(RuntimeCanvasMixin):
        def __init__(self):
            self.sent = []

        async def send(self, obj):
            self.sent.append(obj)

    host = Host()
    bundle = host._cv_dispatch("board.get", {"board_id": ""})
    assert bundle["board"]["title"]
    assert bundle["capabilities"]["blender_available"] is True
    for k in bundle["key_options"]:
        assert "key" not in k and "secret" not in k

    # 测试 ticket 请求-响应链路
    async def _run():
        ok = await host._handle_canvas_commands(
            {"type": "canvas.request", "ticket": "t_cv_1", "op": "board.create", "args": {"title": "IPC测试画布"}},
            "canvas.request", "", "",
        )
        assert ok is True
        for _ in range(50):
            if any(x.get("type") == "canvas.reply" for x in host.sent):
                break
            await asyncio.sleep(0.02)
    asyncio.run(_run())
    replies = [x for x in host.sent if x.get("type") == "canvas.reply"]
    assert replies and replies[0]["ticket"] == "t_cv_1" and replies[0]["ok"] is True
