import json, time
from pathlib import Path
import pytest

import yoai.computer_agent as ca
import yoai.computer_tools as ct


@pytest.fixture(autouse=True)
def _clean_overlay(tmp_path, monkeypatch):
    monkeypatch.setenv("YOAI_OVERLAY_DIR", str(tmp_path))
    ca._PENDING_STEERS.clear()
    ca._STEER_HISTORY.clear()
    ca._OVERLAY_STATE = {}
    ca._TASK_STARTED_AT = time.time()
    yield
    ca._PENDING_STEERS.clear()
    ca._STEER_HISTORY.clear()
    ca._OVERLAY_STATE = {}
    ca._TASK_STARTED_AT = 0.0


def test_steer_queue_collect_multiple_and_consume_once(tmp_path):
    q = tmp_path / "overlay_steer.jsonl"
    lines = [json.dumps({"text": "先别点那个按钮"}, ensure_ascii=False), "bad-json-line", json.dumps({"text": "改去保存当前文档"}, ensure_ascii=False)]
    q.write_text(chr(10).join(lines) + chr(10), encoding="utf-8")
    got = ca._collect_steer()
    assert got == ["先别点那个按钮", "改去保存当前文档"]
    assert not q.exists()
    assert ca._collect_steer() == []
    q.write_text(json.dumps({"text": "第三条插话"}, ensure_ascii=False) + chr(10), encoding="utf-8")
    assert ca._collect_steer() == ["第三条插话"]
    st = json.loads((tmp_path / "overlay_state.json").read_text(encoding="utf-8"))
    assert st["steer_last"] == "第三条插话" and st["steer_count"] == 3
    assert st["elapsed_s"] >= 0 and "started_at" in st


def test_steer_injected_into_next_prompt_and_log(monkeypatch):
    seen_prompts = []
    calls = {"n": 0}

    def fake_loop_obs(goal, step, last_result, task_info, monitor, vision_configured, vision_escalate, last_vision_sig, zoom_cap=None):
        return f"观察第{step}轮", {"capture": {}, "elements": []}, False, None

    monkeypatch.setattr(ca, "_loop_observe", fake_loop_obs)
    monkeypatch.setattr(ct, "computer_batch", lambda steps: json.dumps({"ok": True, "executed": 1, "total": 1, "results": []}))
    monkeypatch.setattr(ct, "desktop_tree", lambda max_elements=60: json.dumps({"ok": True, "elements": []}))
    monkeypatch.setattr(ct, "screen_info", lambda: json.dumps({"ok": True, "platform": "windows", "foreground_window": {"handle": 1, "title": "t", "process": "p", "rect": {"left": 0, "top": 0, "width": 800, "height": 600}}}))

    def fake_model(messages):
        calls["n"] += 1
        seen_prompts.append(messages[-1]["content"])
        if calls["n"] == 1:
            body = json.dumps({"text": "不要点关闭按钮"}, ensure_ascii=False) + chr(10) + json.dumps({"text": "改成输入hello"}, ensure_ascii=False) + chr(10)
            Path(ca._overlay_dir() / "overlay_steer.jsonl").write_text(body, encoding="utf-8")
            return json.dumps({"thought": "点一下", "actions": [{"tool": "click", "x": 5, "y": 5, "coord": "screen"}], "done": False})
        return json.dumps({"thought": "已按插话调整", "actions": [], "done": True, "summary": "完成"})

    ca.set_model_caller(fake_model)
    try:
        out = json.loads(ca.computer_task("帮我点一下屏幕", max_steps=4, time_limit_s=20))
    finally:
        ca.set_model_caller(None)
    assert out["ok"] is True
    assert len(seen_prompts) == 2
    assert "用户实时插话指挥" in seen_prompts[1]
    assert "不要点关闭按钮" in seen_prompts[1] and "改成输入hello" in seen_prompts[1]
    assert out["steer_log"] == ["不要点关闭按钮", "改成输入hello"]


def test_steer_cleared_on_new_task_and_while_paused(monkeypatch, tmp_path):
    q = tmp_path / "overlay_steer.jsonl"
    q.write_text(json.dumps({"text": "旧任务残留插话"}, ensure_ascii=False) + chr(10), encoding="utf-8")
    ca._overlay_clear_control()
    assert not q.exists()

    monkeypatch.setattr(ca, "_PAUSED", True)
    real_sleep = time.sleep
    fired = {"done": False}
    def fake_sleep(s):
        if not fired["done"]:
            fired["done"] = True
            q.write_text(json.dumps({"text": "暂停期间插话：先点左上角"}, ensure_ascii=False) + chr(10), encoding="utf-8")
            (tmp_path / "overlay_control.json").write_text('{"action": "resume"}', encoding="utf-8")
        real_sleep(0.01)
    monkeypatch.setattr(time, "sleep", fake_sleep)
    ca._wait_while_paused(time.time(), 30)
    assert ca._PAUSED is False
    assert "暂停期间插话：先点左上角" in ca._PENDING_STEERS
