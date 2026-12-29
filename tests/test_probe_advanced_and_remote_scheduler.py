"""探针高级能力（POST/请求头/证书临期/变慢基线）与手机无状态遥控定时任务测试。"""

from __future__ import annotations

import asyncio
import time

import pytest

from yoai.scheduler.models import Job
from yoai.scheduler.probe import build_probe_spec, run_probe


def _make_job(probe: dict) -> Job:
    return Job.from_dict({
        "name": "测试探针",
        "prompt": "检查",
        "trigger": {"kind": "interval", "every_s": 300},
        "probe": probe,
    })


class TestProbeAdvanced:
    def test_post_json_and_headers_passed_without_leaking_secret(self):
        captured = {}

        def fetcher(url, timeout_s, proxy, *, method="GET", headers=None, body=""):
            captured.update(method=method, headers=dict(headers or {}), body=body, proxy=proxy)
            return 200, '{"ok": true}', ""

        spec = build_probe_spec(
            ["https://api.example.com/health"], method="POST",
            headers={"Authorization": "Bearer SECRET_TOKEN_123"}, body='{"ping":1}',
        )
        assert spec["method"] == "POST"
        assert spec["headers"]["Content-Type"] == "application/json"
        out = run_probe(spec, {}, fetch_fn=fetcher, proxy_fallback="")
        assert out.triggered is False
        assert out.ok is True
        assert captured["method"] == "POST"
        assert captured["headers"]["Authorization"] == "Bearer SECRET_TOKEN_123"
        assert captured["body"] == '{"ping":1}'
        # 正常摘要不含敏感 token
        assert "SECRET_TOKEN_123" not in out.summary

        # 异常唤醒时 prompt_context 也绝不泄露 Authorization 明文
        out_bad = run_probe(spec, out.next_state,
                            fetch_fn=lambda u, t, p, **kw: (500, "err", "HTTP 500"),
                            proxy_fallback="")
        assert out_bad.triggered is True
        assert "SECRET_TOKEN_123" not in out_bad.prompt_context
        assert "Authorization" in out_bad.prompt_context  # 只告知请求头键名

    def test_legacy_3arg_fetcher_compatible(self):
        def legacy(url, timeout_s, proxy):
            return 200, "ok", ""

        spec = build_probe_spec(["https://example.com"], method="POST", body="a=1")
        out = run_probe(spec, {}, fetch_fn=legacy, proxy_fallback="")
        assert out.triggered is False

    def test_tls_warn_days_triggers_only_below_threshold(self):
        spec = build_probe_spec(["https://example.com"], tls_warn_days=14)
        # 30 天正常
        ok = run_probe(spec, {}, fetch_fn=lambda u, t, p: (200, "ok", ""),
                       proxy_fallback="", tls_check_fn=lambda u: 30)
        assert ok.triggered is False
        # 9 天临期触发，且只在证书预警开启时触发
        low = run_probe(spec, {}, fetch_fn=lambda u, t, p: (200, "ok", ""),
                        proxy_fallback="", tls_check_fn=lambda u: 9)
        assert low.triggered is True
        assert "证书仅剩 9 天" in low.prompt_context
        # 未开启 tls_warn_days 时即使 9 天也不检查
        off_spec = build_probe_spec(["https://example.com"])
        off = run_probe(off_spec, {}, fetch_fn=lambda u, t, p: (200, "ok", ""),
                        proxy_fallback="", tls_check_fn=lambda u: 9)
        assert off.triggered is False

    def test_instant_zero_ms_samples_ignored_by_baseline(self):
        spec = build_probe_spec(["https://example.com"], slowdown_factor=3.0)
        st = {}
        for _ in range(6):
            out = run_probe(spec, st, fetch_fn=lambda u, t, p: (200, "ok", ""), proxy_fallback="")
            assert out.triggered is False
            st = out.next_state
        # 亚毫秒级返回被 int() 取整为 0ms，不纳入变慢基线，防止后续正常几毫秒响应误报
        assert st["latencies"]["https://example.com"] == []

    def test_slowdown_detection_via_clock_offset(self, monkeypatch):
        import yoai.scheduler.probe as probe_mod

        spec = build_probe_spec(["https://example.com"], slowdown_factor=3.0)
        fake_now = [1000.0]
        monkeypatch.setattr(probe_mod.time, "monotonic", lambda: fake_now[0])
        # 每轮耗时 100ms（不足 100ms 中位数下限过滤，所以用 200ms 基线）
        st = {}
        for _ in range(4):
            def f(url, timeout_s, proxy):
                fake_now[0] += 0.2  # 200ms
                return 200, "ok", ""
            out = run_probe(spec, st, fetch_fn=f, proxy_fallback="")
            assert out.triggered is False, out.prompt_context
            st = out.next_state

        # 小幅波动 700ms：>3*200=600 但 <1500ms 绝对下限 → 不报变慢
        def small_spike(url, timeout_s, proxy):
            fake_now[0] += 0.7
            return 200, "ok", ""
        out_small = run_probe(spec, st, fetch_fn=small_spike, proxy_fallback="")
        assert out_small.triggered is False
        # 大幅变慢 2500ms：>max(1500, 600) → 触发变慢预警，且基线不被污染
        def big_spike(url, timeout_s, proxy):
            fake_now[0] += 2.5
            return 200, "ok", ""
        out_big = run_probe(spec, st, fetch_fn=big_spike, proxy_fallback="")
        assert out_big.triggered is True
        assert "响应明显变慢" in out_big.prompt_context
        assert out_big.next_state["latencies"]["https://example.com"] == [200, 200, 200, 200]

    def test_job_validate_preserves_advanced_probe_fields(self):
        job = _make_job({
            "urls": ["https://api.example.com/h"], "method": "post",
            "headers": {"X-Key": "v1"}, "body": '{"a":1}',
            "tls_warn_days": 21, "slowdown_factor": 2.5,
        })
        job.validate()
        assert job.probe["method"] == "POST"
        assert job.probe["headers"]["X-Key"] == "v1"
        assert job.probe["headers"]["Content-Type"] == "application/json"
        assert job.probe["body"] == '{"a":1}'
        assert job.probe["tls_warn_days"] == 21
        assert job.probe["slowdown_factor"] == 2.5
        assert job.watch_mode is True and job.idle_only is False

    def test_build_probe_spec_rejects_bad_method_or_header_injection(self):
        with pytest.raises(ValueError):
            build_probe_spec(["https://a.com"], method="DELETE")
        with pytest.raises(ValueError):
            build_probe_spec(["https://a.com"], headers={"X-Ok": "val\r\nX-Inject: bad"})


