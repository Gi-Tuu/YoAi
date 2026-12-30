"""模型调用韧性与可观测性测试：deadline 裁剪、指标透传、同步故障转移、健康统计。"""
from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from yoai.adapters.base import AdapterResult  # noqa: E402
from yoai.model_config import ModelConfig  # noqa: E402
from yoai.model_failover import ModelHealthStore  # noqa: E402
from yoai.models.http_base import ModelTransportError  # noqa: E402
from yoai.models.openai_compat_adapter import OpenAICompatAdapter  # noqa: E402
from yoai.models.sync_caller import ModelCallError, call_chat_with_failover  # noqa: E402


def _env(tmp_path: Path) -> Path:
    p = tmp_path / ".env"
    p.write_text("OPENAI_BASE_URL=https://fake/v1\nOPENAI_API_KEY=k\nLLM_MODEL=m\n",
                 encoding="utf-8")
    return p


def test_adapter_deadline_clamps_timeout_and_records_attempts(monkeypatch, tmp_path):
    import yoai.models.openai_compat_adapter as mod
    p = _env(tmp_path)
    timeouts: list[float] = []

    def flaky(url, payload, headers, timeout):
        timeouts.append(timeout)
        if len(timeouts) == 1:
            raise ModelTransportError("simulated timeout")
        return {"choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}}

    monkeypatch.setattr(mod, "post_json", flaky)
    monkeypatch.setattr(mod, "retry_delay", lambda *a, **k: 0.0)
    adapter = OpenAICompatAdapter(env_path=p, timeout_s=50.0, transport_retries=2)
    adapter.stream = False
    deadline = time.monotonic() + 8.0
    res = adapter.send("hi", deadline_monotonic=deadline)

    assert res.ok is True and res.text == "ok"
    assert len(timeouts) == 2
    # 单次请求超时被剩余预算裁剪（不再固定用 50s）
    assert all(0.2 < t <= 8.01 for t in timeouts)
    call = res.meta["call"]
    assert call["ok"] is True and call["attempts"] == 2 and call["deadline_hit"] is False
    assert call["elapsed_ms"] >= 0 and adapter.last_call["attempts"] == 2


def test_adapter_deadline_exhausted_reports_timeout_without_request(monkeypatch, tmp_path):
    import yoai.models.openai_compat_adapter as mod
    p = _env(tmp_path)
    called: list[float] = []
    monkeypatch.setattr(mod, "post_json",
                        lambda url, payload, headers, timeout: called.append(timeout))

    adapter = OpenAICompatAdapter(env_path=p, timeout_s=50.0, transport_retries=2)
    adapter.stream = False
    res = adapter.send("hi", deadline_monotonic=time.monotonic() + 0.05)

    assert res.ok is False and not called
    assert adapter.last_status == "timeout"
    assert res.meta["timeout"] is True and res.meta["deadline_hit"] is True
    assert "预算不足" in res.detail
    assert res.meta["call"]["attempts"] == 0


def test_stream_transport_timeout_status_and_meta(monkeypatch, tmp_path):
    p = _env(tmp_path)
    calls: list[float] = []

    def timeout_urlopen(req, timeout):
        calls.append(timeout)
        raise TimeoutError("read timed out")

    import yoai.models.openai_compat_adapter as _oca
    monkeypatch.setattr(_oca, "open_stream", timeout_urlopen)
    monkeypatch.setattr(time, "sleep", lambda _s: None)
    adapter = OpenAICompatAdapter(env_path=p, transport_retries=1)
    adapter.stream = True
    res = adapter.send("hi")

    assert res.ok is False and adapter.last_status == "timeout"
    assert res.meta["timeout"] is True
    assert len(calls) == 2
    assert res.meta["call"]["attempts"] == 2 and res.meta["call"]["status"] == "timeout"


def test_stream_records_ttft_metric(monkeypatch, tmp_path):
    import json as _json
    p = _env(tmp_path)

    lines = [
        "data: " + _json.dumps({"choices": [{"delta": {"content": "好"}}]}),
        "data: [DONE]",
    ]

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            return iter([(ln + "\n").encode("utf-8") for ln in lines])

    import yoai.models.openai_compat_adapter as _oca
    monkeypatch.setattr(_oca, "open_stream", lambda req, timeout: _Resp())
    adapter = OpenAICompatAdapter(env_path=p, transport_retries=0)
    adapter.stream = True
    res = adapter.send("hi")

    assert res.ok is True and res.text == "好"
    call = res.meta["call"]
    assert call["stream"] is True and call["ttft_ms"] is not None
    assert call["ttft_ms"] >= 0 and call["elapsed_ms"] >= call["ttft_ms"]


class _FakeAdapter:
    def __init__(self, name: str, result: AdapterResult, status: str) -> None:
        self.name = name
        self.result = result
        self.last_status = status
        self.deadlines: list[float | None] = []

    def available(self) -> bool:
        return True

    def send(self, message: str, *, tools=None, messages=None,
             deadline_monotonic: float | None = None) -> AdapterResult:
        self.deadlines.append(deadline_monotonic)
        return self.result


def _seed_two_providers(tmp_path: Path) -> None:
    cfg = ModelConfig(tmp_path)
    cfg.save_provider({
        "name": "A 主网关", "backend": "openai",
        "base_url": "https://a.example.test/v1", "api_key": "sk-a",
        "model": "model-a",
    }, provider_id="p-a", activate=True)
    cfg.save_provider({
        "name": "B 备用", "backend": "openai",
        "base_url": "https://b.example.test/v1", "api_key": "sk-b",
        "model": "model-b",
    }, provider_id="p-b", activate=False)
    cfg.save_routing({}, ["p-b"])


def test_sync_caller_failover_switches_on_auth_error_and_keeps_metrics(tmp_path):
    _seed_two_providers(tmp_path)
    primary = _FakeAdapter(
        "A",
        AdapterResult(False, level="L2", detail="认证被拒（401）",
                      meta={"http_status": 401,
                            "call": {"attempts": 1, "elapsed_ms": 5, "deadline_hit": False}}),
        "http_401",
    )
    fallback = _FakeAdapter(
        "B",
        AdapterResult(True, text="fallback-ok", level="L2",
                      meta={"call": {"attempts": 2, "elapsed_ms": 9, "ttft_ms": None}}),
        "ok",
    )

    def factory(provider: dict) -> _FakeAdapter:
        return primary if provider["id"] == "p-a" else fallback

    deadline = time.monotonic() + 30.0
    text, meta = call_chat_with_failover(["hi"], data_dir=tmp_path,
                                         deadline_monotonic=deadline,
                                         adapter_factory=factory)

    assert text == "fallback-ok"
    assert meta["provider"] == "p-b" and meta["providers_tried"] == 2
    assert meta["attempts"][0]["provider"] == "p-a" and meta["attempts"][0]["ok"] is False
    assert "认证被拒" in meta["attempts"][0]["error"]
    assert meta["attempts"][1]["provider"] == "p-b" and meta["attempts"][1]["ok"] is True
    assert meta["call"]["attempts"] == 2
    assert primary.deadlines and fallback.deadlines
    assert primary.deadlines[0] == pytest.approx(deadline)


def test_sync_caller_deadline_exhausted_raises_with_meta(tmp_path):
    _seed_two_providers(tmp_path)
    called: list[dict] = []

    def factory(provider: dict):
        called.append(provider)
        return _FakeAdapter("A", AdapterResult(True, text="x"), "ok")

    with pytest.raises(ModelCallError) as exc_info:
        call_chat_with_failover(["hi"], data_dir=tmp_path,
                                deadline_monotonic=time.monotonic() - 0.1,
                                adapter_factory=factory)

    err = exc_info.value
    assert "剩余时间预算不足" in str(err)
    assert err.meta["ok"] is False and err.meta["attempts"] == []
    assert called == []   # 预算耗尽后不再发起请求


def test_health_store_records_attempts_and_ttft(tmp_path):
    store = ModelHealthStore(tmp_path)
    store.record(provider_id="p-a", provider_name="A", model="m",
                 role="main", ok=True, status="ok", latency_ms=300,
                 attempts=2, ttft_ms=120)
    lines = (tmp_path / "runs" / "model_health.jsonl").read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[-1])
    assert rec["attempts"] == 2 and rec["ttft_ms"] == 120
    summary = store.summary(["p-a"])["p-a"]
    assert summary["avg_ttft_ms"] == 120 and summary["last_ttft_ms"] == 120