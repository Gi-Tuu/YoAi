"""电脑操作工具底座测试（2026-12-16）：坐标换算、感知、键鼠事件、批处理、急停与权限。

策略：真实动键鼠的测试一律把 ``_send_inputs`` 替换成记录器（绝不真点/真敲用户桌面），
光标移动目标取当前光标所在坐标（SetCursorPos 原地不动）；只有截屏/窗口枚举/信息查询是真机只读调用，
非 Windows 上对应测试跳过。"""
from __future__ import annotations

import asyncio
import inspect
import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai import computer_tools as ct  # noqa: E402
from yoai.computer_tools import (  # noqa: E402
    COMPUTER_ACTION_TOOL_NAMES,
    COMPUTER_READONLY_TOOL_NAMES,
    COMPUTER_TOOL_NAMES,
    computer_tool_specs,
    normalize_point,
)

WINDOWS = ct.IS_WINDOWS
win_only = pytest.mark.skipif(not WINDOWS, reason="电脑操作实操仅 Windows")


def _call(spec, **kw):
    result = spec.handler(**kw)
    if inspect.isawaitable(result):
        return asyncio.run(result)
    return result


@pytest.fixture(autouse=True)
def _isolate(tmp_path):
    """每个测试独立输出目录 + 清急停 + 清截图基准，避免互相串。"""
    old_state = dict(ct._STATE)
    ct.set_output_dir(tmp_path / "computer")
    ct.reset_estop()
    ct.set_last_capture(None)
    yield
    ct._STATE.clear()
    ct._STATE.update(old_state)


# ---------------------------------------------------------------------------
# 纯逻辑 / 跨平台
# ---------------------------------------------------------------------------

def test_tool_names_and_specs(tmp_path):
    specs = computer_tool_specs(tmp_path)
    names = {s.name for s in specs}
    assert names == set(COMPUTER_TOOL_NAMES)
    assert COMPUTER_READONLY_TOOL_NAMES.isdisjoint(COMPUTER_ACTION_TOOL_NAMES)
    assert COMPUTER_READONLY_TOOL_NAMES | COMPUTER_ACTION_TOOL_NAMES == COMPUTER_TOOL_NAMES
    # 每个工具都有中文说明与 JSON schema
    for s in specs:
        assert s.description and s.input_schema.get("type") == "object"


def test_normalize_point_maps_0_1000_to_screen_rect():
    cap = {"left": 100, "top": 50, "width": 2000, "height": 1000}
    assert normalize_point(0, 0, cap) == (100, 50)
    assert normalize_point(500, 500, cap) == (1100, 550)
    assert normalize_point(1000, 1000, cap) == (2100, 1050)
    assert normalize_point(250, 750, cap) == (600, 800)
    # 越界钳制到 0..1000
    assert normalize_point(-50, 1200, cap) == (100, 1050)
    # 负数原点（多屏虚拟桌面左侧副屏）
    cap2 = {"left": -1920, "top": 0, "width": 1920, "height": 1080}
    assert normalize_point(0, 0, cap2) == (-1920, 0)
    assert normalize_point(1000, 1000, cap2) == (0, 1080)


def test_resolve_point_requires_capture_only_for_norm():
    with pytest.raises(ValueError):
        ct._resolve_point(500, 500, "norm")
    # 屏幕像素坐标不需要截图基准
    assert ct._resolve_point(123, 456, "screen") == (123, 456)
    ct.set_last_capture({"left": 10, "top": 20, "width": 1000, "height": 500})
    assert ct._resolve_point(500, 1000, "norm") == (510, 520)
    with pytest.raises(ValueError):
        ct._resolve_point(1, 1, "bogus")


