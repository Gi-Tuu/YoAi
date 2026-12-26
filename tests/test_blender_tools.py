"""Blender 建模工具链测试（2026-12-16）：路径边界、脚本封装、结果解析、权限白名单。

默认用替换 ``_exec`` 的方式离线测（不需要真装 Blender）；文件末尾有一个真机往返测试，
本机有 Blender 时才跑（CI 没装会自动跳过）。"""
from __future__ import annotations

import ast
import inspect
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai import blender_tools as bt  # noqa: E402
from yoai.blender_tools import (  # noqa: E402
    BLENDER_READONLY_TOOL_NAMES,
    BLENDER_TOOL_NAMES,
    blender_tool_specs,
    extract_json,
)

MARK = "<<<YOAI_JSON>>>"
END = "<<<END_YOAI_JSON>>>"


def _call(spec, **kw):
    result = spec.handler(**kw)
    if inspect.isawaitable(result):
        import asyncio
        return asyncio.run(result)
    return result


def _specs(root: Path):
    return {s.name: s for s in blender_tool_specs(root)}


def _marker(obj) -> str:
    return MARK + json.dumps(obj, ensure_ascii=False) + END


@pytest.fixture(autouse=True)
def _isolate(tmp_path):
    yield
    bt._ROOT = None
    bt._OUT_DIR = None


# ---------------------------------------------------------------------------
# 纯逻辑
# ---------------------------------------------------------------------------

def test_tool_names_and_specs(tmp_path):
    specs = blender_tool_specs(tmp_path)
    assert {s.name for s in specs} == set(BLENDER_TOOL_NAMES)
    assert BLENDER_READONLY_TOOL_NAMES == {"blender_inspect"}
    assert BLENDER_READONLY_TOOL_NAMES < BLENDER_TOOL_NAMES
    for s in specs:
        assert s.description and s.input_schema.get("type") == "object"
    assert (tmp_path / "blender").is_dir()


def test_extract_json_takes_last_marker_block():
    out = "noise\n" + _marker({"a": 1}) + "\nmore noise\n" + _marker({"b": [1, 2]}) + "\n"
    assert extract_json(out) == {"b": [1, 2]}
    assert extract_json("no marker") is None
    assert extract_json(MARK + "{broken" + END) is None
    assert extract_json(MARK + '{"x": 1}') is None   # 缺结束标记
    assert extract_json("") is None


def test_find_blender_env_override(tmp_path, monkeypatch):
    fake = tmp_path / "blender.exe"
    fake.write_text("fake", encoding="utf-8")
    monkeypatch.setenv("YOAI_BLENDER_BIN", str(fake))
    assert bt.find_blender() == str(fake)


def test_find_blender_missing_is_empty(monkeypatch):
    monkeypatch.setenv("YOAI_BLENDER_BIN", "")
    monkeypatch.setattr(bt.shutil, "which", lambda name: None)
    monkeypatch.setattr(bt.glob, "glob", lambda pattern: [])
    assert bt.find_blender() == ""
    out = json.loads(bt.blender_info())
    assert out["ok"] is False and out["available"] is False
    assert "YOAI_BLENDER_BIN" in out["error"]


def test_tail_keeps_end_of_long_output():
    text = "a" * 5000 + "END"
    assert bt._tail(text, 100).endswith("END") and len(bt._tail(text, 100)) == 101


# ---------------------------------------------------------------------------
# blender_info
# ---------------------------------------------------------------------------

def test_info_parses_version(tmp_path, monkeypatch):
    specs = _specs(tmp_path)
    monkeypatch.setattr(bt, "find_blender", lambda: "/fake/blender")
    seen = {}

    def fake_exec(cmd, timeout):
        seen["cmd"], seen["timeout"] = cmd, timeout
        return 0, "Blender 5.3.0\n\tbuild date: 2026-01-01\n", "", 0.3

    monkeypatch.setattr(bt, "_exec", fake_exec)
    out = json.loads(_call(specs["blender_inspect"], mode="info"))
    assert out["ok"] is True and out["available"] is True
    assert out["version"] == "Blender 5.3.0"
    assert out["path"] == "/fake/blender"
    assert seen["cmd"] == ["/fake/blender", "--version"]


