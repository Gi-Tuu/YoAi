"""电脑操控免焦点模式（focus_mode=auto/strict，瞬借即还）与安全后台截图专项单测。"""

import inspect
import json

import pytest

from yoai import computer_agent as ca
from yoai import computer_tools as ct


@pytest.fixture(autouse=True)
def _clean_focus_state(monkeypatch):
    old_ctx = dict(ct._FOCUS_CTX)
    old_controls = dict(ct._REF_CONTROLS)
    old_types = dict(getattr(ct, "_REF_NODE_TYPES", {}))
    yield
    ct._FOCUS_CTX.clear()
    ct._FOCUS_CTX.update(old_ctx)
    ct._REF_CONTROLS.clear()
    ct._REF_CONTROLS.update(old_controls)
    if hasattr(ct, "_REF_NODE_TYPES"):
        ct._REF_NODE_TYPES.clear()
        ct._REF_NODE_TYPES.update(old_types)
    ct._STATE.pop("tree_handle", None)


class _FakeCtrl:
    def __init__(self, ctype="EditControl", password=False, children=None):
        self.ControlTypeName = ctype
        self.IsPassword = password
        self._children = children or []

    def GetChildren(self):
        return list(self._children)


def test_computer_task_focus_mode_validation_and_context_cleanup(monkeypatch):
    bad = json.loads(ca.computer_task("test", focus_mode="weird"))
    assert bad["ok"] is False and bad["reason_code"] == "invalid_request"

    ct._FOCUS_CTX.clear()
    ct._FOCUS_CTX.update({"mode": "pre", "target_hwnd": 777, "explicit_lock": True})
    monkeypatch.setattr(ct, "IS_WINDOWS", True)
    monkeypatch.setattr(ct, "screen_info", lambda: json.dumps({"foreground_window": {"handle": 555}}))
    seen = {}

    def fake_run_loop(goal, steps_n, limit_s, mode):
        seen["mode_in_loop"] = ct._FOCUS_CTX.get("mode")
        ct._FOCUS_CTX["target_hwnd"] = 999
        ct._REF_CONTROLS["e1"] = _FakeCtrl()
        ct._STATE["tree_handle"] = 999
        return {"ok": True, "summary": "done"}

    monkeypatch.setattr(ca, "_run_loop", fake_run_loop)
    out = json.loads(ca.computer_task("test", focus_mode="strict"))
    assert out["ok"] is True
    assert seen["mode_in_loop"] == "strict"
    # 任务结束后恢复原上下文，清理目标句柄与 ref 缓存
    assert ct._FOCUS_CTX == {"mode": "pre", "target_hwnd": 777, "explicit_lock": True}
    assert "tree_handle" not in ct._STATE
    assert ct._REF_CONTROLS == {}


def test_uia_has_value_pattern_excludes_buttons_and_legacy(monkeypatch):
    class _VP:
        def SetValue(self, v):
            pass

    class _LP:
        def SetValue(self, v):
            pass

    def fake_pattern(ctrl, method_name, pid):
        if method_name == "GetValuePattern" and getattr(ctrl, "has_vp", False):
            return _VP()
        if method_name == "GetLegacyIAccessiblePattern":
            return _LP()  # 模拟按钮/Tk 也有 Legacy 接口
        return None

    monkeypatch.setattr(ct, "_uia_get_pattern", fake_pattern)
    ed = _FakeCtrl("EditControl")
    ed.has_vp = True
    assert ct._uia_has_value_pattern(ed) is True

    btn = _FakeCtrl("ButtonControl")
    btn.has_vp = True  # 即使误报有 VP 也排除按钮类
    assert ct._uia_has_value_pattern(btn) is False

    tk_entry = _FakeCtrl("PaneControl")
    tk_entry.has_vp = False  # 只有 Legacy 接口不算
    assert ct._uia_has_value_pattern(tk_entry) is False


