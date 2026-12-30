"""一键创作链工作流与并发合并机制测试（不写网络请求、不弹窗）。"""
from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from PIL import Image

from yoai import canvas_chain, canvas_jobs, tools_canvas
from yoai.canvas_engine import CanvasEngine
from yoai.canvas_store import CanvasStore, set_canvas_store_provider


def _png(color: tuple[int, int, int]) -> bytes:
    im = Image.new("RGB", (64, 48), color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _mk_engine(tmp_path: Path) -> tuple[CanvasStore, CanvasEngine, str]:
    store = CanvasStore(root=tmp_path / "canvas")
    bid = store.create_board("工作流测试", starter=False)["id"]
    return store, CanvasEngine(store), bid


def _add_ref_image(store: CanvasStore, bid: str, color=(200, 80, 40)) -> tuple[str, bytes]:
    raw = _png(color)
    imp = store.import_bytes(bid, raw, filename="ref.png")
    node = store.upsert_node(bid, {
        "id": f"ref_{color[0]}_{color[1]}", "type": "image", "title": "参考图",
        "asset": imp["asset"], "poster": imp.get("poster"),
        "x": 10, "y": 300, "w": 360, "h": 420, "meta": {"kind": "ref"}, "prompt": "参考",
    })
    return node["id"], raw


def test_templates_catalog_and_auto_pick():
    tpls = canvas_chain.list_templates()
    keys = [t["key"] for t in tpls]
    assert keys[0] == "auto"
    assert len(keys) == len(set(keys)) >= 9
    for t in tpls[1:]:
        for field in ("label", "short", "flow", "cost_tag"):
            assert t[field], f"{t['key']} 缺少 {field}"
        assert isinstance(t["step_titles"], list) and t["step_titles"]
        assert "idea_to_3d_turntable" in keys and "storyboard_video" in keys

    assert canvas_chain.pick_auto_template("赛博朋克咖啡机 3D 模型与转盘", False) == "idea_to_3d_turntable"
    assert canvas_chain.pick_auto_template("森林小屋四季分镜短片", False) == "storyboard_video"
    assert canvas_chain.pick_auto_template("让这张图动起来", True) == "image_to_video"
    assert canvas_chain.pick_auto_template("给这款产品出一套三张海报", False) == "poster_pack"
    assert canvas_chain.pick_auto_template("基于这张图换几种风格配色方案", True) == "refine_pack"
    assert canvas_chain.pick_auto_template("画个未来月亮城市概念", False) == "concept_variations"


def test_storyboard_chain_ordered_concat_and_lineage(tmp_path: Path, monkeypatch):
    store, eng, bid = _mk_engine(tmp_path)
    unrelated_id, _ = _add_ref_image(store, bid, color=(11, 22, 33))

    monkeypatch.setattr(canvas_chain, "llm_json_chat", lambda *a, **kw: {
        "shots": [
            {"title": f"镜{k+1}", "prompt": f"森林小屋镜头{k+1}画面"}
            for k in range(4)
        ],
    })
    shot_pngs = [_png((10 * k + 40, 120, 200 - 20 * k)) for k in range(4)]
    seen_prompts: list[str] = []

    def fake_gen(prompt: str, **kwargs):
        seen_prompts.append(prompt)
        idx = next(k for k in range(4) if f"镜头{k+1}画面" in prompt)
        return [shot_pngs[idx]]

    monkeypatch.setattr(canvas_chain.canvas_jobs, "generate_images", fake_gen)
    monkeypatch.setattr(eng, "resolve_channel", lambda meta, kind="image": ("https://api-inference.modelscope.cn/v1", "k", "Qwen/Qwen-Image"))

    concat_calls: list[list[bytes]] = []

    def fake_concat(image_paths, durations, out_mp4, **kw):
        concat_calls.append([Path(p).read_bytes() for p in image_paths])
        Path(out_mp4).write_bytes(b"\x00\x00\x00\x18ftypmp42fake")
        return Path(out_mp4)

    monkeypatch.setattr(canvas_chain.canvas_jobs, "concat_images_to_video", fake_concat)
    monkeypatch.setattr(store, "poster_for_video", lambda *a, **kw: "")

    res = eng.run_sync(bid, "run_chain", "", {"template": "storyboard_video", "prompt": "森林小屋的四季"}, timeout=60)
    b = store.get_board(bid)
    chain_ctrls = [n for n in b["nodes"] if (n.get("meta") or {}).get("kind") == "chain"]
    assert len(chain_ctrls) == 1
    ctrl = chain_ctrls[0]
    cs = ctrl["meta"]["chain_state"]
    assert cs["status"] == "done" and len(cs["shots"]) == 4

    notes = [n for n in b["nodes"] if n["type"] == "note" and (n.get("meta") or {}).get("storyboard")]
    assert len(notes) == 1 and "森林小屋镜头1画面" in notes[0]["text"]

    shot_cards = sorted(
        [n for n in b["nodes"] if n["type"] == "image" and (n.get("meta") or {}).get("chain_id") == ctrl["id"]],
        key=lambda n: n["meta"]["shot_index"],
    )
    assert len(shot_cards) == 4
    assert len(concat_calls) == 1
    assert concat_calls[0] == shot_pngs  # 严格按镜头 0..3 顺序，且不含画布上无关旧图
    assert all("镜头" in p for p in seen_prompts)

    vid = next(n for n in b["nodes"] if n["type"] == "video" and (n.get("meta") or {}).get("chain_id") == ctrl["id"])
    incoming = {e["from"] for e in b["edges"] if e["to"] == vid["id"]}
    assert {c["id"] for c in shot_cards} <= incoming
    assert unrelated_id not in incoming
    assert res["chain_id"] == ctrl["id"]


def test_canvas_action_run_chain_does_not_hijack_ref_image(tmp_path: Path, monkeypatch):
    store, eng, bid = _mk_engine(tmp_path)
    ref_id, _ = _add_ref_image(store, bid)
    monkeypatch.setattr(tools_canvas, "get_canvas_store", lambda: store)
    monkeypatch.setattr(tools_canvas, "get_canvas_engine", lambda: eng)

    captured: dict = {}

    def fake_run_async(b_id, action, node_id="", params=None):
        captured.update(b_id=b_id, action=action, node_id=node_id, params=params)
        return {"started": True, "job_id": "job_x", "board_id": b_id, "node_id": node_id}

    monkeypatch.setattr(eng, "run_async", fake_run_async)
    out = json.loads(tools_canvas.canvas_action("run_chain", board_id=bid, prompt="三种配色变体", ref_ids=[ref_id], wait=False))
    assert out["ok"] is True
    assert captured["action"] == "run_chain"
    ctrl_id = captured["node_id"]
    assert ctrl_id and ctrl_id != ref_id

    b = store.get_board(bid)
    ref_node = next(n for n in b["nodes"] if n["id"] == ref_id)
    assert (ref_node.get("meta") or {}).get("kind") == "ref"  # 原参考卡未被改写成 chain
    ctrl_node = next(n for n in b["nodes"] if n["id"] == ctrl_id)
    assert (ctrl_node.get("meta") or {}).get("kind") == "chain"
    assert any(e["from"] == ref_id and e["to"] == ctrl_id for e in b["edges"])
    assert captured["params"]["template"] in canvas_chain.BUILTIN_TEMPLATES  # auto 已解析成具体模板


def test_generate_video_chain_uses_ref_first_frame_and_volc_key(tmp_path: Path, monkeypatch):
    store, eng, bid = _mk_engine(tmp_path)
    ref_id, ref_raw = _add_ref_image(store, bid, color=(90, 150, 220))

    class FakeWb:
        app_data_dir = str(tmp_path)

        def keys_list(self, reveal=False):
            return [{"id": "k_volc", "name": "火山视频钥匙", "service": "火山方舟", "note": "https://ark.cn-beijing.volces.com/api/v3 model=doubao-seedance-2-6-flash-261215"}]

        def resolve_key(self, query="", key_id=""):
            assert key_id == "k_volc"
            return {"key": "ark-secret-key"}

    monkeypatch.setattr(eng, "_wb_store", lambda: FakeWb())
    seen: dict = {}

    def fake_vid(prompt, base_url, api_key, model, first_frame=None, **kw):
        seen.update(base_url=base_url, api_key=api_key, model=model, first_frame=first_frame)
        return b"\x00\x00\x00\x18ftypmp42vid"

    monkeypatch.setattr(canvas_chain.canvas_jobs, "generate_video_volc", fake_vid)
    monkeypatch.setattr(store, "poster_for_video", lambda *a, **kw: "")

    eng.run_sync(bid, "run_chain", "", {"template": "image_to_video", "prompt": "镜头缓慢环绕推进", "ref_ids": [ref_id]}, timeout=60)
    assert seen["first_frame"] == ref_raw
    assert seen["api_key"] == "ark-secret-key"
    assert "volces" in seen["base_url"] and seen["model"]

    b = store.get_board(bid)
    vid = next(n for n in b["nodes"] if n["type"] == "video")
    assert vid["meta"]["mode"] == "img2video"
    assert any(e["from"] == ref_id and e["to"] == vid["id"] for e in b["edges"])


def test_refine_pack_parallel_variants_from_same_ref(tmp_path: Path, monkeypatch):
    store, eng, bid = _mk_engine(tmp_path)
    ref_id, ref_raw = _add_ref_image(store, bid, color=(30, 180, 90))

    edit_refs: list[list[bytes]] = []
    variant_pngs = [_png((200, 10, 10)), _png((10, 200, 10)), _png((10, 10, 200))]

    def fake_edit(prompt, base_url, api_key, model, size="", ref_images=None, **kw):
        edit_refs.append([bytes(x) for x in (ref_images or [])])
        return [variant_pngs[len(edit_refs) - 1]]

    monkeypatch.setattr(canvas_chain.canvas_jobs, "generate_images", fake_edit)
    monkeypatch.setattr(eng, "resolve_channel", lambda meta, kind="image": ("https://api-inference.modelscope.cn/v1", "k", "Qwen/Qwen-Image-Edit-2509"))
    concat_order: list[list[bytes]] = []

    def fake_concat(image_paths, durations, out_mp4, **kw):
        concat_order.append([Path(p).read_bytes() for p in image_paths])
        Path(out_mp4).write_bytes(b"mp4fake")
        return Path(out_mp4)

    monkeypatch.setattr(canvas_chain.canvas_jobs, "concat_images_to_video", fake_concat)
    monkeypatch.setattr(store, "poster_for_video", lambda *a, **kw: "")

    eng.run_sync(bid, "run_chain", "", {"template": "refine_pack", "prompt": "陶瓷杯", "ref_ids": [ref_id]}, timeout=60)
    assert len(edit_refs) == 3
    assert all(r == [ref_raw] for r in edit_refs)  # 三个方案都从原参考图平行改，不串改上一版输出
    assert concat_order == [variant_pngs]


def test_save_board_preserves_newer_chain_state_and_task(tmp_path: Path):
    store, eng, bid = _mk_engine(tmp_path)
    ctrl = store.upsert_node(bid, {
        "id": "ctrl1", "type": "prompt", "title": "创作链 · 测试", "prompt": "测试",
        "x": 0, "y": 0, "w": 380, "h": 320, "meta": {"kind": "chain", "chain_label": "测试链"},
    })
    store.set_task(bid, "ctrl1", "running", "步骤 3 进行中", extra={"action": "run_chain", "job_id": "j9", "params": {"template": "auto"}})
    b_now = store.get_board(bid)
    cn = next(n for n in b_now["nodes"] if n["id"] == "ctrl1")
    cn["meta"]["chain_state"] = {"status": "running", "next_index": 2, "steps": [{}, {}, {}], "completed": [], "updated_at": 9999999999}
    store.upsert_node(bid, cn)

    stale_ctrl = dict(ctrl, task=None, meta={"kind": "chain"})
    saved = store.save_board(bid, {"title": b_now["title"], "nodes": [stale_ctrl], "edges": []}, replace=False)
    assert saved["ok"] and saved["updated_at"] > 0
    merged = store.get_board(bid)
    m_ctrl = next(n for n in merged["nodes"] if n["id"] == "ctrl1")
    assert m_ctrl["meta"]["chain_state"]["next_index"] == 2
    assert m_ctrl["task"]["status"] == "running" and m_ctrl["task"]["job_id"] == "j9"


def test_runtime_chain_start_atomic_and_templates(tmp_path: Path, monkeypatch):
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "desktop-tauri" / "runtime"))
    from runtime_canvas import RuntimeCanvasMixin

    store, eng, bid = _mk_engine(tmp_path)
    monkeypatch.setattr(canvas_chain.canvas_jobs, "generate_images", lambda **kw: [_png((50, 100, 150))])
    monkeypatch.setattr(eng, "resolve_channel", lambda meta, kind="image": ("https://api-inference.modelscope.cn/v1", "k", "Qwen/Qwen-Image"))

    class FakeHost(RuntimeCanvasMixin):
        def _cv_store(self):
            return store

        def _cv_engine(self):
            return eng

    host = FakeHost()
    tdata = host._cv_dispatch("chain.templates", {})
    assert len(tdata["templates"]) >= 9

    res = host._cv_dispatch("chain.start", {"board_id": bid, "params": {"prompt": "月光灯塔概念", "template": "auto"}})
    assert res["started"] is True and res["ctrl_node_id"] == res["node_id"]
    # chain.start 返回时控制器卡已同步落盘（无需前端再 spawnNode）
    b = store.get_board(bid)
    assert sum(1 for n in b["nodes"] if n["id"] == res["ctrl_node_id"] and (n.get("meta") or {}).get("kind") == "chain") == 1