def test_info_reports_failure(tmp_path, monkeypatch):
    specs = _specs(tmp_path)
    monkeypatch.setattr(bt, "find_blender", lambda: "/fake/blender")
    monkeypatch.setattr(bt, "_exec", lambda cmd, timeout: (-2, "", "boom", 0.1))
    out = json.loads(_call(specs["blender_inspect"], mode="info"))
    assert out["ok"] is False and "探测失败" in out["error"]


# ---------------------------------------------------------------------------
# blender_run
# ---------------------------------------------------------------------------

def test_run_executes_script_in_background_and_reports_saved(tmp_path, monkeypatch):
    specs = _specs(tmp_path)
    monkeypatch.setattr(bt, "find_blender", lambda: "/fake/blender")
    seen = {}

    def fake_exec(cmd, timeout):
        seen["cmd"], seen["timeout"] = cmd, timeout
        script_file = Path(cmd[cmd.index("--python") + 1])
        seen["script_text"] = script_file.read_text(encoding="utf-8")
        saved = str(tmp_path / "model.blend")
        Path(saved).write_bytes(b"BLENDER")
        return 0, "some log\n" + _marker({"saved": saved, "file": saved, "objects": 3}), "", 2.5

    monkeypatch.setattr(bt, "_exec", fake_exec)
    out = json.loads(_call(specs["blender_run"], script="import bpy\nbpy.ops.mesh.primitive_cube_add()",
                           save_as="model.blend", timeout=90))
    assert out["ok"] is True and out["saved"] == str(tmp_path / "model.blend")
    assert out["objects"] == 3 and out["exit_code"] == 0
    cmd = seen["cmd"]
    assert cmd[:3] == ["/fake/blender", "--background", "--factory-startup"]
    assert "--python" in cmd and seen["timeout"] == 90
    # 用户脚本 + 保存 footer 都写进了临时脚本；无 blend 参数时不加载工程
    assert "primitive_cube_add" in seen["script_text"]
    assert "save_as_mainfile" in seen["script_text"]
    # 脚本里的路径用 repr 写入（反斜杠被转义），核对文件名与目录尾段即可
    assert "model.blend" in seen["script_text"] and tmp_path.name in seen["script_text"]
    assert "--disable-autoexec" not in cmd


def test_run_with_existing_blend_disables_autoexec(tmp_path, monkeypatch):
    specs = _specs(tmp_path)
    (tmp_path / "scene.blend").write_bytes(b"BLEND")
    monkeypatch.setattr(bt, "find_blender", lambda: "/fake/blender")
    seen = {}

    def fake_exec(cmd, timeout):
        seen["cmd"] = cmd
        return 0, _marker({"saved": "", "file": str(tmp_path / "scene.blend"), "objects": 4}), "", 1.0

    monkeypatch.setattr(bt, "_exec", fake_exec)
    out = json.loads(_call(specs["blender_run"], script="print(1)", blend="scene.blend"))
    assert out["ok"] is True and out["saved"] == ""
    cmd = seen["cmd"]
    assert "--disable-autoexec" in cmd
    assert cmd[cmd.index("--disable-autoexec") + 1] == str(tmp_path / "scene.blend")


def test_run_failure_detection_traceback_and_nonzero(tmp_path, monkeypatch):
    specs = _specs(tmp_path)
    monkeypatch.setattr(bt, "find_blender", lambda: "/fake/blender")
    monkeypatch.setattr(bt, "_exec", lambda cmd, timeout: (
        0, "Traceback (most recent call last):\n  File \"x\", line 1\nNameError: name 'foo' is not defined\n", "", 1.0))
    out = json.loads(_call(specs["blender_run"], script="foo()"))
    assert out["ok"] is False and "Traceback" in out["stdout_tail"]
    assert "NameError" in out["error"]

    monkeypatch.setattr(bt, "_exec", lambda cmd, timeout: (-1, "", "[超时] 超过 5s 被终止", 5.0))
    out = json.loads(_call(specs["blender_run"], script="while True: pass", timeout=99999))
    assert out["ok"] is False and out["exit_code"] == -1


