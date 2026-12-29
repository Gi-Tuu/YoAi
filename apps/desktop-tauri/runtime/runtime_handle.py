"""Desktop runtime IPC 命令分发入口。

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
from runtime_handle_core import RuntimeHandleCoreMixin
from runtime_sidechat import RuntimeSideChatMixin
from runtime_handle_files import RuntimeHandleFilesMixin
from runtime_handle_misc import RuntimeHandleMiscMixin
from runtime_handle_tools import RuntimeHandleToolsMixin
from runtime_workbench import RuntimeWorkbenchMixin
from runtime_canvas import RuntimeCanvasMixin
from runtime_connectors import RuntimeConnectorMixin


class RuntimeHandleMixin:
    async def handle(self, cmd: dict[str, Any]) -> bool:
        """返回 False 表示要求退出。"""
        typ = cmd.get("type", "")
        task_id = str(cmd.get("task_id", ""))
        run_id = str(cmd.get("run_id", ""))
        # 用未绑定方法调用：兼容测试里把 handle 绑到只带少量属性的假 host 上。
        runners = (
            (RuntimeSideChatMixin, "_handle_sidechat_commands"),
            (RuntimeWorkbenchMixin, "_handle_workbench_commands"),
            (RuntimeCanvasMixin, "_handle_canvas_commands"),
            (RuntimeConnectorMixin, "_handle_connector_commands"),
            (RuntimeHandleCoreMixin, "_handle_core_commands"),
            (RuntimeHandleFilesMixin, "_handle_files_commands"),
            (RuntimeHandleToolsMixin, "_handle_tools_commands"),
            (RuntimeHandleMiscMixin, "_handle_misc_commands"),
        )
        for cls, method_name in runners:
            result = await getattr(cls, method_name)(self, cmd, typ, task_id, run_id)
            if result is not None:
                return result
        await self.send(error("protocol", f"unknown command: {typ}",
                              task_id=task_id, run_id=run_id))
        return True
