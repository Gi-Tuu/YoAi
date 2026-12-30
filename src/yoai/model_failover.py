"""多模型编排：角色分工 + 自动故障转移 + 熔断冷却 + 健康统计。

设计目标（2026-12-18）：
- 供应商不再只有「当前生效」一个：主对话/上下文压缩/子代理/视觉可各选一个；
  所有角色共享一条主供应商回退链（显式勾选的 fallback_ids）。
- 调用失败（401/402/403/404/429/5xx/超时/断连/空响应）自动按顺序切到下一个，
  上下文由调用方保留，模型层只换底层供应商；全部失败才返回最后一条错误。
- 连续失败触发熔断冷却：冷却期内跳过该供应商；冷却结束自动半开放行；
  全部都在冷却时按剩余时间最短的探测一个，避免永久锁死。
- 所有尝试写 runs/model_health.jsonl（不回显/不落盘 key），模型页展示成功率/延迟；
  真正发生切换时写 audit/security.jsonl 的 model_failover 事件并给 UI 发通知。
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable

from yai_core.types import ModelResponse

from yoai.adapters.base import AdapterResult
from yoai.models.gateway_provider import GatewayModelProvider
from yoai.models.openai_compat_adapter import OpenAICompatAdapter
from yoai.models.responses_adapter import ResponsesAdapter
from yoai.security import audit_security, sanitize_for_audit

_log = logging.getLogger(__name__)

ROLE_VALUES = ("main", "compaction", "subagent", "vision")
ROLE_LABELS = {
    "main": "主对话",
    "compaction": "上下文压缩",
    "subagent": "子代理",
    "vision": "视觉",
}


def _pool_inner_retries(p: dict[str, Any]) -> int:
    """故障转移池内单供应商的内层传输重试：默认 0（池本身负责切下一渠道，避免内层多次超时叠加卡顿）。
    档案显式配置 transport_retries / retries 时尊重配置；非法值回落 0 不影响该供应商入池。"""
    raw = p.get("transport_retries", p.get("retries"))
    if raw is None or raw == "":
        return 0
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0

def _reask_stall_for(p: dict) -> bool:
    """模型档案支持显式关闭 stall 过渡语重问；缺省保持 True 与历史行为一致。"""
    val = p.get("reask_on_stall", True)
    if isinstance(val, str):
        return val.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(val)


def _safe_error(text: Any, limit: int = 200) -> str:
    """错误摘要脱敏 + 截断（防止异常文本里夹带 key）。"""
    cleaned = sanitize_for_audit(str(text or ""))
    return str(cleaned)[:limit]


class CircuitBreaker:
    """按供应商 id 记录连续失败与冷却截止时间（进程内内存态）。"""

    def __init__(self, base_cooldown: float | None = None, *,
                 max_cooldown: float = 900.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        if base_cooldown is None:
            try:
                base_cooldown = float(os.environ.get("YOAI_FAILOVER_COOLDOWN", "60"))
            except ValueError:
                base_cooldown = 60.0
        self.base_cooldown = max(0.0, float(base_cooldown))
        self.max_cooldown = max(self.base_cooldown, float(max_cooldown))
        self.clock = clock
        self._state: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    def _duration(self, status: str, failures: int) -> float:
        if self.base_cooldown <= 0:
            return 0.0
        status = str(status or "")
        if status == "http_402":
            # 余额/额度耗尽：不是瞬时抖动，冷却更久（默认 10 分钟）
            raw = max(self.base_cooldown * 10, 300.0)
        elif status in ("http_401", "http_403", "http_404"):
            # Key 失效 / 模型下架：先冷却几分钟，避免每轮都撞墙
            raw = max(self.base_cooldown * 5, 300.0)
        else:
            raw = self.base_cooldown * (2 ** max(0, failures - 1))
        return min(raw, self.max_cooldown)

    def now(self) -> float:
        return float(self.clock())

    def remaining(self, provider_id: str, now: float | None = None) -> float:
        with self._lock:
            st = self._state.get(str(provider_id))
            if not st:
                return 0.0
            current = self.now() if now is None else float(now)
            return max(0.0, float(st.get("cooldown_until", 0.0)) - current)

    def is_open(self, provider_id: str, now: float | None = None) -> bool:
        return self.remaining(provider_id, now) > 0

    def record_success(self, provider_id: str) -> None:
        with self._lock:
            self._state.pop(str(provider_id), None)

    def record_failure(self, provider_id: str, status: str = "error") -> float:
        """记一次失败并返回本次冷却秒数。"""
        with self._lock:
            pid = str(provider_id)
            st = self._state.setdefault(pid, {
                "consecutive_failures": 0,
                "cooldown_until": 0.0,
                "last_status": "",
                "last_cooldown_s": 0.0,
                "last_failure_at": 0.0,
            })
            st["consecutive_failures"] = int(st.get("consecutive_failures", 0)) + 1
            duration = self._duration(str(status or "error"), st["consecutive_failures"])
            now = self.now()
            st["cooldown_until"] = now + duration
            st["last_status"] = str(status or "error")
            st["last_cooldown_s"] = round(duration, 1)
            st["last_failure_at"] = now
            return duration

    def snapshot(self, now: float | None = None) -> dict[str, dict[str, Any]]:
        current = self.now() if now is None else float(now)
        out: dict[str, dict[str, Any]] = {}
        with self._lock:
            for pid, st in self._state.items():
                out[pid] = {
                    "consecutive_failures": int(st.get("consecutive_failures", 0)),
                    "remaining_s": round(max(0.0, float(st.get("cooldown_until", 0.0)) - current), 1),
                    "last_status": st.get("last_status", ""),
                    "last_cooldown_s": float(st.get("last_cooldown_s", 0.0)),
                }
        return out


class ModelHealthStore:
    """模型调用健康记录（runs/model_health.jsonl，一行一次尝试，不含 key）。"""

    MAX_SCAN_LINES = 20_000

    def __init__(self, data_dir: str | Path | None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.path = (self.data_dir / "runs" / "model_health.jsonl") if self.data_dir else None
        self._lock = threading.RLock()

    def record(self, *, provider_id: str, provider_name: str, model: str,
               role: str, ok: bool, status: str, latency_ms: int,
               error: str = "", failover_from: str = "",
               attempts: int = 0, ttft_ms: int | None = None) -> dict[str, Any]:
        rec = {
            "at": time.time(),
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "provider_id": str(provider_id or ""),
            "provider_name": str(provider_name or ""),
            "model": str(model or ""),
            "role": str(role or "main"),
            "ok": bool(ok),
            "status": str(status or ("ok" if ok else "error")),
            "latency_ms": max(0, int(latency_ms or 0)),
            "error": _safe_error(error) if not ok else "",
        }
        if failover_from:
            rec["failover_from"] = str(failover_from)
        if attempts:
            rec["attempts"] = max(0, int(attempts or 0))
        if ttft_ms is not None:
            rec["ttft_ms"] = max(0, int(ttft_ms or 0))
        if self.path is not None:
            try:
                with self._lock:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    with open(self.path, "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            except OSError:
                pass
        return rec

    def summary(self, provider_ids: list[str] | None = None, *, days: float = 7.0,
                cooldowns: dict[str, dict[str, Any]] | None = None,
                now: float | None = None) -> dict[str, dict[str, Any]]:
        """按供应商聚合最近 N 天的尝试、成功率、平均延迟与熔断状态。"""
        current = time.time() if now is None else float(now)
        cutoff = current - max(0.0, float(days)) * 86400.0 if days > 0 else 0.0
        wanted = [str(x) for x in provider_ids] if provider_ids is not None else None
        stats: dict[str, dict[str, Any]] = {}

        def bucket(pid: str) -> dict[str, Any]:
            return stats.setdefault(pid, {
                "attempts": 0, "successes": 0, "failures": 0,
                "latency_sum": 0, "latency_count": 0,
                "ttft_sum": 0, "ttft_count": 0, "last": None,
            })

        if self.path is not None and self.path.exists():
            try:
                with self._lock:
                    lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
                for line in lines[-self.MAX_SCAN_LINES:]:
                    if not line.strip():
                        continue
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(rec, dict):
                        continue
                    at = rec.get("at")
                    try:
                        at_f = float(at)
                    except (TypeError, ValueError):
                        continue
                    if cutoff and at_f < cutoff:
                        continue
                    pid = str(rec.get("provider_id", "") or "")
                    if not pid or (wanted is not None and pid not in wanted):
                        continue
                    b = bucket(pid)
                    b["attempts"] += 1
                    if rec.get("ok"):
                        b["successes"] += 1
                    else:
                        b["failures"] += 1
                    try:
                        b["latency_sum"] += max(0, int(rec.get("latency_ms", 0) or 0))
                        b["latency_count"] += 1
                    except (TypeError, ValueError):
                        pass
                    if rec.get("ttft_ms") is not None:
                        try:
                            b["ttft_sum"] += max(0, int(rec.get("ttft_ms") or 0))
                            b["ttft_count"] += 1
                        except (TypeError, ValueError):
                            pass
                    prev = b["last"]
                    if prev is None or at_f >= float(prev.get("at", 0) or 0):
                        b["last"] = rec
            except OSError:
                pass

        ids = list(wanted) if wanted is not None else list(stats.keys())
        for pid in ids:
            bucket(pid)
        out: dict[str, dict[str, Any]] = {}
        for pid, b in stats.items():
            if wanted is not None and pid not in wanted:
                continue
            attempts = int(b["attempts"])
            successes = int(b["successes"])
            last = b["last"] if isinstance(b["last"], dict) else {}
            cd = (cooldowns or {}).get(pid) or {}
            remaining = float(cd.get("remaining_s", 0.0) or 0.0)
            last_ok = bool(last.get("ok")) if last else None
            if remaining > 0:
                state = "cooldown"
            elif attempts == 0:
                state = "unknown"
            elif last_ok:
                state = "ok"
            else:
                state = "degraded"
            out[pid] = {
                "attempts": attempts,
                "successes": successes,
                "failures": int(b["failures"]),
                "success_rate": round(100.0 * successes / attempts, 1) if attempts else None,
                "avg_latency_ms": (round(b["latency_sum"] / b["latency_count"])
                                   if b["latency_count"] else None),
                "avg_ttft_ms": (round(b["ttft_sum"] / b["ttft_count"])
                                if b["ttft_count"] else None),
                "last_status": str(last.get("status", "") or ""),
                "last_error": str(last.get("error", "") or ""),
                "last_at": last.get("at"),
                "last_latency_ms": last.get("latency_ms"),
                "last_ttft_ms": last.get("ttft_ms"),
                "cooldown_remaining_s": round(remaining, 1),
                "consecutive_failures": int(cd.get("consecutive_failures", 0) or 0),
                "state": state,
            }
        return out


class _DrillMockAdapter:
    """回退演练内置模拟备用：不联网、不耗 token，只验证编排链路。"""

    name = "内置模拟备用（未联网）"
    level = "L2"
    last_status = ""

    def __init__(self) -> None:
        self.enabled = True

    def available(self) -> bool:
        return True

    def capabilities(self) -> list[str]:
        return []

    def send(self, message: str = "", **_kwargs: Any) -> AdapterResult:
        return AdapterResult(ok=True, text="OK", detail="", meta={})


class RoleBoundModelProvider:
    """把路由器绑定到某个角色（压缩/子代理/视觉）的轻量代理。"""

    def __init__(self, router: "ModelRouterProvider", role: str) -> None:
        self.router = router
        self.role = str(role or "main")
        self.yai_multimodal = False

    @property
    def total_usage(self) -> dict[str, int]:
        return self.router.total_usage

    async def achat(self, messages: list[dict[str, Any]],
                    tools: list[dict[str, Any]] | None = None,
                    *, tier: str = "standard") -> ModelResponse:
        return await self.router.achat_for_role(
            self.role, messages, tools, tier=tier)

    def describe(self) -> dict[str, Any]:
        info = self.router.describe()
        info["role"] = self.role
        return info


class ModelRouterProvider:
    """Core ModelProvider：按角色选供应商，失败自动回退 + 熔断 + 健康统计。"""

    yai_multimodal = False

    def __init__(
        self,
        providers: list[dict[str, Any]],
        routes: dict[str, list[str]],
        *,
        data_dir: str | Path | None = None,
        adapter_factory: Callable[[dict[str, Any]], Any] | None = None,
        breaker: CircuitBreaker | None = None,
        health: ModelHealthStore | None = None,
        clock: Callable[[], float] | None = None,
        audit: bool = True,
    ) -> None:
        self.entries: dict[str, dict[str, Any]] = {}
        factory = adapter_factory
        for p in providers:
            if not isinstance(p, dict):
                continue
            pid = str(p.get("id", "") or "").strip()
            base = str(p.get("base_url", "") or "").strip()
            key = str(p.get("api_key", "") or "").strip()
            model = str(p.get("model", "") or "").strip()
            if not pid or pid in self.entries or not (base and key and model):
                continue
            backend = str(p.get("backend", "openai") or "openai").strip().lower()
            try:
                if factory is not None:
                    adapter = factory(p)
                elif backend == "responses":
                    adapter = ResponsesAdapter(
                        name=str(p.get("name") or "Responses API"),
                        provider_config=p,
                        retries=_pool_inner_retries(p),
                    )
                else:
                    adapter = OpenAICompatAdapter(
                        name=str(p.get("name") or "OpenAI 兼容网关"),
                        provider_config=p,
                        transport_retries=_pool_inner_retries(p),
                    )
                if adapter is None or not adapter.available():
                    continue
                gateway = GatewayModelProvider(adapter, **({} if _reask_stall_for(p) else {'reask_on_stall': False}))
                gateway.provider_id = pid
                gateway.provider_label = str(p.get("name") or pid)
                gateway.model_name_hint = model
                if data_dir is not None:
                    gateway.ledger_path = Path(data_dir) / "runs" / "model_calls.jsonl"
            except Exception as exc:  # noqa: BLE001 - 单个坏档案不影响其他供应商
                _log.warning("provider profile %s unusable, skipped: %s", pid, exc, exc_info=True)
                continue
            self.entries[pid] = {
                "id": pid,
                "name": str(p.get("name", "") or pid),
                "model": model,
                "backend": backend,
                "base_url": base,
                "gateway": gateway,
                "adapter": adapter,
            }
        self.routes: dict[str, list[str]] = {}
        for role in ROLE_VALUES:
            raw = routes.get(role) if isinstance(routes, dict) else None
            if not isinstance(raw, (list, tuple)):
                raw = routes.get("main", []) if isinstance(routes, dict) else []
            chain: list[str] = []
            for item in raw:
                cid = str(item or "").strip()
                if cid in self.entries and cid not in chain:
                    chain.append(cid)
            self.routes[role] = chain
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.breaker = breaker or CircuitBreaker()
        self.health = health or ModelHealthStore(self.data_dir)
        self._clock = clock or time.monotonic
        self._audit = bool(audit)
        self._notices: list[dict[str, Any]] = []
        self._lock = threading.RLock()
        self._last_provider: dict[str, str] = {}

    # ---- 兼容 Core / 既有包装层的属性 -------------------------------
    @property
    def total_usage(self) -> dict[str, int]:
        total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        for entry in self.entries.values():
            usage = getattr(entry["gateway"], "total_usage", {}) or {}
            for k in total:
                try:
                    total[k] += int(usage.get(k, 0) or 0)
                except (TypeError, ValueError):
                    pass
        return total

    @property
    def model(self) -> str:
        chain = self.routes.get("main") or []
        if chain:
            return str(self.entries[chain[0]]["model"])
        if self.entries:
            return str(next(iter(self.entries.values()))["model"])
        return ""

    def _config(self) -> tuple[str, str, str]:
        """只供 model_context.provider_model_name 读模型名；key 不返回。"""
        return "", "", self.model

    def for_role(self, role: str) -> RoleBoundModelProvider:
        return RoleBoundModelProvider(self, role)

    # ---- 流式增量 & 切换通知 -----------------------------------------
    def drain_text(self) -> list[tuple[int, str]]:
        items: list[tuple[int, str]] = []
        for entry in self.entries.values():
            fn = getattr(entry["adapter"], "drain_text", None)
            if callable(fn):
                try:
                    items.extend(fn() or [])
                except Exception as exc:  # noqa: BLE001 - 增量提取失败不影响回复
                    _log.warning("drain_text callback failed: %s", exc, exc_info=True)
        return items

    def drain_thinking(self) -> list[str]:
        items: list[str] = []
        for entry in self.entries.values():
            fn = getattr(entry["adapter"], "drain_thinking", None)
            if callable(fn):
                try:
                    items.extend(fn() or [])
                except Exception as exc:  # noqa: BLE001 - 思考流提取失败不影响回复
                    _log.warning("drain_thinking callback failed: %s", exc, exc_info=True)
        return items

    def drain_notices(self) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._notices)
            self._notices.clear()
        return items

    # ---- 路由与故障转移 ----------------------------------------------
    async def achat(self, messages: list[dict[str, Any]],
                    tools: list[dict[str, Any]] | None = None,
                    *, tier: str = "standard") -> ModelResponse:
        return await self.achat_for_role("main", messages, tools, tier=tier)

    def _ordered_chain(self, role: str, *, breaker: CircuitBreaker | None = None) -> list[str]:
        chain = list(self.routes.get(role) or [])
        if not chain and role != "main":
            chain = list(self.routes.get("main") or [])
        if not chain:
            return []
        br = breaker or self.breaker
        now = br.now()
        ready = [cid for cid in chain if not br.is_open(cid, now)]
        if ready:
            return ready
        # 全部在冷却：按剩余时间最短的优先探测，避免永久不可用
        return sorted(chain, key=lambda cid: br.remaining(cid, now))

    async def achat_for_role(self, role: str, messages: list[dict[str, Any]],
                             tools: list[dict[str, Any]] | None = None,
                             *, tier: str = "standard") -> ModelResponse:
        return await self._achat_for_role_internal(role, messages, tools, tier=tier)

    async def _achat_for_role_internal(
        self,
        role: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        tier: str = "standard",
        breaker: CircuitBreaker | None = None,
        health: ModelHealthStore | None = None,
        forced_fail: dict[str, dict[str, str]] | None = None,
        emit_notice: bool = True,
        trace: list[dict[str, Any]] | None = None,
        extra_entries: dict[str, dict[str, Any]] | None = None,
        chain_override: list[str] | None = None,
    ) -> ModelResponse:
        role = str(role or "main")
        if role not in ROLE_VALUES:
            role = "main"
        br = breaker or self.breaker
        hs = health or self.health
        if chain_override is not None:
            chain = [cid for cid in chain_override
                     if cid in self.entries or (extra_entries and cid in extra_entries)]
        else:
            chain = self._ordered_chain(role, breaker=br)
        if not chain:
            return ModelResponse(
                content="[模型网关错误] 当前角色未配置可用的模型供应商，请到设置 → 模型 检查配置。",
                usage=None,
            )
        failed: list[dict[str, Any]] = []
        last_response: ModelResponse | None = None
        for cid in chain:
            entry = extra_entries.get(cid) if extra_entries else None
            if entry is None:
                entry = self.entries.get(cid)
            if entry is None:
                continue
            gateway: GatewayModelProvider = entry["gateway"]
            forced = forced_fail.get(cid) if forced_fail else None
            call_meta: dict[str, Any] = {}
            if forced is not None:
                status = str(forced.get("status", "http_402") or "http_402")
                detail = _safe_error(forced.get("detail", "演练注入失败"))
                err: dict[str, Any] | None = {
                    "detail": detail, "status": status, "kind": "drill"}
                response = ModelResponse(
                    content=f"[模型网关错误] {detail}", usage=None)
                latency_ms = 0
            else:
                started = self._clock()
                try:
                    from yoai.models.call_ledger import (
                        current_model_role, current_provider_id,
                    )
                    _t_role = current_model_role.set(role)
                    _t_pid = current_provider_id.set(str(cid))
                    try:
                        response = await gateway.achat(messages, tools, tier=tier)
                    finally:
                        for _v, _tok in ((current_model_role, _t_role),
                                         (current_provider_id, _t_pid)):
                            try:
                                _v.reset(_tok)
                            except Exception:  # noqa: BLE001
                                pass
                    err = getattr(gateway, "last_error", None)
                    raw_meta = getattr(gateway, "last_call_meta", None)
                    if isinstance(raw_meta, dict):
                        call_meta = dict(raw_meta)
                except Exception as exc:  # noqa: BLE001 - 防御性兜底，任何异常都走回退
                    _log.warning("gateway call raised %s, switching to fallback chain: %s", type(exc).__name__, exc, exc_info=True)
                    response = ModelResponse(
                        content=f"[模型网关错误] {type(exc).__name__}: {exc}", usage=None)
                    err = {"detail": f"{type(exc).__name__}: {exc}",
                           "status": "exception", "kind": "exception"}
                latency_ms = max(0, int(round((self._clock() - started) * 1000)))
                status = ""
                detail = ""
                if err:
                    status = str(err.get("status", "") or "error")
                    detail = _safe_error(err.get("detail", ""))
            last_response = response
            from_id = failed[0]["id"] if failed else ""

            if not err:
                br.record_success(cid)
                if emit_notice:
                    self._last_provider[role] = cid
                call_attempts = int(call_meta.get("attempts", 0) or 0)
                call_ttft = call_meta.get("ttft_ms")
                hs.record(
                    provider_id=cid, provider_name=entry["name"], model=entry["model"],
                    role=role, ok=True, status="ok", latency_ms=latency_ms,
                    failover_from=from_id,
                    attempts=call_attempts, ttft_ms=call_ttft,
                )
                if trace is not None:
                    rec = {
                        "id": cid, "name": entry["name"], "model": entry["model"],
                        "ok": True, "status": "ok", "detail": "",
                        "latency_ms": latency_ms, "failover_from": from_id,
                        "attempts": call_attempts, "ttft_ms": call_ttft,
                        "simulated": forced is not None,
                        "mock": entry.get("backend") == "drill_mock",
                    }
                    if isinstance(call_meta.get("context"), dict):
                        rec["context"] = dict(call_meta["context"])
                    trace.append(rec)
                if failed and emit_notice:
                    first = failed[0]
                    notice = {
                        "role": role,
                        "role_label": ROLE_LABELS.get(role, role),
                        "from_id": first["id"],
                        "from_name": first["name"],
                        "from_model": first["model"],
                        "to_id": cid,
                        "to_name": entry["name"],
                        "to_model": entry["model"],
                        "status": first["status"],
                        "reason": first["detail"],
                        "failed": list(failed),
                    }
                    with self._lock:
                        self._notices.append(notice)
                        if len(self._notices) > 100:
                            self._notices = self._notices[-100:]
                    if self._audit and self.data_dir is not None:
                        audit_security(
                            self.data_dir, "model_failover",
                            role=role, from_id=first["id"], from_name=first["name"],
                            to_id=cid, to_name=entry["name"], to_model=entry["model"],
                            status=first["status"], reason=first["detail"],
                        )
                return response

            cooldown_s = br.record_failure(cid, status)
            call_attempts = int(call_meta.get("attempts", 0) or 0)
            hs.record(
                provider_id=cid, provider_name=entry["name"], model=entry["model"],
                role=role, ok=False, status=status, latency_ms=latency_ms,
                error=detail, attempts=call_attempts,
            )
            failed.append({
                "id": cid, "name": entry["name"], "model": entry["model"],
                "status": status, "detail": detail, "cooldown_s": cooldown_s,
            })
            if trace is not None:
                trace.append({
                    "id": cid, "name": entry["name"], "model": entry["model"],
                    "ok": False, "status": status, "detail": detail,
                    "latency_ms": latency_ms, "failover_from": from_id,
                    "attempts": call_attempts,
                    "simulated": forced is not None,
                    "mock": entry.get("backend") == "drill_mock",
                })

        if last_response is not None:
            return last_response
        return ModelResponse(content="[模型网关错误] 模型调用失败，且没有可用回退。", usage=None)

    async def drill_failover(self, role: str = "main", *,
                             prompt: str = "只回复：OK") -> dict[str, Any]:
        """演练主对话回退链：强制主供应商模拟 HTTP 402，验证能否切到备用并收到响应。

        - 有真实备用供应商：真实调用备用供应商（只发一条极短请求）；不真实请求主供应商。
        - 没有真实备用：切到内置模拟备用，仅验证编排链路，不联网。
        演练使用独立的临时熔断器/健康存储，不污染真实健康统计与熔断状态。
        """
        role = str(role or "main")
        if role not in ROLE_VALUES:
            role = "main"
        base_chain = list(self.routes.get(role) or [])
        if not base_chain and role != "main":
            base_chain = list(self.routes.get("main") or [])
        base_chain = [cid for cid in base_chain if cid in self.entries]
        role_label = ROLE_LABELS.get(role, role)
        if not base_chain:
            return {
                "ok": False, "mode": "none", "role": role, "role_label": role_label,
                "chain": [], "steps": [],
                "message": "当前角色没有可用的模型供应商，无法演练。",
            }
        drill_breaker = CircuitBreaker(
            self.breaker.base_cooldown,
            max_cooldown=self.breaker.max_cooldown,
            clock=self.breaker.clock,
        )
        ordered = self._ordered_chain(role, breaker=drill_breaker)
        if not ordered:
            ordered = list(base_chain)
        primary = ordered[0]
        extra_entries: dict[str, dict[str, Any]] | None = None
        chain_override: list[str] | None = None
        mode = "real_fallback"
        if len(ordered) < 2:
            mode = "builtin_mock"
            mock_adapter = _DrillMockAdapter()
            mock_gateway = GatewayModelProvider(mock_adapter)
            extra_entries = {
                "__drill_mock__": {
                    "id": "__drill_mock__", "name": mock_adapter.name,
                    "model": "drill-ok", "backend": "drill_mock", "base_url": "",
                    "gateway": mock_gateway, "adapter": mock_adapter,
                },
            }
            chain_override = [primary, "__drill_mock__"]

        trace: list[dict[str, Any]] = []
        forced_detail = "演练注入：模拟 HTTP 402（余额/额度耗尽），未真实请求主供应商"
        response = await self._achat_for_role_internal(
            role,
            [{"role": "user", "content": str(prompt or "只回复：OK")}],
            None,
            tier="standard",
            breaker=drill_breaker,
            health=ModelHealthStore(None),
            forced_fail={primary: {"status": "http_402", "detail": forced_detail}},
            emit_notice=False,
            trace=trace,
            extra_entries=extra_entries,
            chain_override=chain_override,
        )
        failed = [step for step in trace if not step.get("ok")]
        winner = next((step for step in trace if step.get("ok")), None)
        ok = bool(failed and winner and winner.get("id") != primary)
        primary_name = self.entries[primary]["name"]
        chain_view = [
            {"id": cid, "name": self.entries[cid]["name"],
             "model": self.entries[cid]["model"]}
            for cid in ordered
        ]
        if ok and winner is not None:
            if mode == "builtin_mock":
                message = (
                    f"演练通过（内置模拟备用）：模拟「{primary_name}」HTTP 402 后自动切换并收到响应。"
                    "本次未联网、未改动真实健康/熔断状态；新增并勾选第二个供应商后可做真实回退演练。"
                )
            else:
                message = (
                    f"回退演练通过：模拟「{primary_name}」HTTP 402 后，"
                    f"自动切到「{winner['name']}」并收到响应（{winner['latency_ms']}ms）。"
                )
        elif not ok:
            last = failed[-1] if failed else {}
            message = (
                f"回退演练失败：模拟「{primary_name}」HTTP 402 后没有备用供应商成功响应"
                + (f"（最后错误：{last.get('detail', '')}）" if last.get("detail") else "。")
            )
        else:
            message = "回退演练完成，但结果异常。"
        return {
            "ok": ok,
            "mode": mode,
            "role": role,
            "role_label": role_label,
            "chain": chain_view,
            "steps": trace,
            "primary_id": primary,
            "primary_name": primary_name,
            "winner_id": winner["id"] if winner else "",
            "winner_name": winner["name"] if winner else "",
            "winner_model": winner["model"] if winner else "",
            "status": "http_402",
            "reason": forced_detail,
            "simulated_fallback": mode == "builtin_mock",
            "reply": response.content[:160] if ok else "",
            "message": message,
        }

    # ---- 视图 / 调试 --------------------------------------------------
    def breaker_snapshot(self) -> dict[str, dict[str, Any]]:
        return self.breaker.snapshot()

    def health_summary(self, *, days: float = 7.0) -> dict[str, dict[str, Any]]:
        return self.health.summary(
            list(self.entries.keys()), days=days,
            cooldowns=self.breaker.snapshot(),
        )

    def describe(self) -> dict[str, Any]:
        return {
            "name": "模型编排",
            "providers": len(self.entries),
            "routes": {role: list(ids) for role, ids in self.routes.items()},
            "last_provider": dict(self._last_provider),
        }


def build_router_from_config(data_dir: str | Path, *,
                             adapter_factory: Callable[[dict[str, Any]], Any] | None = None,
                             breaker: CircuitBreaker | None = None,
                             health: ModelHealthStore | None = None,
                             clock: Callable[[], float] | None = None,
                             audit: bool = True) -> ModelRouterProvider | None:
    """按 model_config.json 的路由表构建路由器；没有可用的主对话供应商时返回 None。"""
    from yoai.model_config import ModelConfig

    payload = ModelConfig(data_dir).routing()
    router = ModelRouterProvider(
        payload.get("providers", []),
        payload.get("routes", {}),
        data_dir=data_dir,
        adapter_factory=adapter_factory,
        breaker=breaker,
        health=health,
        clock=clock,
        audit=audit,
    )
    active_route = router.routes.get("main", [])
    if not active_route or not any(cid in router.entries for cid in active_route):
        return None
    return router