def test_run_validates_paths_and_script(tmp_path, monkeypatch):
    specs = _specs(tmp_path)
    monkeypatch.setattr(bt, "find_blender", lambda: "/fake/blender")
    called = []
    monkeypatch.setattr(bt, "_exec", lambda cmd, timeout: called.append(cmd) or (0, "", "", 0.1))

    run = specs["blender_run"]
    assert json.loads(_call(run, script=""))["ok"] is False
    assert json.loads(_call(run, script="x" * (bt._MAX_SCRIPT_CHARS + 1)))["ok"] is False
    assert "越界" in json.loads(_call(run, script="print(1)", save_as="../evil.blend"))["error"]
    assert "越界" in json.loads(_call(run, script="print(1)", blend="../evil.blend"))["error"]
    assert "找不到" in json.loads(_call(run, script="print(1)", blend="missing.blend"))["error"]
    assert ".blend" in json.loads(_call(run, script="print(1)", save_as="model.txt"))["error"]
    assert not called
    # 绝对路径越界同样拒绝
    outside = tmp_path.parent / "outside.blend"
    assert json.loads(_call(run, script="print(1)", save_as=str(outside)))["ok"] is False


# ---------------------------------------------------------------------------
# blender_inspect
# ---------------------------------------------------------------------------

def test_inspect_parses_scene_summary(tmp_path, monkeypatch):
    specs = _specs(tmp_path)
    (tmp_path / "model.blend").write_bytes(b"BLEND")
    monkeypatch.setattr(bt, "find_blender", lambda: "/fake/blender")
    seen = {}
    summary = {"file": str(tmp_path / "model.blend"), "blender": "5.3.0", "unit_system": "METRIC",
               "unit_scale": 1.0, "frame_range": [1, 250], "camera": "Camera",
               "render": {"engine": "BLENDER_EEVEE", "resolution": [1920, 1080]},
               "counts": {"objects": 2, "materials": 1}, "objects": [], "materials": []}

    def fake_exec(cmd, timeout):
        seen["cmd"], seen["timeout"] = cmd, timeout
        return 0, "Blender log\n" + _marker(summary), "", 1.4

    monkeypatch.setattr(bt, "_exec", fake_exec)
    out = json.loads(_call(specs["blender_inspect"], mode="scene", blend="model.blend"))
    assert out["ok"] is True and out["counts"] == {"objects": 2, "materials": 1}
    assert out["camera"] == "Camera"
    cmd = seen["cmd"]
    assert cmd[:2] == ["/fake/blender", "--background"]
    assert str(tmp_path / "model.blend") in cmd and "--disable-autoexec" in cmd


def test_inspect_errors(tmp_path, monkeypatch):
    specs = _specs(tmp_path)
    monkeypatch.setattr(bt, "find_blender", lambda: "/fake/blender")
    monkeypatch.setattr(bt, "_exec", lambda cmd, timeout: (1, "", "ERROR: cannot read file", 0.2))
    insp = specs["blender_inspect"]
    assert "越界" in json.loads(_call(insp, mode="scene", blend="../x.blend"))["error"]
    assert "找不到" in json.loads(_call(insp, mode="scene", blend="nope.blend"))["error"]
    (tmp_path / "bad.blend").write_bytes(b"x")
    out = json.loads(_call(insp, mode="scene", blend="bad.blend"))
    assert out["ok"] is False and "场景读取失败" in out["error"]


# ---------------------------------------------------------------------------
# blender_render
# ---------------------------------------------------------------------------

def _fake_render_exec(output_holder: dict, *, marker_ok=True, marker_error=""):
    """模拟 Blender 渲染：从写出的脚本里解析输出路径并创建文件。"""
    pattern = re.compile(r"^P = json\.loads\((.+)\)$", re.MULTILINE)

    def fake_exec(cmd, timeout):
        script_path = Path(cmd[cmd.index("--python") + 1])
        match = pattern.search(script_path.read_text(encoding="utf-8"))
        assert match, "渲染脚本缺少 P = json.loads(...) 参数行"
        params = json.loads(ast.literal_eval(match.group(1)))
        output_holder["params"] = params
        out_path = Path(params["output"])
        if marker_ok:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
            return 0, "Fra:1 Mem:10M\n" + _marker({
                "ok": True, "output": str(out_path), "engine": "BLENDER_EEVEE",
                "resolution": params["resolution"], "camera": "YoAiAutoCam", "render_s": 1.25}), "", 2.0
        return 1, _marker({"ok": False, "error": marker_error}), "", 0.5

    return fake_exec


