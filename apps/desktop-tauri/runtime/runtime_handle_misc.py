"""Desktop runtime 元策略、用量、反馈、知识库、通道、调度、业务与关机命令。

由 ``yoai_runtime.py`` 的命令分发器按协议域拆出；保持不变的行为语义。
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
    trial_report, trial_state, usage_state, budget_policy,
    computer_policy as _computer_policy_msg,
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


class RuntimeHandleMiscMixin:
    async def _handle_misc_commands(self, cmd: dict[str, Any], typ: str,
                           task_id: str, run_id: str) -> bool | None:
        """元策略、用量、反馈、知识库、通道、调度、业务与关机命令。返回 None 表示不属于本组。"""
        if typ == "rsi.meta_status":
            if self.meta_evolution is None:
                await self.send(error("message", "元策略尚未初始化"))
            else:
                await self.send(rsi_meta_state(status=self.meta_evolution.status()))
        elif typ == "rsi.meta_propose":
            if self.meta_evolution is None:
                await self.send(error("message", "元策略尚未初始化"))
                return True
            try:
                result = self.meta_evolution.propose()
                await self.send(rsi_meta_ack(
                    message=result.get("reason", "元策略提案完成")))
                await self.send(rsi_meta_state(status=self.meta_evolution.status()))
            except (ValueError, OSError) as exc:
                await self.send(error("message", str(exc)))
        elif typ == "rsi.meta_approve":
            if self.meta_evolution is None:
                await self.send(error("message", "元策略尚未初始化"))
                return True
            try:
                policy = self.meta_evolution.approve(
                    int(cmd.get("version", 0)), str(cmd.get("approved_by", "")))
                await self.send(rsi_meta_ack(message=f"元策略 v{policy.version} 已激活"))
                await self.send(rsi_meta_state(status=self.meta_evolution.status()))
            except (ValueError, OSError) as exc:
                await self.send(error("message", str(exc)))
        elif typ == "rsi.rollback":
            try:
                from yoai.evolution import EvolutionArchive, RollbackMonitor
                if self.evidence_store is None or self.feedback_store is None \
                        or self.evolution_reports is None:
                    raise RuntimeError("RSI 回滚存储尚未初始化")
                archive = EvolutionArchive(runtime_data_dir() / "evolution" / "evolution.json")
                decision = RollbackMonitor(
                    archive, self.evidence_store, self.feedback_store,
                    self.evolution_reports,
                    policy=self.meta_store.active() if self.meta_store else None,
                ).check(str(cmd.get("node_id", "")))
                await self.send(rsi_rolled_back(decision=decision.to_dict()))
                await self.send(self._archive_state())
            except (ValueError, RuntimeError) as exc:
                await self.send(error("message", str(exc)))
        elif typ == "rsi.validate":
            # R2.2 验证 + R3.1 受控晋升：improved→probation，regression→retired；
            # 绝不直接 active。
            from yoai.evolution import CandidateValidator, EvolutionArchive, R3Promoter
            if self.evidence_store is None or self.evolution_reports is None:
                await self.send(error("message", "RSI 验证存储尚未初始化"))
                return True
            archive = EvolutionArchive(runtime_data_dir() / "evolution" / "evolution.json")
            validator = CandidateValidator(archive, self.evidence_store, self.evolution_reports)
            validation = validator.validate(str(cmd.get("node_id", "")))
            await self.send(rsi_validated(validation=validation.to_dict()))
            promoter = R3Promoter(archive, self.evidence_store, self.evolution_reports,
                                  policy=self.meta_store.active() if self.meta_store else None)
            decision = promoter.apply(validation)
            await self.send(rsi_promoted(decision=decision.to_dict()))
            await self.send(self._archive_state())
        elif typ == "rsi.trigger":
            # R2.1：shadow 触发，只生成 candidate 节点，不进路由、不晋升。
            from yoai.evidence import build_boundary_report
            from yoai.evolution import EvolutionArchive, TriggerEngine
            if (self.evidence_store is None or self.feedback_store is None
                    or self.evolution_reports is None):
                await self.send(error("message", "RSI 存储尚未初始化"))
                return True
            tags = [str(t) for t in (cmd.get("tags") or []) if str(t).strip()]
            archive = EvolutionArchive(runtime_data_dir() / "evolution" / "evolution.json")
            report = build_boundary_report(self.evidence_store, self.feedback_store)
            engine = TriggerEngine(archive, self.evidence_store, self.evolution_reports)
            decisions = [d.to_dict() for d in engine.evaluate(report, tags=tags)]
            await self.send(rsi_triggered(decisions=decisions))
            await self.send(self._archive_state())
            await self._push_boundary_state()
        elif typ == "boundary.get":
            await self._push_boundary_state()
        elif typ == "usage.get":
            await self._push_usage_state()
        elif typ == "usage.set_budget":
            from yoai.user_config import UserConfig
            try:
                limit = max(0, int(cmd.get("daily_token_limit", 0) or 0))
            except (TypeError, ValueError):
                limit = 0
            UserConfig(runtime_data_dir()).save({"usage_daily_token_budget": limit})
            await self._push_usage_state()
        elif typ == "budget.policy_get":
            from yoai.task_budget_policy import load_policy
            await self.send(budget_policy(policy=load_policy(runtime_data_dir())))
        elif typ == "budget.policy_set":
            from yoai.task_budget_policy import (
                apply_budget_to_agent, save_policy_patch,
            )
            patch = cmd.get("patch") if isinstance(cmd.get("patch"), dict) else {}
            data_dir = runtime_data_dir()
            policy = save_policy_patch(data_dir, patch)
            # 立即热刷新已创建的会话 agent，下一轮任务无需重启即按新策略运行。
            for _ag in [getattr(self, "agent", None)]:
                if _ag is not None:
                    try:
                        apply_budget_to_agent(_ag, data_dir)
                    except Exception:  # noqa: BLE001
                        pass
            _agents_map = getattr(getattr(self, "sessions", None), "_agents", None)
            if isinstance(_agents_map, dict):
                for _ag in list(_agents_map.values()):
                    if _ag is not None:
                        try:
                            apply_budget_to_agent(_ag, data_dir)
                        except Exception:  # noqa: BLE001
                            pass
            await self.send(budget_policy(policy=policy))
        elif typ == "computer.policy_get":
            from yoai.computer_policy import load_computer_policy
            await self.send(_computer_policy_msg(policy=load_computer_policy(runtime_data_dir())))
        elif typ == "computer.policy_set":
            from yoai.computer_policy import save_computer_policy_patch
            patch = cmd.get("patch") if isinstance(cmd.get("patch"), dict) else {}
            policy = save_computer_policy_patch(runtime_data_dir(), patch)
            await self.send(_computer_policy_msg(policy=policy))
        elif typ == "feedback.record":
            # RSI R0：只采集用户动作，不做任何触发/晋升判断。
            import uuid
            from yoai.evidence import FeedbackSignal
            from yoai.evolution.fingerprint import fingerprint
            kind = str(cmd.get("kind", "")).strip()
            polarity = -1 if kind in ("retract", "edit", "regenerate") else (
                1 if kind in ("copy", "share") else 0)
            task = str(cmd.get("task", ""))
            run_id = str(cmd.get("run_id", ""))
            evidence = None
            if self.evidence_store is not None:
                evidence_id = self.run_evidence.get(run_id) or str(cmd.get("evidence_id", ""))
                if evidence_id:
                    evidence = self.evidence_store.get(evidence_id)
                if evidence is None and task:
                    matches = [e for e in self.evidence_store.query()
                               if e.task == task or task in e.task]
                    evidence = matches[-1] if matches else None
            fp = fingerprint(task) if task else None
            signal = FeedbackSignal(
                id=uuid.uuid4().hex[:12],
                evidence_id=evidence.id if evidence else str(cmd.get("evidence_id", "")),
                run_id=run_id, session_id=str(cmd.get("session_id", "") or self._session_id()),
                kind=kind, polarity=polarity,
                task_fingerprint=evidence.task_fingerprint if evidence else (fp.key if fp else ""),
                fingerprint_tags=evidence.fingerprint_tags if evidence else (fp.tags if fp else ()),
                note=str(cmd.get("note", ""))[:500],
            )
            if self.feedback_store is not None:
                self.feedback_store.add(signal)
            await self.send(feedback_recorded(signal=signal.to_dict()))
            await self._push_boundary_state()
        elif typ.startswith("knowledge."):
            self._ensure_agent()
            await self._handle_knowledge(typ, cmd)
        elif typ.startswith("channel."):
            self._ensure_agent()
            if self.channel_host is not None:
                await self.channel_host.handle(typ, cmd)
            else:
                await self.send({"v": PROTOCOL_VERSION, "type": "channel.ack", "command": typ,
                                 "ok": False, "message": "消息通道模块未加载"})
        elif typ.startswith("schedule."):
            self._ensure_agent()
            if self.scheduler is not None:
                await self.scheduler.handle(typ, cmd)
            elif typ in ("schedule.list", "schedule.state", "schedule.runs"):
                # 未开启：只读展示已有任务（例如命令行建的），界面显示「未开启」
                from yoai.scheduler.host import disabled_message
                await self.send(disabled_message(runtime_data_dir(), typ, cmd))
            else:
                await self.send({"v": PROTOCOL_VERSION, "type": "schedule.ack", "command": typ,
                                 "ok": False,
                                 "message": "定时任务已通过 YOAI_SCHEDULER=0 关闭：移除该变量后重启 YoAi"})
        elif typ.startswith("business."):
            self._ensure_agent()
            if getattr(self, "business", None) is not None:
                await getattr(self, "business", None).handle(typ, cmd)
            else:
                await self.send({"v": PROTOCOL_VERSION, "type": "business.ack",
                                 "command": typ, "ok": False,
                                 "message": "业务任务模块未加载"})
        elif typ.startswith("interop."):
            return await self._handle_interop(typ, cmd)
        elif typ == "shutdown":
            if hasattr(self, "_interop_shutdown"):
                try:
                    await self._interop_shutdown()
                except Exception:
                    pass
            if self.scheduler is not None:
                try:
                    await self.scheduler.shutdown()
                except Exception as exc:  # noqa: BLE001
                    _log(f"scheduler shutdown failed: {exc}")
            if getattr(self, "business", None) is not None:
                try:
                    await getattr(self, "business", None).shutdown()
                except Exception as exc:  # noqa: BLE001
                    _log(f"business shutdown failed: {exc}")
            if self.channel_host is not None:
                try:
                    await self.channel_host.shutdown()
                except Exception as exc:  # noqa: BLE001
                    _log(f"channel host shutdown failed: {exc}")
            for task in list(self.tasks.values()):
                task.cancel()
            # 排队中的消息不丢：保留并已落盘，下次启动由 _restore_task_queue 接着跑
            self._persist_task_queue()
            for fut in self.pending_approvals.values():
                if not fut.done():
                    fut.cancel()
            if self.mcp_manager is not None:
                self.mcp_manager.close()
            return False
        else:
            return None
        return True
