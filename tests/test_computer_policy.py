"""电脑操控用户开关（焦点模式/视觉模式）策略、优先级、工具包装与 IPC 分发单测。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps" / "desktop-tauri" / "runtime"))

from yoai import computer_agent as ca
from yoai.computer_policy import (
    FOCUS_ENV,
    VISION_ENV,
    load_computer_policy,
    normalize_policy,
    save_computer_policy_patch,
)
from yoai.user_config import UserConfig


@pytest.fixture(autouse=True)
def _isolate_env_and_data_dir(tmp_path, monkeypatch):
    """所有用例默认隔离 YOAI_DATA_DIR 到 tmp_path，并清除环境变量覆盖。"""
    monkeypatch.setenv("YOAI_DATA_DIR", str(tmp_path))
    monkeypatch.delenv(FOCUS_ENV, raising=False)
    monkeypatch.delenv(VISION_ENV, raising=False)
    return tmp_path


def test_normalize_policy_whitelist_and_fallback():
    p = normalize_policy({
        "computer_focus_mode": "STRICT",
        "computer_vision_mode": "unknown-mode",
        "unrelated_key": "should_not_leak",
    })
    assert p == {"computer_focus_mode": "strict", "computer_vision_mode": "auto"}
    assert normalize_policy(None) == {"computer_focus_mode": "auto", "computer_vision_mode": "auto"}


def test_save_and_load_persist_without_touching_other_config(tmp_path):
    UserConfig(tmp_path).save({"permission_default": "smart", "computer_focus_mode": "auto"})
    saved = save_computer_policy_patch(tmp_path, {"computer_focus_mode": "strict",
                                                  "computer_vision_mode": "thinking"})
    assert saved == {"computer_focus_mode": "strict", "computer_vision_mode": "thinking"}
    raw = UserConfig(tmp_path).load()
    assert raw["permission_default"] == "smart"
    assert raw["computer_focus_mode"] == "strict"
    assert load_computer_policy(tmp_path) == saved
    # 另一个目录不受影响
    assert load_computer_policy(tmp_path / "other")["computer_focus_mode"] == "auto"


def test_env_override_precedence_and_save_clears_only_patched_env(tmp_path, monkeypatch):
    save_computer_policy_patch(tmp_path, {"computer_vision_mode": "thinking",
                                          "computer_focus_mode": "auto"})
    # 外部脚本显式设环境变量时优先于 config.json
    monkeypatch.setenv(VISION_ENV, "fast")
    monkeypatch.setenv(FOCUS_ENV, "foreground")
    p = load_computer_policy(tmp_path)
    assert p["computer_vision_mode"] == "fast"
    assert p["computer_focus_mode"] == "foreground"
    # 只保存视觉模式：清除视觉 env，焦点 env 仍保留（未触碰的项不受误伤）
    saved = save_computer_policy_patch(tmp_path, {"computer_vision_mode": "auto"})
    assert VISION_ENV not in __import__("os").environ
    assert __import__("os").environ.get(FOCUS_ENV) == "foreground"
    assert saved["computer_vision_mode"] == "auto"
    assert saved["computer_focus_mode"] == "foreground"


def test_vision_mode_reads_user_config_and_env_override(tmp_path, monkeypatch):
    save_computer_policy_patch(tmp_path, {"computer_vision_mode": "thinking"})
    assert ca._computer_vision_mode() == "thinking"
    # 基准脚本 monkeypatch 环境变量仍能覆盖配置
    monkeypatch.setenv(VISION_ENV, "fast")
    assert ca._computer_vision_mode() == "fast"
    monkeypatch.delenv(VISION_ENV, raising=False)
    assert ca._computer_vision_mode() == "thinking"


def test_computer_task_spec_enforces_user_focus_policy(tmp_path, monkeypatch):
    from yoai import computer_tools as ct
    seen_modes: list[str] = []

    def fake_run_loop(goal, max_steps, time_limit_s, perception):
        seen_modes.append(ct._FOCUS_CTX.get("mode", ""))
        return {"ok": True, "focus_mode": ct._FOCUS_CTX.get("mode", "")}

    monkeypatch.setattr(ca, "_run_loop", fake_run_loop)
    monkeypatch.setattr(ct, "screen_info", lambda: '{"foreground_window": {"handle": 12345}}')
    save_computer_policy_patch(tmp_path, {"computer_focus_mode": "strict"})
    spec = ca.computer_task_specs(tmp_path)[0]
    assert spec.name == "computer_task"
    assert "goal" in spec.input_schema.get("properties", {})
    assert "focus_mode" in spec.input_schema.get("properties", {})

    # 模型即使传 focus_mode="foreground"，经工具入口也被纠正为用户界面设定的 strict
    out = json.loads(spec.handler(goal="在记事本输入文字", focus_mode="foreground"))
    assert out["focus_mode"] == "strict"
    assert seen_modes[-1] == "strict"

    # 用户把界面开关切到 foreground，下一次工具调用立即生效（无需重启）
    save_computer_policy_patch(tmp_path, {"computer_focus_mode": "foreground"})
    spec.handler(goal="再试一次", focus_mode="auto")
    assert seen_modes[-1] == "foreground"

    # Python 直调 computer_task 函数仍尊重入参（不被界面策略篡改）
    out_direct = json.loads(ca.computer_task("直调测试", focus_mode="strict"))
    assert out_direct["focus_mode"] == "strict"
    assert seen_modes[-1] == "strict"


def test_runtime_misc_handles_policy_get_and_set(tmp_path):
    import asyncio
    from protocol import computer_policy
    from runtime_handle_misc import RuntimeHandleMiscMixin
    import runtime_helpers

    sent: list[dict[str, Any]] = []

    class FakeHost(RuntimeHandleMiscMixin):
        async def send(self, msg: dict[str, Any]) -> None:
            sent.append(msg)

    import runtime_helpers as rh
    orig_dir = rh._data_dir
    rh._data_dir = lambda: tmp_path  # type: ignore[assignment]
    try:
        host = FakeHost()
        handled = asyncio.run(host._handle_misc_commands(
            {"type": "computer.policy_set", "patch": {"computer_focus_mode": "strict",
                                                      "computer_vision_mode": "fast"}},
            "computer.policy_set", "", ""))
        assert handled is True
        assert sent[-1]["type"] == "computer.policy"
        assert sent[-1]["policy"] == {"computer_focus_mode": "strict", "computer_vision_mode": "fast"}

        handled_get = asyncio.run(host._handle_misc_commands(
            {"type": "computer.policy_get"}, "computer.policy_get", "", ""))
        assert handled_get is True
        assert sent[-1]["type"] == "computer.policy"
        assert sent[-1]["policy"]["computer_focus_mode"] == "strict"
    finally:
        rh._data_dir = orig_dir  # type: ignore[assignment]

    msg = computer_policy(policy={"computer_focus_mode": "auto", "computer_vision_mode": "auto"})
    assert msg["v"] == 1 and msg["type"] == "computer.policy"


class _FakeValuePattern:
    def __init__(self, val: str = ""):
        self.Value = val

    def SetValue(self, v: str) -> None:
        self.Value = v


class _FakeDocControl:
    """模拟 Windows 记事本正文 DocumentControl（带真实 ValuePattern）。"""

    def __init__(self):
        self.ControlTypeName = "DocumentControl"
        self.IsPassword = False
        self.IsEnabled = True
        self.NativeWindowHandle = 0
        self._vp = _FakeValuePattern("")

    def GetValuePattern(self):
        return self._vp

    def GetPattern(self, pid):
        return self._vp


def test_pick_input_ref_falls_back_to_document_control(monkeypatch):
    from yoai import computer_tools as ct
    old_controls = dict(ct._REF_CONTROLS)
    old_types = dict(getattr(ct, "_REF_NODE_TYPES", {}))
    old_focus = dict(ct._FOCUS_CTX)
    monkeypatch.setattr(ct, "_ctrl_belongs_to_locked_target", lambda c: True)
    try:
        ct._REF_CONTROLS.clear()
        ct._REF_NODE_TYPES.clear()
        ct._FOCUS_CTX.update({"last_input_ref": "", "mode": "strict", "explicit_lock": True})
        doc = _FakeDocControl()
        ct._REF_CONTROLS["e2"] = doc
        ct._REF_NODE_TYPES["e2"] = "DocumentControl"
        # 无 EditControl 时，DocumentControl 被识别为输入框，type 纯后台 SetValue 成功
        picked = ct._pick_input_ref("")
        assert picked == "e2"
        ok, info = ct._quiet_batch_step({"tool": "type", "text": "HELLO-DOC"}, "strict")
        assert ok, info
        assert doc._vp.Value == "HELLO-DOC"
        assert '"via": "uia_set_value"' in info or "uia_set_value" in info
    finally:
        ct._REF_CONTROLS.clear()
        ct._REF_CONTROLS.update(old_controls)
        ct._REF_NODE_TYPES.clear()
        ct._REF_NODE_TYPES.update(old_types)
        ct._FOCUS_CTX.clear()
        ct._FOCUS_CTX.update(old_focus)


def test_type_borrow_never_sends_keys_to_wrong_foreground(monkeypatch):
    """瞬借无法激活目标窗口时，绝不调用 key_action（防串窗红线）。"""
    from contextlib import contextmanager
    from yoai import computer_tools as ct

    class _FakeSess:
        last_focused_ref = ""

        @contextmanager
        def borrow(self, target_hwnd):
            yield

        def close(self):
            pass

    old_focus = dict(ct._FOCUS_CTX)
    called_keys: list[str] = []
    try:
        ct._REF_CONTROLS.clear()
        ct._FOCUS_CTX.update({"mode": "auto", "target_hwnd": 999888, "explicit_lock": True})
        fake_u = type("U", (), {
            "GetForegroundWindow": staticmethod(lambda: 123456),
        })()
        monkeypatch.setattr(ct, "_u32", lambda: fake_u)
        monkeypatch.setattr(ct, "_set_foreground_hwnd", lambda h: None)
        monkeypatch.setattr(ct, "key_action",
                            lambda *a, **kw: called_keys.append(str(a)) or '{"ok": true}')
        monkeypatch.setattr(ct, "_QUIET_SESSION", _FakeSess(), raising=False)
        ok, info = ct._quiet_batch_step(
            {"tool": "type", "text": "SHOULD_NOT_BE_TYPED"}, "auto")
        assert not ok
        assert called_keys == []
        assert "放弃键盘输入" in info
    finally:
        ct._FOCUS_CTX.clear()
        ct._FOCUS_CTX.update(old_focus)


def test_uia_focus_guard_restores_styles_and_foreground(monkeypatch):
    """strict 护栏：临时加 WS_EX_NOACTIVATE 并在结束精确摘除，归还进入前的前台窗口。"""
    from yoai import computer_tools as ct

    state = {"fg": 111, "ex": 0x110, "locks": []}

    class _FakeU:
        def GetForegroundWindow(self):
            return state["fg"]

        def IsWindow(self, h):
            return h in (111, 222)

        def GetAncestor(self, h, flags):
            return ctypes.c_void_p(int(h))

        def GetWindowLongW(self, h, idx):
            return state["ex"]

        def SetWindowLongW(self, h, idx, val):
            state["ex"] = val & 0xFFFFFFFF
            return 0

        def SetWindowPos(self, *a):
            return 1

        def LockSetForegroundWindow(self, flag):
            state["locks"].append(flag)
            return 1

    monkeypatch.setattr(ct, "IS_WINDOWS", True)
    monkeypatch.setattr(ct, "_u32", lambda: _FakeU())
    monkeypatch.setattr(ct, "_set_foreground_hwnd", lambda h: state.update({"fg": h}))

    # strict：目标 222 在步骤内偷切前台到 222，护栏结束应恢复样式并归还 111
    old_sess = ct._QUIET_SESSION
    ct._QUIET_SESSION = None
    try:
        with ct._uia_focus_guard("strict", {"tool": "type", "handle": 222}):
            assert state["ex"] & 0x08000000, "strict 下应临时附加 WS_EX_NOACTIVATE"
            state["fg"] = 222  # 模拟目标应用内部抢焦点
        assert not (state["ex"] & 0x08000000), "护栏结束后必须摘除临时附加的样式"
        assert state["fg"] == 111, "护栏结束后前台必须归还进入前的窗口 111"
        assert state["locks"] == [1, 2]

        # auto：非借用段偷切到目标窗口 222 也拉回 111，且不改窗口样式
        monkeypatch.setitem(ct._FOCUS_CTX, "target_hwnd", 222)
        state["fg"] = 111
        state["ex"] = 0x110
        with ct._uia_focus_guard("auto", {"tool": "type"}):
            assert state["ex"] == 0x110
            state["fg"] = 222
        assert state["fg"] == 111
    finally:
        ct._QUIET_SESSION = old_sess
