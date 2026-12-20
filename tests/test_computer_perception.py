"""电脑操作感知升级测试：按任务选择实时/按需感知、本地画面指纹、元素引用、条件等待、动作后校验。"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai import computer_agent as ca  # noqa: E402
from yoai import computer_perception as cp  # noqa: E402
from yoai import computer_tools as ct  # noqa: E402
from yoai.computer_agent import computer_task  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    old_state = dict(ct._STATE)
    ct.set_output_dir(tmp_path / "computer")
    ct.reset_estop()
    ct.set_last_capture(None)
    ct.set_ref_resolver(None)
    ct._ACTION_HOOK = None
    ca.set_model_caller(None)
    ca._PAUSED = False
    ca._OVERLAY_STATE = {}
    ca._REF_STATE.clear()
    ca._REF_STATE.update({"fg_handle": 0, "refs": {}, "ts": 0.0})
    for k in ("YOAI_VISION_BASE_URL", "YOAI_VISION_API_KEY", "YOAI_VISION_MODEL", "YOAI_OVERLAY_DIR"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(ca, "_capture_signature", lambda: None)
    yield
    ca.set_model_caller(None)
    ct.set_ref_resolver(None)
    ca._REF_STATE.clear()
    ct._STATE.clear()
    ct._STATE.update(old_state)


# ---------------- 任务分类：省算力的入口 ----------------

def test_classify_task_decides_realtime_vs_ondemand():
    plain = ca.classify_task("在记事本写一段话并保存")
    assert plain["mode"] == "ondemand" and plain["source"] == "default"
    assert plain["needs_vision"] is False

    watch = ca.classify_task("盯着下载进度直到完成")
    assert watch["mode"] == "realtime" and watch["source"] == "keyword"
    assert "盯着" in watch["hits"]

    drag = ca.classify_task("把文件拖到回收站")
    assert drag["mode"] == "ondemand" and drag["needs_vision"] is True  # 拖拽需要视觉但不强制常驻

    forced = ca.classify_task("随便做点什么", "realtime")
    assert forced["mode"] == "realtime" and forced["source"] == "explicit"
    cheap = ca.classify_task("盯着进度条画图", "ondemand")
    assert cheap["mode"] == "ondemand" and cheap["source"] == "explicit" and cheap["needs_vision"] is True


def test_invalid_perception_arg_rejected():
    out = json.loads(computer_task("x", perception="turbo"))
    assert out["ok"] is False and "perception" in out["error"]


# ---------------- 本地画面指纹与稳定等待 ----------------

def test_frame_signature_and_diff():
    a = Image.new("L", (96, 54), 10)
    b = Image.new("L", (96, 54), 200)
    sa, sb = cp.frame_signature(a), cp.frame_signature(b)
    assert len(sa) == cp.DEFAULT_GRID[0] * cp.DEFAULT_GRID[1]
    same = cp.signature_diff(sa, sa)
    assert same["available"] is True and same["changed"] is False and same["changed_pct"] == 0.0
    diff = cp.signature_diff(sa, sb)
    assert diff["changed"] is True and diff["changed_pct"] == 1.0
    assert cp.signature_diff(None, sb)["available"] is False
    assert cp.signature_diff(sa, b"short")["available"] is False


def test_wait_for_stable_handles_changing_then_quiet_and_unavailable():
    seq = iter([b"\x0a" * 64, b"\x64" * 64, b"\xf0" * 64] + [b"\xf0" * 64] * 1000)
    res = cp.wait_for_stable(quiet_s=0.05, timeout_s=1.0, poll_s=0.01, sampler=lambda: next(seq))
    assert res["available"] is True and res["stable"] is True and res["changed"] is True
    assert res["samples"] >= 3

    unavail = cp.wait_for_stable(timeout_s=0.2, poll_s=0.01, sampler=lambda: None)
    assert unavail["available"] is False and unavail["stable"] is False


def test_screen_monitor_detects_change_and_stops():
    state = {"sig": b"\x00" * 64}

    def sampler():
        return state["sig"]

    mon = cp.ScreenMonitor(interval_s=0.03, sampler=sampler)
    mon.start()
    try:
        assert mon.running is True
        snap = mon.snapshot()
        assert snap["available"] is True and snap["revision"] == 0
        state["sig"] = b"\xff" * 64
        assert mon.wait_change(since_revision=snap["revision"], timeout_s=1.0) is True
        after = mon.snapshot()
        assert after["revision"] > snap["revision"] and after["changed_pct"] == 1.0
        assert mon.wait_stable(quiet_s=0.08, timeout_s=1.0) is True
    finally:
        mon.stop()
    assert mon.running is False

    bad = cp.ScreenMonitor(interval_s=0.02, sampler=lambda: None)
    bad.start()
    try:
        snap = bad.snapshot()
        assert snap["available"] is False and snap["errors"] >= 1
    finally:
        bad.stop()


# ---------------- computer_tools：ref 引用 + wait_until ----------------

def test_batch_click_by_ref_and_invalid_ref(monkeypatch):
    monkeypatch.setattr(ct, "IS_WINDOWS", True)   # 纯逻辑测试：动作本身已替换为记录器
    calls: list[tuple] = []

    def fake_mouse(action, x=0, y=0, x2=0, y2=0, button="left", clicks=1, amount=0, coord="norm"):
        calls.append((action, x, y, coord))
        return json.dumps({"ok": True, "action": action, "screen_xy": [x, y]})

    monkeypatch.setattr(ct, "mouse_action", fake_mouse)
    ct.set_ref_resolver(lambda ref: {"x": 321, "y": 654} if ref == "e3" else (_ for _ in ()).throw(ValueError("引用不存在")))
    out = json.loads(ct.computer_batch(json.dumps([
        {"tool": "click", "ref": "e3"},
        {"tool": "double_click", "ref": "e3", "coord": "norm"},
    ])))
    assert out["ok"] is True and out["executed"] == 2
    assert calls == [("click", 321, 654, "screen"), ("double_click", 321, 654, "screen")]

    bad = json.loads(ct.computer_batch(json.dumps([{"tool": "click", "ref": "e99"}])))
    assert bad["ok"] is False and bad["executed"] == 1 and "引用不存在" in bad["results"][0]["error"]
    assert len(calls) == 2

    ct.set_ref_resolver(None)
    no_resolver = json.loads(ct.computer_batch(json.dumps([{"tool": "click", "ref": "e1"}])))
    assert no_resolver["ok"] is False and "computer_task" in no_resolver["results"][0]["error"]


def test_wait_until_window_text_stable_and_degraded(monkeypatch):
    monkeypatch.setattr(ct, "IS_WINDOWS", True)   # 窗口/UIA/采样均已替换为假实现
    # window：第一次就找到
    monkeypatch.setattr(ct, "_find_window", lambda handle=0, title_contains="": 123 if title_contains == "保存" else 0)
    ok = json.loads(ct.computer_batch(json.dumps([
        {"tool": "wait_until", "condition": "window", "title": "保存", "timeout_s": 1}])))
    assert ok["ok"] is True and ok["results"][0]["satisfied"] is True

    # text：UIA 文本出现
    checklist = iter([False, False, True])
    monkeypatch.setattr(ct, "_uia_has_text", lambda needle, max_elements=120: next(checklist, True))
    txt = json.loads(ct.computer_batch(json.dumps([
        {"tool": "wait_until", "condition": "text", "text": "已完成", "timeout_s": 2}])))
    assert txt["ok"] is True and txt["results"][0]["satisfied"] is True

    # 超时如实失败
    monkeypatch.setattr(ct, "_find_window", lambda handle=0, title_contains="": 0)
    timed = json.loads(ct.computer_batch(json.dumps([
        {"tool": "wait_until", "condition": "window", "title": "永不出现", "timeout_s": 0.2}])))
    assert timed["ok"] is False and timed["results"][0]["satisfied"] is False and "waited_s" in timed["results"][0]

    # stable：有采样能力 → 等稳定；无采样能力 → 诚实降级但不算失败
    monkeypatch.setattr(cp, "wait_for_stable", lambda **kw: {"available": True, "stable": True, "samples": 4})
    st = json.loads(ct._wait_until_step({"condition": "stable", "quiet_s": 0.1, "timeout_s": 1})[1])
    assert st["ok"] is True and st["satisfied"] is True
    monkeypatch.setattr(cp, "wait_for_stable", lambda **kw: {"available": False, "stable": False, "samples": 1})
    deg = json.loads(ct._wait_until_step({"condition": "stable", "timeout_s": 1})[1])
    assert deg["ok"] is True and deg["degraded"] is True and deg["satisfied"] is False


# ---------------- 元素引用状态 ----------------

def test_observe_assigns_refs_and_resolve_validates_foreground_and_age(monkeypatch):
    monkeypatch.setattr(ct, "screen_info", lambda: json.dumps({
        "ok": True, "foreground_window": {
            "handle": 7, "title": "记事本", "process": "notepad.exe",
            "rect": {"left": 0, "top": 0, "width": 1000, "height": 700}}}))
    monkeypatch.setattr(ct, "screen_capture", lambda **kw: json.dumps(
        {"ok": True, "path": "x.png", "left": 0, "top": 0, "width": 1000, "height": 700}))
    monkeypatch.setattr(ct, "desktop_tree", lambda max_elements=60: json.dumps({
        "ok": True, "elements": [
            {"type": "ButtonControl", "name": "保存", "rect": {"left": 10, "top": 10, "width": 80, "height": 30}, "enabled": True},
        ]}))
    monkeypatch.setattr(ct, "IS_WINDOWS", True)
    text, meta = ca._observe("写点东西", 1)
    assert "[e1]" in text and "保存" in text
    assert meta["elements_sig"] and meta["fg_handle"] == 7
    assert ca._REF_STATE["refs"]["e1"]["x"] == 50 and ca._REF_STATE["refs"]["e1"]["y"] == 25

    monkeypatch.setattr(ca, "_current_foreground", lambda: {"handle": 7, "title": "记事本"})
    assert ca._resolve_ref("e1")["x"] == 50

    # 前台切走 → 引用失效
    monkeypatch.setattr(ca, "_current_foreground", lambda: {"handle": 8, "title": "别的窗口"})
    with pytest.raises(ValueError, match="前台窗口已变化"):
        ca._resolve_ref("e1")

    # 过期 → 失效
    monkeypatch.setattr(ca, "_current_foreground", lambda: {"handle": 7, "title": "记事本"})
    ca._REF_STATE["ts"] = time.time() - 999
    with pytest.raises(ValueError, match="过期"):
        ca._resolve_ref("e1")

    with pytest.raises(ValueError, match="不存在"):
        ca._resolve_ref("e404")


# ---------------- 闭环：按需省图 / 实时监视器 / 动作后校验升级 ----------------

def _patch_desktop(monkeypatch, shot_path: str | None = None):
    monkeypatch.setattr(ct, "IS_WINDOWS", True)
    monkeypatch.setattr(ct, "screen_info", lambda: json.dumps({
        "ok": True, "foreground_window": {
            "handle": 1, "title": "无标题 - 记事本", "process": "notepad.exe",
            "rect": {"left": 0, "top": 0, "width": 1000, "height": 700}}}))
    monkeypatch.setattr(ct, "screen_capture", lambda **kw: json.dumps(
        {"ok": True, "path": shot_path or "C:/tmp/cap.png", "left": 0, "top": 0,
         "width": 1000, "height": 700}))
    monkeypatch.setattr(ct, "desktop_tree", lambda max_elements=60: json.dumps({
        "ok": True, "elements": [
            {"type": "EditControl", "name": "文本编辑器", "rect": {"left": 10, "top": 10, "width": 600, "height": 300}, "enabled": True},
            {"type": "ButtonControl", "name": "保存", "rect": {"left": 700, "top": 10, "width": 80, "height": 30}, "enabled": True},
        ]}))


def _enable_vision(monkeypatch):
    monkeypatch.setenv("YOAI_VISION_BASE_URL", "https://example.com/v1")
    monkeypatch.setenv("YOAI_VISION_API_KEY", "k")
    monkeypatch.setenv("YOAI_VISION_MODEL", "vl")


def test_loop_ondemand_skips_image_when_tree_sufficient(monkeypatch, tmp_path):
    _patch_desktop(monkeypatch, str(tmp_path / "cap.png"))
    Image.new("RGB", (40, 30), (0, 255, 0)).save(tmp_path / "cap.png")
    _enable_vision(monkeypatch)
    monkeypatch.setattr(ct, "computer_batch", lambda steps: json.dumps(
        {"ok": True, "executed": 1, "total": 1, "results": []}))
    seen: list[dict] = []

    def model(messages):
        seen.append(messages[-1])
        return json.dumps({"thought": "完成", "actions": [], "done": True, "summary": "ok"})

    ca.set_model_caller(model)
    res = json.loads(computer_task("在记事本写一段话并保存", max_steps=2, time_limit_s=30))
    assert res["ok"] is True
    assert res["perception"]["mode"] == "ondemand" and res["perception"]["vision_attachments"] == 0
    assert isinstance(seen[0]["content"], str)  # 没附图，省 token
    assert "本轮无需看图" in seen[0]["content"]


def test_loop_realtime_mode_starts_monitor_and_reports(monkeypatch):
    _patch_desktop(monkeypatch)
    events: list[str] = []

    class FakeMonitor:
        interval_s = 0.08

        def __init__(self):
            self.rev = 0

        def start(self):
            events.append("start")

        def stop(self):
            events.append("stop")

        def wait_stable(self, quiet_s=0.25, timeout_s=1.0):
            return True

        def snapshot(self):
            return {"running": True, "available": True, "revision": self.rev,
                    "changed_pct": 0.125, "last_change_age_s": 0.2, "samples": 10, "errors": 0}

    fake = FakeMonitor()
    monkeypatch.setattr(ca, "_make_monitor", lambda interval_s=0.12: fake)
    monkeypatch.setattr(ct, "computer_batch", lambda steps: json.dumps(
        {"ok": True, "executed": 1, "total": 1, "results": []}))
    prompts: list[str] = []

    def model(messages):
        prompts.append(messages[-1]["content"] if isinstance(messages[-1]["content"], str) else messages[-1]["content"][0]["text"])
        if len(prompts) == 1:
            return json.dumps({"thought": "点", "actions": [{"tool": "click", "ref": "e2"}], "done": False})
        return json.dumps({"thought": "完成", "actions": [], "done": True, "summary": "ok"})

    ca.set_model_caller(model)
    res = json.loads(computer_task("盯着进度条直到完成", max_steps=3, time_limit_s=30))
    assert res["ok"] is True
    assert res["perception"]["mode"] == "realtime" and res["perception"]["monitor"] is True
    assert "monitor_interval_s" in res["perception"] and res["perception"]["monitor_interval_s"] == 0.08
    assert events == ["start", "stop"]
    assert "【实时感知】模式=realtime" in prompts[0] and "12.50%" in prompts[0]

    # 显式 ondemand：即使目标含实时关键词也不启动监视器
    events.clear()
    res2 = json.loads(computer_task("盯着进度条直到完成", max_steps=1, time_limit_s=30, perception="ondemand"))
    assert res2["perception"]["mode"] == "ondemand" and res2["perception"]["monitor"] is False
    assert events == []


def test_loop_post_action_no_change_warns_and_escalates_vision(monkeypatch, tmp_path):
    shot = tmp_path / "cap.png"
    Image.new("RGB", (40, 30), (0, 255, 0)).save(shot)
    _patch_desktop(monkeypatch, str(shot))
    _enable_vision(monkeypatch)
    monkeypatch.setattr(ca, "_capture_signature", lambda: b"\x00" * 64)  # 画面始终不变
    monkeypatch.setattr(cp, "wait_for_stable", lambda **kw: {"available": True, "stable": True, "samples": 2, "changed": False})
    monkeypatch.setattr(ct, "computer_batch", lambda steps: json.dumps(
        {"ok": True, "executed": 1, "total": 1, "results": []}))
    seen: list[dict] = []

    def model(messages):
        seen.append(messages[-1])
        if len(seen) <= 2:
            return json.dumps({"thought": "点保存", "actions": [{"tool": "click", "ref": "e2"}], "done": False})
        return json.dumps({"thought": "完成", "actions": [], "done": True, "summary": "ok"})

    ca.set_model_caller(model)
    res = json.loads(computer_task("在记事本写一段话并保存", max_steps=4, time_limit_s=30))
    assert res["ok"] is True and len(seen) == 3
    # 第 1、2 轮纯文本，动作后校验发现无变化 → 提示模型
    assert isinstance(seen[0]["content"], str)
    assert "动作后校验" in seen[1]["content"] and "未检测到界面变化" in seen[1]["content"]
    step1 = next(t for t in res["trace"] if t.get("step") == 1)
    assert step1["verify"]["changed"] is False
    # 连续两轮无变化 → 第 3 轮升级为附图 + 提醒重新定位
    assert "已连续两轮动作无可见变化" in seen[2]["content"][0]["text"]
    assert isinstance(seen[2]["content"], list) and len(seen[2]["content"]) == 2
    assert res["perception"]["vision_attachments"] == 1


def test_wait_until_is_noop_for_stuck_guard(monkeypatch):
    _patch_desktop(monkeypatch)
    monkeypatch.setattr(ct, "computer_batch", lambda steps: json.dumps(
        {"ok": True, "executed": 1, "total": 1, "results": []}))
    ca.set_model_caller(lambda m: json.dumps({"thought": "等条件", "actions": [
        {"tool": "wait_until", "condition": "window", "title": "保存"}], "done": False}))
    res = json.loads(computer_task("在记事本写一段话并保存", max_steps=4, time_limit_s=30))
    assert "达到步数上限 4" in res["reason"]  # 不会被误判成卡死
    assert "疑似卡住" not in res["reason"]
# ---------------- 稳定化补强：引用存活校验 / 多屏截图 / 前台切换 / 实时等待变化 ----------------

def test_resolve_ref_revalidates_live_element_and_falls_back(monkeypatch):
    monkeypatch.setattr(ct, "IS_WINDOWS", True)
    ca._REF_STATE.clear()
    ca._REF_STATE.update({
        "fg_handle": 7, "ts": time.time(),
        "refs": {"e1": {"x": 50, "y": 25, "name": "保存", "type": "ButtonControl"}},
    })
    monkeypatch.setattr(ca, "_current_foreground", lambda: {
        "handle": 7, "title": "记事本", "rect": {"left": 0, "top": 0, "width": 1000, "height": 700}})

    # 控件位置轻微漂移：自动采用最新中心点
    monkeypatch.setattr(ct, "desktop_tree", lambda max_elements=60: json.dumps({
        "ok": True, "elements": [
            {"type": "ButtonControl", "name": "保存", "rect": {"left": 18, "top": 20, "width": 80, "height": 30}, "enabled": True},
        ]}))
    p = ca._resolve_ref("e1")
    assert (p["x"], p["y"]) == (58, 35) and ca._REF_STATE["refs"]["e1"]["x"] == 58

    # 控件消失 → 拒绝盲点
    monkeypatch.setattr(ct, "desktop_tree", lambda max_elements=60: json.dumps({
        "ok": True, "elements": [
            {"type": "ButtonControl", "name": "取消", "rect": {"left": 18, "top": 20, "width": 80, "height": 30}, "enabled": True},
        ]}))
    with pytest.raises(ValueError, match="不在当前界面"):
        ca._resolve_ref("e1")

    # 控件跑太远 → 视为失效
    monkeypatch.setattr(ct, "desktop_tree", lambda max_elements=60: json.dumps({
        "ok": True, "elements": [
            {"type": "ButtonControl", "name": "保存", "rect": {"left": 500, "top": 400, "width": 80, "height": 30}, "enabled": True},
        ]}))
    with pytest.raises(ValueError, match="位置已大幅移动"):
        ca._resolve_ref("e1")

    # 控件树不可用 → 退回前台窗口校验，沿用观察坐标
    monkeypatch.setattr(ct, "desktop_tree", lambda max_elements=60: json.dumps({"ok": False}))
    p2 = ca._resolve_ref("e1")
    assert (p2["x"], p2["y"]) == (58, 35)


def test_pick_capture_monitor_and_observe_uses_window_monitor(monkeypatch):
    monitors = [
        {"index": 1, "left": 0, "top": 0, "width": 1920, "height": 1080, "is_primary": True},
        {"index": 2, "left": 1920, "top": 0, "width": 1920, "height": 1080, "is_primary": False},
    ]
    fg = {"handle": 5, "title": "副屏窗口", "process": "app.exe",
          "rect": {"left": 2000, "top": 100, "width": 800, "height": 600}}
    monkeypatch.setattr(ct, "screen_info", lambda: json.dumps(
        {"ok": True, "monitors": monitors, "foreground_window": fg}))
    assert ca._pick_capture_monitor(fg["rect"]) == 2
    assert ca._pick_capture_monitor({"left": 100, "top": 100, "width": 800, "height": 600}) == 1
    assert ca._pick_capture_monitor(None) == 0

    seen: list[dict] = []

    def fake_capture(**kw):
        seen.append(kw)
        return json.dumps({"ok": True, "path": "x.png", "left": 1920, "top": 0, "width": 1920, "height": 1080})

    monkeypatch.setattr(ct, "screen_capture", fake_capture)
    monkeypatch.setattr(ct, "desktop_tree", lambda max_elements=60: json.dumps({"ok": False}))
    text, meta = ca._observe("测试", 1)
    assert seen and seen[0]["monitor"] == 2
    assert meta["capture"]["monitor"] == 2 and "副屏窗口" in text


def test_loop_warns_when_foreground_window_changes_after_action(monkeypatch):
    _patch_desktop(monkeypatch)
    state = {"fg": {"handle": 1, "title": "无标题 - 记事本"}}
    monkeypatch.setattr(ca, "_current_foreground", lambda: state["fg"])

    def fake_batch(steps):
        state["fg"] = {"handle": 2, "title": "别的窗口"}
        return json.dumps({"ok": True, "executed": 1, "total": 1, "results": []})

    monkeypatch.setattr(ct, "computer_batch", fake_batch)
    prompts: list[str] = []

    def model(messages):
        prompts.append(messages[-1]["content"] if isinstance(messages[-1]["content"], str) else messages[-1]["content"][0]["text"])
        if len(prompts) == 1:
            return json.dumps({"thought": "点保存", "actions": [{"tool": "click", "x": 1, "y": 1, "coord": "screen"}], "done": False})
        return json.dumps({"thought": "完成", "actions": [], "done": True, "summary": "ok"})

    ca.set_model_caller(model)
    res = json.loads(computer_task("在记事本写一段话并保存", max_steps=3, time_limit_s=30))
    assert res["ok"] is True and len(prompts) == 2
    step1 = next(t for t in res["trace"] if t.get("step") == 1)
    assert step1["verify"]["fg_changed"] is True and step1["verify"]["fg_title"] == "别的窗口"
    assert "前台窗口已切换为「别的窗口」" in prompts[1]


def test_realtime_no_action_waits_for_screen_change(monkeypatch):
    _patch_desktop(monkeypatch)
    calls: list[str] = []

    class FakeMonitor:
        interval_s = 0.1

        def start(self):
            pass

        def stop(self):
            pass

        def wait_stable(self, quiet_s=0.25, timeout_s=1.0):
            return True

        def snapshot(self):
            return {"available": True, "revision": 3, "changed_pct": 0.0, "last_change_age_s": 1.0}

        def wait_change(self, since_revision=None, timeout_s=5.0):
            calls.append(f"wait_change:{since_revision}")
            return True

    monkeypatch.setattr(ca, "_make_monitor", lambda interval_s=0.12: FakeMonitor())
    prompts: list[str] = []

    def model(messages):
        prompts.append(messages[-1]["content"] if isinstance(messages[-1]["content"], str) else messages[-1]["content"][0]["text"])
        if len(prompts) == 1:
            return json.dumps({"thought": "先等加载", "actions": [], "done": False})
        return json.dumps({"thought": "好了", "actions": [], "done": True, "summary": "ok"})

    ca.set_model_caller(model)
    res = json.loads(computer_task("盯着加载进度直到完成", max_steps=3, time_limit_s=30))
    assert res["ok"] is True and "wait_change:3" in calls
    step1 = next(t for t in res["trace"] if t.get("step") == 1)
    assert step1["wait_change"] is True
    assert "实时感知已等待画面变化：检测到变化" in prompts[1]


def test_monitor_wait_change_then_stable():
    state = {"sig": b"\x00" * 64}
    mon = cp.ScreenMonitor(interval_s=0.02, sampler=lambda: state["sig"])
    mon.start()
    try:
        rev = mon.snapshot()["revision"]
        state["sig"] = b"\xff" * 64
        out = mon.wait_change_then_stable(since_revision=rev, change_timeout_s=1.0,
                                          quiet_s=0.06, stable_timeout_s=1.0)
        assert out["changed_event"] is True and out["settled"] is True
    finally:
        mon.stop()

    mon2 = cp.ScreenMonitor(interval_s=0.02, sampler=lambda: b"\x00" * 64)
    mon2.start()
    try:
        rev = mon2.snapshot()["revision"]
        out = mon2.wait_change_then_stable(since_revision=rev, change_timeout_s=0.15,
                                           quiet_s=0.05, stable_timeout_s=0.5)
        assert out["changed_event"] is False and out["settled"] is True
    finally:
        mon2.stop()