class TestMobileSchedulerRemoteControl:
    def _make_mixin(self):
        from pathlib import Path
        import importlib.util
        import sys
        rt_path = Path(__file__).resolve().parents[1] / "apps" / "desktop-tauri" / "runtime" / "runtime_interop.py"
        if str(rt_path.parent) not in sys.path:
            sys.path.insert(0, str(rt_path.parent))
        spec = importlib.util.spec_from_file_location("runtime_interop_under_test", rt_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        class FakeJobObj:
            def __init__(self, name, enabled):
                self.name = name
                self.enabled = enabled

        class FakeEngine:
            def __init__(self):
                self.jobs = {
                    "job-1": FakeJobObj("盯 GitHub 站点", True),
                    "job-2": FakeJobObj("每天整理日志", False),
                }
                self.run_calls = []
                self.set_calls = []

            def state(self):
                return [
                    {
                        "id": jid, "name": j.name, "enabled": j.enabled,
                        "schedule_text": "每 10 分钟", "next_fire_at": "2026-12-30T10:00:00Z",
                        "running": False, "waiting": False,
                        "state": {"probe_last": {"summary": "探针正常 1/1 · 0 Token"}} if jid == "job-1" else {},
                    }
                    for jid, j in self.jobs.items()
                ]

            async def run_now(self, job_id):
                self.run_calls.append(job_id)
                return "run-abc"

            def set_enabled(self, job_id, enabled):
                self.set_calls.append((job_id, enabled))
                j = self.jobs[job_id]
                j.enabled = enabled
                return j

        class FakeSched:
            def __init__(self):
                self.engine = FakeEngine()

        class FakeClient:
            def __init__(self):
                self.sent = []

            async def send_raw_now(self, payload):
                self.sent.append(payload)
                return True

        class Host(mod.RuntimeInteropMixin):
            def __init__(self):
                self.scheduler = FakeSched()
                self._interop_client = FakeClient()

            async def _interop_push_state(self):
                pass

        return Host()

    @pytest.mark.asyncio
    async def test_list_run_now_and_toggle_roundtrip(self):
        host = self._make_mixin()
        engine = host.scheduler.engine

        # list
        await host._handle_mobile_scheduler_cmd({"type": "scheduler_cmd", "req_id": "r1", "action": "list"})
        rep1 = host._interop_client.sent[-1]
        assert rep1["type"] == "scheduler_reply" and rep1["req_id"] == "r1" and rep1["ok"] is True
        assert len(rep1["jobs"]) == 2
        assert rep1["jobs"][0]["summary"] == "探针正常 1/1 · 0 Token"

        # run_now（开启中的 job-1）
        await host._handle_mobile_scheduler_cmd({"type": "scheduler_cmd", "req_id": "r2", "action": "run_now", "job_id": "job-1"})
        assert engine.run_calls == ["job-1"]
        assert "已开始运行" in host._interop_client.sent[-1]["message"]

        # run_now（已暂停的 job-2 拒绝运行并提示）
        await host._handle_mobile_scheduler_cmd({"type": "scheduler_cmd", "req_id": "r3", "action": "run_now", "job_id": "job-2"})
        assert engine.run_calls == ["job-1"]
        assert host._interop_client.sent[-1]["ok"] is False

        # toggle 开启 job-2
        await host._handle_mobile_scheduler_cmd({"type": "scheduler_cmd", "req_id": "r4", "action": "toggle", "job_id": "job-2", "enabled": True})
        assert engine.set_calls == [("job-2", True)]
        assert host._interop_client.sent[-1]["ok"] is True

    @pytest.mark.asyncio
    async def test_scheduler_cmd_never_queued_offline(self, tmp_path):
        from yoai.interop.client import InteropClient, InteropConfig
        cfg = InteropConfig(device_id="d-test", device_name="测试机", role="desktop",
                            pid="pid-test", secret="s", ws_url="ws://127.0.0.1:1/ws")
        client = InteropClient(cfg)
        sent = await client.send_raw_now({"type": "scheduler_reply", "req_id": "x"})
        assert sent is False
        assert all(p.get("type") not in ("scheduler_cmd", "scheduler_reply") for p, _ in client._ws.offline_outbox)

        # 事件分发接入 scheduler_cmd 分支
        seen = []

        async def on_ev(inner):
            seen.append(inner["type"])

        client.on_event = on_ev
        # 模拟 runtime_interop 的 _interop_on_event 已注册：确认类型透传不被拦截
        client._ws.authenticated_peer = True
        await client._handle_inner({"type": "scheduler_cmd", "req_id": "r", "action": "list"})
        assert seen == ["scheduler_cmd"]
