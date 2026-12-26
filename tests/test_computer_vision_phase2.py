import json
from pathlib import Path
from PIL import Image

from yoai import computer_agent as ca


def test_format_elements_shows_norm_grid_and_px():
    els = [{"type": "edit", "name": "搜索框", "center": (640, 800), "width": 200, "height": 30, "ref": "e1"}]
    cap = {"left": 0, "top": 0, "width": 2560, "height": 1600}
    txt = ca._format_elements(els, cap_meta=cap)
    assert "网格(250,500)" in txt and "[e1]" in txt and "px:640,800" in txt


def test_som_image_draws_and_preserves_size(tmp_path):
    src = tmp_path / "base.png"
    Image.new("RGB", (1280, 800), (40, 40, 40)).save(src)
    cap = {"path": str(src), "left": 0, "top": 0, "width": 2560, "height": 1600}
    els = [
        {"ref": "e1", "center": (1280, 800), "width": 200, "height": 80},
        {"ref": "e2", "center": (200, 200), "width": 100, "height": 40},
        {"ref": "e3", "center": (99999, 99999), "width": 100, "height": 40},  # 图外跳过
    ]
    out = ca._som_image_path(cap, els)
    assert out and Path(out).is_file()
    assert Image.open(out).size == (1280, 800)
    # SoM 图确实与原图不同（画了框）
    import hashlib
    assert hashlib.sha1(Path(out).read_bytes()).digest() != hashlib.sha1(src.read_bytes()).digest()


def test_norm_to_screen_in_capture():
    cap = {"left": 100, "top": 200, "width": 1000, "height": 500}
    assert ca._norm_to_screen_in_capture(500, 500, cap) == (600, 450)
    assert ca._norm_to_screen_in_capture(0, 1000, cap) == (100, 700)


def test_capture_zoom_view_updates_last_capture(monkeypatch, tmp_path):
    from PIL import Image
    import yoai.computer_tools as ct

    class FakeGrab:
        @staticmethod
        def grab(bbox=None, all_screens=False):
            w = bbox[2] - bbox[0]
            h = bbox[3] - bbox[1]
            return Image.new("RGB", (w, h), (200, 200, 200))

    monkeypatch.setattr("PIL.ImageGrab.grab", FakeGrab.grab)
    prev = {"path": str(tmp_path / "prev.png"), "left": 0, "top": 0, "width": 2560, "height": 1600, "monitor": 1}
    meta, path = ca._capture_zoom_view({"x": 250, "y": 500, "w": 400, "h": 200}, prev)
    assert Path(path).is_file() and meta["is_zoom"] is True
    assert meta["width"] == 400 and meta["height"] == 200
    # 中心应对齐 x=250/1000*2560=640, y=500/1000*1600=800 附近（left=640-200=440）
    assert meta["left"] == 440 and meta["top"] == 700
    # 关键：last_capture 已更新为该局部图，使 norm 点击映射回物理屏幕坐标
    lc = ct._STATE["last_capture"]
    assert lc["left"] == 440 and lc["width"] == 400


def test_premature_done_with_actions_is_deferred(monkeypatch, tmp_path):
    import yoai.computer_tools as ct
    import importlib.util, json
    spec = importlib.util.spec_from_file_location("tca_mod", str(Path(__file__).parent / "test_computer_agent.py"))
    tca = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tca)
    tca._patch_desktop(monkeypatch)
    monkeypatch.setattr(ct, "computer_batch", lambda steps: json.dumps(
        {"ok": True, "executed": 1, "total": 1, "results": []}))
    monkeypatch.setattr(ca, "_capture_signature", lambda: b"sig")

    calls = []
    def fake_model(messages):
        calls.append(1)
        if len(calls) == 1:
            return '{"thought": "先点击输入", "actions": [{"tool": "click", "x": 100, "y": 100, "coord": "screen"}], "done": true}'
        return '{"thought": "观察确认后完成", "actions": [], "done": true, "summary": "ok"}'

    ca.set_model_caller(fake_model)
    out = json.loads(ca.computer_task("输入测试", max_steps=4, time_limit_s=20))
    assert out["model_stats"]["calls"] == 2  # 第1轮带动作的 done=true 被推迟，必须观察第2轮才收工
    assert out["done"] is True


