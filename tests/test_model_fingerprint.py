"""模型指纹守护：固定探针、裸 API 请求、基线/历史落盘与漂移检测。"""

from __future__ import annotations

import io
import json
import urllib.request
from pathlib import Path

import pytest

from yoai import model_fingerprint as mf


PATCH = {
    "backend": "openai",
    "base_url": "https://provider.example.test/v1",
    "api_key": "sk-synthetic-secret-key-1234",
    "model": "deepseek-test-model",
    "headers": {"x-actor": "test"},
}


def _good_answers() -> dict[str, str]:
    return {str(p["prompt"]): json.dumps(p["expected"], ensure_ascii=False)
            if p["grader"] == "json" else str(p["expected"]) for p in mf.PROBES}


class FakeTransport:
    def __init__(self, answers: dict[str, str] | None = None, *, reasoning_tokens: int = 40,
                 reasoning_chars: int = 80, returned_model: str = "deepseek-test-model",
                 system_fingerprint: str = "fp_abc", fail_first: bool = False):
        self.answers = answers if answers is not None else _good_answers()
        self.reasoning_tokens = reasoning_tokens
        self.reasoning_chars = reasoning_chars
        self.returned_model = returned_model
        self.system_fingerprint = system_fingerprint
        self.fail_first = fail_first
        self.calls = 0
        self.prompts: list[str] = []

    def __call__(self, patch: dict, prompt: str) -> dict:
        self.calls += 1
        self.prompts.append(prompt)
        if self.fail_first and self.calls == 1:
            return {"ok": False, "status": 401, "fatal": True,
                    "error": "HTTP 401：invalid api key", "latency_ms": 12}
        return {
            "ok": True,
            "status": 200,
            "text": self.answers.get(prompt, ""),
            "reasoning": "r" * self.reasoning_chars,
            "latency_ms": 100,
            "meta": {
                "returned_model": self.returned_model,
                "system_fingerprint": self.system_fingerprint,
                "finish_reason": "stop",
                "prompt_tokens": 20,
                "completion_tokens": 8,
                "reasoning_tokens": self.reasoning_tokens,
                "headers": {"server": "test-gateway"},
            },
        }


def test_fingerprint_stores_baseline_and_never_persists_key(tmp_path: Path):
    result = mf.run_fingerprint(PATCH, tmp_path, provider_id="p-1", provider_name="测试供应商",
                                transport=FakeTransport())
    assert result["ok"] is True
    assert result["comparison"]["verdict"] == "baseline"
    assert result["comparison"]["baseline_created"] is True
    snap = result["snapshot"]
    assert snap["passed"] == snap["total"] == len(mf.PROBES) == 8
    assert snap["protocol"]["mode"] == "raw_api"
    assert snap["protocol"]["system_prompt"] == "none"
    assert snap["protocol"]["tools"] == "none"
    assert snap["protocol"]["temperature"] == 0
    assert snap["meta"]["returned_models"] == ["deepseek-test-model"]
    assert snap["meta"]["system_fingerprints"] == ["fp_abc"]
    assert snap["reasoning_tokens"] == 40 * 8
    assert result["key"] == "provider:p-1"
    store_text = (tmp_path / "model_fingerprints.json").read_text(encoding="utf-8")
    assert PATCH["api_key"] not in store_text
    assert "x-actor" not in store_text
    store = json.loads(store_text)
    assert store["stores"]["provider:p-1"]["baseline"]["id"] == snap["id"]


def test_second_identical_run_is_stable(tmp_path: Path):
    first = mf.run_fingerprint(PATCH, tmp_path, provider_id="p-1", transport=FakeTransport())
    second = mf.run_fingerprint(PATCH, tmp_path, provider_id="p-1", transport=FakeTransport())
    assert second["comparison"]["verdict"] == "stable"
    assert second["history_count"] == 2
    assert second["comparison"]["passed_delta"] == 0
    trend = mf.fingerprint_history(tmp_path, first["key"], limit=10)
    assert trend["history_count"] == 2
    assert trend["baseline_id"] == first["snapshot"]["id"]
    assert [item["id"] for item in trend["items"]] == [
        second["snapshot"]["id"], first["snapshot"]["id"],
    ]
    assert trend["items"][0]["verdict"] == "stable"
    assert trend["items"][1]["verdict"] == "baseline"
    assert "prompt" not in json.dumps(trend)


