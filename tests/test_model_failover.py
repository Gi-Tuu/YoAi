"""多模型编排守护：角色路由、自动故障转移、熔断冷却、健康统计与审计。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from yoai.adapters.base import AdapterResult
from yoai.model_config import ModelConfig
from yoai.model_failover import (
    CircuitBreaker,
    ModelHealthStore,
    ModelRouterProvider,
    build_router_from_config,
)


def _seed_providers(tmp_path: Path) -> ModelConfig:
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
    cfg.save_provider({
        "name": "C 备用", "backend": "responses",
        "base_url": "https://c.example.test/v1", "api_key": "sk-c",
        "model": "model-c",
    }, provider_id="p-c", activate=False)
    return cfg


class FakeAdapter:
    level = "L2"

    def __init__(self, name: str, script: list[object]):
        self.name = name
        self.script = list(script)
        self.calls = 0
        self.last_status = ""
        self.text_outbox: list[tuple[int, str]] = []
        self.thinking_outbox: list[str] = []

    def available(self) -> bool:
        return True

    def capabilities(self) -> list[str]:
        return ["tool_calls"]

    def send(self, message: str, *, tools=None, messages=None):
        self.calls += 1
        step = self.script.pop(0) if self.script else "ok"
        if step == "ok":
            self.last_status = "ok"
            return AdapterResult(True, level=self.level, text=f"ok:{self.name}",
                                 meta={"usage": {}})
        status, detail = step if isinstance(step, tuple) else (500, "boom")
        self.last_status = f"http_{status}"
        return AdapterResult(False, level=self.level, detail=detail,
                             meta={"http_status": status})

    def drain_text(self):
        items = list(self.text_outbox)
        self.text_outbox.clear()
        return items

    def drain_thinking(self):
        items = list(self.thinking_outbox)
        self.thinking_outbox.clear()
        return items


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.t = float(start)
        self._wall = 0.0

    def now(self) -> float:
        return self.t

    def monotonic(self) -> float:
        self._wall += 0.01
        return self._wall


def test_routing_config_roles_and_fallback_order(tmp_path):
    cfg = _seed_providers(tmp_path)
    assert cfg.route_for_role("main") == ["p-a"]
    cfg.save_routing({"compaction": "p-b", "subagent": "p-c", "vision": "p-b"},
                     ["p-b", "p-c"])
    routes = cfg.routing()["routes"]
    assert routes["main"] == ["p-a", "p-b", "p-c"]
    assert routes["compaction"] == ["p-b", "p-c", "p-a"]
    assert routes["subagent"] == ["p-c", "p-b", "p-a"]
    assert routes["vision"] == ["p-b", "p-c", "p-a"]
    view = cfg.masked()
    assert view["roles"] == {
        "main": "p-a", "compaction": "p-b", "subagent": "p-c", "vision": "p-b",
    }
    assert view["fallback_ids"] == ["p-b", "p-c"]

    # 删除被角色/回退链引用的供应商：引用自动失效，不留悬空 id
    cfg.delete_provider("p-b")
    data = cfg.routing()
    assert data["routes"]["main"] == ["p-a", "p-c"]
    assert data["routes"]["subagent"] == ["p-c", "p-a"]
    # 视觉角色留空 = 关闭视觉通道；删除被指定的供应商后回到关闭状态
    assert data["routes"]["vision"] == []
    assert "p-b" not in data["fallback_ids"]


def test_apply_to_env_vision_role_and_opposite_env_cleanup(tmp_path, monkeypatch):
    keys = ("YOAI_BASE_URL", "YOAI_API_KEY", "YOAI_MODEL", "YOAI_MODEL_BACKEND",
            "YOAI_RESPONSES_BASE_URL", "YOAI_RESPONSES_API_KEY",
            "YOAI_RESPONSES_MODEL", "YOAI_RESPONSES_HEADERS",
            "YOAI_VISION_BASE_URL", "YOAI_VISION_API_KEY", "YOAI_VISION_MODEL")
    for k in keys:
        monkeypatch.setenv(k, "seed")
    cfg = _seed_providers(tmp_path)
    cfg.save_routing({"vision": "p-b"}, ["p-c"])
    cfg.apply_to_env()
    assert os.environ["YOAI_BASE_URL"] == "https://a.example.test/v1"
    assert os.environ["YOAI_VISION_BASE_URL"] == "https://b.example.test/v1"
    assert os.environ["YOAI_VISION_MODEL"] == "model-b"
    assert "YOAI_RESPONSES_BASE_URL" not in os.environ

    cfg.save_routing({"vision": ""}, ["p-c"])
    cfg.apply_to_env()
    assert "YOAI_VISION_BASE_URL" not in os.environ
    assert "YOAI_VISION_API_KEY" not in os.environ


def test_circuit_breaker_cooldown_and_recovery():
    clock = FakeClock(500.0)
    breaker = CircuitBreaker(base_cooldown=60.0, max_cooldown=600.0,
                             clock=clock.now)
    first = breaker.record_failure("p-a", "http_429")
    assert first == 60.0
    assert breaker.is_open("p-a")
    clock.t += 61.0
    assert not breaker.is_open("p-a")
    second = breaker.record_failure("p-a", "http_429")
    assert second == 120.0
    quota = breaker.record_failure("p-b", "http_402")
    assert quota == 600.0
    assert breaker.snapshot()["p-b"]["remaining_s"] == 600.0
    breaker.record_success("p-a")
    assert not breaker.is_open("p-a")
    assert breaker.snapshot().get("p-a") is None


def test_failover_switches_health_audit_and_cooldown(tmp_path):
    cfg = _seed_providers(tmp_path)
    cfg.save_routing({}, ["p-b", "p-c"])
    clock = FakeClock()
    adapters = {
        "p-a": FakeAdapter("A", [(402, "余额不足"), "ok"]),
        "p-b": FakeAdapter("B", ["ok", "ok"]),
        "p-c": FakeAdapter("C", ["ok"]),
    }
    breaker = CircuitBreaker(base_cooldown=60.0, clock=clock.now)
    router = build_router_from_config(
        tmp_path,
        adapter_factory=lambda p: adapters[p["id"]],
        breaker=breaker,
        clock=clock.monotonic,
    )
    assert router is not None
    msgs = [{"role": "user", "content": "hi"}]

    first = asyncio.run(router.achat(msgs))
    assert first.content == "ok:B"
    assert adapters["p-a"].calls == 1 and adapters["p-b"].calls == 1
    notices = router.drain_notices()
    assert len(notices) == 1
    assert notices[0]["from_id"] == "p-a" and notices[0]["to_id"] == "p-b"
    assert notices[0]["status"] == "http_402"
    assert router.drain_notices() == []

    # 冷却期内第二次调用直接跳过 p-a
    second = asyncio.run(router.achat(msgs))
    assert second.content == "ok:B"
    assert adapters["p-a"].calls == 1 and adapters["p-b"].calls == 2
    assert router.drain_notices() == []

    health = ModelHealthStore(tmp_path).summary(["p-a", "p-b", "p-c"],
                                               cooldowns=breaker.snapshot())
    assert health["p-a"]["attempts"] == 1 and health["p-a"]["failures"] == 1
    assert health["p-a"]["state"] == "cooldown"
    # 402 余额不足按更长冷却（默认 10 分钟）处理
    assert health["p-a"]["cooldown_remaining_s"] == 600.0
    assert health["p-b"]["attempts"] == 2 and health["p-b"]["success_rate"] == 100.0
    assert health["p-c"]["attempts"] == 0 and health["p-c"]["state"] == "unknown"

    audit_text = (tmp_path / "audit" / "security.jsonl").read_text(encoding="utf-8")
    events = [json.loads(line) for line in audit_text.splitlines() if line.strip()]
    failovers = [e for e in events if e.get("event") == "model_failover"]
    assert len(failovers) == 1
    assert failovers[0]["from_id"] == "p-a" and failovers[0]["to_id"] == "p-b"
    assert "sk-a" not in audit_text and "sk-b" not in audit_text

    # 冷却结束自动重新尝试主供应商（假适配器下一次返回成功）
    clock.t += 601.0
    third = asyncio.run(router.achat(msgs))
    assert third.content == "ok:A"
    assert adapters["p-a"].calls == 2
    assert health["p-b"]["attempts"] == 2


def test_role_routing_uses_assigned_provider_and_falls_back(tmp_path):
    cfg = _seed_providers(tmp_path)
    # 压缩走 B，子代理跟随主对话；共享回退链 B -> C
    cfg.save_routing({"compaction": "p-b"}, ["p-b", "p-c"])
    adapters = {
        "p-a": FakeAdapter("A", ["ok"]),
        "p-b": FakeAdapter("B", [(503, "服务不可用"), "ok"]),
        "p-c": FakeAdapter("C", ["ok"]),
    }
    clock = FakeClock()
    router = build_router_from_config(
        tmp_path,
        adapter_factory=lambda p: adapters[p["id"]],
        breaker=CircuitBreaker(base_cooldown=60.0, clock=clock.now),
        clock=clock.monotonic,
    )
    assert router is not None
    assert router.routes["compaction"] == ["p-b", "p-c", "p-a"]

    compact_model = router.for_role("compaction")
    resp = asyncio.run(compact_model.achat([{"role": "user", "content": "摘要"}]))
    assert resp.content == "ok:C"
    assert adapters["p-b"].calls == 1 and adapters["p-c"].calls == 1
    assert adapters["p-a"].calls == 0
    notices = router.drain_notices()
    assert len(notices) == 1 and notices[0]["role"] == "compaction"
    assert notices[0]["from_id"] == "p-b" and notices[0]["to_id"] == "p-c"


def test_all_providers_fail_returns_error_and_all_open_probes_soonest(tmp_path):
    cfg = _seed_providers(tmp_path)
    cfg.save_routing({}, ["p-b"])
    clock = FakeClock()
    adapters = {
        "p-a": FakeAdapter("A", [(402, "A 没额度"), (429, "A 限流"), "ok"]),
        "p-b": FakeAdapter("B", [(500, "B 炸了"), "ok"]),
        "p-c": FakeAdapter("C", ["ok"]),
    }
    breaker = CircuitBreaker(base_cooldown=60.0, clock=clock.now)
    router = ModelRouterProvider(
        cfg.routing()["providers"], cfg.routing()["routes"], data_dir=tmp_path,
        adapter_factory=lambda p: adapters[p["id"]], breaker=breaker,
        clock=clock.monotonic,
    )
    resp = asyncio.run(router.achat([{"role": "user", "content": "hi"}]))
    assert "[模型网关错误]" in resp.content and "B 炸了" in resp.content
    assert adapters["p-a"].calls == 1 and adapters["p-b"].calls == 1
    assert router.drain_notices() == []

    # 两家都冷却：按剩余时间最短的探测（A 冷却 600s，B 冷却 60s → 先试 B）
    resp2 = asyncio.run(router.achat([{"role": "user", "content": "hi"}]))
    assert resp2.content == "ok:B"
    assert adapters["p-b"].calls == 2
    assert not breaker.is_open("p-b")


def test_router_drains_adapter_stream_outboxes(tmp_path):
    cfg = _seed_providers(tmp_path)
    adapters = {"p-a": FakeAdapter("A", ["ok"])}
    router = build_router_from_config(
        tmp_path, adapter_factory=lambda p: adapters[p["id"]], audit=False)
    assert router is not None
    adapters["p-a"].text_outbox.append((1, "你好"))
    adapters["p-a"].thinking_outbox.append("思考")
    assert router.drain_text() == [(1, "你好")]
    assert router.drain_thinking() == ["思考"]


def test_runtime_routing_set_command_saves_and_returns_health(tmp_path, monkeypatch):
    env_keys = ("YOAI_BASE_URL", "YOAI_API_KEY", "YOAI_MODEL", "YOAI_MODEL_BACKEND",
                "YOAI_RESPONSES_BASE_URL", "YOAI_RESPONSES_API_KEY",
                "YOAI_RESPONSES_MODEL", "YOAI_RESPONSES_HEADERS",
                "YOAI_VISION_BASE_URL", "YOAI_VISION_API_KEY", "YOAI_VISION_MODEL",
                "YOAI_MODEL_CONTEXT_WINDOW")
    for k in env_keys:
        monkeypatch.setenv(k, "seed")
    monkeypatch.setenv("YOAI_DATA_DIR", str(tmp_path))
    runtime_dir = Path(__file__).resolve().parents[1] / "apps" / "desktop-tauri" / "runtime"
    if str(runtime_dir) not in sys.path:
        sys.path.insert(0, str(runtime_dir))
    import yoai_runtime  # noqa: E402

    cfg = _seed_providers(tmp_path)
    cfg.save_routing({"compaction": "p-b"}, ["p-b", "p-c"])
    health = ModelHealthStore(tmp_path)
    health.record(provider_id="p-b", provider_name="B", model="model-b",
                  role="main", ok=True, status="ok", latency_ms=120)
    rt = yoai_runtime.Runtime()
    sent: list[dict] = []

    async def fake_send(msg):
        sent.append(msg)

    async def fake_rebuild():
        return True

    rt.send = fake_send  # type: ignore[method-assign]
    rt._rebuild_main_model = fake_rebuild  # type: ignore[method-assign]
    asyncio.run(rt._handle_model_config("model.routing_set", {
        "roles": {"compaction": "p-b", "subagent": "", "vision": "p-c"},
        "fallback_ids": ["p-c", "p-b"],
    }))
    ack = sent[-1]
    assert ack["type"] == "model.config_ack"
    cfg_view = ack["config"]
    assert cfg_view["roles"]["compaction"] == "p-b"
    assert cfg_view["roles"]["vision"] == "p-c"
    assert cfg_view["fallback_ids"] == ["p-c", "p-b"]
    assert cfg_view["health"]["p-b"]["success_rate"] == 100.0
    assert cfg_view["health"]["p-a"]["state"] == "unknown"
    assert "sk-a" not in json.dumps(cfg_view, ensure_ascii=False)


def test_drill_failover_real_fallback_does_not_pollute_state(tmp_path):
    cfg = _seed_providers(tmp_path)
    cfg.save_routing({}, ["p-b"])
    adapters = {"p-a": FakeAdapter("A", []), "p-b": FakeAdapter("B", ["ok"])}
    router = build_router_from_config(
        tmp_path, adapter_factory=lambda p: adapters[p["id"]], audit=False)
    result = asyncio.run(router.drill_failover("main"))
    assert result["ok"] is True
    assert result["mode"] == "real_fallback"
    assert result["simulated_fallback"] is False
    assert result["primary_id"] == "p-a"
    assert result["winner_id"] == "p-b"
    assert len(result["steps"]) == 2
    assert result["steps"][0]["id"] == "p-a" and not result["steps"][0]["ok"]
    assert result["steps"][0]["simulated"] is True
    assert result["steps"][0]["status"] == "http_402"
    assert result["steps"][1]["id"] == "p-b" and result["steps"][1]["ok"] is True
    assert result["steps"][1]["latency_ms"] >= 0
    assert "自动切到「B 备用」" in result["message"]
    # 主供应商没有被真实请求；备用只发了一条极小请求
    assert adapters["p-a"].calls == 0
    assert adapters["p-b"].calls == 1
    # 演练不污染真实健康记录/熔断/切换通知
    assert not (tmp_path / "runs" / "model_health.jsonl").exists()
    assert router.breaker_snapshot() == {}
    assert router.health_summary()["p-a"]["attempts"] == 0
    assert router.drain_notices() == []


def test_drill_failover_builtin_mock_without_fallback(tmp_path):
    _seed_providers(tmp_path)
    adapters = {"p-a": FakeAdapter("A", [])}
    router = build_router_from_config(
        tmp_path, adapter_factory=lambda p: adapters[p["id"]], audit=False)
    result = asyncio.run(router.drill_failover("main"))
    assert result["ok"] is True
    assert result["mode"] == "builtin_mock"
    assert result["simulated_fallback"] is True
    assert [s["id"] for s in result["steps"]] == ["p-a", "__drill_mock__"]
    assert result["steps"][1]["mock"] is True and result["steps"][1]["ok"] is True
    assert "内置模拟备用" in result["message"]
    assert adapters["p-a"].calls == 0
    assert not (tmp_path / "runs" / "model_health.jsonl").exists()
    assert router.breaker_snapshot() == {}


def test_drill_failover_all_real_fallbacks_fail_returns_false(tmp_path):
    cfg = _seed_providers(tmp_path)
    cfg.save_routing({}, ["p-b"])
    adapters = {
        "p-a": FakeAdapter("A", []),
        "p-b": FakeAdapter("B", [(503, "upstream down")]),
    }
    router = build_router_from_config(
        tmp_path, adapter_factory=lambda p: adapters[p["id"]], audit=False)
    result = asyncio.run(router.drill_failover("main"))
    assert result["ok"] is False
    assert result["mode"] == "real_fallback"
    assert result["steps"][0]["status"] == "http_402"
    assert result["steps"][1]["id"] == "p-b" and not result["steps"][1]["ok"]
    assert result["steps"][1]["status"] == "http_503"
    assert "失败" in result["message"]
    assert adapters["p-a"].calls == 0
    assert adapters["p-b"].calls == 1
    assert not (tmp_path / "runs" / "model_health.jsonl").exists()
    assert router.breaker_snapshot() == {}


def test_runtime_drill_command_returns_drill_result(tmp_path, monkeypatch):
    for k in ("YOAI_BASE_URL", "YOAI_API_KEY", "YOAI_MODEL", "YOAI_MODEL_BACKEND"):
        monkeypatch.setenv(k, "seed")
    monkeypatch.setenv("YOAI_DATA_DIR", str(tmp_path))
    runtime_dir = Path(__file__).resolve().parents[1] / "apps" / "desktop-tauri" / "runtime"
    if str(runtime_dir) not in sys.path:
        sys.path.insert(0, str(runtime_dir))
    import yoai_runtime  # noqa: E402

    _seed_providers(tmp_path)
    rt = yoai_runtime.Runtime()
    sent: list[dict] = []

    async def fake_send(msg):
        sent.append(msg)

    class StubRouter:
        async def drill_failover(self, role="main"):
            return {
                "ok": True, "mode": "builtin_mock", "role": role, "role_label": "主对话",
                "chain": [], "steps": [], "message": "演练通过（内置模拟备用）",
            }

    rt.send = fake_send  # type: ignore[method-assign]
    rt.model_router = StubRouter()  # type: ignore[assignment]
    asyncio.run(rt._handle_model_config("model.drill_failover", {"role": "main"}))
    ack = sent[-1]
    assert ack["type"] == "model.config_ack"
    assert ack["message"] == "演练通过（内置模拟备用）"
    assert ack["drill"]["ok"] is True
    assert ack["drill"]["mode"] == "builtin_mock"
    assert "health" in ack["config"]