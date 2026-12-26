"""preview_file 视觉自检工具、多视角拼图与前端预览 IPC 的单元测试（离线不弹窗不联网）。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "apps" / "desktop-tauri" / "runtime"))

from PIL import Image

from yoai import tools_preview
from yoai.blender_tools import _make_contact_sheet


@pytest.fixture(autouse=True)
def _tmp_root(tmp_path, monkeypatch):
    monkeypatch.setattr(tools_preview, "_ROOT", tmp_path)
    return tmp_path


def test_preview_missing_and_unsupported(_tmp_root):
    out = json.loads(tools_preview.preview_file(str(_tmp_root / "nope.png")))
    assert out["ok"] is False and "不存在" in out["error"]

    f = _tmp_root / "a.exe"
    f.write_bytes(b"MZ")
    out2 = json.loads(tools_preview.preview_file(str(f)))
    assert out2["ok"] is False and "不支持" in out2["error"]


def test_preview_image_uses_vision(_tmp_root, monkeypatch):
    from PIL import Image as _I
    p = _tmp_root / "cat.png"
    _I.new("RGB", (80, 80), (200, 150, 90)).save(p)

    monkeypatch.setattr("yoai.computer_agent._vision_settings", lambda: {"model": "m"})
    monkeypatch.setattr("yoai.computer_agent._image_data_uri", lambda path, max_side=0: "data:image/png;base64,AAAA")
    monkeypatch.setattr("yoai.computer_agent._vision_model_call", lambda messages: "眼睛偏圆，建议调整耳距")

    out = json.loads(tools_preview.preview_file(str(p), question="像不像猫"))
    assert out["ok"] is True and out["kind"] == "image"
    assert "耳距" in out["analysis"]


def test_preview_html_screenshot_and_fallback(_tmp_root, monkeypatch):
    html = _tmp_root / "index.html"
    html.write_text("<html><body><h1>hi</h1></body></html>", encoding="utf-8")
    shot = _tmp_root / "shot.png"
    shot.write_bytes(b"png")

    monkeypatch.setattr(tools_preview, "_render_html_svg", lambda target, wait_ms: (shot, ""))
    monkeypatch.setattr(tools_preview, "_vision_analyze", lambda path, q, desc: (True, "排版整齐无溢出"))
    out = json.loads(tools_preview.preview_file("index.html", wait_ms=3000))
    assert out["ok"] is True and out["kind"] == "html" and out["screenshot"] == str(shot)

    # 视觉网关挂了时，HTML 仍把截图路径返回给模型/用户，并明确 error
    monkeypatch.setattr(tools_preview, "_vision_analyze", lambda path, q, desc: (False, "未配置网关"))
    out2 = json.loads(tools_preview.preview_file(str(html)))
    assert out2["ok"] is False and out2["screenshot"] == str(shot) and "网关" in out2["error"]


def test_preview_open_for_user_only_format(_tmp_root, monkeypatch):
    pdf = _tmp_root / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    called = []
    monkeypatch.setattr(tools_preview, "_open_for_user", lambda t: (called.append(str(t)) or True, ""))
    out = json.loads(tools_preview.preview_file(str(pdf), open_for_user=True))
    assert out["ok"] is True and out["opened_for_user"] is True and called == [str(pdf)]


def test_make_contact_sheet_pil(tmp_path):
    colors = {"iso": (255, 0, 0), "front": (0, 255, 0), "side": (0, 0, 255), "top": (255, 255, 0)}
    view_files = {}
    for tag, rgb in colors.items():
        fp = tmp_path / f"{tag}.png"
        Image.new("RGB", (120, 120), rgb).save(fp)
        view_files[tag] = str(fp)
    main = tmp_path / "render.png"
    sheet = _make_contact_sheet(view_files, main)
    assert sheet and Path(sheet).is_file()
    with Image.open(sheet) as im:
        assert im.width > 1000 and im.height > 1000
    # 少于两个视角不拼
    assert _make_contact_sheet({"iso": view_files["iso"]}, main) == ""


def _make_runtime_stub(root: Path):
    from runtime_handle_files import RuntimeHandleFilesMixin

    class _Stub(RuntimeHandleFilesMixin):
        def __init__(self):
            self.sent = []

        def _file_root(self):
            return root, root

        async def send(self, msg):
            self.sent.append(msg)

    return _Stub()


def test_file_preview_data_ipc(tmp_path):
    stub = _make_runtime_stub(tmp_path)
    html = tmp_path / "a.html"
    html.write_text("<b>hi</b>", encoding="utf-8")
    png = tmp_path / "b.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n1234")

    async def run():
        handled = await stub._handle_files_commands(
            {"path": "a.html", "ticket": "t1"}, "file.preview_data", "", "")
        assert handled is True
        assert stub.sent[-1]["ticket"] == "t1" and stub.sent[-1]["ok"] is True
        assert stub.sent[-1]["content"] == "<b>hi</b>"

        await stub._handle_files_commands(
            {"path": str(png), "ticket": "t2"}, "file.preview_data", "", "")
        assert stub.sent[-1]["ok"] is True and stub.sent[-1]["data_url"].startswith("data:image/png;base64,")

        # 非白名单后缀拒绝内嵌读取
        bad = tmp_path / "c.pyexe"
        bad.write_text("x", encoding="utf-8")
        await stub._handle_files_commands(
            {"path": "c.pyexe", "ticket": "t3"}, "file.preview_data", "", "")
        assert stub.sent[-1]["ok"] is False and stub.sent[-1]["ticket"] == "t3"

    asyncio.run(run())


def test_file_open_preview_ipc_whitelist(tmp_path, monkeypatch):
    stub = _make_runtime_stub(tmp_path)
    svg = tmp_path / "icon.svg"
    svg.write_text("<svg/>", encoding="utf-8")
    txt = tmp_path / "a.txt"
    txt.write_text("hi", encoding="utf-8")
    opened = []
    monkeypatch.setattr("os.startfile", lambda p: opened.append(p), raising=False)

    async def run():
        await stub._handle_files_commands(
            {"path": "icon.svg", "ticket": "o1"}, "file.open_preview", "", "")
        assert stub.sent[-1]["ok"] is True and len(opened) == 1

        await stub._handle_files_commands(
            {"path": "a.txt", "ticket": "o2"}, "file.open_preview", "", "")
        assert stub.sent[-1]["ok"] is False and len(opened) == 1

    asyncio.run(run())