def test_drift_flags_capability_drop_and_model_change(tmp_path: Path):
    mf.run_fingerprint(PATCH, tmp_path, provider_id="p-1",
                       transport=FakeTransport(returned_model="model-a", reasoning_tokens=40))
    answers = _good_answers()
    p_count = next(p for p in mf.PROBES if p["id"] == "count_letters")
    p_math = next(p for p in mf.PROBES if p["id"] == "arithmetic")
    answers[str(p_count["prompt"])] = "2"
    answers[str(p_math["prompt"])] = "100"
    second = mf.run_fingerprint(
        PATCH, tmp_path, provider_id="p-1",
        transport=FakeTransport(answers=answers, reasoning_tokens=10,
                                returned_model="model-b"),
    )
    comp = second["comparison"]
    assert comp["verdict"] == "suspicious"
    assert comp["passed_delta"] == -2
    assert any("返回模型标识变化" in r for r in comp["reasons"])
    assert any("探针通过数下降" in r for r in comp["reasons"])
    assert any("推理 token" in r for r in comp["reasons"])


def test_multi_sample_aggregates_and_normalizes_across_sample_counts(tmp_path: Path):
    # 首次基线：每题 1 次
    first = mf.run_fingerprint(PATCH, tmp_path, provider_id="p-1",
                               transport=FakeTransport(), samples=1)
    assert first["snapshot"]["passed"] == 8
    assert first["snapshot"]["total"] == 8
    assert first["snapshot"]["avg_reasoning_tokens"] == 40.0

    # 第二次：每题 3 次；总 token/通过数变为 3 倍，但通过率与每次请求均值不变，应判定一致
    second = mf.run_fingerprint(PATCH, tmp_path, provider_id="p-1",
                                transport=FakeTransport(), samples=3)
    snap = second["snapshot"]
    assert snap["samples_per_probe"] == 3
    assert snap["protocol"]["samples_per_probe"] == 3
    assert snap["passed"] == 24
    assert snap["total"] == 24
    assert snap["reasoning_tokens"] == 40 * 24
    assert snap["avg_reasoning_tokens"] == 40.0
    assert second["comparison"]["verdict"] == "stable"
    assert second["comparison"]["reasoning_tokens_delta"] == 0

    # 多次采样时允许偶发单次失误：2/3 通过仍按通过率统计，不把整题算成全错
    prompt_count = next(p["prompt"] for p in mf.PROBES if p["id"] == "count_letters")
    base_transport = FakeTransport()
    seen: dict[str, int] = {}

    def flaky(patch: dict, prompt: str) -> dict:
        seen[prompt] = seen.get(prompt, 0) + 1
        out = base_transport(patch, prompt)
        if prompt == prompt_count and seen[prompt] == 1:
            out = dict(out, text="2")
        return out

    third = mf.run_fingerprint(PATCH, tmp_path, provider_id="p-1", transport=flaky, samples=3)
    probe = next(p for p in third["snapshot"]["probes"] if p["id"] == "count_letters")
    assert probe["passed_count"] == 2 and probe["samples"] == 3
    assert probe["passed"] is True
    assert probe["pass_rate"] == 66.7
    assert third["snapshot"]["passed"] == 23
    assert third["snapshot"]["total"] == 24