def test_uia_set_value_ref_rejects_legacy_only_and_checks_readback(monkeypatch):
    ct._REF_CONTROLS["e1"] = _FakeCtrl("PaneControl")
    monkeypatch.setattr(ct, "_uia_has_value_pattern", lambda c: False)
    ok, via = ct._uia_set_value_ref("e1", "1234")
    assert ok is False and via == "no_value_pattern"

    class _VP:
        Value = "1234"

        def SetValue(self, v):
            self.Value = v

    vp = _VP()
    monkeypatch.setattr(ct, "_uia_has_value_pattern", lambda c: True)
    monkeypatch.setattr(ct, "_uia_get_pattern", lambda *a, **k: vp)
    ok2, via2 = ct._uia_set_value_ref("e1", "1234")
    assert ok2 is True and via2 == "uia_set_value"

    # 模拟 SetValue 不抛错但实际值没写进去
    vp.Value = "stale"

    class _BadVP:
        Value = "stale"

        def SetValue(self, v):
            pass

    monkeypatch.setattr(ct, "_uia_get_pattern", lambda *a, **k: _BadVP())
    ok3, via3 = ct._uia_set_value_ref("e1", "1234")
    assert ok3 is False and via3 == "uia_value_mismatch"


def test_uia_click_ref_skips_tk_top_level_invoke(monkeypatch):
    ct._REF_CONTROLS["e2"] = _FakeCtrl("ButtonControl")
    monkeypatch.setattr(ct, "_uia_ctrl_top_class", lambda c: "TkTopLevel")
    ok, via = ct._uia_click_ref("e2")
    assert ok is False and via == "tk_top_level_use_real_click"


def test_quiet_batch_pre_lock_guard_blocks_keys_and_mouse(monkeypatch):
    ct._FOCUS_CTX.clear()
    ct._FOCUS_CTX.update({"mode": "auto", "target_hwnd": 0, "explicit_lock": False})

    def _forbid(*a, **k):
        raise AssertionError("未锁定目标窗口前绝不能调用真实键鼠！")

    monkeypatch.setattr(ct, "key_action", _forbid)
    monkeypatch.setattr(ct, "mouse_action", _forbid)
    monkeypatch.setattr(ct, "_raw_mouse_step", _forbid)

    for step in (
        {"tool": "click", "x": 100, "y": 100},
        {"tool": "type", "text": "hello"},
        {"tool": "press", "keys": "enter"},
        {"tool": "scroll", "amount": -3},
    ):
        ok, out = ct._quiet_batch_step(step, "auto")
        assert ok is False
        assert "已暂缓执行" in out

    # activate_window 在免焦点下解释为后台锁定，不切换前台
    monkeypatch.setattr(ct, "_find_window", lambda h=0, t="": 888)
    ok_l, out_l = ct._quiet_batch_step({"tool": "activate_window", "title": "目标"}, "auto")
    obj = json.loads(out_l)
    assert ok_l is True and obj["via"] == "lock_target_background"
    assert ct._FOCUS_CTX["target_hwnd"] == 888
    assert ct._FOCUS_CTX["explicit_lock"] is True
    assert ct._STATE.get("tree_handle") == 888


def test_strict_mode_never_borrows_foreground_or_mouse(monkeypatch):
    ct._FOCUS_CTX.clear()
    ct._FOCUS_CTX.update({"mode": "strict", "target_hwnd": 888, "explicit_lock": True})
    ct._REF_CONTROLS.clear()
    ct._REF_CONTROLS["e_btn"] = _FakeCtrl("ButtonControl")
    ct._REF_CONTROLS["e_edit"] = _FakeCtrl("PaneControl")
    monkeypatch.setattr(ct, "_uia_has_value_pattern", lambda c: False)
    monkeypatch.setattr(ct, "_uia_click_ref", lambda r: (False, "no_uia_pattern"))

    def _forbid(*a, **k):
        raise AssertionError("strict 模式禁止借用前台/调用键鼠！")

    monkeypatch.setattr(ct, "key_action", _forbid)
    monkeypatch.setattr(ct, "mouse_action", _forbid)
    monkeypatch.setattr(ct, "_raw_mouse_step", _forbid)
    monkeypatch.setattr(ct, "_borrow_foreground", _forbid)

    ok1, _ = ct._quiet_batch_step({"tool": "type", "text": "abc", "ref": "e_edit"}, "strict")
    ok2, _ = ct._quiet_batch_step({"tool": "click", "ref": "e_btn"}, "strict")
    ok3, _ = ct._quiet_batch_step({"tool": "press", "keys": "enter"}, "strict")
    assert ok1 is False and ok2 is False and ok3 is False


