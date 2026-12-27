"""computer_task 闭环测试（P1，2026-12-16）：解析、观察过滤、脚本化模型多轮循环、边界与权限。

所有真实键鼠动作都被 monkeypatch（ct.computer_batch / _send_inputs），不碰用户桌面。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai import computer_agent as ca  # noqa: E402
from yoai import computer_tools as ct  # noqa: E402
from yoai.computer_agent import computer_task, computer_task_specs  # noqa: E402


def _fg_info():
    return {
        "ok": True, "platform": "windows", "dpi_scale": 1.5,
        "foreground_window": {
            "handle": 1, "title": "无标题 - 记事本", "process": "notepad.exe",
            "rect": {"left": 100, "top": 100, "width": 1000, "height": 700},
        },
    }


def _fake_tree():
    return {
        "ok": True, "available": True, "count": 5,
        "elements": [
            {"type": "EditControl", "name": "文本编辑器", "rect": {"left": 120, "top": 160, "width": 800, "height": 400}, "enabled": True},
            {"type": "ButtonControl", "name": "保存", "rect": {"left": 900, "top": 10, "width": 80, "height": 30}, "enabled": True},  # 窗口外，应被过滤
            {"type": "ButtonControl", "name": "关闭", "rect": {"left": 1050, "top": 110, "width": 40, "height": 30}, "enabled": True},
            {"type": "EditControl", "name": "密码", "rect": {"left": 200, "top": 600, "width": 200, "height": 30}, "enabled": True, "password": True},
            {"type": "ButtonControl", "name": "关闭", "rect": {"left": 1050, "top": 110, "width": 40, "height": 30}, "enabled": True},  # 重复
        ],
    }


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    old_state = dict(ct._STATE)
    ct.set_output_dir(tmp_path / "computer")
    ct.reset_estop()
    ct.set_last_capture(None)
    monkeypatch.setattr(ca, "_MODEL_CALLER", None)
    for k in ("YOAI_VISION_BASE_URL", "YOAI_VISION_API_KEY", "YOAI_VISION_MODEL",
              "YOAI_OVERLAY_DIR"):
        monkeypatch.delenv(k, raising=False)
    ca._PAUSED = False
    ca._OVERLAY_STATE = {}
    ct._ACTION_HOOK = None
    # 离线测试不抓真实屏幕指纹（新测试需要时会单独 monkeypatch 回假数据）
    monkeypatch.setattr(ca, "_capture_signature", lambda: None)
    ca._REF_STATE.clear()
    ca._REF_STATE.update({"fg_handle": 0, "refs": {}, "ts": 0.0})
    yield
    ca.set_model_caller(None)
    ct.set_ref_resolver(None)
    ct._STATE.clear()
    ct._STATE.update(old_state)


# ---------------------------------------------------------------------------
# 纯逻辑
# ---------------------------------------------------------------------------

def test_parse_json_obj_tolerates_fences_and_noise():
    assert ca._parse_json_obj('{"thought":"t","actions":[],"done":true}')["done"] is True
    fenced = '```json\n{"thought": "a", "actions": [{"tool":"wait","seconds":0.1}], "done": false}\n```'
    assert ca._parse_json_obj(fenced)["actions"][0]["tool"] == "wait"
    noisy = '好的，这是下一步：{"thought":"点保存","actions":[],"done":true,"summary":"完成"} 完毕'
    assert ca._parse_json_obj(noisy)["summary"] == "完成"
    truncated = '{"thought":"有点长","actions":[{"tool":"press","keys":"ctrl+s"}'
    obj = ca._parse_json_obj(truncated)
    assert obj is not None and obj["thought"] == "有点长"
    assert ca._parse_json_obj("完全不是 JSON") is None
    assert ca._parse_json_obj("") is None


def test_filter_elements_drops_offscreen_dedupes_and_marks_password():
    fg_rect = {"left": 100, "top": 100, "width": 1000, "height": 700}
    raw = _fake_tree()["elements"]
    filtered = ca._filter_elements(raw, fg_rect, max_n=10)
    names = [e["name"] for e in filtered]
    assert "保存" not in names          # 窗口外的幽灵控件被过滤
    assert names.count("关闭") == 1      # 去重
    assert len([e for e in filtered if e["name"] == "文本编辑器"]) == 1
    assert filtered[0]["name"] == "文本编辑器"  # 可交互控件优先
    pwd = next(e for e in filtered if e["name"] == "密码")
    assert pwd["password"] is True
    text = ca._format_elements(filtered)
    assert "密码框:禁止输入" in text and "@(" in text


def test_observe_degrades_when_tree_unavailable(monkeypatch):
    monkeypatch.setattr(ct, "screen_info", lambda: json.dumps(_fg_info()))
    monkeypatch.setattr(ct, "screen_capture", lambda **kw: json.dumps(
        {"ok": True, "path": "x.png", "left": 0, "top": 0, "width": 1920, "height": 1080}))
    monkeypatch.setattr(ct, "desktop_tree", lambda max_elements=60: json.dumps(
        {"ok": False, "available": False, "reason": "未安装"}))
    text, meta = ca._observe("测试目标", 1)
    assert "UI 控件树不可用" in text and "无标题 - 记事本" in text
    assert meta["tree_available"] is False and meta["elements"] == 0


# ---------------------------------------------------------------------------
# 脚本化模型循环
# ---------------------------------------------------------------------------

def _patch_desktop(monkeypatch):
    monkeypatch.setattr(ct, "IS_WINDOWS", True)
    monkeypatch.setattr(ct, "screen_info", lambda: json.dumps(_fg_info()))
    monkeypatch.setattr(ct, "screen_capture", lambda **kw: json.dumps(
        {"ok": True, "path": "C:/tmp/cap.png", "left": 0, "top": 0,
         "width": 2560, "height": 1600}))
    monkeypatch.setattr(ct, "desktop_tree", lambda max_elements=60: json.dumps(_fake_tree()))


def test_loop_observes_decides_executes_and_finishes(monkeypatch):
    _patch_desktop(monkeypatch)
    calls: list[list[dict]] = []
    batches: list[list[dict]] = []

    def fake_batch(steps):
        batches.append(json.loads(steps))
        return json.dumps({"ok": True, "executed": len(batches[-1]), "total": len(batches[-1]), "results": []})

    monkeypatch.setattr(ct, "computer_batch", fake_batch)

    def model(messages):
        calls.append(messages)
        if len(calls) == 1:
            return json.dumps({"thought": "点输入框并输入", "actions": [
                {"tool": "click", "x": 500, "y": 300, "coord": "screen"},
                {"tool": "type", "text": "你好"}, {"tool": "press", "keys": "ctrl+s"}], "done": False})
        return json.dumps({"thought": "完成", "actions": [], "done": True, "summary": "已写入并保存"})

    ca.set_model_caller(model)
    result = json.loads(computer_task("在记事本写一段话并保存", max_steps=5, time_limit_s=30))
    assert result["ok"] is True and result["done"] is True and result["steps"] == 2
    assert result["summary"] == "已写入并保存"
    assert batches == [[
        {"tool": "click", "x": 500, "y": 300, "coord": "screen"},
        {"tool": "type", "text": "你好"}, {"tool": "press", "keys": "ctrl+s"}]]
    # 第二轮消息带上了上一轮结果与新观察
    second = calls[1]
    assert second[0]["role"] == "system" and second[1]["role"] == "user"
    assert second[2]["role"] == "assistant"
    assert "第 1 轮观察" in second[1]["content"] and "第 2 轮观察" in second[3]["content"]
    assert "上一轮执行结果" in second[3]["content"] and "已执行 3/3 步" in second[3]["content"]
    # 审计落盘
    lines = (Path(ct._out_dir()) / "audit.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["tool"] == "computer_task"


def test_loop_invalid_json_reprompts_then_recovers(monkeypatch):
    _patch_desktop(monkeypatch)
    monkeypatch.setattr(ct, "computer_batch", lambda steps: json.dumps({"ok": True, "executed": 0, "total": 0}))
    seen: list[str] = []

    def model(messages):
        seen.append(messages[-1]["content"])
        if len(seen) == 1:
            return "我下一轮要点保存按钮"
        return json.dumps({"thought": "无动作", "actions": [], "done": True, "summary": "ok"})

    ca.set_model_caller(model)
    result = json.loads(computer_task("x", max_steps=4, time_limit_s=30))
    assert result["ok"] is True and result["steps"] == 2
    assert "不是合法 JSON" in seen[1]


def test_loop_hits_step_limit(monkeypatch):
    _patch_desktop(monkeypatch)
    monkeypatch.setattr(ct, "computer_batch", lambda steps: json.dumps({"ok": True, "executed": 1, "total": 1}))
    ca.set_model_caller(lambda m: json.dumps({"thought": "等", "actions": [{"tool": "wait", "seconds": 0}], "done": False}))
    result = json.loads(computer_task("永不完成", max_steps=3, time_limit_s=30))
    assert result["ok"] is False and result["done"] is False
    assert "达到步数上限 3" in result["reason"] and result["steps"] == 3
    assert result["reason_code"] == "max_steps"
    assert result["trace"][-1]["reason_code"] == "max_steps"


def test_loop_stops_on_emergency_stop(monkeypatch):
    _patch_desktop(monkeypatch)

    def fake_batch(steps):
        ct.emergency_stop("test")
        return json.dumps({"ok": False, "executed": 0, "total": 1, "result": "已急停"})

    monkeypatch.setattr(ct, "computer_batch", fake_batch)
    ca.set_model_caller(lambda m: json.dumps({"thought": "点", "actions": [{"tool": "click", "x": 1, "y": 1, "coord": "screen"}], "done": False}))
    result = json.loads(computer_task("x", max_steps=5, time_limit_s=30))
    assert result["ok"] is False and result["steps"] == 1 and "急停" in result["reason"]
    assert result["reason_code"] == "cancelled"


def test_loop_fail_flag_and_model_errors(monkeypatch):
    _patch_desktop(monkeypatch)
    monkeypatch.setattr(ct, "computer_batch", lambda steps: json.dumps({"ok": True, "executed": 0, "total": 0}))
    ca.set_model_caller(lambda m: json.dumps({"thought": "", "actions": [], "done": True, "fail": True, "summary": "找不到窗口"}))
    res = json.loads(computer_task("x", max_steps=3, time_limit_s=30))
    assert res["ok"] is False and res["failed"] is True and res["summary"] == "找不到窗口"
    assert res["reason_code"] == "failed"

    def boom(messages):
        raise RuntimeError("gateway down")

    ca.set_model_caller(boom)
    res2 = json.loads(computer_task("x", max_steps=3, time_limit_s=30))
    assert res2["ok"] is False and "模型" in res2["reason"] and res2["steps"] == 2
    assert res2["reason_code"] == "model_error"


def test_early_failures_include_reason_code(monkeypatch):
    _patch_desktop(monkeypatch)
    assert json.loads(computer_task(""))["reason_code"] == "invalid_request"
    assert json.loads(computer_task("x", max_steps="bad"))["reason_code"] == "invalid_request"
    assert json.loads(computer_task("x", perception="invalid"))["reason_code"] == "invalid_request"

    monkeypatch.setattr(ct, "IS_WINDOWS", False)
    assert json.loads(computer_task("x"))["reason_code"] == "unsupported_platform"

    monkeypatch.setattr(ct, "IS_WINDOWS", True)
    monkeypatch.setattr(ca, "_run_loop", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("loop exploded")))
    res = json.loads(computer_task("x"))
    assert res["ok"] is False and res["reason_code"] == "internal_error"
    assert "loop exploded" in res["error"]


def test_drops_invalid_and_excess_actions(monkeypatch):
    _patch_desktop(monkeypatch)
    recorded: list[list] = []

    def fake_batch(steps):
        recorded.append(json.loads(steps))
        return json.dumps({"ok": True, "executed": len(recorded[-1]), "total": len(recorded[-1])})

    monkeypatch.setattr(ct, "computer_batch", fake_batch)
    actions = [{"tool": "wait", "seconds": 0.01}] * 10 + [{"bad": 1}, "not a dict"]
    ca.set_model_caller(lambda m: json.dumps({"thought": "批量", "actions": actions, "done": False}) if not recorded
                        else json.dumps({"thought": "完", "actions": [], "done": True, "summary": "ok"}))
    res = json.loads(computer_task("x", max_steps=3, time_limit_s=30))
    assert res["ok"] is True
    assert len(recorded[0]) == ca._MAX_ACTIONS_PER_TURN == 8


def test_empty_goal_rejected():
    out = json.loads(computer_task("   "))
    assert out["ok"] is False and "goal" in out["error"]


# ---------------------------------------------------------------------------
# 视觉通路（P2 预热）
# ---------------------------------------------------------------------------

def test_vision_settings_need_all_three_vars(monkeypatch):
    assert ca._vision_settings() is None
    monkeypatch.setenv("YOAI_VISION_BASE_URL", "https://example.com/v1/")
    monkeypatch.setenv("YOAI_VISION_API_KEY", "k")
    assert ca._vision_settings() is None
    monkeypatch.setenv("YOAI_VISION_MODEL", "vl-model")
    cfg = ca._vision_settings()
    assert cfg == {"base": "https://example.com/v1", "key": "k", "model": "vl-model"}


def test_image_data_uri_and_message_attachment(tmp_path):
    from PIL import Image
    p = tmp_path / "shot.png"
    Image.new("RGB", (64, 32), (255, 0, 0)).save(p)
    uri = ca._image_data_uri(p, max_side=32)
    assert uri.startswith("data:image/jpeg;base64,") and len(uri) > 100
    assert ca._image_data_uri(tmp_path / "missing.png") == ""

    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "第 1 轮观察"},
    ]
    out = ca._messages_with_image(messages, str(p))
    assert messages[-1]["content"] == "第 1 轮观察"    # 原消息不被改
    parts = out[-1]["content"]
    assert parts[0] == {"type": "text", "text": "第 1 轮观察"}
    assert parts[1]["type"] == "image_url" and parts[1]["image_url"]["url"].startswith("data:image/jpeg")
    # 最后一条不是 user 时不乱附
    assert ca._messages_with_image([{"role": "assistant", "content": "x"}], str(p))[-1]["content"] == "x"


def test_vision_mode_sends_image_block_and_mentions_attachment(monkeypatch, tmp_path):
    _patch_desktop(monkeypatch)
    shot = tmp_path / "cap.png"
    from PIL import Image
    Image.new("RGB", (40, 30), (0, 255, 0)).save(shot)
    monkeypatch.setattr(ct, "screen_capture", lambda **kw: json.dumps(
        {"ok": True, "path": str(shot), "left": 0, "top": 0, "width": 2560, "height": 1600}))
    monkeypatch.setenv("YOAI_VISION_BASE_URL", "https://example.com/v1")
    monkeypatch.setenv("YOAI_VISION_API_KEY", "k")
    monkeypatch.setenv("YOAI_VISION_MODEL", "vl")
    seen: list[dict] = []

    def model(messages):
        seen.append(messages[-1])
        return json.dumps({"thought": "看截图", "actions": [], "done": True, "summary": "ok"})

    ca.set_model_caller(model)
    res = json.loads(computer_task("看看屏幕", max_steps=2, time_limit_s=30))
    assert res["ok"] is True
    last = seen[0]["content"]
    assert isinstance(last, list) and len(last) == 2
    assert "已附在本条消息末尾" in last[0]["text"]
    assert last[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


# ---------------------------------------------------------------------------
# P3 叠加层状态 / 暂停 / 停止
# ---------------------------------------------------------------------------

def _overlay_paths():
    base = Path(ct._out_dir())
    return base / "overlay_state.json", base / "overlay_control.json"


def test_overlay_state_written_during_run_and_cleared_after(monkeypatch):
    _patch_desktop(monkeypatch)
    def fake_batch(steps):
        for s in json.loads(steps):
            if ct._ACTION_HOOK:
                ct._ACTION_HOOK(s)
        return json.dumps({"ok": True, "executed": 1, "total": 1, "results": []})

    monkeypatch.setattr(ct, "computer_batch", fake_batch)
    seen: list[dict] = []

    def model(messages):
        state_path, _ = _overlay_paths()
        seen.append(json.loads(state_path.read_text(encoding="utf-8")))
        if len(seen) == 1:
            return json.dumps({"thought": "点输入框", "actions": [
                {"tool": "click", "x": 500, "y": 300, "coord": "screen"}], "done": False})
        return json.dumps({"thought": "完成", "actions": [], "done": True, "summary": "好了"})

    ca.set_model_caller(model)
    res = json.loads(computer_task("写点东西", max_steps=4, time_limit_s=30))
    assert res["ok"] is True
    # 第一轮模型调用时：正在运行、第 1 步
    assert seen[0]["active"] is True and seen[0]["status"] == "running"
    assert seen[0]["step"] == 1 and seen[0]["goal"] == "写点东西" and seen[0]["max_steps"] == 4
    # 第二轮模型调用时：上一轮的动作目标已写入（供高亮）
    assert seen[1]["thought"] == "点输入框"
    assert seen[1]["target"] == {"x": 500, "y": 300}
    # 结束后状态落盘为 done / active=false，动作钩子已还原
    state = json.loads(_overlay_paths()[0].read_text(encoding="utf-8"))
    assert state["active"] is False and state["status"] == "done" and state["summary"] == "好了"
    assert ct._ACTION_HOOK is None


def test_overlay_pause_resume_delays_batch(monkeypatch):
    import threading
    import time as _time

    _patch_desktop(monkeypatch)
    events: list[float] = []
    monkeypatch.setattr(ct, "computer_batch", lambda steps: (events.append(_time.time()), json.dumps(
        {"ok": True, "executed": 1, "total": 1, "results": []}))[1])
    _, ctrl = _overlay_paths()
    ctrl.parent.mkdir(parents=True, exist_ok=True)
    paused_at: list[float] = []

    def model(messages):
        if not paused_at:
            paused_at.append(_time.time())
            ctrl.write_text(json.dumps({"action": "pause"}), encoding="utf-8")

            def later():
                _time.sleep(0.35)
                ctrl.write_text(json.dumps({"action": "resume"}), encoding="utf-8")

            threading.Thread(target=later, daemon=True).start()
            return json.dumps({"thought": "点", "actions": [
                {"tool": "click", "x": 500, "y": 300, "coord": "screen"}], "done": False})
        return json.dumps({"thought": "完", "actions": [], "done": True, "summary": "ok"})

    ca.set_model_caller(model)
    res = json.loads(computer_task("x", max_steps=3, time_limit_s=30))
    assert res["ok"] is True
    assert events and events[0] - paused_at[0] >= 0.25   # 暂停生效后才执行动作
    assert not ctrl.exists()                              # 控制指令被消费后删除


def test_overlay_stop_button_aborts_before_actions(monkeypatch):
    _patch_desktop(monkeypatch)
    batches: list = []
    monkeypatch.setattr(ct, "computer_batch", lambda steps: (batches.append(steps), "{}")[1])
    _, ctrl = _overlay_paths()
    ctrl.parent.mkdir(parents=True, exist_ok=True)

    def model(messages):
        ctrl.write_text(json.dumps({"action": "stop"}), encoding="utf-8")
        return json.dumps({"thought": "点", "actions": [
            {"tool": "click", "x": 1, "y": 1, "coord": "screen"}], "done": False})

    ca.set_model_caller(model)
    res = json.loads(computer_task("x", max_steps=3, time_limit_s=30))
    assert res["ok"] is False and "急停" in res["reason"]
    assert batches == []                                  # 停止指令生效，动作没执行
    state = json.loads(_overlay_paths()[0].read_text(encoding="utf-8"))
    assert state["active"] is False and state["status"] == "stopped"


def test_overlay_control_only_in_estop_cases_and_hook_isolated(monkeypatch):
    # 直接单测 _target_of_step：norm 坐标需要截图基准，无基准时返回 None 不抛异常
    ct.set_last_capture(None)
    assert ca._target_of_step({"tool": "click", "x": 500, "y": 500, "coord": "norm"}) is None
    assert ca._target_of_step({"tool": "click", "x": 123, "y": 456, "coord": "screen"}) == {"x": 123, "y": 456}
    assert ca._target_of_step({"tool": "type", "text": "hi"}) is None
    ca._overlay_write(active=True, status="running")
    assert (_overlay_paths()[0]).is_file()


# ---------------------------------------------------------------------------
# 注册、权限与安全
# ---------------------------------------------------------------------------

def test_spec_registration_permissions_and_tags(tmp_path, monkeypatch):
    specs = computer_task_specs(tmp_path)
    assert [s.name for s in specs] == ["computer_task"]
    s = specs[0]
    assert s.description and s.input_schema.get("type") == "object"
    assert "goal" in s.input_schema.get("properties", {})

    import yoai.bootstrap as boot
    from yoai.scheduler.policy import NEVER_UNATTENDED, is_never_allowed
    from yoai.subagent import SUBAGENT_EXCLUDED_TOOLS
    from yoai.evidence.tags import TOOL_TAGS_EXACT

    assert "computer_task" not in boot._SMART_ALLOWED
    assert "computer_task" not in boot._READONLY_ALLOWED
    assert "computer_task" in NEVER_UNATTENDED and is_never_allowed("computer_task")
    assert "computer_task" in SUBAGENT_EXCLUDED_TOOLS
    assert TOOL_TAGS_EXACT["computer_task"] == "computer"

    # agent.list_tools() 默认带 computer_task；YOAI_COMPUTER=0 关闭
    from yoai.agent import YoAiAgent
    from yoai.demo_model import DemoModel
    agent = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "a1", temporal_memory=False,
                      builtin_tools=True, workspace_root=tmp_path / "ws")
    assert "computer_task" in agent.list_tools()
    monkeypatch.setenv("YOAI_COMPUTER", "0")
    off = YoAiAgent(model=DemoModel(), data_dir=tmp_path / "a2", temporal_memory=False,
                    builtin_tools=True, workspace_root=tmp_path / "ws2")
    assert "computer_task" not in off.list_tools()


@pytest.mark.skipif(not ct.IS_WINDOWS, reason="SendInput 仅 Windows")
def test_password_focus_refuses_typing(monkeypatch):
    class Rec:
        flat: list = []

        def __call__(self, events):
            self.flat.extend(events)
            return len(events)

    rec = Rec()
    monkeypatch.setattr(ct, "_send_inputs", rec)
    monkeypatch.setattr(ct, "_focused_is_password", lambda: True)
    out = json.loads(ct.key_action("type", text="secret"))
    assert out["ok"] is False and "密码框" in out["error"]
    assert not rec.flat
    batch = json.loads(ct.computer_batch(json.dumps([{"tool": "type", "text": "secret"}])))
    assert batch["ok"] is False and batch["executed"] == 1
    assert not rec.flat


def test_loop_focus_guard_skips_actions_when_foreground_changed(monkeypatch):
    """观察后前台窗口被切走：本轮动作不执行，提示模型重新观察。"""
    _patch_desktop(monkeypatch)
    batches: list = []
    monkeypatch.setattr(ct, "computer_batch", lambda steps: (batches.append(steps), "{}")[1])
    monkeypatch.setattr(ca, "_current_foreground", lambda: {"handle": 2, "title": "别的窗口"})
    prompts: list[str] = []

    def model(messages):
        prompts.append(messages[-1]["content"])
        return json.dumps({"thought": "点", "actions": [
            {"tool": "click", "x": 1, "y": 1, "coord": "screen"}], "done": False})

    ca.set_model_caller(model)
    res = json.loads(computer_task("x", max_steps=2, time_limit_s=30))
    assert batches == [] and res["ok"] is False
    assert any(t.get("focus_changed") for t in res["trace"])
    assert "前台窗口在决策期间发生了变化" in prompts[1]

    # 关闭守卫后照常执行
    monkeypatch.setenv("YOAI_COMPUTER_FOCUS_GUARD", "0")
    res2 = json.loads(computer_task("x", max_steps=2, time_limit_s=30))
    assert len(batches) == 2 and not any(t.get("focus_changed") for t in res2["trace"])


def test_loop_stops_when_same_side_effect_action_repeats_unchanged(monkeypatch):
    """界面不变且重复同一个有副作用动作 → 判定卡住提前停止，不再空烧步数。"""
    _patch_desktop(monkeypatch)
    batches: list = []
    monkeypatch.setattr(ct, "computer_batch", lambda steps: (batches.append(steps), json.dumps(
        {"ok": True, "executed": 1, "total": 1, "results": []}))[1])
    ca.set_model_caller(lambda m: json.dumps({"thought": "点保存", "actions": [
        {"tool": "click", "x": 9, "y": 9, "coord": "screen"}], "done": False}))
    res = json.loads(computer_task("x", max_steps=6, time_limit_s=30))
    assert res["ok"] is False and "疑似卡住" in res["reason"]
    assert res["reason_code"] == "stuck" and res["trace"][-1]["reason_code"] == "stuck"
    assert res["steps"] == 3 and len(batches) == 2  # 第 3 轮识别为重复后不再执行


def test_loop_wait_action_does_not_trip_stuck_guard(monkeypatch):
    """等待类动作不参与卡死判定（由步数上限兜底）。"""
    _patch_desktop(monkeypatch)
    monkeypatch.setattr(ct, "computer_batch", lambda steps: json.dumps(
        {"ok": True, "executed": 1, "total": 1}))
    ca.set_model_caller(lambda m: json.dumps({"thought": "等", "actions": [
        {"tool": "wait", "seconds": 0}], "done": False}))
    res = json.loads(computer_task("x", max_steps=4, time_limit_s=30))
    assert "达到步数上限 4" in res["reason"] and res["steps"] == 4


def test_loop_trace_records_tools_model_and_batch_failure(monkeypatch):
    _patch_desktop(monkeypatch)
    monkeypatch.setattr(ct, "computer_batch", lambda steps: json.dumps({
        "ok": False, "executed": 1, "total": 2,
        "results": [
            {"index": 0, "tool": "click", "ok": True},
            {"index": 1, "tool": "type", "ok": False, "error": "输入框未聚焦"},
        ],
    }))
    ca.set_model_caller(lambda m: json.dumps({
        "thought": "先点再输入",
        "actions": [
            {"tool": "click", "x": 1, "y": 1, "coord": "screen"},
            {"tool": "type", "text": "hi"},
        ],
        "done": True, "summary": "试过了",
    }))
    res = json.loads(computer_task("x", max_steps=2, time_limit_s=30))
    step = res["trace"][0]
    assert step["tools"] == ["click", "type"]
    assert step["model"]["source"] == "custom" and step["model"]["elapsed_ms"] >= 0
    assert step["batch"]["ok"] is False and step["batch"]["executed"] == 1
    assert step["batch"]["total"] == 2 and step["batch"]["elapsed_ms"] >= 0
    assert "输入框未聚焦" in step["batch"]["error"]
    assert step["batch"]["failed"][0]["tool"] == "type"
    assert res["model_stats"]["calls"] == 1 and res["model_stats"]["failures"] == 0
    assert res["tools_executed"] == 1 and res["reason_code"] == "done"


def test_loop_model_budget_error_stops_with_timeout_reason_code(monkeypatch):
    _patch_desktop(monkeypatch)

    def boom(m):
        raise RuntimeError("模型调用超时：剩余时间预算不足（deadline exceeded）")

    ca.set_model_caller(boom)
    res = json.loads(computer_task("x", max_steps=3, time_limit_s=30))
    assert res["ok"] is False and res["steps"] == 1
    assert res["reason_code"] == "timeout" and "预算不足" in res["reason"]
    assert res["trace"][0]["model"]["ok"] is False
    assert res["model_stats"]["failures"] == 1


def test_loop_accepts_failover_attempts_list_in_model_meta(monkeypatch):
    """sync_caller 成功 meta 的 attempts 是尝试记录列表，遥测不能把它当 int 而崩掉。"""
    _patch_desktop(monkeypatch)
    monkeypatch.setattr(ct, "computer_batch", lambda steps: json.dumps({
        "ok": True, "executed": 0, "total": 0}))

    def fake_default(messages, *, deadline_monotonic=None):
        ca._LAST_MODEL_META = {
            "ok": True, "source": "failover_sync", "elapsed_ms": 12,
            "attempts": [{"provider": "p-a", "ok": False}, {"provider": "p-b", "ok": True}],
            "call": {"attempts": 1, "elapsed_ms": 12},
        }
        return json.dumps({"thought": "完成", "actions": [], "done": True, "summary": "ok"})

    monkeypatch.setattr(ca, "_default_model_call", fake_default)
    res = json.loads(computer_task("x", max_steps=2, time_limit_s=30))
    assert res["ok"] is True and res["reason_code"] == "done"
    assert len(res["trace"][0]["model"]["attempts"]) == 2
    assert res["model_stats"]["calls"] == 1
    assert res["model_stats"]["retried_calls"] == 1


def test_collect_uia_nodes_marks_password():
    rect = type("R", (), {"left": 0, "top": 0, "right": 100, "bottom": 30})()

    class Node:
        Name = "密码"
        ControlTypeName = "EditControl"
        BoundingRectangle = rect
        IsEnabled = True
        IsPassword = True

        def GetChildren(self):
            return []

    nodes = ct._collect_uia_nodes(Node(), 5)
    assert len(nodes) == 1 and nodes[0].get("password") is True


def test_filter_elements_drops_unnamed_image_label_keeps_named_icon():
    fg_rect = {"left": 80, "top": 60, "width": 562, "height": 476}
    raw = [
        {"type": "ImageControl", "name": "", "rect": {"left": 301, "top": 246, "width": 120, "height": 27}, "enabled": True},
        {"type": "EditControl", "name": "", "rect": {"left": 224, "top": 184, "width": 274, "height": 48}, "enabled": True},
        {"type": "ImageControl", "name": "搜索图标", "rect": {"left": 200, "top": 184, "width": 20, "height": 20}, "enabled": True},
    ]
    filtered = ca._filter_elements(raw, fg_rect, max_n=10)
    names = [(e["type"], e["name"]) for e in filtered]
    assert ("ImageControl", "") not in names
    assert ("EditControl", "") in names and ("ImageControl", "搜索图标") in names