def test_compare_legacy_snapshot_without_avg_fields():
    legacy_base = {
        "passed": 8, "total": 8, "pass_rate": 100, "avg_latency_ms": 100,
        "reasoning_tokens": 320, "reasoning_chars": 640,
        "refusal_count": 0, "truncated_count": 0, "empty_count": 0,
        "meta": {"returned_models": ["model-a"], "system_fingerprints": ["fp_a"]},
    }
    current = {
        "passed": 24, "total": 24, "pass_rate": 100, "avg_latency_ms": 100,
        "reasoning_tokens": 960, "reasoning_chars": 1920,
        "avg_reasoning_tokens": 40.0, "avg_reasoning_chars": 80.0,
        "refusal_count": 0, "truncated_count": 0, "empty_count": 0,
        "meta": {"returned_models": ["model-a"], "system_fingerprints": ["fp_a"]},
    }
    comp = mf.compare_snapshots(current, legacy_base)
    assert comp["verdict"] == "stable"


def test_multi_fingerprint_fleet_variation_is_not_drift(tmp_path: Path):
    base = {
        "passed": 8, "total": 8, "pass_rate": 100, "avg_latency_ms": 100,
        "reasoning_tokens": 40, "reasoning_chars": 80, "refusal_count": 0,
        "truncated_count": 0, "empty_count": 0,
        "meta": {"returned_models": ["model-a"],
                 "system_fingerprints": ["fp_dp4", "fp_dp16"]},
    }
    current = {
        **base,
        "meta": {"returned_models": ["model-a"], "system_fingerprints": ["fp_dp4"]},
    }
    comp = mf.compare_snapshots(current, base)
    assert comp["verdict"] == "stable"


def test_set_baseline_to_another_snapshot(tmp_path: Path):
    first = mf.run_fingerprint(PATCH, tmp_path, provider_id="p-1", transport=FakeTransport())
    second = mf.run_fingerprint(PATCH, tmp_path, provider_id="p-1", transport=FakeTransport())
    mf.set_fingerprint_baseline(tmp_path, result_key := second["key"], second["snapshot"]["id"])
    store = json.loads((tmp_path / "model_fingerprints.json").read_text(encoding="utf-8"))
    assert store["stores"][result_key]["baseline"]["id"] == second["snapshot"]["id"]
    assert store["stores"][result_key]["baseline"]["id"] != first["snapshot"]["id"]
    with pytest.raises(ValueError):
        mf.set_fingerprint_baseline(tmp_path, result_key, "fp_missing")


def test_missing_key_and_first_probe_failure_do_not_write_store(tmp_path: Path):
    bad = dict(PATCH, api_key="")
    failed = mf.run_fingerprint(bad, tmp_path, provider_id="p-1", transport=FakeTransport())
    assert failed["ok"] is False
    assert "不能为空" in failed["message"]
    assert failed["snapshot"] is None

    failed2 = mf.run_fingerprint(PATCH, tmp_path, provider_id="p-1",
                                 transport=FakeTransport(fail_first=True))
    assert failed2["ok"] is False
    assert "HTTP 401" in failed2["message"]
    assert not (tmp_path / "model_fingerprints.json").exists()


def test_http_call_sends_raw_payload_without_system_or_tools(monkeypatch):
    captured: dict = {}

    class FakeResp(io.BytesIO):
        status = 200
        headers = {"Server": "edge-test", "Content-Type": "application/json"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["headers"] = dict(req.headers)
        captured["payload"] = json.loads(req.data.decode("utf-8"))
        body = {
            "model": "deepseek-test-model",
            "system_fingerprint": "fp_x",
            "choices": [{"message": {"content": "3"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        }
        return FakeResp(json.dumps(body).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    out = mf._http_call(PATCH, "只输出数字")
    assert out["ok"] is True
    assert out["text"] == "3"
    assert captured["url"] == "https://provider.example.test/v1/chat/completions"
    payload = captured["payload"]
    assert payload["model"] == "deepseek-test-model"
    assert payload["temperature"] == 0
    assert payload["max_tokens"] == mf.PROBE_MAX_TOKENS
    assert payload["messages"] == [{"role": "user", "content": "只输出数字"}]
    assert "system" not in json.dumps(payload, ensure_ascii=False).lower()
    assert "tools" not in payload
    assert captured["headers"].get("Authorization") == f"Bearer {PATCH['api_key']}"
    assert captured["headers"].get("X-actor") == "test"
    assert out["meta"]["headers"].get("server") == "edge-test"