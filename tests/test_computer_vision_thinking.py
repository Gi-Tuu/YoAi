"""电脑视觉快速思考链模式（auto / fast / thinking）与自动精度兜底测试。"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai import computer_agent as ca  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    monkeypatch.setenv("YOAI_VISION_BASE_URL", "http://fake-vision.local/v1")
    monkeypatch.setenv("YOAI_VISION_MODEL", "dots-vision-test")
    monkeypatch.setenv("YOAI_VISION_API_KEY", "sk-test")
    monkeypatch.delenv("YOAI_COMPUTER_VISION_MODE", raising=False)
    monkeypatch.setattr(ca, "_MODEL_CALLER", None)
    yield
    ca.set_model_caller(None)


def test_vision_thinking_plan_modes():
    assert ca._vision_thinking_plan("auto") == {
        "disable_thinking": True, "max_tokens": 900,
        "think_mode": "auto_fast", "timeout_cap_s": 30.0,
    }
    p_esc = ca._vision_thinking_plan("auto", escalate=True)
    assert p_esc["disable_thinking"] is False and p_esc["max_tokens"] == 1800
    assert p_esc["think_mode"] == "auto_escalate" and p_esc["timeout_cap_s"] == 45.0

    p_fast = ca._vision_thinking_plan("fast", escalate=True)
    assert p_fast["disable_thinking"] is True and p_fast["think_mode"] == "fast"

    p_think = ca._vision_thinking_plan("thinking", escalate=False)
    assert p_think == {
        "disable_thinking": False, "max_tokens": 3000,
        "think_mode": "thinking", "timeout_cap_s": None,
    }
    assert ca._vision_thinking_plan("garbage")["think_mode"] == "auto_fast"


def test_vision_model_call_payload_contains_enable_thinking_false(monkeypatch):
    captured: list[dict] = []

    def fake_post(url, payload, headers, timeout_s):
        captured.append(payload)
        return {"choices": [{"message": {"content": '{"done": true}', "reasoning_content": ""}}],
                "usage": {"total_tokens": 100}}

    import yoai.models.http_base as hb
    monkeypatch.setattr(hb, "post_json", fake_post)

    out_fast = ca._call_model(
        [{"role": "user", "content": "看屏幕"}], use_vision=True,
        deadline_monotonic=time.monotonic() + 10, disable_thinking=True, max_tokens=900)
    assert out_fast == '{"done": true}'
    assert captured[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert captured[0]["max_tokens"] == 900

    out_think = ca._call_model(
        [{"role": "user", "content": "看屏幕"}], use_vision=True,
        deadline_monotonic=time.monotonic() + 10, disable_thinking=False, max_tokens=3000)
    assert out_think == '{"done": true}'
    assert "chat_template_kwargs" not in captured[1]
    assert captured[1]["max_tokens"] == 3000


def test_invoke_model_step_deadline_cap_and_legacy_mock(monkeypatch):
    seen_deadlines: list[float] = []

    def modern_call(msgs, use_vision=False, deadline_monotonic=None,
                    disable_thinking=None, max_tokens=None):
        seen_deadlines.append(deadline_monotonic)
        ca._LAST_MODEL_META = {"ok": True, "elapsed_ms": 10}
        return '{"done": true}'

    monkeypatch.setattr(ca, "_call_model", modern_call)
    t0 = time.monotonic()
    stats = {"calls": 0, "failures": 0, "retried_calls": 0, "total_ms": 0}
    _raw, meta, err = ca._invoke_model_step(
        [], True, t0, t0 + 200, stats,
        disable_thinking=True, max_tokens=900, timeout_cap_s=30)
    assert err == "" and meta["disable_thinking"] is True
    assert abs(seen_deadlines[0] - (t0 + 30)) < 0.01

    # 旧三参 mock（不认识 disable_thinking）应回退兼容而不报错
    legacy_calls = []

    def legacy_call(msgs, use_vision=False, deadline_monotonic=None):
        legacy_calls.append(use_vision)
        ca._LAST_MODEL_META = {"ok": True}
        return '{"done": true}'

    monkeypatch.setattr(ca, "_call_model", legacy_call)
    _raw2, _meta2, err2 = ca._invoke_model_step(
        [], True, t0, t0 + 50, stats, disable_thinking=True, max_tokens=900)
    assert err2 == "" and legacy_calls == [True]

    # 业务 TypeError（非 unexpected keyword）不允许被吞掉重试
    def buggy_call(msgs, **kwargs):
        raise TypeError("boom inside caller")

    monkeypatch.setattr(ca, "_call_model", buggy_call)
    raw3, _m3, err3 = ca._invoke_model_step(
        [], True, t0, t0 + 50, stats, disable_thinking=True)
    assert raw3 == "" and "boom inside caller" in err3


def _run_loop_with_fake_desktop(monkeypatch, model_outputs, batch_no_change_streaks):
    """离线跑 _run_loop_inner（强制 attach=True），返回 (结果 dict, 每轮 disable_thinking 列表)。"""
    thinking_flags: list[bool | None] = []
    script = list(model_outputs)
    batch_states = list(batch_no_change_streaks)

    def fake_vision(messages, *, deadline_monotonic=None, max_tokens=3000, disable_thinking=False):
        thinking_flags.append(disable_thinking)
        ca._LAST_MODEL_META = {"ok": True, "elapsed_ms": 5}
        if not script:
            return '{"thought":"收工","actions":[],"done":true,"summary":"完成"}'
        return script.pop(0)

    monkeypatch.setattr(ca, "_vision_model_call", fake_vision)
    monkeypatch.setattr(ca, "_should_attach_vision", lambda *a, **k: (True, "test"))
    monkeypatch.setattr(ca, "_som_image_path", lambda *a, **k: "")
    monkeypatch.setattr(ca, "_messages_with_image", lambda msgs, path: msgs)
    monkeypatch.setattr(ca, "_capture_signature", lambda: b"sig")
    monkeypatch.setattr(ca, "_focus_guard_enabled", lambda: False)

    def fake_observe(goal, step, last_result, **kwargs):
        return "观察：有按钮 e1", {
            "fg_handle": 1, "fg_title": "测试窗",
            "elements": [{"ref": "e1", "type": "按钮", "name": "确定"}],
            "elements_sig": f"esig-{step}",
            "capture": {"path": "", "left": 0, "top": 0, "width": 1920, "height": 1080},
        }

    monkeypatch.setattr(ca, "_observe", fake_observe)

    def fake_batch(actions, side_effect, pre_sig, obs_meta, monitor, remaining,
                   no_change_streak, vision_escalate, step_record, **kwargs):
        step_record["ok"] = True
        step_record["batch"] = {"ok": True}
        nc = batch_states.pop(0) if batch_states else 0
        return ("已执行", len(actions), nc, False)

    monkeypatch.setattr(ca, "_run_action_batch", fake_batch)
    monkeypatch.setattr(ca, "_overlay_write", lambda **kw: None)
    monkeypatch.setattr(ca, "_overlay_clear_control", lambda: None)

    out = json.loads(ca.computer_task("点击测试按钮完成操作", max_steps=6, time_limit_s=30,
                                     perception="vision"))
    return out, thinking_flags


def test_auto_mode_pure_click_focus_no_change_stays_fast(monkeypatch):
    """纯 click 聚焦输入框几乎不改像素，连续无变化也不触发慢思考兜底。"""
    monkeypatch.setenv("YOAI_COMPUTER_VISION_MODE", "auto")
    out, flags = _run_loop_with_fake_desktop(
        monkeypatch,
        model_outputs=[
            '{"thought":"点输入框","actions":[{"tool":"click","ref":"e1"}],"done":false}',
            '{"thought":"再点一下确保聚焦","actions":[{"tool":"click","ref":"e1"}],"done":false}',
            '{"thought":"已成功","actions":[],"done":true,"summary":"已聚焦"}',
        ],
        batch_no_change_streaks=[1, 2],
    )
    assert out["done"] is True and out["ok"] is True
    assert flags == [True, True, True]


def test_auto_mode_escalates_on_input_no_change_then_returns_to_fast(monkeypatch):
    monkeypatch.setenv("YOAI_COMPUTER_VISION_MODE", "auto")
    out, flags = _run_loop_with_fake_desktop(
        monkeypatch,
        model_outputs=[
            '{"thought":"输入验证码","actions":[{"tool":"type","text":"1234"}],"done":false}',
            '{"thought":"再输一次试试","actions":[{"tool":"type","text":"1234"}],"done":false}',
            '{"thought":"输入两轮仍没变，细看原因","actions":[{"tool":"click","ref":"e1"}],"done":false}',
            '{"thought":"已成功","actions":[],"done":true,"summary":"已完成"}',
        ],
        batch_no_change_streaks=[1, 2, 0],
    )
    assert out["done"] is True and out["ok"] is True
    # 单轮小变化保持 fast → 键盘输入连续 2 轮无变化触发第 3 轮带思考兜底 → 生效后恢复 fast
    assert flags == [True, True, False, True]


def test_auto_mode_escalate_circuit_breaker_after_consecutive_failures(monkeypatch):
    """思考兜底轮自身连续报错（如超时返回空）时，最多连续 2 轮思考兜底后强制回 fast。"""
    monkeypatch.setenv("YOAI_COMPUTER_VISION_MODE", "auto")
    out, flags = _run_loop_with_fake_desktop(
        monkeypatch,
        model_outputs=[
            "非 JSON 输出",          # 第1轮 fast 解析失败 → 触发兜底
            "思考兜底仍非 JSON",     # 第2轮兜底失败 → 允许第2次连续兜底
            "第三次仍非 JSON",       # 第3轮兜底仍失败 → 熔断回 fast
            '{"thought":"成功","actions":[],"done":true,"summary":"完成"}',
        ],
        batch_no_change_streaks=[],
    )
    # 注意：连续非 JSON 输出第 4 轮前会因 model_failures 逻辑或正常返回终止；
    # 校验 disable_thinking 序列符合「True 直出 → False 思考 → False 思考 → True 回 fast」
    assert flags[:4] == [True, False, False, True]


def test_auto_mode_escalates_on_parse_error(monkeypatch):
    monkeypatch.setenv("YOAI_COMPUTER_VISION_MODE", "auto")
    out, flags = _run_loop_with_fake_desktop(
        monkeypatch,
        model_outputs=[
            "抱歉，我暂时无法完成该请求",  # 非 JSON → 下一轮带思考重试
            '{"thought":"收工","actions":[],"done":true,"summary":"完成"}',
        ],
        batch_no_change_streaks=[],
    )
    assert out["done"] is True
    assert flags == [True, False]


@pytest.mark.parametrize("mode,expected_flags", [
    ("fast", [True, True, True, True]),
    ("thinking", [False, False, False, False]),
])
def test_fast_and_thinking_modes_keep_fixed_policy(monkeypatch, mode, expected_flags):
    monkeypatch.setenv("YOAI_COMPUTER_VISION_MODE", mode)
    out, flags = _run_loop_with_fake_desktop(
        monkeypatch,
        model_outputs=[
            '{"thought":"点","actions":[{"tool":"click","ref":"e1"}],"done":false}',
            '{"thought":"再点","actions":[{"tool":"click","ref":"e1"}],"done":false}',
            '{"thought":"继续点","actions":[{"tool":"click","ref":"e1"}],"done":false}',
            '{"thought":"收工","actions":[],"done":true,"summary":"ok"}',
        ],
        batch_no_change_streaks=[1, 2, 3],
    )
    assert out["done"] is True
    assert flags == expected_flags


def test_vision_sticky_keeps_fast_vision_after_first_attach(monkeypatch):
    """auto/fast 模式首轮附过图后，即使画面签名未变且非 vision_prefer，也不跳回慢速纯文本轮。"""
    monkeypatch.setenv("YOAI_COMPUTER_VISION_MODE", "auto")
    attach_flags: list[bool] = []
    orig_invoke = ca._invoke_model_step

    def spy_invoke(call_messages, attach, call_started, call_deadline, model_stats, **kwargs):
        attach_flags.append(bool(attach))
        return orig_invoke(call_messages, attach, call_started, call_deadline, model_stats, **kwargs)

    monkeypatch.setattr(ca, "_invoke_model_step", spy_invoke)

    calls = {"n": 0}

    def flip_flop(*a, **k):
        calls["n"] += 1
        # 第1轮 True（建立 last_vision_sig），后续轮按老省 token 策略尝试返回 False
        return (True, "t") if calls["n"] == 1 else (False, "same sig")

    monkeypatch.setattr(ca, "_should_attach_vision", flip_flop)
    out, flags = _run_loop_with_fake_desktop(
        monkeypatch,
        model_outputs=[
            '{"thought":"先点一下","actions":[{"tool":"click","ref":"e1"}],"done":false}',
            '{"thought":"点完了","actions":[{"tool":"click","ref":"e1"}],"done":false}',
            '{"thought":"收工","actions":[],"done":true,"summary":"ok"}',
        ],
        batch_no_change_streaks=[0, 0],
    )
    assert out["done"] is True
    assert attach_flags == [True, True, True]
    assert all(f is True for f in flags)

def test_default_model_call_fast_text_direct_and_fallback(monkeypatch):
    """文本决策轮关思考直连：带 enable_thinking=False 直出；异常时回退带思考韧性层。"""
    import yoai.models.http_base as hb
    monkeypatch.setenv("YOAI_BASE_URL", "http://main-gw.local/v1")
    monkeypatch.setenv("YOAI_API_KEY", "sk-main")
    monkeypatch.setenv("YOAI_MODEL", "dots-main")
    monkeypatch.setenv("YOAI_MODEL_BACKEND", "openai")
    seen_payloads = []

    def ok_post(url, payload, headers, timeout_s):
        seen_payloads.append((url, payload))
        return {"choices": [{"message": {"content": '{"thought":"ok","actions":[]}'}}]}

    monkeypatch.setattr(hb, "post_json", ok_post)
    out = ca._default_model_call([{"role": "user", "content": "点按钮"}],
                                 deadline_monotonic=time.monotonic() + 30,
                                 disable_thinking=True, max_tokens=900)
    assert out == '{"thought":"ok","actions":[]}'
    assert seen_payloads[0][0] == "http://main-gw.local/v1/chat/completions"
    assert seen_payloads[0][1]["chat_template_kwargs"] == {"enable_thinking": False}

    # 直连抛错 → 回退 call_chat_with_failover，并在 meta 标记 fast_text_fallback
    def fail_post(url, payload, headers, timeout_s):
        raise RuntimeError("connection reset")

    fallback_called = []

    def fake_failover(msgs, **kwargs):
        fallback_called.append(kwargs.get("max_tokens"))
        return '{"thought":"fb","actions":[]}', {"ok": True, "source": "failover_sync"}

    monkeypatch.setattr(hb, "post_json", fail_post)
    import yoai.models.sync_caller as sc
    monkeypatch.setattr(sc, "call_chat_with_failover", fake_failover)
    out2 = ca._default_model_call([{"role": "user", "content": "点按钮"}],
                                  deadline_monotonic=time.monotonic() + 30,
                                  disable_thinking=True, max_tokens=900)
    assert out2 == '{"thought":"fb","actions":[]}'
    assert fallback_called == [900]
    assert ca._LAST_MODEL_META.get("fast_text_fallback") is True