def test_norm_coords_reject_stale_capture(monkeypatch):
    """截图基准过期后 norm 坐标报错要求重新截屏；screen 像素坐标与新鲜截图不受影响。"""
    ct.set_last_capture({"left": 0, "top": 0, "width": 1000, "height": 500,
                         "captured_at": time.time() - 301})
    with pytest.raises(ValueError) as ei:
        ct._resolve_point(500, 500, "norm")
    assert "300" in str(ei.value) or "时效" in str(ei.value)
    assert ct._resolve_point(10, 20, "screen") == (10, 20)
    # 环境变量可放大时效
    monkeypatch.setenv("YOAI_CAPTURE_MAX_AGE_S", "1000")
    assert ct._resolve_point(500, 500, "norm") == (500, 250)
    monkeypatch.delenv("YOAI_CAPTURE_MAX_AGE_S")
    # 重新注入新截图（缺 captured_at 按当前时间计）后恢复可用
    ct.set_last_capture({"left": 0, "top": 0, "width": 1000, "height": 500})
    assert ct._resolve_point(500, 500, "norm") == (500, 250)


def test_platform_guard_returns_honest_error(monkeypatch):
    monkeypatch.setattr(ct, "IS_WINDOWS", False)
    for fn in (ct.screen_info, ct.window_list, ct.desktop_tree,
               lambda: ct.screen_capture(), lambda: ct.mouse_action("move"),
               lambda: ct.key_action("press", keys="enter"),
               lambda: ct.window_action("activate"), lambda: ct.computer_batch("[]")):
        out = json.loads(fn())
        assert out["ok"] is False and out["available"] is False


def test_collect_uia_nodes_duck_typed_bfs_and_limit():
    rect = type("R", (), {"left": 10, "top": 20, "right": 110, "bottom": 70})()

    class Node:
        def __init__(self, name, ctype, children=()):
            self.Name = name
            self.ControlTypeName = ctype
            self.BoundingRectangle = rect
            self.IsEnabled = True
            self._children = list(children)

        def GetChildren(self):
            return self._children

    leaf = [Node(f"项{i}", "ListItemControl") for i in range(5)]
    button = Node("开始", "ButtonControl")
    edit = Node("", "EditControl")
    root = Node("主窗口", "WindowControl", [button, edit, *leaf])
    nodes = ct._collect_uia_nodes(root, max_elements=4)
    assert len(nodes) == 4
    assert nodes[0] == {"type": "WindowControl", "name": "主窗口",
                        "rect": {"left": 10, "top": 20, "width": 100, "height": 50}, "enabled": True}
    assert [n["name"] for n in nodes[1:]] == ["开始", "", "项0"]
    # 无名称的普通面板不进结果，但 EditControl 这类可交互控件保留
    assert nodes[2]["type"] == "EditControl"


@win_only
def test_desktop_tree_unavailable_reports_honestly(monkeypatch):
    monkeypatch.setitem(sys.modules, "uiautomation", None)
    out = json.loads(ct.desktop_tree())
    assert out["ok"] is False and out["available"] is False
    assert "uiautomation" in out["reason"] and "fallback" in out


# ---------------------------------------------------------------------------
# 真机只读感知
# ---------------------------------------------------------------------------

@win_only
def test_screen_info_reports_monitors_foreground_cursor():
    out = json.loads(ct.screen_info())
    assert out["ok"] is True
    assert out["monitors"] and all(m["width"] > 0 and m["height"] > 0 for m in out["monitors"])
    assert out["monitors"][0]["is_primary"] is True
    assert out["virtual_screen"]["width"] > 0
    assert isinstance(out["cursor"]["x"], int) and isinstance(out["cursor"]["y"], int)
    assert "title" in out["foreground_window"]


@win_only
def test_window_list_returns_visible_windows():
    out = json.loads(ct.window_list(limit=10))
    assert out["ok"] is True and out["count"] <= 10
    for w in out["windows"]:
        assert w["handle"] > 0 and w["title"]
        assert {"left", "top", "width", "height"} <= set(w["rect"])
    assert all("error" not in json.loads(ct.window_list(limit=0)) for _ in [0])


