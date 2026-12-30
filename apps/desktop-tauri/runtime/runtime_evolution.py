"""Desktop runtime 试用、证据、影子父级与用量边界状态。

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


class RuntimeEvolutionMixin:
    def _trial_for_task(self, task: str):
        if self.trial_store is None:
            return None
        from yoai.evolution.fingerprint import fingerprint
        tags = fingerprint(task).tags
        for record in self.trial_store.list(status="running"):
            if record.scope.startswith("tag:") and record.primary_tag in tags:
                return record
        return None

    def _schedule_evidence_classify(self, evidence) -> None:
        """落盘后异步补标签：空标签证据问一次主模型，成功才写回 store。

        开关 YOAI_EVIDENCE_CLASSIFY=0；只判 should_classify 的证据（进化样本 +
        空标签），验证集与已有标签不花钱。任务登记进 self.tasks 保活并防泄漏；
        任何失败只记日志，证据原样保留（与旁路捕获的既有语义一致）。"""
        try:
            if os.environ.get("YOAI_EVIDENCE_CLASSIFY", "1").strip().lower() in ("0", "off", "false", "no"):
                return
            from yoai.evidence.classify import should_classify
            if not should_classify(evidence):
                return
            model = getattr(getattr(self, "agent", None), "model", None)
            if model is None or self.evidence_store is None:
                return
            store = self.evidence_store
            ev_id, task_text = evidence.id, evidence.task

            async def job() -> None:
                try:
                    from yoai.evidence.classify import classify_tags
                    from yoai.models.call_ledger import purpose_scope
                    with purpose_scope("evidence_classify", run_id=None, session_id=""):
                        tags = await classify_tags(model, task_text)
                    if tags:
                        store.update_tags(ev_id, tags)
                except Exception as exc:  # noqa: BLE001
                    _log(f"evidence classify failed for {ev_id}: {exc}")

            key = f"{ev_id}:classify"
            task = asyncio.create_task(job())
            self.tasks[key] = task
            task.add_done_callback(lambda _t: self.tasks.pop(key, None))
        except Exception as exc:  # noqa: BLE001
            _log(f"evidence classify schedule failed: {exc}")

    async def _run_shadow_parent(self, task: str, trial) -> None:
        """R3.3：同题后台跑 parent，只落 trial 证据，不推 UI、不污染记忆。"""
        if self.evidence_store is None:
            return
        from yai_core.memory import InMemoryStore
        from yoai.agent import YoAiAgent
        from yoai.evidence import ExecutionEvidenceCollector, SAMPLE_TRIAL
        from yoai.evolution import EvolutionArchive, ForcedExpertRouter
        from yoai.evolution.fingerprint import fingerprint as evo_fingerprint
        from yoai.models import ExpertModelProvider

        try:
            archive = EvolutionArchive(runtime_data_dir() / "evolution" / "evolution.json")
            parent = archive.get(trial.parent_id)
            if parent is None:
                return
            base = getattr(self.agent.model, "base", None) or self.agent.model
            forced_router = ForcedExpertRouter(archive, parent.id)
            shadow_provider = ExpertModelProvider(base, forced_router, archive)
            shadow_agent = YoAiAgent(
                model=shadow_provider, data_dir=runtime_data_dir() / "shadow",
                memory=InMemoryStore(), temporal_memory=False,
                builtin_tools=False, outcome_verifier=None,
            )
            collector = ExecutionEvidenceCollector()
            from yoai.models.call_ledger import purpose_scope
            with purpose_scope("shadow_parent", run_id=None, session_id=f"shadow-{trial.id}"):
                async for event in shadow_agent.astream(task):
                    collector.observe(event)
            fp = evo_fingerprint(task)
            evidence = collector.finish(
                session_id=f"shadow-{trial.id}", task=task,
                task_fingerprint=fp.key, fingerprint_tags=fp.tags,
                sample_class=SAMPLE_TRIAL, expert_id=parent.id,
                parent_id=parent.parent_id or "", trial_id=trial.id,
                trial_role="parent",
                blocked_tools=_gate_blocked_tools(shadow_agent),
            )
            self.evidence_store.add(evidence)
        except Exception as exc:  # noqa: BLE001
            _log(f"parent shadow failed: {exc}")

    def _trial_controller(self):
        from yoai.evolution import EvolutionArchive, TrialController
        if (self.evidence_store is None or self.feedback_store is None
                or self.evolution_reports is None or self.trial_store is None):
            raise RuntimeError("RSI 试用存储尚未初始化")
        archive = EvolutionArchive(runtime_data_dir() / "evolution" / "evolution.json")
        return TrialController(archive, self.evidence_store, self.feedback_store,
                               self.evolution_reports, self.trial_store)

    async def _push_usage_state(self) -> None:
        """运行观察与成本中心：从本地 usage/audit 日志即时聚合。"""
        import asyncio
        from yoai.usage_stats import build_usage_report
        # 全量解析 usage/security 日志在 worker 线程执行，避免大数据量时冻结主事件循环
        report = await asyncio.to_thread(build_usage_report, runtime_data_dir())
        await self.send(usage_state(report=report))

    async def _push_boundary_state(self) -> None:
        """RSI R1：把能力边界统计推给看板（只统计，不触发进化）。"""
        import asyncio
        from yoai.evidence import build_boundary_report
        if self.evidence_store is None or self.feedback_store is None:
            report = {"window_days": 30, "total": 0, "success": 0,
                      "success_rate": 0.0, "rework": 0, "rework_rate": 0.0, "rows": []}
            await self.send(boundary_state(report=report))
            return

        def _compute() -> dict:
            rep = build_boundary_report(
                self.evidence_store, self.feedback_store).to_dict()
            # RSI R6.1：节点能力画像（只读统计，不改路由）；失败不影响看板
            try:
                from yoai.evolution import EvolutionArchive, build_capability_profiles
                archive = EvolutionArchive(runtime_data_dir() / "evolution" / "evolution.json")
                rep["profiles"] = [p.to_dict() for p in build_capability_profiles(
                    archive, self.evidence_store, self.feedback_store)]
            except Exception as exc:  # noqa: BLE001
                _log(f"capability profile failed: {exc}")
            return rep

        report = await asyncio.to_thread(_compute)
        await self.send(boundary_state(report=report))