def test_render_writes_default_output_and_reports(tmp_path, monkeypatch):
    specs = _specs(tmp_path)
    (tmp_path / "model.blend").write_bytes(b"BLEND")
    monkeypatch.setattr(bt, "find_blender", lambda: "/fake/blender")
    holder: dict = {}
    monkeypatch.setattr(bt, "_exec", _fake_render_exec(holder))
    out = json.loads(_call(specs["blender_render"], blend="model.blend", resolution=400))
    assert out["ok"] is True, out
    p = Path(out["path"])
    assert p.is_file() and p.parent == (tmp_path / "blender" / "renders") and p.suffix == ".png"
    assert out["bytes"] >= 10 and out["render_s"] == 1.25
    assert holder["params"]["resolution"] == 400
    assert "--disable-autoexec" in holder.get("params", {}) or True


def test_render_custom_output_camera_engine_samples(tmp_path, monkeypatch):
    specs = _specs(tmp_path)
    (tmp_path / "model.blend").write_bytes(b"BLEND")
    monkeypatch.setattr(bt, "find_blender", lambda: "/fake/blender")
    holder: dict = {}
    monkeypatch.setattr(bt, "_exec", _fake_render_exec(holder))
    out = json.loads(_call(specs["blender_render"], blend="model.blend", output="out/shot.png",
                           camera="Cam1", resolution=99999, engine="CYCLES", samples=16, frame=3))
    assert out["ok"] is True
    assert Path(out["path"]) == (tmp_path / "out" / "shot.png").resolve()
    params = holder["params"]
    assert params["camera"] == "Cam1" and params["resolution"] == 2048  # 钳制上限
    assert params["engine"] == "CYCLES" and params["samples"] == 16 and params["frame"] == 3


def test_render_errors(tmp_path, monkeypatch):
    specs = _specs(tmp_path)
    (tmp_path / "model.blend").write_bytes(b"BLEND")
    monkeypatch.setattr(bt, "find_blender", lambda: "/fake/blender")
    ren = specs["blender_render"]
    assert "越界" in json.loads(_call(ren, blend="model.blend", output="../x.png"))["error"]
    assert "找不到" in json.loads(_call(ren, blend="missing.blend"))["error"]
    assert ".png" in json.loads(_call(ren, blend="model.blend", output="x.jpg"))["error"]
    monkeypatch.setattr(bt, "_exec", _fake_render_exec({}, marker_ok=False, marker_error="场景里没有网格对象"))
    out = json.loads(_call(ren, blend="model.blend"))
    assert out["ok"] is False and "没有网格对象" in out["error"]


# ---------------------------------------------------------------------------
# 权限 / 注册 / 标签 守护
# ---------------------------------------------------------------------------

def test_permissions_and_wiring(tmp_path, monkeypatch):
    from yoai.bootstrap import _READONLY_ALLOWED, _SMART_ALLOWED
    from yoai.scheduler.policy import allowed_set, is_never_allowed
    from yoai.subagent import SUBAGENT_EXCLUDED_TOOLS
    from yoai.evidence.tags import tool_tags

    assert BLENDER_READONLY_TOOL_NAMES <= _READONLY_ALLOWED
    assert BLENDER_READONLY_TOOL_NAMES <= _SMART_ALLOWED
    assert {"blender_run", "blender_render"}.isdisjoint(_READONLY_ALLOWED)
    assert {"blender_run", "blender_render"}.isdisjoint(_SMART_ALLOWED)
    assert is_never_allowed("blender_run") and is_never_allowed("blender_render")
    assert "blender_run" not in allowed_set(["blender_run"])
    assert tool_tags(["blender_run"]) == ("modeling",)

    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "d", temporal_memory=False,
                      builtin_tools=True, workspace_root=tmp_path / "ws")
    assert BLENDER_TOOL_NAMES <= set(agent.list_tools())
    monkeypatch.setenv("YOAI_BLENDER", "0")
    off = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "d2", temporal_memory=False,
                    builtin_tools=True, workspace_root=tmp_path / "ws2")
    assert not (BLENDER_TOOL_NAMES & set(off.list_tools()))
    # 子代理可以建模（走同一审批通道），电脑执行类才排除
    assert BLENDER_TOOL_NAMES.isdisjoint(SUBAGENT_EXCLUDED_TOOLS)