@win_only
def test_screen_capture_writes_png_and_sets_baseline(tmp_path):
    from PIL import Image

    out = json.loads(ct.screen_capture(monitor=0, scale=0.2, grid=True))
    assert out["ok"] is True, out
    png = Path(out["path"])
    assert png.is_file() and png.suffix == ".png"
    with Image.open(png) as im:
        assert im.size == (out["image_width"], out["image_height"])
        assert im.size == (int(out["width"] * 0.2), int(out["height"] * 0.2))
        # 网格用红色线：画面里应存在明显偏红的像素
        rgb = im.convert("RGB")
        reddish = 0
        for y in range(0, rgb.size[1], 2):
            for x in range(0, rgb.size[0], 2):
                r, g, b = rgb.getpixel((x, y))
                if r > 180 and g < 90 and b < 90:
                    reddish += 1
        assert reddish > 50
    cap = ct.last_capture()
    assert cap and cap["path"] == str(png)
    assert cap["width"] == out["width"] and cap["left"] == out["left"]
    audit = (tmp_path / "computer" / "audit.jsonl").read_text(encoding="utf-8")
    assert "screen_capture" in audit
    # 非法显示器编号如实报错
    bad = json.loads(ct.screen_capture(monitor=99))
    assert bad["ok"] is False


# ---------------------------------------------------------------------------
# 输入事件（替换 _send_inputs，不真动用户桌面）
# ---------------------------------------------------------------------------

class _Recorder:
    def __init__(self):
        self.batches: list[list] = []

    def __call__(self, inputs):
        self.batches.append(list(inputs))

    @property
    def flat(self):
        return [i for b in self.batches for i in b]


def _cursor_xy():
    info = json.loads(ct.screen_info())
    return info["cursor"]["x"], info["cursor"]["y"]