def test_quiet_session_reuses_borrow_and_restores_prev_fg(monkeypatch):
    """批内连续借用步骤只借一次前台，切后台动作或批结束时立刻归还原前台。"""
    fg_state = {"cur": 1111}  # 用户原前台 = 1111
    set_fg_calls = []

    class _FakeU32:
        def GetForegroundWindow(self):
            return fg_state["cur"]

        def IsWindow(self, h):
            return True

        def IsIconic(self, h):
            return False

        def GetCursorPos(self, ptr):
            ptr._obj.value = 500 if hasattr(ptr, "_obj") else None
            # ctypes.byref(wintypes.POINT) 有 _obj
            try:
                ptr._obj.x = 600
                ptr._obj.y = 400
            except Exception:
                pass
            return True

    def fake_set_fg(hwnd):
        set_fg_calls.append(int(hwnd))
        fg_state["cur"] = int(hwnd)

    monkeypatch.setattr(ct, "_u32", lambda: _FakeU32())
    monkeypatch.setattr(ct, "_set_foreground_hwnd", fake_set_fg)
    monkeypatch.setattr(ct, "_find_window", lambda h=0, t="": 888)

    # 让 type 走瞬借键盘路径，press 也走瞬借
    monkeypatch.setattr(ct, "_uia_has_value_pattern", lambda c: False)
    monkeypatch.setattr(ct, "_ctrl_belongs_to_locked_target", lambda c: True)
    keys_seen = []

    def fake_key_action(action="type", text="", keys=""):
        keys_seen.append((action, text, keys))
        return json.dumps({"ok": True, "action": action, "chars": len(text)})

    monkeypatch.setattr(ct, "key_action", fake_key_action)
    ct._FOCUS_CTX.update({"mode": "auto", "target_hwnd": 888, "explicit_lock": True})
    ct._REF_CONTROLS.clear()
    ct._REF_CONTROLS["e1"] = _FakeCtrl("PaneControl")
    if hasattr(ct, "_REF_NODE_TYPES"):
        ct._REF_NODE_TYPES["e1"] = "EditControl"

    with ct._quiet_session_scope():
        ok_a, _ = ct._batch_step({"tool": "type", "text": "abcd", "ref": "e1"})
        ok_b, _ = ct._batch_step({"tool": "press", "keys": "enter"})
        assert ok_a and ok_b
        # 两次借用步骤之间仍在同一个借用段内，尚未切回 1111
        assert fg_state["cur"] == 888
        assert set_fg_calls.count(888) == 1
        # Ctrl+A 清空（非 append 默认行为）+ 纯键盘 type（绝不能传 ref 给 type_text）
        assert ("press", "", "ctrl+a") in keys_seen
        assert ("type", "abcd", "") in keys_seen

        # 插入一个后台窗口锁定动作 -> 立即归还用户原前台 1111
        ok_l, out_l = ct._batch_step({"tool": "activate_window", "handle": 888})
        assert ok_l is True and json.loads(out_l)["via"] == "lock_target_background"
        assert fg_state["cur"] == 1111

    assert fg_state["cur"] == 1111
    assert set_fg_calls.count(1111) == 1  # 只归还一次，不重复切换


def test_batch_step_routes_quiet_modes_only(monkeypatch):
    called = []
    monkeypatch.setattr(ct, "_quiet_batch_step", lambda s, m: (called.append(m) or (True, '{"ok":true}')))

    ct._FOCUS_CTX["mode"] = "auto"
    ct._batch_step({"tool": "press", "keys": "enter"})
    ct._FOCUS_CTX["mode"] = "strict"
    ct._batch_step({"tool": "press", "keys": "enter"})
    ct._FOCUS_CTX["mode"] = "foreground"
    monkeypatch.setattr(ct, "key_action", lambda *a, **k: json.dumps({"ok": True}))
    ct._batch_step({"tool": "press", "keys": "enter"})
    assert called == ["auto", "strict"]


def test_bg_window_capture_uses_no_printwindow_in_source():
    """防回归红线：后台窗口截取绝不回退到会向目标窗口发 WM_PRINT 的 PrintWindow API。"""
    src = inspect.getsource(ca._print_window_capture)
    assert '"PrintWindow"' not in src and "'PrintWindow'" not in src
    assert "print_win(" not in src