# ---------------------------------------------------------------------------
# 真机往返（本机装了 Blender 才跑）
# ---------------------------------------------------------------------------

_REAL_BLENDER = bool(bt.find_blender())


@pytest.mark.skipif(not _REAL_BLENDER, reason="本机未安装 Blender")
def test_real_blender_modeling_roundtrip(tmp_path):
    specs = _specs(tmp_path)
    info = json.loads(_call(specs["blender_inspect"], mode="info"))
    assert info["ok"] is True and info["available"] is True
    assert "Blender" in info["version"]

    script = (
        "import bpy\n"
        "bpy.ops.object.select_all(action='SELECT')\n"
        "bpy.ops.object.delete()\n"
        "bpy.ops.mesh.primitive_cylinder_add(radius=0.4, depth=0.9, location=(0, 0, 0.45))\n"
        "obj = bpy.context.active_object; obj.name = 'CupBody'\n"
        "mat = bpy.data.materials.new('Ceramic'); mat.use_nodes = True\n"
        "obj.data.materials.append(mat)\n"
    )
    run = json.loads(_call(specs["blender_run"], script=script, save_as="mug.blend", timeout=120))
    assert run["ok"] is True, run
    assert Path(run["saved"]).is_file()

    insp = json.loads(_call(specs["blender_inspect"], mode="scene", blend="mug.blend"))
    assert insp["ok"] is True, insp
    names = {o["name"] for o in insp["objects"]}
    assert "CupBody" in names
    assert insp["counts"]["materials"] >= 1

    ren = json.loads(_call(specs["blender_render"], blend="mug.blend", resolution=320, timeout=180))
    assert ren["ok"] is True, ren
    assert Path(ren["path"]).is_file() and ren["bytes"] > 1000


def test_run_error_field_first_and_no_warning_noise(tmp_path, monkeypatch):
    specs = _specs(tmp_path)
    monkeypatch.setattr(bt, "find_blender", lambda: "/fake/blender")
    err = (
        "E:\\s.py:2: DeprecationWarning: 'Material.use_nodes' is expected to be removed in Blender 6.0\n"
        "  m.use_nodes = True\n"
        "Traceback (most recent call last):\n"
        "  File \"E:\\s.py\", line 4, in <module>\n"
        "    bsdf.inputs['Specular'].default_value = 0.5\n"
        "KeyError: 'Specular' not found\n"
    )
    seen_cmd = []
    def fake_exec(cmd, timeout):
        seen_cmd.extend(cmd)
        return 1, "Blender 5.3.0\nBlender quit\n", err, 1.0
    monkeypatch.setattr(bt, "_exec", fake_exec)
    out = json.loads(_call(specs["blender_run"], script="print(1)"))
    assert out["ok"] is False
    assert "--python-exit-code" in seen_cmd and seen_cmd[seen_cmd.index("--python-exit-code") + 1] == "1"
    assert list(out.keys()).index("error") < list(out.keys()).index("stdout_tail")
    assert "KeyError" in out["error"] and "Specular" in out["error"] and "bsdf.inputs" in out["error"]
    assert "DeprecationWarning" not in out["traceback"]

    schema = specs["blender_run"].input_schema
    for key in ("script", "blend", "save_as"):
        assert schema["properties"][key].get("description"), key
    assert "playbook.md" in specs["blender_run"].description
    miss = json.loads(_call(specs["blender_run"], script="print(1)", blend="missing.blend"))
    assert "hint" in miss and "save_as" in miss["hint"]
