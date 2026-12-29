"""线上守望收敛与手机系统通知推送桥测试。"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
RUNTIME_DIR = ROOT / "apps" / "desktop-tauri" / "runtime"
if str(RUNTIME_DIR) not in sys.path:
    sys.path.insert(0, str(RUNTIME_DIR))

from yoai.interop.client import InteropClient, InteropConfig  # noqa: E402
from yoai.scheduler.host import SchedulerHost  # noqa: E402
from yoai.scheduler.models import Job, Trigger  # noqa: E402
from yoai.scheduler.store import SchedulerStore  # noqa: E402
from yoai.scheduler.watch import WatchTracker  # noqa: E402

import runtime_interop as ri_mod  # noqa: E402


def _load_relay():
    spec = importlib.util.spec_from_file_location(
        "interop_relay_for_watch_test", ROOT / "services" / "interop-relay" / "server.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


async def _start_server():
    from aiohttp import web
    relay_mod = _load_relay()
    app = relay_mod.create_app(relay_mod.RelayConfig())
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    return runner, f"ws://127.0.0.1:{port}/ws"


async def _wait_until(pred, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.05)
    raise AssertionError("wait_until timed out")


# ---- 1. 守望收敛状态机 -------------------------------------------------

def test_watch_tracker_silent_dedup_and_recover():
    now = [1000.0]
    tracker = WatchTracker(clock=lambda: now[0])
    # 平时正常（NO_REPLY）绝对不推
    assert tracker.evaluate("j1", "站点守望", "ok", "NO_REPLY", True, 1800).push is False
    # 异常推送
    d1 = tracker.evaluate("j1", "站点守望", "ok", "https://a.com 返回 HTTP 503 (12:00:01)", False, 1800)
    assert d1.push and d1.kind == "alert" and "站点守望" in d1.text
    # 冷却内：换了个时间戳但本质同一告警 → 抑制
    now[0] += 600
    assert tracker.evaluate("j1", "站点守望", "ok", "https://a.com 返回 HTTP 503 (12:10:01)", False, 1800).push is False
    # 冷却过后：仍在故障 → 允许再提醒一次
    now[0] += 2000
    assert tracker.evaluate("j1", "站点守望", "ok", "https://a.com 返回 HTTP 503 (12:43:01)", False, 1800).push is True
    # 恢复正常 → 推恢复通知一次，再正常则彻底安静
    r1 = tracker.evaluate("j1", "站点守望", "ok", "NO_REPLY", True, 1800)
    assert r1.push and r1.kind == "recover"
    assert tracker.evaluate("j1", "站点守望", "ok", "NO_REPLY", True, 1800).push is False


def test_watch_tracker_failure_states_dedup():
    now = [500.0]
    tracker = WatchTracker(clock=lambda: now[0])
    assert tracker.evaluate("j2", "API守望", "timeout", "运行超时", False, 600).push is True
    now[0] += 100
    assert tracker.evaluate("j2", "API守望", "timeout", "运行超时", False, 600).push is False


# ---- 2. Job 字段与 SchedulerHost 守望接入 --------------------------------

def test_job_watch_fields_roundtrip_and_clamp():
    job = Job(name="w", prompt="p", trigger=Trigger(kind="interval", every_s=600),
              watch_mode=True, watch_cooldown_s=999999)
    job.validate()
    assert job.watch_mode is True
    assert job.watch_cooldown_s == 86400
    restored = Job.from_dict(job.to_dict())
    assert restored.watch_mode is True and restored.watch_cooldown_s == 86400


def test_scheduler_host_watch_push_convergence(tmp_path: Path):
    async def scenario():
        store = SchedulerStore(tmp_path / "sched")
        job = Job(name="接口守望", prompt="检查", trigger=Trigger(kind="interval", every_s=600),
                  notify_targets=["telegram"], watch_mode=True, watch_cooldown_s=1800)
        job.validate()
        store.save(job)
        pushed: list[dict] = []

        async def notify_push(payload):
            pushed.append(payload)

        host = SchedulerHost.__new__(SchedulerHost)
        host.store = store
        host._notify_push = notify_push
        from yoai.scheduler.watch import WatchTracker
        host._watch_tracker = WatchTracker()
        host._log = lambda *a, **k: None

        # 正常 NO_REPLY：notify_on 即便默认含 ok，守望也不推
        await host._push_job_notification({"job_id": job.id, "run_id": "r1", "state": "ok", "summary": "NO_REPLY", "quiet": True})
        assert pushed == []
        # 异常：推送
        await host._push_job_notification({"job_id": job.id, "run_id": "r2", "state": "ok", "summary": "API 返回 500", "quiet": False})
        assert len(pushed) == 1 and "接口守望" in pushed[0]["text"]
        # 紧接着同异常：收敛抑制
        await host._push_job_notification({"job_id": job.id, "run_id": "r3", "state": "ok", "summary": "API 返回 500", "quiet": False})
        assert len(pushed) == 1
        # 正常恢复：推恢复
        await host._push_job_notification({"job_id": job.id, "run_id": "r4", "state": "ok", "summary": "NO_REPLY", "quiet": True})
        assert len(pushed) == 2 and "已恢复" in pushed[1]["text"]
        # 非守望任务保持原逻辑（ok 且在 notify_on 里 → 正常推送）
        job.watch_mode = False
        store.save(job)
        await host._push_job_notification({"job_id": job.id, "run_id": "r5", "state": "ok", "summary": "一切正常", "quiet": False})
        assert len(pushed) == 3

    asyncio.run(scenario())


# ---- 3. InteropClient system_notify 加密端到端与离线补发 ------------------

def test_system_notify_e2e_and_offline_outbox():
    async def scenario():
        runner, url = await _start_server()
        pid = __import__("yoai.interop.crypto", fromlist=["generate_pid"]).generate_pid()
        secret = __import__("yoai.interop.crypto", fromlist=["generate_pair_secret"]).generate_pair_secret()
        desk = InteropClient(InteropConfig(
            pid=pid, secret=secret, ws_url=url, role="desktop",
            device_id="desk-n1", device_name="电脑", peer_device_id="mob-n1"))
        received: list[dict] = []

        async def on_event(ev):
            if ev.get("type") == "system_notify":
                received.append(ev)

        mob = InteropClient(InteropConfig(
            pid=pid, secret=secret, ws_url=url, role="mobile",
            device_id="mob-n1", device_name="手机", peer_device_id="desk-n1"),
            on_event=on_event)
        try:
            await desk.start()
            await mob.start()
            await _wait_until(lambda: desk.peer_online and mob.peer_online)
            # 在线即时送达
            sent_now = await desk.send_system_notify("🚨 守望告警", "API 站点超时了", "alert")
            assert sent_now is True
            await _wait_until(lambda: len(received) == 1)
            assert received[0]["title"] == "🚨 守望告警"
            assert received[0]["body"] == "API 站点超时了"

            # 手机离线：发两条同标题通知，上线后只补发最新一条，且 30 分钟 TTL 内有效
            await mob.stop()
            await asyncio.sleep(0.2)
            r_off1 = await desk.send_system_notify("✅ 电脑任务完成", "第一次结果", "done")
            r_off2 = await desk.send_system_notify("✅ 电脑任务完成", "最新结果", "done")
            assert r_off1 is False and r_off2 is False
            await mob.start()
            await _wait_until(lambda: len(received) == 2)
            assert received[-1]["body"] == "最新结果"
        finally:
            await mob.stop()
            await desk.stop()
            await runner.cleanup()

    asyncio.run(scenario())


# ---- 4. Runtime 手机推送旁路（过滤专用会话 / 去重 / 开关） ------------------

def test_runtime_mobile_push_observation(tmp_path: Path):
    async def scenario():
        mixin = ri_mod.RuntimeInteropMixin()
        mixin._interop_cfg = {
            "pid": "p123", "secret": "s123", "ws_url": "ws://127.0.0.1:9/ws",
            "device_id": "desk-x", "device_name": "电脑", "mobile_push": True,
            "session_id": "sess-interop",
        }
        mixin.scheduler = SimpleNamespace(session_id="sess-sched")
        mixin.business = SimpleNamespace(session_id="sess-biz")
        sent: list[tuple[str, str, str]] = []

        async def fake_send(title, body, kind="info", force=False, approval=None):
            sent.append((title, body, kind))
            return True

        mixin._interop_send_mobile_notify = fake_send  # type: ignore[method-assign]
        mixin._interop_state_path = lambda: tmp_path / "state.json"  # type: ignore[method-assign]
        acks: list[dict] = []

        async def send_ack(msg):
            acks.append(msg)

        mixin.send = send_ack  # type: ignore[method-assign]

        # 专用会话完成不推
        mixin.note_mobile_run_input("r-bg", "后台任务")
        mixin.observe_mobile_runtime_message({"type": "status", "state": "done", "run_id": "r-bg", "session_id": "sess-sched"})
        mixin.observe_mobile_runtime_message({"type": "status", "state": "done", "run_id": "r-i", "session_id": "sess-interop"})
        await asyncio.sleep(0.05)
        assert sent == []

        # 主会话 20 秒内短任务不推手机横幅
        mixin.note_mobile_run_input("r-short", "问个好")
        mixin.observe_mobile_runtime_message({"type": "final", "run_id": "r-short", "session_id": "sess-main", "text": "你好！"})
        mixin.observe_mobile_runtime_message({"type": "status", "state": "done", "run_id": "r-short", "session_id": "sess-main"})
        await asyncio.sleep(0.05)
        assert sent == []

        # 主会话长任务 done（同一 run 重复 status 只推一次）
        mixin.note_mobile_run_input("r-main", "帮我整理桌面文件")
        mixin._mob_run_inputs["r-main"]["ts"] -= 60.0
        mixin.observe_mobile_runtime_message({"type": "final", "run_id": "r-main", "session_id": "sess-main", "text": "已整理完毕，共归档 12 个文件。"})
        mixin.observe_mobile_runtime_message({"type": "status", "state": "done", "run_id": "r-main", "session_id": "sess-main"})
        mixin.observe_mobile_runtime_message({"type": "status", "state": "done", "run_id": "r-main", "session_id": "sess-main"})
        # 主会话审批
        mixin.observe_mobile_runtime_message({"type": "approval.request", "id": "ap1", "run_id": "r-main", "session_id": "sess-main", "tool": "file_delete", "question": "是否删除这 3 个文件？"})
        await _wait_until(lambda: len(sent) == 2)
        assert sent[0][0] == "✅ 电脑任务完成" and "已整理完毕" in sent[0][1]
        assert sent[1][0] == "⚠️ 电脑需要审批" and "file_delete" in sent[1][1]

        # 关闭开关后不再推桌面事件
        await mixin._handle_interop("interop.mobile_push_config", {"enabled": False})
        mixin.observe_mobile_runtime_message({"type": "approval.request", "id": "ap2", "run_id": "r-2", "session_id": "sess-main", "tool": "shell"})
        await asyncio.sleep(0.05)
        assert len(sent) == 2
        # 但用户主动点测试推送（force=True）仍然可发
        await mixin._handle_interop("interop.test_notify", {})
        await asyncio.sleep(0.05)
        assert any(t[0] == "🔔 YoAi 测试通知" for t in sent)
        # 持久化后 mobile_push=False 不丢
        import json
        saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
        assert saved["mobile_push"] is False

    asyncio.run(scenario())
