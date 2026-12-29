"""零 Token 探针先行 + 手机审批按钮回执 + 手机发图分片重组机制测试（2026-12-30）。"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
RUNTIME_DIR = ROOT / "apps" / "desktop-tauri" / "runtime"

from yoai.scheduler.models import Job, RunRecord  # noqa: E402
from yoai.scheduler.probe import build_probe_spec, run_probe, visible_text_fingerprint  # noqa: E402


def _load_runtime_interop():
    name = "runtime_interop_under_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, RUNTIME_DIR / "runtime_interop.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    # runtime_interop 依赖同目录 protocol / runtime_helpers
    sys.path.insert(0, str(RUNTIME_DIR))
    spec.loader.exec_module(mod)
    sys.modules[name] = mod
    return mod


# ==================== 方向 1：零 Token 探针 ====================

def test_probe_normal_zero_trigger_and_fingerprint_ignores_script():
    spec = build_probe_spec(["https://example.com/api"])
    # 同一份 HTML，仅 script 内时间戳不同：可见文本指纹应保持一致
    h1, _ = visible_text_fingerprint('<html><script>var t="aaa111"</script><body>Hello <b>YoAi</b></body></html>')
    h2, _ = visible_text_fingerprint('<html><script>var t="bbb222"</script><body>Hello  <b>YoAi</b></body></html>')
    assert h1 == h2

    calls: list[tuple[str, float, str]] = []

    def fake_fetch(url, timeout, proxy):
        calls.append((url, timeout, proxy))
        return 200, "<html><body>ok service</body></html>", ""

    # 第一轮记录基线，正常不触发
    r1 = run_probe(spec, {}, fetch_fn=fake_fetch, proxy_fallback="")
    assert r1.triggered is False and "0 Token" in r1.summary
    assert len(calls) == 1
    # 第二轮正文未变也正常
    r2 = run_probe(spec, r1.next_state, fetch_fn=fake_fetch, proxy_fallback="")
    assert r2.triggered is False and r2.ok is True

    # 出现 503 时触发模型分析
    def bad_fetch(url, timeout, proxy):
        return 503, "service unavailable", "HTTP 503"

    r3 = run_probe(spec, r2.next_state, fetch_fn=bad_fetch, proxy_fallback="")
    assert r3.triggered is True and "503" in r3.prompt_context and r3.ok is False


def test_probe_watch_change_first_run_baseline_then_triggers():
    spec = build_probe_spec(["https://example.com/feed"], watch_change=True)
    body = {"v": "<div>v1</div>"}
    fetcher = lambda url, t, p: (200, body["v"], "")
    r1 = run_probe(spec, {}, fetch_fn=fetcher, proxy_fallback="")
    assert r1.triggered is False          # 首次建立基线不报错
    r2 = run_probe(spec, r1.next_state, fetch_fn=fetcher, proxy_fallback="")
    assert r2.triggered is False          # 内容没变不触发
    body["v"] = "<div>v2 new release!</div>"
    r3 = run_probe(spec, r2.next_state, fetch_fn=fetcher, proxy_fallback="")
    assert r3.triggered is True and "正文变化" in r3.prompt_context


def test_job_validate_probe_enables_watch_and_skip_misfire():
    j = Job.from_dict({"name": "探针任务", "prompt": "异常时分析原因", "trigger": {"kind": "interval", "every_s": 600},
            "probe": {"urls": ["https://example.com", "ftp://bad"]}})  # ftp 非 http 应报错
    with pytest.raises(Exception):
        j.validate()

    j2 = Job.from_dict({"name": "探针任务", "prompt": "异常时分析原因", "trigger": {"kind": "interval", "every_s": 600},
             "probe": {"urls": ["https://example.com"]}})
    j2.validate()
    assert j2.watch_mode is True and j2.idle_only is False and j2.misfire == "skip"
    assert j2.probe["urls"] == ["https://example.com"]


def test_run_job_probe_short_circuit_never_touches_model(tmp_path, monkeypatch):
    """验证 SchedulerHost._run_job 在探针正常时直接返回 NO_REPLY，完全不访问 sessions/agent_for。"""
    from yoai.scheduler.host import SchedulerHost

    host = SchedulerHost.__new__(SchedulerHost)

    class FakeStore:
        def __init__(self):
            self.jobs = {}

        def get(self, jid):
            return self.jobs.get(jid)

        def save(self, job):
            self.jobs[job.id] = job
            return job

    store = FakeStore()
    j = Job.from_dict({"name": "纯探针", "prompt": "分析", "trigger": {"kind": "interval", "every_s": 600},
            "probe": {"urls": ["https://example.com"]}, "id": "job-probe-1"})
    j.validate()
    store.save(j)
    host.store = store
    host._log = lambda *a, **k: None

    class ForbiddenSessions:
        def get(self, *a, **k):
            raise AssertionError("探针正常时不允许触碰模型会话 sessions！")
        def agent_for(self, *a, **k):
            raise AssertionError("探针正常时不允许创建/调用 agent！")

    host.sessions = ForbiddenSessions()
    import yoai.scheduler.probe as probe_mod
    monkeypatch.setattr(probe_mod, "_proxy_reachable", lambda _u: False)
    monkeypatch.setattr(probe_mod, "_http_fetch", lambda u, t, p: (200, "<p>all good</p>", ""))
    rec = RunRecord(job_id=j.id, reason="interval", job_name=j.name)
    res = asyncio.run(host._run_job(j, rec, j.prompt))
    assert res.ok is True and res.summary == "NO_REPLY"
    fresh = store.get(j.id)
    assert fresh.state["probe_last"]["triggered"] is False
    assert "探针正常" in fresh.state["probe_last"]["summary"]


# ==================== 方向 2：手机审批按钮回执 ====================

def test_mobile_approval_decision_resolves_exact_pending_future(tmp_path, monkeypatch):
    ri = _load_runtime_interop()
    monkeypatch.setattr(ri, "_interop_dir", lambda: tmp_path / "interop")
    # _interop_dir 被 monkeypatch 后要确保 mkdir
    (tmp_path / "interop").mkdir(parents=True, exist_ok=True)

    mixin = ri.RuntimeInteropMixin()
    fut = asyncio.get_event_loop().create_future() if False else None

    async def scenario():
        f1 = asyncio.get_running_loop().create_future()
        f2 = asyncio.get_running_loop().create_future()
        key1 = "approval/request:" + json.dumps(["task-1", "run-1", 1])
        key2 = "approval/request:" + json.dumps(["task-1", "run-1", 2])
        mixin.pending_approvals = {key1: f1, key2: f2}
        # 先发 seq=2 的批准，只 resolve seq=2 不动 seq=1（同一 run 多次审批不串）
        mixin._handle_mobile_approval_decision(
            {"type": "approval_decision", "task_id": "task-1", "run_id": "run-1", "request_seq": 2, "approved": True})
        assert f2.done() and f2.result() is True
        assert not f1.done()
        # 重复回执幂等不抛 InvalidStateError
        mixin._handle_mobile_approval_decision(
            {"type": "approval_decision", "task_id": "task-1", "run_id": "run-1", "request_seq": 2, "approved": False})
        assert f2.result() is True
        # 再拒绝 seq=1
        mixin._handle_mobile_approval_decision(
            {"type": "approval_decision", "task_id": "task-1", "run_id": "run-1", "request_seq": 1, "approved": False})
        assert f1.done() and f1.result() is False

    asyncio.run(scenario())


def test_observe_mobile_approval_passes_seq_and_approval_payload(tmp_path, monkeypatch):
    ri = _load_runtime_interop()
    mixin = ri.RuntimeInteropMixin()
    monkeypatch.setattr(mixin, "_interop_config", lambda: {"mobile_push": True, "pid": "p", "secret": "s"})
    monkeypatch.setattr(mixin, "_interop_is_background_session", lambda _sid: False)
    sent = []

    async def fake_notify(title, body, kind="info", force=False, approval=None):
        sent.append({"title": title, "body": body, "kind": kind, "approval": approval})
        return True

    monkeypatch.setattr(mixin, "_interop_send_mobile_notify", fake_notify)

    async def go():
        mixin.observe_mobile_runtime_message({
            "type": "approval.request", "run_id": "runX", "task_id": "taskX", "seq": 5,
            "tool": "shell_run", "question": "允许执行测试命令吗？", "detail": {"cmd": "ls"},
        })
        # 同 run 不同 seq 不能被去重吞掉
        mixin.observe_mobile_runtime_message({
            "type": "approval.request", "run_id": "runX", "task_id": "taskX", "seq": 6,
            "tool": "file_patch", "question": "允许修改文件吗？", "detail": "",
        })
        await asyncio.sleep(0.05)

    asyncio.run(go())
    assert len(sent) == 2
    assert sent[0]["approval"] == {"run_id": "runX", "task_id": "taskX", "request_seq": 5}
    assert sent[1]["approval"]["request_seq"] == 6
    assert "允许" in sent[0]["body"]


# ==================== 方向 3：手机发图分片重组 ====================

def test_mobile_image_chunks_reassemble_sha256_and_path_traversal_guard(tmp_path, monkeypatch):
    ri = _load_runtime_interop()
    monkeypatch.setattr(ri, "_interop_dir", lambda: tmp_path / "interop")
    (tmp_path / "interop").mkdir(parents=True, exist_ok=True)
    mixin = ri.RuntimeInteropMixin()
    mixin._interop_client = None

    raw = bytes(range(256)) * 200  # 51,200 字节，分 3 片（每片 24KB）
    chunk_size = 24 * 1024
    pieces = [raw[i:i + chunk_size] for i in range(0, len(raw), chunk_size)]
    sha = hashlib.sha256(raw).hexdigest()
    # 故意乱序投递分片（重试/并发场景）也能重组
    order = [2, 0, 1]
    for idx in order:
        mixin._handle_mobile_file_chunk({
            "type": "file_chunk", "task_id": "task-abc-1",
            "name": "../../evil 报错截图.jpg",   # 带路径穿越企图的文件名
            "mime": "image/jpeg", "idx": idx, "total": len(pieces),
            "data_b64": base64.b64encode(pieces[idx]).decode("ascii"),
            "sha256": sha,
        })
    imgs = mixin._mob_received_images.get("task-abc-1")
    assert imgs and len(imgs) == 1
    p = Path(imgs[0])
    assert p.is_file() and p.read_bytes() == raw
    # 确认落在指定 inbox 目录内，没有穿越到上级
    assert tmp_path / "interop" in p.parents
    assert p.parent.parent == tmp_path / "interop" / "inbox"

    # sha256 不匹配应拒绝落盘
    mixin._handle_mobile_file_chunk({
        "type": "file_chunk", "task_id": "task-bad", "name": "bad.jpg",
        "mime": "image/jpeg", "idx": 0, "total": 1,
        "data_b64": base64.b64encode(b"fake").decode("ascii"), "sha256": "0" * 64,
    })
    assert "task-bad" not in mixin._mob_received_images


def test_interop_run_task_prompt_includes_image_and_preview_instruction(tmp_path, monkeypatch):
    ri = _load_runtime_interop()
    mixin = ri.RuntimeInteropMixin()
    mixin._interop_client = None
    mixin._mob_received_images = {"task-img": [str(tmp_path / "shot.jpg")]}
    captured = {}

    class FakeSessions:
        def agent_for(self, _sid):
            class Ag:
                async def astream(self, prompt):
                    captured["prompt"] = prompt
                    return
                    yield  # pragma: no cover
            return Ag()

    mixin.sessions = FakeSessions()
    monkeypatch.setattr(mixin, "_interop_ensure_session", lambda: "sid-test")
    monkeypatch.setattr(mixin, "_interop_push_state", lambda: asyncio.sleep(0))

    async def go():
        await mixin._interop_run_task("task-img", {"title": "看报错", "goal": "帮我修这个报错", "context": ""})

    asyncio.run(go())
    assert "[图片附件：shot.jpg]" in captured["prompt"]
    assert str(tmp_path / "shot.jpg") in captured["prompt"]
    assert "preview_file" in captured["prompt"]
