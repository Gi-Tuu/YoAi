"""第一批电脑视觉接通 + Office/Browser 工具注册与策略单元测试（全部离线，不调模型、不弹窗）。"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

import yoai.computer_agent as ca
import yoai.computer_tools as ct


@pytest.fixture(autouse=True)
def _clean_vision_env(monkeypatch):
    for k in ("YOAI_VISION_BASE_URL", "YOAI_VISION_API_KEY", "YOAI_VISION_MODEL",
              "YOAI_BASE_URL", "YOAI_API_KEY", "YOAI_MODEL", "YOAI_MODEL_BACKEND",
              "YOAI_VISION_AUTO_MAIN"):
        monkeypatch.delenv(k, raising=False)
    ca._VISION_UNSUPPORTED_MODELS.clear()
    yield
    ca._VISION_UNSUPPORTED_MODELS.clear()


def test_vision_settings_priority_and_auto_main(monkeypatch):
    monkeypatch.setenv("YOAI_BASE_URL", "https://main.example/v1/")
    monkeypatch.setenv("YOAI_API_KEY", "ak-main")
    monkeypatch.setenv("YOAI_MODEL", "main-vision-model")
    s = ca._vision_settings()
    assert s and s["base"] == "https://main.example/v1" and ca._LAST_MODEL_META.get("vision_source") == "auto_main"

    # 显式视觉角色优先
    monkeypatch.setenv("YOAI_VISION_BASE_URL", "https://vis.example/v1")
    monkeypatch.setenv("YOAI_VISION_MODEL", "vis-model")
    # key 缺省时回退主模型 key
    s2 = ca._vision_settings()
    assert s2 and s2["model"] == "vis-model" and s2["key"] == "ak-main" and ca._LAST_MODEL_META.get("vision_source") == "explicit_vision"

    # 关闭自动跟随，且无显式配置 → None
    monkeypatch.setenv("YOAI_VISION_AUTO_MAIN", "0")
    monkeypatch.delenv("YOAI_VISION_BASE_URL")
    monkeypatch.delenv("YOAI_VISION_MODEL")
    assert ca._vision_settings() is None

    # responses 后端不参与自动跟随
    monkeypatch.setenv("YOAI_VISION_AUTO_MAIN", "1")
    monkeypatch.setenv("YOAI_MODEL_BACKEND", "responses")
    assert ca._vision_settings() is None

    # 已知不支持图片的模型自动跳过
    monkeypatch.delenv("YOAI_MODEL_BACKEND")
    ca._VISION_UNSUPPORTED_MODELS["main-vision-model"] = "unsupported"
    assert ca._vision_settings() is None


def test_vision_unsupported_error_classification():
    assert ca._is_vision_unsupported_error("Error 400: this model does not support image_url input")
    assert ca._is_vision_unsupported_error("400 invalid image input: vision not enabled")
    assert not ca._is_vision_unsupported_error("429 rate limit exceeded")
    assert not ca._is_vision_unsupported_error("request timeout after 30s")


def test_vision_prefer_attach_policy(monkeypatch):
    monkeypatch.setenv("YOAI_VISION_BASE_URL", "https://v/v1")
    monkeypatch.setenv("YOAI_VISION_API_KEY", "k")
    monkeypatch.setenv("YOAI_VISION_MODEL", "m")
    ti = ca.classify_task("在画布上画一个圆", "vision")
    assert ti["vision_prefer"] is True and ti["needs_vision"] is True
    meta = {"tree_available": True, "elements": 20, "screen_sig": "aaa"}
    attach1, _ = ca._should_attach_vision(ti, meta, 1, False, "")
    assert attach1 is True
    # 第二轮画面签名完全未变 → 省 token 不重复贴同一张图
    attach2, _ = ca._should_attach_vision(ti, meta, 2, False, "aaa")
    assert attach2 is False
    # 画面变了 → 继续附图
    meta2 = dict(meta, screen_sig="bbb")
    attach3, _ = ca._should_attach_vision(ti, meta2, 2, False, "aaa")
    assert attach3 is True


def test_invoke_model_step_vision_fallback_to_text(monkeypatch):
    calls = []

    def fake_call(msgs, use_vision=False, deadline_monotonic=None):
        has_img = any(isinstance(m.get("content"), list) for m in msgs)
        calls.append((use_vision, has_img))
        if has_img:
            ca._LAST_MODEL_META["vision_unsupported"] = True
            raise RuntimeError("视觉模型调用失败: 400 image not supported")
        return '{"thought":"ok","actions":[],"done":true,"summary":"done"}'

    monkeypatch.setattr(ca, "_call_model", fake_call)
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "看屏幕"}, {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,xx"}}
    ]}]
    stats = {"calls": 0, "failures": 0, "retried_calls": 0, "total_ms": 0}
    raw, meta, err = ca._invoke_model_step(msgs, True, time.monotonic(), time.monotonic() + 10, stats)
    assert err == "" and json.loads(raw)["done"] is True
    assert meta.get("vision_fallback_to_text") is True
    assert calls == [(True, True), (False, False)]


def test_risky_action_guard_rules():
    # 普通点击、输入、常规快捷键不拦
    ok, _ = ca._risky_action_guard("在记事本写周报", [
        {"tool": "click", "x": 100, "y": 200}, {"tool": "type", "text": "本周进展"},
        {"tool": "press", "keys": "ctrl+s"},
    ])
    assert ok == ""
    # 目标明确允许清空/关闭时不误拦
    ok2, _ = ca._risky_action_guard("关闭记事本窗口", [{"tool": "press", "keys": "alt+f4"}])
    assert ok2 == ""
    ok3, _ = ca._risky_action_guard("清空输入框重新写", [
        {"tool": "press", "keys": "ctrl+a"}, {"tool": "press", "keys": "delete"},
    ])
    assert ok3 == ""

    # 与目标无关的高危操作被拦截
    k1, _ = ca._risky_action_guard("写一份周报", [{"tool": "press", "keys": "alt+f4"}])
    assert k1 == "alt_f4"
    k2, _ = ca._risky_action_guard("写一份周报", [
        {"tool": "click", "x": 10, "y": 10}, {"tool": "press", "keys": "ctrl+a"},
        {"tool": "press", "keys": "delete"},
    ])
    assert k2 == "select_all_delete"
    k3, _ = ca._risky_action_guard("查看文件", [{"tool": "press", "keys": "shift+delete"}])
    assert k3 == "shift_delete"
    k4, _ = ca._risky_action_guard("整理桌面", [{"tool": "press", "keys": "Win+L"}])
    assert k4 == "lock_screen:win+l"


def test_run_action_batch_blocks_then_confirms(monkeypatch):
    executed = []

    def fake_batch(payload):
        executed.append(json.loads(payload))
        return json.dumps({"ok": True, "executed": len(executed[-1])})

    monkeypatch.setattr(ct, "computer_batch", fake_batch)
    monkeypatch.setattr(ca, "_post_action_verify", lambda *a, **kw: {"changed": True, "changed_pct": 1.0})
    actions = [{"tool": "press", "keys": "alt+f4"}]
    rec: dict = {}
    confirmed: set[str] = set()

    out1, n1, _, _ = ca._run_action_batch(
        actions, True, None, {}, None, 10.0, 0, False, rec, goal="写周报", confirmed_risks=confirmed)
    assert n1 == 0 and "本地安全门控拦截" in out1 and executed == []
    assert rec["executed"] == 0 and "safety_blocked" in rec

    # 模型在已知原因后再次提交相同动作 → 确认放行
    rec2: dict = {}
    out2, n2, _, _ = ca._run_action_batch(
        actions, True, None, {}, None, 10.0, 0, False, rec2, goal="写周报", confirmed_risks=confirmed)
    assert n2 == 1 and len(executed) == 1
    assert rec2.get("safety_confirmed") == "alt_f4"


def test_office_browser_registered_and_policy(tmp_path, monkeypatch):
    monkeypatch.delenv("YOAI_PERMISSION_MODE", raising=False)
    from yoai.agent import YoAiAgent
    agent = YoAiAgent(workspace_root=tmp_path, data_dir=tmp_path / "data", builtin_tools=True)
    names = {getattr(s, "name", "") for s in agent._all_tool_specs}
    assert "office_doc" in names and "browser_ctl" in names

    # 子代理隔离根重建 office_doc 且落点根为新 worktree
    rebuilt = agent.subagent_specs_for_root(tmp_path)
    assert any(getattr(s, "name", "") == "office_doc" for s in rebuilt)

    # 权限策略：smart 档 office_doc 放行、browser 只读放行、click 需确认；readonly 档写拒绝读放行
    from yoai.tools_office import OfficeBrowserAllowlistPolicy
    smart = OfficeBrowserAllowlistPolicy(allowed={"office_doc"}, mode="auto")
    assert asyncio.run(smart.check("office_doc", {"action": "create_docx"})).name == "ALLOW"
    assert asyncio.run(smart.check("browser_ctl", {"action": "snapshot"})).name == "ALLOW"
    assert asyncio.run(smart.check("browser_ctl", {"action": "click"})).name == "ASK"

    ro = OfficeBrowserAllowlistPolicy(allowed=set(), mode="deny_all")
    assert asyncio.run(ro.check("office_doc", {"action": "read"})).name == "ALLOW"
    assert asyncio.run(ro.check("office_doc", {"action": "create_xlsx"})).name == "DENY"

    # 路由命中
    from yoai.tool_router import route_tool_names
    r_docx = route_tool_names(agent, "帮我把这份内容做成 Word 文档并转成 PDF")
    assert "office_doc" in r_docx
    r_web = route_tool_names(agent, "帮我操作浏览器自动填表并点击网页按钮")
    assert "browser_ctl" in r_web