@win_only
def test_mouse_click_double_scroll_events(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(ct, "_send_inputs", rec)
    cx, cy = _cursor_xy()

    out = json.loads(ct.mouse_action("click", cx, cy, coord="screen"))
    assert out["ok"] is True and out["action"] == "click"
    assert [i.u.mi.dwFlags for i in rec.flat] == [
        ct._MOUSEEVENTF_LEFTDOWN, ct._MOUSEEVENTF_LEFTUP]

    rec.batches.clear()
    out = json.loads(ct.mouse_action("double_click", cx, cy, coord="screen"))
    assert out["ok"] is True and out["clicks"] == 2
    assert len(rec.flat) == 4

    rec.batches.clear()
    out = json.loads(ct.mouse_action("right_click", cx, cy, coord="screen"))
    assert out["ok"] is True
    assert [i.u.mi.dwFlags for i in rec.flat] == [
        ct._MOUSEEVENTF_RIGHTDOWN, ct._MOUSEEVENTF_RIGHTUP]

    rec.batches.clear()
    out = json.loads(ct.mouse_action("scroll", amount=2, coord="screen"))
    assert out["ok"] is True
    assert len(rec.flat) == 1 and rec.flat[0].u.mi.dwFlags == ct._MOUSEEVENTF_WHEEL
    assert rec.flat[0].u.mi.mouseData == 240

    rec.batches.clear()
    out = json.loads(ct.mouse_action("drag", cx, cy, x2=cx, y2=cy, coord="screen"))
    assert out["ok"] is True and out["to"] == [cx, cy]
    assert [i.u.mi.dwFlags for i in rec.flat] == [
        ct._MOUSEEVENTF_LEFTDOWN, ct._MOUSEEVENTF_LEFTUP]

    assert json.loads(ct.mouse_action("jump"))["ok"] is False
    assert json.loads(ct.mouse_action("scroll", amount=0))["ok"] is False
    assert json.loads(ct.mouse_action("click", button="side"))["ok"] is False
    # 没有截图基准时 norm 坐标被拒
    bad = json.loads(ct.mouse_action("click", 500, 500, coord="norm"))
    assert bad["ok"] is False and "截图" in bad["error"]


@win_only
def test_key_type_unicode_and_press_combo(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(ct, "_send_inputs", rec)

    out = json.loads(ct.key_action("type", text="你好A"))
    assert out["ok"] is True and out["chars"] == 3
    flat = rec.flat
    assert len(flat) == 6  # 每字符 down+up
    units = [i.u.ki.wScan for i, _ in [(flat[k], flat[k + 1]) for k in range(0, 6, 2)]]
    raw = "你好A".encode("utf-16-le")
    assert units == [raw[k] | (raw[k + 1] << 8) for k in range(0, len(raw), 2)]
    assert flat[0].u.ki.dwFlags == ct._KEYEVENTF_UNICODE
    assert flat[1].u.ki.dwFlags == ct._KEYEVENTF_UNICODE | ct._KEYEVENTF_KEYUP
    assert all(i.type == ct._INPUT_KEYBOARD for i in flat)

    rec.batches.clear()
    out = json.loads(ct.key_action("press", keys="ctrl+s"))
    assert out["ok"] is True and out["vks"] == [0x11, 0x53]
    flat = rec.flat
    assert [(i.u.ki.wVk, i.u.ki.dwFlags) for i in flat] == [
        (0x11, 0), (0x53, 0), (0x53, ct._KEYEVENTF_KEYUP), (0x11, ct._KEYEVENTF_KEYUP)]

    rec.batches.clear()
    out = json.loads(ct.key_action("press", keys="ctrl+alt+q"))
    assert out["ok"] is True and out["vks"] == [0x11, 0x12, 0x51]
    assert all(i.u.ki.dwFlags & ct._KEYEVENTF_EXTENDEDKEY == 0 for i in rec.flat
               if i.u.ki.dwFlags & ct._KEYEVENTF_EXTENDEDKEY)

    assert json.loads(ct.key_action("type", text=""))["ok"] is False
    assert json.loads(ct.key_action("type", text="x" * 3001))["ok"] is False
    assert json.loads(ct.key_action("press", keys="nope+x"))["ok"] is False
    assert json.loads(ct.key_action("press", keys=""))["ok"] is False
    assert json.loads(ct.key_action("explode"))["ok"] is False


@win_only
def test_key_press_extended_key_flag(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(ct, "_send_inputs", rec)
    out = json.loads(ct.key_action("press", keys="alt+left"))
    assert out["ok"] is True
    flags = [(i.u.ki.wVk, i.u.ki.dwFlags) for i in rec.flat]
    assert flags[0] == (0x12, 0)
    assert flags[1] == (0x25, ct._KEYEVENTF_EXTENDEDKEY)
    assert flags[2] == (0x25, ct._KEYEVENTF_EXTENDEDKEY | ct._KEYEVENTF_KEYUP)


@win_only
def test_emergency_stop_blocks_everything(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(ct, "_send_inputs", rec)
    ct.emergency_stop("test")
    assert ct.is_estopped()
    assert json.loads(ct.mouse_action("move", 1, 1, coord="screen"))["ok"] is False
    assert json.loads(ct.key_action("press", keys="enter"))["ok"] is False
    assert json.loads(ct.window_action("activate", handle=1))["ok"] is False
    out = json.loads(ct.computer_batch(json.dumps([{"tool": "press", "keys": "enter"}])))
    assert out["ok"] is False and out["executed"] == 0
    assert not rec.flat
    ct.reset_estop()
    assert not ct.is_estopped()


@win_only
def test_batch_runs_steps_in_order_and_stops_on_failure(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(ct, "_send_inputs", rec)
    cx, cy = _cursor_xy()
    steps = [
        {"tool": "wait", "seconds": 0.01},
        {"tool": "click", "x": cx, "y": cy, "coord": "screen"},
        {"tool": "type", "text": "ok"},
        {"tool": "press", "keys": "enter"},
    ]
    out = json.loads(ct.computer_batch(json.dumps(steps)))
    assert out["ok"] is True and out["executed"] == 4 and out["total"] == 4
    assert [r["tool"] for r in out["results"]] == ["wait", "click", "type", "press"]
    # click 2 个事件 + type "ok" 4 个事件 + enter 2 个事件
    assert len(rec.flat) == 8

    rec.batches.clear()
    bad = json.loads(ct.computer_batch(json.dumps([
        {"tool": "press", "keys": "enter"}, {"tool": "dance"}, {"tool": "press", "keys": "enter"}])))
    assert bad["ok"] is False and bad["executed"] == 2 and len(bad["results"]) == 2
    assert "未知批处理步骤" in bad["results"][-1]["error"]

    assert json.loads(ct.computer_batch("not json"))["ok"] is False
    assert json.loads(ct.computer_batch("[]"))["ok"] is False
    too_many = [{"tool": "wait", "seconds": 0}] * 31
    assert json.loads(ct.computer_batch(json.dumps(too_many)))["ok"] is False


@win_only
def test_window_action_activate_current_foreground_and_errors():
    info = json.loads(ct.screen_info())
    fg = info["foreground_window"]
    if fg.get("handle"):
        out = json.loads(ct.window_action("activate", handle=fg["handle"]))
        assert out["ok"] is True, out
        assert out["window"]["handle"] == fg["handle"]
    assert json.loads(ct.window_action("activate", title_contains="绝不可能存在的窗口标题xyz"))["ok"] is False
    assert json.loads(ct.window_action("explode", handle=1))["ok"] is False


@win_only
def test_audit_log_written_for_actions(monkeypatch, tmp_path):
    monkeypatch.setattr(ct, "_send_inputs", _Recorder())
    json.loads(ct.key_action("press", keys="enter"))
    lines = (tmp_path / "computer" / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[-1])
    assert rec["tool"] == "key_action" and rec["ok"] is True
    assert rec["args"]["keys"] == "enter"
    assert "ts" in rec and "foreground" in rec


def test_computer_inspect_routes_actions(monkeypatch):
    seen = {}
    monkeypatch.setattr(ct, "screen_info", lambda: json.dumps({"kind": "info"}))
    monkeypatch.setattr(ct, "screen_capture", lambda **kw: json.dumps({"kind": "capture", **kw}))
    monkeypatch.setattr(ct, "window_list", lambda limit=60: json.dumps({"kind": "windows", "limit": limit}))
    monkeypatch.setattr(ct, "desktop_tree", lambda max_elements=60: json.dumps({"kind": "tree", "max": max_elements}))
    assert json.loads(ct.computer_inspect())["kind"] == "info"
    got = json.loads(ct.computer_inspect(action="capture", monitor=1, scale=0.25, grid=False))
    assert got == {"kind": "capture", "monitor": 1, "scale": 0.25, "grid": False}
    assert json.loads(ct.computer_inspect(action="windows", limit=7))["limit"] == 7
    assert json.loads(ct.computer_inspect(action="tree", max_elements=9))["max"] == 9
    assert "action 只能是" in ct.computer_inspect(action="bogus")


def test_computer_action_routes_families(monkeypatch):
    monkeypatch.setattr(ct, "mouse_action", lambda act, **kw: json.dumps({"family": "mouse", "act": act, **kw}))
    monkeypatch.setattr(ct, "key_action", lambda act, **kw: json.dumps({"family": "key", "act": act, **kw}))
    monkeypatch.setattr(ct, "window_action", lambda act, **kw: json.dumps({"family": "window", "act": act, **kw}))
    got = json.loads(ct.computer_action("click", x=10, y=20, coord="screen"))
    assert got["family"] == "mouse" and got["act"] == "click" and got["coord"] == "screen"
    got = json.loads(ct.computer_action("scroll", amount=-3))
    assert got["family"] == "mouse" and got["amount"] == -3
    got = json.loads(ct.computer_action("type", text="你好"))
    assert got["family"] == "key" and got["act"] == "type" and got["text"] == "你好"
    got = json.loads(ct.computer_action("press", keys="ctrl+s"))
    assert got["family"] == "key" and got["keys"] == "ctrl+s"
    got = json.loads(ct.computer_action("activate", title_contains="记事本"))
    assert got["family"] == "window" and got["act"] == "activate"
    assert "未知 action" in ct.computer_action("bogus")


# ---------------------------------------------------------------------------
# 权限 / 注册 守护
# ---------------------------------------------------------------------------

def test_whitelists_cover_readonly_only_and_never_actions():
    from yoai.bootstrap import _READONLY_ALLOWED, _SMART_ALLOWED
    from yoai.scheduler.policy import allowed_set, is_never_allowed

    assert COMPUTER_READONLY_TOOL_NAMES <= _READONLY_ALLOWED
    assert COMPUTER_READONLY_TOOL_NAMES <= _SMART_ALLOWED
    assert COMPUTER_ACTION_TOOL_NAMES.isdisjoint(_READONLY_ALLOWED)
    assert COMPUTER_ACTION_TOOL_NAMES.isdisjoint(_SMART_ALLOWED)
    assert {"computer_inspect"} <= _READONLY_ALLOWED
    # 定时任务：执行类永不无人值守放行，即使被显式勾选
    for name in COMPUTER_ACTION_TOOL_NAMES:
        assert is_never_allowed(name)
        assert name not in allowed_set(list(COMPUTER_ACTION_TOOL_NAMES))


def test_agent_wiring_and_env_switch(tmp_path, monkeypatch):
    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel

    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "on", temporal_memory=False,
                      builtin_tools=True, workspace_root=tmp_path / "ws")
    assert COMPUTER_TOOL_NAMES <= set(agent.list_tools())

    monkeypatch.setenv("YOAI_COMPUTER", "0")
    off = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "off", temporal_memory=False,
                    builtin_tools=True, workspace_root=tmp_path / "ws2")
    assert not (COMPUTER_TOOL_NAMES & set(off.list_tools()))


def test_subagent_excludes_computer_action_tools():
    from yoai.subagent import SUBAGENT_EXCLUDED_TOOLS
    assert COMPUTER_ACTION_TOOL_NAMES <= SUBAGENT_EXCLUDED_TOOLS
    assert COMPUTER_READONLY_TOOL_NAMES.isdisjoint(SUBAGENT_EXCLUDED_TOOLS)


def test_evidence_tags_for_computer_tools():
    from yoai.evidence.tags import tool_tags
    assert tool_tags(["computer_inspect", "mouse_action"]) == ("computer",)
    assert tool_tags(["blender_run"]) == ("modeling",)
    from yoai.evidence.classify import taxonomy
    from yoai.evolution.fingerprint import fingerprint
    assert "computer" in taxonomy() and "modeling" in taxonomy()
    assert "computer" in fingerprint("用鼠标点开设置窗口").tags
    assert "modeling" in fingerprint("用 Blender 建模一个马克杯").tags
    assert "modeling" not in fingerprint("帮我看看这个模型网关配置").tags


def test_collect_uia_nodes_keeps_compact_unnamed_input_excludes_bg_pane():
    def mk_rect(l, t, r, b):
        return type("R", (), {"left": l, "top": t, "right": r, "bottom": b})()

    class Node:
        def __init__(self, name, ctype, rect, children=()):
            self.Name = name
            self.ControlTypeName = ctype
            self.BoundingRectangle = rect
            self.IsEnabled = True
            self._children = children

        def GetChildren(self):
            return self._children

    # 模拟真实 Tkinter 几何：窗口 562x476，背景 TkChild 540x420（占父约 85%），
    # 输入框 Entry 在 UIA 里是 274x48 无名 PaneControl，按钮 202x46，标签 ImageControl。
    entry = Node("", "PaneControl", mk_rect(224, 184, 498, 232))
    button = Node("", "ButtonControl", mk_rect(260, 285, 462, 331))
    bg_pane = Node("", "PaneControl", mk_rect(91, 105, 631, 525), [entry, button])
    root = Node("测试窗", "WindowControl", mk_rect(80, 60, 642, 536), [bg_pane])

    nodes = ct._collect_uia_nodes(root, 20)
    types = [n["type"] for n in nodes]
    # 背景大 Pane 不收录；274x48 无名输入框被识别为 EditControl 且中心落在 (361, 208)
    assert "PaneControl" not in types
    edits = [n for n in nodes if n["type"] == "EditControl"]
    assert len(edits) == 1
    assert edits[0]["rect"]["left"] == 224 and edits[0]["rect"]["width"] == 274
    # 不成比例/极窄细长的普通面板即使面积小也不冒充输入框
    thin_pane = Node("", "PaneControl", mk_rect(100, 100, 140, 240))
    nodes2 = ct._collect_uia_nodes(Node("窗", "WindowControl", mk_rect(80, 60, 642, 536), [thin_pane]), 20)
    assert all(n["type"] != "EditControl" for n in nodes2)
    # 横长但内部装有按钮子控件的 tk.Frame 容器不应误判为输入框
    frame = Node("", "PaneControl", mk_rect(120, 180, 532, 257), [button, button])
    nodes3 = ct._collect_uia_nodes(Node("窗", "WindowControl", mk_rect(80, 60, 642, 536), [frame]), 20)
    assert all(n["type"] != "EditControl" for n in nodes3)