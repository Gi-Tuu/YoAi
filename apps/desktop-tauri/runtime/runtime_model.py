"""Desktop runtime 模型配置、路由、指纹监控与快照。

本文件由 ``yoai_runtime.py`` 按职责拆出，保持原有 Runtime 方法语义不变。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any

from protocol import (
    PROTOCOL_VERSION, Seq, approval_recorded, approval_request, archive_state,
    search_results, attachment_ready, boundary_state, browser_opened, chat_ack, chat_msg, chat_msg_updated, chat_state,
    encode, error, event, evidence_recorded, file_changed, file_content, file_tree, final,
    evolution_report, feedback_recorded, mcp_ack, mcp_config, mcp_state,
    message_updated, model_config, model_config_ack, model_fingerprint_event,
    search_config, search_config_ack,
    permission_state, ready, rsi_meta_ack, rsi_meta_state,
    rsi_promoted, rsi_rolled_back, rsi_triggered, rsi_validated, share_exported,
    skill_ack, skill_config, skill_ct_result, skill_market_state, skill_state,
    snapshot, status,
    trial_report, trial_state, usage_state,
)
from runtime_helpers import (
    _HIGH_RISK_TOOLS,
    _append_run_usage,
    _claim_guard_enabled,
    _first_line,
    _gate_blocked_tools,
    _log,
    _task_timeout_s,
    _usage_snapshot,
    runtime_claim_guard_enabled,
    runtime_data_dir,
    runtime_task_timeout_s,
    search_local,
)


from functools import lru_cache as _lru_cache


@_lru_cache(maxsize=8192)
def _estimate_tokens_cached(text: str) -> int:
    from yai_core.kernel.context import estimate_tokens
    return estimate_tokens(text)


def _msg_cost_tokens_fast(message: Any, image_cost_tokens: int) -> int:
    """与 yai_core.message_cost_tokens 完全同结果；纯文本消息走 lru_cache。"""
    from yai_core.kernel.context import message_cost_tokens
    tool_calls = getattr(message, "tool_calls", None)
    parts = getattr(message, "parts", None)
    content = getattr(message, "content", "")
    if not tool_calls and not parts and isinstance(content, str):
        return _estimate_tokens_cached(content)
    return message_cost_tokens(message, image_cost_tokens=image_cost_tokens)


class RuntimeModelMixin:
    def _current_task_id(self) -> str:
        return getattr(self, "_active_task_id", "")

    def _current_run_id(self) -> str:
        return getattr(self, "_active_run_id", "")

    # ---- 状态快照（旧端侧栏卡片 + 会话管理的数据源）----
    def _model_name(self) -> str:
        try:
            from yoai.bootstrap import resolve_model_name
            return resolve_model_name(getattr(self.agent, "model", None) or self.agent)
        except Exception:  # noqa: BLE001
            return "未知"

    def _snapshot(self) -> dict[str, Any]:
        from yoai.bootstrap import clean_final_text
        from yai_core.kernel.context import Context
        loop = getattr(getattr(self.agent, "core", None), "_loop", None)
        _raw_loop_mt = getattr(loop, "context_max_tokens", None)
        _loop_max_tokens = int(_raw_loop_mt if _raw_loop_mt is not None else (getattr(self.agent, "_context_max_tokens", 0) or 0))
        _raw_loop_mc = getattr(loop, "context_max_chars", None)
        _loop_max_chars = int(_raw_loop_mc if _raw_loop_mc is not None else (getattr(self.agent, "_context_max_chars", 0) or 120000))
        try:
            # 快照计量必须用真实预算且 trim_on_add=False，否则默认 24000 字符上限会把长历史边塞边截断，
            # 造成「23,809 / 24,000 字符 99%」的假满提示（真实模型窗口远大于此）。
            context = Context("", max_chars=max(1, _loop_max_chars), max_tokens=_loop_max_tokens, trim_on_add=False)
        except Exception:  # noqa: BLE001
            context = Context("", trim_on_add=False)
        sessions = [s.to_dict() for s in self.sessions.list_sessions()]
        current = self.sessions.current
        history: list[dict[str, Any]] = []
        try:
            memory = self.agent.core.memory
            model_pairs = (memory.history_with_indices() if hasattr(memory, "history_with_indices")
                           else list(enumerate(memory.history())))
            for _, m in model_pairs:
                context.add(m)
            # UI 展示视图忽略 context_cleanup 系统隐藏（仅模型侧隐藏报错，用户仍可见）；
            # idx 仍是底层 store 原始下标，撤回/编辑/实时 run 去重均不受影响。
            if hasattr(memory, "ui_history_with_indices"):
                pairs = memory.ui_history_with_indices()
            else:
                pairs = model_pairs
            full = memory.history_full() if hasattr(memory, "history_full") else [m for _, m in model_pairs]
            timestamps = self.sessions.history_timestamps(current.id, full) if current else []
            trace_map: dict[int, Any] = {}
            if current is not None:
                try:
                    from yoai.run_trace_store import RunTraceStore, _parse_epoch, match_traces_to_history
                    ts_store = getattr(self, "run_trace_store", None)
                    if ts_store is None:
                        from runtime_helpers import runtime_data_dir
                        ts_store = RunTraceStore(runtime_data_dir())
                    traces = ts_store.merged_traces(current.id)
                    if traces:
                        entries = []
                        for i, m in enumerate(full):
                            ep = _parse_epoch(timestamps[i]) if timestamps and i < len(timestamps) else None
                            entries.append((str(getattr(m, "role", "") or ""), ep))
                        trace_map = match_traces_to_history(traces, entries)
                except Exception as exc:  # noqa: BLE001
                    _log(f"trace match failed: {exc}")
            for index, message in pairs:
                role = getattr(message, "role", "")
                if role not in ("user", "assistant"):
                    continue
                content = getattr(message, "content", "")
                if isinstance(content, list):
                    content = " ".join(
                        str(part.get("text", "")) for part in content
                        if isinstance(part, dict)
                    )
                if role == "assistant":
                    content = clean_final_text(str(content))
                item = {"role": role, "text": str(content), "idx": index}
                if str(content).lstrip().startswith("[模型网关错误]"):
                    item["is_error"] = True
                if timestamps and 0 <= index < len(timestamps):
                    item["at"] = timestamps[index]
                tr = trace_map.get(index)
                if tr is not None and role == "assistant":
                    item["run_trace"] = {
                        "state": str(tr.get("status") or "done"),
                        "duration_ms": int(tr.get("duration_ms") or 0),
                        "events": tr.get("events") or [],
                    }
                history.append(item)
        except Exception as exc:  # noqa: BLE001
            _log(f"history load failed: {exc}")
        facts: dict[str, str] = {}
        try:
            facts = {str(k): str(v) for k, v in self.agent.context.list_all().items()}
        except Exception:  # noqa: BLE001
            pass
        goals: list[dict[str, Any]] = []
        try:
            goals = [dict(g) for g in self.agent.goals.list_goals(journey=True)]
        except Exception:  # noqa: BLE001
            pass
        write_stats: dict[str, int] = {}
        try:
            write_stats = {k: int(v) for k, v in self.agent.last_write_stats().items()}
        except Exception:  # noqa: BLE001
            pass
        tools: list[str] = []
        try:
            tools = [str(t) for t in self.agent.list_tools()]
        except Exception:  # noqa: BLE001
            pass
        thinking_log: list[dict[str, Any]] = []
        if self.thinking_store is not None and current:
            try:
                thinking_log = self.thinking_store.load(current.id)
            except Exception:  # noqa: BLE001
                pass
        state = snapshot(
            sessions=sessions,
            current_id=current.id if current else "",
            history=history,
            model=self._model_name(),
            facts=facts,
            goals=goals,
            write_stats=write_stats,
            tools=tools,
            thinking_log=thinking_log,
            projects=self.projects.to_list() if self.projects is not None else [],
            **(self.file_changes.summary(
                session_id=self._session_id(),
                project_id=getattr(current, "project_id", "") if current else "",
            ) if self.file_changes is not None else {"artifacts": [], "changes": []}),
        )

        state["model_id"] = self.model_id
        state["model_options"] = [{"id": key, "label": label} for key, label in self.model_options.items()]
        _ctx_max_tokens = int(getattr(context, "max_tokens", 0) or 0)
        _comp_policy = getattr(loop, "compaction_policy", None) or getattr(self.agent, "_compaction_policy", None)
        if _ctx_max_tokens > 0:
            _trigger_tokens = int(getattr(_comp_policy, "max_tokens", 0) or 0) or int(
                int(getattr(self.agent, "_context_max_tokens", _ctx_max_tokens) or _ctx_max_tokens) * 0.85)
            state["context_usage"] = {
                "used": int(sum(
                    _msg_cost_tokens_fast(m, getattr(context, "image_cost_tokens", 1000))
                    for m in context.messages
                )),
                "limit": max(1, _trigger_tokens),
                "unit": "tokens",
            }
        else:
            _trigger_chars = int(getattr(_comp_policy, "hard_max_chars", 0) or 0) or int(int(context.max_chars) * 0.85)
            state["context_usage"] = {
                "used": int(context.total_chars()),
                "limit": max(1, _trigger_chars),
                "unit": "chars",
            }
        # 会话工作模式 + 按模型对齐的上下文预算（2026-12-16）
        from yoai.agent_modes import mode_catalog, normalize_mode
        state["agent_mode"] = normalize_mode(getattr(current, "agent_mode", "normal") if current else "normal")
        state["agent_modes"] = mode_catalog()
        ctx_budget: dict[str, Any] = {}
        try:
            policy = getattr(getattr(self.agent, "core", None), "policy", None)
            max_tokens = int(getattr(self.agent, "_context_max_tokens", 0) or 0)
            ctx_budget = {
                "model": str(getattr(self.agent, "_context_model_name", "") or ""),
                "window_tokens": int(getattr(self.agent, "_context_window_tokens", 0) or 0),
                "budget_tokens": max_tokens,
                "source": str(getattr(self.agent, "_context_budget_source", "") or ""),
                "hard_tokens": int(max_tokens * 0.85) if max_tokens > 0 else 0,
                "keep_recent_rounds": int(getattr(policy, "keep_recent_rounds", 3) or 3),
            }
        except Exception:  # noqa: BLE001
            ctx_budget = {}
        state["context_budget"] = ctx_budget
        return state

    def _build_model_provider(self, data_dir: Path, model_id: str):
        """构建主对话模型：openai/responses 走多模型编排，其余/未配置退回旧路径。"""
        from yoai.bootstrap import build_main_model, build_orchestrated_model
        if model_id in ("", "openai", "responses"):
            try:
                provider, archive, router_model = build_orchestrated_model(
                    data_dir, model_id=model_id)
                self.model_router = router_model
                return provider, archive
            except Exception as exc:  # noqa: BLE001 - 编排异常不拖垮启动
                _log(f"model orchestration unavailable, fallback: {exc}")
        self.model_router = None
        return build_main_model(data_dir, model_id=model_id)

    def _model_config_view(self, cfg: Any) -> dict[str, Any]:
        """模型配置页视图：脱敏配置 + 各供应商最近 7 天健康/熔断状态 + 指纹定时与趋势。"""
        view = cfg.masked()
        try:
            from yoai.model_failover import ModelHealthStore
            cooldowns = (self.model_router.breaker_snapshot()
                         if getattr(self, "model_router", None) is not None else {})
            ids = [str(p.get("id", "")) for p in view.get("providers", [])]
            view["health"] = ModelHealthStore(runtime_data_dir()).summary(
                ids, days=7, cooldowns=cooldowns)
        except Exception:  # noqa: BLE001 - 健康统计失败不影响配置读取
            view["health"] = {}
        try:
            from yoai.model_fingerprint_schedule import load_schedule
            view["fingerprint_schedule"] = load_schedule(runtime_data_dir())
        except Exception:  # noqa: BLE001
            view["fingerprint_schedule"] = {}
        try:
            from yoai.model_fingerprint import fingerprint_history, fingerprint_key
            if view.get("base_url") and view.get("model"):
                key = fingerprint_key(
                    str(view.get("active_id", "") or ""),
                    str(view.get("base_url", "") or ""),
                    str(view.get("model", "") or ""),
                )
                view["fingerprint_trend"] = fingerprint_history(runtime_data_dir(), key, limit=12)
        except Exception:  # noqa: BLE001 - 趋势读取失败不影响配置页
            pass
        return view

    async def _select_model(self, model_id: str) -> None:
        from yoai.user_config import UserConfig

        self._ensure_agent()
        if model_id not in self.model_options or any(not task.done() for task in self.tasks.values()):
            await self.send(error("protocol", "模型不可用或任务仍在执行"))
            return
        if model_id == self.model_id:
            return
        data_dir = runtime_data_dir()
        provider, _archive = self._build_model_provider(data_dir, model_id)
        UserConfig(data_dir).save({"desktop_model": model_id})
        self.sessions.replace_model_factory(lambda: provider)
        self.agent = self.sessions.current_agent()
        self.model_id = model_id
        await self._push_snapshot()
        await self._push_permission_state()

    async def _rebuild_main_model(self) -> bool:
        """按当前环境变量重建主对话模型；有任务在跑时不打断。"""
        if self.agent is None or any(not t.done() for t in self.tasks.values()):
            return False
        from yoai.bootstrap import available_main_models
        from yoai.user_config import UserConfig
        self.model_options = available_main_models()
        data_dir = runtime_data_dir()
        saved = UserConfig(data_dir).load().get("desktop_model")
        model_id = saved if isinstance(saved, str) and saved in self.model_options \
            else next(iter(self.model_options))
        provider, _archive = self._build_model_provider(data_dir, model_id)
        self.sessions.replace_model_factory(lambda: provider)
        self.agent = self.sessions.current_agent()
        self.model_id = model_id
        await self._push_snapshot()
        await self._push_permission_state()
        return True

    async def _handle_search_config(self, typ: str, cmd: dict[str, Any]) -> None:
        """联网搜索配置：读取（脱敏）/ 保存即生效 / 草稿测试。"""
        from yoai.web_search import SearchConfig, test_provider
        cfg = SearchConfig(runtime_data_dir())
        try:
            if typ == "search.config_get":
                await self.send(search_config(config=cfg.view()))
                return

            patch: dict[str, Any] = {}
            if isinstance(cmd.get("patch"), dict):
                patch.update(cmd["patch"])
            for key in ("tavily_enabled", "duckduckgo_enabled", "tavily_api_key", "searxng_url",
                        "serper_api_key", "brave_api_key", "exa_api_key",
                        "querit_api_key", "custom_providers", "mcp_search_sources",
                        "jina_mode", "jina_api_key", "language"):
                if key in cmd:
                    patch[key] = cmd[key]

            if typ == "search.config_set":
                cfg.save(patch)
                await self.send(search_config_ack(
                    message="搜索配置已保存并生效",
                    config=cfg.view(),
                ))
                return

            # search.config_test：用已保存配置 + 本次草稿合并后的配置测试，不落盘
            draft = cfg.merge(patch)
            query = str(cmd.get("query") or "Python 官方文档").strip() or "Python 官方文档"
            result = await asyncio.to_thread(
                test_provider, query, 3, config=draft)
            if result.get("ok"):
                names = ",".join(result.get("providers", {}).get("succeeded", [])) or "-"
                msg = (f"搜索测试成功：{result.get('count', 0)} 条结果，"
                       f"来源 {names}，用时 {result.get('elapsed_ms', 0)}ms")
            else:
                msg = f"搜索测试失败：{result.get('error') or '没有返回结果'}"
            await self.send(search_config_ack(
                message=msg, config=cfg.view(), test=result))
        except (ValueError, OSError) as exc:
            await self.send(error("search", f"搜索配置操作失败：{exc}"))

    async def _handle_model_config(self, typ: str, cmd: dict[str, Any]) -> None:
        """模型网关配置：读取（脱敏）/ 保存并生效 / 测试连接 / 多供应商切换与删除。"""
        from yoai.model_config import ModelConfig
        cfg = ModelConfig(runtime_data_dir())
        try:
            if typ == "model.config_get":
                await self.send(model_config(config=self._model_config_view(cfg)))
                return

            if typ == "model.routing_set":
                roles = cmd.get("roles") if isinstance(cmd.get("roles"), dict) else {}
                fallback_ids = cmd.get("fallback_ids") if isinstance(cmd.get("fallback_ids"), list) else []
                cfg.save_routing(roles, fallback_ids)
                cfg.apply_to_env()
                rebuilt = await self._rebuild_main_model()
                msg = "模型编排已保存并生效" if rebuilt else "模型编排已保存（有任务在运行，空闲后生效）"
                await self.send(model_config_ack(
                    message=msg, config=self._model_config_view(cfg),
                ))
                return

            if typ == "model.provider_switch":
                pid = str(cmd.get("provider_id", "") or "")
                data = cfg.switch_provider(pid)
                cfg.apply_to_env()
                await self._rebuild_main_model()
                active = next((p for p in data["providers"] if p["id"] == data["active_id"]), None)
                name = active.get("name", "") if active else ""
                await self.send(model_config_ack(
                    message=f"已切换到供应商：{name}" if name else "已切换供应商",
                    config=self._model_config_view(cfg),
                ))
                return

            if typ == "model.provider_delete":
                pid = str(cmd.get("provider_id", "") or "")
                cfg.delete_provider(pid)
                cfg.apply_to_env()
                await self._rebuild_main_model()
                await self.send(model_config_ack(
                    message="供应商已删除", config=self._model_config_view(cfg),
                ))
                return

            if typ == "model.drill_failover":
                route = "main"
                result: dict[str, Any]
                if self.model_router is None:
                    try:
                        self._ensure_agent()
                    except Exception as exc:  # noqa: BLE001
                        _log(f"drill ensure agent failed: {exc}")
                router_obj = self.model_router
                if router_obj is None:
                    result = {
                        "ok": False, "mode": "none", "role": "main", "role_label": "主对话",
                        "chain": [], "steps": [],
                        "message": "当前没有可用的多模型编排路由：请先保存模型配置并确认主对话已启用 OpenAI 兼容或 Responses 后端。",
                    }
                else:
                    try:
                        result = await router_obj.drill_failover(route)
                    except Exception as exc:  # noqa: BLE001 - 演练失败要返回可读原因
                        result = {
                            "ok": False, "mode": "error", "role": "main", "role_label": "主对话",
                            "chain": [], "steps": [],
                            "message": f"回退演练执行失败：{type(exc).__name__}: {str(exc)[:160]}",
                        }
                await self.send(model_config_ack(
                    message=str(result.get("message", "回退演练完成")),
                    config=self._model_config_view(cfg),
                    drill=result,
                ))
                return

            if typ == "model.config_test":
                # 用请求里的临时配置做最小验证，不落盘、不改当前生效配置
                patch = {k: cmd.get(k, "") for k in
                         ("backend", "base_url", "api_key", "model", "context_window")}
                headers = cmd.get("headers") or {}
                patch["headers"] = headers if isinstance(headers, dict) else {}
                # 前端拿着脱敏 key 来测试：还原成该供应商已保存的真 key
                pid: str | None = str(cmd.get("provider_id", "") or "") \
                    if "provider_id" in cmd else None
                patch["api_key"] = cfg.resolve_key(pid, patch["api_key"])
                ok, detail = await asyncio.to_thread(self._test_model_config, patch)
                await self.send(model_config_ack(
                    message=f"连接{'成功' if ok else '失败'}：{detail}",
                    config=self._model_config_view(cfg),
                ))
                return

            if typ == "model.fingerprint_run":
                # 测指纹：裸 API 固定探针 + 本地基线/历史；不落盘 key、不影响当前生效配置
                from yoai.model_fingerprint import run_fingerprint
                patch = {k: cmd.get(k, "") for k in
                         ("backend", "base_url", "api_key", "model", "context_window")}
                headers = cmd.get("headers") or {}
                patch["headers"] = headers if isinstance(headers, dict) else {}
                pid = str(cmd.get("provider_id", "") or "")
                patch["api_key"] = cfg.resolve_key(pid, patch["api_key"])
                result = await asyncio.to_thread(
                    run_fingerprint, patch, runtime_data_dir(),
                    provider_id=pid,
                    provider_name=str(cmd.get("provider_name", "") or ""),
                    samples=cmd.get("samples", 1),
                )
                await self.send(model_config_ack(
                    message=str(result.get("message") or "指纹测量完成"),
                    config=self._model_config_view(cfg),
                    fingerprint=result,
                ))
                return

            if typ == "model.fingerprint_baseline":
                from yoai.model_fingerprint import set_fingerprint_baseline
                key = str(cmd.get("key", "") or "")
                snapshot_id = str(cmd.get("snapshot_id", "") or "")
                set_fingerprint_baseline(runtime_data_dir(), key, snapshot_id)
                await self.send(model_config_ack(
                    message="已将本次指纹结果设为基线",
                    config=self._model_config_view(cfg),
                ))
                return

            if typ == "model.fingerprint_schedule_set":
                from yoai.model_fingerprint_schedule import schedule_message, set_schedule
                sched = set_schedule(runtime_data_dir(), {
                    "enabled": bool(cmd.get("enabled", False)),
                    "interval_minutes": cmd.get("interval_minutes", 24 * 60),
                    "samples": cmd.get("samples", 1),
                })
                if sched.get("enabled"):
                    self._ensure_fingerprint_monitor()
                await self.send(model_config_ack(
                    message=schedule_message(sched),
                    config=self._model_config_view(cfg),
                    fingerprint_schedule=sched,
                ))
                return

            # model.config_set
            patch = {k: cmd.get(k, "") for k in
                     ("backend", "base_url", "api_key", "model", "context_window")}
            headers = cmd.get("headers") or {}
            patch["headers"] = headers if isinstance(headers, dict) else {}
            if "provider_id" in cmd:
                patch["name"] = str(cmd.get("provider_name", "") or "")
                cfg.save_provider(patch, provider_id=str(cmd.get("provider_id", "") or ""),
                                  activate=True)
            else:
                # 兼容旧调用：不带 provider_id 时保存当前生效供应商
                cfg.save(patch)
            cfg.apply_to_env()
            # 重建主对话模型：有任务在跑时不打断（与 _select_model 同口径）
            await self._rebuild_main_model()
            await self.send(model_config_ack(
                message="模型配置已保存并生效", config=self._model_config_view(cfg),
            ))
        except (ValueError, OSError) as exc:
            await self.send(error("model", f"模型配置操作失败：{exc}"))

    # ---- 指纹定时监控（后台轻量定时器，不经过对话 agent，不烧额外工具 token） ----

    def _ensure_fingerprint_monitor(self) -> None:
        """启动指纹定时监控协程；重复调用无副作用。"""
        task = getattr(self, "_fingerprint_monitor_task", None)
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._fingerprint_monitor_task = loop.create_task(
            self._fingerprint_monitor_loop(), name="yoai-fingerprint-monitor")

    async def _stop_fingerprint_monitor(self) -> None:
        task = getattr(self, "_fingerprint_monitor_task", None)
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._fingerprint_monitor_task = None

    async def _fingerprint_monitor_loop(self) -> None:
        # 30 秒检查一次是否到点；到点才发裸 API 探针，不会没有任务也产生 token。
        while True:
            try:
                await self._run_scheduled_fingerprint_if_due()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 定时器异常不能拖垮 runtime
                _log(f"fingerprint monitor error: {exc}")
            await asyncio.sleep(30)

    async def _run_scheduled_fingerprint_if_due(self, now: Any = None) -> dict[str, Any] | None:
        """检查并执行一次到点的定时指纹检测；未开启/未到点返回 None。"""
        from yoai.model_fingerprint_schedule import (
            is_due, load_schedule, record_run, should_alert,
        )
        data_dir = runtime_data_dir()
        sched = load_schedule(data_dir)
        if not is_due(sched, now):
            return None
        if getattr(self, "_fingerprint_running", False):
            return None
        self._fingerprint_running = True
        try:
            from yoai.model_config import ModelConfig
            from yoai.model_fingerprint import fingerprint_history, run_fingerprint
            try:
                cfg = ModelConfig(data_dir)
                view = cfg.masked()
                patch = {k: view.get(k, "") for k in
                         ("backend", "base_url", "model", "context_window")}
                headers = view.get("headers") or {}
                patch["headers"] = headers if isinstance(headers, dict) else {}
                patch["api_key"] = cfg.resolve_key(None, "")
                result = await asyncio.to_thread(
                    run_fingerprint, patch, data_dir,
                    provider_id=str(view.get("active_id", "") or ""),
                    provider_name=str(view.get("name", "") or ""),
                    samples=int(sched.get("samples") or 1),
                )
            except Exception as exc:  # noqa: BLE001 - 异常也记录并推进下次，避免反复重试
                result = {
                    "ok": False, "key": "", "provider": {},
                    "message": f"定时指纹检测失败：{type(exc).__name__}: {str(exc)[:160]}",
                    "error": str(exc)[:300], "snapshot": None, "comparison": None,
                    "history_count": 0,
                }
            updated = record_run(data_dir, result, now=now)
            trend = None
            try:
                key = str(result.get("key") or "")
                if key:
                    trend = fingerprint_history(data_dir, key, limit=12)
            except Exception:  # noqa: BLE001
                trend = None
            try:
                await self.send(model_fingerprint_event(
                    fingerprint=result, schedule=updated,
                    alert=should_alert(result), trend=trend,
                ))
            except Exception as exc:  # noqa: BLE001 - 输出断开时不拖垮后台循环
                _log(f"fingerprint event send failed: {exc}")
            return result
        finally:
            self._fingerprint_running = False

    @staticmethod
    def _test_model_config(patch: dict[str, Any]) -> tuple[bool, str]:
        """最小连通性验证：列模型 + 一句 chat，不发真实任务。key 不回显。"""
        backend = str(patch.get("backend", "openai")).strip().lower()
        base = str(patch.get("base_url", "")).strip().rstrip("/")
        key = str(patch.get("api_key", "")).strip()
        model = str(patch.get("model", "")).strip()
        if not (base and key and model):
            return False, "URL / API Key / 模型名不能为空"
        # 临时覆盖环境变量，测试后恢复：不能污染当前正在生效的配置
        keys = (("YOAI_RESPONSES_BASE_URL", "YOAI_RESPONSES_API_KEY",
                 "YOAI_RESPONSES_MODEL", "YOAI_RESPONSES_HEADERS")
                if backend == "responses" else
                ("YOAI_BASE_URL", "YOAI_API_KEY", "YOAI_MODEL"))
        saved = {k: os.environ.get(k) for k in keys}
        try:
            from yoai.models.responses_adapter import ResponsesAdapter
            if backend == "responses":
                adapter = ResponsesAdapter(timeout_s=30)
                os.environ["YOAI_RESPONSES_BASE_URL"] = base
                os.environ["YOAI_RESPONSES_API_KEY"] = key
                os.environ["YOAI_RESPONSES_MODEL"] = model
                hdrs = patch.get("headers") or {}
                os.environ["YOAI_RESPONSES_HEADERS"] = ",".join(
                    f"{k}={v}" for k, v in hdrs.items())
            else:
                from yoai.models.openai_compat_adapter import OpenAICompatAdapter
                adapter = OpenAICompatAdapter(timeout_s=30)
                os.environ["YOAI_BASE_URL"] = base
                os.environ["YOAI_API_KEY"] = key
                os.environ["YOAI_MODEL"] = model
            result = adapter.send("只回复：OK")
            if not result.ok:
                return False, result.detail[:120]
            return True, f"模型 {model} 响应正常"
        except Exception as exc:  # noqa: BLE001 - 测试连接要吞掉所有异常返回友好信息
            return False, f"{type(exc).__name__}: {str(exc)[:100]}"
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