def _fake_ctrl_with_hwnd(ctype="EditControl", hwnd=0):
    c = _FakeCtrl(ctype)
    c.NativeWindowHandle = hwnd
    return c


@pytest.mark.parametrize("mode", ["strict", "auto"])
def test_quiet_ref_cross_window_operations_blocked(monkeypatch, mode):
    """锁定目标窗口 888 时，拒绝把其他窗口 2222 的 ref 用于后台 SetValue、Invoke 或前台键盘输入。"""
    ctrl_other = _fake_ctrl_with_hwnd("EditControl", hwnd=22221)
    ctrl_target = _fake_ctrl_with_hwnd("EditControl", hwnd=8881)
    other_values = []

    class _VP:
        def __init__(self, sink):
            self.sink = sink
        def SetValue(self, v):
            self.sink.append(v)
            return True

    monkeypatch.setattr(ct, "IS_WINDOWS", True)
    monkeypatch.setattr(ct, "_u32", lambda: type("_U", (), {"GetAncestor": staticmethod(lambda h, flag: 2222 if int(h.value) == 22221 else 888)})())
    monkeypatch.setattr(ct, "_uia_has_value_pattern", lambda c: True)
    monkeypatch.setattr(ct, "_uia_set_value_ref", lambda r, t: (other_values.append((r, t)) or (True, "uia_set_value")))
    monkeypatch.setattr(ct, "_uia_click_ref", lambda r: (_ for _ in ()).throw(AssertionError("跨窗口click被调用")))

    borrow_used = []
    from contextlib import contextmanager
    @contextmanager
    def fake_borrow(hwnd):
        borrow_used.append(hwnd)
        yield
    monkeypatch.setattr(ct, "_borrow_foreground", fake_borrow)

    ct._FOCUS_CTX.update({"mode": mode, "target_hwnd": 888, "explicit_lock": True, "last_input_ref": "e_other"})
    ct._REF_CONTROLS.clear()
    ct._REF_CONTROLS["e_other"] = ctrl_other
    ct._REF_CONTROLS["e_target"] = ctrl_target
    ct._REF_NODE_TYPES["e_other"] = "EditControl"
    ct._REF_NODE_TYPES["e_target"] = "EditControl"

    with ct._quiet_session_scope():
        ok_t, out_t = ct._quiet_batch_step({"tool": "type", "text": "LEAK", "ref": "e_other"}, mode)
        ok_c, out_c = ct._quiet_batch_step({"tool": "click", "ref": "e_other"}, mode)
        assert ok_t is False and "不属于当前锁定目标窗口" in out_t
        assert ok_c is False and "不属于当前锁定目标窗口" in out_c
        assert other_values == [] and borrow_used == []

        # 自动挑输入框/last_input_ref 指向外部窗口时，必须跳过外部 ref 选中本窗口的 e_target
        ok_auto, out_auto = ct._quiet_batch_step({"tool": "type", "text": "SAFE"}, mode)
        assert ok_auto is True and other_values == [("e_target", "SAFE")]


def test_pick_input_ref_filters_to_locked_target(monkeypatch):
    monkeypatch.setattr(ct, "IS_WINDOWS", True)
    monkeypatch.setattr(ct, "_u32", lambda: type("_U", (), {"GetAncestor": staticmethod(lambda h, flag: 2222 if int(h.value) == 22221 else 888)})())
    monkeypatch.setattr(ct, "_uia_has_value_pattern", lambda c: True)
    ct._FOCUS_CTX.update({"mode": "strict", "target_hwnd": 888, "explicit_lock": True, "last_input_ref": "e_other"})
    ct._REF_CONTROLS.clear()
    ct._REF_CONTROLS["e_other"] = _fake_ctrl_with_hwnd("EditControl", hwnd=22221)
    ct._REF_CONTROLS["e_target"] = _fake_ctrl_with_hwnd("EditControl", hwnd=8881)
    ct._REF_NODE_TYPES["e_other"] = "EditControl"
    ct._REF_NODE_TYPES["e_target"] = "EditControl"
    assert ct._pick_input_ref() == "e_target"
    assert ct._pick_input_ref("e_other") == "e_target"
