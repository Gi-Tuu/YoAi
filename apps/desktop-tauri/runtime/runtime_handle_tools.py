"""Desktop runtime Rsi、技能市场、MCP 与模型/搜索配置命令。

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


class RuntimeHandleToolsMixin:
    async def _handle_tools_commands(self, cmd: dict[str, Any], typ: str,
                           task_id: str, run_id: str) -> bool | None:
        """Rsi、技能市场、MCP 与模型/搜索配置命令。返回 None 表示不属于本组。"""
        if typ == "rsi.trial_start":
            try:
                controller = self._trial_controller()
                record = controller.start(
                    str(cmd.get("node_id", "")), str(cmd.get("scope", "")),
                    int(cmd.get("max_n", 20)))
                if self.router is not None and record.scope.startswith("tag:"):
                    self.router.set_trial(record.node_id, record.scope)
                await self.send(trial_state(record=record.to_dict()))
                await self.send(self._archive_state())
            except (ValueError, RuntimeError) as exc:
                await self.send(error("message", str(exc)))
        elif typ == "rsi.trial_stop":
            try:
                controller = self._trial_controller()
                record = controller.stop(str(cmd.get("trial_id", "")),
                                         str(cmd.get("reason", "")))
                if record and self.router and self.router.trial_node_id == record.node_id:
                    self.router.clear_trial()
                await self.send(trial_state(record=record.to_dict() if record else {}))
                await self.send(self._archive_state())
            except (ValueError, RuntimeError) as exc:
                await self.send(error("message", str(exc)))
        elif typ == "rsi.trial_report":
            try:
                report = self._trial_controller().report(str(cmd.get("trial_id", "")))
                await self.send(trial_report(report=report.to_dict()))
            except (ValueError, RuntimeError) as exc:
                await self.send(error("message", str(exc)))
        elif typ in ("rsi.promote_active", "rsi.reject"):
            try:
                controller = self._trial_controller()
                trial_id = str(cmd.get("trial_id", ""))
                record = controller.trials.get(trial_id)
                if typ == "rsi.promote_active":
                    report = controller.approve(
                        trial_id, str(cmd.get("approved_by", "")),
                        str(cmd.get("reason", "")))
                    to_state, verdict = "active", "approved"
                    reason = report.reason
                else:
                    updated = controller.reject(trial_id, str(cmd.get("reason", "")))
                    to_state, verdict = "retired", "rejected"
                    reason = str(cmd.get("reason", "")) or "试用被拒绝"
                if record and self.router and self.router.trial_node_id == record.node_id:
                    self.router.clear_trial()
                decision = {"node_id": record.node_id if record else "",
                            "from_state": "probation", "to_state": to_state,
                            "changed": True, "reason": reason, "verdict": verdict}
                await self.send(approval_recorded(decision=decision))
                await self.send(rsi_promoted(decision=decision))
                await self.send(self._archive_state())
            except (ValueError, RuntimeError) as exc:
                await self.send(error("message", str(exc)))
        elif typ == "skill.market_list":
            if self.skill_market is None:
                await self.send(error("skill", "技能市场尚未初始化"))
            else:
                await self.send(skill_market_state(status=self.skill_market.status()))
        elif typ in ("skill.market_add", "skill.market_add_remote",
                     "skill.market_refresh_remote", "skill.market_install",
                     "skill.market_publish", "skill.market_remove"):
            if self.skill_market is None:
                await self.send(error("skill", "技能市场尚未初始化"))
                return True
            name = str(cmd.get("name", ""))
            try:
                if typ == "skill.market_add":
                    result = self.skill_market.add_local(str(cmd.get("source", "")))
                    message = f"已登记技能：{result['name']}"
                elif typ == "skill.market_add_remote":
                    sources = await asyncio.to_thread(
                        self.skill_market.add_remote, str(cmd.get("url", "")))
                    message = f"已登记远程源：{len(sources)} 个"
                elif typ == "skill.market_refresh_remote":
                    items = await asyncio.to_thread(self.skill_market.refresh_remote)
                    message = f"远程市场已刷新：{len(items)} 条"
                elif typ == "skill.market_install":
                    result = await asyncio.to_thread(self.skill_market.install, name)
                    deps = result.get("deps") or {}
                    dep_text = "依赖已装" if deps.get("ok") else "依赖未装"
                    message = (f"已安装技能：{name}（lock={result['lock_exists']}，"
                               f"{dep_text}，RSI 候选={result['rsi_node_id']}）")
                elif typ == "skill.market_publish":
                    result = self.skill_market.publish(name)
                    message = f"已发布技能：{name}（lock={result['lock_exists']}）"
                else:
                    removed = self.skill_market.remove(name)
                    message = f"已从市场移除：{name}" if removed else f"市场中没有：{name}"
                await self.send(skill_ack(message=message))
                await self.send(skill_market_state(status=self.skill_market.status()))
                await self.send(skill_state(status=self.skill_store.status()))
            except (ValueError, OSError, RuntimeError) as exc:
                await self.send(error("skill", str(exc)))
        elif typ in ("skill.ct_verify", "skill.ct_anchor"):
            if self.skill_market is None:
                await self.send(error("skill", "技能市场尚未初始化"))
                return True
            name = str(cmd.get("name", ""))
            try:
                action = (self.skill_market.ct_verify
                          if typ == "skill.ct_verify"
                          else self.skill_market.ct_anchor)
                result = await asyncio.to_thread(action, name)
                await self.send(skill_ct_result(result=result))
                await self.send(skill_ack(message=result["reason"]))
                await self.send(skill_market_state(status=self.skill_market.status()))
            except (ValueError, OSError, RuntimeError) as exc:
                await self.send(error("skill", str(exc)))
        elif typ in ("skill.requirements_generate", "skill.lock_generate"):
            if self.skill_store is None:
                await self.send(error("skill", "技能库尚未初始化"))
                return True
            name = str(cmd.get("name", ""))
            try:
                if typ == "skill.requirements_generate":
                    path = self.skill_store.generate_requirements(name)
                    message = f"requirements 已生成：{path}"
                else:
                    path = self.skill_store.generate_lock(name)
                    message = f"lockfile 已生成：{path}"
                await self.send(skill_ack(message=message))
                await self.send(skill_state(status=self.skill_store.status()))
            except (ValueError, RuntimeError, OSError) as exc:
                await self.send(error("skill", str(exc)))
        elif typ == "skill.status":
            if self.skill_store is None:
                await self.send(error("skill", "技能库尚未初始化"))
            else:
                await self.send(skill_state(status=self.skill_store.status()))
        elif typ == "skill.config_get":
            if self.skill_store is None:
                await self.send(error("skill", "技能库尚未初始化"))
            else:
                await self.send(skill_config(text=self.skill_store.config_text()))
        elif typ == "skill.config_set":
            if self.skill_store is None:
                await self.send(error("skill", "技能库尚未初始化"))
                return True
            try:
                self.skill_store.set_config(str(cmd.get("text", "")))
                await self.send(skill_ack(message="技能配置已保存并重载"))
                await self.send(skill_state(status=self.skill_store.status()))
            except (ValueError, OSError) as exc:
                await self.send(error("skill", f"保存配置失败：{exc}"))
        elif typ == "skill.reload":
            if self.skill_store is None:
                await self.send(error("skill", "技能库尚未初始化"))
            else:
                self.skill_store.refresh()
                await self.send(skill_ack(message="技能已重新加载"))
                await self.send(skill_state(status=self.skill_store.status()))
        elif typ == "mcp.status":
            if self.mcp_manager is None:
                await self.send(error("mcp", "MCP 管理器尚未初始化"))
            else:
                await self.send(mcp_state(status=self.mcp_manager.status()))
        elif typ == "mcp.config_get":
            if self.mcp_manager is None:
                await self.send(error("mcp", "MCP 管理器尚未初始化"))
            else:
                path = self.mcp_manager.path
                try:
                    text = path.read_text(encoding="utf-8") if path.exists() else "{\"servers\": []}"
                    await self.send(mcp_config(text=text))
                except OSError as exc:
                    await self.send(error("mcp", f"读取配置失败：{exc}"))
        elif typ == "mcp.config_set":
            if self.mcp_manager is None:
                await self.send(error("mcp", "MCP 管理器尚未初始化"))
                return True
            text = str(cmd.get("text", ""))
            try:
                parsed = json.loads(text)
                if not isinstance(parsed, dict) or not (
                        {"servers", "mcpServers"} & set(parsed)):
                    raise ValueError("配置需包含 servers 数组或标准 mcpServers 对象")
                from yoai.mcp.manager import normalize_mcp_config
                normalized = normalize_mcp_config(parsed)
                path = self.mcp_manager.path
                path.parent.mkdir(parents=True, exist_ok=True)
                # 内部 servers 格式原样保留（不破坏用户排版）；标准 mcpServers 写成规范格式。
                if "servers" in parsed and not isinstance(parsed.get("mcpServers"), dict):
                    content = text
                else:
                    content = json.dumps(normalized, ensure_ascii=False, indent=2) + "\n"
                path.write_text(content, encoding="utf-8")
                await asyncio.to_thread(self.mcp_manager.refresh)
                await self.send(mcp_ack(message="MCP 配置已保存并重载"))
                await self.send(mcp_state(status=self.mcp_manager.status()))
            except (ValueError, OSError) as exc:
                await self.send(error("mcp", f"保存配置失败：{exc}"))
        elif typ == "mcp.reload":
            if self.mcp_manager is None:
                await self.send(error("mcp", "MCP 管理器尚未初始化"))
            else:
                await asyncio.to_thread(self.mcp_manager.refresh)
                await self.send(mcp_ack(message="MCP 已重新加载"))
                await self.send(mcp_state(status=self.mcp_manager.status()))
        elif typ in ("model.config_get", "model.config_set", "model.config_test",
                     "model.provider_switch", "model.provider_delete",
                     "model.routing_set", "model.drill_failover",
                     "model.fingerprint_run", "model.fingerprint_baseline"):
            await self._handle_model_config(typ, cmd)
        elif typ in ("search.config_get", "search.config_set", "search.config_test"):
            await self._handle_search_config(typ, cmd)
        else:
            return None
        return True
